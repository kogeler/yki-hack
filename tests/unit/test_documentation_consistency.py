"""Guards that keep current documentation aligned with executable metadata."""

from __future__ import annotations

import json
import re
import tomllib
from importlib.metadata import version as package_version
from pathlib import Path

import yaml

from tests.conftest import LIVE_ENV_ALLOWLIST
from yki.bot.handlers import AVAILABLE_COMMANDS
from yki.config import Settings
from yki.core.lemma_form_catalog import CEFR_LEVEL_ORDER, LemmaFormCatalog
from yki.core.themes import ThemeCatalog
from yki.db.llm_trace_migrations import LLM_TRACE_SCHEMA_VERSION
from yki.db.migrations import SCHEMA_VERSION
from yki.db.service_migrations import SERVICE_SCHEMA_VERSION
from yki.db.shared_inventory_migrations import SHARED_INVENTORY_SCHEMA_VERSION
from yki.defaults import (
    DEFAULT_FORM_STAGE_ACTIVITY_GAPS,
    DEFAULT_FORM_STAGE_DAY_GAPS,
    DEFAULT_FORM_STAGE_ESCAPE_ACTIVITY_GAPS,
    DEFAULT_FORM_STAGE_ESCAPE_DAY_GAPS,
    DEFAULT_FORM_STAGE_OPEN_DAY_GAPS,
    DEFAULT_FORM_STARVATION_DAYS,
    DEFAULT_FORM_STARVATION_NOVEL_DECISIONS,
    DEFAULT_GOOGLE_TEXT_MODEL,
    DEFAULT_HARD_OVERDUE_REVIEW_DAYS,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_MAX_CONSECUTIVE_KNOWN_FORMS,
    DEFAULT_MAX_FORM_DEBT,
    DEFAULT_REVIEW_HEAVY_BACKLOG,
    DEFAULT_REVIEW_MEDIUM_BACKLOG,
    DEFAULT_STT_MODEL,
    DEFAULT_TEXT_MODEL,
    DEFAULT_TTS_MODEL,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOC_ROOT = PROJECT_ROOT / "doc"
CONTRACT_ROOT = DOC_ROOT / "contracts"
DECISION_ROOT = DOC_ROOT / "design" / "decisions"
HISTORY_ROOT = DOC_ROOT / "history"
HISTORICAL_PLANS_ROOT = HISTORY_ROOT / "plans"
AGENT_HANDBOOK = DOC_ROOT / "agents" / "handbook.md"
DEVELOPMENT_GUIDE = DOC_ROOT / "development" / "guide.md"
PROMPT_EVAL_SPEC = CONTRACT_ROOT / "prompt-evaluation.md"
ACTIVE_DOCS = tuple(
    sorted(path for path in DOC_ROOT.rglob("*.md") if HISTORY_ROOT not in path.parents)
)
CURRENT_DOCS = (
    PROJECT_ROOT / "README.md",
    PROJECT_ROOT / "AGENTS.md",
    *ACTIVE_DOCS,
    PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "AGENTS.md",
)
CONTRACT_FILES = {
    "LF": CONTRACT_ROOT / "learner-flow.md",
    "LC": CONTRACT_ROOT / "llm-content.md",
    "S": CONTRACT_ROOT / "storage.md",
    "P": CONTRACT_ROOT / "shared-supply.md",
    "C": CONTRACT_ROOT / "observability.md",
    "LT": CONTRACT_ROOT / "live-testing.md",
}


def test_root_entrypoints_are_minimal_and_route_to_canonical_docs() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    agents = (PROJECT_ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert len(readme.splitlines()) <= 60
    assert len(agents.splitlines()) <= 80
    assert "doc/README.md" in readme
    assert "doc/user/README.md" in readme
    assert "doc/development/guide.md" in readme
    assert "doc/agents/README.md" in agents
    assert "doc/contracts/README.md" in agents
    assert "doc/runbooks/README.md" in agents
    assert "## 5. Configuration" not in agents
    assert "## Makefile" not in readme


def test_markdown_documentation_is_centralized_under_doc() -> None:
    allowed_outside_doc = {
        Path("README.md"),
        Path("AGENTS.md"),
        Path("ansible/roles/yki_hack/AGENTS.md"),
    }
    ignored_roots = {".venv", ".pytest_cache", "temp"}
    outside_doc = {
        path.relative_to(PROJECT_ROOT)
        for path in PROJECT_ROOT.rglob("*.md")
        if path.relative_to(PROJECT_ROOT).parts[0] not in ignored_roots | {"doc"}
    }

    assert outside_doc == allowed_outside_doc


def test_documentation_hub_exposes_each_authoritative_section() -> None:
    hub = (DOC_ROOT / "README.md").read_text(encoding="utf-8")
    for relative_path in (
        "user/README.md",
        "agents/README.md",
        "development/README.md",
        "contracts/README.md",
        "design/README.md",
        "runbooks/README.md",
        "reference/README.md",
        "history/README.md",
    ):
        assert f"]({relative_path})" in hub


RUNTIME_TECHNOLOGY_ROWS = {
    "python-telegram-bot[ext]": ("Telegram SDK", "python-telegram-bot[ext]"),
    "openai": ("OpenAI API", "openai"),
    "openai-codex": ("Codex SDK", "openai-codex"),
    "google-genai": ("Google Batch API", "google-genai"),
    "google-cloud-storage": ("Google Cloud Storage", "google-cloud-storage"),
    "google-auth": ("Google auth", "google-auth"),
    "requests": ("OAuth transport", "requests"),
    "aiosqlite": ("Async DB", "aiosqlite"),
    "httpx": ("HTTP client", "httpx"),
    "pydantic": ("Validation", "pydantic"),
    "pydantic-settings": ("Configuration", "pydantic-settings"),
    "PyYAML": ("YAML parsing", "PyYAML"),
}


def _environment_names(text: str) -> set[str]:
    return set(re.findall(r"\bYKI_[A-Z0-9_]+\b", text))


def _setting_environment_names() -> set[str]:
    return {f"YKI_{field_name.upper()}" for field_name in Settings.model_fields}


def _runtime_requirement_lines() -> list[str]:
    return [
        line.strip()
        for line in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _split_requirement(requirement: str) -> tuple[str, str, str]:
    match = re.fullmatch(r"([^>=]+)(>=|==)(.+)", requirement)
    assert match is not None, requirement
    return match.group(1), match.group(2), match.group(3)


def _schema_table_names(path: Path) -> set[str]:
    return set(
        re.findall(
            r"^CREATE TABLE(?: IF NOT EXISTS)? ([a-z_][a-z0-9_]*)\b",
            path.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    )


def _documented_settings_rows() -> list[tuple[str, str]]:
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    section = agents.split("## 5. Configuration", maxsplit=1)[1].split(
        "## 6. Environment Setup", maxsplit=1
    )[0]
    return re.findall(
        r"^\| `(YKI_[A-Z0-9_]+)` \| [^|]+ \| `([^`]*)` \|",
        section,
        re.MULTILINE,
    )


def _format_settings_default(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, Path):
        try:
            return f"<project_root>/{value.relative_to(PROJECT_ROOT).as_posix()}"
        except ValueError:
            return value.as_posix()
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _contract_definitions() -> dict[str, Path]:
    definitions: dict[str, Path] = {}
    pattern = re.compile(r"^- `([A-Z]+\d+[a-z]?)`:", re.MULTILINE)
    for expected_prefix, path in CONTRACT_FILES.items():
        identifiers = pattern.findall(path.read_text(encoding="utf-8"))
        assert identifiers, path.name
        assert len(identifiers) == len(set(identifiers)), path.name
        assert all(re.match(rf"^{expected_prefix}\d+[a-z]?$", item) for item in identifiers)
        ordering = [
            (
                int(re.search(r"\d+", item).group()),
                re.search(r"[a-z]$", item).group() if re.search(r"[a-z]$", item) else "",
            )
            for item in identifiers
        ]
        assert ordering == sorted(ordering), path.name
        base_numbers = {int(re.search(r"\d+", item).group()) for item in identifiers}
        assert base_numbers == set(range(1, max(base_numbers) + 1)), path.name
        for identifier in identifiers:
            assert identifier not in definitions, identifier
            definitions[identifier] = path
    return definitions


def test_runtime_requirements_match_project_direct_dependencies() -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert _runtime_requirement_lines() == project["project"]["dependencies"]


def test_agents_technology_versions_match_project_metadata() -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    section = agents.split("## 3. Technology Stack", maxsplit=1)[1].split(
        "## 4. Project Structure", maxsplit=1
    )[0]

    python_version = project["project"]["requires-python"].replace(">=", ">= ", 1)
    assert f"| Language | Python | {python_version} |" in section
    for requirement in project["project"]["dependencies"]:
        package, operator, version = _split_requirement(requirement)
        component, technology = RUNTIME_TECHNOLOGY_ROWS[package]
        assert f"| {component} | {technology} | {operator} {version} |" in section

    dev_versions = dict(
        (package, version)
        for requirement in project["project"]["optional-dependencies"]["dev"]
        for package, _operator, version in [_split_requirement(requirement)]
    )
    testing_versions = " / ".join(
        f">= {dev_versions[package]}"
        for package in ("pytest", "pytest-asyncio", "pytest-xdist", "pytest-cov")
    )
    assert (
        f"| Testing | pytest + pytest-asyncio + pytest-xdist + pytest-cov | {testing_versions} |"
    ) in section
    assert f"| HTTP mocking | respx | >= {dev_versions['respx']} |" in section
    assert f"| Linter | ruff | >= {dev_versions['ruff']} |" in section


def test_readme_tech_stack_names_all_direct_dependencies() -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    section = readme.split("## Tech Stack", maxsplit=1)[1].split("## Quick Start", maxsplit=1)[0]
    packages = {
        _split_requirement(requirement)[0]
        for group in (
            project["project"]["dependencies"],
            project["project"]["optional-dependencies"]["dev"],
        )
        for requirement in group
    }
    assert all(f"`{package}`" in section for package in packages)


def test_env_example_and_agents_configuration_cover_exact_settings_surface() -> None:
    expected = _setting_environment_names()
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    configuration_section = agents.split("## 5. Configuration", maxsplit=1)[1].split(
        "## 6. Environment Setup", maxsplit=1
    )[0]

    assert _environment_names(env_example) == expected
    assert _environment_names(configuration_section) == expected


def test_agents_configuration_defaults_match_settings_model() -> None:
    rows = _documented_settings_rows()
    documented = {
        environment_name.removeprefix("YKI_").lower(): default
        for environment_name, default in rows
    }
    expected = {
        name: _format_settings_default(field.get_default(call_default_factory=True))
        for name, field in Settings.model_fields.items()
    }
    assert len(rows) == len(documented), "Duplicate settings rows in AGENTS.md"
    assert documented == expected


def test_documented_provider_defaults_and_schema_versions_are_current() -> None:
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    llm_contract = CONTRACT_FILES["LC"].read_text(encoding="utf-8")
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    storage = CONTRACT_FILES["S"].read_text(encoding="utf-8")

    assert f"`YKI_LLM_PROVIDER` (default: `{DEFAULT_LLM_PROVIDER}`)" in readme
    assert f"`YKI_TEXT_MODEL` (default: `{DEFAULT_TEXT_MODEL}`)" in readme
    assert f"`YKI_STT_MODEL` (default: `{DEFAULT_STT_MODEL}`)" in readme
    assert f"`YKI_TTS_MODEL` (default: `{DEFAULT_TTS_MODEL}`)" in readme
    assert DEFAULT_GOOGLE_TEXT_MODEL in readme
    assert f"YKI_GOOGLE_TEXT_MODEL={DEFAULT_GOOGLE_TEXT_MODEL}" in env_example
    assert f"`{DEFAULT_GOOGLE_TEXT_MODEL}`" in llm_contract
    assert f'| `YKI_LLM_PROVIDER` | str | `"{DEFAULT_LLM_PROVIDER}"` |' in agents
    assert f'| `YKI_TEXT_MODEL` | str | `"{DEFAULT_TEXT_MODEL}"` |' in agents
    assert f'| `YKI_STT_MODEL` | str | `"{DEFAULT_STT_MODEL}"` |' in agents
    assert f'| `YKI_TTS_MODEL` | str | `"{DEFAULT_TTS_MODEL}"` |' in agents
    assert f"`schema_version = {SCHEMA_VERSION}`" in storage
    assert f"`schema_version = {SHARED_INVENTORY_SCHEMA_VERSION}`" in storage
    assert f"`schema_version = {SERVICE_SCHEMA_VERSION}`" in storage
    assert f"`schema_version = {LLM_TRACE_SCHEMA_VERSION}`" in storage


def test_current_runbook_avoids_dated_live_counts_and_stale_codex_serialization() -> None:
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    test_structure = agents.split("## 12. Test Structure and Naming", maxsplit=1)[1].split(
        "## 13. Operational Notes", maxsplit=1
    )[0]

    assert re.search(r"\bcurrently has \d+ collected nodeids\b", test_structure, re.I) is None
    assert "single persistent service thread" not in agents
    assert "fresh independent threads per attempt and may execute concurrently" in agents
    assert "LIVE_PROVIDER=google \\\n  LIVE_NODEIDS=tests/live" not in agents
    assert "Never run D5 for Codex/Korp" in agents


def test_provider_attempt_docs_describe_mutable_lifecycle_rows_not_append_only_logs() -> None:
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    llm_contract = CONTRACT_FILES["LC"].read_text(encoding="utf-8")
    storage = CONTRACT_FILES["S"].read_text(encoding="utf-8")
    observability = CONTRACT_FILES["C"].read_text(encoding="utf-8")
    lifecycle_adr = (DECISION_ROOT / "0001-codex-instruction-and-thread-lifecycle.md").read_text(
        encoding="utf-8"
    )

    assert "append-only Codex provider-attempt" not in readme
    assert "append-only provider-attempt audit row" not in llm_contract
    assert "archives the thread best-effort" not in llm_contract
    assert "`llm_provider_thread_attempts` is an append-only" not in storage
    assert "append-only during ordinary generation" not in lifecycle_adr
    assert "durable lifecycle registry, not an append-only log" in " ".join(storage.split())
    normalized_adr = " ".join(lifecycle_adr.split())
    assert "attempts to insert one row with a unique attempt/thread ID in `started` state" in (
        normalized_adr
    )
    assert "A lifecycle-row insertion failure after thread creation also has no durable row" in (
        normalized_adr
    )
    normalized_storage = " ".join(storage.split())
    assert "the adapter attempts to insert a row" in normalized_storage
    assert "does not leave a partial registry entry" in normalized_storage
    assert "when thread creation succeeds, a new thread" in " ".join(observability.split())
    normalized_llm = " ".join(llm_contract.split())
    assert "Archive failure makes the attempt a non-retryable `provider_error`" in normalized_llm
    assert "does not create another fresh thread" in normalized_llm


def test_provider_continuity_docs_distinguish_codex_openai_and_google() -> None:
    continuity = (
        "codex:fresh_thread_per_attempt;"
        "openai:caller_managed_explicit_response_chaining;"
        "google:stateless"
    )
    llm_contract = CONTRACT_FILES["LC"].read_text(encoding="utf-8")
    observability = CONTRACT_FILES["C"].read_text(encoding="utf-8")
    live = CONTRACT_FILES["LT"].read_text(encoding="utf-8")

    assert continuity in llm_contract
    assert continuity in observability
    assert "Every successful live attempt must archive the thread" in live
    assert "initial lifecycle-row insert fails" in " ".join(live.split())


def test_legacy_provider_hardening_docs_match_fail_closed_runtime_contract() -> None:
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    llm = CONTRACT_FILES["LC"].read_text(encoding="utf-8")
    prefetch = CONTRACT_FILES["P"].read_text(encoding="utf-8")
    observability = CONTRACT_FILES["C"].read_text(encoding="utf-8")
    live = CONTRACT_FILES["LT"].read_text(encoding="utf-8")

    normalized_agents = " ".join(agents.split())
    normalized_readme = " ".join(readme.split())
    normalized_llm = " ".join(llm.split())
    normalized_prefetch = " ".join(prefetch.split())
    normalized_observability = " ".join(observability.split())
    normalized_live = " ".join(live.split())
    openai_terminal = normalized_llm.split("- `LC19b`:", maxsplit=1)[1].split(
        "- `LC19c`:", maxsplit=1
    )[0]
    google_terminal = normalized_llm.split("- `LC19c`:", maxsplit=1)[1].split(
        "- `LC20`:", maxsplit=1
    )[0]

    assert "Raw provider JSON, not an SDK-coerced Pydantic object" in normalized_agents
    assert "MAX_TOKENS triggers the token-budget retry path" not in normalized_agents
    assert "`MAX_TOKENS` is a typed terminal output error" in normalized_agents
    assert "Google is stateless" in normalized_readme
    assert "adapter accepts only `provider_default` (resolved to online)" in normalized_llm
    assert "Every direct OpenAI or Google structured call is PromptSpec-attested" in normalized_llm
    assert "SDK-parsed object alone cannot authorize publication" in normalized_llm
    assert "unexpected tool/function calls" in normalized_llm
    assert "ContentFilterFinishReasonError" not in openai_terminal
    assert "LengthFinishReasonError" not in openai_terminal
    assert "`ContentFilterFinishReasonError` maps to a non-retryable `refused`" in google_terminal
    assert "`LengthFinishReasonError` may use only the same bounded" in google_terminal
    assert "exact strict response schema derived from the active PromptSpec" in normalized_prefetch
    assert "`LLMBatchOutputUnparseableError`" in normalized_prefetch
    assert "`BatchOutputMissingError`" in normalized_prefetch
    assert "`BatchEchoMismatchError`" in normalized_prefetch
    assert "re-attests the reconstructed full request echo" in normalized_prefetch
    assert "exactly one logical trace-recording attempt" in normalized_observability
    assert "one terminal `batch_single` trace" in normalized_observability
    assert "transient resume failure does not consume or occupy" in normalized_observability
    assert (
        "Every prompt-backed Codex, direct OpenAI, and Google result trace"
        in normalized_observability
    )
    assert (
        "checkpoint is not required or invented for learner feedback" in normalized_observability
    )
    assert "external Gemini compatibility remains unclaimed" in normalized_live
    assert "Google/Vertex live execution is explicitly prohibited" in normalized_live


def test_active_learner_flow_adr_matches_strict_binary_feedback_fields() -> None:
    adr = (DECISION_ROOT / "0005-established-learner-flow-compatibility.md").read_text(
        encoding="utf-8"
    )
    normalized = " ".join(adr.split())

    assert "feedback with an optional correction and Russian explanation" not in normalized
    assert "incorrect feedback requires both a complete Finnish correction" in normalized


def test_prompt_eval_spec_matches_optional_unpromoted_reviewer_roster() -> None:
    spec = PROMPT_EVAL_SPEC.read_text(encoding="utf-8")
    fixture = json.loads(
        (PROJECT_ROOT / "tests" / "fixtures" / "prompt_evals" / "v5" / "suite.json").read_text(
            encoding="utf-8"
        )
    )

    assert not fixture.get("reviewers")
    assert "an optional pseudonymous `reviewers` roster" in spec
    assert "pilot omits it because no human review is claimed yet" in " ".join(spec.split())
    assert "needs no additional between-session confirmation" not in spec
    assert "Recorded hard-policy live evidence" in " ".join(spec.split())


def test_linguistic_review_record_matches_current_catalog_inventory() -> None:
    record = (DOC_ROOT / "design" / "linguistics" / "lemma-form-catalog-v3-review.md").read_text(
        encoding="utf-8"
    )
    catalog = LemmaFormCatalog.load()
    slots = [slot for forms in catalog.lemma_forms.values() for slot in forms]

    assert f"Catalog signature: `{catalog.catalog_content_signature}`" in record
    assert f"its {len(slots)} active slots" in record
    for lemma_type, forms in catalog.lemma_forms.items():
        counts = " / ".join(
            str(catalog.get_projection(lemma_type, level, "yki").desired_count)
            for level in CEFR_LEVEL_ORDER
        )
        assert f"| `{lemma_type}` | {len(forms)} | {counts} |" in record

    synthetic = sum(slot.surface_shape == "synthetic" for slot in slots)
    analytic = sum(slot.surface_shape == "analytic" for slot in slots)
    rare = sum(slot.stage == "rare" for slot in slots)
    assert f"contains {synthetic} synthetic and {analytic} analytic slots" in record
    assert f"All {rare} `rare` slots" in record
    assert (
        f"`review_status.finnish_reviewer` remains `{catalog.review_status['finnish_reviewer']}`"
    ) in record
    assert f"`review_status.gold_fixtures` remains `{catalog.review_status['gold_fixtures']}`" in (
        record
    )


def test_prompt_rollout_runbook_pins_current_identity_and_safe_targets() -> None:
    runbook = (DOC_ROOT / "runbooks" / "prompt-system-rollout.md").read_text(encoding="utf-8")
    normalized_runbook = " ".join(runbook.split())
    catalog = LemmaFormCatalog.load()

    assert f"per-user/service/shared/trace schemas: `{SCHEMA_VERSION}` / " in runbook
    assert f"`{SERVICE_SCHEMA_VERSION}` / `{SHARED_INVENTORY_SCHEMA_VERSION}` / " in runbook
    assert f"`{LLM_TRACE_SCHEMA_VERSION}`;" in runbook
    assert catalog.catalog_content_signature in runbook
    assert "`gpt-5.6-sol` / `xhigh`" in runbook
    assert f"`openai-codex=={package_version('openai-codex')}`" in runbook
    assert f"bundled runtime `{package_version('openai-codex-cli-bin')}`" in runbook
    assert "tests/live/codex_all_llm_nodeids.txt" in runbook
    assert "This run attests the predecessor two-note PromptSpecs `4.0.1`" in (normalized_runbook)
    assert "historical cost and provider evidence" in normalized_runbook
    assert "six content service and shared-inventory databases use schema 10/11" in (
        normalized_runbook
    )
    assert "zero token/API/JSON/parse retries, and zero batch jobs" in normalized_runbook
    assert "yki_hack_sync_data: false" in runbook
    assert "/opt/yki-hack/data/codex/auth.json" in runbook
    assert "must not include `data/codex`" in normalized_runbook
    assert "sudo readlink -f" in runbook
    assert 'sudo test -d "$YKI_CUTOVER_DATA"' in runbook
    assert 'if sudo test -e "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME"' in runbook
    assert 'sudo test ! -e "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME"' in runbook
    assert 'sudo test ! -e "$YKI_CUTOVER_BACKUP"' in runbook
    assert runbook.count("set -euo pipefail") >= 8
    assert "YKI_CUTOVER_RUNNING_CONTAINERS=$(sudo podman ps" in runbook
    assert "YKI_CUTOVER_HOST_PROCESSES=$(sudo pgrep" in runbook
    assert "llm_provider_thread_attempts WHERE archived_at IS NULL" not in runbook
    assert "WHERE archived_at IS NULL OR trim(cleanup_error) != ''" in runbook
    assert "lack archive evidence; resolve cleanup before cutover" in runbook
    assert "absent before first trace (lazy bootstrap)" in runbook
    assert "After the first legitimate traced provider call" in runbook
    assert "even one still inside `/app/data`" in normalized_runbook
    assert "the **controller shell** owns checkout validation and `make ansible-deploy`" in (
        normalized_runbook
    )
    assert "one dedicated **managed-host SSH shell** owns sections 4–5" in normalized_runbook
    assert "run this block in the existing managed-host cutover shell" in runbook
    assert "rm -rf" not in runbook


def test_operational_docs_match_current_supply_retry_and_cleanup_semantics() -> None:
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    user_guide = (DOC_ROOT / "user" / "README.md").read_text(encoding="utf-8")
    overview = (DOC_ROOT / "design" / "system-overview.md").read_text(encoding="utf-8")
    learner = CONTRACT_FILES["LF"].read_text(encoding="utf-8")
    llm = CONTRACT_FILES["LC"].read_text(encoding="utf-8")
    live = CONTRACT_FILES["LT"].read_text(encoding="utf-8")
    normalized_agents = " ".join(agents.split())
    normalized_overview = " ".join(overview.split())
    tts_flow_clause = learner.split("- `LF46`:", maxsplit=1)[1].split("## 9.", maxsplit=1)[0]
    tts_provider_clause = llm.split("- `LC9`:", maxsplit=1)[1].split("- `LC9a`:", maxsplit=1)[0]
    cleanup_clause = live.split("- `LT19a`:", maxsplit=1)[1].split("## 5.", maxsplit=1)[0]

    assert "the job stays recoverable forever" not in agents
    assert "status=echo_mismatch" not in agents
    assert "A full-count mismatch is typed terminal evidence" in normalized_agents
    assert "Client-internal token/API/JSON/missing-parse retries" in agents
    assert "token_limit_expanded" not in agents
    assert "client_transient_retry" not in agents
    assert 'TRACE_DB="$PWD/data/llm_trace.sqlite"' not in agents
    assert "TRACE_DB=/absolute/path/from-case-or-settings/llm_trace.sqlite" in agents
    assert "ready_frontier}'" in agents
    assert "ready_frontier}'" in readme
    assert "ready_anchor_frontier}'" not in agents
    assert "ready_anchor_frontier}'" not in readme
    assert "topic selection activates a finite proactive anchor bootstrap" in normalized_overview
    assert (
        "selection remains inactive until an actual unavailable-card encounter"
        in normalized_overview
    )
    assert "Later word-form supply remains lazy" in normalized_overview
    assert "saving topics for a trusted learner activates" in readme.lower()
    assert "saving topics can start finite background" in user_guide.lower()
    for factor in (
        "cache-format version",
        "exact TTS-instruction hash",
        "model",
        "voice",
        "provider speed multiplier",
        "response format",
        "full Finnish content",
    ):
        assert factor in tts_flow_clause
    assert "actual provider speed multiplier" in tts_provider_clause
    assert "The command returns non-zero" in cleanup_clause


def test_current_architecture_docs_do_not_grant_reusable_live_authorization() -> None:
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    adr_index = (DECISION_ROOT / "README.md").read_text(encoding="utf-8")
    matrix = (DECISION_ROOT / "contract-transition-matrix.md").read_text(encoding="utf-8")
    runbook = (DOC_ROOT / "runbooks" / "prompt-system-rollout.md").read_text(encoding="utf-8")

    assert "not reusable approval for another live run" in adr_index
    assert "continuous authorization" not in matrix
    assert "obtain current operator approval under `LT16`" in runbook
    assert "Previously accepted run IDs do not authorize a rerun" in runbook
    assert "examples below are command templates, not reusable authorization" in " ".join(
        readme.split()
    )


def test_live_contract_records_acceptance_invariants_without_overclaiming() -> None:
    contract = CONTRACT_FILES["LT"].read_text(encoding="utf-8")
    normalized = " ".join(contract.split())

    assert "tests/live/codex_all_llm_nodeids.txt" in contract
    assert "service schema 10 and shared-inventory schema 11" in normalized
    assert "every database reports `PRAGMA integrity_check=ok`" in normalized
    assert (
        "zero token-limit, transient API, transient JSON, and missing-parse retries" in normalized
    )
    assert "zero batch jobs" in normalized
    assert "This is current live acceptance of the exact shared-schema-v11/two-note" in normalized
    assert "not qualified human linguistic review" in normalized
    assert "does not claim Google/Vertex/direct OpenAI/TTS compatibility" in normalized
    assert "accepted run IDs never confer reusable authorization" in normalized


def test_learner_contract_records_immutable_scheduling_clocks() -> None:
    contract = CONTRACT_FILES["LF"].read_text(encoding="utf-8")
    assert (
        f"| core | {DEFAULT_FORM_STAGE_ACTIVITY_GAPS['core']} / "
        f"{DEFAULT_FORM_STAGE_DAY_GAPS['core']} | n/a | n/a |"
    ) in contract
    for stage in ("common", "secondary", "rare"):
        assert (
            f"| {stage} | {DEFAULT_FORM_STAGE_ACTIVITY_GAPS[stage]} / "
            f"{DEFAULT_FORM_STAGE_DAY_GAPS[stage]} | "
            f"{DEFAULT_FORM_STAGE_OPEN_DAY_GAPS[stage]} days | "
            f"{DEFAULT_FORM_STAGE_ESCAPE_ACTIVITY_GAPS[stage]} / "
            f"{DEFAULT_FORM_STAGE_ESCAPE_DAY_GAPS[stage]} days |"
        ) in contract

    medium = DEFAULT_REVIEW_MEDIUM_BACKLOG
    heavy = DEFAULT_REVIEW_HEAVY_BACKLOG
    assert f"backlog 0 uses `N`, 1-{medium - 1} uses" in contract
    assert f"`N,N,R`, {medium}-{heavy - 1} uses" in contract
    assert f"and {heavy} or more uses `N,R,R`" in contract
    assert f"at least {DEFAULT_HARD_OVERDUE_REVIEW_DAYS} days overdue" in contract
    assert (
        f"deadline is {DEFAULT_FORM_STARVATION_NOVEL_DECISIONS} further pair novel decisions "
        f"or {DEFAULT_FORM_STARVATION_DAYS} elapsed days"
    ) in contract
    assert f"Form debt is capped at {DEFAULT_MAX_FORM_DEBT}" in contract
    assert f"familiar-form cap is {DEFAULT_MAX_CONSECUTIVE_KNOWN_FORMS}" in contract


def test_reset_docs_keep_append_only_raw_traces_outside_erasure_claim() -> None:
    learner = CONTRACT_FILES["LF"].read_text(encoding="utf-8")
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")

    assert "Append-only raw LLM traces remain" in learner
    assert "append-only raw LLM" in readme
    assert "raw traces remain" in agents


def test_storage_contract_names_every_canonical_database_table() -> None:
    storage = CONTRACT_FILES["S"].read_text(encoding="utf-8")
    schema_files = (
        PROJECT_ROOT / "src/yki/db/migrations.py",
        PROJECT_ROOT / "src/yki/db/shared_inventory_migrations.py",
        PROJECT_ROOT / "src/yki/db/service_migrations.py",
        PROJECT_ROOT / "src/yki/db/llm_trace_migrations.py",
    )
    for schema_file in schema_files:
        tables = _schema_table_names(schema_file)
        assert tables, schema_file.name
        missing = sorted(table for table in tables if f"`{table}`" not in storage)
        assert not missing, f"{schema_file.name}: undocumented tables: {missing}"


def test_access_contracts_distinguish_trusted_restricted_and_denied_state() -> None:
    learner = CONTRACT_FILES["LF"].read_text(encoding="utf-8")
    storage = CONTRACT_FILES["S"].read_text(encoding="utf-8")
    prefetch = CONTRACT_FILES["P"].read_text(encoding="utf-8")

    assert "trusted/restricted/denied" in prefetch
    assert "`settings.telegram_access_allowed`" in storage
    assert "`settings.generation_quota_enabled`" in storage
    assert "Missing access fails closed as denied" in storage
    assert "generation outbox is not forwarded" in learner
    assert "trusted-to-restricted" in storage


def test_prefetch_contract_matches_shared_service_repo_shutdown_ownership() -> None:
    app_source = (PROJECT_ROOT / "src" / "yki" / "bot" / "app.py").read_text(encoding="utf-8")
    shutdown = app_source.split("async def _shutdown_resources", maxsplit=1)[1].split(
        "def _build_llm_client", maxsplit=1
    )[0]
    prefetch = CONTRACT_FILES["P"].read_text(encoding="utf-8")

    supply_stop = shutdown.index('app.bot_data.get("supply"), name="supply", method_name="stop"')
    llm_close = shutdown.index('app.bot_data.get("llm"), name="llm"')
    service_close = shutdown.index('app.bot_data.get("service_repo"), name="service_repo"')
    assert supply_stop < llm_close < service_close
    assert "`supply.stop()` without closing the shared `ServiceRepo`" in prefetch
    assert "`SharedSupplyService.close()`" in prefetch


def test_current_markdown_relative_links_resolve() -> None:
    link_pattern = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
    failures: list[str] = []
    for document in CURRENT_DOCS:
        for raw_target in link_pattern.findall(document.read_text(encoding="utf-8")):
            target = raw_target.strip().strip("<>")
            if target.startswith(("https://", "http://", "mailto:", "#")):
                continue
            path_text = target.split("#", maxsplit=1)[0]
            if path_text and not (document.parent / path_text).resolve().exists():
                failures.append(f"{document.relative_to(PROJECT_ROOT)} -> {raw_target}")
    assert not failures, "Broken documentation links:\n" + "\n".join(failures)


def test_prompt_system_adrs_are_indexed_statused_and_mapped() -> None:
    adr_dir = DECISION_ROOT
    decision_files = sorted(adr_dir.glob("[0-9][0-9][0-9][0-9]-*.md"))
    assert len(decision_files) == 5

    index = (adr_dir / "README.md").read_text(encoding="utf-8")
    matrix = (adr_dir / "contract-transition-matrix.md").read_text(encoding="utf-8")
    for path in decision_files:
        text = path.read_text(encoding="utf-8")
        assert re.search(
            r"^Status: \*\*(?:Accepted / [^*]+|Superseded by ADR-[0-9]{4})\*\*",
            text,
            re.MULTILINE,
        )
        assert f"({path.name})" in index
        assert "## Contract and verification map" in text
    assert ("Status: **Accepted design; scope correction and Phases 3–7 implemented**") in matrix
    assert "do not block" in " ".join(matrix.split())


def test_contract_clause_ids_are_complete_and_all_current_references_resolve() -> None:
    definitions = _contract_definitions()
    reference_pattern = re.compile(r"\b(?:LF|LC|LT|S|P|C)\d+[a-z]?\b")
    reference_files = [
        *CURRENT_DOCS,
        *sorted((PROJECT_ROOT / "src" / "yki").rglob("*.py")),
        *sorted((PROJECT_ROOT / "tests").rglob("*.py")),
    ]
    failures: list[str] = []
    for path in reference_files:
        for identifier in reference_pattern.findall(path.read_text(encoding="utf-8")):
            if identifier not in definitions:
                failures.append(f"{path.relative_to(PROJECT_ROOT)} -> {identifier}")
    assert not failures, "Unknown current contract references:\n" + "\n".join(failures)


def test_current_documented_repository_paths_exist() -> None:
    path_pattern = re.compile(r"`((?:src|tests|scripts|content|ansible|doc)/[^`\s]+)`")
    failures: list[str] = []
    for document in CURRENT_DOCS:
        for raw_path in path_pattern.findall(document.read_text(encoding="utf-8")):
            path_text = raw_path.split("::", maxsplit=1)[0]
            path_text = re.sub(r":\d+(?:,\d+)*$", "", path_text)
            if any(marker in path_text for marker in "*?["):
                if not list(PROJECT_ROOT.glob(path_text)):
                    failures.append(f"{document.relative_to(PROJECT_ROOT)} -> {raw_path}")
            elif not (PROJECT_ROOT / path_text).exists():
                failures.append(f"{document.relative_to(PROJECT_ROOT)} -> {raw_path}")
    assert not failures, "Missing documented repository paths:\n" + "\n".join(failures)


def test_current_documented_test_references_resolve_to_existing_symbols() -> None:
    reference_pattern = re.compile(r"`(tests/(?:unit|integration|live)/[^`\s]+\.py)::([^`\s]+)`")
    failures: list[str] = []
    for document in CURRENT_DOCS:
        for relative_path, node_path in reference_pattern.findall(
            document.read_text(encoding="utf-8")
        ):
            test_path = PROJECT_ROOT / relative_path
            if not test_path.exists():
                failures.append(f"{document.name}: missing {relative_path}")
                continue
            leaf_name = node_path.split("::")[-1].split("[", maxsplit=1)[0]
            source = test_path.read_text(encoding="utf-8")
            symbol_pattern = re.compile(rf"\b(?:async\s+def|def|class)\s+{re.escape(leaf_name)}\b")
            if symbol_pattern.search(source) is None:
                failures.append(f"{document.name}: missing {relative_path}::{leaf_name}")
    assert not failures, "Stale documented test references:\n" + "\n".join(failures)


def test_live_contract_names_the_exact_static_environment_allowlist() -> None:
    contract = CONTRACT_FILES["LT"].read_text(encoding="utf-8")
    section = contract.split("- `LT12`:", maxsplit=1)[1].split("- `LT13`:", maxsplit=1)[0]
    assert _environment_names(section) == LIVE_ENV_ALLOWLIST


def test_every_historical_record_is_marked_as_historical() -> None:
    history_files = sorted(HISTORY_ROOT.rglob("*.md"))
    assert HISTORY_ROOT / "README.md" in history_files
    for path in history_files:
        if path == HISTORY_ROOT / "README.md":
            continue
        opening = "\n".join(path.read_text(encoding="utf-8").splitlines()[:6])
        assert "Historical" in opening, path.relative_to(PROJECT_ROOT)

    index = (HISTORY_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Completed clean-slate execution record (2026-08-23)" in index
    assert "active clean-slate execution record" not in index
    ledger = (
        HISTORICAL_PLANS_ROOT / "word-form-learning-architecture" / "03-cutover-ledger.md"
    ).read_text(encoding="utf-8")
    expected_status = "Status: frozen after completed S" + "00-S15 execution on 2026-08-23."
    assert expected_status in ledger


def test_codex_deployment_uses_supported_image_and_private_writable_home() -> None:
    defaults = (
        PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "defaults" / "main.yml"
    ).read_text(encoding="utf-8")
    containerfile = (
        PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "templates" / "Containerfile.j2"
    ).read_text(encoding="utf-8")
    service = (
        PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "templates" / "yki-hack.service.j2"
    ).read_text(encoding="utf-8")
    role_vars = (PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "vars" / "main.yml").read_text(
        encoding="utf-8"
    )
    config_tasks = (
        PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "tasks" / "config.yml"
    ).read_text(encoding="utf-8")
    config_task_defs = yaml.safe_load(config_tasks)
    molecule_prepare = (
        PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "molecule" / "shared" / "prepare.yml"
    ).read_text(encoding="utf-8")
    inventory = (
        PROJECT_ROOT / "ansible" / "inventory" / "group_vars" / "yki_servers.yml"
    ).read_text(encoding="utf-8")

    assert "yki_hack_python_image_tag: 3.13-slim-bookworm" in defaults
    assert 'yki_hack_codex_credentials_dir: ""' in defaults
    assert (
        '_yki_hack_codex_home_enabled: "{{ yki_hack_codex_credentials_dir | length > 0 }}"'
        in role_vars
    )
    assert "apt-get install" in containerfile
    assert "openai-codex" in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "--cap-drop=ALL" in service
    assert "--cap-add=" not in service
    codex_mount_block = service.rsplit("{% if _yki_hack_codex_home_enabled | bool %}", maxsplit=1)[
        1
    ].split("{% for volume in yki_hack_extra_volumes %}", maxsplit=1)[0]
    assert "yki_hack_codex_credentials_dir" not in codex_mount_block
    assert "/run/secrets/codex" not in service
    assert (
        "_yki_hack_codex_home_dir }}:{{ _yki_hack_codex_home_container_dir }}:rw"
        in codex_mount_block
    )
    assert "_yki_hack_data_dir }}:/app/data:rw" in service
    assert "YKI_CODEX_HOME_DIR" in config_tasks
    assert "YKI_CODEX_AUTH_FILE_PATH" not in config_tasks
    assert 'src: "{{ yki_hack_codex_credentials_dir }}/auth.json"' in config_tasks
    assert 'dest: "{{ _yki_hack_codex_home_dir }}/auth.json"' in config_tasks
    assert "remote_src: true" in config_tasks
    assert 'mode: "0600"' in config_tasks
    codex_copy_task = next(
        task
        for task in config_task_defs
        if task["name"] == "yki-hack | config | install Codex auth in writable home"
    )
    assert codex_copy_task["ansible.builtin.copy"] == {
        "src": "{{ yki_hack_codex_credentials_dir }}/auth.json",
        "dest": "{{ _yki_hack_codex_home_dir }}/auth.json",
        "remote_src": True,
        "owner": "root",
        "group": "root",
        "mode": "0600",
    }
    assert codex_copy_task["when"][0] == "_yki_hack_codex_home_enabled | bool"
    assert codex_copy_task["no_log"] is True
    assert "ansible.builtin.user" not in molecule_prepare
    assert 'yki_hack_codex_credentials_dir: "/home/debian/.codex"' in inventory
    assert 'yki_hack_google_service_account_key_src: ""' in inventory


def test_ansible_access_preflight_accepts_either_independent_list() -> None:
    defaults_path = PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "defaults" / "main.yml"
    preflight_path = PROJECT_ROOT / "ansible" / "roles" / "yki_hack" / "tasks" / "preflight.yml"
    defaults = yaml.safe_load(defaults_path.read_text(encoding="utf-8"))
    preflight = preflight_path.read_text(encoding="utf-8")

    assert defaults["yki_hack_required_environment"] == [
        "YKI_TELEGRAM_TOKEN",
        "YKI_OPENAI_API_KEY",
    ]
    assert "YKI_ALLOWED_USER_IDS" in preflight
    assert "YKI_UNTRUSTED_USER_IDS" in preflight
    assert preflight.count("| from_json") == 2
    assert "(_yki_hack_untrusted_access_selectors | length) > 0" in preflight


def test_documented_make_targets_exist() -> None:
    makefile = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8")
    available_targets = set(re.findall(r"^([a-zA-Z][a-zA-Z0-9_-]*):", makefile, re.MULTILINE))
    documented_targets: set[str] = set()
    for document in CURRENT_DOCS:
        text = document.read_text(encoding="utf-8")
        documented_targets.update(
            re.findall(r"^\s*make ([a-zA-Z][a-zA-Z0-9_-]*)\b", text, re.MULTILINE)
        )
        for code_span in re.findall(r"`([^`]+)`", text):
            match = re.match(r"make ([a-zA-Z][a-zA-Z0-9_-]*)\b", code_span)
            if match is not None:
                documented_targets.add(match.group(1))

    assert documented_targets <= available_targets
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    readme_tests = readme.split("### Tests", maxsplit=1)[1].split("### Environment", maxsplit=1)[0]
    assert "`make prompt-inventory`" in readme_tests
    assert "`make prompt-eval-offline`" in readme_tests


def test_makefile_test_paths_exist() -> None:
    makefile = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8")
    test_paths = set(
        re.findall(r"\btests/(?:unit|integration|live)/[A-Za-z0-9_./-]+\.py\b", makefile)
    )
    assert test_paths
    missing = sorted(path for path in test_paths if not (PROJECT_ROOT / path).is_file())
    assert not missing, "Missing Makefile test paths:\n" + "\n".join(missing)


def test_every_direct_make_pytest_recipe_keeps_verbose_output() -> None:
    lines = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
    invocations: list[str] = []
    index = 0
    while index < len(lines):
        if "$(PYTEST)" not in lines[index]:
            index += 1
            continue
        parts = [lines[index].strip()]
        while parts[-1].endswith("\\"):
            index += 1
            parts.append(lines[index].strip())
        invocations.append(" ".join(parts).replace("\\", ""))
        index += 1

    assert invocations
    assert all(re.search(r"(?:^|\s)-v(?:\s|$)", command) for command in invocations)


def test_documented_telegram_commands_and_theme_inventory_match_runtime() -> None:
    visible_commands = {command for command, _description in AVAILABLE_COMMANDS}
    compatibility_aliases = {"/session", "/learn", "/cancel"}
    readme = DEVELOPMENT_GUIDE.read_text(encoding="utf-8")
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    user_guide = (DOC_ROOT / "user" / "README.md").read_text(encoding="utf-8")

    readme_visible = readme.split("Visible command menu:", maxsplit=1)[1].split(
        "Compatibility aliases", maxsplit=1
    )[0]
    documented_visible = set(re.findall(r"^- `(/[^`]+)`", readme_visible, re.MULTILINE))
    command_table = agents.split("## 10. Telegram Commands", maxsplit=1)[1].split(
        "Callback data patterns:", maxsplit=1
    )[0]
    documented_table = set(re.findall(r"^\| `(/[^`]+)` \|", command_table, re.MULTILINE))
    user_table = user_guide.split("## Commands", maxsplit=1)[1].split(
        "## Restricted access", maxsplit=1
    )[0]
    documented_user_commands = set(re.findall(r"^\| `(/[^`]+)` \|", user_table, re.MULTILINE))

    assert documented_visible == visible_commands
    assert documented_table == visible_commands | compatibility_aliases
    assert documented_user_commands == visible_commands
    for alias in compatibility_aliases:
        assert f"`{alias}`" in readme
    normalized_user_guide = " ".join(user_guide.split())
    assert "Ready shared cards and every review command remain available" in normalized_user_guide
    assert "selecting a topic by itself does not spend a quota slot" in normalized_user_guide

    callback_section = agents.split("Callback data patterns:", maxsplit=1)[1].split(
        "## 11. Debug and Management Commands", maxsplit=1
    )[0]
    assert "`session:tts`" in callback_section
    assert "`session:stop`" in callback_section

    catalog = ThemeCatalog.load()
    inventory = (
        f"contains {len(catalog.categories)} categories and {catalog.total_topics()} A1-B2 topics"
    )
    assert inventory in agents


def test_agents_telegram_command_implementation_symbols_exist() -> None:
    agents = AGENT_HANDBOOK.read_text(encoding="utf-8")
    command_table = agents.split("## 10. Telegram Commands", maxsplit=1)[1].split(
        "Callback data patterns:", maxsplit=1
    )[0]
    references = set(
        re.findall(
            r"\| `(handlers|conversation)\.py:([a-z_][a-z0-9_]*)` \|$",
            command_table,
            re.MULTILINE,
        )
    )
    assert references
    for module_name, symbol in references:
        source = (PROJECT_ROOT / f"src/yki/bot/{module_name}.py").read_text(encoding="utf-8")
        assert re.search(rf"^async def {re.escape(symbol)}\b", source, re.MULTILINE)
