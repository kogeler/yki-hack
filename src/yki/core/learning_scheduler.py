"""Pure deterministic scheduler over immutable user/shared snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from yki.core.learning_policy import SchedulerPolicy
from yki.core.learning_state import LearningStage

CandidateLane = Literal["unanswered", "review", "new_lemma", "known_form"]
DecisionKind = Literal[
    "restore",
    "retry",
    "unanswered",
    "review",
    "new_lemma",
    "known_form",
    "no_ready_content",
]
DemandKind = Literal["anchor_rank", "form_item"]


@dataclass(frozen=True)
class SchedulerCandidate:
    lane: CandidateLane
    pair_id: int
    pair_lemma_id: int
    learning_item_id: int
    learning_rank: int
    ready: bool
    is_anchor: bool = False
    first_presented_at: datetime | None = None
    next_review_at: datetime | None = None
    repetitions: int = 0
    easiness: float = 2.5
    eligible_at: datetime | None = None
    eligible_novel_seq: int | None = None
    last_lemma_extended_at: datetime | None = None
    stage: LearningStage = "core"
    stage_rank: int = 1


@dataclass(frozen=True)
class PairSchedulingState:
    pair_id: int
    next_new_lemma_rank: int
    novel_presentation_seq: int
    new_lane_phase: int
    known_form_debt: int
    last_novel_kind: Literal["new_lemma", "known_form"] | None = None


@dataclass(frozen=True)
class SupplyDemand:
    kind: DemandKind
    pair_id: int
    learning_rank: int | None = None
    learning_item_id: int | None = None


@dataclass(frozen=True)
class SchedulingDecision:
    kind: DecisionKind
    reason_code: str
    candidate: SchedulerCandidate | None
    tie_break: tuple[object, ...]
    missing_demands: tuple[SupplyDemand, ...] = ()
    debt_delta: int = 0


@dataclass(frozen=True)
class SchedulerSnapshot:
    now: datetime
    pair: PairSchedulingState
    candidates: tuple[SchedulerCandidate, ...]
    due_backlog_at_session_start: int
    review_pattern_position: int
    pinned_decision: SchedulingDecision | None = None
    retry_candidate: SchedulerCandidate | None = None


def choose_scheduling_decision(
    snapshot: SchedulerSnapshot,
    *,
    policy: SchedulerPolicy,
) -> SchedulingDecision:
    """Choose one explainable action; identical snapshots return identical output."""
    if snapshot.pinned_decision is not None:
        pinned = snapshot.pinned_decision
        return SchedulingDecision(
            kind="restore",
            reason_code="restore_unfinished_decision",
            candidate=pinned.candidate,
            tie_break=pinned.tie_break,
            missing_demands=pinned.missing_demands,
            debt_delta=0,
        )
    if snapshot.retry_candidate is not None:
        return _candidate_decision(
            "retry",
            "retry_incorrect_same_item",
            snapshot.retry_candidate,
            tie_break=(snapshot.retry_candidate.learning_item_id,),
        )

    candidates = tuple(snapshot.candidates)
    unanswered = sorted(
        (candidate for candidate in candidates if candidate.lane == "unanswered"),
        key=lambda item: (
            0
            if item.is_anchor
            and item.pair_id == snapshot.pair.pair_id
            and item.learning_rank == snapshot.pair.next_new_lemma_rank
            else 1,
            item.first_presented_at or datetime.max.replace(tzinfo=snapshot.now.tzinfo),
            item.learning_item_id,
        ),
    )
    unanswered_demands = (
        (_repair_demand(unanswered[0]),) if unanswered and not unanswered[0].ready else ()
    )
    ready_unanswered = tuple(candidate for candidate in unanswered if candidate.ready)
    if ready_unanswered:
        selected = ready_unanswered[0]
        blocking = (
            selected.is_anchor
            and selected.pair_id == snapshot.pair.pair_id
            and selected.learning_rank == snapshot.pair.next_new_lemma_rank
        )
        return _candidate_decision(
            "unanswered",
            "recover_blocking_unanswered_anchor" if blocking else "recover_oldest_unanswered",
            selected,
            tie_break=(
                int(not blocking),
                selected.first_presented_at,
                selected.learning_item_id,
            ),
            missing_demands=unanswered_demands,
        )

    reviews = sorted(
        (
            candidate
            for candidate in candidates
            if candidate.lane == "review"
            and candidate.next_review_at is not None
            and candidate.next_review_at <= snapshot.now
        ),
        key=lambda item: (
            item.next_review_at,
            item.repetitions,
            item.easiness,
            item.learning_item_id,
        ),
    )
    review_demands = (_repair_demand(reviews[0]),) if reviews and not reviews[0].ready else ()
    recovery_demands = tuple(dict.fromkeys((*unanswered_demands, *review_demands)))
    ready_reviews = tuple(candidate for candidate in reviews if candidate.ready)
    if (
        reviews
        and snapshot.now - reviews[0].next_review_at
        >= timedelta(days=policy.hard_overdue_review_days)
        and ready_reviews
    ):
        selected = ready_reviews[0]
        return _candidate_decision(
            "review",
            ("hard_overdue_review" if reviews[0].ready else "hard_overdue_review_ready_fallback"),
            selected,
            tie_break=_review_tie(selected),
            missing_demands=recovery_demands,
        )

    review_turn = _review_pattern(snapshot, policy=policy) == "R"
    if review_turn and ready_reviews:
        selected = ready_reviews[0]
        return _candidate_decision(
            "review",
            "session_review_pattern",
            selected,
            tie_break=_review_tie(selected),
            missing_demands=recovery_demands,
        )

    novel = _choose_novel(snapshot, policy=policy)
    novel = _merge_missing_demands(novel, recovery_demands)
    if novel.kind != "no_ready_content":
        return novel
    if ready_reviews:
        selected = ready_reviews[0]
        return SchedulingDecision(
            kind="review",
            reason_code="novel_unavailable_review_fallback",
            candidate=selected,
            tie_break=_review_tie(selected),
            missing_demands=novel.missing_demands,
            debt_delta=novel.debt_delta,
        )
    return novel


def _choose_novel(
    snapshot: SchedulerSnapshot,
    *,
    policy: SchedulerPolicy,
) -> SchedulingDecision:
    pair = snapshot.pair
    candidates = snapshot.candidates
    new_candidates = sorted(
        (
            candidate
            for candidate in candidates
            if candidate.lane == "new_lemma"
            and candidate.pair_id == pair.pair_id
            and candidate.is_anchor
            and candidate.learning_rank == pair.next_new_lemma_rank
        ),
        key=lambda item: (item.learning_rank, item.learning_item_id),
    )
    ready_new = next((candidate for candidate in new_candidates if candidate.ready), None)
    missing_new = tuple(candidate for candidate in new_candidates if not candidate.ready)

    form_candidates = sorted(
        (
            candidate
            for candidate in candidates
            if candidate.lane == "known_form" and candidate.pair_id == pair.pair_id
        ),
        key=lambda item: _form_tie(item, snapshot=snapshot, policy=policy),
    )
    ready_forms = tuple(candidate for candidate in form_candidates if candidate.ready)
    missing_forms = tuple(candidate for candidate in form_candidates if not candidate.ready)
    starved = tuple(
        candidate
        for candidate in ready_forms
        if _form_is_starved(candidate, snapshot=snapshot, policy=policy)
    )
    if starved:
        selected = starved[0]
        return _candidate_decision(
            "known_form",
            "known_form_starvation_deadline",
            selected,
            tie_break=_form_tie(selected, snapshot=snapshot, policy=policy),
            debt_delta=-1 if pair.known_form_debt > 0 else 0,
        )

    phase_prefers_form = pair.new_lane_phase >= policy.novel_new_lemma_run
    debt_prefers_form = pair.known_form_debt > 0
    prefer_form = phase_prefers_form or debt_prefers_form or ready_new is None
    consecutive_guard = (
        pair.last_novel_kind == "known_form"
        and ready_new is not None
        and policy.max_consecutive_known_forms <= 1
    )

    if prefer_form and ready_forms and not consecutive_guard:
        selected = ready_forms[0]
        reason = "known_form_debt" if debt_prefers_form else "known_form_phase"
        if ready_new is None and not phase_prefers_form and not debt_prefers_form:
            reason = "new_lemma_unavailable_known_form_fallback"
        missing_demands: tuple[SupplyDemand, ...] = ()
        if reason == "new_lemma_unavailable_known_form_fallback":
            missing_demands = _missing_or_absent_anchor_demand(
                pair,
                new_candidates=tuple(new_candidates),
                missing=missing_new,
            )
        return _candidate_decision(
            "known_form",
            reason,
            selected,
            tie_break=_form_tie(selected, snapshot=snapshot, policy=policy),
            debt_delta=-1 if pair.known_form_debt > 0 else 0,
            missing_demands=missing_demands,
        )

    displaced_form = prefer_form and (bool(form_candidates) or consecutive_guard)
    if ready_new is not None:
        reason = "new_lemma_phase"
        if consecutive_guard:
            reason = "consecutive_known_form_guard"
        elif prefer_form and missing_forms:
            reason = "missing_known_form_new_lemma_fallback"
        return SchedulingDecision(
            kind="new_lemma",
            reason_code=reason,
            candidate=ready_new,
            tie_break=(ready_new.learning_rank, ready_new.learning_item_id),
            missing_demands=_missing_form_demands(missing_forms[:1]),
            debt_delta=_debt_accrual(pair, policy=policy) if displaced_form else 0,
        )

    if ready_forms:
        selected = ready_forms[0]
        return _candidate_decision(
            "known_form",
            "new_lemma_missing_known_form_fallback",
            selected,
            tie_break=_form_tie(selected, snapshot=snapshot, policy=policy),
            debt_delta=-1 if pair.known_form_debt > 0 else 0,
            missing_demands=_missing_anchor_demands(pair, missing_new),
        )

    demands = (
        *_missing_anchor_demands(pair, missing_new),
        *_missing_form_demands(missing_forms[:1]),
    )
    if not new_candidates:
        demands = (
            SupplyDemand(
                kind="anchor_rank",
                pair_id=pair.pair_id,
                learning_rank=pair.next_new_lemma_rank,
            ),
            *_missing_form_demands(missing_forms[:1]),
        )
    return SchedulingDecision(
        kind="no_ready_content",
        reason_code="no_ready_novel_or_review_content",
        candidate=None,
        tie_break=(pair.next_new_lemma_rank,),
        missing_demands=tuple(dict.fromkeys(demands)),
        debt_delta=(
            _debt_accrual(pair, policy=policy)
            if (phase_prefers_form or debt_prefers_form) and bool(form_candidates)
            else 0
        ),
    )


def _review_pattern(snapshot: SchedulerSnapshot, *, policy: SchedulerPolicy) -> str:
    due = max(0, snapshot.due_backlog_at_session_start)
    if due == 0:
        pattern = ("N",)
    elif due < policy.review_medium_backlog:
        pattern = ("N", "N", "R")
    elif due < policy.review_heavy_backlog:
        pattern = ("N", "R")
    else:
        pattern = ("N", "R", "R")
    return pattern[snapshot.review_pattern_position % len(pattern)]


def _form_is_starved(
    candidate: SchedulerCandidate,
    *,
    snapshot: SchedulerSnapshot,
    policy: SchedulerPolicy,
) -> bool:
    if (
        not candidate.ready
        or candidate.eligible_at is None
        or candidate.eligible_novel_seq is None
    ):
        return False
    return (
        snapshot.pair.novel_presentation_seq - candidate.eligible_novel_seq
        >= policy.form_starvation_novel_decisions
        or snapshot.now - candidate.eligible_at >= timedelta(days=policy.form_starvation_days)
    )


def _form_tie(
    candidate: SchedulerCandidate,
    *,
    snapshot: SchedulerSnapshot,
    policy: SchedulerPolicy,
) -> tuple[object, ...]:
    return (
        0 if _form_is_starved(candidate, snapshot=snapshot, policy=policy) else 1,
        candidate.eligible_novel_seq if candidate.eligible_novel_seq is not None else 10**18,
        candidate.eligible_at or datetime.max.replace(tzinfo=snapshot.now.tzinfo),
        candidate.last_lemma_extended_at or datetime.min.replace(tzinfo=snapshot.now.tzinfo),
        policy.stages.index(candidate.stage),
        candidate.learning_rank,
        candidate.stage_rank,
        candidate.learning_item_id,
    )


def _review_tie(candidate: SchedulerCandidate) -> tuple[object, ...]:
    return (
        candidate.next_review_at,
        candidate.repetitions,
        candidate.easiness,
        candidate.learning_item_id,
    )


def _candidate_decision(
    kind: DecisionKind,
    reason: str,
    candidate: SchedulerCandidate,
    *,
    tie_break: tuple[object, ...],
    missing_demands: tuple[SupplyDemand, ...] = (),
    debt_delta: int = 0,
) -> SchedulingDecision:
    return SchedulingDecision(
        kind=kind,
        reason_code=reason,
        candidate=candidate,
        tie_break=tie_break,
        missing_demands=missing_demands,
        debt_delta=debt_delta,
    )


def _missing_anchor_demands(
    pair: PairSchedulingState,
    missing: tuple[SchedulerCandidate, ...],
) -> tuple[SupplyDemand, ...]:
    if not missing:
        return ()
    return (
        SupplyDemand(
            kind="anchor_rank",
            pair_id=pair.pair_id,
            learning_rank=pair.next_new_lemma_rank,
        ),
    )


def _missing_or_absent_anchor_demand(
    pair: PairSchedulingState,
    *,
    new_candidates: tuple[SchedulerCandidate, ...],
    missing: tuple[SchedulerCandidate, ...],
) -> tuple[SupplyDemand, ...]:
    if new_candidates:
        return _missing_anchor_demands(pair, missing)
    return (
        SupplyDemand(
            kind="anchor_rank",
            pair_id=pair.pair_id,
            learning_rank=pair.next_new_lemma_rank,
        ),
    )


def _missing_form_demands(
    missing: tuple[SchedulerCandidate, ...],
) -> tuple[SupplyDemand, ...]:
    return tuple(
        SupplyDemand(
            kind="form_item",
            pair_id=candidate.pair_id,
            learning_item_id=candidate.learning_item_id,
        )
        for candidate in missing
    )


def _repair_demand(candidate: SchedulerCandidate) -> SupplyDemand:
    if candidate.is_anchor:
        return SupplyDemand(
            kind="anchor_rank",
            pair_id=candidate.pair_id,
            learning_rank=candidate.learning_rank,
        )
    return SupplyDemand(
        kind="form_item",
        pair_id=candidate.pair_id,
        learning_item_id=candidate.learning_item_id,
    )


def _merge_missing_demands(
    decision: SchedulingDecision,
    demands: tuple[SupplyDemand, ...],
) -> SchedulingDecision:
    merged = tuple(dict.fromkeys((*demands, *decision.missing_demands)))
    if merged == decision.missing_demands:
        return decision
    return SchedulingDecision(
        kind=decision.kind,
        reason_code=decision.reason_code,
        candidate=decision.candidate,
        tie_break=decision.tie_break,
        missing_demands=merged,
        debt_delta=decision.debt_delta,
    )


def _debt_accrual(pair: PairSchedulingState, *, policy: SchedulerPolicy) -> int:
    return int(pair.known_form_debt < policy.max_form_debt)
