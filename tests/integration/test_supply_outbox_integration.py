"""Integration tests for at-least-once cross-database demand forwarding."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from yki.core.learning_state import DecisionReservation, GenerationTrigger, OutboxEvent
from yki.core.models import Mode
from yki.core.prefetch.demand import DemandForwarder
from yki.core.prefetch.service import SharedSupplyService
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication
from tests.learning_support import make_card_content
from tests.shared_inventory_support import (
    form_metadata,
    lemma_type_resolution_json,
    lexeme_metadata,
)

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
async def central_repos(tmp_path):
    shared = SharedInventoryRepo(tmp_path / "shared.sqlite")
    service = ServiceRepo(tmp_path / "service.sqlite")
    yield shared, service
    await shared.close()
    await service.close()


def _reservation(
    *,
    key: str,
    pair_id: int,
    learning_item_id: int = 100,
    pair_lemma_id: int = 10,
) -> DecisionReservation:
    return DecisionReservation(
        reservation_key=key,
        decision_kind="new_lemma",
        reason_code="supply-test",
        pair_id=pair_id,
        pair_lemma_id=pair_lemma_id,
        learning_item_id=learning_item_id,
        card_version_id=1000 + learning_item_id,
        lexeme_id=20 + pair_lemma_id,
        lexeme_form_id=30 + learning_item_id,
        topic_id="topic.supply",
        mode=Mode.YKI,
        learning_rank=1,
        lemma="hei",
        slot_id="base",
        stage="core",
        is_anchor=True,
        is_novel=True,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
    )


async def _append_event(
    repo: UserRepo,
    *,
    event: OutboxEvent,
    key: str,
    pair_id: int,
    learning_item_id: int = 100,
):
    await repo.set_generation_quota_enabled(False)
    return await repo.reserve_decision(
        _reservation(
            key=key,
            pair_id=pair_id,
            learning_item_id=learning_item_id,
        ),
        outbox_events=(event,),
        at=NOW,
    )


async def _pair(shared: SharedInventoryRepo):
    return await shared.ensure_learning_pair(
        topic_id="topic.supply",
        mode=Mode.YKI,
        cefr_level="A1",
    )


async def _published_item(shared: SharedInventoryRepo) -> tuple[int, int]:
    pair = await _pair(shared)
    lexeme = await shared.upsert_lexeme(
        lemma="hei",
        lemma_type="invariant",
        source="test",
        **lexeme_metadata("invariant"),
    )
    form = await shared.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="base",
        surface_fi="hei",
        morph={"form": "base"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata("hei"),
    )
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
    )
    content = make_card_content(
        phrase_fi="Hei!",
        phrase_ru="Привет!",
        dialogue_fi="— Hei!\n— Hei!",
        dialogue_ru="— Привет!\n— Привет!",
        exercise_prompt="Sano hei",
        correct_answer="Hei",
    )
    published = await shared.publish_pair_lemma(
        pair_lemma_id=reserved.id,
        anchor_lexeme_form_id=form.id,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        forms=(
            PairFormPublication(
                lexeme_form_id=form.id,
                stage="core",
                stage_rank=1,
                priority_score=1.0,
                evidence_status="catalog_prior",
                evidence_confidence=0.0,
                is_anchor=True,
                projection_signature="projection-a1-yki",
                ranking_policy_version="form-rank-v1",
                evidence_fingerprint="none",
            ),
        ),
        anchor_content=content,
    )
    item_id = await shared.get_learning_item_id(
        pair_lemma_id=published.id,
        lexeme_form_id=form.id,
    )
    assert item_id is not None
    return pair.id, item_id


async def test_outbox_crash_before_central_apply_retries_without_partial_write(
    db_manager, central_repos, monkeypatch
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await _append_event(
        user,
        key="decision-before",
        pair_id=pair.id,
        event=OutboxEvent(
            event_key="hwm-before",
            event_kind="anchor_hwm",
            payload={"pair_id": pair.id, "rank": 9},
        ),
    )
    original = shared.advance_requested_high_watermark

    async def fail_before(*args, **kwargs):
        raise RuntimeError("central unavailable")

    monkeypatch.setattr(shared, "advance_requested_high_watermark", fail_before)
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    assert (await forwarder.forward_pending_outboxes(now=NOW)).failed == 1
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 0

    monkeypatch.setattr(shared, "advance_requested_high_watermark", original)
    result = await forwarder.forward_pending_outboxes(now=NOW + timedelta(minutes=2))
    assert result.delivered == 1
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 9


async def test_running_supply_periodically_forwards_lesson_outbox_without_manual_wake(
    db_manager,
    central_repos,
):
    shared, store = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(False)

    async def no_candidates(active, now):
        _ = (active, now)
        return ()

    class NoopRecovery:
        async def recover_once(self):
            return None

    supply = SharedSupplyService(
        store=store,
        shared_inventory=shared,
        db_manager=db_manager,
        candidate_executor=lambda candidate: None,
        recovery=NoopRecovery(),
        anchor_candidate_loader=no_candidates,
        poll_interval_sec=0.01,
        reconcile_interval_sec=0.01,
        worker_count=1,
        now=lambda: NOW,
    )
    try:
        await supply.start()
        await user.enqueue_outbox_events(
            (
                OutboxEvent(
                    event_key="lesson-created-after-start",
                    event_kind="anchor_hwm",
                    payload={"pair_id": pair.id, "rank": 9},
                ),
            ),
            at=NOW,
        )

        for _ in range(200):
            if (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 9:
                break
            await asyncio.sleep(0.01)

        assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 9
        assert await user.list_pending_outbox(now=NOW) == []
    finally:
        await supply.close()


async def test_outbox_crash_after_central_apply_replays_idempotently(db_manager, central_repos):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await _append_event(
        user,
        key="decision-after",
        pair_id=pair.id,
        event=OutboxEvent(
            event_key="hwm-after",
            event_kind="anchor_hwm",
            payload={"pair_id": pair.id, "rank": 7},
        ),
    )

    class SimulatedCrash(BaseException):
        pass

    def crash_after(_event_key: str):
        raise SimulatedCrash

    crashing = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
        after_central_apply=crash_after,
    )
    with pytest.raises(SimulatedCrash):
        await crashing.forward_pending_outboxes(now=NOW)
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 7
    assert len(await user.list_pending_outbox(now=NOW)) == 1

    replay = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    assert (await replay.forward_pending_outboxes(now=NOW)).delivered == 1
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 7
    assert await user.list_pending_outbox(now=NOW) == []


async def test_two_demand_sources_ready_short_circuit_and_one_source_cancel(
    db_manager, central_repos
):
    shared, service = central_repos
    pair_id, ready_item_id = await _published_item(shared)
    decisions = []
    for user_id in (111, 222):
        user = UserRepo(await db_manager.get_db(user_id))
        decisions.append(
            (
                user,
                await _append_event(
                    user,
                    key=f"decision-{user_id}",
                    pair_id=pair_id,
                    learning_item_id=ready_item_id,
                    event=OutboxEvent(
                        event_key=f"demand-{user_id}",
                        event_kind="form_demand",
                        payload={
                            "pair_id": pair_id,
                            "learning_item_id": ready_item_id,
                            "demand_generation": "eligible-1",
                            "urgency": user_id,
                        },
                    ),
                ),
            )
        )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 2
    demand = await service.get_form_supply_demand(pair_id, ready_item_id)
    assert demand is not None
    assert demand.status == "satisfied"
    sources = await service.list_form_supply_demand_sources(demand.id)
    assert len(sources) == 2
    assert await service.list_dispatchable_form_demands(now=NOW.isoformat()) == ()

    first_user, first_decision = decisions[0]
    await first_user.confirm_presentation(
        first_decision.decision_id,
        outbox_events=(
            OutboxEvent(
                event_key="cancel-111",
                event_kind="demand_cancel",
                payload={
                    "pair_id": pair_id,
                    "learning_item_id": ready_item_id,
                    "demand_generation": "eligible-1",
                },
            ),
        ),
        at=NOW,
    )
    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 1
    demand = await service.get_form_supply_demand(pair_id, ready_item_id)
    assert demand is not None and demand.desired is True
    assert (
        sum(source.active for source in await service.list_form_supply_demand_sources(demand.id))
        == 1
    )


async def test_user_withdrawal_is_immediate_and_preserves_other_requesters(central_repos):
    shared, service = central_repos
    pair = await _pair(shared)
    forwarder = DemandForwarder(
        db_manager=object(),  # type: ignore[arg-type]
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    first_requester = forwarder.requester_key(111)
    second_requester = forwarder.requester_key(222)
    for requester, source in (
        (first_requester, "reset-source-one"),
        (second_requester, "reset-source-two"),
    ):
        await service.upsert_form_supply_demand_source(
            pair_id=pair.id,
            learning_item_id=777,
            requester_key=requester,
            request_generation="generation-1",
            source_key=source,
            urgency=1,
            lease_expires_at=(NOW + timedelta(days=14)).isoformat(),
            now=NOW.isoformat(),
        )

    await forwarder.withdraw_user(111, now=NOW)

    demand = await service.get_form_supply_demand(pair.id, 777)
    assert demand is not None and demand.desired is True
    sources = await service.list_form_supply_demand_sources(demand.id)
    assert [(source.requester_key, source.active) for source in sources] == [
        (first_requester, False),
        (second_requester, True),
    ]

    await forwarder.withdraw_user(222, now=NOW)

    demand = await service.get_form_supply_demand(pair.id, 777)
    assert demand is not None and demand.desired is False


async def test_recurrent_demand_reopens_after_satisfied_card_is_quarantined(
    db_manager, central_repos
):
    shared, service = central_repos
    pair_id, item_id = await _published_item(shared)
    user = UserRepo(await db_manager.get_db(111))
    event = OutboxEvent(
        event_key=f"demand:{pair_id}:{item_id}:eligible-1",
        event_kind="form_demand",
        payload={
            "pair_id": pair_id,
            "learning_item_id": item_id,
            "demand_generation": "eligible-1",
            "urgency": 5,
        },
    )
    await _append_event(
        user,
        key="decision-recurrent-demand",
        pair_id=pair_id,
        learning_item_id=item_id,
        event=event,
    )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )

    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 1
    satisfied = await service.get_form_supply_demand(pair_id, item_id)
    assert satisfied is not None
    assert satisfied.status == "satisfied"
    assert satisfied.satisfied_card_version_id is not None

    assert await shared.quarantine_active_card(item_id) is True
    await user.enqueue_outbox_events((event,), at=NOW + timedelta(days=1))
    assert (await forwarder.forward_pending_outboxes(now=NOW + timedelta(days=1))).delivered == 1

    reopened = await service.get_form_supply_demand(pair_id, item_id)
    assert reopened is not None
    assert reopened.status == "pending"
    assert reopened.satisfied_card_version_id is None
    assert [item.id for item in await service.list_dispatchable_form_demands()] == [reopened.id]


async def test_full_reconciliation_revalidates_satisfied_card_after_quarantine(
    db_manager, central_repos
):
    shared, service = central_repos
    pair_id, item_id = await _published_item(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(False)
    decision = await user.reserve_decision(
        _reservation(
            key="reconcile-availability",
            pair_id=pair_id,
            learning_item_id=item_id,
        ),
        at=NOW,
    )
    await user.confirm_presentation(decision.decision_id, at=NOW)
    await user.apply_correct(
        decision.decision_id,
        application_id="reconcile-availability-success",
        quality=4,
        at=NOW,
    )
    snapshot = await user.load_scheduler_state(now=NOW)
    await user.set_pending_form(
        pair_lemma_id=snapshot.lemmas[0].pair_lemma_id,
        learning_item_id=item_id,
        eligible_at=NOW,
        eligible_novel_seq=1,
        expected_version=snapshot.lemmas[0].state_version,
    )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )

    await forwarder.reconcile_all_managed_users(now=NOW)
    satisfied = await service.get_form_supply_demand(pair_id, item_id)
    assert satisfied is not None and satisfied.status == "satisfied"

    assert await shared.quarantine_active_card(item_id) is True
    await forwarder.reconcile_all_managed_users(now=NOW + timedelta(days=1))
    reopened = await service.get_form_supply_demand(pair_id, item_id)
    assert reopened is not None
    assert reopened.status == "pending"
    assert reopened.satisfied_card_version_id is None


async def test_reconciliation_cannot_bypass_restricted_form_generation_admission(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(True)
    decision = await user.reserve_decision(
        _reservation(key="restricted-pending", pair_id=pair.id),
        at=NOW,
    )
    await user.confirm_presentation(decision.decision_id, at=NOW)
    await user.apply_correct(
        decision.decision_id,
        application_id="restricted-pending-success",
        quality=4,
        at=NOW,
    )
    snapshot = await user.load_scheduler_state(now=NOW)
    await user.set_pending_form(
        pair_lemma_id=snapshot.lemmas[0].pair_lemma_id,
        learning_item_id=777,
        eligible_at=NOW,
        eligible_novel_seq=1,
        expected_version=snapshot.lemmas[0].state_version,
    )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )

    before_admission = await forwarder.reconcile_all_managed_users(now=NOW)
    assert before_admission.active_pairs == 0
    assert await shared.list_active_learning_pair_ids() == ()
    assert await service.get_form_supply_demand(pair.id, 777) is None

    session_id = await user.start_session("topic.supply", Mode.YKI, at=NOW)
    event = OutboxEvent(
        event_key=f"form-demand:{pair.id}:777:scheduler",
        event_kind="form_demand",
        payload={
            "pair_id": pair.id,
            "learning_item_id": 777,
            "demand_generation": "scheduler",
        },
    )
    trigger = GenerationTrigger(
        trigger_key=f"generation-trigger:{session_id}:{event.event_key}",
        session_id=session_id,
        pair_id=pair.id,
        topic_id="topic.supply",
        mode=Mode.YKI,
        demand_kind="form_item",
        learning_item_id=777,
    )
    admission = await user.admit_generation_triggers(
        ((trigger, event),),
        limit=5,
        window=timedelta(hours=24),
        at=NOW,
    )
    assert admission.admitted_trigger_keys == (trigger.trigger_key,)
    assert await user.can_forward_generation_outbox(event) is False
    assert (
        await user.can_forward_generation_outbox(
            OutboxEvent(
                event_key=f"{event.event_key}:admission:{session_id}",
                event_kind=event.event_kind,
                payload=event.payload,
            )
        )
        is True
    )

    after_admission = await forwarder.reconcile_all_managed_users(now=NOW)
    assert after_admission.active_pairs == 1
    assert await shared.list_active_learning_pair_ids() == (pair.id,)
    demand = await service.get_form_supply_demand(pair.id, 777)
    assert demand is not None and demand.desired is True


async def test_restricted_forwarding_discards_preclassification_generation_outbox(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_generation_quota_enabled(False)
    await user.enqueue_outbox_events(
        (
            OutboxEvent(
                event_key=f"anchor-hwm:{pair.id}:9",
                event_kind="anchor_hwm",
                payload={"pair_id": pair.id, "rank": 9},
            ),
            OutboxEvent(
                event_key=f"form-demand:{pair.id}:777:scheduler",
                event_kind="form_demand",
                payload={
                    "pair_id": pair.id,
                    "learning_item_id": 777,
                    "demand_generation": "scheduler",
                },
            ),
        ),
        at=NOW,
    )
    await user.set_generation_quota_enabled(True)
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )

    discarded = await forwarder.forward_pending_outboxes(now=NOW)

    assert (discarded.delivered, discarded.failed) == (2, 0)
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 0
    assert await service.get_form_supply_demand(pair.id, 777) is None
    assert await user.list_pending_outbox(now=NOW) == []

    session_id = await user.start_session("topic.supply", Mode.YKI, at=NOW)
    await user.ensure_pair_state(
        pair_id=pair.id,
        topic_id="topic.supply",
        mode=Mode.YKI,
        policy_version="scheduler-v1",
        at=NOW,
    )
    admitted_event = OutboxEvent(
        event_key=f"anchor-demand:{pair.id}:1",
        event_kind="anchor_hwm",
        payload={"pair_id": pair.id, "rank": 1},
    )
    admitted_trigger = GenerationTrigger(
        trigger_key=f"generation-trigger:{session_id}:{admitted_event.event_key}",
        session_id=session_id,
        pair_id=pair.id,
        topic_id="topic.supply",
        mode=Mode.YKI,
        demand_kind="anchor_rank",
        learning_rank=1,
    )
    admission = await user.admit_generation_triggers(
        ((admitted_trigger, admitted_event),),
        limit=5,
        window=timedelta(hours=24),
        at=NOW,
    )
    assert admission.admitted_trigger_keys == (admitted_trigger.trigger_key,)
    assert await user.can_forward_generation_outbox(admitted_event) is False
    scoped_event = OutboxEvent(
        event_key=f"{admitted_event.event_key}:admission:{session_id}",
        event_kind=admitted_event.event_kind,
        payload=admitted_event.payload,
    )
    assert await user.can_forward_generation_outbox(scoped_event) is True

    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 1
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 1


async def test_trusted_to_restricted_withdraws_stale_scheduler_source_without_pair_grace(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    former_trusted = UserRepo(await db_manager.get_db(111))
    await former_trusted.set_mode(Mode.YKI)
    await former_trusted.set_topics(["topic.supply"])
    await former_trusted.set_generation_quota_enabled(False)
    await former_trusted.enqueue_outbox_events(
        (
            OutboxEvent(
                event_key=f"form-demand:{pair.id}:777:scheduler",
                event_kind="form_demand",
                payload={
                    "pair_id": pair.id,
                    "learning_item_id": 777,
                    "demand_generation": "scheduler",
                },
            ),
        ),
        at=NOW,
    )
    other_trusted = UserRepo(await db_manager.get_db(222))
    await other_trusted.set_mode(Mode.YKI)
    await other_trusted.set_topics(["topic.supply"])
    await other_trusted.set_generation_quota_enabled(False)
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 1
    await forwarder.reconcile_all_managed_users(now=NOW)
    before = await service.get_form_supply_demand(pair.id, 777)
    assert before is not None and before.desired is True

    await former_trusted.set_generation_quota_enabled(True)
    result = await forwarder.reconcile_all_managed_users(now=NOW + timedelta(minutes=1))

    assert result.active_pairs == 1
    assert await shared.list_active_learning_pair_ids() == (pair.id,)
    after = await service.get_form_supply_demand(pair.id, 777)
    assert after is not None and after.desired is False
    assert (
        await service.list_dispatchable_form_demands(now=(NOW + timedelta(minutes=1)).isoformat())
        == ()
    )
    sources = await service.list_form_supply_demand_sources(after.id)
    assert all(not source.active for source in sources)


async def test_denied_user_generation_is_discarded_and_existing_sources_are_withdrawn(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(False)
    await user.enqueue_outbox_events(
        (
            OutboxEvent(
                event_key="trusted-form-source",
                event_kind="form_demand",
                payload={
                    "pair_id": pair.id,
                    "learning_item_id": 777,
                    "demand_generation": "trusted",
                },
            ),
        ),
        at=NOW,
    )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 1
    await forwarder.reconcile_all_managed_users(now=NOW)
    demand = await service.get_form_supply_demand(pair.id, 777)
    assert demand is not None and demand.desired is True
    assert await shared.list_active_learning_pair_ids() == (pair.id,)

    await user.set_telegram_access_flags(
        access_allowed=False,
        generation_quota_enabled=True,
    )
    await user.enqueue_outbox_events(
        (
            OutboxEvent(
                event_key=f"anchor-demand:{pair.id}:9",
                event_kind="anchor_hwm",
                payload={"pair_id": pair.id, "rank": 9},
            ),
        ),
        at=NOW + timedelta(minutes=1),
    )

    discarded = await forwarder.forward_pending_outboxes(now=NOW + timedelta(minutes=1))
    reconciled = await forwarder.reconcile_all_managed_users(now=NOW + timedelta(minutes=1))

    assert (discarded.delivered, discarded.failed) == (1, 0)
    assert reconciled.active_pairs == 0
    assert (await shared.get_pair_supply_state(pair.id)).requested_lemma_high_watermark == 0
    assert await shared.list_active_learning_pair_ids() == ()
    refreshed = await service.get_form_supply_demand(pair.id, 777)
    assert refreshed is not None and refreshed.desired is False
    sources = await service.list_form_supply_demand_sources(refreshed.id)
    assert all(not source.active for source in sources)


async def test_restricted_repair_dispatches_without_enabling_proactive_pair_supply(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(True)
    await user.reserve_decision(
        _reservation(
            key="restricted-owned-repair",
            pair_id=pair.id,
            learning_item_id=777,
        ),
        at=NOW,
    )
    await user.enqueue_outbox_events(
        (
            OutboxEvent(
                event_key=f"form-demand:{pair.id}:777:repair",
                event_kind="form_demand",
                payload={
                    "pair_id": pair.id,
                    "learning_item_id": 777,
                    "demand_generation": "repair",
                },
            ),
            # A stale ordinary source must remain blocked while the pair is
            # inactive; only the explicitly exempt repair may pass.
            OutboxEvent(
                event_key=f"form-demand:{pair.id}:778:scheduler",
                event_kind="form_demand",
                payload={
                    "pair_id": pair.id,
                    "learning_item_id": 778,
                    "demand_generation": "scheduler",
                },
            ),
        ),
        at=NOW,
    )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )

    assert (await forwarder.forward_pending_outboxes(now=NOW)).delivered == 2
    reconciled = await forwarder.reconcile_all_managed_users(now=NOW)
    assert reconciled.active_pairs == 0
    assert await shared.list_active_learning_pair_ids() == ()

    rows = await service.list_dispatchable_form_demands(now=NOW.isoformat())
    by_item = {row.learning_item_id: row for row in rows}
    assert by_item[777].repair_requested is True
    assert 778 not in by_item
    assert await service.get_form_supply_demand(pair.id, 778) is None
    stored_repair = await service.get_form_supply_demand(pair.id, 777)
    assert stored_repair is not None and stored_repair.repair_requested is True
    repair_sources = await service.list_form_supply_demand_sources(by_item[777].id)
    assert len(repair_sources) == 1
    assert repair_sources[0].source_key.startswith("repair-src:")
    assert "111" not in repair_sources[0].source_key

    class NoopRecovery:
        async def recover_once(self):
            return None

    async def no_candidates(active, now):
        _ = (active, now)
        return ()

    supply = SharedSupplyService(
        store=service,
        shared_inventory=shared,
        db_manager=db_manager,
        candidate_executor=lambda candidate: None,
        recovery=NoopRecovery(),
        anchor_candidate_loader=no_candidates,
        metadata_candidate_loader=no_candidates,
        worker_count=1,
        now=lambda: NOW,
    )

    batch = await supply.dispatch_once()

    assert batch.lane == "demand"
    assert [candidate.learning_item_id for candidate in batch.candidates] == [777]


async def test_full_disk_reconciliation_renews_dormant_user_and_marks_deleted_absent(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(False)
    decision = await user.reserve_decision(
        _reservation(key="seed-user-state", pair_id=pair.id),
        at=NOW,
    )
    await user.confirm_presentation(decision.decision_id, at=NOW)
    await user.apply_correct(
        decision.decision_id,
        application_id="seed-success",
        quality=4,
        at=NOW,
    )
    snapshot = await user.load_scheduler_state(now=NOW)
    await user.set_pending_form(
        pair_lemma_id=snapshot.lemmas[0].pair_lemma_id,
        learning_item_id=777,
        eligible_at=NOW,
        eligible_novel_seq=1,
        expected_version=snapshot.lemmas[0].state_version,
    )
    await db_manager.close_user(111)

    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )
    result = await forwarder.reconcile_all_managed_users(now=NOW)
    assert (result.reconciled_users, result.active_pairs) == (1, 1)
    assert await shared.list_active_learning_pair_ids() == (pair.id,)
    demand = await service.get_form_supply_demand(pair.id, 777)
    assert demand is not None and demand.desired is True
    sources = await service.list_form_supply_demand_sources(demand.id)
    assert len(sources) == 1 and sources[0].absent_reconciliation_id is None

    await db_manager.delete_user(111)
    result = await forwarder.reconcile_all_managed_users(now=NOW + timedelta(days=1))
    assert (result.reconciled_users, result.active_pairs) == (0, 0)
    sources = await service.list_form_supply_demand_sources(demand.id)
    assert sources[0].active is True
    assert sources[0].absent_reconciliation_id is not None
    await forwarder.reconcile_all_managed_users(now=NOW + timedelta(days=15))
    assert (await service.get_form_supply_demand(pair.id, 777)).desired is False


async def test_full_reconciliation_deactivates_deselected_historical_pair_and_demand(
    db_manager, central_repos
):
    shared, service = central_repos
    pair = await _pair(shared)
    user = UserRepo(await db_manager.get_db(111))
    await user.set_mode(Mode.YKI)
    await user.set_topics(["topic.supply"])
    await user.set_generation_quota_enabled(False)
    decision = await user.reserve_decision(
        _reservation(key="seed-deselected-pair", pair_id=pair.id),
        at=NOW,
    )
    await user.confirm_presentation(decision.decision_id, at=NOW)
    await user.apply_correct(
        decision.decision_id,
        application_id="seed-deselected-success",
        quality=4,
        at=NOW,
    )
    snapshot = await user.load_scheduler_state(now=NOW)
    await user.set_pending_form(
        pair_lemma_id=snapshot.lemmas[0].pair_lemma_id,
        learning_item_id=777,
        eligible_at=NOW,
        eligible_novel_seq=1,
        expected_version=snapshot.lemmas[0].state_version,
    )
    forwarder = DemandForwarder(
        db_manager=db_manager,
        shared_repo=shared,
        service_repo=service,
        requester_namespace="test",
    )

    active = await forwarder.reconcile_all_managed_users(now=NOW)
    assert (active.active_pairs, await shared.list_active_learning_pair_ids()) == (
        1,
        (pair.id,),
    )
    demand = await service.get_form_supply_demand(pair.id, 777)
    assert demand is not None and demand.desired is True

    await user.set_topics([])
    inactive = await forwarder.reconcile_all_managed_users(now=NOW + timedelta(days=1))

    assert (inactive.active_pairs, await shared.list_active_learning_pair_ids()) == (0, ())
    sources = await service.list_form_supply_demand_sources(demand.id)
    assert len(sources) == 1
    assert sources[0].absent_reconciliation_id is not None
