"""Immutable product policy for progressive disclosure and scheduling."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from yki.core.learning_state import LEARNING_STAGE_ORDER, LearningStage
from yki.defaults import (
    DEFAULT_FORM_STAGE_ACTIVITY_GAPS,
    DEFAULT_FORM_STAGE_DAY_GAPS,
    DEFAULT_FORM_STAGE_ESCAPE_ACTIVITY_GAPS,
    DEFAULT_FORM_STAGE_ESCAPE_DAY_GAPS,
    DEFAULT_FORM_STAGE_OPEN_DAY_GAPS,
    DEFAULT_FORM_STARVATION_DAYS,
    DEFAULT_FORM_STARVATION_NOVEL_DECISIONS,
    DEFAULT_HARD_OVERDUE_REVIEW_DAYS,
    DEFAULT_MAX_CONSECUTIVE_KNOWN_FORMS,
    DEFAULT_MAX_FORM_DEBT,
    DEFAULT_NOVEL_NEW_LEMMA_RUN,
    DEFAULT_REVIEW_HEAVY_BACKLOG,
    DEFAULT_REVIEW_MEDIUM_BACKLOG,
)


@dataclass(frozen=True)
class StageGate:
    activity_gap: int
    day_gap: int
    open_day_gap: int = 0
    escape_activity_gap: int | None = None
    escape_day_gap: int | None = None


def _default_stage_gates() -> Mapping[LearningStage, StageGate]:
    return MappingProxyType(
        {
            stage: StageGate(
                activity_gap=DEFAULT_FORM_STAGE_ACTIVITY_GAPS[stage],
                day_gap=DEFAULT_FORM_STAGE_DAY_GAPS[stage],
                open_day_gap=DEFAULT_FORM_STAGE_OPEN_DAY_GAPS.get(stage, 0),
                escape_activity_gap=DEFAULT_FORM_STAGE_ESCAPE_ACTIVITY_GAPS.get(stage),
                escape_day_gap=DEFAULT_FORM_STAGE_ESCAPE_DAY_GAPS.get(stage),
            )
            for stage in LEARNING_STAGE_ORDER
        }
    )


@dataclass(frozen=True)
class SchedulerPolicy:
    version: str = "learning-policy-v1"
    stages: tuple[LearningStage, ...] = LEARNING_STAGE_ORDER
    stage_gates: Mapping[LearningStage, StageGate] = field(default_factory=_default_stage_gates)
    prior_consolidated_ratio: float = 0.8
    novel_new_lemma_run: int = DEFAULT_NOVEL_NEW_LEMMA_RUN
    max_form_debt: int = DEFAULT_MAX_FORM_DEBT
    form_starvation_novel_decisions: int = DEFAULT_FORM_STARVATION_NOVEL_DECISIONS
    form_starvation_days: int = DEFAULT_FORM_STARVATION_DAYS
    max_consecutive_known_forms: int = DEFAULT_MAX_CONSECUTIVE_KNOWN_FORMS
    hard_overdue_review_days: int = DEFAULT_HARD_OVERDUE_REVIEW_DAYS
    review_medium_backlog: int = DEFAULT_REVIEW_MEDIUM_BACKLOG
    review_heavy_backlog: int = DEFAULT_REVIEW_HEAVY_BACKLOG

    def __post_init__(self) -> None:
        object.__setattr__(self, "stage_gates", MappingProxyType(dict(self.stage_gates)))
        if not self.version.strip():
            raise ValueError("learning policy version must not be empty")
        if self.stages != LEARNING_STAGE_ORDER:
            raise ValueError("the first policy uses the canonical four-stage order")
        if set(self.stage_gates) != set(self.stages):
            raise ValueError("every learning stage requires one gate")
        for stage, gate in self.stage_gates.items():
            fixed_gaps = (gate.activity_gap, gate.day_gap, gate.open_day_gap)
            if any(value < 0 for value in fixed_gaps):
                raise ValueError(f"{stage} stage gaps must be non-negative")
            escape_gaps = (gate.escape_activity_gap, gate.escape_day_gap)
            if (escape_gaps[0] is None) != (escape_gaps[1] is None):
                raise ValueError(f"{stage} escape gaps must be configured together")
            if any(value is not None and value < 0 for value in escape_gaps):
                raise ValueError(f"{stage} escape gaps must be non-negative")
        if not 0 < self.prior_consolidated_ratio <= 1:
            raise ValueError("prior consolidated ratio must be in (0, 1]")
        if self.novel_new_lemma_run != DEFAULT_NOVEL_NEW_LEMMA_RUN:
            raise ValueError("the first policy uses the canonical 3:1 novel pattern")
        if not 0 <= self.max_form_debt <= DEFAULT_MAX_FORM_DEBT:
            raise ValueError("novel run and debt policy are invalid")
        if self.form_starvation_novel_decisions < 1 or self.form_starvation_days < 1:
            raise ValueError("form starvation thresholds must be positive")
        if self.max_consecutive_known_forms != DEFAULT_MAX_CONSECUTIVE_KNOWN_FORMS:
            raise ValueError("the first policy permits exactly one consecutive known form")
        if self.hard_overdue_review_days < 0:
            raise ValueError("hard-overdue review days must be non-negative")
        if (
            self.review_medium_backlog < 1
            or self.review_heavy_backlog <= self.review_medium_backlog
        ):
            raise ValueError("review backlog thresholds must be positive and increasing")
