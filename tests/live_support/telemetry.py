"""Live-test telemetry: token-usage accounting, progress artifacts, token-limit guard.

Extracted from ``tests/live/conftest.py``. Owns the mutable per-session "live LLM
for summary" state so the pytest hooks/fixtures in conftest stay thin glue and the
offline guards import a stable support API. The conftest hooks reference the mutable
state via this module (``telemetry._LIVE_LLM_FOR_SUMMARY`` etc.).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from yki.config import Settings
from yki.llm.client import LLMTokenUsageTotals

LLM_LOGGER_NAME = "yki.llm.client"
# Token-limit markers are emitted both by yki.llm.client (online retries) and by
# yki.core.prefetch (batch-driven fallback). The guard attaches to the shared
# "yki" root scope so it captures markers from any descendant logger (LT29).
TOKEN_LIMIT_LOGGER_SCOPE = "yki"
TOKEN_LIMIT_HIT_MARKER = "LLM_TOKEN_LIMIT_HIT"
TOKEN_LIMIT_RECOVERED_MARKER = "LLM_TOKEN_LIMIT_RECOVERED"

# Mutable current-nodeid state: the function-scoped live LLM whose token usage
# is persisted, plus its session provider/model identity. Set and cleared by the
# live_llm fixture; aggregate summaries are rebuilt from per-test artifacts.
_LIVE_LLM_FOR_SUMMARY: Any | None = None
_LIVE_LLM_PROVIDER: str | None = None
_LIVE_LLM_MODEL: str | None = None
_TOKEN_SNAPSHOT_KEY = pytest.StashKey[LLMTokenUsageTotals]()
# Outcome of the test's call phase ("passed"/"failed"/...), stashed by the
# conftest makereport hook so fixture teardowns can react to failures (e.g.
# orphaned-Vertex-job evidence collection).
_LIVE_TEST_OUTCOME_KEY = pytest.StashKey[str]()


def set_live_llm_for_summary(client: Any | None) -> None:
    global _LIVE_LLM_FOR_SUMMARY
    _LIVE_LLM_FOR_SUMMARY = client


def _set_live_summary_identity(live_settings: Settings) -> None:
    global _LIVE_LLM_PROVIDER, _LIVE_LLM_MODEL
    _LIVE_LLM_PROVIDER = live_settings.llm_provider
    _LIVE_LLM_MODEL = (
        live_settings.google_text_model
        if live_settings.llm_provider == "google"
        else live_settings.text_model
    )


class _TokenLimitHitHandler(logging.Handler):
    """Collect token-limit hit and recovery logs from the LLM client."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.hit_messages: list[str] = []
        self.recovered_messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if TOKEN_LIMIT_HIT_MARKER in message:
            self.hit_messages.append(message)
        elif TOKEN_LIMIT_RECOVERED_MARKER in message:
            self.recovered_messages.append(message)


@contextmanager
def _fail_on_token_limit_hits(label: str):
    """Fail the current live scope if structured output hit max_output_tokens retry path."""
    logger = logging.getLogger(TOKEN_LIMIT_LOGGER_SCOPE)
    handler = _TokenLimitHitHandler()
    previous_level = logger.level
    # Compare the EFFECTIVE level: with the "yki" logger at NOTSET the raw
    # .level is 0 and the record's fate is decided by ancestors — an ambient
    # root level above ERROR would silently drop the marker before this
    # handler sees it.
    if logger.getEffectiveLevel() > logging.ERROR:
        logger.setLevel(logging.ERROR)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        if handler.hit_messages:
            sections = [
                f"{label}: detected {TOKEN_LIMIT_HIT_MARKER} during live model interaction.",
                "Hit logs:",
                *(f"- {message}" for message in handler.hit_messages),
            ]
            if handler.recovered_messages:
                sections.extend(
                    [
                        "Recovery logs (requests eventually succeeded at these limits):",
                        *(f"- {message}" for message in handler.recovered_messages),
                    ]
                )
            else:
                sections.append("Recovery logs: none captured.")
            pytest.fail(
                "\n".join(sections),
                pytrace=False,
            )


def _is_xdist_worker(config: pytest.Config) -> bool:
    return hasattr(config, "workerinput")


def _worker_label(config: pytest.Config) -> str:
    if _is_xdist_worker(config):
        worker_id = str(config.workerinput.get("workerid", "")).strip()
        if worker_id:
            return worker_id
    return "controller"


def _live_run_id(config: pytest.Config) -> str:
    run_id = str(getattr(config, "_yki_live_run_id", "")).strip()
    if not run_id:
        raise RuntimeError("Live run id is not initialized")
    return run_id


def new_live_run_id() -> str:
    return uuid.uuid4().hex


def _live_run_root(config: pytest.Config) -> Path:
    root = Path(str(config.rootpath)) / ".pytest_cache" / "yki_live" / _live_run_id(config)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _live_token_usage_dir(config: pytest.Config) -> Path:
    path = _live_run_root(config) / "token_usage"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _live_collection_dir(config: pytest.Config) -> Path:
    path = _live_run_root(config) / "collection"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _live_progress_dir(config: pytest.Config) -> Path:
    path = _live_run_root(config) / "progress"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _live_collection_manifest_path(config: pytest.Config) -> Path:
    return _live_collection_dir(config) / "nodeids.json"


def _live_progress_path(config: pytest.Config) -> Path:
    return _live_progress_dir(config) / f"{_worker_label(config)}.jsonl"


def _live_orphan_evidence_dir(config: pytest.Config) -> Path:
    path = _live_run_root(config) / "orphaned_vertex_jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _live_trace_attestation_dir(config: pytest.Config) -> Path:
    path = _live_run_root(config) / "trace_attestation"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_live_trace_attestation(
    config: pytest.Config,
    payload: dict[str, Any],
    *,
    label: str | None = None,
) -> Path:
    """Persist one nodeid's provider attestation beside other live artifacts."""
    safe_label = _safe_per_test_filename(label) if label else _worker_label(config)
    path = _live_trace_attestation_dir(config) / f"{safe_label}.json"
    _write_json_atomic(path, payload)
    return path


def write_orphaned_vertex_jobs_evidence(
    config: pytest.Config,
    *,
    label: str,
    jobs: list[dict[str, Any]],
) -> Path:
    """Persist Vertex jobs left behind by a failed/interrupted live test.

    A failed batch-driven nodeid leaves its submitted Vertex jobs alive with no
    consumer; D3 cleanup and LT26 evidence collection need the job names without
    re-deriving them from raw logs. Evidence only — no auto-cancel.
    """
    safe_label = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_") or "case"
    path = _live_orphan_evidence_dir(config) / f"{safe_label}.json"
    _write_json_atomic(path, {"label": label, "vertex_jobs": jobs})
    return path


@contextmanager
def _exclusive_file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tmp_path.replace(path)


def _append_jsonl_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    with _exclusive_file_lock(path.with_suffix(f"{path.suffix}.lock")):
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"{line}\n")
            stream.flush()
            os.fsync(stream.fileno())


def _write_live_collection_manifest(
    config: pytest.Config,
    items: Sequence[pytest.Item],
) -> None:
    _write_json_atomic(
        _live_collection_manifest_path(config),
        {
            "worker": _worker_label(config),
            "nodeids": [item.nodeid for item in items],
        },
    )


def _summarize_report_longrepr(longrepr: object, *, limit: int = 1200) -> str | None:
    """Compact a pytest longrepr for the progress JSONL.

    Head-only truncation loses the actual exception (pytest renders locals
    first and the ``E   ...`` lines last), which made mid-run triage impossible
    on the 2026-07-09 live run — keep the head for context AND the trailing
    error lines for the verdict.
    """
    rendered = str(longrepr).strip()
    if not rendered:
        return None
    lines = [line.rstrip() for line in rendered.splitlines()]
    head = "\n".join(lines[:8]).strip()
    error_lines = [line for line in lines if line.startswith("E ")]
    tail = "\n".join(error_lines[-6:]).strip()
    if tail and tail not in head:
        normalized = f"{head}\n...\n{tail}".strip()
    else:
        normalized = head
    if len(normalized) > limit:
        normalized = f"{normalized[: limit - 3].rstrip()}..."
    return normalized or None


def _write_live_progress_event(
    config: pytest.Config,
    *,
    nodeid: str,
    event: str,
    when: str | None = None,
    outcome: str | None = None,
    duration_sec: float | None = None,
    details: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "event": event,
        "nodeid": nodeid,
        "ts_unix_ms": time.time_ns() // 1_000_000,
        "worker": _worker_label(config),
    }
    if when:
        payload["when"] = when
    if outcome:
        payload["outcome"] = outcome
    if duration_sec is not None:
        payload["duration_sec"] = round(float(duration_sec), 6)
    if details:
        payload["details"] = details
    _append_jsonl_atomic(_live_progress_path(config), payload)


def _token_usage_to_payload(
    *,
    provider: str,
    model: str,
    totals: LLMTokenUsageTotals,
) -> dict[str, Any]:
    return {
        "provider": provider,
        "model": model,
        "requests_with_usage": totals.requests_with_usage,
        "input_tokens": totals.input_tokens,
        "output_tokens": totals.output_tokens,
        "total_tokens": totals.total_tokens,
        "cached_input_tokens": totals.cached_input_tokens,
        "reasoning_output_tokens": totals.reasoning_output_tokens,
        "batch_jobs": totals.batch_jobs,
        "online_requests": totals.online_requests,
        "token_limit_retries": totals.token_limit_retries,
        "transient_json_retries": totals.transient_json_retries,
        "transient_api_retries": totals.transient_api_retries,
        "missing_parsed_retries": totals.missing_parsed_retries,
    }


def _payload_to_token_usage(payload: dict[str, Any]) -> LLMTokenUsageTotals:
    return LLMTokenUsageTotals(
        requests_with_usage=int(payload.get("requests_with_usage", 0) or 0),
        input_tokens=int(payload.get("input_tokens", 0) or 0),
        output_tokens=int(payload.get("output_tokens", 0) or 0),
        total_tokens=int(payload.get("total_tokens", 0) or 0),
        cached_input_tokens=int(payload.get("cached_input_tokens", 0) or 0),
        reasoning_output_tokens=int(payload.get("reasoning_output_tokens", 0) or 0),
        batch_jobs=int(payload.get("batch_jobs", 0) or 0),
        online_requests=int(payload.get("online_requests", 0) or 0),
        token_limit_retries=int(payload.get("token_limit_retries", 0) or 0),
        transient_json_retries=int(payload.get("transient_json_retries", 0) or 0),
        transient_api_retries=int(payload.get("transient_api_retries", 0) or 0),
        missing_parsed_retries=int(payload.get("missing_parsed_retries", 0) or 0),
    )


def _has_any_token_telemetry(totals: LLMTokenUsageTotals) -> bool:
    """Return True if *any* counter in totals is worth persisting."""
    return (
        totals.requests_with_usage > 0
        or totals.batch_jobs > 0
        or totals.online_requests > 0
        or totals.token_limit_retries > 0
        or totals.transient_json_retries > 0
        or totals.transient_api_retries > 0
        or totals.missing_parsed_retries > 0
    )


def _live_per_test_token_usage_dir(config: pytest.Config) -> Path:
    path = _live_run_root(config) / "token_usage_per_test"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_live_token_usage_file(
    config: pytest.Config,
    *,
    label: str,
    provider: str,
    model: str,
    totals: LLMTokenUsageTotals,
) -> None:
    if not _has_any_token_telemetry(totals):
        return
    path = _live_token_usage_dir(config) / f"{label}.json"
    _write_json_atomic(
        path,
        _token_usage_to_payload(provider=provider, model=model, totals=totals),
    )


def _safe_per_test_filename(nodeid: str) -> str:
    """Build a collision-proof filename from a test nodeid.

    Keeps a human-readable prefix (sanitized nodeid) and appends a stable
    hash suffix so that different nodeids that would collapse under simple
    character replacement still produce distinct filenames.
    """
    prefix = nodeid.replace("/", "_").replace("::", "__").replace(".", "_")
    digest = hashlib.sha256(nodeid.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}--{digest}"


def _write_per_test_token_usage(
    config: pytest.Config,
    *,
    nodeid: str,
    provider: str,
    model: str,
    totals: LLMTokenUsageTotals,
) -> None:
    """Persist token usage delta for a single test."""
    if not _has_any_token_telemetry(totals):
        return
    filename = _safe_per_test_filename(nodeid)
    path = _live_per_test_token_usage_dir(config) / f"{filename}.json"
    payload = _token_usage_to_payload(provider=provider, model=model, totals=totals)
    payload["nodeid"] = nodeid
    _write_json_atomic(path, payload)


def _read_per_test_token_usage_payloads(config: pytest.Config) -> list[dict[str, Any]]:
    directory = _live_per_test_token_usage_dir(config)
    payloads: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _persist_live_token_usage_snapshot(config: pytest.Config) -> bool:
    if _LIVE_LLM_FOR_SUMMARY is None or _LIVE_LLM_PROVIDER is None or _LIVE_LLM_MODEL is None:
        return False
    totals_getter = getattr(_LIVE_LLM_FOR_SUMMARY, "token_usage_totals", None)
    if not callable(totals_getter):
        return False
    _write_live_token_usage_file(
        config,
        label=f"session-{_worker_label(config)}",
        provider=_LIVE_LLM_PROVIDER,
        model=_LIVE_LLM_MODEL,
        totals=totals_getter(),
    )
    return True


def _read_live_token_usage_payloads(config: pytest.Config) -> list[dict[str, Any]]:
    directory = _live_token_usage_dir(config)
    payloads: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _aggregate_live_token_usage(payloads: Sequence[dict[str, Any]]) -> LLMTokenUsageTotals:
    totals = LLMTokenUsageTotals()
    for payload in payloads:
        current = _payload_to_token_usage(payload)
        totals.requests_with_usage += current.requests_with_usage
        totals.input_tokens += current.input_tokens
        totals.output_tokens += current.output_tokens
        totals.total_tokens += current.total_tokens
        totals.cached_input_tokens += current.cached_input_tokens
        totals.reasoning_output_tokens += current.reasoning_output_tokens
        totals.batch_jobs += current.batch_jobs
        totals.online_requests += current.online_requests
        totals.token_limit_retries += current.token_limit_retries
        totals.transient_json_retries += current.transient_json_retries
        totals.transient_api_retries += current.transient_api_retries
        totals.missing_parsed_retries += current.missing_parsed_retries
    return totals


def _subtract_token_usage(
    after: LLMTokenUsageTotals,
    before: LLMTokenUsageTotals,
) -> LLMTokenUsageTotals:
    """Compute the delta between two cumulative snapshots."""
    return LLMTokenUsageTotals(
        requests_with_usage=after.requests_with_usage - before.requests_with_usage,
        input_tokens=after.input_tokens - before.input_tokens,
        output_tokens=after.output_tokens - before.output_tokens,
        total_tokens=after.total_tokens - before.total_tokens,
        cached_input_tokens=after.cached_input_tokens - before.cached_input_tokens,
        reasoning_output_tokens=after.reasoning_output_tokens - before.reasoning_output_tokens,
        batch_jobs=after.batch_jobs - before.batch_jobs,
        online_requests=after.online_requests - before.online_requests,
        token_limit_retries=after.token_limit_retries - before.token_limit_retries,
        transient_json_retries=after.transient_json_retries - before.transient_json_retries,
        transient_api_retries=after.transient_api_retries - before.transient_api_retries,
        missing_parsed_retries=after.missing_parsed_retries - before.missing_parsed_retries,
    )


def _get_current_token_snapshot() -> LLMTokenUsageTotals | None:
    """Take a snapshot of the current cumulative token usage from the live LLM client."""
    if _LIVE_LLM_FOR_SUMMARY is None:
        return None
    totals_getter = getattr(_LIVE_LLM_FOR_SUMMARY, "token_usage_totals", None)
    if not callable(totals_getter):
        return None
    return totals_getter()


def record_per_test_token_usage_delta(
    config: pytest.Config,
    *,
    nodeid: str,
    before: LLMTokenUsageTotals | None,
    after: LLMTokenUsageTotals | None,
) -> None:
    """Write the per-test token delta if a live summary identity is active."""
    if before is None or after is None or not _LIVE_LLM_PROVIDER or not _LIVE_LLM_MODEL:
        return
    _write_per_test_token_usage(
        config,
        nodeid=nodeid,
        provider=_LIVE_LLM_PROVIDER,
        model=_LIVE_LLM_MODEL,
        totals=_subtract_token_usage(after, before),
    )


def _emit_live_token_usage_summary(
    pytestconfig, *, provider: str, model: str, totals: Any
) -> None:
    terminal_reporter = pytestconfig.pluginmanager.get_plugin("terminalreporter")
    lines = [
        f"provider={provider}",
        f"model={model}",
        f"requests_with_usage={totals.requests_with_usage}",
        f"input_tokens={totals.input_tokens}",
        f"output_tokens={totals.output_tokens}",
        f"total_tokens={totals.total_tokens}",
        f"cached_input_tokens={totals.cached_input_tokens}",
        f"reasoning_output_tokens={totals.reasoning_output_tokens}",
        f"online_requests={totals.online_requests}",
        f"batch_jobs={totals.batch_jobs}",
    ]
    if totals.token_limit_retries:
        lines.append(f"token_limit_retries={totals.token_limit_retries}")
    if totals.transient_json_retries:
        lines.append(f"transient_json_retries={totals.transient_json_retries}")
    if totals.transient_api_retries:
        lines.append(f"transient_api_retries={totals.transient_api_retries}")
    if totals.missing_parsed_retries:
        lines.append(f"missing_parsed_retries={totals.missing_parsed_retries}")
    message = ", ".join(lines)
    if terminal_reporter is not None:
        terminal_reporter.write_sep("=", f"live llm token usage: {message}")
        return
    print(f"live llm token usage: {message}")


def _emit_per_test_token_usage_summary(pytestconfig) -> None:
    per_test_payloads = _read_per_test_token_usage_payloads(pytestconfig)
    if not per_test_payloads:
        return
    terminal_reporter = pytestconfig.pluginmanager.get_plugin("terminalreporter")
    write = terminal_reporter.write_line if terminal_reporter is not None else print

    if terminal_reporter is not None:
        terminal_reporter.write_sep("-", "per-test llm token usage")
    else:
        print("-- per-test llm token usage --")
    for payload in per_test_payloads:
        nodeid = payload.get("nodeid", "?")
        short_name = nodeid.rsplit("::", 1)[-1] if "::" in nodeid else nodeid
        online = payload.get("online_requests", 0)
        batch = payload.get("batch_jobs", 0)
        inp = payload.get("input_tokens", 0)
        out = payload.get("output_tokens", 0)
        total = payload.get("total_tokens", 0)
        reasoning = payload.get("reasoning_output_tokens", 0)
        parts = [
            f"online_requests={online}",
            f"batch_jobs={batch}",
            f"input={inp}",
            f"output={out}",
            f"total={total}",
        ]
        if reasoning:
            parts.append(f"reasoning={reasoning}")
        for retry_key in (
            "token_limit_retries",
            "transient_json_retries",
            "transient_api_retries",
            "missing_parsed_retries",
        ):
            retry_val = payload.get(retry_key, 0)
            if retry_val:
                parts.append(f"{retry_key}={retry_val}")
        write(f"  {short_name}: {', '.join(parts)}")


def emit_live_token_usage_summaries(cfg: pytest.Config) -> None:
    """Emit per-test + aggregate live token usage summaries at session end.

    Prefers persisted per-worker payloads; falls back to the in-process live LLM
    client when no payloads were written.
    """
    per_test_payloads = _read_per_test_token_usage_payloads(cfg)
    payloads = per_test_payloads or _read_live_token_usage_payloads(cfg)
    if payloads:
        totals = _aggregate_live_token_usage(payloads)
        providers = sorted({str(payload.get("provider", "")).strip() for payload in payloads})
        models = sorted({str(payload.get("model", "")).strip() for payload in payloads})
        provider = providers[0] if len(providers) == 1 else ",".join(filter(None, providers))
        model = models[0] if len(models) == 1 else ",".join(filter(None, models))
        if provider and model:
            _emit_per_test_token_usage_summary(cfg)
            _emit_live_token_usage_summary(cfg, provider=provider, model=model, totals=totals)
        return

    if _LIVE_LLM_FOR_SUMMARY is None or _LIVE_LLM_PROVIDER is None or _LIVE_LLM_MODEL is None:
        return
    totals_getter = getattr(_LIVE_LLM_FOR_SUMMARY, "token_usage_totals", None)
    if not callable(totals_getter):
        return
    totals = totals_getter()
    _emit_per_test_token_usage_summary(cfg)
    _emit_live_token_usage_summary(
        cfg,
        provider=_LIVE_LLM_PROVIDER,
        model=_LIVE_LLM_MODEL,
        totals=totals,
    )


def _fail_session_on_persisted_token_limit_retries(session: pytest.Session) -> None:
    """Fail the live session if any persisted snapshot recorded token-limit retries.

    This is the belt-and-suspenders complement to the logger-marker guard: even
    if the ``LLM_TOKEN_LIMIT_*`` markers were not captured, a persisted
    ``token_limit_retries > 0`` still means a defaults/config problem (LT29)
    and must not exit green.
    """
    config = session.config
    payloads = _read_per_test_token_usage_payloads(config) or _read_live_token_usage_payloads(
        config
    )
    if not payloads:
        return
    totals = _aggregate_live_token_usage(payloads)
    if totals.token_limit_retries <= 0:
        return

    message = (
        "live token-limit failure: persisted token_limit_retries="
        f"{totals.token_limit_retries} > 0 (LT29). Raise the matching "
        "max_output_tokens default/ceiling and rerun the same live scope."
    )
    terminal_reporter = config.pluginmanager.get_plugin("terminalreporter")
    if terminal_reporter is not None:
        terminal_reporter.write_sep("=", message, red=True)
    else:
        print(message)
    if session.exitstatus in (0, pytest.ExitCode.OK):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
