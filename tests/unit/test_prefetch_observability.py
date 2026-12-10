"""Unit tests for stable scheduler and supply telemetry."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from yki.core.learning_scheduler import (
    PairSchedulingState,
    SchedulerCandidate,
    SchedulerSnapshot,
    SchedulingDecision,
    SupplyDemand,
)
from yki.core.prefetch.dispatcher import DispatchBatch
from yki.core.prefetch.observability import (
    emit_event,
    scheduler_decision_fields,
    supply_dispatch_fields,
    supply_work_fields,
)
from yki.core.prefetch.supply_planner import SupplyWorkCandidate
from yki.core.prefetch.supply_work import SupplyCardResult

NOW = datetime(2026, 8, 23, tzinfo=timezone.utc)


def _candidate() -> SchedulerCandidate:
    return SchedulerCandidate(
        lane="known_form",
        pair_id=4,
        pair_lemma_id=7,
        learning_item_id=11,
        learning_rank=2,
        ready=True,
        stage="common",
        stage_rank=3,
    )


def test_scheduler_decision_telemetry_has_explanation_and_pressure_fields() -> None:
    candidate = _candidate()
    snapshot = SchedulerSnapshot(
        now=NOW,
        pair=PairSchedulingState(
            pair_id=4,
            next_new_lemma_rank=3,
            novel_presentation_seq=8,
            new_lane_phase=3,
            known_form_debt=2,
        ),
        candidates=(candidate,),
        due_backlog_at_session_start=5,
        review_pattern_position=1,
    )
    decision = SchedulingDecision(
        kind="known_form",
        reason_code="known_form_debt",
        candidate=candidate,
        tie_break=("common", 3, 11),
        missing_demands=(SupplyDemand(kind="anchor_rank", pair_id=4, learning_rank=3),),
        debt_delta=-1,
    )

    fields = scheduler_decision_fields(decision, snapshot)

    assert fields["lane"] == "known_form"
    assert fields["reason_code"] == "known_form_debt"
    assert fields["learning_item_id"] == 11
    assert fields["stage"] == "common"
    assert fields["stage_rank"] == 3
    assert fields["known_form_debt"] == 2
    assert fields["pending_demands"] == 1
    assert fields["ready_candidates"] == {"known_form": 1}


def test_supply_telemetry_has_frontier_fairness_and_work_shape() -> None:
    candidate = SupplyWorkCandidate(
        candidate_key="demand:9",
        lane="demand",
        pair_id=4,
        urgency=8,
        requested_at=NOW,
        learning_item_id=11,
        action="generate_card_content",
    )
    batch = DispatchBatch("demand", 4, (candidate,), "persistent_lane_pair_selected", 2)

    dispatch = supply_dispatch_fields(batch, high_watermark=12, ready_frontier=8)
    work = supply_work_fields(candidate, outcome="completed", latency_seconds=1.2349)

    assert dispatch["high_watermark"] == 12
    assert dispatch["ready_anchor_frontier"] == 8
    assert dispatch["fairness_positions_advanced"] == 2
    assert work["learning_item_id"] == 11
    assert work["latency_seconds"] == 1.235
    assert {"stage", "stage_rank", "evidence_status", "work_id", "card_version_id"} <= work.keys()


def test_supply_work_telemetry_preserves_domain_failure_and_retry_evidence() -> None:
    candidate = SupplyWorkCandidate(
        candidate_key="anchor:4:2:reserve",
        lane="anchor",
        pair_id=4,
        urgency=5,
        requested_at=NOW,
        learning_rank=2,
        action="reserve",
    )
    result = SupplyCardResult(
        work_id=19,
        status="quality_rejected",
        saved_card_version_id=None,
        error_text="",
        run_id=7,
        quality_issues_json=json.dumps(
            ["dialogue_fi: dialogue is unnatural", "validation: target form is misplaced"]
        ),
        stage_key="supply_card:19:validate",
        stage_status="succeeded",
        stage_attempt=1,
        schema_name="SupplyValidationResult",
        provider="codex",
        transport="online",
        trace_id="trace-validate",
        generation_trace_id="trace-generate",
        validation_trace_id="trace-validate",
        quality_source="llm",
        retry_reason="quality_rejected",
        retry_not_before="2026-08-23T00:01:00+00:00",
        retry_delay_seconds=60,
    )

    work = supply_work_fields(
        candidate,
        outcome=result.status,
        latency_seconds=49.253,
        result=result,
        worker_index=1,
    )

    assert work["outcome"] == "quality_rejected"
    assert work["run_id"] == 7
    assert work["work_id"] == 19
    assert work["work_status"] == "quality_rejected"
    assert work["stage"] == "supply_card:19:validate"
    assert work["quality_source"] == "llm"
    assert work["quality_issue_count"] == 2
    assert work["quality_issue_codes"] == ["dialogue_fi", "validation"]
    assert work["quality_issues"] == [
        "dialogue_fi: dialogue is unnatural",
        "validation: target form is misplaced",
    ]
    assert work["generation_trace_id"] == "trace-generate"
    assert work["validation_trace_id"] == "trace-validate"
    assert work["retry_not_before"] == "2026-08-23T00:01:00+00:00"
    assert work["retry_delay_seconds"] == 60


def test_emit_event_serializes_one_sorted_json_object(caplog) -> None:
    logger = logging.getLogger("yki.test.telemetry")
    with caplog.at_level(logging.INFO, logger=logger.name):
        emit_event(logger, "scheduler_decision", pair_id=2, lane="review")

    payload = json.loads(caplog.records[-1].getMessage().split(" ", 1)[1])
    assert payload == {"lane": "review", "pair_id": 2}


def test_emit_event_honors_explicit_debug_level(caplog) -> None:
    logger = logging.getLogger("yki.test.telemetry.debug")
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        emit_event(
            logger,
            "supply_dispatch",
            log_level=logging.DEBUG,
            reason_code="no_dispatchable_supply_work",
        )

    assert caplog.records[-1].levelno == logging.DEBUG


def test_emit_event_unknown_value_never_calls_payload_bearing_str(caplog) -> None:
    class ProviderPayload:
        def __str__(self) -> str:
            return "secret-provider-payload"

    logger = logging.getLogger("yki.test.telemetry.safe-default")
    with caplog.at_level(logging.INFO, logger=logger.name):
        emit_event(logger, "scheduler_decision", unsafe=ProviderPayload())

    message = caplog.records[-1].getMessage()
    assert "secret-provider-payload" not in message
    payload = json.loads(message.split(" ", 1)[1])
    assert payload == {"unsafe": "<non-json:ProviderPayload>"}
