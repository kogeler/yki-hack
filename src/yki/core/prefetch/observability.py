"""Structured scheduler and supply telemetry without learner content."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from yki.core.learning_scheduler import SchedulerSnapshot, SchedulingDecision
    from yki.core.prefetch.dispatcher import DispatchBatch
    from yki.core.prefetch.supply_planner import SupplyWorkCandidate
    from yki.core.prefetch.supply_work import SupplyCardResult


_ISSUE_CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")


def emit_event(
    logger: logging.Logger,
    event: str,
    *,
    log_level: int = logging.INFO,
    **fields: object,
) -> None:
    """Emit one stable JSON object suitable for log aggregation."""
    logger.log(
        log_level,
        "%s %s",
        event,
        json.dumps(fields, ensure_ascii=False, sort_keys=True, default=_json_default),
    )


def scheduler_decision_fields(
    decision: SchedulingDecision,
    snapshot: SchedulerSnapshot,
) -> dict[str, object]:
    """Build the non-content scheduler decision audit payload."""
    candidate = decision.candidate
    ready_counts: dict[str, int] = {}
    unavailable_counts: dict[str, int] = {}
    for item in snapshot.candidates:
        bucket = ready_counts if item.ready else unavailable_counts
        bucket[item.lane] = bucket.get(item.lane, 0) + 1
    overdue = sum(
        1
        for item in snapshot.candidates
        if item.lane == "review"
        and item.next_review_at is not None
        and item.next_review_at <= snapshot.now
    )
    return {
        "lane": decision.kind,
        "reason_code": decision.reason_code,
        "pair_id": snapshot.pair.pair_id,
        "learning_item_id": candidate.learning_item_id if candidate else None,
        "learning_rank": candidate.learning_rank if candidate else None,
        "stage": candidate.stage if candidate else None,
        "stage_rank": candidate.stage_rank if candidate else None,
        "availability": "ready" if candidate and candidate.ready else "missing",
        "tie_break": list(decision.tie_break),
        "known_form_debt": snapshot.pair.known_form_debt,
        "debt_delta": decision.debt_delta,
        "due_backlog_at_session_start": snapshot.due_backlog_at_session_start,
        "overdue_candidates": overdue,
        "pending_demands": len(decision.missing_demands),
        "ready_candidates": ready_counts,
        "unavailable_candidates": unavailable_counts,
        "fallback": "fallback" in decision.reason_code,
    }


def supply_dispatch_fields(
    batch: DispatchBatch,
    *,
    high_watermark: int | None = None,
    ready_frontier: int | None = None,
) -> dict[str, object]:
    """Build a lane/fairness dispatch event without generated text."""
    oldest_age_seconds = 0.0
    if batch.candidates:
        now = datetime.now(batch.candidates[0].requested_at.tzinfo)
        oldest_age_seconds = max(
            0.0,
            max((now - item.requested_at).total_seconds() for item in batch.candidates),
        )
    return {
        "lane": batch.lane,
        "pair_id": batch.pair_id,
        "reason_code": batch.reason_code,
        "candidate_count": len(batch.candidates),
        "candidate_keys": [item.candidate_key for item in batch.candidates],
        "learning_item_ids": [item.learning_item_id for item in batch.candidates],
        "learning_ranks": [item.learning_rank for item in batch.candidates],
        "oldest_demand_age_seconds": round(oldest_age_seconds, 3),
        "fairness_positions_advanced": batch.cycle_positions_advanced,
        "high_watermark": high_watermark,
        "ready_anchor_frontier": ready_frontier,
    }


def supply_work_fields(
    candidate: SupplyWorkCandidate,
    *,
    outcome: str,
    latency_seconds: float,
    result: SupplyCardResult | None = None,
    worker_index: int | None = None,
    retry_reason: str = "",
    retry_not_before: str | None = None,
    retry_delay_seconds: float | None = None,
    error_type: str = "",
    error_text: str = "",
) -> dict[str, object]:
    quality_issue_count, quality_issue_codes, quality_issues = _quality_issue_summary(
        result.quality_issues_json if result is not None else "[]"
    )
    result_error = result.error_text if result is not None else ""
    stage_error = result.stage_error_text if result is not None else ""
    effective_error = compact_log_text(error_text or result_error or stage_error)
    effective_error_type = error_type or _error_type(effective_error)
    return {
        "worker_index": worker_index,
        "lane": candidate.lane,
        "pair_id": candidate.pair_id,
        "learning_item_id": candidate.learning_item_id,
        "learning_rank": candidate.learning_rank,
        "pair_lemma_id": candidate.pair_lemma_id,
        "candidate_key": candidate.candidate_key,
        "action": candidate.action,
        "urgency": candidate.urgency,
        "target_gap": None,
        "stage_rank": None,
        "evidence_status": None,
        "evidence_confidence": None,
        "run_id": result.run_id if result is not None else None,
        "work_id": result.work_id if result is not None else None,
        "work_status": result.status if result is not None else None,
        "card_version_id": result.saved_card_version_id if result is not None else None,
        "stage": result.stage_key if result is not None and result.stage_key else None,
        "stage_status": result.stage_status if result is not None else "",
        "stage_attempt": result.stage_attempt if result is not None else None,
        "schema_name": result.schema_name if result is not None else "",
        "provider": result.provider if result is not None else "",
        "transport": result.transport if result is not None else "",
        "trace_id": result.trace_id if result is not None else "",
        "generation_trace_id": result.generation_trace_id if result is not None else "",
        "validation_trace_id": result.validation_trace_id if result is not None else "",
        "quality_source": result.quality_source if result is not None else "",
        "quality_issue_count": quality_issue_count,
        "quality_issue_codes": quality_issue_codes,
        "quality_issues": quality_issues,
        "retry_reason": compact_log_text(
            retry_reason or (result.retry_reason if result is not None else "")
        ),
        "retry_not_before": retry_not_before
        or (result.retry_not_before if result is not None else None),
        "retry_delay_seconds": retry_delay_seconds
        if retry_delay_seconds is not None
        else (result.retry_delay_seconds if result is not None else None),
        "error_type": effective_error_type,
        "error_text": effective_error,
        "outcome": outcome,
        "latency_seconds": round(max(0.0, latency_seconds), 3),
    }


def compact_log_text(value: object, *, limit: int = 500) -> str:
    """Bound one operational message without serializing arbitrary payload objects."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _quality_issue_summary(value: str) -> tuple[int, list[str], list[str]]:
    try:
        issues = json.loads(value)
    except (TypeError, ValueError):
        return 0, [], []
    if not isinstance(issues, list):
        return 0, [], []
    codes: list[str] = []
    messages: list[str] = []
    for issue in issues:
        if not isinstance(issue, str):
            continue
        message = compact_log_text(issue, limit=240)
        if message:
            messages.append(message)
        prefix, separator, _detail = issue.partition(":")
        code = prefix.strip() if separator else "unspecified"
        if not _ISSUE_CODE_RE.fullmatch(code):
            code = "unspecified"
        if code not in codes:
            codes.append(code)
    return len(issues), codes, messages[:4]


def _error_type(error_text: str) -> str:
    prefix, separator, _detail = error_text.partition(":")
    if separator and _ISSUE_CODE_RE.fullmatch(prefix):
        return prefix
    return ""


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return f"<non-json:{type(value).__name__}>"
