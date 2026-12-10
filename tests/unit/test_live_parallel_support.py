from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.live.conftest import pytest_configure, pytest_runtest_setup, pytest_terminal_summary
from tests.live_support.env import (
    _close_live_resource,
    _require_explicit_live_provider,
    _require_live_openai_api_key,
    _require_live_telegram_test_chat_id,
    _require_live_telegram_token,
    _sanitized_live_environ,
    build_live_settings,
)
from tests.live_support.llm_wrappers import _create_live_llm_client
from tests.live_support.prefetch_helpers import (
    _VertexJobEvidenceRegistrar,
    _wait_for_ready_inventory,
)
from tests.live_support.telemetry import (
    _TOKEN_SNAPSHOT_KEY,
    LLM_LOGGER_NAME,
    _aggregate_live_token_usage,
    _emit_live_token_usage_summary,
    _emit_per_test_token_usage_summary,
    _fail_on_token_limit_hits,
    _fail_session_on_persisted_token_limit_retries,
    _get_current_token_snapshot,
    _has_any_token_telemetry,
    _live_collection_manifest_path,
    _live_progress_path,
    _payload_to_token_usage,
    _persist_live_token_usage_snapshot,
    _read_live_token_usage_payloads,
    _read_per_test_token_usage_payloads,
    _safe_per_test_filename,
    _subtract_token_usage,
    _token_usage_to_payload,
    _write_live_collection_manifest,
    _write_live_progress_event,
    _write_per_test_token_usage,
    write_orphaned_vertex_jobs_evidence,
)
from yki.defaults import (
    DEFAULT_GOOGLE_BATCH_GCS_BUCKET,
    DEFAULT_GOOGLE_REASONING_EFFORT,
    DEFAULT_SUPPLY_WORKER_COUNT,
)
from yki.llm.client import LLMTokenUsageTotals


def test_fail_on_token_limit_hits_reports_recovered_final_limit():
    logger = logging.getLogger(LLM_LOGGER_NAME)

    with pytest.raises(pytest.fail.Exception) as exc_info:
        with _fail_on_token_limit_hits("tests/live/example.py::test_live_case"):
            logger.error(
                "LLM_TOKEN_LIMIT_HIT schema=LearningUnitOutput attempt=1 "
                "hit_count=1 max_tokens=10240"
            )
            logger.error(
                "LLM_TOKEN_LIMIT_RECOVERED schema=LearningUnitOutput hits=1 "
                "max_tokens_start=10240 max_tokens_last=10240 max_tokens_final=10496"
            )

    message = str(exc_info.value)
    assert "LLM_TOKEN_LIMIT_HIT" in message
    assert "LLM_TOKEN_LIMIT_RECOVERED" in message
    assert "max_tokens_final=10496" in message


def _live_config_stub(
    tmp_path: Path,
    *,
    run_id: str = "run-123",
    worker_id: str | None = None,
    args: tuple[str, ...] = (),
    dist: str = "load",
    numprocesses: int | str | None = None,
    collectonly: bool = False,
):
    config = SimpleNamespace(
        rootpath=tmp_path,
        args=args,
        option=SimpleNamespace(
            collectonly=collectonly,
            dist=dist,
            numprocesses=numprocesses,
        ),
    )
    setattr(config, "_yki_live_run_id", run_id)
    if worker_id is not None:
        config.workerinput = {"workerid": worker_id}
    return config


def test_live_configure_uses_runner_artifact_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = SimpleNamespace()
    monkeypatch.setenv("LIVE_ARTIFACT_RUN_ID", "20260823_205010_30512")

    pytest_configure(config)

    assert config._yki_live_run_id == "20260823_205010_30512"


def test_live_configure_rejects_unsafe_runner_artifact_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = SimpleNamespace()
    monkeypatch.setenv("LIVE_ARTIFACT_RUN_ID", "../outside")

    with pytest.raises(pytest.UsageError, match="LIVE_ARTIFACT_RUN_ID"):
        pytest_configure(config)


def test_write_live_collection_manifest_persists_selected_nodeids(tmp_path: Path):
    config = _live_config_stub(tmp_path)
    items = [
        SimpleNamespace(nodeid="tests/live/test_one.py::test_alpha"),
        SimpleNamespace(nodeid="tests/live/test_two.py::test_beta"),
    ]

    _write_live_collection_manifest(config, items)

    payload = json.loads(_live_collection_manifest_path(config).read_text(encoding="utf-8"))
    assert payload == {
        "worker": "controller",
        "nodeids": [
            "tests/live/test_one.py::test_alpha",
            "tests/live/test_two.py::test_beta",
        ],
    }


def test_write_live_collection_manifest_ignores_xdist_env_without_workerinput(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    config = _live_config_stub(tmp_path)
    items = [SimpleNamespace(nodeid="tests/live/test_one.py::test_alpha")]
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw7")

    _write_live_collection_manifest(config, items)

    payload = json.loads(_live_collection_manifest_path(config).read_text(encoding="utf-8"))
    assert payload == {
        "worker": "controller",
        "nodeids": ["tests/live/test_one.py::test_alpha"],
    }


def test_write_live_progress_event_uses_worker_specific_jsonl(tmp_path: Path):
    config = _live_config_stub(tmp_path, worker_id="gw3")

    _write_live_progress_event(
        config,
        nodeid="tests/live/test_prefetch_pipeline_live.py::test_live_supply_yki_mode_generates_valid_cards",
        event="report",
        when="call",
        outcome="passed",
        duration_sec=12.3456789,
        details="ok",
    )

    lines = _live_progress_path(config).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["worker"] == "gw3"
    assert payload["event"] == "report"
    assert payload["when"] == "call"
    assert payload["outcome"] == "passed"
    assert payload["duration_sec"] == 12.345679
    assert payload["details"] == "ok"
    assert payload["nodeid"].endswith("::test_live_supply_yki_mode_generates_valid_cards")
    assert isinstance(payload["ts_unix_ms"], int)


def test_persist_live_token_usage_snapshot_writes_worker_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    class _FakeLiveLLM:
        def token_usage_totals(self):
            return LLMTokenUsageTotals(
                requests_with_usage=2,
                input_tokens=11,
                output_tokens=7,
                total_tokens=18,
                cached_input_tokens=0,
                reasoning_output_tokens=5,
            )

    config = _live_config_stub(tmp_path, run_id="run-token", worker_id="gw9")
    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", _FakeLiveLLM())
    monkeypatch.setattr(live_conftest, "_LIVE_LLM_PROVIDER", "google")
    monkeypatch.setattr(live_conftest, "_LIVE_LLM_MODEL", "google/gemini-test")

    assert _persist_live_token_usage_snapshot(config) is True

    payloads = _read_live_token_usage_payloads(config)
    assert payloads == [
        {
            "provider": "google",
            "model": "google/gemini-test",
            "requests_with_usage": 2,
            "input_tokens": 11,
            "output_tokens": 7,
            "total_tokens": 18,
            "cached_input_tokens": 0,
            "reasoning_output_tokens": 5,
            "batch_jobs": 0,
            "online_requests": 0,
            "token_limit_retries": 0,
            "transient_json_retries": 0,
            "transient_api_retries": 0,
            "missing_parsed_retries": 0,
        }
    ]


def test_pytest_terminal_summary_emits_aggregated_token_usage_from_payloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    config = _live_config_stub(tmp_path, run_id="run-summary")
    live_conftest._write_live_token_usage_file(
        config,
        label="session-gw2",
        provider="google",
        model="google/gemini-test",
        totals=LLMTokenUsageTotals(
            requests_with_usage=3,
            input_tokens=10,
            output_tokens=20,
            total_tokens=30,
            cached_input_tokens=0,
            reasoning_output_tokens=4,
        ),
    )
    live_conftest._write_live_token_usage_file(
        config,
        label="session-gw5",
        provider="google",
        model="google/gemini-test",
        totals=LLMTokenUsageTotals(
            requests_with_usage=2,
            input_tokens=5,
            output_tokens=8,
            total_tokens=13,
            cached_input_tokens=1,
            reasoning_output_tokens=2,
        ),
    )

    writes: list[tuple[str, str]] = []
    line_writes: list[str] = []
    terminal_reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, message: writes.append((sep, message)),
        write_line=lambda line: line_writes.append(line),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: terminal_reporter)
    monkeypatch.setattr(
        live_conftest,
        "_LIVE_LLM_FOR_SUMMARY",
        None,
    )

    pytest_terminal_summary(terminal_reporter, 0, config)

    assert writes == [
        (
            "=",
            "live llm token usage: provider=google, model=google/gemini-test, "
            "requests_with_usage=5, input_tokens=15, output_tokens=28, total_tokens=43, "
            "cached_input_tokens=1, reasoning_output_tokens=6, online_requests=0, batch_jobs=0",
        )
    ]


# ---------------------------------------------------------------------------
# _subtract_token_usage
# ---------------------------------------------------------------------------


def test_subtract_token_usage_basic_delta():
    before = LLMTokenUsageTotals(
        requests_with_usage=1,
        input_tokens=100,
        output_tokens=50,
        total_tokens=150,
        cached_input_tokens=10,
        reasoning_output_tokens=5,
        batch_jobs=1,
        online_requests=2,
    )
    after = LLMTokenUsageTotals(
        requests_with_usage=4,
        input_tokens=300,
        output_tokens=120,
        total_tokens=420,
        cached_input_tokens=30,
        reasoning_output_tokens=15,
        batch_jobs=3,
        online_requests=5,
    )
    delta = _subtract_token_usage(after, before)
    assert delta.requests_with_usage == 3
    assert delta.input_tokens == 200
    assert delta.output_tokens == 70
    assert delta.total_tokens == 270
    assert delta.cached_input_tokens == 20
    assert delta.reasoning_output_tokens == 10
    assert delta.batch_jobs == 2
    assert delta.online_requests == 3


def test_subtract_token_usage_zero_delta_when_equal():
    snapshot = LLMTokenUsageTotals(
        requests_with_usage=5,
        input_tokens=500,
        output_tokens=200,
        total_tokens=700,
        cached_input_tokens=50,
        reasoning_output_tokens=30,
        batch_jobs=2,
        online_requests=3,
    )
    delta = _subtract_token_usage(snapshot, snapshot)
    assert delta == LLMTokenUsageTotals()


def test_subtract_token_usage_each_new_field_in_isolation():
    delta_batch = _subtract_token_usage(
        LLMTokenUsageTotals(batch_jobs=3), LLMTokenUsageTotals(batch_jobs=1)
    )
    assert delta_batch.batch_jobs == 2
    assert delta_batch.online_requests == 0
    assert delta_batch.input_tokens == 0

    delta_online = _subtract_token_usage(
        LLMTokenUsageTotals(online_requests=7), LLMTokenUsageTotals(online_requests=4)
    )
    assert delta_online.online_requests == 3
    assert delta_online.batch_jobs == 0


# ---------------------------------------------------------------------------
# _token_usage_to_payload / _payload_to_token_usage roundtrip
# ---------------------------------------------------------------------------


def test_payload_roundtrip_includes_all_fields():
    totals = LLMTokenUsageTotals(
        requests_with_usage=3,
        input_tokens=100,
        output_tokens=40,
        total_tokens=140,
        cached_input_tokens=10,
        reasoning_output_tokens=5,
        batch_jobs=2,
        online_requests=1,
    )
    payload = _token_usage_to_payload(provider="google", model="gemini", totals=totals)
    restored = _payload_to_token_usage(payload)
    assert restored == totals


def test_payload_to_token_usage_missing_new_fields_default_to_zero():
    """Old payloads without batch_jobs/online_requests should deserialize safely."""
    old_payload = {
        "provider": "openai",
        "model": "gpt-4",
        "requests_with_usage": 5,
        "input_tokens": 100,
        "output_tokens": 40,
        "total_tokens": 140,
        "cached_input_tokens": 10,
        "reasoning_output_tokens": 5,
    }
    totals = _payload_to_token_usage(old_payload)
    assert totals.batch_jobs == 0
    assert totals.online_requests == 0
    assert totals.requests_with_usage == 5


def test_payload_to_token_usage_handles_none_values():
    payload = {
        "requests_with_usage": 1,
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "cached_input_tokens": None,
        "reasoning_output_tokens": None,
        "batch_jobs": None,
        "online_requests": None,
    }
    totals = _payload_to_token_usage(payload)
    assert totals.input_tokens == 0
    assert totals.batch_jobs == 0
    assert totals.online_requests == 0


# ---------------------------------------------------------------------------
# _write_per_test_token_usage / _read_per_test_token_usage_payloads
# ---------------------------------------------------------------------------


def test_write_and_read_per_test_single_test(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-1")
    totals = LLMTokenUsageTotals(
        requests_with_usage=2,
        input_tokens=100,
        output_tokens=50,
        total_tokens=150,
        batch_jobs=1,
        online_requests=0,
    )
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_foo.py::test_bar",
        provider="google",
        model="gemini",
        totals=totals,
    )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 1
    assert payloads[0]["nodeid"] == "tests/live/test_foo.py::test_bar"
    assert payloads[0]["requests_with_usage"] == 2
    assert payloads[0]["batch_jobs"] == 1
    assert payloads[0]["online_requests"] == 0


def test_write_and_read_per_test_multiple_tests_sorted(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-multi")
    for name in ["test_zeta", "test_alpha"]:
        _write_per_test_token_usage(
            config,
            nodeid=f"tests/live/test_x.py::{name}",
            provider="google",
            model="gemini",
            totals=LLMTokenUsageTotals(requests_with_usage=1, input_tokens=10),
        )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 2
    nodeids = [p["nodeid"] for p in payloads]
    # Sorted by filename, which is derived from nodeid with alpha before zeta
    assert nodeids[0].endswith("test_alpha")
    assert nodeids[1].endswith("test_zeta")


def test_write_per_test_nodeid_sanitization(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-sanitize")
    nodeid = "tests/live/sub.dir/test_file.py::TestClass::test_method"
    _write_per_test_token_usage(
        config,
        nodeid=nodeid,
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1),
    )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 1
    assert payloads[0]["nodeid"] == nodeid  # Original nodeid preserved in JSON


def test_write_per_test_skips_when_no_usage_and_no_batch_jobs(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-skip")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_empty.py::test_noop",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=0, batch_jobs=0),
    )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 0


def test_write_per_test_writes_when_only_batch_jobs_nonzero(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-batch-only")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_batch.py::test_batch_only",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=0, batch_jobs=2),
    )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 1
    assert payloads[0]["batch_jobs"] == 2


def test_read_per_test_handles_corrupt_json(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-corrupt")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_ok.py::test_good",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1),
    )
    # Write a corrupt file into the same directory
    from tests.live_support.telemetry import _live_per_test_token_usage_dir

    corrupt_path = _live_per_test_token_usage_dir(config) / "aaa_corrupt.json"
    corrupt_path.write_text("{broken", encoding="utf-8")

    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 1
    assert payloads[0]["nodeid"] == "tests/live/test_ok.py::test_good"


# ---------------------------------------------------------------------------
# _safe_per_test_filename collision resistance
# ---------------------------------------------------------------------------


def test_safe_per_test_filename_collision_pair():
    """Nodeids that differ only in / vs . must produce distinct filenames."""
    nodeid_a = "tests/live/test_file.py::test_case[a/b]"
    nodeid_b = "tests/live/test_file.py::test_case[a.b]"
    assert _safe_per_test_filename(nodeid_a) != _safe_per_test_filename(nodeid_b)


def test_collision_pair_produces_two_distinct_payloads(tmp_path: Path):
    """Two nodeids that would collide under naive sanitization must both persist."""
    config = _live_config_stub(tmp_path, run_id="run-collision")
    nodeid_a = "tests/live/test_file.py::test_case[a/b]"
    nodeid_b = "tests/live/test_file.py::test_case[a.b]"
    for nodeid in (nodeid_a, nodeid_b):
        _write_per_test_token_usage(
            config,
            nodeid=nodeid,
            provider="google",
            model="gemini",
            totals=LLMTokenUsageTotals(requests_with_usage=1, input_tokens=10),
        )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 2
    saved_nodeids = {p["nodeid"] for p in payloads}
    assert saved_nodeids == {nodeid_a, nodeid_b}


def test_safe_per_test_filename_handles_special_characters():
    """Nodeids with unicode, spaces, and unusual punctuation get distinct stable filenames."""
    nodeids = [
        "tests/live/test_file.py::test_case[ä/ö]",
        "tests/live/test_file.py::test_case[ä.ö]",
        "tests/live/test_file.py::test_case[a b]",
        "tests/live/test_file.py::TestClass::test_method",
    ]
    filenames = [_safe_per_test_filename(n) for n in nodeids]
    assert len(set(filenames)) == len(filenames), "All filenames must be unique"


def test_safe_per_test_filename_is_deterministic():
    nodeid = "tests/live/test_file.py::test_case[param]"
    assert _safe_per_test_filename(nodeid) == _safe_per_test_filename(nodeid)


def test_per_test_summary_order_is_deterministic_after_hash_filenames(tmp_path: Path):
    """Reading payloads back must produce a stable, repeatable order."""
    config = _live_config_stub(tmp_path, run_id="run-sort-stable")
    nodeids = [
        "tests/live/test_b.py::test_second",
        "tests/live/test_a.py::test_first",
        "tests/live/test_c.py::test_third",
    ]
    for nodeid in nodeids:
        _write_per_test_token_usage(
            config,
            nodeid=nodeid,
            provider="google",
            model="gemini",
            totals=LLMTokenUsageTotals(requests_with_usage=1, input_tokens=10),
        )
    payloads_run1 = _read_per_test_token_usage_payloads(config)
    payloads_run2 = _read_per_test_token_usage_payloads(config)
    order1 = [p["nodeid"] for p in payloads_run1]
    order2 = [p["nodeid"] for p in payloads_run2]
    assert order1 == order2
    assert len(order1) == 3


# ---------------------------------------------------------------------------
# _aggregate_live_token_usage with new fields
# ---------------------------------------------------------------------------


def test_aggregate_includes_batch_jobs_and_online_requests():
    payloads = [
        {
            "requests_with_usage": 3,
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
            "cached_input_tokens": 10,
            "reasoning_output_tokens": 5,
            "batch_jobs": 2,
            "online_requests": 1,
        },
        {
            "requests_with_usage": 2,
            "input_tokens": 80,
            "output_tokens": 30,
            "total_tokens": 110,
            "cached_input_tokens": 5,
            "reasoning_output_tokens": 3,
            "batch_jobs": 1,
            "online_requests": 2,
        },
    ]
    totals = _aggregate_live_token_usage(payloads)
    assert totals.requests_with_usage == 5
    assert totals.input_tokens == 180
    assert totals.batch_jobs == 3
    assert totals.online_requests == 3


def test_aggregate_empty_payloads_returns_zeroed_totals():
    totals = _aggregate_live_token_usage([])
    assert totals == LLMTokenUsageTotals()


# ---------------------------------------------------------------------------
# _get_current_token_snapshot
# ---------------------------------------------------------------------------


def test_get_current_token_snapshot_returns_none_when_no_client(
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", None)
    assert _get_current_token_snapshot() is None


def test_get_current_token_snapshot_returns_totals(
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    expected = LLMTokenUsageTotals(
        requests_with_usage=3, input_tokens=100, batch_jobs=1, online_requests=2
    )

    class _FakeLLM:
        def token_usage_totals(self):
            return expected

    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", _FakeLLM())
    result = _get_current_token_snapshot()
    assert result == expected


# ---------------------------------------------------------------------------
# pytest_runtest_setup snapshot stashing
# ---------------------------------------------------------------------------


def _drive_runtest_setup_hookwrapper(item, *, setup_exc: BaseException | None = None):
    """Drive the wrapper-style pytest_runtest_setup like pluggy would."""
    gen = pytest_runtest_setup(item)
    next(gen)  # pre-yield: "started" progress event
    if setup_exc is not None:
        with pytest.raises(type(setup_exc)):
            gen.throw(setup_exc)
        return
    with pytest.raises(StopIteration):
        gen.send(None)  # post-yield: baseline token snapshot


def test_runtest_setup_takes_token_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    expected = LLMTokenUsageTotals(requests_with_usage=5, input_tokens=200, online_requests=3)

    class _FakeLLM:
        def token_usage_totals(self):
            return expected

    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", _FakeLLM())
    config = _live_config_stub(tmp_path, run_id="run-stash")
    stash = pytest.Stash()
    item = SimpleNamespace(
        config=config,
        nodeid="tests/live/test_x.py::test_y",
        stash=stash,
    )
    _drive_runtest_setup_hookwrapper(item)
    assert stash[_TOKEN_SNAPSHOT_KEY] == expected


def test_runtest_setup_no_crash_when_llm_is_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", None)
    config = _live_config_stub(tmp_path, run_id="run-no-llm")
    stash = pytest.Stash()
    item = SimpleNamespace(
        config=config,
        nodeid="tests/live/test_x.py::test_y",
        stash=stash,
    )
    _drive_runtest_setup_hookwrapper(item)
    assert _TOKEN_SNAPSHOT_KEY not in stash


def test_runtest_setup_writes_started_even_when_fixture_setup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Historical review criterion C-7: retain starts even on setup failure."""
    from tests.live_support import telemetry as live_conftest

    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", None)
    config = _live_config_stub(tmp_path, run_id="run-setupfail")
    item = SimpleNamespace(
        config=config,
        nodeid="tests/live/test_x.py::test_y",
        stash=pytest.Stash(),
    )

    _drive_runtest_setup_hookwrapper(item, setup_exc=RuntimeError("fixture setup failed"))

    lines = _live_progress_path(config).read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    assert any(
        event["event"] == "started" and event["nodeid"] == "tests/live/test_x.py::test_y"
        for event in events
    ), f"no started event despite setup failure: {events}"


# ---------------------------------------------------------------------------
# _emit_per_test_token_usage_summary
# ---------------------------------------------------------------------------


def test_per_test_summary_renders_short_names(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-summary")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_foo.py::test_alpha",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=2, online_requests=2, input_tokens=100),
    )
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_bar.py::TestClass::test_beta",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1, batch_jobs=1, input_tokens=50),
    )
    sep_writes: list[tuple[str, str]] = []
    line_writes: list[str] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: sep_writes.append((sep, msg)),
        write_line=lambda line: line_writes.append(line),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_per_test_token_usage_summary(config)
    assert len(sep_writes) == 1
    assert sep_writes[0][0] == "-"
    assert len(line_writes) == 2
    # Files sorted alphabetically: test_bar before test_foo
    assert "test_beta:" in line_writes[0]
    assert "test_alpha:" in line_writes[1]


def test_per_test_summary_shows_reasoning_only_when_nonzero(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-reason")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_a.py::test_no_reasoning",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1, reasoning_output_tokens=0),
    )
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_b.py::test_with_reasoning",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1, reasoning_output_tokens=42),
    )
    line_writes: list[str] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: None,
        write_line=lambda line: line_writes.append(line),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_per_test_token_usage_summary(config)
    assert "reasoning=" not in line_writes[0]
    assert "reasoning=42" in line_writes[1]


def test_per_test_summary_outputs_nothing_when_empty(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-empty")
    sep_writes: list[tuple[str, str]] = []
    line_writes: list[str] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: sep_writes.append((sep, msg)),
        write_line=lambda line: line_writes.append(line),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_per_test_token_usage_summary(config)
    assert sep_writes == []
    assert line_writes == []


# ---------------------------------------------------------------------------
# _emit_live_token_usage_summary includes new fields
# ---------------------------------------------------------------------------


def test_session_summary_includes_online_requests_and_batch_jobs(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-summary-new")
    writes: list[tuple[str, str]] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: writes.append((sep, msg)),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_live_token_usage_summary(
        config,
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(
            requests_with_usage=5,
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
            online_requests=3,
            batch_jobs=2,
        ),
    )
    assert len(writes) == 1
    msg = writes[0][1]
    assert "online_requests=3" in msg
    assert "batch_jobs=2" in msg


# ---------------------------------------------------------------------------
# pytest_terminal_summary: per-test before session, both branches
# ---------------------------------------------------------------------------


def test_terminal_summary_emits_per_test_before_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    config = _live_config_stub(tmp_path, run_id="run-order")
    # Write session-level token file
    live_conftest._write_live_token_usage_file(
        config,
        label="session-gw0",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=5, input_tokens=100),
    )
    # Write per-test file
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_x.py::test_one",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=3, online_requests=1),
    )

    ordered_calls: list[str] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: ordered_calls.append(f"sep:{sep}"),
        write_line=lambda line: ordered_calls.append(f"line:{line}"),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", None)

    pytest_terminal_summary(reporter, 0, config)

    # Per-test separator ("-") should appear before session separator ("=")
    sep_indices = [i for i, c in enumerate(ordered_calls) if c.startswith("sep:")]
    assert len(sep_indices) == 2
    assert ordered_calls[sep_indices[0]] == "sep:-"
    assert ordered_calls[sep_indices[1]] == "sep:="


def test_terminal_summary_from_client_fallback_also_emits_per_test(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests.live_support import telemetry as live_conftest

    config = _live_config_stub(tmp_path, run_id="run-fallback")
    # No session-level files — trigger the fallback branch
    # Write per-test file
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_x.py::test_fallback",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=2, batch_jobs=1),
    )

    class _FakeLLM:
        def token_usage_totals(self):
            return LLMTokenUsageTotals(requests_with_usage=2, batch_jobs=1)

    monkeypatch.setattr(live_conftest, "_LIVE_LLM_FOR_SUMMARY", _FakeLLM())
    monkeypatch.setattr(live_conftest, "_LIVE_LLM_PROVIDER", "google")
    monkeypatch.setattr(live_conftest, "_LIVE_LLM_MODEL", "gemini")

    ordered_calls: list[str] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: ordered_calls.append(f"sep:{sep}"),
        write_line=lambda line: ordered_calls.append(f"line:{line}"),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)

    pytest_terminal_summary(reporter, 0, config)

    sep_calls = [c for c in ordered_calls if c.startswith("sep:")]
    assert "sep:-" in sep_calls  # per-test section rendered
    assert "sep:=" in sep_calls  # session section rendered


# ---------------------------------------------------------------------------
# _has_any_token_telemetry
# ---------------------------------------------------------------------------


def test_has_any_token_telemetry_all_zero():
    assert _has_any_token_telemetry(LLMTokenUsageTotals()) is False


def test_has_any_token_telemetry_usage_only():
    assert _has_any_token_telemetry(LLMTokenUsageTotals(requests_with_usage=1)) is True


def test_has_any_token_telemetry_retry_only():
    assert _has_any_token_telemetry(LLMTokenUsageTotals(transient_api_retries=3)) is True
    assert _has_any_token_telemetry(LLMTokenUsageTotals(missing_parsed_retries=1)) is True
    assert _has_any_token_telemetry(LLMTokenUsageTotals(token_limit_retries=2)) is True
    assert _has_any_token_telemetry(LLMTokenUsageTotals(transient_json_retries=1)) is True


# ---------------------------------------------------------------------------
# F-B04-02: retry-only telemetry persistence
# ---------------------------------------------------------------------------


def test_write_session_snapshot_persists_retry_only_totals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Session snapshot must be written when only retry counters are non-zero."""
    from tests.live_support import telemetry as live_conftest

    config = _live_config_stub(tmp_path, run_id="run-retry-session")
    live_conftest._write_live_token_usage_file(
        config,
        label="session-gw0",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(transient_api_retries=3),
    )
    payloads = _read_live_token_usage_payloads(config)
    assert len(payloads) == 1
    assert payloads[0]["transient_api_retries"] == 3
    assert payloads[0]["requests_with_usage"] == 0


def test_write_per_test_persists_retry_only_totals(tmp_path: Path):
    """Per-test snapshot must be written when only retry counters are non-zero."""
    config = _live_config_stub(tmp_path, run_id="run-retry-pertest")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_x.py::test_retry_only",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(missing_parsed_retries=1),
    )
    payloads = _read_per_test_token_usage_payloads(config)
    assert len(payloads) == 1
    assert payloads[0]["missing_parsed_retries"] == 1
    assert payloads[0]["requests_with_usage"] == 0


# ---------------------------------------------------------------------------
# F-B04-02: retry counters in summary output
# ---------------------------------------------------------------------------


def test_session_summary_includes_retry_counters_when_nonzero(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-retry-summ")
    writes: list[tuple[str, str]] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: writes.append((sep, msg)),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_live_token_usage_summary(
        config,
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(
            transient_api_retries=5,
            token_limit_retries=2,
        ),
    )
    assert len(writes) == 1
    msg = writes[0][1]
    assert "transient_api_retries=5" in msg
    assert "token_limit_retries=2" in msg


def test_session_summary_omits_retry_counters_when_zero(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-no-retry-summ")
    writes: list[tuple[str, str]] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: writes.append((sep, msg)),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_live_token_usage_summary(
        config,
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1),
    )
    msg = writes[0][1]
    assert "transient_api_retries" not in msg
    assert "token_limit_retries" not in msg


def test_per_test_summary_shows_retry_counters_when_nonzero(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-pt-retry")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_x.py::test_with_retries",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(
            requests_with_usage=1,
            transient_json_retries=2,
            missing_parsed_retries=1,
        ),
    )
    line_writes: list[str] = []
    reporter = SimpleNamespace(
        config=config,
        write_sep=lambda sep, msg: None,
        write_line=lambda line: line_writes.append(line),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    _emit_per_test_token_usage_summary(config)
    assert len(line_writes) == 1
    assert "transient_json_retries=2" in line_writes[0]
    assert "missing_parsed_retries=1" in line_writes[0]


# ---------------------------------------------------------------------------
# Stage 1: session-safe live env scrub (LT12/LT13/LT15)
# ---------------------------------------------------------------------------


def test_sanitized_live_environ_removes_non_allowlist_and_restores(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("YKI_LLM_PROVIDER", "google")
    monkeypatch.setenv("YKI_GOOGLE_REASONING_EFFORT", "low")
    monkeypatch.setenv("YKI_SUPPLY_WORKER_COUNT", "7")

    with _sanitized_live_environ():
        # Allowlisted provider/credential var survives the scrub.
        assert os.environ.get("YKI_LLM_PROVIDER") == "google"
        # Non-allowlisted ambient vars are removed for the duration.
        assert "YKI_GOOGLE_REASONING_EFFORT" not in os.environ
        assert "YKI_SUPPLY_WORKER_COUNT" not in os.environ

    # Removed vars are restored on exit.
    assert os.environ.get("YKI_GOOGLE_REASONING_EFFORT") == "low"
    assert os.environ.get("YKI_SUPPLY_WORKER_COUNT") == "7"


def test_build_live_settings_ignores_ambient_non_allowlist(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("YKI_LLM_PROVIDER", "google")
    # These ambient vars must NOT leak into session live settings.
    monkeypatch.setenv("YKI_GOOGLE_REASONING_EFFORT", "low")
    monkeypatch.setenv("YKI_SUPPLY_WORKER_COUNT", "7")

    settings = build_live_settings("google")

    assert settings.llm_provider == "google"
    assert settings.reasoning_effort == DEFAULT_GOOGLE_REASONING_EFFORT
    assert settings.supply_worker_count == DEFAULT_SUPPLY_WORKER_COUNT


def test_build_live_settings_honors_allowlisted_credentials(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("YKI_LLM_PROVIDER", "openai")
    monkeypatch.setenv("YKI_OPENAI_API_KEY", "sk-live-test")
    monkeypatch.setenv("YKI_UNTRUSTED_USER_IDS", '[555,"@guest_user"]')

    settings = build_live_settings("openai")

    assert settings.llm_provider == "openai"
    assert settings.openai_api_key == "sk-live-test"
    assert settings.untrusted_user_ids == [555, "@guest_user"]


# ---------------------------------------------------------------------------
# Stage 1: token-limit guard captures descendant loggers (LT29)
# ---------------------------------------------------------------------------


def test_fail_on_token_limit_hits_captures_prefetch_logger_marker():
    """Batch-driven fallback logs from yki.core.prefetch must be caught too."""
    logger = logging.getLogger("yki.core.prefetch")

    with pytest.raises(pytest.fail.Exception) as exc_info:
        with _fail_on_token_limit_hits("tests/live/example.py::test_live_case"):
            logger.error(
                "LLM_TOKEN_LIMIT_HIT schema=LearningUnitOutput attempt=1 "
                "hit_count=1 max_tokens=12288"
            )

    assert "LLM_TOKEN_LIMIT_HIT" in str(exc_info.value)


def test_fail_on_token_limit_hits_survives_high_ambient_root_level():
    """Historical review criterion C-8: with the 'yki' logger at NOTSET, fate is
    decided by ancestors — an ambient root level above ERROR must not silently
    drop the marker before the guard handler sees it."""
    root = logging.getLogger()
    yki_logger = logging.getLogger("yki")
    previous_root_level = root.level
    previous_yki_level = yki_logger.level
    root.setLevel(logging.CRITICAL)
    yki_logger.setLevel(logging.NOTSET)
    try:
        logger = logging.getLogger("yki.llm.client")
        with pytest.raises(pytest.fail.Exception) as exc_info:
            with _fail_on_token_limit_hits("tests/live/example.py::test_live_case"):
                logger.error("LLM_TOKEN_LIMIT_HIT schema=X attempt=1 hit_count=1 max_tokens=1")
        assert "LLM_TOKEN_LIMIT_HIT" in str(exc_info.value)
    finally:
        root.setLevel(previous_root_level)
        yki_logger.setLevel(previous_yki_level)


def test_per_test_summary_prints_without_terminal_reporter(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    """Historical review criterion C-9: `-p no:terminal` removes the reporter;
    the summary must fall back to print instead of raising AttributeError."""
    config = _live_config_stub(tmp_path, run_id="run-noreporter")
    _write_per_test_token_usage(
        config,
        nodeid="tests/live/test_x.py::test_one",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=1, online_requests=1, input_tokens=10),
    )
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: None)

    _emit_per_test_token_usage_summary(config)

    out = capsys.readouterr().out
    assert "per-test llm token usage" in out
    assert "test_one" in out


# ---------------------------------------------------------------------------
# Stage 1: persisted token_limit_retries fails the session (LT29)
# ---------------------------------------------------------------------------


def test_sessionfinish_fails_on_persisted_token_limit_retries(tmp_path: Path):
    from tests.live_support import telemetry as live_conftest

    config = _live_config_stub(tmp_path, run_id="run-token-limit-retry")
    live_conftest._write_live_token_usage_file(
        config,
        label="session-gw0",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(token_limit_retries=2),
    )
    reporter = SimpleNamespace(write_sep=lambda *a, **k: None)
    config.pluginmanager = SimpleNamespace(get_plugin=lambda name: reporter)
    session = SimpleNamespace(config=config, exitstatus=pytest.ExitCode.OK)

    _fail_session_on_persisted_token_limit_retries(session)

    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED


def test_sessionfinish_ok_when_no_token_limit_retries(tmp_path: Path):
    from tests.live_support import telemetry as live_conftest

    config = _live_config_stub(tmp_path, run_id="run-no-token-limit-retry")
    live_conftest._write_live_token_usage_file(
        config,
        label="session-gw0",
        provider="google",
        model="gemini",
        totals=LLMTokenUsageTotals(requests_with_usage=3, input_tokens=10),
    )
    session = SimpleNamespace(config=config, exitstatus=pytest.ExitCode.OK)

    _fail_session_on_persisted_token_limit_retries(session)

    assert session.exitstatus == pytest.ExitCode.OK


# ---------------------------------------------------------------------------
# Stage 1: TTS credential requirement fails setup, never skips (LT7a/LT13)
# ---------------------------------------------------------------------------


def test_require_live_openai_api_key_fails_without_key():
    settings = SimpleNamespace(openai_api_key="")
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _require_live_openai_api_key(settings)
    # Must be a hard failure, not a skip.
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "YKI_OPENAI_API_KEY" in str(exc_info.value)


def test_require_live_openai_api_key_returns_present_key():
    settings = SimpleNamespace(openai_api_key="sk-present")
    assert _require_live_openai_api_key(settings) == "sk-present"


# ---------------------------------------------------------------------------
# Stage 8: live Telegram delivery credentials fail setup, never skip
# ---------------------------------------------------------------------------


def test_require_live_telegram_token_fails_without_token():
    settings = SimpleNamespace(telegram_token="")
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _require_live_telegram_token(settings)
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "YKI_TELEGRAM_TOKEN" in str(exc_info.value)


def test_require_live_telegram_token_returns_present_token():
    settings = SimpleNamespace(telegram_token="123:abc")
    assert _require_live_telegram_token(settings) == "123:abc"


def test_require_live_telegram_test_chat_id_uses_first_allowed_id():
    settings = SimpleNamespace(allowed_user_ids=[555, 666, 777], untrusted_user_ids=[888])
    assert _require_live_telegram_test_chat_id(settings) == 555


def test_require_live_telegram_test_chat_id_ignores_username_selectors():
    settings = SimpleNamespace(
        allowed_user_ids=["@allowed_user"],
        untrusted_user_ids=["@guest_user", 555],
    )
    assert _require_live_telegram_test_chat_id(settings) == 555


def test_require_live_telegram_test_chat_id_fails_without_ids():
    settings = SimpleNamespace(
        allowed_user_ids=["@allowed_user"],
        untrusted_user_ids=["@guest_user"],
    )
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _require_live_telegram_test_chat_id(settings)
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "YKI_ALLOWED_USER_IDS or YKI_UNTRUSTED_USER_IDS" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Plan 11 / A1: every credential/provider requirement fails setup, never skips
# (LT11/LT13/LT31 — a live scope must not report green-with-skips)
# ---------------------------------------------------------------------------


def test_require_explicit_live_provider_fails_when_unset(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("YKI_LLM_PROVIDER", raising=False)
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _require_explicit_live_provider()
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "YKI_LLM_PROVIDER" in str(exc_info.value)


def test_require_explicit_live_provider_fails_on_invalid_value(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("YKI_LLM_PROVIDER", "bogus-provider")
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _require_explicit_live_provider()
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "bogus-provider" in str(exc_info.value)


def test_require_explicit_live_provider_returns_explicit_provider(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("YKI_LLM_PROVIDER", "google")
    assert _require_explicit_live_provider() == "google"


def test_create_live_llm_client_fails_without_google_key():
    settings = SimpleNamespace(
        llm_provider="google",
        google_service_account_key_path=None,
    )
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _create_live_llm_client(settings, fail_on_missing_credentials=True)
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH" in str(exc_info.value)


def test_create_live_llm_client_fails_without_openai_key():
    settings = SimpleNamespace(llm_provider="openai", openai_api_key="")
    with pytest.raises(pytest.fail.Exception) as exc_info:
        _create_live_llm_client(settings, fail_on_missing_credentials=True)
    assert not isinstance(exc_info.value, pytest.skip.Exception)
    assert "YKI_OPENAI_API_KEY" in str(exc_info.value)


def test_create_live_codex_client_requires_no_api_key(tmp_path):
    settings = SimpleNamespace(
        codex_home_dir=None,
        llm_provider="codex",
        llm_max_output_tokens_retry_ceiling=15360,
        service_db_path=tmp_path / "service.sqlite",
        text_model="gpt-5.6-sol",
    )

    client = _create_live_llm_client(settings, fail_on_missing_credentials=True)

    from yki.llm.codex_client import CodexLLMClient

    assert isinstance(client, CodexLLMClient)


def test_create_live_llm_client_returns_none_without_fail_flag():
    google_settings = SimpleNamespace(
        llm_provider="google",
        google_service_account_key_path=None,
    )
    openai_settings = SimpleNamespace(llm_provider="openai", openai_api_key="")
    assert _create_live_llm_client(google_settings, fail_on_missing_credentials=False) is None
    assert _create_live_llm_client(openai_settings, fail_on_missing_credentials=False) is None


# ---------------------------------------------------------------------------
# Stage 1: session fixtures close their resources (no resource-leak warnings)
# ---------------------------------------------------------------------------


def test_close_live_resource_awaits_async_close():
    class _AsyncCloseable:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    resource = _AsyncCloseable()
    _close_live_resource(resource)
    assert resource.closed is True


def test_close_live_resource_supports_sync_close():
    class _SyncCloseable:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    resource = _SyncCloseable()
    _close_live_resource(resource)
    assert resource.closed is True


def test_close_live_resource_ignores_missing_close():
    _close_live_resource(object())  # must not raise


def test_close_live_resource_swallows_close_errors():
    class _FailingCloseable:
        async def close(self) -> None:
            raise RuntimeError("boom")

    _close_live_resource(_FailingCloseable())  # must not raise


# ---------------------------------------------------------------------------
# Stage 6 triage: progress-JSONL failure summaries must keep the actual
# exception (pytest renders locals first, the E-lines last)
# ---------------------------------------------------------------------------


def test_summarize_report_longrepr_keeps_error_tail():
    from tests.live_support.telemetry import _summarize_report_longrepr

    locals_block = "\n".join(f"local_{i} = 'value {i}'" for i in range(20))
    longrepr = (
        f"{locals_block}\n"
        "    assert message.voice.duration >= 1\n"
        "E   AssertionError: Telegram did not decode the mp3 (voice.duration=0)\n"
        "E   assert 0 >= 1"
    )

    summary = _summarize_report_longrepr(longrepr)

    assert summary is not None
    assert "local_0" in summary  # head context survives
    assert "AssertionError: Telegram did not decode" in summary  # verdict survives
    assert "assert 0 >= 1" in summary


def test_summarize_report_longrepr_short_input_unchanged():
    from tests.live_support.telemetry import _summarize_report_longrepr

    assert _summarize_report_longrepr("E   AssertionError: boom") == "E   AssertionError: boom"
    assert _summarize_report_longrepr("") is None


# ---------------------------------------------------------------------------
# Plan 11 / B1: the live card wait must fail fast when the pipeline finished
# without producing a card instead of burning the multi-hour timeout
# ---------------------------------------------------------------------------


class _FakeInventoryCounter:
    """ready_count returns scripted counts, then repeats the last."""

    def __init__(self, counts: list[int]) -> None:
        self._counts = list(counts)

    async def ready_count(self, *, pair_id: int) -> int:
        _ = pair_id
        if len(self._counts) > 1:
            return self._counts.pop(0)
        return self._counts[0]


class _FakeRunStatusStore:
    def __init__(self, statuses: list[str]) -> None:
        self._statuses = statuses

    async def list_supply_runs(self):
        return [
            SimpleNamespace(id=index, status=status, pair_id=1)
            for index, status in enumerate(self._statuses, start=1)
        ]


async def test_wait_for_card_fails_fast_when_all_runs_terminal_without_card():
    with pytest.raises(AssertionError, match="terminal"):
        await _wait_for_ready_inventory(
            _FakeInventoryCounter([0]),
            pair_id=1,
            timeout_sec=30.0,
            store=_FakeRunStatusStore(["completed", "failed"]),
            terminal_grace_sec=0.0,
        )


async def test_wait_for_card_returns_when_card_appears():
    await _wait_for_ready_inventory(
        _FakeInventoryCounter([0, 1]),
        pair_id=1,
        timeout_sec=10.0,
        store=_FakeRunStatusStore(["completed"]),
        terminal_grace_sec=60.0,
    )


async def test_wait_for_card_does_not_fail_fast_while_a_run_is_active():
    """An active (non-terminal) run means the pipeline may still deliver — only
    the overall timeout applies."""
    with pytest.raises(AssertionError, match="Timed out"):
        await _wait_for_ready_inventory(
            _FakeInventoryCounter([0]),
            pair_id=1,
            timeout_sec=0.6,
            store=_FakeRunStatusStore(["completed", "running"]),
            terminal_grace_sec=0.0,
        )


# ---------------------------------------------------------------------------
# Historical review B2: orphaned-Vertex-job evidence for failed live cases (LT26)
# ---------------------------------------------------------------------------


async def test_vertex_job_evidence_registrar_collects_persisted_jobs(tmp_path: Path):
    from yki.db.service_repo import ServiceRepo

    db_path = tmp_path / "service.sqlite"
    store = ServiceRepo(db_path)
    try:
        run_id = await store.create_supply_run(
            run_kind="supply_live_stage",
            pair_id=1,
            lane="form",
            stage="prerequisite",
        )
        await store.create_batch_job(
            run_id=run_id,
            stage_key="supply_prerequisite:17:resolve",
            vertex_job_name="projects/p/locations/l/batchPredictionJobs/1",
            request_count=1,
            status="checkpoint_submitted",
        )
    finally:
        await store.close()

    registrar = _VertexJobEvidenceRegistrar()
    registrar.register("batch_recovery:lemma_type", db_path)
    registrar.register("missing-db", tmp_path / "does-not-exist.sqlite")

    jobs = await registrar.collect()

    assert jobs == [
        {
            "case": "batch_recovery:lemma_type",
            "vertex_job_name": "projects/p/locations/l/batchPredictionJobs/1",
            "status": "checkpoint_submitted",
            "run_id": run_id,
            "stage_key": "supply_prerequisite:17:resolve",
        }
    ]


def test_write_orphaned_vertex_jobs_evidence_writes_artifact(tmp_path: Path):
    config = _live_config_stub(tmp_path, run_id="run-orphans")
    jobs = [
        {
            "case": "batch_recovery:unit_validate",
            "vertex_job_name": "projects/p/locations/l/batchPredictionJobs/2",
            "status": "checkpoint_submitted",
            "run_id": 2,
            "stage_key": "unit_validate:ostaa",
        }
    ]

    path = write_orphaned_vertex_jobs_evidence(
        config,
        label="test_live_supply_batch_recovery[unit_validate]",
        jobs=jobs,
    )

    assert path.parent.name == "orphaned_vertex_jobs"
    assert path.parent.parent.name == "run-orphans"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["label"] == "test_live_supply_batch_recovery[unit_validate]"
    assert payload["vertex_jobs"] == jobs


# ---------------------------------------------------------------------------
# Plan 11 / B3: the live batch GCS bucket is pinned to the default (shared
# production-derived bucket); ambient env cannot redirect live batch traffic
# ---------------------------------------------------------------------------


def test_build_live_settings_pins_batch_gcs_bucket_to_default(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("YKI_LLM_PROVIDER", "google")
    monkeypatch.setenv("YKI_GOOGLE_BATCH_GCS_BUCKET", "some-other-bucket")

    settings = build_live_settings("google")

    assert settings.google_batch_gcs_bucket == DEFAULT_GOOGLE_BATCH_GCS_BUCKET


# ---------------------------------------------------------------------------
# Stage 1: per-nodeid token accounting requires setup-after-fixtures ordering
# ---------------------------------------------------------------------------


def test_runtest_setup_hook_is_a_wrapper():
    """The setup hook must be a hookwrapper: "started" is written before the
    builtin fixture setup (so a setup failure cannot drop it), while the
    baseline token snapshot is taken after it (so the session live_llm fixture
    already exists for the first test on a worker and per-nodeid token deltas
    are not lost).
    """
    opts = getattr(pytest_runtest_setup, "pytest_impl", None)
    assert opts is not None, "pytest_runtest_setup must be a registered hookimpl"
    assert opts["wrapper"] is True
