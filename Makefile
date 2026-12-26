.DEFAULT_GOAL := help

# The QA runner coordinates independent workspaces.
.NOTPARALLEL:
FULL_PHP_LANES := 82 84 85
PHP_LANES := $(FULL_PHP_LANES) 86
DOCKER ?= docker
DOCKER_COMPOSE ?= $(DOCKER) compose
UID ?= $(shell id -u)
GID ?= $(shell id -g)
PYTHON ?= python3
QA_JOBS ?= 2
QA_MAKE_COMMAND ?= $(MAKE)
QA_VERBOSE = $(if $(filter 1 true yes,$(VERBOSE)),--verbose)
QA_RUNNER = $(PYTHON) -B tools/qa/runner.py --jobs "$(QA_JOBS)" --make-command "$(QA_MAKE_COMMAND)" $(QA_VERBOSE)
ARGS ?=

# Only the QA runner requests raw recipe exit codes.
QA_COMMAND = $(if $(QA_RESULT_FILE),sh tools/qa/run-command)
DOCKER_ENV = UID=$(UID) GID=$(GID)
COMPOSE = $(DOCKER_ENV) $(QA_COMMAND) $(DOCKER_COMPOSE)
QA_DOCKER_COMMAND = $(if $(QA_RESULT_FILE),$(QA_COMMAND) --docker-run)
QA_DOCKER_OPTIONS = $(if $(QA_RESULT_FILE),-e QA_DOCKER_DIAGNOSTIC=1 -e TINI_KILL_PROCESS_GROUP=1)
RUN = $(DOCKER_ENV) $(QA_DOCKER_COMMAND) $(DOCKER_COMPOSE) run --pull never --rm --no-deps $(QA_DOCKER_OPTIONS)
COMPOSER_OPTIONS := --no-interaction --no-progress --prefer-dist

help: ## Show development targets (PHP suffixes: 82, 84, 85, 86).
	@awk -F ' *## *' '/^[a-zA-Z0-9][a-zA-Z0-9_-]*:.*##/ { \
		split($$1, target, ":"); printf "%-32s %s\n", target[1], $$2 \
	} /^\$$\(addprefix .*\): .*-php%:.*##/ { \
		split($$1, target, ":"); sub(/%/, "<version>", target[2]); sub(/^ +/, "", target[2]); \
		printf "%-32s %s\n", target[2], $$2 \
	}' $(MAKEFILE_LIST)

setup: ## Build images and install dependencies for PHP 8.2, 8.4 and 8.5.
	$(MAKE) build
	$(MAKE) install

validate: ## Validate Compose, Composer metadata, and installed dependency platforms.
	@exec $(QA_RUNNER) --suite validate

lint: ## Check PHP syntax on all versions, plus coding standards and static analysis on PHP 8.2.
	@exec $(QA_RUNNER) --suite lint

test: ## Run PHPUnit on supported lanes, PHP 8.6 compatibility, and host QA runner tests.
	@exec $(QA_RUNNER) --suite test

check: test ## Alias for test.

qa: ## Run bounded keep-going diagnostics and preserve raw logs.
	@exec $(QA_RUNNER)

qa-php86: ## Run strict PHP 8.6 checks after install-php86.
	@exec $(QA_RUNNER) --suite php86

test-php86-compat: require-image-php86 ## Exercise PHPUnit on PHP 8.6 with dependencies installed on PHP 8.5.
	$(RUN) -T php86-compat sh tools/php-quality/test-php86-compat $(ARGS)

build: $(addprefix build-php,$(PHP_LANES)) ## Build the four PHP CLI images.

build-pull: ## Refresh base images and rebuild the PHP CLI images.
	$(COMPOSE) build --pull $(addprefix php,$(PHP_LANES))

install: $(addprefix install-php,$(FULL_PHP_LANES)) ## Install dependencies on PHP 8.2, 8.4 and 8.5.

validate-compose: ## Validate the Compose model without printing configuration.
	$(COMPOSE) config --quiet

php-cs-fixer: require-image-php82 ## Check PHP coding style on PHP 8.2.
	$(RUN) -T php82 sh tools/php-quality/php-cs-fixer

phpstan: require-image-php82 ## Run static analysis on PHP 8.2.
	$(RUN) -T php82 sh tools/php-quality/phpstan

audit: require-image-php82 ## Audit locked dependencies for security advisories (network required).
	$(RUN) -T php82 composer audit --locked

outdated: require-image-php82 ## Report outdated direct dependencies (network required).
	$(RUN) -T php82 composer outdated --direct --locked

test-qa-runner: ## Test host QA scheduling, logs, and shutdown behavior.
	$(QA_COMMAND) $(PYTHON) -B -m unittest discover -s tools/qa/tests -v

shell: shell-php82 ## Open the primary runtime shell.

clean: ## Remove only the owned QA latest artifacts under its lock.
	@$(PYTHON) -B tools/qa/runner.py --clean

$(addprefix build-php,$(PHP_LANES)): build-php%: ## Build the selected PHP CLI image.
	$(COMPOSE) build php$*

$(addprefix install-php,$(PHP_LANES)): install-php%: require-image-php% ## Install dependencies.
	$(RUN) -T php$* composer install $(COMPOSER_OPTIONS)

$(addprefix update-php,$(PHP_LANES)): update-php%: require-image-php% ## Refresh dependencies in the selected workspace.
	$(RUN) -T php$* composer update $(COMPOSER_OPTIONS)

$(addprefix validate-composer-php,$(PHP_LANES)): validate-composer-php%: require-image-php% ## Check metadata and lock.
	$(RUN) -T php$* composer validate --strict --no-check-publish

$(addprefix validate-platform-php,$(PHP_LANES)): validate-platform-php%: require-image-php% ## Check installed platform.
	$(RUN) -T php$* sh -c 'test -f vendor/autoload.php || { echo "Run make install-php$* first." >&2; exit 2; }; \
		exec composer check-platform-reqs'

$(addprefix lint-php,$(PHP_LANES)): lint-php%: require-image-php% ## Parse owned PHP files in the selected runtime.
	$(RUN) -T php$* php-lint

$(addprefix test-php,$(PHP_LANES)): test-php%: require-image-php% ## Run PHPUnit in the selected runtime (accepts ARGS).
	$(RUN) -T php$* sh -c 'test -x vendor/bin/phpunit || { echo "Run make install-php$* first." >&2; exit 2; }; \
		exec vendor/bin/phpunit --configuration phpunit.xml.dist --fail-on-deprecation --fail-on-warning "$$@"' sh $(ARGS)

$(addprefix shell-php,$(PHP_LANES)): shell-php%: require-image-php% ## Open the selected runtime shell.
	$(RUN) php$* bash

$(addprefix require-image-php,$(PHP_LANES)): require-image-php%:
	@image=$$($(DOCKER_ENV) $(DOCKER_COMPOSE) config --images php$*) || exit 2; \
	case "$$image" in \
		''|*[[:space:]]*) echo "Expected one image for php$* from Compose." >&2; exit 2 ;; \
	esac; \
	$(DOCKER) image inspect "$$image" >/dev/null 2>&1 || { \
		echo "Image for php$* unavailable; run make build-php$* or make setup first." >&2; exit 2; }

.PHONY: help setup validate lint test check qa build build-pull install validate-compose qa-php86 test-php86-compat
.PHONY: php-cs-fixer phpstan audit outdated test-qa-runner shell clean
.PHONY: $(foreach task,build install update validate-composer validate-platform lint test shell require-image, \
	$(addprefix $(task)-php,$(PHP_LANES)))
