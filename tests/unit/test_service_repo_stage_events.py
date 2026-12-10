"""Tests for prefetch flow events and current stage-call checkpoint fields."""

from __future__ import annotations

import json

import aiosqlite
import pytest

from yki.db.service_repo import (
    FLOW_EVENT_KINDS,
    ServiceRepo,
)
from yki.core.prefetch.supply_executor import prompt_checkpoint_identity_matches
from yki.llm.client import LLMTokenUsageTotals
from yki.llm.prompt_spec import LEARNING_UNIT_GENERATION, get_prompt_spec


@pytest.fixture
async def repo(tmp_path):
    r = ServiceRepo(tmp_path / "service.sqlite")
    yield r
    await r.close()


async def _create_run_and_stage_call(repo: ServiceRepo) -> tuple[int, int]:
    """Create one stable pair/lane run and its linked stage call."""
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="unit_generate",
    )
    stage_call_id = await repo.create_stage_call(
        run_id=run_id,
        stage_key="unit_generate:ostaa:ostaa",
        attempt_no=1,
        provider="openai",
        requested_transport="online",
        actual_transport="online",
        schema_name="LearningUnitOutput",
        status="running",
    )
    return run_id, stage_call_id


@pytest.mark.asyncio
async def test_create_and_read_flow_event(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    event_id = await repo.create_flow_event(
        run_id=run_id,
        scope_kind="stage_call",
        scope_id=stage_call_id,
        stage_call_id=stage_call_id,
        stage_key="unit_generate:ostaa:ostaa",
        generation_attempt=1,
        event_kind="quality_structural_reject",
        issues_json=json.dumps(["missing target_form"]),
    )
    assert event_id is not None

    events = await repo.get_flow_events(stage_call_id)
    assert len(events) == 1
    e = events[0]
    assert e.id == event_id
    assert e.stage_call_id == stage_call_id
    assert e.run_id == run_id
    assert e.scope_kind == "stage_call"
    assert e.scope_id == stage_call_id
    assert e.stage_key == "unit_generate:ostaa:ostaa"
    assert e.generation_attempt == 1
    assert e.event_kind == "quality_structural_reject"
    assert json.loads(e.issues_json) == ["missing target_form"]
    assert e.created_at  # non-empty


@pytest.mark.asyncio
async def test_multiple_events_per_stage_call(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    kinds = [
        "quality_structural_reject",
        "quality_llm_reject",
        "quality_accepted",
        "quality_accepted_after_retries",
    ]
    for kind in kinds:
        await repo.create_flow_event(
            run_id=run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_call_id=stage_call_id,
            stage_key="unit_generate:ostaa:ostaa",
            generation_attempt=1,
            event_kind=kind,
        )
    events = await repo.get_flow_events(stage_call_id)
    assert len(events) == len(kinds)
    assert [e.event_kind for e in events] == kinds


@pytest.mark.asyncio
async def test_get_run_flow_events_filters_by_kind(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    await repo.create_flow_event(
        run_id=run_id,
        scope_kind="stage_call",
        scope_id=stage_call_id,
        stage_key="s",
        generation_attempt=1,
        event_kind="quality_structural_reject",
    )
    await repo.create_flow_event(
        run_id=run_id,
        scope_kind="stage_call",
        scope_id=stage_call_id,
        stage_key="s",
        generation_attempt=2,
        event_kind="quality_llm_reject",
    )
    filtered = await repo.get_run_flow_events(run_id, event_kind="quality_llm_reject")
    assert len(filtered) == 1
    assert filtered[0].event_kind == "quality_llm_reject"


@pytest.mark.asyncio
async def test_get_run_flow_events_all_kinds(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    for kind in ["quality_structural_reject", "client_transient_retry"]:
        await repo.create_flow_event(
            run_id=run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_key="s",
            generation_attempt=1,
            event_kind=kind,
        )
    all_events = await repo.get_run_flow_events(run_id)
    assert len(all_events) == 2


@pytest.mark.asyncio
async def test_event_kinds_cover_expected_set(repo):
    expected = {
        "state_transition",
        "recovery_resumed",
        "quality_structural_reject",
        "quality_llm_reject",
        "quality_accepted",
        "quality_accepted_after_retries",
        "quality_gate_exhausted",
        "token_limit_expanded",
        "client_transient_retry",
        "lemma_type_nondeterminism",
        "batch_job_timeout",
        "stage_call_error",
        "checkpoint_reused",
        "save_duplicate",
        "save_failed",
    }
    assert FLOW_EVENT_KINDS == expected


@pytest.mark.asyncio
async def test_unknown_event_kind_rejected(repo):
    """create_flow_event must raise ValueError for unknown event_kind."""
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    with pytest.raises(ValueError, match="Unknown event_kind 'typo_kind'"):
        await repo.create_flow_event(
            run_id=run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_key="s",
            generation_attempt=1,
            event_kind="typo_kind",
        )


@pytest.mark.asyncio
async def test_stage_call_prompt_identity_is_complete_and_canonical(repo):
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="unit_generate",
    )
    base = {
        "run_id": run_id,
        "stage_key": "unit_generate",
        "attempt_no": 1,
        "provider": "codex",
        "requested_transport": "online",
        "actual_transport": "online",
        "schema_name": "LearningUnitOutput",
        "status": "running",
    }
    with pytest.raises(ValueError, match="all empty or all populated"):
        await repo.create_stage_call(
            **base,
            prompt_task_id="learning_unit_generation",
        )
    with pytest.raises(ValueError, match="lowercase 64-character SHA-256"):
        await repo.create_stage_call(
            **base,
            prompt_task_id="learning_unit_generation",
            prompt_version="1.0.0",
            prompt_fingerprint="A" * 64,
            schema_hash="b" * 64,
        )
    spec = get_prompt_spec(LEARNING_UNIT_GENERATION)
    call_id = await repo.create_stage_call(
        **base,
        prompt_task_id=spec.task_id,
        prompt_version=spec.semantic_version,
        prompt_fingerprint=spec.fingerprint,
        schema_hash=spec.schema_hash,
    )
    call = await repo.get_stage_call(
        run_id=run_id,
        stage_key="unit_generate",
        attempt_no=1,
    )
    assert call is not None and call.id == call_id
    assert prompt_checkpoint_identity_matches(
        call,
        schema_name="LearningUnitOutput",
        prompt_spec=spec,
    )
    call.schema_hash = "f" * 64
    assert not prompt_checkpoint_identity_matches(
        call,
        schema_name="LearningUnitOutput",
        prompt_spec=spec,
    )


@pytest.mark.asyncio
async def test_failed_simple_write_rolls_back_before_connection_lock_is_released(repo):
    with pytest.raises(aiosqlite.IntegrityError):
        await repo.create_stage_call(
            run_id=999,
            stage_key="missing-run",
            attempt_no=1,
            provider="codex",
            requested_transport="online",
            actual_transport="online",
            schema_name="LearningUnitOutput",
            status="running",
        )

    db = await repo._ensure_db()
    assert db.in_transaction is False
    run_id = await repo.create_supply_run(
        run_kind="supply_round",
        pair_id=17,
        lane="demand",
        stage="unit_generate",
    )
    assert run_id == 1


@pytest.mark.asyncio
async def test_all_canonical_kinds_accepted(repo):
    """Every kind in FLOW_EVENT_KINDS must be insertable and readable."""
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    for kind in sorted(FLOW_EVENT_KINDS):
        eid = await repo.create_flow_event(
            run_id=run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_call_id=stage_call_id,
            stage_key="s",
            generation_attempt=1,
            event_kind=kind,
        )
        assert eid is not None
    events = await repo.get_flow_events(stage_call_id)
    assert {e.event_kind for e in events} == FLOW_EVENT_KINDS


@pytest.mark.asyncio
async def test_issues_json_roundtrip(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    issues = ["missing form_focus", "llm_validation: bad grammar"]
    await repo.create_flow_event(
        run_id=run_id,
        scope_kind="stage_call",
        scope_id=stage_call_id,
        stage_call_id=stage_call_id,
        stage_key="s",
        generation_attempt=1,
        event_kind="quality_structural_reject",
        issues_json=json.dumps(issues, ensure_ascii=False),
    )
    events = await repo.get_flow_events(stage_call_id)
    assert json.loads(events[0].issues_json) == issues


@pytest.mark.asyncio
async def test_extra_json_roundtrip(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    extra = {"structural_rejects": 2, "llm_rejects": 1, "total_attempts": 3}
    await repo.create_flow_event(
        run_id=run_id,
        scope_kind="stage_call",
        scope_id=stage_call_id,
        stage_call_id=stage_call_id,
        stage_key="s",
        generation_attempt=1,
        event_kind="quality_accepted_after_retries",
        extra_json=json.dumps(extra),
    )
    events = await repo.get_flow_events(stage_call_id)
    assert json.loads(events[0].extra_json) == extra


@pytest.mark.asyncio
async def test_trace_id_stored_in_event(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    await repo.create_flow_event(
        run_id=run_id,
        scope_kind="stage_call",
        scope_id=stage_call_id,
        stage_call_id=stage_call_id,
        stage_key="s",
        generation_attempt=1,
        event_kind="quality_llm_reject",
        trace_id="trace-abc-123",
    )
    events = await repo.get_flow_events(stage_call_id)
    assert events[0].trace_id == "trace-abc-123"


@pytest.mark.asyncio
async def test_scope_kind_and_scope_id(repo):
    """Flow events support different scope_kind values."""
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    await repo.create_flow_event(
        run_id=run_id,
        scope_kind="run",
        scope_id=run_id,
        event_kind="state_transition",
        state_from="running",
        state_to="completed",
        message="Run completed successfully",
    )
    events = await repo.get_run_flow_events(run_id)
    assert len(events) == 1
    assert events[0].scope_kind == "run"
    assert events[0].scope_id == run_id
    assert events[0].state_from == "running"
    assert events[0].state_to == "completed"
    assert events[0].message == "Run completed successfully"


# ---- Stage-call checkpoint field tests ----


@pytest.mark.asyncio
async def test_stage_call_checkpoint_fields(repo):
    """Stage calls store transport, checkpoint, and trace-link fields."""
    run_id, stage_call_id = await _create_run_and_stage_call(repo)
    sc = await repo.get_stage_call(
        run_id=run_id,
        stage_key="unit_generate:ostaa:ostaa",
        attempt_no=1,
    )
    assert sc is not None
    assert sc.requested_transport == "online"
    assert sc.actual_transport == "online"
    assert sc.checkpoint_json == ""
    assert sc.trace_id == ""
    assert sc.request_keys_json == "[]"

    await repo.update_stage_call(
        stage_call_id,
        requested_transport="live",
        actual_transport="batch",
        checkpoint_json='{"target_lemma":"ostaa"}',
        trace_id="trace-xyz",
        request_keys_json='["scw:44:1"]',
    )
    sc2 = await repo.get_stage_call(
        run_id=run_id,
        stage_key="unit_generate:ostaa:ostaa",
        attempt_no=1,
    )
    assert sc2.requested_transport == "live"
    assert sc2.actual_transport == "batch"
    assert sc2.checkpoint_json == '{"target_lemma":"ostaa"}'
    assert sc2.trace_id == "trace-xyz"
    assert sc2.request_keys_json == '["scw:44:1"]'


@pytest.mark.asyncio
async def test_stage_call_finished_at_roundtrip_and_clear(repo):
    run_id, stage_call_id = await _create_run_and_stage_call(repo)

    await repo.update_stage_call(
        stage_call_id, status="succeeded", finished_at="2026-03-20 10:00:00"
    )
    completed = await repo.get_stage_call(
        run_id=run_id,
        stage_key="unit_generate:ostaa:ostaa",
        attempt_no=1,
    )
    assert completed is not None
    assert completed.status == "succeeded"
    assert completed.finished_at == "2026-03-20 10:00:00"

    await repo.update_stage_call(stage_call_id, status="running", clear_finished_at=True)
    restarted = await repo.get_stage_call(
        run_id=run_id,
        stage_key="unit_generate:ostaa:ostaa",
        attempt_no=1,
    )
    assert restarted is not None
    assert restarted.status == "running"
    assert restarted.finished_at is None


# ---- LLMTokenUsageTotals retry fields ----


def test_token_usage_totals_retry_fields_default_zero():
    totals = LLMTokenUsageTotals()
    assert totals.token_limit_retries == 0
    assert totals.transient_json_retries == 0
    assert totals.transient_api_retries == 0
    assert totals.missing_parsed_retries == 0


def test_token_usage_totals_retry_fields_settable():
    totals = LLMTokenUsageTotals(
        token_limit_retries=2,
        transient_json_retries=1,
        transient_api_retries=3,
        missing_parsed_retries=1,
    )
    assert totals.token_limit_retries == 2
    assert totals.transient_json_retries == 1
    assert totals.transient_api_retries == 3
    assert totals.missing_parsed_retries == 1
