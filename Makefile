PYTHON := .venv/bin/python
PYTEST := $(PYTHON) -m pytest
RUFF   := .venv/bin/ruff
SYSTEM_PYTHON ?= python3
LIVE_PROVIDER ?=
LIVE_NODEIDS ?=
LIVE_NODEIDS_FILE ?=
LIVE_WORKERS ?= 1
LIVE_REQUIRE_LLM_TRACES ?= 0
LIVE_EXPECTED_MODEL ?=
LIVE_EXPECTED_TRANSPORT ?=
LIVE_EXPECTED_REASONING_EFFORT ?=
LIVE_PYTEST_ARGS ?=
ANSIBLE_PLAYBOOK ?= ansible-playbook
ANSIBLE_GALAXY ?= ansible-galaxy
MOLECULE ?= molecule

# ── Environment ─────────────────────────────────────────
.PHONY: bootstrap venv venv-recreate deps-upgrade

bootstrap: venv              ## Create/update the editable development environment

venv:                        ## Idempotently create .venv and install development dependencies
	@test -x .venv/bin/python || $(SYSTEM_PYTHON) -m venv .venv
	.venv/bin/python -m pip install --upgrade pip
	.venv/bin/python -m pip install -e ".[dev]"

venv-recreate:               ## Delete exactly .venv, recreate it, and install dependencies
	@test "$(abspath .venv)" = "$(CURDIR)/.venv"
	@if test -d "$(CURDIR)/.venv"; then find "$(CURDIR)/.venv" -depth -delete; fi
	$(MAKE) venv

deps-upgrade: venv           ## Upgrade all direct and transitive development dependencies
	.venv/bin/python -m pip install --upgrade --upgrade-strategy eager -e ".[dev]"
	.venv/bin/python -m pip check

# ── Linting ──────────────────────────────────────────────
.PHONY: lint lint-fix format

lint:                          ## Run ruff linter (check only)
	$(RUFF) check src/ tests/

lint-fix:                      ## Run ruff linter with auto-fix
	$(RUFF) check --fix src/ tests/

format:                        ## Run ruff formatter
	$(RUFF) format src/ tests/

format-check:                  ## Check formatting without changing files
	$(RUFF) format --check src/ tests/

# ── Tests ────────────────────────────────────────────────
.PHONY: test test-unit test-integration test-codex prompt-inventory prompt-eval-offline

test-unit:                     ## Run unit tests
	$(PYTEST) tests/unit -x -v

test-integration:              ## Run integration tests (16 parallel workers)
	$(PYTEST) tests/integration -x -v -n 16 --dist=load

test: test-unit test-integration  ## Run unit + integration tests

test-codex:                   ## Run focused offline Codex provider and wiring tests
	$(PYTEST) \
		tests/unit/test_llm_codex_client.py \
		tests/unit/test_service_repo_llm_provider_state.py \
		tests/unit/test_service_migrations.py \
		tests/unit/test_config_settings.py \
		tests/unit/test_bot_app.py \
		tests/unit/test_live_codex_isolation.py \
		tests/unit/test_live_llm_spies.py \
		tests/unit/test_live_parallel_support.py \
		-x -v

prompt-inventory:             ## Print the current prompt/runtime inventory as JSON
	$(PYTHON) -m yki.llm.prompt_inventory

prompt-eval-offline:          ## Run deterministic prompt evals (never calls a provider)
	$(PYTHON) -m yki.tools.prompt_eval

# ── Live acceptance ──────────────────────────────────────
.PHONY: live

live:                         ## Run a live subset; set LIVE_PROVIDER and LIVE_NODEIDS or LIVE_NODEIDS_FILE
	LIVE_PROVIDER="$(LIVE_PROVIDER)" \
	LIVE_NODEIDS="$(LIVE_NODEIDS)" \
	LIVE_NODEIDS_FILE="$(LIVE_NODEIDS_FILE)" \
	LIVE_WORKERS="$(LIVE_WORKERS)" \
	LIVE_REQUIRE_LLM_TRACES="$(LIVE_REQUIRE_LLM_TRACES)" \
	LIVE_EXPECTED_MODEL="$(LIVE_EXPECTED_MODEL)" \
	LIVE_EXPECTED_TRANSPORT="$(LIVE_EXPECTED_TRANSPORT)" \
	LIVE_EXPECTED_REASONING_EFFORT="$(LIVE_EXPECTED_REASONING_EFFORT)" \
	LIVE_PYTEST_ARGS="$(LIVE_PYTEST_ARGS)" \
	./scripts/run_live.sh

# ── Deployment ------------------------------------------------------
.PHONY: ansible-collections ansible-syntax ansible-check ansible-deploy molecule-test

ansible-collections:          ## Install the deployment's required Ansible collections
	$(ANSIBLE_GALAXY) collection install --requirements-file ansible/requirements.yml

ansible-syntax:               ## Syntax-check the deployment playbook
	cd ansible && $(ANSIBLE_PLAYBOOK) deploy.yml --syntax-check

ansible-check:                ## Run the deployment playbook in check mode
	cd ansible && $(ANSIBLE_PLAYBOOK) deploy.yml --check --diff

ansible-deploy:               ## Deploy with the checked-in inventory and ansible.cfg
	cd ansible && $(ANSIBLE_PLAYBOOK) deploy.yml

molecule-test:               ## Run the role's Podman-in-Podman Molecule scenario
	$(MAKE) -C ansible/roles/yki_hack/molecule \
		MOLECULE="$(MOLECULE)" default-podman-test

# ── Coverage ─────────────────────────────────────────────
.PHONY: coverage coverage-html coverage-report coverage-xml

coverage:                      ## Run tests with coverage (terminal report)
	$(PYTEST) tests/unit tests/integration -v -n 16 --dist=load \
		--cov=yki --cov-branch --cov-report=term-missing

coverage-html:                 ## Run tests with coverage + HTML report
	$(PYTEST) tests/unit tests/integration -v -n 16 --dist=load \
		--cov=yki --cov-branch \
		--cov-report=term-missing \
		--cov-report=html
	@echo "Coverage report: htmlcov/index.html"

coverage-xml:                  ## Run tests with coverage + XML report (for CI)
	$(PYTEST) tests/unit tests/integration -v -n 16 --dist=load \
		--cov=yki --cov-branch \
		--cov-report=term-missing \
		--cov-report=xml

coverage-report:               ## Show coverage report from last run (no re-run)
	$(PYTHON) -m coverage report --show-missing
	$(PYTHON) -m coverage html
	@echo "Coverage report: htmlcov/index.html"

# ── Combined ─────────────────────────────────────────────
.PHONY: check all clean

check: lint format-check       ## Run all checks (lint + format)

all: check test                ## Run checks + tests

clean:                         ## Remove coverage artifacts
	rm -rf htmlcov .coverage coverage.xml
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

# ── Help ─────────────────────────────────────────────────
.PHONY: help
help:                          ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

.DEFAULT_GOAL := help
