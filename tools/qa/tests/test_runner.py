from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runner import CHECKS, PHP86_CHECKS, CheckDefinition, QaRunner


PREFLIGHT = CheckDefinition("preflight", preflight=True)


class QaRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.helper = self.root / "fake_make.py"
        self.helper.write_text(
            """import json
import os
import subprocess
import sys
import time
from pathlib import Path

root = Path.cwd()
action = json.loads((root / 'actions.json').read_text(encoding='utf-8'))[sys.argv[-1]]
if 'event' in action:
    with (root / 'events.log').open('a', encoding='utf-8') as event_file:
        event_file.write(f\"{action['event']}:{time.monotonic()}\\n\")
if 'peer' in action:
    (root / sys.argv[-1]).touch()
    deadline = time.monotonic() + 5
    while not (root / action['peer']).exists():
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Peer did not start: {action['peer']}")
        time.sleep(0.01)
if 'pid_file' in action:
    child_code = (
        "import os, signal, sys, time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
    )
    subprocess.Popen([sys.executable, '-c', child_code, action['pid_file']])
if 'output' in action:
    print(action['output'], end='')
time.sleep(action.get('sleep', 0))
if not action.get('omit_marker', False):
    Path(os.environ['QA_RESULT_FILE']).write_text(
        action.get('marker', str(action.get('exit', 0)) + '\\n'), encoding='ascii'
    )
raise SystemExit(action.get('exit', 0))
""",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_symlink_runtime_is_rejected_without_touching_external_data(self) -> None:
        external = self.root / "external"
        external.mkdir()
        sentinel = external / "sentinel"
        sentinel.write_text("preserved", encoding="utf-8")
        (self.root / "var").symlink_to(external, target_is_directory=True)
        runner = QaRunner(self.root, 1, (sys.executable, str(self.helper)), checks=(PREFLIGHT,))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, runner.run())
            self.assertEqual(2, runner.clean())
        self.assertEqual([sentinel], list(external.iterdir()))

    def test_real_make_preserves_leaf_status_and_prerequisite_errors(self) -> None:
        self._copy_make_fixture()
        wrapper = self.root / "fake-docker"
        wrapper.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "    image) [ \"$#\" = 3 ] && [ \"$2\" = inspect ] && [ \"$3\" = fixture-php82 ]; exit $? ;;\n"
            "    config)\n"
            "        if [ \"$2\" = --quiet ]; then exit \"${PREFLIGHT_STATUS:-0}\"; fi\n"
            "        [ \"$#\" = 3 ] && [ \"$2\" = --images ] && [ \"$3\" = php82 ] || exit 2\n"
            "        case \"${IMAGE_LIST:-single}\" in\n"
            "            missing) exit 0 ;;\n"
            "            multiple) printf 'fixture-php82\\nother-image\\n'; exit 0 ;;\n"
            "            failed) echo fixture-php82; exit 1 ;;\n"
            "        esac\n"
            "        echo fixture-php82; exit 0 ;;\n"
            "esac\n"
            "if [ \"${LAUNCH_STATUS:-0}\" != 0 ]; then exit \"$LAUNCH_STATUS\"; fi\n"
            "for argument do\n"
            "    case \"$argument\" in\n"
            "        QA_DOCKER_DIAGNOSTIC=1|TINI_KILL_PROCESS_GROUP=1) export \"$argument\" ;;\n"
            "    esac\n"
            "done\n"
            "export SOURCE_DIR=. WORK_DIR=.\n"
            "export PATH=\"$PWD:$PATH\"\n"
            "exec sh docker/php/dev-entrypoint sh -c 'exit \"${LEAF_STATUS:-0}\"'\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        rsync = self.root / "rsync"
        rsync.write_text("#!/bin/sh\nexit \"${SYNC_STATUS:-0}\"\n", encoding="utf-8")
        rsync.chmod(0o755)
        checks = (
            CheckDefinition("validate-compose", preflight=True),
            CheckDefinition("lint-php82", ("work-php82",)),
        )
        cases = (
            ("LEAF_STATUS=1", 1, 1, "FAIL"),
            ("LEAF_STATUS=3", 2, 3, "ERROR"),
            ("LAUNCH_STATUS=1", 2, 2, "ERROR"),
            ("SYNC_STATUS=1", 2, 2, "ERROR"),
        )
        for environment, overall, leaf_status, classification in cases:
            with self.subTest(environment=environment), contextlib.redirect_stdout(io.StringIO()):
                command = ("make", f"DOCKER={wrapper}", f"DOCKER_COMPOSE=env {environment} {wrapper}")
                self.assertEqual(overall, QaRunner(self.root, 2, command, checks=checks).run())

                result = self._summary()["checks"][1]
                self.assertEqual(2, result["make_exit_code"])
                self.assertEqual(leaf_status, result["exit_code"])
                self.assertEqual(classification, result["status"])

        with contextlib.redirect_stdout(io.StringIO()):
            command = ("make", f"DOCKER={wrapper}", f"DOCKER_COMPOSE=env PREFLIGHT_STATUS=1 {wrapper}")
            self.assertEqual(1, QaRunner(self.root, 2, command, checks=checks).run())
        self.assertEqual(["FAIL", "SKIP"], self._summary_statuses())

        image_errors = (
            ("false", "single"),
            (str(wrapper), "missing"),
            (str(wrapper), "multiple"),
            (str(wrapper), "failed"),
        )
        for docker, image_list in image_errors:
            with self.subTest(docker=docker, image_list=image_list), contextlib.redirect_stdout(io.StringIO()):
                command = ("make", f"DOCKER={docker}", f"DOCKER_COMPOSE=env IMAGE_LIST={image_list} {wrapper}")
                self.assertEqual(2, QaRunner(self.root, 2, command, checks=checks).run())

                result = self._summary()["checks"][1]
                self.assertEqual("ERROR", result["status"])
                self.assertIsNone(result["exit_code"])
                self.assertIn("Invalid QA command result", result["result_error"])
                self.assertFalse((self.root / "var/qa/latest/02-lint-php82.status").exists())

        direct_run = subprocess.run(
            ("env", "LEAF_STATUS=1", str(wrapper), "run"),
            cwd=self.root, capture_output=True, timeout=5,
        )
        self.assertEqual(1, direct_run.returncode)

    def test_sigterm_to_public_make_interrupts_qa_and_stops_docker_child(self) -> None:
        self._copy_make_fixture()
        wrapper = self.root / "fake-docker"
        wrapper.write_text(
            f"#!{sys.executable}\n"
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "if sys.argv[1:] == ['config', '--images', 'php82']:\n"
            "    print('fixture-php82')\n"
            "    raise SystemExit(0)\n"
            "if sys.argv[1:] in (['image', 'inspect', 'fixture-php82'], ['config', '--quiet']):\n"
            "    raise SystemExit(0)\n"
            "Path('docker.pid').write_text(str(os.getpid()), encoding='ascii')\n"
            "time.sleep(15)\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        pid_file = self.root / "docker.pid"
        docker_pid = None
        command = ("make", f"DOCKER={wrapper}", f"DOCKER_COMPOSE={wrapper}", "QA_JOBS=1", "lint")
        with subprocess.Popen(
            command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process:
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and process.poll() is None:
                    if pid_file.exists() and (pid_text := pid_file.read_text(encoding="ascii")):
                        docker_pid = int(pid_text)
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(docker_pid, "Fake Docker did not start")

                process.send_signal(signal.SIGTERM)
                output, _ = process.communicate(timeout=10)

                self.assertIn(process.returncode, (-signal.SIGTERM, 143), output)
                summary = self._summary()
                self.assertEqual("INTERRUPTED", summary["overall_status"])
                self.assertEqual(143, summary["exit_code"])
                self.assertEqual(signal.SIGTERM, summary["interrupted_signal"])
                self.assertFalse(self._process_exists(docker_pid))
            finally:
                # Both process groups belong to the test and must be cleaned up on failure.
                if docker_pid is not None and self._process_exists(docker_pid):
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(os.getpgid(docker_pid), signal.SIGKILL)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=5)

    def _copy_make_fixture(self) -> None:
        project = Path(__file__).resolve().parents[3]
        for relative_path in ("Makefile", "docker/php/dev-entrypoint", "tools/qa/run-command", "tools/qa/runner.py"):
            destination = self.root / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((project / relative_path).read_bytes())

    def test_result_channel_rejects_missing_malformed_and_inconsistent_status(self) -> None:
        cases = (
            {"omit_marker": True},
            {"marker": "invalid"},
            {"marker": "256\n"},
            {"marker": "1\n", "exit": 0},
            {"marker": "0\n", "exit": 2},
            {"marker": "1\n2\n"},
        )
        for action in cases:
            with self.subTest(action=action):
                self._write_actions({"preflight": {}, "diagnostic": action})
                exit_code, output = self._run((PREFLIGHT, CheckDefinition("diagnostic")))
                self.assertEqual(2, exit_code)
                self.assertEqual(["PASS", "ERROR"], self._summary_statuses())
                self.assertIn("Invalid QA command result", output)

    def test_jobs_one_keeps_going_after_failure(self) -> None:
        checks = (PREFLIGHT, CheckDefinition("fails"), CheckDefinition("passes"))
        self._write_actions(
            {
                "preflight": {},
                "fails": {"exit": 1},
                "passes": {"event": "passes"},
            }
        )

        exit_code, _ = self._run(checks, jobs=1)

        self.assertEqual(1, exit_code)
        self.assertEqual(
            ["PASS", "FAIL", "PASS"],
            self._summary_statuses(),
        )
        self.assertIn("passes", (self.root / "events.log").read_text(encoding="utf-8"))

    def test_selected_batches_keep_going(self) -> None:
        runner = Path(__file__).resolve().parents[1] / "runner.py"
        for suite, first, last in (
            ("validate", "validate-composer-php82", "validate-composer-php86"),
            ("lint", "lint-php82", "lint-php86"),
            ("test", "test-php82", "test-qa-runner"),
            ("php86", "validate-composer-php86", "test-php86"),
        ):
            with self.subTest(suite=suite):
                actions = {check.name: {} for check in (*CHECKS, *PHP86_CHECKS)}
                actions[first] = {"exit": 1}
                self._write_actions(actions)
                result = subprocess.run(
                    (sys.executable, str(runner), "--root", str(self.root), "--suite", suite,
                     "--jobs", "1", "--make-command", f"{sys.executable} {self.helper}"),
                    capture_output=True, timeout=15,
                )
                self.assertEqual(1, result.returncode, result.stdout)
                self.assertEqual(last, self._summary_names()[-1])
                self.assertEqual("PASS", self._summary_statuses()[-1])
                self.assertNotIn("test-php82" if suite != "test" else "phpstan", self._summary_names())

    def test_declared_matrix_serializes_each_workspace(self) -> None:
        self.assertTrue(CHECKS[0].preflight)
        for task in ("validate-composer", "validate-platform", "lint", "test"):
            expected_lanes = ("php82", "php84", "php85")
            if task in ("validate-composer", "lint"):
                expected_lanes += ("php86",)

            expected_targets = tuple(f"{task}-{lane}" for lane in expected_lanes)
            actual_targets = tuple(
                definition.name
                for definition in CHECKS
                if definition.name.startswith(f"{task}-php") and definition.name != "test-php86-compat"
            )
            self.assertEqual(expected_targets, actual_targets)

        for definition in CHECKS[1:]:
            if definition.name == "test-qa-runner":
                self.assertEqual((), definition.resources)
            elif definition.name == "test-php86-compat":
                self.assertEqual(("work-php85",), definition.resources)
            elif definition.name in ("php-cs-fixer", "phpstan"):
                self.assertEqual(("work-php82",), definition.resources)
            else:
                self.assertEqual(("work-" + definition.name.rsplit("-", 1)[1],), definition.resources)
        self.assertNotIn("rector", [definition.name for definition in CHECKS])

    def test_different_resources_overlap(self) -> None:
        # Both checks must start before either can finish.
        checks = (
            PREFLIGHT,
            CheckDefinition("php84", ("work-php84",)),
            CheckDefinition("php82", ("work-php82",)),
        )
        self._write_actions(
            {
                "preflight": {},
                "php84": {"peer": "php82"},
                "php82": {"peer": "php84"},
            }
        )

        exit_code, _ = self._run(checks, jobs=2)

        self.assertEqual(0, exit_code)

    def test_same_resource_is_serialized(self) -> None:
        checks = (
            PREFLIGHT,
            CheckDefinition("first", ("work-php84",)),
            CheckDefinition("second", ("work-php84",)),
        )
        self._write_actions(
            {
                "preflight": {},
                "first": {"sleep": 0.2},
                "second": {"sleep": 0.2},
            }
        )

        started_at = time.monotonic()
        exit_code, _ = self._run(checks, jobs=2)

        self.assertEqual(0, exit_code)
        self.assertGreater(time.monotonic() - started_at, 0.38)

    def test_report_uses_declared_order_when_checks_finish_out_of_order(self) -> None:
        checks = (PREFLIGHT, CheckDefinition("slow"), CheckDefinition("fast"))
        self._write_actions(
            {
                "preflight": {},
                "slow": {"sleep": 0.15},
                "fast": {},
            }
        )

        exit_code, output = self._run(checks, jobs=2)

        self.assertEqual(0, exit_code)
        self.assertLess(output.index("slow"), output.index("fast"))
        self.assertEqual(["preflight", "slow", "fast"], self._summary_names())

    def test_failed_preflight_skips_diagnostics(self) -> None:
        checks = (PREFLIGHT, CheckDefinition("not-run"), CheckDefinition("host", requires_preflight=False))
        self._write_actions(
            {
                "preflight": {"exit": 1},
                "not-run": {"event": "unexpected"},
                "host": {"event": "host"},
            }
        )

        exit_code, _ = self._run(checks)

        self.assertEqual(1, exit_code)
        self.assertEqual(["FAIL", "SKIP", "PASS"], self._summary_statuses())
        self.assertTrue((self.root / "events.log").read_text(encoding="utf-8").startswith("host:"))

    def test_suite_lock_refuses_a_second_runner(self) -> None:
        self._write_actions({"preflight": {}})
        qa_directory = self.root / "var" / "qa"
        qa_directory.mkdir(parents=True)
        lock_file = (qa_directory / "qa.lock").open("a+", encoding="utf-8")
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            runner = self._runner((PREFLIGHT,))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(2, runner.run())
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()

    def test_failure_console_normalizes_short_raw_output_without_rewriting_log(self) -> None:
        log_path = self.root / "raw.log"
        raw_output = b"\x1b[31merror\x1b[0m\r\nnext\r\n"
        log_path.write_bytes(raw_output)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            QaRunner._print_log(log_path, expand=False)

        self.assertEqual(raw_output, log_path.read_bytes())
        self.assertIn("  error\n  next\n", output.getvalue())
        self.assertNotIn("\x1b", output.getvalue())

    def test_long_failure_console_uses_compact_head_and_tail(self) -> None:
        log_path = self.root / "long.log"
        log_path.write_text("\n".join(f"line-{index}" for index in range(121)), encoding="utf-8")

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            QaRunner._print_log(log_path, expand=False)

        rendered = output.getvalue()
        self.assertIn("line-0", rendered)
        self.assertIn("line-120", rendered)
        self.assertIn("lines omitted", rendered)
        self.assertNotIn("line-80\n", rendered)

    def test_verbose_long_failure_console_keeps_all_lines(self) -> None:
        log_path = self.root / "long.log"
        log_path.write_text("\n".join(f"line-{index}" for index in range(121)), encoding="utf-8")

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            QaRunner._print_log(log_path, expand=True)

        rendered = output.getvalue()
        self.assertIn("line-0", rendered)
        self.assertIn("line-80", rendered)
        self.assertIn("line-120", rendered)
        self.assertNotIn("lines omitted", rendered)

    def test_latest_artifacts_are_replaced_without_touching_parent_data(self) -> None:
        checks = (PREFLIGHT, CheckDefinition("passes"))
        self._write_actions({"preflight": {}, "passes": {"output": "raw\r\n"}})
        latest = self.root / "var" / "qa" / "latest"
        latest.mkdir(parents=True)
        (latest / "obsolete.log").write_text("obsolete", encoding="utf-8")
        (self.root / "var" / "unrelated.txt").write_text("keep", encoding="utf-8")

        exit_code, _ = self._run(checks)

        self.assertEqual(0, exit_code)
        self.assertFalse((latest / "obsolete.log").exists())
        self.assertTrue((latest / "01-preflight.log").exists())
        self.assertTrue((latest / "02-passes.log").exists())
        self.assertTrue((latest / "summary.json").exists())
        self.assertEqual(b"raw\r\n", (latest / "02-passes.log").read_bytes())
        self.assertEqual("keep", (self.root / "var" / "unrelated.txt").read_text(encoding="utf-8"))

    def test_clean_removes_only_latest_artifacts(self) -> None:
        latest = self.root / "var" / "qa" / "latest"
        latest.mkdir(parents=True)
        (latest / "summary.json").write_text("owned", encoding="utf-8")
        retained = self.root / "var" / "qa" / "retained.txt"
        retained.write_text("keep", encoding="utf-8")

        self.assertEqual(0, self._runner((PREFLIGHT,)).clean())

        self.assertFalse(latest.exists())
        self.assertEqual("keep", retained.read_text(encoding="utf-8"))
        self.assertTrue((self.root / "var" / "qa" / "qa.lock").exists())

    def test_error_has_precedence_over_failure(self) -> None:
        checks = (PREFLIGHT, CheckDefinition("fails"), CheckDefinition("errors"))
        self._write_actions(
            {"preflight": {}, "fails": {"exit": 1}, "errors": {"exit": 2}}
        )

        exit_code, _ = self._run(checks, jobs=1)

        self.assertEqual(2, exit_code)
        self.assertEqual(["PASS", "FAIL", "ERROR"], self._summary_statuses())

    def test_interrupt_terminates_child_process_group(self) -> None:
        checks = (PREFLIGHT, CheckDefinition("blocks"))
        self._write_actions(
            {"preflight": {}, "blocks": {"pid_file": "child.pid", "sleep": 30}}
        )
        pid_file = self.root / "child.pid"
        stopped = threading.Event()

        def interrupt_when_ready() -> None:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not stopped.is_set():
                if pid_file.exists() and pid_file.read_text(encoding="utf-8"):
                    break
                stopped.wait(0.01)
            if not stopped.is_set():
                os.kill(os.getpid(), signal.SIGINT)

        interrupt = threading.Thread(target=interrupt_when_ready)
        interrupt.start()
        try:
            exit_code, _ = self._run(checks)
        finally:
            stopped.set()
            interrupt.join()

        self.assertEqual(130, exit_code)
        child_pid = int(pid_file.read_text(encoding="utf-8"))
        child_survived = self._process_exists(child_pid)
        if child_survived:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)
        self.assertFalse(child_survived)

    def test_sigterm_has_documented_exit_code(self) -> None:
        runner = self._runner((PREFLIGHT,))
        runner.interrupted_signal = signal.SIGTERM

        self.assertEqual((143, "INTERRUPTED"), runner._result_outcome([]))

    def test_invalid_jobs_and_make_command_are_errors(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, QaRunner(self.root, 0, (sys.executable,), checks=(PREFLIGHT,)).run())
            self.assertEqual(2, QaRunner(self.root, 1, ("missing-make-command",), checks=(PREFLIGHT,)).run())

    def _runner(self, checks: tuple[CheckDefinition, ...]) -> QaRunner:
        return QaRunner(self.root, 2, (sys.executable, str(self.helper)), checks=checks)

    def _run(self, checks: tuple[CheckDefinition, ...], jobs: int = 2) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = QaRunner(
                self.root,
                jobs,
                (sys.executable, str(self.helper)),
                checks=checks,
            ).run()
        return exit_code, output.getvalue()

    def _write_actions(self, actions: dict[str, object]) -> None:
        (self.root / "actions.json").write_text(json.dumps(actions), encoding="utf-8")

    def _summary(self) -> dict[str, object]:
        return json.loads(
            (self.root / "var" / "qa" / "latest" / "summary.json").read_text(encoding="utf-8")
        )

    def _summary_statuses(self) -> list[str]:
        return [str(check["status"]) for check in self._summary()["checks"]]

    def _summary_names(self) -> list[str]:
        return [str(check["name"]) for check in self._summary()["checks"]]

    @staticmethod
    def _process_exists(process_id: int) -> bool:
        for _ in range(50):
            result = subprocess.run(("ps", "-o", "stat=", "-p", str(process_id)), capture_output=True, timeout=2)
            if not result.stdout.strip() or result.stdout.lstrip().startswith(b"Z"):
                return False
            time.sleep(0.02)
        return True


if __name__ == "__main__":
    unittest.main()
