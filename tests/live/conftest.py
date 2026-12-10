"""Session-scoped fixtures and pytest hooks shared by all live tests.

Reusable helpers live in ``tests/live_support/`` (env, llm_wrappers, telemetry);
this module is only the pytest glue that wires them into fixtures and hooks. Each
live test generates its own data independently — there are no shared data fixtures.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.live_support import telemetry
from tests.live_support.codex_isolation import archive_codex_live_threads
from tests.live_support.env import (
    _require_explicit_live_provider,
    _require_live_openai_api_key,
    _require_live_telegram_test_chat_id,
    _require_live_telegram_token,
    build_live_settings,
)
from tests.live_support.llm_wrappers import _create_live_llm_client
from tests.live_support.prefetch_helpers import _VertexJobEvidenceRegistrar
from tests.live_support.telemetry import _fail_on_token_limit_hits
from tests.live_support.trace_attestation import attest_live_trace_provider
from yki.bot.conversation import _build_session_orchestrator
from yki.config import Settings
from yki.core.session import SessionOrchestrator
from yki.core.themes import ThemeCatalog
from yki.db.llm_trace_repo import LLMTraceRepo
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.llm.client import LLMClient
from yki.llm.trace_sink import LLMTraceSink

THEMES_PATH = Path(__file__).resolve().parents[2] / "content" / "themes.toml"
LIVE_ARTIFACT_RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def pytest_configure(config: pytest.Config) -> None:
    if telemetry._is_xdist_worker(config):
        run_id = str(config.workerinput.get("yki_live_run_id", "")).strip()
    else:
        requested_run_id = os.environ.get("LIVE_ARTIFACT_RUN_ID", "").strip()
        if requested_run_id and LIVE_ARTIFACT_RUN_ID_PATTERN.fullmatch(requested_run_id) is None:
            raise pytest.UsageError(
                "LIVE_ARTIFACT_RUN_ID must contain only letters, digits, '.', '_', or '-'"
            )
        run_id = requested_run_id or telemetry.new_live_run_id()
    setattr(config, "_yki_live_run_id", run_id)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node) -> None:
    node.workerinput["yki_live_run_id"] = getattr(node.config, "_yki_live_run_id")


def pytest_collection_finish(session: pytest.Session) -> None:
    config = session.config
    if not telemetry._is_xdist_worker(config):
        telemetry._write_live_collection_manifest(config, session.items)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item):
    # "started" must land in the progress JSONL even when fixture setup fails —
    # the hang-watcher needs a start timestamp for every attempted nodeid — so
    # it is written BEFORE the builtin runner performs fixture setup.
    telemetry._write_live_progress_event(item.config, nodeid=item.nodeid, event="started")
    result = yield
    # Baseline token snapshot AFTER fixtures: the session live_llm fixture that
    # feeds the telemetry summary state is created during setup, so snapshotting
    # after the yield keeps per-nodeid token deltas correct for the first test
    # on a worker.
    snapshot = telemetry._get_current_token_snapshot()
    if snapshot is not None:
        item.stash[telemetry._TOKEN_SNAPSHOT_KEY] = snapshot
    return result


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call):
    outcome = yield
    report = outcome.get_result()
    telemetry._write_live_progress_event(
        item.config,
        nodeid=item.nodeid,
        event="report",
        when=report.when,
        outcome=report.outcome,
        duration_sec=report.duration,
        details=(telemetry._summarize_report_longrepr(report.longrepr) if report.failed else None),
    )
    telemetry._persist_live_token_usage_snapshot(item.config)
    if report.when == "call":
        item.stash[telemetry._LIVE_TEST_OUTCOME_KEY] = report.outcome
        telemetry.record_per_test_token_usage_delta(
            item.config,
            nodeid=item.nodeid,
            before=item.stash.get(telemetry._TOKEN_SNAPSHOT_KEY, None),
            after=telemetry._get_current_token_snapshot(),
        )


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    _ = exitstatus, config
    telemetry.emit_live_token_usage_summaries(terminalreporter.config)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    _ = exitstatus
    telemetry._persist_live_token_usage_snapshot(session.config)
    telemetry._fail_session_on_persisted_token_limit_retries(session)


@pytest.fixture(scope="session", autouse=True)
def require_live_provider_selection():
    _require_explicit_live_provider()


@pytest.fixture(scope="session")
def live_settings() -> Settings:
    provider = _require_explicit_live_provider()
    return build_live_settings(provider)


@pytest.fixture
def live_session_factory(live_settings: Settings):
    """Build the production session service with the selected provider tuning."""

    def _factory(
        *,
        repo: UserRepo,
        llm: LLMClient,
        catalog: ThemeCatalog,
        shared_inventory: SharedInventoryRepo,
        user_id: int,
    ) -> SessionOrchestrator:
        return _build_session_orchestrator(
            repo=repo,
            llm=llm,
            catalog=catalog,
            shared_inventory=shared_inventory,
            user_id=user_id,
            effort=live_settings.reasoning_effort,
            feedback_max_tokens=live_settings.feedback_max_output_tokens,
        )

    return _factory


@pytest.fixture(autouse=True)
def fail_live_test_on_token_limit_hit(request):
    """Fail each live test if the LLM client had to expand max_output_tokens."""
    with _fail_on_token_limit_hits(request.node.nodeid):
        yield


@pytest.fixture
async def track_async_repo():
    """Close registered async repos at teardown on every outcome.

    A failed live case must not leak aiosqlite connections: under
    PYTHONASYNCIODEBUG the resulting unraisable/resource warnings drown the real
    failure. Async fixture teardown runs in the test's own event loop, so the
    repos close cleanly even when an assert fails mid-case.
    """
    repos: list = []

    def _track(repo):
        repos.append(repo)
        return repo

    try:
        yield _track
    finally:
        for repo in reversed(repos):
            try:
                await repo.close()
            except Exception:  # noqa: BLE001 - teardown must not mask the test failure
                logging.getLogger(__name__).debug("async repo close failed", exc_info=True)


@pytest.fixture
def vertex_job_evidence(request: pytest.FixtureRequest) -> Iterator[_VertexJobEvidenceRegistrar]:
    """Evidence-only registrar for orphaned Vertex jobs (LT26).

    Batch-driven live tests register their service DB paths; when the test does
    not pass, teardown dumps every persisted Vertex job (name/status/stage) into
    `.pytest_cache/yki_live/<run_id>/orphaned_vertex_jobs/` so D3 cleanup does
    not have to re-derive job names from raw logs. No auto-cancel happens here.
    """
    registrar = _VertexJobEvidenceRegistrar()
    yield registrar
    outcome = request.node.stash.get(telemetry._LIVE_TEST_OUTCOME_KEY, "")
    if outcome == "passed" or not registrar.entries:
        return
    try:
        jobs = asyncio.run(registrar.collect())
        telemetry.write_orphaned_vertex_jobs_evidence(
            request.config,
            label=request.node.name,
            jobs=jobs,
        )
    except Exception:  # noqa: BLE001 - evidence collection must not mask the failure
        logging.getLogger(__name__).exception("orphaned Vertex job evidence collection failed")


@pytest.fixture
async def live_trace_sink(tmp_path: Path):
    """Create a per-nodeid trace sink so provider/thread evidence cannot mix."""
    trace_dir = tmp_path / "llm_traces"
    trace_dir.mkdir(parents=True, exist_ok=True)
    db_path = trace_dir / "llm_trace.sqlite"
    repo = LLMTraceRepo(db_path=db_path, trace_dir=trace_dir)
    sink = LLMTraceSink(repo)
    try:
        yield sink
    finally:
        await sink.close()


@pytest.fixture
def live_trace_db_path(live_trace_sink: LLMTraceSink) -> Path:
    """Path to the live llm_trace.sqlite for cross-referencing trace_ids."""
    return live_trace_sink.repo._db_path


@pytest.fixture
async def live_llm_service_repo(tmp_path: Path):
    """Isolated durable Codex thread state for one live nodeid."""
    repo = ServiceRepo(tmp_path / "codex-thread-service.sqlite")
    try:
        yield repo
    finally:
        await repo.close()


@pytest.fixture
async def live_llm(
    request: pytest.FixtureRequest,
    live_settings: Settings,
    live_trace_sink: LLMTraceSink,
    live_llm_service_repo: ServiceRepo,
    tmp_path: Path,
):
    client = _create_live_llm_client(
        live_settings,
        fail_on_missing_credentials=True,
        trace_sink=live_trace_sink,
        service_repo=live_llm_service_repo,
    )
    assert client is not None
    telemetry.set_live_llm_for_summary(client)
    telemetry._set_live_summary_identity(live_settings)
    try:
        yield client
    finally:
        teardown_failures: list[str] = []
        attestation = attest_live_trace_provider(
            live_trace_sink.repo._db_path,
            expected_provider=live_settings.llm_provider,
            require_traces=True,
        )
        attestation["nodeid"] = request.node.nodeid
        telemetry.write_live_trace_attestation(
            request.config,
            attestation,
            label=request.node.nodeid,
        )
        teardown_failures.extend(str(item) for item in attestation["failures"])
        try:
            await archive_codex_live_threads(
                client=client,
                thread_store=live_llm_service_repo,
                nodeid=request.node.nodeid,
                evidence_dir=tmp_path,
            )
        except Exception as exc:  # noqa: BLE001 - report cleanup with attestation
            teardown_failures.append(f"Codex thread cleanup failed: {type(exc).__name__}: {exc}")
        try:
            await client.close()
        except Exception as exc:  # noqa: BLE001 - report all teardown failures together
            teardown_failures.append(f"LLM client close failed: {type(exc).__name__}: {exc}")
        telemetry.set_live_llm_for_summary(None)
        if teardown_failures:
            pytest.fail(
                "live LLM teardown/attestation failed: " + "; ".join(teardown_failures),
                pytrace=False,
            )


@pytest.fixture(scope="session")
def live_openai_api_key(live_settings: Settings) -> str:
    return _require_live_openai_api_key(live_settings)


@pytest.fixture(scope="session")
def live_telegram_token(live_settings: Settings) -> str:
    return _require_live_telegram_token(live_settings)


@pytest.fixture(scope="session")
def live_telegram_test_chat_id(live_settings: Settings) -> int:
    return _require_live_telegram_test_chat_id(live_settings)
