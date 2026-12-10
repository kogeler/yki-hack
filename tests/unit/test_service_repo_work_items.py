"""Tests for aggregate demand and stable-ID supply work repositories."""

from __future__ import annotations

import asyncio

import pytest

import yki.db.service_repo as service_repo_module
from yki.db.service_repo import (
    ServiceRepo,
    WorkAcquireDisposition,
    build_supply_card_custom_id,
    build_supply_request_fingerprint,
    parse_supply_card_custom_id,
)
from yki.db.types import FormSupplyDemandSpec


@pytest.fixture
async def repo(tmp_path):
    instance = ServiceRepo(tmp_path / "service.sqlite")
    yield instance
    await instance.close()


def _card_args(**changes):
    values = {
        "owner_run_id": None,
        "pair_id": 11,
        "pair_lemma_id": 22,
        "lexeme_id": 33,
        "lexeme_form_id": 44,
        "learning_item_id": 55,
        "lane": "demand",
        "pair_rank": 3,
        "content_policy_version": "content-v1",
        "projection_signature": "projection-abc",
        "attempt_no": 1,
    }
    values.update(changes)
    return values


async def _source(repo: ServiceRepo, **changes):
    values = {
        "pair_id": 11,
        "learning_item_id": 55,
        "requester_key": "rq:opaque-a",
        "request_generation": "generation-1",
        "source_key": "source-a",
        "urgency": 4,
        "lease_expires_at": "2026-08-30 00:00:00",
        "now": "2026-08-23 12:00:00",
    }
    values.update(changes)
    return await repo.upsert_form_supply_demand_source(**values)


@pytest.mark.asyncio
async def test_repeated_polling_is_boolean_idempotent_and_updates_urgency(repo):
    first = await _source(repo)
    second = await _source(repo, urgency=9, now="2026-08-23 12:01:00")
    assert first.id == second.id
    assert second.desired is True
    assert second.urgency == 9
    assert second.last_requested_at == "2026-08-23 12:01:00"
    sources = await repo.list_form_supply_demand_sources(second.id)
    assert len(sources) == 1
    assert sources[0].active is True


@pytest.mark.asyncio
async def test_concurrent_identical_demand_converges(tmp_path):
    path = tmp_path / "service.sqlite"
    first = ServiceRepo(path)
    second = ServiceRepo(path)
    try:
        rows = await asyncio.gather(_source(first), _source(second))
        assert rows[0].id == rows[1].id
        sources = await first.list_form_supply_demand_sources(rows[0].id)
        assert [source.source_key for source in sources] == ["source-a"]
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_source_key_cannot_be_retargeted_to_another_demand_identity(repo):
    original = await _source(repo)

    with pytest.raises(ValueError, match="another demand identity"):
        await _source(
            repo,
            pair_id=12,
            learning_item_id=56,
            requester_key="rq:opaque-b",
            request_generation="generation-2",
        )

    assert await repo.get_form_supply_demand(12, 56) is None
    sources = await repo.list_form_supply_demand_sources(original.id)
    assert [(source.requester_key, source.request_generation) for source in sources] == [
        ("rq:opaque-a", "generation-1")
    ]


@pytest.mark.asyncio
async def test_two_requester_sources_and_single_aggregate_demand(repo):
    demand = await _source(repo)
    same = await _source(
        repo,
        requester_key="rq:opaque-b",
        request_generation="generation-7",
        source_key="source-b",
        urgency=8,
    )
    assert same.id == demand.id
    assert same.urgency == 8
    assert len(await repo.list_form_supply_demand_sources(demand.id)) == 2

    assert await repo.withdraw_form_supply_demand_source("source-a", reconciliation_id="reset-a")
    still_desired = await repo.get_form_supply_demand(11, 55)
    assert still_desired is not None
    assert still_desired.desired is True
    assert still_desired.urgency == 8

    assert await repo.withdraw_form_supply_demand_source("source-b", reconciliation_id="reset-b")
    withdrawn = await repo.get_form_supply_demand(11, 55)
    assert withdrawn is not None
    assert withdrawn.desired is False
    assert withdrawn.status == "withdrawn"


@pytest.mark.asyncio
async def test_source_age_alone_never_expires_without_absence_reconciliation(repo):
    await _source(repo, lease_expires_at="2026-08-20 00:00:00")
    assert await repo.expire_reconciled_absent_demand_sources(now="2026-08-23 12:00:00") == 0
    assert (await repo.get_form_supply_demand(11, 55)).desired is True

    await repo.reconcile_requester_demands(
        requester_key="rq:opaque-a",
        request_generation="generation-1",
        desired=(),
        lease_expires_at="2026-08-30 00:00:00",
        reconciliation_id="global-scan-2",
        now="2026-08-23 12:00:00",
    )
    assert await repo.expire_reconciled_absent_demand_sources(now="2026-08-23 12:00:00") == 1
    assert (await repo.get_form_supply_demand(11, 55)).desired is False


@pytest.mark.asyncio
async def test_demand_deadlines_compare_mixed_iso_formats_by_instant(repo):
    demand = await _source(repo, lease_expires_at="2026-08-23 13:00:00")
    await repo.reconcile_requester_demands(
        requester_key="rq:opaque-a",
        request_generation="generation-1",
        desired=(),
        lease_expires_at="2026-08-30T00:00:00+00:00",
        reconciliation_id="global-scan-mixed-time",
        now="2026-08-23T11:00:00+00:00",
    )
    assert await repo.expire_reconciled_absent_demand_sources(now="2026-08-23T12:00:00+00:00") == 0

    current = await repo.get_form_supply_demand(11, 55)
    assert current is not None
    assert await repo.block_form_supply_demand(
        demand_id=demand.id,
        expected_version=current.state_version,
        reason="retry later",
        not_before="2026-08-23 13:00:00",
        now="2026-08-23T11:30:00+00:00",
    )
    assert await repo.list_dispatchable_form_demands(now="2026-08-23T12:00:00+00:00") == ()
    assert [
        row.id
        for row in await repo.list_dispatchable_form_demands(now="2026-08-23T13:00:00+00:00")
    ] == [demand.id]

    assert await repo.expire_reconciled_absent_demand_sources(now="2026-08-23T13:00:00+00:00") == 1


@pytest.mark.asyncio
async def test_demand_timestamp_inputs_reject_malformed_values(repo):
    with pytest.raises(ValueError, match="lease_expires_at"):
        await _source(repo, lease_expires_at="not-a-timestamp")


@pytest.mark.asyncio
async def test_reconciliation_renews_present_source_and_marks_only_absent(repo):
    await _source(repo)
    await _source(
        repo,
        pair_id=12,
        learning_item_id=56,
        source_key="source-b",
    )
    rows = await repo.reconcile_requester_demands(
        requester_key="rq:opaque-a",
        request_generation="generation-1",
        desired=(FormSupplyDemandSpec(11, 55, "source-a", urgency=7),),
        lease_expires_at="2026-09-01 00:00:00",
        reconciliation_id="global-scan-3",
        now="2026-08-23 13:00:00",
    )
    assert {row.id for row in rows} == {
        (await repo.get_form_supply_demand(11, 55)).id,
        (await repo.get_form_supply_demand(12, 56)).id,
    }
    present_sources = await repo.list_form_supply_demand_sources(
        (await repo.get_form_supply_demand(11, 55)).id
    )
    absent_sources = await repo.list_form_supply_demand_sources(
        (await repo.get_form_supply_demand(12, 56)).id
    )
    assert present_sources[0].absent_reconciliation_id is None
    assert present_sources[0].lease_expires_at == "2026-09-01 00:00:00"
    assert absent_sources[0].absent_reconciliation_id == "global-scan-3"
    assert absent_sources[0].active is True


@pytest.mark.asyncio
async def test_blocked_demand_uses_optimistic_version(repo):
    demand = await _source(repo)
    assert not await repo.block_form_supply_demand(
        demand_id=demand.id,
        expected_version=demand.state_version + 1,
        reason="retry later",
        not_before="2026-08-24 00:00:00",
    )
    assert await repo.block_form_supply_demand(
        demand_id=demand.id,
        expected_version=demand.state_version,
        reason="retry later",
        not_before="2026-08-24 00:00:00",
    )
    blocked = await repo.get_form_supply_demand(11, 55)
    assert blocked.status == "blocked"
    assert blocked.blocked_reason == "retry later"


@pytest.mark.asyncio
async def test_dispatcher_and_pair_lane_cas(repo):
    initial = await repo.get_supply_dispatch_state()
    assert (initial.cycle_sequence, initial.lane_cursor, initial.state_version) == (0, 0, 0)
    advanced = await repo.advance_supply_dispatch(expected_version=0)
    assert advanced is not None
    assert (advanced.cycle_sequence, advanced.lane_cursor, advanced.state_version) == (1, 1, 1)
    assert await repo.advance_supply_dispatch(expected_version=0) is None

    served = await repo.record_pair_lane_service(pair_id=11, lane="demand", dispatch_sequence=1)
    assert served is not None
    assert served.service_count == 1
    assert (
        await repo.record_pair_lane_service(
            pair_id=11,
            lane="demand",
            dispatch_sequence=2,
            expected_version=99,
        )
        is None
    )


@pytest.mark.asyncio
async def test_prerequisite_work_is_stable_signature_keyed_and_recoverable(repo):
    first = await repo.acquire_supply_prerequisite_work(
        owner_run_id=None,
        resource_kind="lexeme_metadata",
        lexeme_id=33,
        lexeme_form_id=None,
        catalog_content_signature="catalog-a",
        projection_signature="projection-a",
        policy_version="metadata-v1",
    )
    reused = await repo.acquire_supply_prerequisite_work(
        owner_run_id=None,
        resource_kind="lexeme_metadata",
        lexeme_id=33,
        lexeme_form_id=None,
        catalog_content_signature="catalog-a",
        projection_signature="projection-a",
        policy_version="metadata-v1",
    )
    changed = await repo.acquire_supply_prerequisite_work(
        owner_run_id=None,
        resource_kind="lexeme_metadata",
        lexeme_id=33,
        lexeme_form_id=None,
        catalog_content_signature="catalog-b",
        projection_signature="projection-a",
        policy_version="metadata-v1",
    )
    assert first.created is True
    assert reused.row.id == first.row.id
    assert reused.disposition == WorkAcquireDisposition.ABANDONED_ACTIVE.value
    assert changed.row.id != first.row.id
    assert first.row.id in {
        row.id
        for row in await repo.find_recoverable_supply_prerequisite_work("9999-01-01 00:00:00")
    }


@pytest.mark.asyncio
async def test_mixed_timestamp_formats_do_not_abandon_a_live_work_lease(repo, monkeypatch):
    monkeypatch.setattr(service_repo_module, "_utcnow", lambda: "2026-08-23T12:00:00+00:00")
    monkeypatch.setattr(
        service_repo_module, "_work_lease_expires_at", lambda: "2026-08-23 13:00:00"
    )
    first = await repo.acquire_supply_card_work(**_card_args(lease_owner="worker-a"))
    second = await repo.acquire_supply_card_work(**_card_args(lease_owner="worker-b"))

    assert second.row.id == first.row.id
    assert second.disposition == WorkAcquireDisposition.FOREIGN_ACTIVE.value
    assert not await repo.claim_supply_card_work_lease(
        first.row.id,
        expected_version=first.row.state_version,
        lease_owner="worker-b",
        now="2026-08-23T12:00:00+00:00",
    )
    assert first.row.id not in {
        row.id for row in await repo.find_recoverable_supply_card_work("2026-08-23T12:00:00+00:00")
    }


@pytest.mark.asyncio
async def test_prerequisite_cas_lease_and_terminal_idempotency(repo):
    acquired = await repo.acquire_supply_prerequisite_work(
        owner_run_id=None,
        resource_kind="form_realization",
        lexeme_id=33,
        lexeme_form_id=44,
        catalog_content_signature="catalog-a",
        projection_signature="projection-a",
        policy_version="realize-v1",
        lease_owner="worker-a",
    )
    work = acquired.row
    assert await repo.heartbeat_supply_prerequisite_lease(work.id, "worker-a")
    assert not await repo.heartbeat_supply_prerequisite_lease(work.id, "worker-b")
    assert not await repo.claim_supply_prerequisite_transition(
        work.id,
        expected_state="queued",
        expected_version=0,
        new_state="resolving_type",
        lease_owner="worker-b",
    )
    assert not await repo.claim_supply_prerequisite_transition(
        work.id,
        expected_state="queued",
        expected_version=99,
        new_state="resolving_type",
    )
    assert await repo.claim_supply_prerequisite_transition(
        work.id,
        expected_state="queued",
        expected_version=0,
        new_state="resolving_type",
        lease_owner="worker-a",
    )
    assert await repo.complete_supply_prerequisite_ready(
        work.id, expected_version=1, checkpoint_json='{"lexeme_type":"verb"}'
    )
    with pytest.raises(ValueError, match="another checkpoint"):
        await repo.complete_supply_prerequisite_ready(
            work.id, expected_version=1, checkpoint_json="ignored"
        )
    assert await repo.complete_supply_prerequisite_ready(
        work.id, expected_version=1, checkpoint_json='{"lexeme_type":"verb"}'
    )
    ready = await repo.get_supply_prerequisite_work(work.id)
    assert ready.state == "ready"
    assert ready.finished_at is not None
    assert ready.checkpoint_json == '{"lexeme_type":"verb"}'


@pytest.mark.asyncio
async def test_one_active_card_work_per_pair_item_policy_across_repositories(tmp_path):
    path = tmp_path / "service.sqlite"
    first = ServiceRepo(path)
    second = ServiceRepo(path)
    try:
        results = await asyncio.gather(
            first.acquire_supply_card_work(**_card_args()),
            second.acquire_supply_card_work(**_card_args()),
        )
        assert sum(result.created for result in results) == 1
        assert results[0].row.id == results[1].row.id
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_active_card_work_rejects_conflicting_stable_identity(repo):
    first = await repo.acquire_supply_card_work(**_card_args())
    assert first.row is not None
    with pytest.raises(ValueError, match="another stable identity"):
        await repo.acquire_supply_card_work(
            **_card_args(
                pair_lemma_id=999,
                lexeme_id=998,
                lexeme_form_id=997,
                pair_rank=4,
                projection_signature="projection-other",
            )
        )


@pytest.mark.asyncio
async def test_card_work_custom_id_and_fingerprint_use_stable_identity(repo):
    acquired = await repo.acquire_supply_card_work(**_card_args())
    row = acquired.row
    assert row is not None
    assert parse_supply_card_custom_id(row.custom_id) == (row.id, 1)
    assert row.custom_id == build_supply_card_custom_id(row.id, 1)
    expected = build_supply_request_fingerprint(
        pair_id=11,
        pair_lemma_id=22,
        lexeme_id=33,
        lexeme_form_id=44,
        learning_item_id=55,
        content_policy_version="content-v1",
        projection_signature="projection-abc",
        attempt_no=1,
    )
    assert row.request_fingerprint == expected
    assert len(expected) == 64
    assert "55" not in expected


@pytest.mark.asyncio
async def test_card_work_cas_recovery_lease_and_terminal_idempotency(repo):
    acquired = await repo.acquire_supply_card_work(**_card_args(lease_owner="worker-a"))
    work = acquired.row
    assert work is not None
    assert await repo.heartbeat_supply_card_work_lease(work.id, "worker-a")
    assert not await repo.heartbeat_supply_card_work_lease(work.id, "worker-b")
    assert not await repo.claim_supply_card_work_transition(
        work.id,
        expected_status="reserved",
        expected_version=0,
        new_status="unit_generating",
        lease_owner="worker-b",
    )
    assert not await repo.claim_supply_card_work_transition(
        work.id,
        expected_status="reserved",
        expected_version=9,
        new_status="unit_generating",
    )
    assert await repo.claim_supply_card_work_transition(
        work.id,
        expected_status="reserved",
        expected_version=0,
        new_status="unit_generating",
        lease_owner="worker-a",
    )
    updated = await repo.get_supply_card_work(work.id)
    assert updated.state_version == 1
    assert work.id not in {
        row.id for row in await repo.find_recoverable_supply_card_work("2000-01-01 00:00:00")
    }
    assert work.id in {
        row.id for row in await repo.find_recoverable_supply_card_work("9999-01-01 00:00:00")
    }

    for expected, new in [
        ("unit_generating", "unit_generated"),
        ("unit_generated", "unit_validating"),
        ("unit_validating", "accepted"),
        ("accepted", "finalizing"),
    ]:
        current = await repo.get_supply_card_work(work.id)
        assert await repo.claim_supply_card_work_transition(
            work.id,
            expected_status=expected,
            expected_version=current.state_version,
            new_status=new,
        )
    current = await repo.get_supply_card_work(work.id)
    assert await repo.complete_supply_card_work_saved(
        work.id, expected_version=current.state_version, saved_card_version_id=701
    )
    with pytest.raises(ValueError, match="another card version"):
        await repo.complete_supply_card_work_saved(
            work.id, expected_version=current.state_version, saved_card_version_id=999
        )
    assert await repo.complete_supply_card_work_saved(
        work.id, expected_version=current.state_version, saved_card_version_id=701
    )
    saved = await repo.get_supply_card_work(work.id)
    assert saved.status == "saved"
    assert saved.saved_card_version_id == 701
    assert saved.finished_at is not None


@pytest.mark.asyncio
async def test_ready_item_short_circuit_satisfies_stale_demand_without_work(repo):
    demand = await _source(repo)
    acquired = await repo.acquire_supply_card_work(**_card_args(ready_card_version_id=701))
    assert acquired.row is None
    assert acquired.disposition == WorkAcquireDisposition.REUSED_READY.value
    assert acquired.ready_card_version_id == 701
    satisfied = await repo.get_form_supply_demand(11, 55)
    assert satisfied.id == demand.id
    assert satisfied.status == "satisfied"
    assert satisfied.satisfied_card_version_id == 701


@pytest.mark.asyncio
async def test_failed_card_work_allows_new_attempt_and_is_terminal_idempotent(repo):
    first = await repo.acquire_supply_card_work(**_card_args())
    assert first.row is not None
    assert await repo.fail_supply_card_work(first.row.id, error_text="provider failed")
    assert await repo.fail_supply_card_work(first.row.id, error_text="ignored")
    failed = await repo.get_supply_card_work(first.row.id)
    assert failed.status == "failed"
    assert failed.error_text == "provider failed"
    second = await repo.acquire_supply_card_work(**_card_args(attempt_no=2))
    assert second.created is True
    assert second.row.id != first.row.id
    assert second.row.request_fingerprint != first.row.request_fingerprint
