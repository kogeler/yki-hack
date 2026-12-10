"""Pure progressive form eligibility and one-pending-form refresh policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from yki.core.learning_policy import SchedulerPolicy
from yki.core.learning_state import LearningStage


@dataclass(frozen=True)
class FormLearningProgress:
    first_presented_at: datetime
    last_presented_at: datetime
    last_quality: int | None
    repetitions: int
    interval_days: int
    lapses: int = 0

    @property
    def acquired(self) -> bool:
        return self.last_quality is not None and self.last_quality >= 3 and self.repetitions >= 1

    @property
    def stable(self) -> bool:
        return self.acquired and self.repetitions >= 2 and self.interval_days >= 6

    @property
    def consolidated(self) -> bool:
        return self.acquired and self.repetitions >= 3 and self.interval_days >= 14


@dataclass(frozen=True)
class DisclosureFormCandidate:
    learning_item_id: int
    lexeme_form_id: int
    slot_id: str
    stage: LearningStage
    stage_rank: int
    catalog_order: int
    progress: FormLearningProgress | None = None


@dataclass(frozen=True)
class LemmaDisclosureSnapshot:
    pair_lemma_id: int
    learning_rank: int
    highest_unlocked_stage: LearningStage
    first_presented_at: datetime
    first_presented_activity_seq: int
    last_form_presented_at: datetime
    last_form_presented_activity_seq: int
    pair_novel_presentation_seq: int
    pending_learning_item_id: int | None
    pending_eligible_at: datetime | None
    pending_eligible_novel_seq: int | None
    state_version: int
    forms: tuple[DisclosureFormCandidate, ...]


DisclosureAction = Literal["retain", "create", "none"]


@dataclass(frozen=True)
class DisclosureRefresh:
    action: DisclosureAction
    reason_code: str
    pending: DisclosureFormCandidate | None
    highest_unlocked_stage: LearningStage
    eligible_at: datetime | None
    eligible_novel_seq: int | None
    expected_state_version: int


def refresh_lemma_disclosure(
    snapshot: LemmaDisclosureSnapshot,
    *,
    activity_seq: int,
    now: datetime,
    policy: SchedulerPolicy,
) -> DisclosureRefresh:
    """Return at most one retained/new pending target without doing I/O."""
    forms = tuple(
        sorted(
            snapshot.forms,
            key=lambda item: (
                policy.stages.index(item.stage),
                item.stage_rank,
                item.catalog_order,
                item.slot_id,
                item.learning_item_id,
            ),
        )
    )
    if len({form.learning_item_id for form in forms}) != len(forms):
        raise ValueError("disclosure candidates require unique learning item IDs")
    if snapshot.pending_learning_item_id is not None:
        pending = next(
            (form for form in forms if form.learning_item_id == snapshot.pending_learning_item_id),
            None,
        )
        return DisclosureRefresh(
            action="retain",
            reason_code="pending_form_retained" if pending else "pending_item_outside_projection",
            pending=pending,
            highest_unlocked_stage=snapshot.highest_unlocked_stage,
            eligible_at=snapshot.pending_eligible_at,
            eligible_novel_seq=snapshot.pending_eligible_novel_seq,
            expected_state_version=snapshot.state_version,
        )

    # A newly disclosed form must not outrun any previously introduced form
    # that is unanswered or currently lapsed. Reacquisition clears the pause;
    # already-open stages remain open and an existing pending target is retained.
    if any(form.progress is not None and not form.progress.acquired for form in forms):
        return _none(snapshot, reason="introduced_form_not_acquired")

    current_index = policy.stages.index(snapshot.highest_unlocked_stage)
    current_forms = tuple(form for form in forms if form.stage == snapshot.highest_unlocked_stage)
    current_target = next((form for form in current_forms if form.progress is None), None)
    if current_target is not None:
        if _within_stage_gate(
            target=current_target,
            stage_forms=current_forms,
            snapshot=snapshot,
            activity_seq=activity_seq,
            now=now,
            policy=policy,
        ):
            return _created(snapshot, current_target, now=now, reason="within_stage_gate_passed")
        return _none(snapshot, reason="within_stage_gate_blocked")

    next_target: DisclosureFormCandidate | None = None
    next_stage: LearningStage | None = None
    for stage in policy.stages[current_index + 1 :]:
        stage_forms = tuple(form for form in forms if form.stage == stage)
        if not stage_forms:
            continue
        candidate = next((form for form in stage_forms if form.progress is None), None)
        if candidate is not None:
            next_target = candidate
            next_stage = stage
            break
    if next_target is None or next_stage is None:
        return _none(snapshot, reason="projection_exhausted")

    normal = _normal_open_gate(
        target_stage=next_stage,
        forms=forms,
        snapshot=snapshot,
        activity_seq=activity_seq,
        now=now,
        policy=policy,
    )
    escape = _escape_open_gate(
        target_stage=next_stage,
        forms=forms,
        snapshot=snapshot,
        activity_seq=activity_seq,
        now=now,
        policy=policy,
    )
    if normal or escape:
        reason = "stage_normal_gate_passed" if normal else "stage_escape_gate_passed"
        return DisclosureRefresh(
            action="create",
            reason_code=reason,
            pending=next_target,
            highest_unlocked_stage=next_stage,
            eligible_at=now,
            eligible_novel_seq=snapshot.pair_novel_presentation_seq,
            expected_state_version=snapshot.state_version,
        )
    return _none(snapshot, reason="next_stage_gate_blocked")


def _within_stage_gate(
    *,
    target: DisclosureFormCandidate,
    stage_forms: tuple[DisclosureFormCandidate, ...],
    snapshot: LemmaDisclosureSnapshot,
    activity_seq: int,
    now: datetime,
    policy: SchedulerPolicy,
) -> bool:
    target_index = stage_forms.index(target)
    if target_index > 0:
        previous = stage_forms[target_index - 1]
        if previous.progress is None or not previous.progress.acquired:
            return False
    gate = policy.stage_gates[target.stage]
    return _spacing_passes(
        activity_seq=activity_seq,
        last_activity_seq=snapshot.last_form_presented_activity_seq,
        activity_gap=gate.activity_gap,
        now=now,
        last_at=snapshot.last_form_presented_at,
        day_gap=gate.day_gap,
    )


def _normal_open_gate(
    *,
    target_stage: LearningStage,
    forms: tuple[DisclosureFormCandidate, ...],
    snapshot: LemmaDisclosureSnapshot,
    activity_seq: int,
    now: datetime,
    policy: SchedulerPolicy,
) -> bool:
    target_index = policy.stages.index(target_stage)
    prior = tuple(form for form in forms if policy.stages.index(form.stage) < target_index)
    if not prior:
        return False
    if target_stage == "common":
        maturity_passes = all(form.progress is not None and form.progress.stable for form in prior)
    else:
        previous_stage = max(
            {form.stage for form in prior},
            key=policy.stages.index,
        )
        previous_introduced = any(
            form.stage == previous_stage and form.progress is not None for form in prior
        )
        consolidated = sum(
            form.progress is not None and form.progress.consolidated for form in prior
        )
        maturity_passes = previous_introduced and (
            consolidated / len(prior) >= policy.prior_consolidated_ratio
        )
    if not maturity_passes:
        return False
    gate = policy.stage_gates[target_stage]
    return _spacing_passes(
        activity_seq=activity_seq,
        last_activity_seq=snapshot.last_form_presented_activity_seq,
        activity_gap=gate.activity_gap,
        now=now,
        last_at=snapshot.last_form_presented_at,
        day_gap=gate.day_gap,
    ) and now - snapshot.first_presented_at >= timedelta(days=gate.open_day_gap)


def _escape_open_gate(
    *,
    target_stage: LearningStage,
    forms: tuple[DisclosureFormCandidate, ...],
    snapshot: LemmaDisclosureSnapshot,
    activity_seq: int,
    now: datetime,
    policy: SchedulerPolicy,
) -> bool:
    target_index = policy.stages.index(target_stage)
    prior = tuple(form for form in forms if policy.stages.index(form.stage) < target_index)
    gate = policy.stage_gates[target_stage]
    if gate.escape_activity_gap is None or gate.escape_day_gap is None or not prior:
        return False
    if not all(form.progress is not None and form.progress.acquired for form in prior):
        return False
    return (
        activity_seq - snapshot.first_presented_activity_seq >= gate.escape_activity_gap
        and now - snapshot.first_presented_at >= timedelta(days=gate.escape_day_gap)
    )


def _spacing_passes(
    *,
    activity_seq: int,
    last_activity_seq: int,
    activity_gap: int,
    now: datetime,
    last_at: datetime,
    day_gap: int,
) -> bool:
    return activity_seq - last_activity_seq >= activity_gap and now - last_at >= timedelta(
        days=day_gap
    )


def _created(
    snapshot: LemmaDisclosureSnapshot,
    target: DisclosureFormCandidate,
    *,
    now: datetime,
    reason: str,
) -> DisclosureRefresh:
    return DisclosureRefresh(
        action="create",
        reason_code=reason,
        pending=target,
        highest_unlocked_stage=snapshot.highest_unlocked_stage,
        eligible_at=now,
        eligible_novel_seq=snapshot.pair_novel_presentation_seq,
        expected_state_version=snapshot.state_version,
    )


def _none(snapshot: LemmaDisclosureSnapshot, *, reason: str) -> DisclosureRefresh:
    return DisclosureRefresh(
        action="none",
        reason_code=reason,
        pending=None,
        highest_unlocked_stage=snapshot.highest_unlocked_stage,
        eligible_at=None,
        eligible_novel_seq=None,
        expected_state_version=snapshot.state_version,
    )
