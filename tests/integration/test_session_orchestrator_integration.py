"""Integration coverage for stable-item session decisions and learner transitions."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from yki.adapters.fake import FakeLLMClient
from yki.core.learning_scheduler import SupplyDemand
from yki.core.models import GrammarNoteLevel, InventoryCardContent, Mode, Phase, ReviewWindow
from yki.core.session import SessionOrchestrator
from yki.core.themes import ThemeCatalog
from yki.db.repo import UserRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication
from yki.llm.prompt_spec import LEARNER_FEEDBACK, get_prompt_spec
from yki.llm.thread_scope import LLMThreadScope
from tests.learning_support import make_card_content
from tests.shared_inventory_support import (
    form_metadata,
    lemma_type_resolution_json,
    lexeme_metadata,
)

NOW = datetime(2026, 8, 23, 9, 0, tzinfo=timezone.utc)
TOPIC = "greetings.basic_hello"
THEMES_PATH = Path(__file__).resolve().parents[2] / "content" / "themes.toml"


@dataclass
class MutableClock:
    value: datetime = NOW

    def __call__(self) -> datetime:
        return self.value


@pytest.fixture
def clock():
    return MutableClock()


@pytest.fixture
async def repo(db_manager):
    return UserRepo(await db_manager.get_db(111))


@pytest.fixture
def orchestrator(repo, shared_inventory_repo, clock):
    return SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )


def _untrusted_orchestrator(
    repo: UserRepo,
    shared: SharedInventoryRepo,
    clock: MutableClock,
    *,
    limit: int = 5,
) -> SessionOrchestrator:
    return SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared,
        user_id=111,
        now=clock,
        untrusted_generation_limit_24h=limit,
    )


def _content(
    label: str,
    *,
    answer: str | None = None,
    has_consonant_gradation: bool = False,
) -> InventoryCardContent:
    expected = answer or label
    return make_card_content(
        phrase_fi=f"{label}!",
        phrase_ru=f"{label} по-русски",
        dialogue_fi=f"— {label}!\n— {label}!",
        dialogue_ru=f"— {label}!\n— {label}!",
        exercise_prompt=f"Sano {label}",
        correct_answer=expected,
        grammar_note_standard=(
            f"Начальная форма: {label}" + ("\nKPT: есть" if has_consonant_gradation else "")
        ),
        grammar_note_advanced=(
            f"Начальная форма: {label}\nЗначение: тестовое значение"
            + ("\nKPT: есть" if has_consonant_gradation else "")
        ),
        hints=(expected[:1],),
    )


def _publication(
    form_id: int,
    *,
    anchor: bool,
    stage_rank: int,
) -> PairFormPublication:
    return PairFormPublication(
        lexeme_form_id=form_id,
        stage="core",
        stage_rank=stage_rank,
        priority_score=1.0 / stage_rank,
        evidence_status="catalog_prior",
        evidence_confidence=0.0,
        is_anchor=anchor,
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        evidence_fingerprint="none",
    )


async def _publish_lemma(
    shared: SharedInventoryRepo,
    *,
    rank: int,
    lemma: str,
    lemma_type: str = "invariant",
    topic_id: str = TOPIC,
    forms: tuple[tuple[str, str], ...] | None = None,
    ready_additional: bool = True,
    has_consonant_gradation: bool | None = None,
) -> tuple[int, ...]:
    pair = await shared.ensure_learning_pair(
        topic_id=topic_id,
        mode=Mode.YKI,
        cefr_level="A1",
    )
    lexeme = await shared.upsert_lexeme(
        lemma=lemma,
        lemma_type=lemma_type,
        source="session-test",
        **lexeme_metadata(
            lemma_type,
            has_consonant_gradation=bool(has_consonant_gradation),
        ),
    )
    form_specs = forms or (("base", lemma),)
    form_rows = [
        await shared.upsert_lexeme_form(
            lexeme_id=lexeme.id,
            slot_id=slot,
            surface_fi=surface,
            morph={"slot": slot},
            min_cefr="A1",
            catalog_content_signature="catalog-v3",
            **form_metadata(surface),
        )
        for slot, surface in form_specs
    ]
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=rank,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    published = await shared.publish_pair_lemma(
        pair_lemma_id=reserved.id,
        anchor_lexeme_form_id=form_rows[0].id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        forms=tuple(
            _publication(form.id, anchor=index == 0, stage_rank=index + 1)
            for index, form in enumerate(form_rows)
        ),
        anchor_content=_content(
            form_specs[0][1],
            answer=form_specs[0][1],
            has_consonant_gradation=bool(has_consonant_gradation),
        ),
    )
    item_ids: list[int] = []
    for index, (form, (_, surface)) in enumerate(zip(form_rows, form_specs, strict=True)):
        item_id = await shared.get_learning_item_id(
            pair_lemma_id=published.id,
            lexeme_form_id=form.id,
        )
        assert item_id is not None
        item_ids.append(item_id)
        if index and ready_additional:
            await shared.activate_card_version(
                learning_item_id=item_id,
                content=_content(f"{lemma}-{form.slot_id}", answer=surface),
            )
    return tuple(item_ids)


async def _publish_ranks(
    shared: SharedInventoryRepo,
    count: int,
    *,
    first_forms: tuple[tuple[str, str], ...] | None = None,
    ready_first_additional: bool = True,
) -> list[tuple[int, ...]]:
    rows = []
    for rank in range(1, count + 1):
        rows.append(
            await _publish_lemma(
                shared,
                rank=rank,
                lemma=f"lemma{rank}",
                forms=first_forms if rank == 1 else None,
                ready_additional=ready_first_additional,
            )
        )
    return rows


async def _present_and_complete(orchestrator, state) -> int:
    unit = await orchestrator.activate_next_scheduled_unit(state)
    assert unit is not None
    item_id = state.current_decision.reservation.learning_item_id
    assert await orchestrator.confirm_current_presentation(state) is True
    state.last_answer = unit.correct_answer
    await orchestrator.complete_unit(state, True)
    return item_id


async def test_first_anchor_is_reserved_before_confirmation(
    orchestrator, repo, shared_inventory_repo
):
    (anchor_id,) = await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="hei",
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)

    unit = await orchestrator.activate_next_scheduled_unit(state)
    assert unit is not None
    assert state.current_decision.reservation.learning_item_id == anchor_id
    assert state.current_decision.reservation.reason_code == "new_lemma_phase"
    assert state.current_decision.reservation.payload["phase"] == "input"
    assert state.current_decision.presentation_confirmed is False
    before = await repo.load_scheduler_state(now=NOW)
    assert before.forms == ()
    assert before.pairs[0].new_lane_phase == 0

    assert await orchestrator.confirm_current_presentation(state) is True
    after = await repo.load_scheduler_state(now=NOW)
    assert after.forms[0].learning_item_id == anchor_id
    assert after.forms[0].unanswered is True
    assert after.pairs[0].new_lane_phase == 1


async def test_feedback_uses_user_topic_level_mode_thread_scope(
    repo,
    shared_inventory_repo,
    clock,
):
    await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    llm = FakeLLMClient()
    orchestrator = SessionOrchestrator(
        repo=repo,
        llm=llm,
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(state)
    assert unit is not None
    await orchestrator.confirm_current_presentation(state)

    await orchestrator.evaluate_answer(state, "definitely wrong")

    assert llm.call_log[-1]["thread_scope"] == LLMThreadScope.learner_feedback(
        user_id=111,
        topic_id=TOPIC,
        cefr_level="A1",
        mode="yki",
    )


async def test_feedback_uses_prompt_identity_without_chaining_for_stateless_provider(
    repo,
    shared_inventory_repo,
    clock,
):
    class _StatelessFakeLLM(FakeLLMClient):
        @property
        def capabilities(self):
            return replace(
                super().capabilities,
                explicit_response_chaining=False,
                prompt_cache_key="advisory",
            )

    await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    llm = _StatelessFakeLLM()
    orchestrator = SessionOrchestrator(
        repo=repo,
        llm=llm,
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    assert await orchestrator.activate_next_scheduled_unit(state) is not None
    await orchestrator.confirm_current_presentation(state)
    state.response_id = "prior-response"

    await orchestrator.evaluate_answer(state, "definitely wrong")

    spec = get_prompt_spec(LEARNER_FEEDBACK)
    call = llm.call_log[-1]
    assert call["previous_response_id"] is None
    assert call["prompt_cache_key"] == f"feedback:{spec.fingerprint}"
    assert call["prompt_spec"] is spec
    assert state.response_id == ""


async def test_three_anchors_then_disclosed_known_form(orchestrator, repo, shared_inventory_repo):
    published = await _publish_ranks(
        shared_inventory_repo,
        4,
        first_forms=(("base", "same"), ("partitive", "samea")),
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    selected = [await _present_and_complete(orchestrator, state) for _ in range(3)]
    assert selected == [published[0][0], published[1][0], published[2][0]]

    unit = await orchestrator.activate_next_scheduled_unit(state)
    assert unit is not None
    assert state.current_decision.reservation.learning_item_id == published[0][1]
    assert state.current_decision.reservation.decision_kind == "new_form"
    snapshot = await repo.load_scheduler_state(now=NOW)
    assert snapshot.pairs[0].new_lane_phase == 3


async def test_review_interrupt_does_not_move_novel_phase(
    orchestrator, repo, shared_inventory_repo, clock
):
    published = await _publish_ranks(
        shared_inventory_repo,
        4,
        first_forms=(("base", "lemma1"), ("partitive", "lemma1a")),
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    for _ in range(3):
        await _present_and_complete(orchestrator, state)
    clock.value = NOW + timedelta(days=1)
    state.due_backlog_at_session_start = 3
    state.review_pattern_position = 2

    await orchestrator.activate_next_scheduled_unit(state)
    assert state.current_decision.reservation.decision_kind == "review"
    phase = (await repo.load_scheduler_state(now=clock.value)).pairs[0].new_lane_phase
    await orchestrator.confirm_current_presentation(state)
    assert (await repo.load_scheduler_state(now=clock.value)).pairs[0].new_lane_phase == phase
    state.last_answer = state.current_unit.correct_answer
    await orchestrator.complete_unit(state, True)

    await orchestrator.activate_next_scheduled_unit(state)
    assert state.current_decision.reservation.learning_item_id == published[0][1]
    assert state.current_decision.reservation.decision_kind == "new_form"


async def test_unavailable_form_phase_falls_back_and_accrues_debt_once(
    orchestrator, repo, shared_inventory_repo
):
    published = await _publish_ranks(
        shared_inventory_repo,
        4,
        first_forms=(("base", "lemma1"), ("partitive", "lemma1a")),
        ready_first_additional=False,
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    for _ in range(3):
        await _present_and_complete(orchestrator, state)

    await orchestrator.activate_next_scheduled_unit(state)
    assert state.current_decision.reservation.learning_item_id == published[3][0]
    assert state.current_decision.reservation.payload["debt_delta"] == 1
    pending = await repo.list_pending_outbox(now=NOW)
    assert any(
        row["event_kind"] == "form_demand"
        and json.loads(row["payload_json"])["learning_item_id"] == published[0][1]
        for row in pending
    )
    await orchestrator.confirm_current_presentation(state)
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].known_form_debt == 1


async def test_no_ready_content_returns_waiter_demand(orchestrator, repo, shared_inventory_repo):
    pair = await shared_inventory_repo.ensure_learning_pair(
        topic_id=TOPIC,
        mode=Mode.YKI,
        cefr_level="A1",
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    assert await orchestrator.activate_next_scheduled_unit(state) is None
    assert state.waiting_demands[0].pair_id == pair.id
    assert state.waiting_demands[0].learning_rank == 1
    outbox = await repo.list_pending_outbox(now=NOW)
    assert outbox[0]["event_kind"] == "anchor_hwm"


async def test_untrusted_generation_quota_blocks_only_after_five_frontier_pushes(
    repo, shared_inventory_repo, clock
):
    restricted = _untrusted_orchestrator(repo, shared_inventory_repo, clock)
    pair = await shared_inventory_repo.ensure_learning_pair(
        topic_id=TOPIC,
        mode=Mode.YKI,
        cefr_level="A1",
    )

    for index in range(5):
        clock.value = NOW + timedelta(hours=index)
        state = await restricted.start_session(TOPIC, Mode.YKI)
        assert await restricted.activate_next_scheduled_unit(state) is None
        assert state.waiting_demands == (
            SupplyDemand(kind="anchor_rank", pair_id=pair.id, learning_rank=1),
        )
        assert state.generation_limited_until is None
        await restricted.finish_session(state)

    clock.value = NOW + timedelta(hours=5)
    blocked = await restricted.start_session(TOPIC, Mode.YKI)
    assert await restricted.activate_next_scheduled_unit(blocked) is None
    assert blocked.waiting_demands == ()
    assert blocked.generation_limited_until == NOW + timedelta(hours=24)
    assert blocked.generation_limit_checked_at == clock.value

    async with repo._db.execute(
        "SELECT COUNT(*), MIN(triggered_at), MAX(triggered_at) FROM generation_trigger_events"
    ) as cursor:
        count, oldest, newest = await cursor.fetchone()
    assert int(count) == 5
    assert str(oldest) == NOW.isoformat()
    assert str(newest) == (NOW + timedelta(hours=4)).isoformat()

    # The quota governs only a new generation push. Content that another
    # learner or worker has already made ready remains immediately usable.
    await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    ready = await restricted.start_session(TOPIC, Mode.YKI)
    assert await restricted.activate_next_scheduled_unit(ready) is not None
    assert ready.generation_limited_until is None


async def test_untrusted_form_prefetch_waits_for_real_miss_before_counting(
    repo, shared_inventory_repo, clock
):
    published = await _publish_ranks(
        shared_inventory_repo,
        4,
        first_forms=(("base", "lemma1"), ("partitive", "lemma1a")),
        ready_first_additional=False,
    )
    restricted = _untrusted_orchestrator(repo, shared_inventory_repo, clock)
    state = await restricted.start_session(TOPIC, Mode.YKI)
    for _ in range(3):
        await _present_and_complete(restricted, state)

    pending_before_miss = await repo.list_pending_outbox(now=NOW)
    assert not any(row["event_kind"] == "form_demand" for row in pending_before_miss)
    async with repo._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 0

    assert await restricted.activate_next_scheduled_unit(state) is not None
    assert state.current_decision.reservation.learning_item_id == published[3][0]
    pending_after_miss = await repo.list_pending_outbox(now=NOW)
    assert any(
        row["event_kind"] == "form_demand"
        and json.loads(row["payload_json"])["learning_item_id"] == published[0][1]
        for row in pending_after_miss
    )
    async with repo._db.execute(
        "SELECT demand_kind, learning_item_id FROM generation_trigger_events"
    ) as cursor:
        rows = await cursor.fetchall()
    assert [tuple(row) for row in rows] == [("form_item", published[0][1])]


async def test_untrusted_quota_does_not_restrict_explicit_review(
    repo, shared_inventory_repo, clock
):
    restricted = _untrusted_orchestrator(repo, shared_inventory_repo, clock)
    (learned_item_id,) = await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="hei",
    )
    lesson = await restricted.start_session(TOPIC, Mode.YKI)
    await _present_and_complete(restricted, lesson)
    await restricted.finish_session(lesson)

    # Completing an anchor does not proactively spend or bypass the quota.
    assert await repo.list_pending_outbox(now=NOW) == []
    for _ in range(5):
        frontier = await restricted.start_session(TOPIC, Mode.YKI)
        assert await restricted.activate_next_scheduled_unit(frontier) is None
        await restricted.finish_session(frontier)

    blocked = await restricted.start_session(TOPIC, Mode.YKI)
    assert await restricted.activate_next_scheduled_unit(blocked) is None
    assert blocked.generation_limited_until is not None
    await restricted.finish_session(blocked)

    review = await restricted.start_review_session(Mode.YKI, ReviewWindow.ALL)
    assert review is not None
    assert await restricted.activate_next_scheduled_unit(review) is not None
    assert review.current_decision.reservation.decision_kind == "review"
    assert review.generation_limited_until is None
    await restricted.confirm_current_presentation(review)
    review.last_answer = review.current_unit.correct_answer
    await restricted.complete_unit(review, True)
    await restricted.finish_session(review)

    # Missing content for an owned review item is repair, not novel supply.
    assert await shared_inventory_repo.quarantine_active_card(learned_item_id) is True
    repair_review = await restricted.start_review_session(Mode.YKI, ReviewWindow.ALL)
    assert repair_review is not None
    assert await restricted.activate_next_scheduled_unit(repair_review) is None
    assert repair_review.waiting_demands
    assert repair_review.generation_limited_until is None
    pending = await repo.list_pending_outbox(now=clock.value)
    repair_rows = [
        row
        for row in pending
        if row["event_kind"] == "form_demand"
        and json.loads(row["payload_json"])["learning_item_id"] == learned_item_id
    ]
    assert len(repair_rows) == 1
    assert json.loads(repair_rows[0]["payload_json"])["demand_generation"] == "repair"
    async with repo._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 5


async def test_wrong_duplicate_wrong_then_correct_is_exactly_once(
    orchestrator, repo, shared_inventory_repo
):
    await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(state)
    await orchestrator.confirm_current_presentation(state)
    state.last_answer = "väärin"
    await orchestrator.complete_unit(state, False)
    await orchestrator.complete_unit(state, False)
    state.last_answer = state.current_unit.correct_answer
    await orchestrator.complete_unit(state, True)
    await orchestrator.complete_unit(state, True)

    snapshot = await repo.load_scheduler_state(now=NOW)
    form = snapshot.forms[0]
    assert form.failures == 1
    assert form.attempts == 2
    assert form.repetitions == 1
    assert snapshot.activity_seq == 1
    assert state.units_completed == state.units_correct == 1


async def test_review_only_wrong_retains_item_and_applies_one_lapse(
    orchestrator, repo, shared_inventory_repo, clock
):
    await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    lesson = await orchestrator.start_session(TOPIC, Mode.YKI)
    await _present_and_complete(orchestrator, lesson)
    clock.value = NOW + timedelta(days=1)

    review = await orchestrator.start_review_session(Mode.YKI, ReviewWindow.ALL)
    assert review is not None
    await orchestrator.activate_next_scheduled_unit(review)
    await orchestrator.confirm_current_presentation(review)
    review.last_answer = "väärin"
    await orchestrator.complete_unit(review, False)
    await orchestrator.complete_unit(review, False)
    assert orchestrator.has_more_review_cards(review) is True
    assert review.review_index == 0
    form = (await repo.load_scheduler_state(now=clock.value)).forms[0]
    assert form.failures == 1
    assert form.lapses == 1

    review.last_answer = review.current_unit.correct_answer
    await orchestrator.complete_unit(review, True)
    assert review.review_index == 1
    assert orchestrator.has_more_review_cards(review) is False


async def test_review_only_falls_back_across_pairs_and_demands_unavailable_first_item(
    orchestrator, repo, shared_inventory_repo, clock
):
    other_topic = "food.restaurants"
    (first_item,) = await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="hei",
    )
    first_session = await orchestrator.start_session(TOPIC, Mode.YKI)
    await _present_and_complete(orchestrator, first_session)
    await orchestrator.finish_session(first_session)

    (second_item,) = await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="kiitos",
        topic_id=other_topic,
    )
    second_session = await orchestrator.start_session(other_topic, Mode.YKI)
    await _present_and_complete(orchestrator, second_session)
    await orchestrator.finish_session(second_session)

    clock.value = NOW + timedelta(days=1)
    assert await shared_inventory_repo.quarantine_active_card(first_item) is True
    review = await orchestrator.start_review_session(Mode.YKI, ReviewWindow.ALL)
    assert review is not None

    unit = await orchestrator.activate_next_scheduled_unit(review)

    assert unit is not None
    assert review.current_decision.reservation.learning_item_id == second_item
    assert review.current_decision.reservation.reason_code == (
        "explicit_review_unavailable_item_fallback"
    )
    assert review.waiting_demands[0].kind == "anchor_rank"
    assert review.waiting_demands[0].learning_rank == 1
    pending = await repo.list_pending_outbox(now=clock.value)
    assert any(
        row["event_kind"] == "anchor_hwm" and json.loads(row["payload_json"])["rank"] == 1
        for row in pending
    )


async def test_mixed_review_wrong_preserves_pattern_position(
    orchestrator, repo, shared_inventory_repo, clock
):
    await _publish_ranks(shared_inventory_repo, 2)
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await _present_and_complete(orchestrator, state)
    clock.value = NOW + timedelta(days=1)
    state.due_backlog_at_session_start = 1
    state.review_pattern_position = 2
    await orchestrator.activate_next_scheduled_unit(state)
    assert state.current_decision.reservation.decision_kind == "review"
    await orchestrator.confirm_current_presentation(state)

    state.last_answer = "väärin"
    await orchestrator.complete_unit(state, False)
    assert state.review_pattern_position == 2
    assert (await repo.load_scheduler_state(now=clock.value)).forms[0].lapses == 1


async def test_quarantined_pinned_version_keeps_decision_and_demands_repair(
    orchestrator, repo, shared_inventory_repo, clock
):
    (item_id,) = await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(state)
    decision_id = state.current_decision.decision_id
    assert await shared_inventory_repo.quarantine_active_card(item_id) is True

    restarted = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    restored = await restarted.restore_active_session()
    assert restored is not None
    assert restored.current_decision.decision_id == decision_id
    assert restored.current_unit is None
    assert restored.waiting_demands[0].kind == "anchor_rank"
    snapshot = await repo.load_scheduler_state(now=NOW)
    assert snapshot.forms == ()
    assert snapshot.active_decision.decision_id == decision_id


async def test_untrusted_restore_uses_owned_item_repair_without_spending_quota(
    repo, shared_inventory_repo, clock
):
    (item_id,) = await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    restricted = _untrusted_orchestrator(repo, shared_inventory_repo, clock)
    state = await restricted.start_session(TOPIC, Mode.YKI)
    assert await restricted.activate_next_scheduled_unit(state) is not None
    decision_id = state.current_decision.decision_id
    assert await shared_inventory_repo.quarantine_active_card(item_id) is True

    restarted = _untrusted_orchestrator(repo, shared_inventory_repo, clock)
    restored = await restarted.restore_active_session()

    assert restored is not None
    assert restored.current_decision.decision_id == decision_id
    assert restored.current_unit is None
    pending = await repo.list_pending_outbox(now=clock.value)
    assert len(pending) == 1
    assert json.loads(pending[0]["payload_json"]) == {
        "pair_id": restored.pair_id,
        "learning_item_id": item_id,
        "demand_generation": "repair",
    }
    async with repo._db.execute("SELECT COUNT(*) FROM generation_trigger_events") as cursor:
        assert int((await cursor.fetchone())[0]) == 0


async def test_repaired_quarantined_pinned_card_starts_new_presentation_cycle(
    orchestrator, repo, shared_inventory_repo
):
    (item_id,) = await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(state)
    original_decision_id = state.current_decision.decision_id
    await orchestrator.confirm_current_presentation(state)
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].novel_presentation_seq == 1

    assert await shared_inventory_repo.quarantine_active_card(item_id) is True
    replacement_version = await shared_inventory_repo.activate_card_version(
        learning_item_id=item_id,
        content=_content("safe-repair", answer="safe-repair"),
    )

    assert await orchestrator.has_ready_scheduled_unit(state) is True
    repaired = await orchestrator.activate_next_scheduled_unit(state)

    assert repaired is not None
    assert repaired.correct_answer == "safe-repair"
    assert state.current_decision.decision_id > original_decision_id
    assert state.current_decision.reservation.card_version_id == replacement_version
    assert state.current_decision.reservation.decision_kind == "review"
    assert state.current_decision.reservation.is_novel is False
    assert state.current_decision.presentation_confirmed is False
    await orchestrator.confirm_current_presentation(state)
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].novel_presentation_seq == 1


async def test_restore_after_committed_success_recovers_open_session_envelope(
    orchestrator, repo, shared_inventory_repo, clock
):
    published = await _publish_ranks(shared_inventory_repo, 2)
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(state)
    await orchestrator.confirm_current_presentation(state)
    decision = state.current_decision

    await repo.apply_correct(
        decision.decision_id,
        application_id=f"decision:{decision.decision_id}:success",
        quality=4,
        answer=state.current_unit.correct_answer,
        at=clock.value,
    )

    restarted = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    restored = await restarted.restore_active_session()

    assert restored is not None
    assert restored.units_completed == restored.units_correct == 1
    assert restored.current_decision is None
    assert await restarted.activate_next_scheduled_unit(restored) is not None
    assert restored.current_decision.reservation.learning_item_id == published[1][0]


async def test_restore_keeps_lesson_pair_during_cross_pair_review(
    orchestrator, repo, shared_inventory_repo, clock
):
    other_topic = "food.restaurants"
    (review_item,) = await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="kiitos",
        topic_id=other_topic,
    )
    earlier = await orchestrator.start_session(other_topic, Mode.YKI)
    await _present_and_complete(orchestrator, earlier)
    await orchestrator.finish_session(earlier)

    (lesson_item,) = await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="hei",
        topic_id=TOPIC,
    )
    clock.value = NOW + timedelta(days=1)
    lesson = await orchestrator.start_session(TOPIC, Mode.YKI)
    lesson.due_backlog_at_session_start = 1
    lesson.review_pattern_position = 2
    lesson_pair_id = lesson.pair_id
    await orchestrator.activate_next_scheduled_unit(lesson)
    assert lesson.current_decision.reservation.learning_item_id == review_item

    restarted = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    restored = await restarted.restore_active_session()

    assert restored is not None
    assert restored.topic_id == TOPIC
    assert restored.pair_id == lesson_pair_id
    await restarted.confirm_current_presentation(restored)
    restored.last_answer = restored.current_unit.correct_answer
    await restarted.complete_unit(restored, True)
    await restarted.activate_next_scheduled_unit(restored)
    assert restored.current_decision.reservation.learning_item_id == lesson_item


async def test_consonant_gradation_marker_survives_inventory_hydration(
    orchestrator, shared_inventory_repo
):
    await _publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        has_consonant_gradation=True,
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(state)

    assert unit is not None
    assert state.current_has_kpt is True
    assert "KPT: есть" in orchestrator.format_noticing_phase(
        unit,
        GrammarNoteLevel.STANDARD,
    )


async def test_restart_before_and_after_presentation_confirmation(
    orchestrator, repo, shared_inventory_repo, clock
):
    await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(state)
    decision_id = state.current_decision.decision_id

    before = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    restored = await before.restore_active_session()
    assert restored.current_decision.decision_id == decision_id
    assert restored.current_phase == Phase.INPUT
    assert (await repo.load_scheduler_state(now=NOW)).forms == ()

    assert await before.confirm_current_presentation(restored) is True
    after = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        now=clock,
    )
    restored_again = await after.restore_active_session()
    assert restored_again.current_decision.decision_id == decision_id
    assert restored_again.current_phase == Phase.RETRIEVAL
    assert len((await repo.load_scheduler_state(now=NOW)).forms) == 1


async def test_stop_after_confirm_then_new_session_recovers_same_unanswered_item(
    orchestrator, repo, shared_inventory_repo
):
    (item_id,) = await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    first = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(first)
    await orchestrator.confirm_current_presentation(first)
    await orchestrator.finish_session(first)

    second = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(second)
    assert second.current_decision.reservation.learning_item_id == item_id
    assert second.current_decision.presentation_confirmed is False
    assert await orchestrator.confirm_current_presentation(second) is True
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].novel_presentation_seq == 1


async def test_suspended_unanswered_item_is_not_recovered(
    orchestrator,
    repo,
    shared_inventory_repo,
):
    published = await _publish_ranks(shared_inventory_repo, 2)
    first = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(first)
    await orchestrator.confirm_current_presentation(first)
    await orchestrator.finish_session(first)
    await repo._db.execute(
        "UPDATE user_form_state SET suspended_at = ? WHERE learning_item_id = ?",
        (NOW.isoformat(), published[0][0]),
    )
    await repo._db.commit()

    second = await orchestrator.start_session(TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(second)

    assert unit is None
    assert second.current_decision is None
    snapshot = await repo.load_scheduler_state(now=NOW)
    assert snapshot.pairs[0].next_new_lemma_rank == 1
    assert snapshot.forms[0].learning_item_id == published[0][0]
    assert snapshot.forms[0].suspended_at == NOW


async def test_unpinned_unanswered_anchor_recovers_without_second_phase_advance(
    orchestrator, repo, shared_inventory_repo
):
    published = await _publish_ranks(shared_inventory_repo, 2)
    first = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(first)
    await orchestrator.confirm_current_presentation(first)
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].new_lane_phase == 1
    await repo.clear_active_decision()

    resumed = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(resumed)
    assert resumed.current_decision.reservation.learning_item_id == published[0][0]
    assert resumed.current_decision.reservation.reason_code == "recover_blocking_unanswered_anchor"
    assert resumed.current_decision.reservation.is_novel is False
    await orchestrator.confirm_current_presentation(resumed)
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].new_lane_phase == 1
    resumed.last_answer = resumed.current_unit.correct_answer
    await orchestrator.complete_unit(resumed, True)
    assert (await repo.load_scheduler_state(now=NOW)).pairs[0].next_new_lemma_rank == 2


async def test_anchor_completion_emits_hwm_and_suppresses_introduced_anchor_from_new(
    orchestrator, repo, shared_inventory_repo
):
    published = await _publish_ranks(shared_inventory_repo, 2)
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    assert await _present_and_complete(orchestrator, state) == published[0][0]
    snapshot = await repo.load_scheduler_state(now=NOW)
    assert snapshot.pairs[0].next_new_lemma_rank == 2
    assert any(
        row["event_kind"] == "anchor_hwm" and json.loads(row["payload_json"])["rank"] == 2
        for row in await repo.list_pending_outbox(now=NOW)
    )

    await orchestrator.activate_next_scheduled_unit(state)
    assert state.current_decision.reservation.learning_item_id == published[1][0]


async def test_same_surface_different_slots_have_independent_progress(
    orchestrator, repo, shared_inventory_repo
):
    published = await _publish_ranks(
        shared_inventory_repo,
        3,
        first_forms=(("slot_a", "sama"), ("slot_b", "sama")),
    )
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    for _ in range(3):
        await _present_and_complete(orchestrator, state)
    assert await _present_and_complete(orchestrator, state) == published[0][1]

    snapshot = await repo.load_scheduler_state(now=NOW)
    same_lemma = [
        form for form in snapshot.forms if form.pair_lemma_id == snapshot.lemmas[0].pair_lemma_id
    ]
    assert {form.slot_id for form in same_lemma} == {"slot_a", "slot_b"}
    assert len({form.learning_item_id for form in same_lemma}) == 2


async def test_content_repair_version_preserves_existing_srs_progress(
    orchestrator, repo, shared_inventory_repo, clock
):
    (item_id,) = await _publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await _present_and_complete(orchestrator, state)
    first = (await repo.load_scheduler_state(now=NOW)).forms[0]

    replacement_version = await shared_inventory_repo.activate_card_version(
        learning_item_id=item_id,
        content=_content("repaired", answer="repaired"),
    )
    clock.value = NOW + timedelta(days=1)
    review = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(review)
    assert review.current_decision.reservation.card_version_id == replacement_version
    assert review.current_decision.reservation.decision_kind == "review"
    await orchestrator.confirm_current_presentation(review)
    review.last_answer = "repaired"
    await orchestrator.complete_unit(review, True)

    updated = (await repo.load_scheduler_state(now=clock.value)).forms[0]
    assert updated.learning_item_id == first.learning_item_id
    assert updated.repetitions == first.repetitions + 1
    assert updated.last_card_version_id == replacement_version


async def test_shared_item_id_order_does_not_control_curriculum(
    orchestrator, shared_inventory_repo
):
    rank_two = await _publish_lemma(shared_inventory_repo, rank=2, lemma="second")
    rank_one = await _publish_lemma(shared_inventory_repo, rank=1, lemma="first")
    assert rank_two[0] < rank_one[0]
    state = await orchestrator.start_session(TOPIC, Mode.YKI)
    await orchestrator.activate_next_scheduled_unit(state)
    assert state.current_decision.reservation.learning_item_id == rank_one[0]
