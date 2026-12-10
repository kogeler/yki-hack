"""Boundary tests for pure progressive form disclosure."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from yki.core.form_disclosure import (
    DisclosureFormCandidate,
    FormLearningProgress,
    LemmaDisclosureSnapshot,
    refresh_lemma_disclosure,
)
from yki.core.learning_policy import SchedulerPolicy

NOW = datetime(2026, 8, 23, tzinfo=timezone.utc)
POLICY = SchedulerPolicy()


def _progress(kind: str, *, at: datetime | None = None) -> FormLearningProgress:
    values = {
        "failed": (1, 0, 0),
        "acquired": (4, 1, 1),
        "stable": (4, 2, 6),
        "consolidated": (4, 3, 14),
    }
    quality, repetitions, interval = values[kind]
    presented = at or NOW - timedelta(days=200)
    return FormLearningProgress(
        first_presented_at=presented,
        last_presented_at=presented,
        last_quality=quality,
        repetitions=repetitions,
        interval_days=interval,
        lapses=int(kind == "failed"),
    )


def _form(
    item_id: int,
    stage: str,
    rank: int,
    progress: FormLearningProgress | None,
) -> DisclosureFormCandidate:
    return DisclosureFormCandidate(
        learning_item_id=item_id,
        lexeme_form_id=item_id + 100,
        slot_id=f"slot-{item_id}",
        stage=stage,  # type: ignore[arg-type]
        stage_rank=rank,
        catalog_order=item_id,
        progress=progress,
    )


def _snapshot(
    forms: tuple[DisclosureFormCandidate, ...],
    *,
    highest: str = "core",
    first_at: datetime = NOW - timedelta(days=200),
    first_activity: int = 0,
    last_at: datetime = NOW - timedelta(days=200),
    last_activity: int = 0,
    pending: int | None = None,
) -> LemmaDisclosureSnapshot:
    return LemmaDisclosureSnapshot(
        pair_lemma_id=10,
        learning_rank=1,
        highest_unlocked_stage=highest,  # type: ignore[arg-type]
        first_presented_at=first_at,
        first_presented_activity_seq=first_activity,
        last_form_presented_at=last_at,
        last_form_presented_activity_seq=last_activity,
        pair_novel_presentation_seq=20,
        pending_learning_item_id=pending,
        pending_eligible_at=NOW - timedelta(days=2) if pending else None,
        pending_eligible_novel_seq=18 if pending else None,
        state_version=3,
        forms=forms,
    )


@pytest.mark.parametrize(
    "activity_delta,expected",
    [(2, "none"), (3, "create")],
)
def test_core_continuation_activity_boundary(activity_delta, expected):
    snapshot = _snapshot(
        (
            _form(1, "core", 1, _progress("acquired")),
            _form(2, "core", 2, None),
        ),
        last_activity=10,
        last_at=NOW,
    )
    result = refresh_lemma_disclosure(
        snapshot,
        activity_seq=10 + activity_delta,
        now=NOW,
        policy=POLICY,
    )
    assert result.action == expected


@pytest.mark.parametrize(
    "stage,activity_gap,first_days,last_days,prior_count",
    [
        ("common", 8, 2, 2, 2),
        ("secondary", 24, 14, 7, 5),
        ("rare", 60, 45, 30, 5),
    ],
)
def test_every_normal_stage_open_gate_boundary(
    stage,
    activity_gap,
    first_days,
    last_days,
    prior_count,
):
    stage_index = POLICY.stages.index(stage)
    prior_stages = POLICY.stages[:stage_index]
    prior = tuple(
        _form(
            index + 1,
            prior_stages[min(index, len(prior_stages) - 1)],
            index + 1,
            _progress("stable" if stage == "common" else "consolidated"),
        )
        for index in range(prior_count)
    )
    target = _form(100, stage, 1, None)
    highest = prior_stages[-1]
    snapshot = _snapshot(
        (*prior, target),
        highest=highest,
        first_at=NOW - timedelta(days=first_days),
        last_at=NOW - timedelta(days=last_days),
        last_activity=10,
    )

    passed = refresh_lemma_disclosure(
        snapshot,
        activity_seq=10 + activity_gap,
        now=NOW,
        policy=POLICY,
    )
    blocked = refresh_lemma_disclosure(
        snapshot,
        activity_seq=10 + activity_gap - 1,
        now=NOW,
        policy=POLICY,
    )
    assert passed.action == "create"
    assert passed.highest_unlocked_stage == stage
    assert blocked.action == "none"


@pytest.mark.parametrize(
    "stage,activity_age,day_age",
    [("common", 24, 14), ("secondary", 80, 60), ("rare", 200, 180)],
)
def test_every_slow_escape_gate_requires_all_prior_acquired(stage, activity_age, day_age):
    stage_index = POLICY.stages.index(stage)
    prior = tuple(
        _form(index + 1, prior_stage, 1, _progress("acquired"))
        for index, prior_stage in enumerate(POLICY.stages[:stage_index])
    )
    snapshot = _snapshot(
        (*prior, _form(100, stage, 1, None)),
        highest=POLICY.stages[stage_index - 1],
        first_at=NOW - timedelta(days=day_age),
        first_activity=10,
        last_at=NOW,
        last_activity=10 + activity_age,
    )
    passed = refresh_lemma_disclosure(
        snapshot,
        activity_seq=10 + activity_age,
        now=NOW,
        policy=POLICY,
    )
    assert passed.action == "create"
    assert passed.reason_code == "stage_escape_gate_passed"

    failed_prior = (*prior[:-1], _form(90, prior[-1].stage, 1, _progress("failed")))
    blocked = refresh_lemma_disclosure(
        _snapshot(
            (*failed_prior, _form(100, stage, 1, None)),
            highest=POLICY.stages[stage_index - 1],
            first_at=NOW - timedelta(days=day_age),
            first_activity=10,
            last_at=NOW,
            last_activity=10 + activity_age,
        ),
        activity_seq=10 + activity_age,
        now=NOW,
        policy=POLICY,
    )
    assert blocked.action == "none"


def test_pending_is_retained_and_lapse_never_relocks_open_stage():
    forms = (
        _form(1, "core", 1, _progress("stable")),
        _form(2, "common", 1, _progress("failed")),
        _form(3, "common", 2, None),
    )
    retained = refresh_lemma_disclosure(
        _snapshot(forms, highest="common", pending=3),
        activity_seq=999,
        now=NOW,
        policy=POLICY,
    )
    assert retained.action == "retain"
    assert retained.highest_unlocked_stage == "common"

    blocked = refresh_lemma_disclosure(
        _snapshot(forms, highest="common"),
        activity_seq=999,
        now=NOW,
        policy=POLICY,
    )
    assert blocked.action == "none"
    assert blocked.highest_unlocked_stage == "common"


def test_lapse_of_any_older_introduced_form_pauses_future_disclosure():
    forms = (
        _form(1, "core", 1, _progress("failed")),
        _form(2, "core", 2, _progress("stable")),
        _form(3, "core", 3, None),
    )

    blocked = refresh_lemma_disclosure(
        _snapshot(forms, last_activity=0, last_at=NOW - timedelta(days=30)),
        activity_seq=999,
        now=NOW,
        policy=POLICY,
    )

    assert blocked.action == "none"
    assert blocked.reason_code == "introduced_form_not_acquired"


def test_empty_stages_are_skipped_but_only_one_nonempty_stage_opens():
    snapshot = _snapshot(
        (
            _form(1, "core", 1, _progress("consolidated")),
            _form(3, "secondary", 1, None),
            _form(4, "rare", 1, None),
        ),
        first_at=NOW - timedelta(days=20),
        last_at=NOW - timedelta(days=20),
        last_activity=0,
    )
    result = refresh_lemma_disclosure(
        snapshot,
        activity_seq=30,
        now=NOW,
        policy=POLICY,
    )
    assert result.action == "create"
    assert result.pending.learning_item_id == 3
    assert result.highest_unlocked_stage == "secondary"


def test_one_form_lemma_is_exhausted_without_synthetic_pending_target():
    result = refresh_lemma_disclosure(
        _snapshot((_form(1, "core", 1, _progress("consolidated")),)),
        activity_seq=999,
        now=NOW,
        policy=POLICY,
    )
    assert result.action == "none"
    assert result.reason_code == "projection_exhausted"
