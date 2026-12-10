"""Fast deterministic coverage for the unified learning scheduler."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from yki.core.learning_policy import SchedulerPolicy, StageGate
from yki.core.learning_scheduler import (
    PairSchedulingState,
    SchedulerCandidate,
    SchedulerSnapshot,
    SchedulingDecision,
    choose_scheduling_decision,
)

NOW = datetime(2026, 8, 23, tzinfo=timezone.utc)
POLICY = SchedulerPolicy()


def _pair(**changes) -> PairSchedulingState:
    values = {
        "pair_id": 1,
        "next_new_lemma_rank": 4,
        "novel_presentation_seq": 10,
        "new_lane_phase": 0,
        "known_form_debt": 0,
        "last_novel_kind": "new_lemma",
    }
    values.update(changes)
    return PairSchedulingState(**values)


def _candidate(lane: str, item: int, **changes) -> SchedulerCandidate:
    values = {
        "lane": lane,
        "pair_id": 1,
        "pair_lemma_id": 10 + item,
        "learning_item_id": item,
        "learning_rank": 4,
        "ready": True,
        "is_anchor": lane == "new_lemma",
        "eligible_at": NOW - timedelta(days=1),
        "eligible_novel_seq": 9,
        "last_lemma_extended_at": NOW - timedelta(days=2),
        "stage": "common",
        "stage_rank": 1,
    }
    values.update(changes)
    return SchedulerCandidate(**values)  # type: ignore[arg-type]


def _snapshot(
    candidates,
    *,
    pair=None,
    due=0,
    review_position=0,
    pinned=None,
    retry=None,
) -> SchedulerSnapshot:
    return SchedulerSnapshot(
        now=NOW,
        pair=pair or _pair(),
        candidates=tuple(candidates),
        due_backlog_at_session_start=due,
        review_pattern_position=review_position,
        pinned_decision=pinned,
        retry_candidate=retry,
    )


def test_restore_then_retry_precede_every_other_lane():
    item = _candidate("review", 9, next_review_at=NOW - timedelta(days=30))
    pinned = SchedulingDecision(
        kind="new_lemma",
        reason_code="old",
        candidate=_candidate("new_lemma", 1),
        tie_break=(1,),
    )
    assert (
        choose_scheduling_decision(
            _snapshot([item], pinned=pinned, retry=item), policy=POLICY
        ).kind
        == "restore"
    )
    assert choose_scheduling_decision(_snapshot([item], retry=item), policy=POLICY).kind == "retry"


def test_unanswered_blocking_anchor_then_oldest_are_recovered_first():
    blocking = _candidate(
        "unanswered",
        2,
        is_anchor=True,
        first_presented_at=NOW,
    )
    older = _candidate(
        "unanswered",
        1,
        learning_rank=2,
        is_anchor=False,
        first_presented_at=NOW - timedelta(days=5),
    )
    decision = choose_scheduling_decision(_snapshot([older, blocking]), policy=POLICY)
    assert decision.candidate == blocking
    assert decision.reason_code == "recover_blocking_unanswered_anchor"

    decision = choose_scheduling_decision(
        _snapshot([replace(blocking, learning_rank=3), older]),
        policy=POLICY,
    )
    assert decision.candidate == older


def test_missing_preferred_unanswered_is_demanded_before_ready_fallback():
    missing = _candidate(
        "unanswered",
        1,
        is_anchor=False,
        ready=False,
        first_presented_at=NOW - timedelta(days=5),
    )
    ready = _candidate(
        "unanswered",
        2,
        is_anchor=False,
        first_presented_at=NOW - timedelta(days=2),
    )

    decision = choose_scheduling_decision(_snapshot([ready, missing]), policy=POLICY)

    assert decision.candidate == ready
    assert len(decision.missing_demands) == 1
    assert decision.missing_demands[0].kind == "form_item"
    assert decision.missing_demands[0].learning_item_id == missing.learning_item_id


def test_cross_pair_same_rank_anchor_does_not_block_active_pair_recovery():
    cross_pair = _candidate(
        "unanswered",
        1,
        pair_id=2,
        is_anchor=True,
        first_presented_at=NOW - timedelta(days=1),
    )
    older = _candidate(
        "unanswered",
        2,
        learning_rank=2,
        is_anchor=False,
        first_presented_at=NOW - timedelta(days=5),
    )

    decision = choose_scheduling_decision(_snapshot([cross_pair, older]), policy=POLICY)

    assert decision.candidate == older
    assert decision.reason_code == "recover_oldest_unanswered"


def test_hard_overdue_review_overrides_novel_pattern():
    review = _candidate("review", 8, next_review_at=NOW - timedelta(days=7))
    new = _candidate("new_lemma", 1)
    decision = choose_scheduling_decision(_snapshot([new, review], due=1), policy=POLICY)
    assert decision.kind == "review"
    assert decision.reason_code == "hard_overdue_review"


def test_missing_oldest_hard_overdue_review_demands_repair_and_uses_ready_review():
    missing = _candidate(
        "review",
        8,
        ready=False,
        is_anchor=False,
        next_review_at=NOW - timedelta(days=10),
    )
    ready = _candidate(
        "review",
        9,
        is_anchor=False,
        next_review_at=NOW - timedelta(days=8),
    )

    decision = choose_scheduling_decision(
        _snapshot([ready, missing, _candidate("new_lemma", 1)], due=2),
        policy=POLICY,
    )

    assert decision.candidate == ready
    assert decision.reason_code == "hard_overdue_review_ready_fallback"
    assert decision.missing_demands[0].learning_item_id == missing.learning_item_id


def test_novel_candidates_from_another_pair_are_ignored():
    cross_pair = _candidate("new_lemma", 1, pair_id=2)
    local = _candidate("known_form", 2)

    decision = choose_scheduling_decision(_snapshot([cross_pair, local]), policy=POLICY)

    assert decision.candidate == local
    assert decision.missing_demands[0].kind == "anchor_rank"
    assert decision.missing_demands[0].pair_id == 1


@pytest.mark.parametrize(
    "due,positions,expected",
    [
        (0, range(4), ["new_lemma"] * 4),
        (1, range(3), ["new_lemma", "new_lemma", "review"]),
        (6, range(2), ["new_lemma", "review"]),
        (12, range(3), ["new_lemma", "review", "review"]),
    ],
)
def test_review_mix_uses_session_start_snapshot(due, positions, expected):
    review = _candidate("review", 8, next_review_at=NOW - timedelta(days=1))
    new = _candidate("new_lemma", 1)
    actual = [
        choose_scheduling_decision(
            _snapshot([new, review], due=due, review_position=position),
            policy=POLICY,
        ).kind
        for position in positions
    ]
    assert actual == expected


def test_exact_three_new_lemmas_to_one_known_form_pattern():
    new = _candidate("new_lemma", 1)
    form = _candidate("known_form", 2)
    kinds = [
        choose_scheduling_decision(
            _snapshot([new, form], pair=_pair(new_lane_phase=phase)),
            policy=POLICY,
        ).kind
        for phase in range(4)
    ]
    assert kinds == ["new_lemma", "new_lemma", "new_lemma", "known_form"]


def test_review_interruption_does_not_change_novel_subtype_phase():
    new = _candidate("new_lemma", 1)
    form = _candidate("known_form", 2)
    review = _candidate("review", 3, next_review_at=NOW - timedelta(days=1))
    pair = _pair(new_lane_phase=2)
    interrupted = choose_scheduling_decision(
        _snapshot([new, form, review], pair=pair, due=1, review_position=2),
        policy=POLICY,
    )
    resumed = choose_scheduling_decision(
        _snapshot([new, form], pair=pair, due=1, review_position=3),
        policy=POLICY,
    )
    assert interrupted.kind == "review"
    assert resumed.kind == "new_lemma"


def test_missing_form_phase_accrues_bounded_debt_and_demands_exact_item():
    new = _candidate("new_lemma", 1)
    missing = _candidate("known_form", 2, ready=False)
    decision = choose_scheduling_decision(
        _snapshot([new, missing], pair=_pair(new_lane_phase=3)),
        policy=POLICY,
    )
    assert decision.kind == "new_lemma"
    assert decision.debt_delta == 1
    assert decision.missing_demands[0].learning_item_id == 2

    capped = choose_scheduling_decision(
        _snapshot(
            [new, missing],
            pair=_pair(new_lane_phase=3, known_form_debt=POLICY.max_form_debt),
        ),
        policy=POLICY,
    )
    assert capped.debt_delta == 0


def test_polling_or_locked_forms_create_no_debt():
    decision = choose_scheduling_decision(
        _snapshot([], pair=_pair(new_lane_phase=3)),
        policy=POLICY,
    )
    assert decision.kind == "no_ready_content"
    assert decision.debt_delta == 0


def test_served_known_form_repays_one_debt_unit():
    decision = choose_scheduling_decision(
        _snapshot(
            [_candidate("new_lemma", 1), _candidate("known_form", 2)],
            pair=_pair(known_form_debt=4),
        ),
        policy=POLICY,
    )
    assert decision.kind == "known_form"
    assert decision.debt_delta == -1


@pytest.mark.parametrize(
    "novel_delta,day_delta,expected",
    [(7, 6, "new_lemma"), (8, 6, "known_form"), (7, 7, "known_form")],
)
def test_known_form_starvation_boundaries(novel_delta, day_delta, expected):
    form = _candidate(
        "known_form",
        2,
        eligible_novel_seq=10,
        eligible_at=NOW - timedelta(days=day_delta),
    )
    decision = choose_scheduling_decision(
        _snapshot(
            [_candidate("new_lemma", 1), form],
            pair=_pair(novel_presentation_seq=10 + novel_delta, new_lane_phase=0),
        ),
        policy=POLICY,
    )
    assert decision.kind == expected


def test_hard_starvation_deadline_overrides_consecutive_form_guard():
    form = _candidate(
        "known_form",
        2,
        eligible_novel_seq=2,
        eligible_at=NOW - timedelta(days=7),
    )
    decision = choose_scheduling_decision(
        _snapshot(
            [_candidate("new_lemma", 1), form],
            pair=_pair(
                novel_presentation_seq=10,
                last_novel_kind="known_form",
            ),
        ),
        policy=POLICY,
    )

    assert decision.kind == "known_form"
    assert decision.reason_code == "known_form_starvation_deadline"


def test_no_two_known_forms_in_a_row_when_new_anchor_is_ready():
    decision = choose_scheduling_decision(
        _snapshot(
            [_candidate("new_lemma", 1), _candidate("known_form", 2)],
            pair=_pair(
                new_lane_phase=3,
                known_form_debt=1,
                last_novel_kind="known_form",
            ),
        ),
        policy=POLICY,
    )
    assert decision.kind == "new_lemma"
    assert decision.reason_code == "consecutive_known_form_guard"
    assert decision.debt_delta == 1


def test_no_ready_content_exposes_exact_rank_and_item_demands():
    decision = choose_scheduling_decision(
        _snapshot(
            [
                _candidate("new_lemma", 1, ready=False),
                _candidate("known_form", 2, ready=False),
            ],
            pair=_pair(new_lane_phase=3),
        ),
        policy=POLICY,
    )
    assert decision.kind == "no_ready_content"
    assert {
        (item.kind, item.learning_rank, item.learning_item_id) for item in decision.missing_demands
    } == {
        ("anchor_rank", 4, None),
        ("form_item", None, 2),
    }


def test_ties_are_stable_under_input_reordering():
    left = _candidate("known_form", 20, stage_rank=2)
    right = _candidate("known_form", 10, stage_rank=2)
    pair = _pair(new_lane_phase=3)
    forward = choose_scheduling_decision(_snapshot([left, right], pair=pair), policy=POLICY)
    reverse = choose_scheduling_decision(_snapshot([right, left], pair=pair), policy=POLICY)
    assert forward == reverse
    assert forward.candidate.learning_item_id == 10


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"version": "  "}, "version"),
        ({"novel_new_lemma_run": 2}, "canonical 3:1"),
        ({"max_form_debt": POLICY.max_form_debt + 1}, "debt policy"),
        ({"form_starvation_days": 0}, "starvation thresholds"),
        ({"form_starvation_novel_decisions": 0}, "starvation thresholds"),
        ({"max_consecutive_known_forms": 2}, "exactly one consecutive"),
        ({"hard_overdue_review_days": -1}, "hard-overdue"),
        ({"review_medium_backlog": 0}, "backlog thresholds"),
        ({"review_medium_backlog": 12}, "backlog thresholds"),
    ],
)
def test_scheduler_policy_rejects_incoherent_boundary_values(changes, match):
    with pytest.raises(ValueError, match=match):
        replace(POLICY, **changes)


def test_scheduler_policy_validates_stage_gate_shape():
    negative = dict(POLICY.stage_gates)
    negative["core"] = StageGate(activity_gap=-1, day_gap=0)
    with pytest.raises(ValueError, match="gaps must be non-negative"):
        replace(POLICY, stage_gates=negative)

    incomplete_escape = dict(POLICY.stage_gates)
    incomplete_escape["common"] = StageGate(
        activity_gap=8,
        day_gap=2,
        escape_activity_gap=24,
    )
    with pytest.raises(ValueError, match="configured together"):
        replace(POLICY, stage_gates=incomplete_escape)
