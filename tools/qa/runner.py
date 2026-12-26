"""Run independent QA checks to completion and retain each Make target result."""

from __future__ import annotations

import argparse
from collections import deque
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Optional, Sequence


SUMMARY_SCHEMA_VERSION = 1
FAILURE_HEAD_LINES = 80
FAILURE_TAIL_LINES = 40
SHUTDOWN_GRACE_SECONDS = 1.0
ANSI_CONTROL_SEQUENCE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\)"
)


@dataclass(frozen=True)
class CheckDefinition:
    """Describe a diagnostic target and its exclusive resources."""

    name: str
    resources: tuple[str, ...] = ()
    preflight: bool = False
    requires_preflight: bool = True


CHECKS = (
    CheckDefinition('validate-compose', preflight=True),
    CheckDefinition('validate-composer-php82', ('work-php82',)),
    CheckDefinition('validate-platform-php82', ('work-php82',)),
    CheckDefinition('lint-php82', ('work-php82',)),
    CheckDefinition('test-php82', ('work-php82',)),
    CheckDefinition('php-cs-fixer', ('work-php82',)),
    CheckDefinition('phpstan', ('work-php82',)),
    CheckDefinition('validate-composer-php84', ('work-php84',)),
    CheckDefinition('validate-platform-php84', ('work-php84',)),
    CheckDefinition('lint-php84', ('work-php84',)),
    CheckDefinition('test-php84', ('work-php84',)),
    CheckDefinition('validate-composer-php85', ('work-php85',)),
    CheckDefinition('validate-platform-php85', ('work-php85',)),
    CheckDefinition('lint-php85', ('work-php85',)),
    CheckDefinition('test-php85', ('work-php85',)),
    CheckDefinition('validate-composer-php86', ('work-php86',)),
    CheckDefinition('lint-php86', ('work-php86',)),
    CheckDefinition("test-php86-compat", ("work-php85",)),
    CheckDefinition('test-qa-runner', requires_preflight=False),
)

PHP86_CHECKS = (
    CheckDefinition("validate-composer-php86", ("work-php86",)),
    CheckDefinition("validate-platform-php86", ("work-php86",)),
    CheckDefinition("lint-php86", ("work-php86",)),
    CheckDefinition("test-php86", ("work-php86",)),
)

SUITE_PREFIXES = {
    "validate": ("validate-",),
    "lint": ("lint-", "php-cs-fixer", "phpstan"),
    "test": ("test-",),
}


@dataclass
class CheckResult:
    """Store a check result in declaration order."""

    definition: CheckDefinition
    number: int
    status: str = "NOT_RUN"
    exit_code: Optional[int] = None
    make_exit_code: Optional[int] = None
    result_error: Optional[str] = None
    duration_seconds: Optional[float] = None
    log_name: Optional[str] = None


@dataclass
class RunningCheck:
    """Associate a child process group with its raw log."""

    result: CheckResult
    process: subprocess.Popen[bytes]
    log_file: BinaryIO
    started_at: float


class QaRunner:
    """Schedule QA with resource locks and keep reports under var/qa."""

    def __init__(
        self,
        root: Path,
        jobs: int,
        make_command: Sequence[str],
        verbose: bool = False,
        checks: Sequence[CheckDefinition] = CHECKS,
    ) -> None:
        self.root = root
        self.jobs = jobs
        self.make_command = tuple(make_command)
        self.verbose = verbose
        self.checks = tuple(checks)
        self.qa_directory = root / "var" / "qa"
        self.lock_path = self.qa_directory / "qa.lock"
        self.latest_directory = self.qa_directory / "latest"
        self.running: list[RunningCheck] = []
        self.interrupted_signal: Optional[int] = None
        self.shutdown_groups: set[int] = set()

    def run(self) -> int:
        """Run preflight and diagnostics and return the suite exit code."""
        error = self._validate_startup()
        if error is not None:
            return self._startup_error(error)

        started_at = time.monotonic()
        results = [
            CheckResult(definition=definition, number=index + 1)
            for index, definition in enumerate(self.checks)
        ]
        try:
            self._validate_owned_paths()
            self.qa_directory.mkdir(parents=True, exist_ok=True)
            lock_file = self.lock_path.open("a+", encoding="utf-8")
        except OSError as error:
            return self._startup_error(f"Could not prepare QA runtime: {error}")

        try:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return self._startup_error(f"QA runner is already active: {self.lock_path}")
            return self._run_locked(results, started_at)
        finally:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()

    def clean(self) -> int:
        """Remove the replaceable latest report under the same nonblocking lock."""
        try:
            self._validate_owned_paths()
            self.qa_directory.mkdir(parents=True, exist_ok=True)
            lock_file = self.lock_path.open("a+", encoding="utf-8")
        except OSError as error:
            return self._startup_error(f"Could not prepare QA runtime: {error}")

        try:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return self._startup_error(f"QA runner is already active: {self.lock_path}")
            self._remove_latest_directory()
        except OSError as error:
            return self._startup_error(f"Could not clean QA artifacts: {error}")
        finally:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()
        return 0

    @staticmethod
    def _startup_error(message: str) -> int:
        print(message, file=sys.stderr)
        return 2

    def _validate_startup(self) -> Optional[str]:
        if self.jobs < 1:
            return "QA_JOBS must be a positive integer"
        if not self.root.is_dir():
            return f"QA root does not exist: {self.root}"
        if not self.make_command:
            return "QA make command must not be empty"
        if not self._command_exists(self.make_command[0]):
            return f"QA make command is not executable: {self.make_command[0]}"
        if not self.checks or not self.checks[0].preflight:
            return "QA checks must begin with a mandatory preflight"
        if sum(check.preflight for check in self.checks) != 1:
            return "QA checks must declare exactly one mandatory preflight"
        return None

    @staticmethod
    def _command_exists(command: str) -> bool:
        if os.path.sep in command:
            path = Path(command)
            return path.is_file() and os.access(path, os.X_OK)
        return shutil.which(command) is not None

    def _run_locked(self, results: list[CheckResult], started_at: float) -> int:
        handlers = self._install_signal_handlers()
        try:
            self._run_preflight(results)
            pending = results[1:]
            if self.interrupted_signal is None:
                if results[0].status != "PASS":
                    for result in pending:
                        if result.definition.requires_preflight:
                            result.status = "SKIP"
                    pending = [result for result in pending if result.status != "SKIP"]

                self._run_diagnostics(pending)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            self._mark_not_run(results, "ERROR")
            print(f"QA runner error: {error}", file=sys.stderr)
            self._drain_shutdown()
        finally:
            if self.interrupted_signal is not None:
                self._drain_shutdown()
                self._mark_not_run(results, "INTERRUPTED")
            self._restore_signal_handlers(handlers)

        exit_code, status = self._result_outcome(results)
        try:
            self._write_summary(results, status, exit_code, time.monotonic() - started_at)
        except OSError as error:
            print(f"QA runner could not write summary: {error}", file=sys.stderr)
            exit_code = 2
            status = "ERROR"
        self._print_report(results, status, exit_code)
        return exit_code

    def _run_preflight(self, results: list[CheckResult]) -> None:
        self._replace_latest_directory()
        self._start_check(results[0])
        self._wait_for_running()

    def _run_diagnostics(self, pending: list[CheckResult]) -> None:
        while pending or self.running:
            self._start_available_checks(pending)
            self._collect_finished_checks()
            if self.interrupted_signal is not None:
                return
            if self.running:
                time.sleep(0.02)

    def _start_available_checks(self, pending: list[CheckResult]) -> None:
        while self.interrupted_signal is None and len(self.running) < self.jobs:
            unavailable_resources = {
                resource
                for running in self.running
                for resource in running.result.definition.resources
            }
            next_result = next(
                (
                    result
                    for result in pending
                    if not unavailable_resources.intersection(result.definition.resources)
                ),
                None,
            )
            if next_result is None:
                return
            pending.remove(next_result)
            self._start_check(next_result)

    def _wait_for_running(self) -> None:
        while self.running:
            self._collect_finished_checks()
            if self.interrupted_signal is not None:
                return
            if self.running:
                time.sleep(0.02)

    def _start_check(self, result: CheckResult) -> None:
        result.log_name = f"{result.number:02d}-{result.definition.name}.log"
        log_path = self.latest_directory / result.log_name
        log_file = log_path.open("wb")
        try:
            process = subprocess.Popen(
                [*self.make_command, result.definition.name],
                cwd=self.root,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={**os.environ, "QA_RESULT_FILE": str(log_path.with_suffix(".status"))},
            )
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            log_file.close()
            result.status = "ERROR"
            result.duration_seconds = 0.0
            log_path.write_text(f"Could not start check: {error}\n", encoding="utf-8")
            return
        self.running.append(RunningCheck(result, process, log_file, time.monotonic()))

    def _collect_finished_checks(self) -> None:
        for running in list(self.running):
            exit_code = running.process.poll()
            if exit_code is None:
                continue
            running.log_file.close()
            result = running.result
            result.make_exit_code = exit_code
            result.duration_seconds = round(time.monotonic() - running.started_at, 3)
            if self.interrupted_signal is not None:
                result.status = "INTERRUPTED"
            else:
                self._read_command_status(result)
            self.running.remove(running)

    def _read_command_status(self, result: CheckResult) -> None:
        # The recipe writes the marker so a failed Make prerequisite stays an infrastructure error.
        marker = (self.latest_directory / str(result.log_name)).with_suffix(".status")
        try:
            with marker.open("rb") as result_file:
                raw_status = result_file.read(5)
            if re.fullmatch(rb"(?:0|[1-9][0-9]{0,2})\n?", raw_status) is None:
                raise ValueError("expected one integer status in 0..255")
            command_status = int(raw_status)
            if command_status > 255:
                raise ValueError("command status exceeds 255")
            if (command_status == 0) != (result.make_exit_code == 0):
                raise ValueError("command status disagrees with Make exit status")
        except (OSError, ValueError) as error:
            result.status = "ERROR"
            result.result_error = f"Invalid QA command result {marker}: {error}"
            return
        result.exit_code = command_status
        if command_status == 0:
            result.status = "PASS"
        elif command_status == 1:
            result.status = "FAIL"
        else:
            result.status = "ERROR"

    def _install_signal_handlers(self) -> dict[int, signal.Handlers]:
        handlers: dict[int, signal.Handlers] = {}
        for received_signal in (signal.SIGINT, signal.SIGTERM):
            handlers[received_signal] = signal.getsignal(received_signal)
            signal.signal(received_signal, self._handle_signal)
        return handlers

    @staticmethod
    def _restore_signal_handlers(handlers: dict[int, signal.Handlers]) -> None:
        for received_signal, previous_handler in handlers.items():
            signal.signal(received_signal, previous_handler)

    def _handle_signal(self, received_signal: int, _frame: object) -> None:
        if self.interrupted_signal is None:
            self.interrupted_signal = received_signal
            self.shutdown_groups.update(running.process.pid for running in self.running)

    def _drain_shutdown(self) -> None:
        # Child processes remain in the group after its leader exits.
        groups = self.shutdown_groups.union(running.process.pid for running in self.running)
        deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
        for group in groups:
            self._signal_group(group, signal.SIGTERM)

        while groups and time.monotonic() < deadline:
            self._collect_finished_checks()
            groups = {group for group in groups if self._signal_group(group, 0)}
            if groups:
                time.sleep(0.02)

        for group in groups:
            self._signal_group(group, signal.SIGKILL)

        while self.running:
            self._collect_finished_checks()
            time.sleep(0.02)

    @staticmethod
    def _signal_group(process_group: int, received_signal: int) -> bool:
        try:
            os.killpg(process_group, received_signal)
        except ProcessLookupError:
            return False
        return True

    @staticmethod
    def _mark_not_run(results: Sequence[CheckResult], status: str) -> None:
        for result in results:
            if result.status == "NOT_RUN":
                result.status = status

    def _result_outcome(self, results: Sequence[CheckResult]) -> tuple[int, str]:
        if self.interrupted_signal == signal.SIGINT:
            return 130, "INTERRUPTED"
        if self.interrupted_signal == signal.SIGTERM:
            return 143, "INTERRUPTED"
        if any(result.status == "ERROR" for result in results):
            return 2, "ERROR"
        if any(result.status == "FAIL" for result in results):
            return 1, "FAIL"
        if any(result.status == "NOT_RUN" for result in results):
            return 2, "ERROR"
        if any(result.status == "WARN" for result in results):
            return 0, "WARN"
        return 0, "PASS"

    def _validate_owned_paths(self) -> None:
        # Reject symlinked parents or locks that would redirect writes outside QA artifacts.
        for path in (self.root / "var", self.qa_directory, self.lock_path):
            if path.is_symlink():
                raise OSError(f"Refusing symlink in QA runtime: {path}")

    def _replace_latest_directory(self) -> None:
        self._remove_latest_directory()
        self.latest_directory.mkdir()

    def _remove_latest_directory(self) -> None:
        if self.latest_directory.is_symlink() or self.latest_directory.is_file():
            self.latest_directory.unlink()
        elif self.latest_directory.exists():
            shutil.rmtree(self.latest_directory)

    def _write_summary(
        self,
        results: Sequence[CheckResult],
        status: str,
        exit_code: int,
        duration: float,
    ) -> None:
        summary = {
            "schema_version": SUMMARY_SCHEMA_VERSION,
            "overall_status": status,
            "exit_code": exit_code,
            "total_duration_seconds": round(duration, 3),
            "log_directory": "var/qa/latest",
            "interrupted_signal": self.interrupted_signal,
            "checks": [
                {
                    "number": result.number,
                    "name": result.definition.name,
                    "status": result.status,
                    "exit_code": result.exit_code,
                    "make_exit_code": result.make_exit_code,
                    "result_error": result.result_error,
                    "duration_seconds": result.duration_seconds,
                    "log": result.log_name,
                }
                for result in results
            ],
        }
        temporary = self.latest_directory / ".summary.json.tmp"
        temporary.write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.latest_directory / "summary.json")

    def _print_report(
        self,
        results: Sequence[CheckResult],
        status: str,
        exit_code: int,
    ) -> None:
        for result in results:
            duration = "" if result.duration_seconds is None else f" ({result.duration_seconds:.2f}s)"
            print(f"[{result.number:02d}] {result.status:<11} {result.definition.name}{duration}")
            if result.result_error is not None:
                print(f"  {result.result_error}")
            if self.verbose or result.status in {"FAIL", "ERROR", "INTERRUPTED", "WARN"}:
                if result.log_name is not None:
                    log_path = self.latest_directory / result.log_name
                    print(f"  log: {log_path}")
                    self._print_log(log_path, self.verbose or result.status == "WARN")
        print(f"Summary: {status} (exit {exit_code})")

    @staticmethod
    def _print_log(log_path: Path, expand: bool) -> None:
        head: list[str] = []
        tail: deque[str] = deque(maxlen=FAILURE_TAIL_LINES)
        count = 0
        # Keep the head and tail in memory and preserve the complete log on disk.
        with log_path.open(encoding="utf-8", errors="replace") as log_file:
            for raw_line in log_file:
                line = ANSI_CONTROL_SEQUENCE.sub("", raw_line.rstrip("\n"))
                if expand:
                    print(f"  {line}")
                    continue
                count += 1
                if count <= FAILURE_HEAD_LINES:
                    head.append(line)
                else:
                    tail.append(line)
        if expand:
            return
        for line in head:
            print(f"  {line}")
        omitted = count - len(head) - len(tail)
        if omitted > 0:
            print(f"  ... {omitted} lines omitted; see {log_path}")
        for line in tail:
            print(f"  {line}")



def parse_arguments(arguments: Sequence[str]) -> argparse.Namespace:
    """Parse CLI options without running external commands."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", default="2")
    parser.add_argument("--make-command", default="make")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--suite", choices=("qa", "php86", *SUITE_PREFIXES), default="qa")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2], help=argparse.SUPPRESS)
    return parser.parse_args(arguments)


def main(arguments: Optional[Sequence[str]] = None) -> int:
    """Run the CLI and return its exit code."""
    parsed = parse_arguments(sys.argv[1:] if arguments is None else arguments)
    if parsed.clean:
        return QaRunner(parsed.root.resolve(), 1, ()).clean()
    try:
        jobs = int(parsed.jobs)
        make_command = shlex.split(parsed.make_command)
    except ValueError as error:
        return QaRunner(parsed.root.resolve(), 0, ())._startup_error(
            f"Invalid QA startup value: {error}"
        )
    checks = CHECKS
    if parsed.suite == "php86":
        checks = (CHECKS[0], *PHP86_CHECKS)
    elif parsed.suite != "qa":
        prefixes = SUITE_PREFIXES[parsed.suite]
        checks = tuple(check for check in CHECKS if check.preflight or check.name.startswith(prefixes))

    return QaRunner(
        parsed.root.resolve(),
        jobs,
        make_command,
        verbose=parsed.verbose,
        checks=checks,
    ).run()


if __name__ == "__main__":
    raise SystemExit(main())
