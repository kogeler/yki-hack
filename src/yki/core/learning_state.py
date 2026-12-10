"""Typed user-owned learning, decision, SRS, and outbox state."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from yki.core.models import Mode

DecisionKind = Literal["new_lemma", "new_form", "review"]
DecisionState = Literal["reserved", "presented", "answering", "completed"]
LearningStage = Literal["core", "common", "secondary", "rare"]
OutboxEventKind = Literal[
    "anchor_hwm",
    "form_demand",
    "demand_cancel",
    "pair_deactivate",
]
GenerationTriggerKind = Literal["anchor_rank", "form_item"]

LEARNING_STAGE_ORDER: tuple[LearningStage, ...] = (
    "core",
    "common",
    "secondary",
    "rare",
)


@dataclass(frozen=True)
class OutboxEvent:
    event_key: str
    event_kind: OutboxEventKind
    payload: dict[str, object]


@dataclass(frozen=True)
class GenerationTrigger:
    """One learner-owned request for previously unavailable novel content."""

    trigger_key: str
    session_id: int
    pair_id: int
    topic_id: str
    mode: Mode
    demand_kind: GenerationTriggerKind
    learning_rank: int | None = None
    learning_item_id: int | None = None


@dataclass(frozen=True)
class GenerationTriggerAdmission:
    """Atomic rolling-window decision for one or more generation triggers."""

    admitted_trigger_keys: tuple[str, ...]
    blocked_trigger_keys: tuple[str, ...]
    events_in_window: int
    retry_at: datetime | None


@dataclass(frozen=True)
class TelegramAccessState:
    """Last durable Telegram identity observation and access classification."""

    access_allowed: bool | None
    generation_quota_enabled: bool | None
    username: str | None
    username_observed: bool


@dataclass(frozen=True)
class DecisionReservation:
    reservation_key: str
    decision_kind: DecisionKind
    reason_code: str
    pair_id: int
    pair_lemma_id: int
    learning_item_id: int
    card_version_id: int
    lexeme_id: int
    lexeme_form_id: int
    topic_id: str
    mode: Mode
    learning_rank: int
    lemma: str
    slot_id: str
    stage: LearningStage
    is_anchor: bool
    is_novel: bool
    catalog_content_signature: str
    projection_signature: str
    ranking_policy_version: str
    payload: dict[str, object] = field(default_factory=dict)
    policy_version: str = "learning-policy-v1"


@dataclass(frozen=True)
class ActiveDecision:
    decision_id: int
    reservation: DecisionReservation
    decision_state: DecisionState
    presentation_confirmed: bool
    failure_application_id: str | None
    success_application_id: str | None
    reserved_at: datetime
    presented_at: datetime | None
    completed_at: datetime | None


@dataclass(frozen=True)
class CompletedSessionRecovery:
    """A committed outcome whose still-open session envelope needs replay."""

    decision: ActiveDecision
    units_completed: int
    units_correct: int


@dataclass(frozen=True)
class UserPairState:
    pair_id: int
    topic_id: str
    mode: Mode
    next_new_lemma_rank: int
    novel_presentation_seq: int
    new_lane_phase: int
    known_form_debt: int
    last_novel_decision_id: int | None
    last_novel_kind: Literal["new_lemma", "known_form"] | None
    last_completed_activity_seq: int
    policy_version: str


@dataclass(frozen=True)
class UserLemmaState:
    pair_lemma_id: int
    pair_id: int
    lexeme_id: int
    learning_rank: int
    lemma: str
    first_presented_at: datetime | None
    first_presented_activity_seq: int | None
    highest_unlocked_stage: LearningStage
    stage_unlocked_at: datetime | None
    stage_unlocked_activity_seq: int | None
    last_form_presented_at: datetime | None
    last_form_presented_activity_seq: int | None
    last_form_presented_novel_seq: int | None
    pending_learning_item_id: int | None
    pending_eligible_at: datetime | None
    pending_eligible_novel_seq: int | None
    state_version: int


@dataclass(frozen=True)
class UserFormState:
    learning_item_id: int
    pair_id: int
    pair_lemma_id: int
    lexeme_id: int
    lexeme_form_id: int
    last_card_version_id: int
    topic_id: str
    mode: Mode
    learning_rank: int
    lemma: str
    slot_id: str
    stage: LearningStage
    is_anchor: bool
    first_presented_at: datetime
    last_presented_at: datetime
    presentation_count: int
    last_presentation_decision_id: int
    failure_application_id: str | None
    success_application_id: str | None
    last_answer: str | None
    last_quality: int | None
    attempts: int
    failures: int
    lapses: int
    correct_streak: int
    easiness: float
    repetitions: int
    interval_days: int
    next_review_at: datetime
    suspended_at: datetime | None

    @property
    def introduced(self) -> bool:
        return True

    @property
    def unanswered(self) -> bool:
        return self.suspended_at is None and self.last_quality is None

    @property
    def acquired(self) -> bool:
        return self.last_quality is not None and self.last_quality >= 3 and self.repetitions >= 1

    @property
    def stable(self) -> bool:
        return self.acquired and self.repetitions >= 2 and self.interval_days >= 6

    @property
    def consolidated(self) -> bool:
        return self.acquired and self.repetitions >= 3 and self.interval_days >= 14

    def due(self, now: datetime) -> bool:
        return self.suspended_at is None and self.next_review_at <= now


@dataclass(frozen=True)
class SchedulerUserState:
    activity_seq: int
    next_decision_seq: int
    pairs: tuple[UserPairState, ...]
    lemmas: tuple[UserLemmaState, ...]
    forms: tuple[UserFormState, ...]
    due_forms: tuple[UserFormState, ...]
    active_decision: ActiveDecision | None


@dataclass(frozen=True)
class OutcomeApplication:
    applied: bool
    completed: bool
    activity_seq: int
    form: UserFormState


@dataclass(frozen=True)
class UserLearningStats:
    lemmas_introduced: int
    forms_introduced: int
    forms_acquired: int
    forms_stable: int
    forms_consolidated: int
    forms_due: int
    sessions: int
    units_completed: int
    units_correct: int
