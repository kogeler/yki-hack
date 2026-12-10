"""Guard tests for live test infrastructure.

Ensures that live wrappers do not silently bypass observability and that
provider-neutral tests route LLM calls through the production supply runtime.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

LIVE_TEST_DIR = Path(__file__).resolve().parents[1] / "live"
PREFETCH_LIVE_PATH = LIVE_TEST_DIR / "test_prefetch_pipeline_live.py"
GRAMMAR_NOTES_LIVE_PATH = LIVE_TEST_DIR / "test_grammar_notes_live.py"
TTS_LIVE_PATH = LIVE_TEST_DIR / "test_tts_openai_live.py"
CODEX_THREAD_SCOPE_LIVE_PATH = LIVE_TEST_DIR / "test_codex_thread_scopes_live.py"
CODEX_THREAD_SCOPE_NODEIDS_PATH = LIVE_TEST_DIR / "codex_thread_scope_nodeids.txt"
CODEX_ALL_LLM_NODEIDS_PATH = LIVE_TEST_DIR / "codex_all_llm_nodeids.txt"
PROVIDER_AGNOSTIC_NODEIDS_PATH = LIVE_TEST_DIR / "provider_agnostic_llm_nodeids.txt"
PROVIDER_AGNOSTIC_NON_TTS_NODEIDS_PATH = LIVE_TEST_DIR / "provider_agnostic_non_tts_nodeids.txt"
PROVIDER_AGNOSTIC_LIVE_FUNCTIONS = {
    PREFETCH_LIVE_PATH: {
        "test_live_supply_demand_generates_inventory_and_advances_frontier",
        "test_live_supply_sequential_restart_reuses_saved_inventory",
    },
    GRAMMAR_NOTES_LIVE_PATH: {
        "test_live_grammar_note_advanced_templates_are_generated_and_persisted",
    },
}


class _DirectGenerateVisitor(ast.NodeVisitor):
    """Find ``await <expr>.generate(...)`` calls at test-function scope.

    We only flag calls that live inside ``test_live_supply_*`` async
    function definitions — helper classes and non-supply tests are
    intentionally ignored.
    """

    def __init__(self) -> None:
        self.violations: list[tuple[str, int]] = []
        self._inside_test: str | None = None
        self._inside_class: bool = False

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        prev = self._inside_class
        self._inside_class = True
        self.generic_visit(node)
        self._inside_class = prev

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        if self._inside_class:
            # Skip methods inside helper classes (_SpyLLM, _RecoverySpyLLM, etc.)
            self.generic_visit(node)
            return

        if node.name.startswith("test_live_supply_"):
            prev = self._inside_test
            self._inside_test = node.name
            self.generic_visit(node)
            self._inside_test = prev
        else:
            self.generic_visit(node)

    def visit_Await(self, node: ast.Await) -> None:
        if self._inside_test is None:
            self.generic_visit(node)
            return

        call = node.value
        if not isinstance(call, ast.Call):
            self.generic_visit(node)
            return

        func = call.func
        if isinstance(func, ast.Attribute) and func.attr == "generate":
            # Allow: self._inner.generate (inside class methods — already filtered)
            # Flag: live_llm.generate, llm.generate at top-level test scope
            self.violations.append((self._inside_test, node.lineno))

        self.generic_visit(node)


def test_supply_live_tests_do_not_call_generate_directly():
    """Stable-supply live tests must not call .generate() directly.

    All LLM calls must go through ``RuntimeSupplyAdapter``, which owns durable
    stage calls, flow events, and batch-job linkage.
    """
    source = PREFETCH_LIVE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(PREFETCH_LIVE_PATH))

    visitor = _DirectGenerateVisitor()
    visitor.visit(tree)

    if visitor.violations:
        lines = [f"  {func} (line {lineno})" for func, lineno in visitor.violations]
        detail = "\n".join(lines)
        pytest.fail(
            f"Found direct .generate() calls in supply live tests "
            f"(bypasses observability):\n{detail}\n\n"
            f"Move these calls into RuntimeSupplyAdapter.",
            pytrace=False,
        )


def test_provider_agnostic_live_tests_do_not_inspect_provider_identity():
    """Universal LLM live tests may consume capabilities, never provider names."""
    forbidden_fixtures = {"live_llm_service_repo"}
    forbidden_attributes = {"llm_provider", "provider_label"}
    forbidden_names = {
        "CodexLLMClient",
        "GoogleLLMClient",
        "OpenAILLMClient",
        "GOOGLE_DUMMY_RESPONSE_ID_PREFIX",
        "_assert_batch_transport_on_google",
    }
    violations: list[str] = []

    for path, expected_names in PROVIDER_AGNOSTIC_LIVE_FUNCTIONS.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert expected_names <= functions.keys()
        for name in sorted(expected_names):
            function = functions[name]
            argument_names = {argument.arg for argument in function.args.args}
            for fixture in sorted(argument_names & forbidden_fixtures):
                violations.append(f"{path.name}::{name} requests {fixture}")
            for node in ast.walk(function):
                if isinstance(node, ast.Attribute) and node.attr in forbidden_attributes:
                    violations.append(f"{path.name}::{name} reads .{node.attr}")
                if isinstance(node, ast.Name) and node.id in forbidden_names:
                    violations.append(f"{path.name}::{name} references {node.id}")

    assert not violations, "provider-specific logic in universal live tests:\n" + "\n".join(
        violations
    )


def test_provider_agnostic_live_tests_do_not_call_llm_generate_directly():
    violations: list[str] = []
    for path, expected_names in PROVIDER_AGNOSTIC_LIVE_FUNCTIONS.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for name in expected_names:
            for node in ast.walk(functions[name]):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "generate":
                        violations.append(f"{path.name}::{name}:{node.lineno}")
    assert not violations, (
        "universal live tests bypass production prefetch checkpoints: " + ", ".join(violations)
    )


def test_provider_agnostic_live_manifest_matches_guarded_functions():
    selectors = {
        line.strip()
        for line in PROVIDER_AGNOSTIC_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    expected = {
        f"tests/live/{path.name}::{function_name}"
        for path, function_names in PROVIDER_AGNOSTIC_LIVE_FUNCTIONS.items()
        for function_name in function_names
    }
    assert selectors == expected


def test_provider_agnostic_non_tts_manifest_composes_korp_and_llm_scopes():
    selectors = {
        line.strip()
        for line in PROVIDER_AGNOSTIC_NON_TTS_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    llm_selectors = {
        line.strip()
        for line in PROVIDER_AGNOSTIC_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert selectors == {"tests/live/test_korp_client_live.py"} | llm_selectors


def test_codex_thread_scope_manifest_matches_both_canaries():
    selectors = {
        line.strip()
        for line in CODEX_THREAD_SCOPE_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    expected_functions = {
        "test_live_codex_each_attempt_uses_fresh_archived_thread",
        "test_live_codex_generator_validator_and_injection_data_are_isolated",
    }
    assert selectors == {
        f"tests/live/{CODEX_THREAD_SCOPE_LIVE_PATH.name}::{function_name}"
        for function_name in expected_functions
    }
    tree = ast.parse(
        CODEX_THREAD_SCOPE_LIVE_PATH.read_text(encoding="utf-8"),
        filename=str(CODEX_THREAD_SCOPE_LIVE_PATH),
    )
    collected_functions = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_live_")
    }
    assert collected_functions == expected_functions


def test_codex_all_llm_manifest_composes_universal_and_codex_only_scopes():
    selectors = {
        line.strip()
        for line in CODEX_ALL_LLM_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    provider_agnostic = {
        line.strip()
        for line in PROVIDER_AGNOSTIC_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    codex_only = {
        line.strip()
        for line in CODEX_THREAD_SCOPE_NODEIDS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert selectors == provider_agnostic | codex_only


def test_tts_live_tests_do_not_invoke_text_llm():
    """Every TTS live test exercises only OpenAI audio/Telegram boundaries."""
    tree = ast.parse(TTS_LIVE_PATH.read_text(encoding="utf-8"), filename=str(TTS_LIVE_PATH))
    test_functions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_live_")
    ]
    assert test_functions
    for function in test_functions:
        argument_names = {argument.arg for argument in function.args.args}
        assert "live_llm" not in argument_names
        assert "live_trace_db_path" not in argument_names
        assert not any(
            isinstance(node, ast.Attribute) and node.attr == "generate"
            for node in ast.walk(function)
        )


def test_live_llm_fixture_attests_selected_provider_from_trace_database():
    """Shared live infrastructure, not test bodies, owns provider identity."""
    conftest_path = LIVE_TEST_DIR / "conftest.py"
    tree = ast.parse(conftest_path.read_text(encoding="utf-8"), filename=str(conftest_path))
    fixture = next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "live_llm"
    )
    source = ast.unparse(fixture)
    assert "attest_live_trace_provider" in source
    assert "live_trace_sink.repo._db_path" in source
    assert "expected_provider=live_settings.llm_provider" in source
    assert "require_traces=True" in source
    assert "write_live_trace_attestation" in source
    assert "pytest.fail" in source


def test_make_live_runner_is_provider_and_subset_neutral():
    """The Make entry point accepts any provider and any live subset."""
    project_root = LIVE_TEST_DIR.parents[1]
    makefile = (project_root / "Makefile").read_text(encoding="utf-8")
    runner = (project_root / "scripts" / "run_live.sh").read_text(encoding="utf-8")

    assert 'LIVE_PROVIDER="$(LIVE_PROVIDER)"' in makefile
    assert 'LIVE_NODEIDS="$(LIVE_NODEIDS)"' in makefile
    assert 'LIVE_NODEIDS_FILE="$(LIVE_NODEIDS_FILE)"' in makefile
    assert "./scripts/run_live.sh" in makefile
    assert 'provider="${LIVE_PROVIDER:-}"' in runner
    assert 'nodeid_text="${LIVE_NODEIDS:-}"' in runner
    assert 'nodeids_file_input="${LIVE_NODEIDS_FILE:-}"' in runner
    assert 'expected_reasoning_effort="${LIVE_EXPECTED_REASONING_EFFORT:-}"' in runner
    assert 'LIVE_ARTIFACT_RUN_ID="$run_id"' in runner
    assert "RUN_ID=$run_id" in runner
    assert "CACHE=$cache_dir" in runner
    assert "LIVE_NODEIDS or LIVE_NODEIDS_FILE is required." in runner
    assert "Set only one of LIVE_NODEIDS or LIVE_NODEIDS_FILE." in runner
    assert 'YKI_LLM_PROVIDER="$provider"' in runner
    assert '--expected-provider "$provider"' in runner
    assert '--expected-reasoning-effort "$expected_reasoning_effort"' in runner
    assert "YKI_LLM_PROVIDER=codex" not in runner
    assert "YKI_LLM_PROVIDER=google" not in runner


def test_spy_llm_forwards_observability_attributes():
    """_SpyLLM must expose provider_label, create_batch_collector, and
    resume_batch_job so the production supply runtime can detect the provider
    for transport resolution and manage batch jobs."""
    # Import here to avoid import-time side effects at module level
    from tests.live_support.prefetch_helpers import _SpyLLM
    from yki.llm.client import LLMProviderCapabilities

    class _FakeInner:
        provider_label = "google"
        capabilities = LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="hard",
            explicit_response_chaining=False,
            implicit_thread_history=False,
            prompt_cache_key="none",
            typed_terminal_status=False,
            typed_refusal=False,
            tool_disablement=True,
            turn_item_attestation=False,
            thread_archiving=False,
        )

        async def generate(self, *a, **kw):
            pass

        def create_batch_collector(self, **kw):
            return "fake-collector"

        async def resume_batch_job(self, *a, **kw):
            return "fake-resume"

    spy = _SpyLLM(_FakeInner())
    assert spy.provider_label == "google"
    assert spy.capabilities is _FakeInner.capabilities
    assert spy.create_batch_collector() == "fake-collector"


@pytest.mark.asyncio
async def test_spy_llm_logs_previous_response_id_and_transport():
    from tests.live_support.prefetch_helpers import _SpyLLM
    from yki.llm.client import LLMProviderCapabilities

    class _FakeInner:
        provider_label = "openai"
        capabilities = LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="hard",
            explicit_response_chaining=True,
            implicit_thread_history=False,
            prompt_cache_key="native",
            typed_terminal_status=True,
            typed_refusal=True,
            tool_disablement=True,
            turn_item_attestation=False,
            thread_archiving=False,
        )

        async def generate(self, *a, **kw):
            return ("parsed", "resp_2")

        def create_batch_collector(self, **kw):
            return "fake-collector"

        async def resume_batch_job(self, *a, **kw):
            return "fake-resume"

    mock_schema = type("MockSchema", (), {"__name__": "MockSchema"})
    spy = _SpyLLM(_FakeInner())
    result = await spy.generate(
        system_prompt="sys",
        user_prompt="usr",
        schema=mock_schema,
        max_tokens=100,
        previous_response_id="resp_1",
        transport="online",
    )

    assert result == ("parsed", "resp_2")
    assert len(spy.call_log) == 1
    assert spy.call_log[0]["schema"] == "MockSchema"
    assert spy.call_log[0]["previous_response_id"] == "resp_1"
    assert spy.call_log[0]["transport"] == "online"


class _FakeServiceRepo:
    """Minimal stand-in for ServiceRepo that returns scripted run/stage_call data."""

    def __init__(
        self,
        runs: dict[int, object],
        stage_calls: dict[int, list[object]],
        batch_jobs: dict[int, list[object]] | None = None,
    ) -> None:
        self._runs = runs
        self._stage_calls = stage_calls
        self._batch_jobs = batch_jobs or {}

    async def get_supply_run(self, run_id: int):
        return self._runs.get(run_id)

    async def list_supply_runs(self):
        return [self._runs[run_id] for run_id in sorted(self._runs)]

    async def find_stage_calls_for_run(self, run_id: int):
        return self._stage_calls.get(run_id, [])

    async def find_batch_jobs_for_run(self, run_id: int):
        return self._batch_jobs.get(run_id, [])


def _make_run(run_id: int, status: str = "completed"):
    from yki.db.types import SupplyRunRecord

    return SupplyRunRecord(
        id=run_id,
        run_kind="stable_supply_live",
        pair_id=1,
        lane="anchor",
        work_key=f"live-run:{run_id}",
        stage="done",
        status=status,
        context_json="{}",
        error_text="",
        lease_owner="",
        lease_expires_at=None,
        created_at="",
        updated_at="",
        finished_at=None,
    )


def _make_stage_call(
    run_id: int,
    stage_key: str,
    status: str,
    transport: str,
    attempt_no: int = 1,
):
    from yki.db.service_repo import PrefetchStageCallRow

    return PrefetchStageCallRow(
        id=1,
        run_id=run_id,
        stage_key=stage_key,
        attempt_no=attempt_no,
        status=status,
        actual_transport=transport,
        trace_id="t-1" if status == "succeeded" else "",
    )


def _make_batch_job(run_id: int, stage_key: str, vertex_job_name: str, job_id: int = 1):
    from yki.db.service_repo import PrefetchBatchJobRow

    return PrefetchBatchJobRow(
        id=job_id,
        run_id=run_id,
        stage_key=stage_key,
        vertex_job_name=vertex_job_name,
        request_count=1,
        status="checkpoint_completed",
    )


# ---------------------------------------------------------------------------
# Plan 11 / A3: the single-submit budget assert must be falsifiable. The old
# assert on succeeded (stage_key, attempt_no) uniqueness was vacuous — the
# schema-level UNIQUE(run_id, stage_key, attempt_no) already guarantees it.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_duplicate_batch_submits_passes_on_single_submit():
    from tests.live_support.prefetch_helpers import _assert_no_duplicate_batch_submits

    store = _FakeServiceRepo(
        runs={1: _make_run(1)},
        stage_calls={1: [_make_stage_call(1, "lemma_type_resolve:ostaa", "succeeded", "batch")]},
        batch_jobs={1: [_make_batch_job(1, "lemma_type_resolve:ostaa", "projects/j/1")]},
    )
    await _assert_no_duplicate_batch_submits(store, label="guard")


@pytest.mark.asyncio
async def test_no_duplicate_batch_submits_fails_on_resubmit_without_attempt_bump():
    """Two Vertex batch rows for one (run, stage) with a single persisted
    attempt is exactly the runaway re-submit signal — the assert must fire."""
    from tests.live_support.prefetch_helpers import _assert_no_duplicate_batch_submits

    store = _FakeServiceRepo(
        runs={1: _make_run(1)},
        stage_calls={1: [_make_stage_call(1, "lemma_type_resolve:ostaa", "succeeded", "batch")]},
        batch_jobs={
            1: [
                _make_batch_job(1, "lemma_type_resolve:ostaa", "projects/j/1", job_id=1),
                _make_batch_job(1, "lemma_type_resolve:ostaa", "projects/j/2", job_id=2),
            ]
        },
    )
    with pytest.raises(AssertionError, match="duplicate submit"):
        await _assert_no_duplicate_batch_submits(store, label="guard")


@pytest.mark.asyncio
async def test_no_duplicate_batch_submits_allows_bounded_retry_with_attempt_bump():
    """A legitimate bounded retry persists a new stage-call attempt before the
    second submit; two rows with two attempts must pass."""
    from tests.live_support.prefetch_helpers import _assert_no_duplicate_batch_submits

    store = _FakeServiceRepo(
        runs={1: _make_run(1)},
        stage_calls={
            1: [
                _make_stage_call(1, "unit_generate:ostaa", "failed", "batch", attempt_no=1),
                _make_stage_call(1, "unit_generate:ostaa", "succeeded", "batch", attempt_no=2),
            ]
        },
        batch_jobs={
            1: [
                _make_batch_job(1, "unit_generate:ostaa", "projects/j/1", job_id=1),
                _make_batch_job(1, "unit_generate:ostaa", "projects/j/2", job_id=2),
            ]
        },
    )
    await _assert_no_duplicate_batch_submits(store, label="guard")


@pytest.mark.asyncio
async def test_no_duplicate_batch_submits_fails_over_recorded_budget():
    from tests.live_support.prefetch_helpers import _assert_no_duplicate_batch_submits

    store = _FakeServiceRepo(
        runs={1: _make_run(1)},
        stage_calls={
            1: [
                _make_stage_call(1, "stage_a", "succeeded", "batch"),
                _make_stage_call(1, "stage_b", "succeeded", "batch"),
            ]
        },
        batch_jobs={
            1: [
                _make_batch_job(1, "stage_a", "projects/j/1", job_id=1),
                _make_batch_job(1, "stage_b", "projects/j/2", job_id=2),
            ]
        },
    )
    with pytest.raises(AssertionError, match="recorded"):
        await _assert_no_duplicate_batch_submits(store, label="guard", max_batch_jobs=1)


# ---------------------------------------------------------------------------
# Historical review criterion C-4: wrappers expose the runtime feature-detected
# surface. Production branches on hasattr/getattr of self._llm; a wrapper that
# hides an attribute silently disables that production path in live tests.
# ---------------------------------------------------------------------------

_CORE_DIR = Path(__file__).resolve().parents[2] / "src" / "yki" / "core"
# `prefetch` is a package: scan all its modules so feature-detected `self._llm` /
# `llm` attributes are collected wherever they were extracted to.
_PROD_LLM_CONSUMER_PATHS = [
    *sorted((_CORE_DIR / "prefetch").glob("*.py")),
    _CORE_DIR / "session.py",
]


def _feature_detected_llm_attrs() -> set[str]:
    names: set[str] = set()
    for path in _PROD_LLM_CONSUMER_PATHS:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"hasattr", "getattr"}
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and ast.unparse(node.args[0]) in {"self._llm", "llm"}
            ):
                names.add(str(node.args[1].value))
    return names


def test_live_llm_wrappers_cover_feature_detected_surface():
    from unittest.mock import MagicMock

    from tests.live_support.prefetch_helpers import _BatchOnlySpyLLM, _SpyLLM

    detected = _feature_detected_llm_attrs()
    # Sanity: the AST extraction sees the remaining feature-detected runtime gate.
    assert "resume_batch_job" in detected, (
        f"feature-detect extraction broke; got {sorted(detected)}"
    )

    inner = MagicMock()
    inner.max_output_tokens_retry_ceiling = 2048
    for wrapper in (
        _SpyLLM(inner),
        _BatchOnlySpyLLM(inner),
    ):
        missing = sorted(name for name in detected if not hasattr(wrapper, name))
        assert not missing, (
            f"{type(wrapper).__name__} hides feature-detected LLM attributes "
            f"{missing} — the corresponding production paths are silently "
            "disabled in live tests"
        )


def test_wrappers_forward_retry_ceiling_value():
    from unittest.mock import MagicMock

    from tests.live_support.prefetch_helpers import _BatchOnlySpyLLM, _SpyLLM

    inner = MagicMock()
    inner.max_output_tokens_retry_ceiling = 12345
    for wrapper in (
        _SpyLLM(inner),
        _BatchOnlySpyLLM(inner),
    ):
        assert wrapper.max_output_tokens_retry_ceiling == 12345


# ---------------------------------------------------------------------------
# Plan 11 / E2: contract/runbook references to live nodeids must not go stale.
# (The inventory drifted after stage 8 added nodeids; FF02 re-pointed 70 stale
# refs in another contract — this pins the live subset going forward.)
# ---------------------------------------------------------------------------


def _live_test_function_names() -> set[str]:
    names: set[str] = set()
    for path in sorted(LIVE_TEST_DIR.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.name.startswith("test_")
            ):
                names.add(node.name)
    return names


@pytest.mark.parametrize(
    "doc_name",
    ["doc/contracts/live-testing.md", "doc/agents/handbook.md"],
)
def test_docs_reference_only_existing_live_nodeids(doc_name: str):
    import re

    doc_path = Path(__file__).resolve().parents[2] / doc_name
    mentioned = set(re.findall(r"test_live_\w+", doc_path.read_text(encoding="utf-8")))
    actual = _live_test_function_names()
    # Not nodeids: the offline guard-file stems that legitimately share the
    # test_live_ prefix, and pytest-basetemp directory examples in the runbook
    # (tmp dir names are the nodeid truncated to 30 chars plus a counter).
    guard_file_stems = {
        "test_live_codex_isolation",
        "test_live_llm_spies",
        "test_live_parallel_support",
        "test_live_test_infrastructure",
        "test_live_trace_attestation",
        "test_live_trace_audit_script",
    }

    def _is_known(name: str) -> bool:
        if name in actual or name in guard_file_stems:
            return True
        truncated = name.rstrip("0123456789")
        return any(fn.startswith(truncated) for fn in actual)

    stale = sorted(name for name in mentioned if not _is_known(name))
    assert not stale, (
        f"{doc_name} references live nodeids that no longer exist: {stale} — "
        "update the doc alongside the rename/removal"
    )


# ---------------------------------------------------------------------------
# Live schema canaries must execute the production pipeline, not test-only
# prompt/retry/enrichment mirrors.
# ---------------------------------------------------------------------------


def test_supply_live_canaries_use_production_runtime_without_synthetic_enrichment():
    source = PREFETCH_LIVE_PATH.read_text(encoding="utf-8")
    assert "RuntimeSupplyAdapter" in source
    assert "Synthetic" not in source
    assert "synthetic_frequency" not in source
    assert "resolve_lemma_type_with_retries" not in source


def test_supply_live_canaries_pin_reviewed_backoff_and_content_policy_identity():
    source = PREFETCH_LIVE_PATH.read_text(encoding="utf-8")
    assert "DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC" in source
    assert "_assert_anchor_backoff_then_advance" in source
    assert "list_dispatchable_form_demands" in source
    assert "DEFAULT_CONTENT_POLICY_VERSION" in source
    assert "_assert_default_content_policy" in source


def test_live_llm_factory_delegates_to_application_builder():
    source = (Path(__file__).resolve().parents[1] / "live_support" / "llm_wrappers.py").read_text(
        encoding="utf-8"
    )
    assert "_build_llm_client(" in source
    assert "GoogleLLMClient(" not in source
    assert "OpenAILLMClient(" not in source
    assert "CodexLLMClient(" not in source


def test_supply_live_tests_use_production_runtime_and_shared_session_builder():
    supply_source = PREFETCH_LIVE_PATH.read_text(encoding="utf-8")
    conftest_source = (LIVE_TEST_DIR / "conftest.py").read_text(encoding="utf-8")
    assert "RuntimeSupplyAdapter(" in supply_source
    assert "SharedSupplyService(" not in supply_source
    assert "SessionOrchestrator(" not in supply_source
    assert "_build_session_orchestrator(" in conftest_source


# ---------------------------------------------------------------------------
# Plan 11 / A7: the conftest glue itself is a contract surface. The support
# helpers are guarded above/in test_live_parallel_support.py, but reverting the
# conftest wiring (raw Settings() instead of the scrubbed builder, dropping the
# autouse token-limit guard) would keep every helper guard green while silently
# voiding LT11-LT13/LT29. These AST guards pin the wiring.
# ---------------------------------------------------------------------------

LIVE_CONFTEST_PATH = LIVE_TEST_DIR / "conftest.py"


def _load_live_conftest_tree() -> ast.Module:
    return ast.parse(LIVE_CONFTEST_PATH.read_text(encoding="utf-8"))


def _find_module_function(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    pytest.fail(f"tests/live/conftest.py must define {name}()")


def _called_function_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _fixture_decorator_keywords(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, ast.expr] | None:
    """Return keyword args of the ``pytest.fixture`` decorator, or None if absent."""
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call):
            target = decorator.func
            attr = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if attr == "fixture":
                return {kw.arg: kw.value for kw in decorator.keywords if kw.arg}
        elif isinstance(decorator, ast.Attribute) and decorator.attr == "fixture":
            return {}
        elif isinstance(decorator, ast.Name) and decorator.id == "fixture":
            return {}
    return None


def _keyword_is_true(keywords: dict[str, ast.expr], name: str) -> bool:
    value = keywords.get(name)
    return isinstance(value, ast.Constant) and value.value is True


def test_live_settings_fixture_builds_through_scrubbed_builder():
    """live_settings must go through build_live_settings (session-safe env scrub,
    LT11-LT13/LT15), not a raw Settings(_env_file=None)."""
    tree = _load_live_conftest_tree()
    node = _find_module_function(tree, "live_settings")
    assert _fixture_decorator_keywords(node) is not None, "live_settings must be a fixture"
    assert "build_live_settings" in _called_function_names(node), (
        "live_settings fixture no longer calls build_live_settings — ambient "
        "YKI_* could silently change live settings"
    )


def test_token_limit_guard_fixture_is_autouse_and_wired():
    """Every live test must run inside the token-limit log guard (LT29)."""
    tree = _load_live_conftest_tree()
    node = _find_module_function(tree, "fail_live_test_on_token_limit_hit")
    keywords = _fixture_decorator_keywords(node)
    assert keywords is not None, "fail_live_test_on_token_limit_hit must be a fixture"
    assert _keyword_is_true(keywords, "autouse"), (
        "fail_live_test_on_token_limit_hit must be autouse; otherwise live tests "
        "run without the token-limit guard"
    )
    assert "_fail_on_token_limit_hits" in _called_function_names(node), (
        "the autouse guard fixture no longer wraps _fail_on_token_limit_hits"
    )


def test_provider_selection_fixture_is_autouse_session_scoped():
    """The whole live session must hard-require an explicit provider (LT11)."""
    tree = _load_live_conftest_tree()
    node = _find_module_function(tree, "require_live_provider_selection")
    keywords = _fixture_decorator_keywords(node)
    assert keywords is not None, "require_live_provider_selection must be a fixture"
    assert _keyword_is_true(keywords, "autouse")
    scope = keywords.get("scope")
    assert isinstance(scope, ast.Constant) and scope.value == "session"
    assert "_require_explicit_live_provider" in _called_function_names(node)


def test_live_llm_fixture_fails_on_missing_credentials():
    """live_llm must request fail-not-skip credential semantics (LT11/LT13)."""
    tree = _load_live_conftest_tree()
    node = _find_module_function(tree, "live_llm")
    factory_calls = [
        sub
        for sub in ast.walk(node)
        if isinstance(sub, ast.Call)
        and (
            (isinstance(sub.func, ast.Name) and sub.func.id == "_create_live_llm_client")
            or (isinstance(sub.func, ast.Attribute) and sub.func.attr == "_create_live_llm_client")
        )
    ]
    assert factory_calls, "live_llm fixture must create the client via _create_live_llm_client"
    keywords = {kw.arg: kw.value for kw in factory_calls[0].keywords if kw.arg}
    assert _keyword_is_true(keywords, "fail_on_missing_credentials"), (
        "live_llm must pass fail_on_missing_credentials=True — a skip here makes "
        "a full live run green-with-skips"
    )


def test_live_llm_fixture_isolates_and_archives_codex_thread_per_nodeid():
    tree = _load_live_conftest_tree()
    fixture = _find_module_function(tree, "live_llm")
    fixture_keywords = _fixture_decorator_keywords(fixture)
    assert fixture_keywords is not None
    assert "scope" not in fixture_keywords, "live_llm must remain function-scoped"
    argument_names = {argument.arg for argument in fixture.args.args}
    assert {"request", "tmp_path", "live_llm_service_repo"} <= argument_names
    calls = _called_function_names(fixture)
    assert "archive_codex_live_threads" in calls
    assert "close" in calls
    assert "set_live_llm_for_summary" in calls

    for fixture_name in ("live_trace_sink", "live_llm_service_repo"):
        dependency = _find_module_function(tree, fixture_name)
        keywords = _fixture_decorator_keywords(dependency)
        assert keywords is not None
        assert "scope" not in keywords, f"{fixture_name} must remain function-scoped"


def test_codex_live_thread_lifecycle_is_absent_from_test_bodies():
    for path in LIVE_TEST_DIR.glob("test_*.py"):
        source = path.read_text(encoding="utf-8")
        assert "archive_codex_live_threads" not in source
        assert "codex_thread_evidence" not in source
        assert "thread_archive" not in source
