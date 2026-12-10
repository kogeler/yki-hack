"""Integration tests for canonical per-user lemma/form learning state."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import aiosqlite
import pytest

from yki.core.learning_state import DecisionReservation, GenerationTrigger, OutboxEvent
from yki.core.models import GrammarNoteLevel, Mode, ReviewWindow
from yki.db.repo import UserRepo

NOW = datetime(2026, 8, 23, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
async def repo_111(db_manager):
    return UserRepo(await db_manager.get_db(111))


@pytest.fixture
async def repo_222(db_manager):
    return UserRepo(await db_manager.get_db(222))


def _reservation(
    *,
    key: str = "pair-1:item-100:cycle-1",
    learning_item_id: int = 100,
    card_version_id: int = 1000,
    pair_id: int = 1,
    pair_lemma_id: int = 10,
    learning_rank: int = 1,
    lexeme_id: int = 20,
    lexeme_form_id: int = 30,
    lemma: str = "hei",
    slot_id: str = "base",
    is_anchor: bool = True,
    is_novel: bool = True,
    decision_kind: str = "new_lemma",
    session_id: int | None = None,
) -> DecisionReservation:
    return DecisionReservation(
        reservation_key=key,
        decision_kind=decision_kind,  # type: ignore[arg-type]
        reason_code="test_ready",
        pair_id=pair_id,
        pair_lemma_id=pair_lemma_id,
        learning_item_id=learning_item_id,
        card_version_id=card_version_id,
        lexeme_id=lexeme_id,
        lexeme_form_id=lexeme_form_id,
        topic_id=f"topic.{pair_id}",
        mode=Mode.YKI,
        learning_rank=learning_rank,
        lemma=lemma,
        slot_id=slot_id,
        stage="core",
        is_anchor=is_anchor,
        is_novel=is_novel,
        catalog_content_signature="catalog-v2-content",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1-alpha25",
        payload={
            "phase": "input",
            **({"session_id": session_id} if session_id is not None else {}),
        },
    )


async def _present(
    repo: UserRepo,
    reservation: DecisionReservation,
    *,
    at: datetime = NOW,
):
    decision = await repo.reserve_decision(reservation, at=at)
    assert await repo.confirm_presentation(decision.decision_id, at=at) is True
    return decision


async def _complete(
    repo: UserRepo,
    reservation: DecisionReservation,
    *,
    at: datetime = NOW,
    quality: int = 4,
):
    decision = await _present(repo, reservation, at=at)
    outcome = await repo.apply_correct(
        decision.decision_id,
        application_id=f"{reservation.reservation_key}:success",
        quality=quality,
        at=at,
    )
    return decision, outcome


def _anchor_trigger(
    *,
    session_id: int,
    pair_id: int = 1,
    rank: int = 1,
    topic_id: str = "topic.1",
    mode: Mode = Mode.YKI,
) -> tuple[GenerationTrigger, OutboxEvent]:
    event = OutboxEvent(
        event_key=f"anchor-demand:{pair_id}:{rank}",
        event_kind="anchor_hwm",
        payload={"pair_id": pair_id, "rank": rank},
    )
    return (
        GenerationTrigger(
            trigger_key=f"generation-trigger:{session_id}:{event.event_key}",
            session_id=session_id,
            pair_id=pair_id,
            topic_id=topic_id,
            mode=mode,
            demand_kind="anchor_rank",
            learning_rank=rank,
        ),
        event,
    )


async def _start_generation_session(
    repo: UserRepo,
    *,
    topic_id: str,
    pair_id: int,
    mode: Mode = Mode.YKI,
    at: datetime = NOW,
) -> int:
    session_id = await repo.start_session(topic_id, mode, at=at)
    await repo.ensure_pair_state(
        pair_id=pair_id,
        topic_id=topic_id,
        mode=mode,
        policy_version="test-policy",
        at=at,
    )
    return session_id


async def test_user_files_and_settings_are_isolated(repo_111, repo_222):
    await repo_111.set_mode(Mode.REAL_LIFE)
    await repo_111.set_topics(["food.restaurants"])

    assert await repo_111.get_mode() == Mode.REAL_LIFE
    assert await repo_111.get_topics() == ["food.restaurants"]
    assert await repo_222.get_mode() is None
    assert await repo_222.get_topics() == []


async def test_grammar_note_level_defaults_to_standard_and_is_user_scoped(
    repo_111,
    repo_222,
):
    assert await repo_111.get_grammar_note_level() is GrammarNoteLevel.STANDARD
    assert await repo_222.get_grammar_note_level() is GrammarNoteLevel.STANDARD

    await repo_111.set_grammar_note_level(GrammarNoteLevel.ADVANCED)

    assert await repo_111.get_grammar_note_level() is GrammarNoteLevel.ADVANCED
    assert await repo_222.get_grammar_note_level() is GrammarNoteLevel.STANDARD


async def test_invalid_stored_grammar_note_level_falls_back_to_standard(repo_111):
    await repo_111._db.execute(
        "UPDATE settings SET value = 'unknown' WHERE key = 'grammar_note_level'"
    )
    await repo_111._db.commit()

    assert await repo_111.get_grammar_note_level() is GrammarNoteLevel.STANDARD


async def test_missing_grammar_note_level_falls_back_to_standard(repo_111):
    await repo_111._db.execute("DELETE FROM settings WHERE key = 'grammar_note_level'")
    await repo_111._db.commit()

    assert await repo_111.get_grammar_note_level() is GrammarNoteLevel.STANDARD


async def test_telegram_access_state_distinguishes_unobserved_and_absent_username(repo_111):
    initial = await repo_111.get_telegram_access_state()
    assert initial.access_allowed is None
    assert initial.generation_quota_enabled is None
    assert initial.username is None
    assert initial.username_observed is False

    await repo_111.set_generation_quota_enabled(False)
    classification_only = await repo_111.get_telegram_access_state()
    assert classification_only.access_allowed is True
    assert classification_only.generation_quota_enabled is False
    assert classification_only.username_observed is False

    assert (
        await repo_111.set_telegram_access_state(
            access_allowed=True,
            generation_quota_enabled=False,
            username=None,
        )
        is True
    )
    observed_without_username = await repo_111.get_telegram_access_state()
    assert observed_without_username.access_allowed is True
    assert observed_without_username.generation_quota_enabled is False
    assert observed_without_username.username is None
    assert observed_without_username.username_observed is True
    assert (
        await repo_111.set_telegram_access_state(
            access_allowed=True,
            generation_quota_enabled=False,
            username=None,
        )
        is False
    )

    assert (
        await repo_111.set_telegram_access_state(
            access_allowed=True,
            generation_quota_enabled=True,
            username="@guest_user",
        )
        is True
    )
    restricted = await repo_111.get_telegram_access_state()
    assert restricted.access_allowed is True
    assert restricted.generation_quota_enabled is True
    assert restricted.username == "@guest_user"
    assert restricted.username_observed is True

    assert (
        await repo_111.set_telegram_access_state(
            access_allowed=False,
            generation_quota_enabled=True,
            username="@former_user",
        )
        is True
    )
    denied = await repo_111.get_telegram_access_state()
    assert denied.access_allowed is False
    assert denied.generation_quota_enabled is True
    assert await repo_111.is_telegram_access_allowed() is False

    with pytest.raises(ValueError, match="denied Telegram access"):
        await repo_111.set_telegram_access_flags(
            access_allowed=False,
            generation_quota_enabled=False,
        )


async def test_mode_and_topics_update_rolls_back_as_one_setting_change(db_manager):
    db = await db_manager.get_db(111)
    repo = UserRepo(db)
    await repo.set_mode_and_topics(Mode.YKI, ["greetings.basic_hello"])
    await db.execute(
        """CREATE TRIGGER reject_topics_update
           BEFORE UPDATE ON settings
           WHEN NEW.key = 'topics'
           BEGIN
               SELECT RAISE(ABORT, 'simulated topics failure');
           END"""
    )
    await db.commit()

    with pytest.raises(sqlite3.IntegrityError, match="simulated topics failure"):
        await repo.set_mode_and_topics(Mode.REAL_LIFE, ["food.restaurants"])

    assert await repo.get_mode() == Mode.YKI
    assert await repo.get_topics() == ["greetings.basic_hello"]


async def test_decision_reservation_is_monotonic_replayable_and_exclusive(repo_111):
    first = await repo_111.reserve_decision(_reservation(), at=NOW)
    replay = await repo_111.reserve_decision(_reservation(), at=NOW + timedelta(minutes=1))
    assert replay.decision_id == first.decision_id == 1

    with pytest.raises(RuntimeError, match="unfinished scheduler decision"):
        await repo_111.reserve_decision(
            _reservation(key="other", learning_item_id=101, lexeme_form_id=31),
            at=NOW,
        )

    await repo_111.confirm_presentation(first.decision_id, at=NOW)
    await repo_111.apply_correct(
        first.decision_id,
        application_id="success-1",
        quality=4,
        at=NOW,
    )
    second = await repo_111.reserve_decision(
        _reservation(
            key="pair-1:item-101:cycle-1",
            learning_item_id=101,
            lexeme_form_id=31,
            slot_id="nom_sg",
            is_anchor=False,
            decision_kind="new_form",
        ),
        at=NOW + timedelta(days=1),
    )
    assert second.decision_id == 2


async def test_reservation_key_replay_rejects_identity_collision(repo_111):
    original = _reservation()
    first = await repo_111.reserve_decision(original, at=NOW)

    with pytest.raises(ValueError, match="reused for a different decision"):
        await repo_111.reserve_decision(
            replace(
                original,
                learning_item_id=999,
                lexeme_form_id=998,
                slot_id="other",
            ),
            at=NOW + timedelta(minutes=1),
        )

    state = await repo_111.load_scheduler_state(now=NOW)
    assert state.active_decision is not None
    assert state.active_decision.decision_id == first.decision_id
    assert state.active_decision.reservation == original


async def test_form_state_appears_only_after_confirmed_full_presentation(repo_111):
    decision = await repo_111.reserve_decision(_reservation(), at=NOW)
    before = await repo_111.load_scheduler_state(now=NOW)
    assert before.forms == ()
    assert before.pairs[0].novel_presentation_seq == 0

    assert await repo_111.confirm_presentation(decision.decision_id, at=NOW) is True
    assert await repo_111.confirm_presentation(decision.decision_id, at=NOW) is False

    after = await repo_111.load_scheduler_state(now=NOW)
    assert len(after.forms) == 1
    form = after.forms[0]
    assert form.unanswered is True
    assert form.repetitions == 0
    assert form.last_quality is None
    assert form.next_review_at == NOW
    assert after.pairs[0].novel_presentation_seq == 1
    assert after.pairs[0].new_lane_phase == 1
    assert after.activity_seq == 0


async def test_wrong_replay_and_eventual_correct_are_independently_idempotent(repo_111):
    decision = await _present(repo_111, _reservation(), at=NOW)

    wrong = await repo_111.apply_incorrect(
        decision.decision_id,
        application_id="failure-1",
        quality=1,
        answer="väärin",
        at=NOW,
    )
    wrong_replay = await repo_111.apply_incorrect(
        decision.decision_id,
        application_id="failure-retry-with-different-id",
        quality=0,
        at=NOW,
    )
    assert wrong.applied is True
    assert wrong_replay.applied is False
    assert wrong_replay.form.failures == 1
    assert wrong_replay.form.attempts == 1
    assert wrong_replay.activity_seq == 0

    correct = await repo_111.apply_correct(
        decision.decision_id,
        application_id="success-1",
        quality=4,
        answer="hei",
        at=NOW,
    )
    correct_replay = await repo_111.apply_correct(
        decision.decision_id,
        application_id="success-retry-with-different-id",
        quality=5,
        at=NOW,
    )
    assert correct.applied is True
    assert correct_replay.applied is False
    assert correct_replay.activity_seq == 1
    assert correct_replay.form.failures == 1
    assert correct_replay.form.attempts == 2
    assert correct_replay.form.repetitions == 1
    assert correct_replay.form.next_review_at == NOW + timedelta(days=1)


async def test_clocks_advance_only_on_their_owning_transitions(repo_111):
    new_decision, _ = await _complete(repo_111, _reservation(), at=NOW)
    after_new = await repo_111.load_scheduler_state(now=NOW)
    assert after_new.activity_seq == 1
    assert after_new.pairs[0].novel_presentation_seq == 1

    review = _reservation(
        key="review-cycle-2",
        is_novel=False,
        decision_kind="review",
        card_version_id=1001,
    )
    review_decision, _ = await _complete(repo_111, review, at=NOW + timedelta(days=1))
    assert review_decision.decision_id == new_decision.decision_id + 1
    after_review = await repo_111.load_scheduler_state(now=NOW + timedelta(days=1))
    assert after_review.activity_seq == 2
    assert after_review.pairs[0].novel_presentation_seq == 1
    assert after_review.pairs[0].new_lane_phase == 1

    before_poll = after_review
    after_poll = await repo_111.load_scheduler_state(now=NOW + timedelta(days=1))
    assert after_poll == before_poll


async def test_review_interruption_preserves_last_novel_kind(repo_111):
    await _complete(repo_111, _reservation(), at=NOW)
    known_form = _reservation(
        key="known-form",
        learning_item_id=101,
        card_version_id=1001,
        lexeme_form_id=31,
        slot_id="gen_sg",
        is_anchor=False,
        decision_kind="new_form",
    )
    await _complete(repo_111, known_form, at=NOW + timedelta(minutes=1))
    assert (await repo_111.load_scheduler_state(now=NOW + timedelta(minutes=1))).pairs[
        0
    ].last_novel_kind == "known_form"

    review = replace(
        known_form,
        reservation_key="known-form-review",
        card_version_id=1002,
        decision_kind="review",
        is_novel=False,
    )
    await _complete(repo_111, review, at=NOW + timedelta(days=1))

    after_review = await repo_111.load_scheduler_state(now=NOW + timedelta(days=1))
    assert after_review.pairs[0].last_novel_kind == "known_form"


async def test_representing_item_rejects_changed_stable_snapshot(repo_111):
    await _complete(repo_111, _reservation(), at=NOW)
    conflicting = replace(
        _reservation(
            key="review-conflicting-snapshot",
            card_version_id=1001,
            decision_kind="review",
            is_novel=False,
        ),
        stage="common",
    )
    decision = await repo_111.reserve_decision(conflicting, at=NOW + timedelta(days=1))

    with pytest.raises(ValueError, match="learning item identity snapshot mismatch"):
        await repo_111.confirm_presentation(
            decision.decision_id,
            at=NOW + timedelta(days=1),
        )

    state = await repo_111.load_scheduler_state(now=NOW + timedelta(days=1))
    assert state.forms[0].presentation_count == 1
    assert state.active_decision is not None
    assert state.active_decision.presentation_confirmed is False


async def test_anchor_rank_advances_only_after_successful_completion(repo_111):
    decision = await _present(repo_111, _reservation(), at=NOW)
    await repo_111.apply_incorrect(
        decision.decision_id,
        application_id="failure",
        quality=1,
        at=NOW,
    )
    state = await repo_111.load_scheduler_state(now=NOW)
    assert state.pairs[0].next_new_lemma_rank == 1

    await repo_111.apply_correct(
        decision.decision_id,
        application_id="success",
        quality=4,
        at=NOW,
    )
    state = await repo_111.load_scheduler_state(now=NOW)
    assert state.pairs[0].next_new_lemma_rank == 2


async def test_one_pending_form_stage_unlock_and_optimistic_version(repo_111):
    await _complete(repo_111, _reservation(), at=NOW)
    state = await repo_111.load_scheduler_state(now=NOW)
    lemma = state.lemmas[0]

    updated = await repo_111.set_pending_form(
        pair_lemma_id=lemma.pair_lemma_id,
        learning_item_id=101,
        eligible_at=NOW + timedelta(days=1),
        eligible_novel_seq=2,
        expected_version=lemma.state_version,
        unlock_stage="common",
    )
    assert updated.pending_learning_item_id == 101
    assert updated.highest_unlocked_stage == "common"

    with pytest.raises(RuntimeError, match="version conflict"):
        await repo_111.set_pending_form(
            pair_lemma_id=lemma.pair_lemma_id,
            learning_item_id=101,
            eligible_at=NOW,
            eligible_novel_seq=2,
            expected_version=lemma.state_version,
        )
    with pytest.raises(RuntimeError, match="different pending form"):
        await repo_111.set_pending_form(
            pair_lemma_id=lemma.pair_lemma_id,
            learning_item_id=102,
            eligible_at=NOW,
            eligible_novel_seq=2,
            expected_version=updated.state_version,
        )
    with pytest.raises(RuntimeError, match="retained pending form cannot change"):
        await repo_111.set_pending_form(
            pair_lemma_id=lemma.pair_lemma_id,
            learning_item_id=101,
            eligible_at=NOW,
            eligible_novel_seq=2,
            expected_version=updated.state_version,
            unlock_stage="rare",
        )


async def test_empty_catalog_stages_may_be_skipped_by_one_policy_refresh(repo_111):
    await _complete(repo_111, _reservation(), at=NOW)
    lemma = (await repo_111.load_scheduler_state(now=NOW)).lemmas[0]

    updated = await repo_111.set_pending_form(
        pair_lemma_id=lemma.pair_lemma_id,
        learning_item_id=103,
        eligible_at=NOW + timedelta(days=45),
        eligible_novel_seq=60,
        expected_version=lemma.state_version,
        unlock_stage="rare",
    )

    assert updated.pending_learning_item_id == 103
    assert updated.highest_unlocked_stage == "rare"


async def test_terminal_success_cannot_be_reversed_by_late_incorrect(repo_111):
    decision, completed = await _complete(repo_111, _reservation(), at=NOW)

    late = await repo_111.apply_incorrect(
        decision.decision_id,
        application_id="late-failure",
        quality=1,
        answer="väärin",
        at=NOW + timedelta(minutes=1),
    )

    assert late.applied is False
    assert late.completed is True
    assert late.form == completed.form


async def test_retired_decision_rejects_late_correct_outcome(repo_111):
    decision = await _present(repo_111, _reservation(), at=NOW)
    before = (await repo_111.load_scheduler_state(now=NOW)).forms[0]
    await repo_111.retire_active_decision(at=NOW + timedelta(minutes=1))

    late = await repo_111.apply_correct(
        decision.decision_id,
        application_id="late-success",
        quality=4,
        at=NOW + timedelta(minutes=2),
    )

    assert late.applied is False
    assert late.completed is True
    assert late.form == before


async def test_session_counters_survive_crash_between_success_and_next_reservation(repo_111):
    session_id = await repo_111.start_session("topic.1", Mode.YKI, at=NOW)
    await _complete(
        repo_111,
        _reservation(session_id=session_id),
        at=NOW,
    )

    stats = await repo_111.get_learning_stats(now=NOW)
    assert (stats.units_completed, stats.units_correct) == (1, 1)
    replacement_session_id = await repo_111.start_session(
        "topic.1",
        Mode.YKI,
        at=NOW + timedelta(minutes=1),
    )
    assert replacement_session_id == session_id + 1
    assert await repo_111.session_is_open(session_id) is False
    stats = await repo_111.get_learning_stats(now=NOW + timedelta(minutes=1))
    assert (stats.units_completed, stats.units_correct) == (1, 1)


async def test_finishing_session_atomically_retires_its_active_decision(repo_111):
    session_id = await repo_111.start_session("topic.1", Mode.YKI, at=NOW)
    decision = await _present(
        repo_111,
        _reservation(session_id=session_id),
        at=NOW,
    )

    await repo_111.finish_session(session_id, 0, 0, at=NOW + timedelta(minutes=1))

    assert (await repo_111.load_scheduler_state(now=NOW)).active_decision is None
    late = await repo_111.apply_correct(
        decision.decision_id,
        application_id="late-after-stop",
        quality=4,
        at=NOW + timedelta(minutes=2),
    )
    assert late.applied is False


async def test_recurrent_delivered_outbox_event_is_requeued_without_identity_drift(repo_111):
    event = OutboxEvent(
        event_key="form-demand:1:100:generation-1",
        event_kind="form_demand",
        payload={"pair_id": 1, "learning_item_id": 100, "demand_generation": "1"},
    )
    await repo_111.enqueue_outbox_events((event,), at=NOW)
    assert await repo_111.mark_outbox_delivered(event.event_key, at=NOW) is True

    await repo_111.enqueue_outbox_events((event,), at=NOW + timedelta(days=1))
    rows = await repo_111.list_pending_outbox(now=NOW + timedelta(days=1))
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"
    assert rows[0]["delivered_at"] is None

    conflicting = OutboxEvent(
        event_key=event.event_key,
        event_kind="demand_cancel",
        payload=event.payload,
    )
    with pytest.raises(ValueError, match="reused for a different event"):
        await repo_111.enqueue_outbox_events((conflicting,), at=NOW + timedelta(days=2))
    rows = await repo_111.list_pending_outbox(now=NOW + timedelta(days=2))
    assert len(rows) == 1
    assert rows[0]["event_kind"] == "form_demand"


async def test_repository_instances_share_one_connection_transaction_lock(repo_111):
    second = UserRepo(repo_111._db)
    assert second._op_lock is repo_111._op_lock

    await repo_111._op_lock.acquire()
    task = asyncio.create_task(second.set_mode(Mode.REAL_LIFE))
    try:
        await asyncio.sleep(0)
        assert task.done() is False
    finally:
        repo_111._op_lock.release()
    await task
    assert await repo_111.get_mode() == Mode.REAL_LIFE


async def test_outbox_write_is_atomic_with_user_transition(repo_111):
    event = OutboxEvent(
        event_key="pair:1:hwm:2",
        event_kind="anchor_hwm",
        payload={"pair_id": 1, "rank": 2},
    )
    decision = await repo_111.reserve_decision(
        _reservation(),
        outbox_events=[event, event],
        at=NOW,
    )
    rows = await repo_111.list_pending_outbox(now=NOW)
    assert len(rows) == 1
    assert rows[0]["event_key"] == event.event_key

    await repo_111.confirm_presentation(decision.decision_id, at=NOW)
    bad = OutboxEvent(
        event_key="bad",
        event_kind="not-valid",  # type: ignore[arg-type]
        payload={},
    )
    with pytest.raises(Exception):
        await repo_111.apply_correct(
            decision.decision_id,
            application_id="success",
            quality=4,
            outbox_events=[bad],
            at=NOW,
        )
    state = await repo_111.load_scheduler_state(now=NOW)
    assert state.activity_seq == 0
    assert state.forms[0].success_application_id is None


async def test_review_windows_use_first_presented_at_and_due_is_timestamp_based(repo_111):
    await _complete(repo_111, _reservation(), at=NOW - timedelta(days=10))
    second = _reservation(
        key="pair-2:item-200",
        learning_item_id=200,
        card_version_id=2000,
        pair_id=2,
        pair_lemma_id=20,
        learning_rank=1,
        lexeme_id=40,
        lexeme_form_id=50,
        lemma="kiitos",
    )
    await _complete(repo_111, second, at=NOW)

    day = await repo_111.get_review_form_states(
        now=NOW,
        mode=Mode.YKI,
        window=ReviewWindow.DAY,
    )
    month = await repo_111.get_review_form_states(
        now=NOW,
        mode=Mode.YKI,
        window=ReviewWindow.MONTH,
    )
    due = await repo_111.get_due_form_states(now=NOW)
    assert [item.learning_item_id for item in day] == [200]
    assert {item.learning_item_id for item in month} == {100, 200}
    assert {item.learning_item_id for item in due} == {100}


async def test_day_review_window_uses_the_process_local_calendar_day(
    repo_111,
    monkeypatch,
):
    original_tz = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Europe/Helsinki")
    time.tzset()
    try:
        first_presented = datetime(2026, 8, 23, 20, 30, tzinfo=timezone.utc)
        after_local_midnight = datetime(2026, 8, 23, 21, 30, tzinfo=timezone.utc)
        await _complete(repo_111, _reservation(), at=first_presented)

        day = await repo_111.get_review_form_states(
            now=after_local_midnight,
            mode=Mode.YKI,
            window=ReviewWindow.DAY,
        )
        week = await repo_111.get_review_form_states(
            now=after_local_midnight,
            mode=Mode.YKI,
            window=ReviewWindow.WEEK,
        )

        assert day == ()
        assert [item.learning_item_id for item in week] == [100]
    finally:
        if original_tz is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", original_tz)
        time.tzset()


async def test_review_windows_exclude_future_presentations(repo_111):
    future = NOW + timedelta(days=1)
    await _complete(repo_111, _reservation(), at=future)

    for window in (ReviewWindow.DAY, ReviewWindow.WEEK, ReviewWindow.MONTH):
        assert (
            await repo_111.get_review_form_states(
                now=NOW,
                mode=Mode.YKI,
                window=window,
            )
            == ()
        )
    assert [
        item.learning_item_id
        for item in await repo_111.get_review_form_states(
            now=NOW,
            mode=Mode.YKI,
            window=ReviewWindow.ALL,
        )
    ] == [100]


@pytest.mark.parametrize(
    ("reservation", "match"),
    [
        (replace(_reservation(), payload={"debt_delta": True}), "integer"),
        (replace(_reservation(), payload={"debt_delta": -1}), "decision kind"),
        (
            replace(
                _reservation(),
                decision_kind="new_form",
                is_anchor=False,
                payload={"debt_delta": 1},
            ),
            "decision kind",
        ),
        (
            replace(
                _reservation(),
                decision_kind="review",
                is_novel=False,
                payload={"debt_delta": 1},
            ),
            "decision kind",
        ),
    ],
)
async def test_reservation_rejects_invalid_form_debt_delta(repo_111, reservation, match):
    with pytest.raises(ValueError, match=match):
        await repo_111.reserve_decision(reservation, at=NOW)


async def test_confirmation_clamps_form_debt_at_the_schema_bound(repo_111):
    reservation = replace(_reservation(), payload={"debt_delta": 1})
    decision = await repo_111.reserve_decision(reservation, at=NOW)
    await repo_111._db.execute(
        "UPDATE user_pair_state SET known_form_debt = 8 WHERE pair_id = ?",
        (reservation.pair_id,),
    )
    await repo_111._db.commit()

    assert await repo_111.confirm_presentation(decision.decision_id, at=NOW) is True
    state = await repo_111.load_scheduler_state(now=NOW)
    assert state.pairs[0].known_form_debt == 8


async def test_derived_maturity_stats_have_no_terminal_mastered_flag(repo_111):
    reservation = _reservation()
    _, first = await _complete(repo_111, reservation, at=NOW)
    assert first.form.acquired is True
    assert first.form.stable is False

    for cycle, at in ((2, NOW + timedelta(days=1)), (3, NOW + timedelta(days=7))):
        reservation = _reservation(
            key=f"review-{cycle}",
            card_version_id=1000 + cycle,
            is_novel=False,
            decision_kind="review",
        )
        _, outcome = await _complete(repo_111, reservation, at=at)
    assert outcome.form.repetitions == 3
    assert outcome.form.interval_days >= 14
    assert outcome.form.consolidated is True
    assert not hasattr(outcome.form, "mastered")

    stats = await repo_111.get_learning_stats(now=NOW + timedelta(days=30))
    assert stats.lemmas_introduced == 1
    assert stats.forms_introduced == 1
    assert stats.forms_acquired == 1
    assert stats.forms_stable == 1
    assert stats.forms_consolidated == 1
    assert stats.forms_due == 1


async def test_generation_trigger_limit_is_global_rolling_and_session_idempotent(repo_111):
    first_trigger: tuple[GenerationTrigger, OutboxEvent] | None = None
    for index in range(5):
        at = NOW + timedelta(hours=index)
        mode = Mode.YKI if index % 2 == 0 else Mode.REAL_LIFE
        session_id = await _start_generation_session(
            repo_111,
            topic_id=f"topic.{index}",
            pair_id=index + 1,
            mode=mode,
            at=at,
        )
        trigger = _anchor_trigger(
            session_id=session_id,
            pair_id=index + 1,
            topic_id=f"topic.{index}",
            mode=mode,
        )
        first_trigger = first_trigger or trigger
        admission = await repo_111.admit_generation_triggers(
            (trigger,),
            limit=5,
            window=timedelta(hours=24),
            at=at,
        )
        assert admission.admitted_trigger_keys == (trigger[0].trigger_key,)
        assert admission.blocked_trigger_keys == ()

    assert first_trigger is not None
    replay = await repo_111.admit_generation_triggers(
        (first_trigger,),
        limit=5,
        window=timedelta(hours=24),
        at=NOW + timedelta(hours=5),
    )
    assert replay.admitted_trigger_keys == (first_trigger[0].trigger_key,)
    assert replay.events_in_window == 5

    blocked_session = await _start_generation_session(
        repo_111,
        topic_id="topic.blocked",
        pair_id=99,
    )
    blocked_trigger = _anchor_trigger(
        session_id=blocked_session,
        pair_id=99,
        topic_id="topic.blocked",
    )
    blocked = await repo_111.admit_generation_triggers(
        (blocked_trigger,),
        limit=5,
        window=timedelta(hours=24),
        at=NOW + timedelta(hours=5),
    )
    assert blocked.admitted_trigger_keys == ()
    assert blocked.blocked_trigger_keys == (blocked_trigger[0].trigger_key,)
    assert blocked.retry_at == NOW + timedelta(hours=24)

    expired = await repo_111.admit_generation_triggers(
        (blocked_trigger,),
        limit=5,
        window=timedelta(hours=24),
        at=NOW + timedelta(hours=24),
    )
    assert expired.admitted_trigger_keys == (blocked_trigger[0].trigger_key,)
    assert expired.blocked_trigger_keys == ()
    async with repo_111._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 6


async def test_generation_retry_boundary_accounts_for_a_lowered_limit(repo_111):
    for index in range(5):
        at = NOW + timedelta(hours=index)
        session_id = await _start_generation_session(
            repo_111,
            topic_id=f"topic.{index}",
            pair_id=index + 1,
            at=at,
        )
        await repo_111.admit_generation_triggers(
            (
                _anchor_trigger(
                    session_id=session_id,
                    pair_id=index + 1,
                    topic_id=f"topic.{index}",
                ),
            ),
            limit=5,
            window=timedelta(hours=24),
            at=at,
        )

    blocked_session = await _start_generation_session(
        repo_111,
        topic_id="topic.blocked",
        pair_id=99,
    )
    blocked_trigger = _anchor_trigger(
        session_id=blocked_session,
        pair_id=99,
        topic_id="topic.blocked",
    )
    blocked = await repo_111.admit_generation_triggers(
        (blocked_trigger,),
        limit=3,
        window=timedelta(hours=24),
        at=NOW + timedelta(hours=5),
    )

    # Three of the five rows must expire before fewer than three remain.
    assert blocked.blocked_trigger_keys == (blocked_trigger[0].trigger_key,)
    assert blocked.events_in_window == 5
    assert blocked.retry_at == NOW + timedelta(hours=26)

    admitted = await repo_111.admit_generation_triggers(
        (blocked_trigger,),
        limit=3,
        window=timedelta(hours=24),
        at=NOW + timedelta(hours=26),
    )
    assert admitted.admitted_trigger_keys == (blocked_trigger[0].trigger_key,)
    assert admitted.blocked_trigger_keys == ()


async def test_generation_window_excludes_events_after_the_evaluation_instant(repo_111):
    future_session = await _start_generation_session(
        repo_111,
        topic_id="topic.future",
        pair_id=1,
        at=NOW + timedelta(hours=1),
    )
    await repo_111.admit_generation_triggers(
        (
            _anchor_trigger(
                session_id=future_session,
                pair_id=1,
                topic_id="topic.future",
            ),
        ),
        limit=1,
        window=timedelta(hours=24),
        at=NOW + timedelta(hours=1),
    )
    current_session = await _start_generation_session(
        repo_111,
        topic_id="topic.current",
        pair_id=2,
        at=NOW,
    )
    current_trigger = _anchor_trigger(
        session_id=current_session,
        pair_id=2,
        topic_id="topic.current",
    )

    admission = await repo_111.admit_generation_triggers(
        (current_trigger,),
        limit=1,
        window=timedelta(hours=24),
        at=NOW,
    )

    assert admission.admitted_trigger_keys == (current_trigger[0].trigger_key,)
    assert admission.events_in_window == 1


async def test_generation_limit_never_blocks_unrestricted_repair_demand(repo_111):
    first_session = await _start_generation_session(
        repo_111,
        topic_id="topic.first",
        pair_id=1,
    )
    await repo_111.admit_generation_triggers(
        (_anchor_trigger(session_id=first_session, topic_id="topic.first"),),
        limit=1,
        window=timedelta(hours=24),
        at=NOW,
    )
    blocked_session = await _start_generation_session(
        repo_111,
        topic_id="topic.second",
        pair_id=2,
    )
    blocked_trigger = _anchor_trigger(
        session_id=blocked_session,
        pair_id=2,
        topic_id="topic.second",
    )
    await _complete(
        repo_111,
        _reservation(
            key="owned-repair-item",
            pair_id=7,
            learning_item_id=70,
            card_version_id=700,
        ),
        at=NOW,
    )
    repair = OutboxEvent(
        event_key="form-demand:7:70:repair",
        event_kind="form_demand",
        payload={
            "pair_id": 7,
            "learning_item_id": 70,
            "demand_generation": "repair",
        },
    )

    admission = await repo_111.admit_generation_triggers(
        (blocked_trigger,),
        repair_events=(repair,),
        repair_session_id=blocked_session,
        limit=1,
        window=timedelta(hours=24),
        at=NOW + timedelta(minutes=1),
    )

    assert admission.blocked_trigger_keys == (blocked_trigger[0].trigger_key,)
    pending_keys = {
        str(row["event_key"])
        for row in await repo_111.list_pending_outbox(now=NOW + timedelta(minutes=1))
    }
    assert repair.event_key in pending_keys
    assert blocked_trigger[1].event_key not in pending_keys


async def test_repair_admission_rejects_non_repair_and_unowned_events(repo_111):
    session_id = await _start_generation_session(
        repo_111,
        topic_id="topic.anchor",
        pair_id=1,
    )
    _trigger, anchor_event = _anchor_trigger(
        session_id=session_id,
        pair_id=1,
        topic_id="topic.anchor",
    )
    with pytest.raises(ValueError, match="must be a repair demand"):
        await repo_111.admit_generation_triggers(
            (),
            repair_events=(anchor_event,),
            repair_session_id=session_id,
            limit=1,
            window=timedelta(hours=24),
            at=NOW,
        )

    unowned_repair = OutboxEvent(
        event_key="form-demand:1:999:repair",
        event_kind="form_demand",
        payload={
            "pair_id": 1,
            "learning_item_id": 999,
            "demand_generation": "repair",
        },
    )
    await repo_111.set_generation_quota_enabled(True)
    assert await repo_111.can_forward_generation_outbox(unowned_repair) is False
    with pytest.raises(ValueError, match="learner-owned item"):
        await repo_111.admit_generation_triggers(
            (),
            repair_events=(unowned_repair,),
            repair_session_id=session_id,
            limit=1,
            window=timedelta(hours=24),
            at=NOW,
        )

    await repo_111.finish_session(
        session_id,
        units_completed=0,
        units_correct=0,
        at=NOW,
    )
    with pytest.raises(ValueError, match="finished session"):
        await repo_111.admit_generation_triggers(
            (),
            repair_events=(unowned_repair,),
            repair_session_id=session_id,
            limit=1,
            window=timedelta(hours=24),
            at=NOW,
        )

    assert await repo_111.list_pending_outbox(now=NOW) == []


async def test_concurrent_generation_admission_cannot_exceed_limit(repo_111, settings):
    session_id = await _start_generation_session(
        repo_111,
        topic_id="topic.concurrent",
        pair_id=1,
    )
    second_db = await aiosqlite.connect(settings.db_dir / "111.sqlite", timeout=30)
    second_db.row_factory = aiosqlite.Row
    await second_db.execute("PRAGMA busy_timeout=30000")
    second_repo = UserRepo(second_db)
    try:
        results = await asyncio.gather(
            repo_111.admit_generation_triggers(
                (
                    _anchor_trigger(
                        session_id=session_id,
                        topic_id="topic.concurrent",
                        rank=1,
                    ),
                ),
                limit=1,
                window=timedelta(hours=24),
                at=NOW,
            ),
            second_repo.admit_generation_triggers(
                (
                    _anchor_trigger(
                        session_id=session_id,
                        topic_id="topic.concurrent",
                        rank=2,
                    ),
                ),
                limit=1,
                window=timedelta(hours=24),
                at=NOW,
            ),
        )
    finally:
        await second_db.close()

    assert sorted(len(result.admitted_trigger_keys) for result in results) == [0, 1]
    assert sorted(len(result.blocked_trigger_keys) for result in results) == [0, 1]
    async with repo_111._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 1


async def test_reset_and_dbmanager_delete_cover_every_new_table(repo_111, db_manager, settings):
    await _complete(repo_111, _reservation(), at=NOW)
    session_id = await _start_generation_session(
        repo_111,
        topic_id="topic.trigger",
        pair_id=99,
    )
    await repo_111.admit_generation_triggers(
        (
            _anchor_trigger(
                session_id=session_id,
                pair_id=99,
                topic_id="topic.trigger",
            ),
        ),
        limit=5,
        window=timedelta(hours=24),
        at=NOW,
    )
    await repo_111.reset_learning_state()
    state = await repo_111.load_scheduler_state(now=NOW)
    assert state.activity_seq == 0
    assert state.next_decision_seq == 1
    assert state.pairs == ()
    assert state.forms == ()
    async with repo_111._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 0

    db_path = settings.db_dir / "111.sqlite"
    await db_manager.delete_user(111)
    assert not db_path.exists()
    assert not (settings.db_dir / "111.sqlite-wal").exists()
    assert not (settings.db_dir / "111.sqlite-shm").exists()


async def test_generation_trigger_must_match_its_session_and_known_pair(repo_111):
    session_id = await _start_generation_session(
        repo_111,
        topic_id="topic.actual",
        pair_id=7,
    )
    await repo_111.ensure_pair_state(
        pair_id=8,
        topic_id="topic.other",
        mode=Mode.YKI,
        policy_version="test-policy",
        at=NOW,
    )

    canonical_trigger, canonical_event = _anchor_trigger(
        session_id=session_id,
        pair_id=7,
        topic_id="topic.actual",
    )
    noncanonical_event = replace(canonical_event, event_key="arbitrary-generation-key")
    noncanonical_trigger = replace(
        canonical_trigger,
        trigger_key=f"generation-trigger:{session_id}:{noncanonical_event.event_key}",
    )
    with pytest.raises(ValueError, match="outbox payload is inconsistent"):
        await repo_111.admit_generation_triggers(
            ((noncanonical_trigger, noncanonical_event),),
            limit=5,
            window=timedelta(hours=24),
            at=NOW,
        )

    with pytest.raises(ValueError, match="session topic and mode"):
        await repo_111.admit_generation_triggers(
            (
                _anchor_trigger(
                    session_id=session_id,
                    pair_id=7,
                    topic_id="topic.forged",
                ),
            ),
            limit=5,
            window=timedelta(hours=24),
            at=NOW,
        )

    with pytest.raises(ValueError, match="learner pair"):
        await repo_111.admit_generation_triggers(
            (
                _anchor_trigger(
                    session_id=session_id,
                    pair_id=8,
                    topic_id="topic.actual",
                ),
            ),
            limit=5,
            window=timedelta(hours=24),
            at=NOW,
        )

    with pytest.raises(ValueError, match="unknown learner pair"):
        await repo_111.admit_generation_triggers(
            (
                _anchor_trigger(
                    session_id=session_id,
                    pair_id=9,
                    topic_id="topic.actual",
                ),
            ),
            limit=5,
            window=timedelta(hours=24),
            at=NOW,
        )

    await repo_111.finish_session(
        session_id,
        units_completed=0,
        units_correct=0,
        at=NOW,
    )
    with pytest.raises(ValueError, match="finished session"):
        await repo_111.admit_generation_triggers(
            (
                _anchor_trigger(
                    session_id=session_id,
                    pair_id=7,
                    topic_id="topic.actual",
                ),
            ),
            limit=5,
            window=timedelta(hours=24),
            at=NOW,
        )

    async with repo_111._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 0
    assert await repo_111.list_pending_outbox(now=NOW) == []


async def test_foreign_keys_and_integrity_are_clean(repo_111):
    await _complete(repo_111, _reservation(), at=NOW)
    async with repo_111._db.execute("PRAGMA foreign_key_check") as cursor:
        assert await cursor.fetchall() == []
    async with repo_111._db.execute("PRAGMA integrity_check") as cursor:
        assert str((await cursor.fetchone())[0]) == "ok"
