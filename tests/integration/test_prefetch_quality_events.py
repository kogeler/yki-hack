"""Integration tests for stable validation events and finalization guards."""

from __future__ import annotations

import json

from tests.supply_support import (
    FakeSupplyGenerator,
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver


async def test_accepted_supply_records_stage_transitions_quality_and_trace_link(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "saved"
        calls = await repos.store.find_stage_calls_for_run(acquired.row.owner_run_id)
        assert [call.stage_key.rsplit(":", 1)[-1] for call in calls] == ["generate", "validate"]
        generate = next(call for call in calls if call.stage_key.endswith(":generate"))
        assert generate.trace_id == f"trace-{acquired.row.id}"
        assert "provider_payload" not in generate.checkpoint_json
        events = await repos.store.get_run_flow_events(acquired.row.owner_run_id)
        assert "quality_accepted" in {event.event_kind for event in events}
        assert any(event.trace_id == generate.trace_id for event in events)
    finally:
        await repos.close()


async def test_quality_rejection_records_issues_and_never_creates_version(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=FakeSupplyGenerator(),
        validator=FakeSupplyValidator(issues=["dialogue misses target"]),
        provider="fake",
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "quality_rejected"
        assert await repos.shared.get_active_card_version_id(target.learning_item_id) is None
        events = await repos.store.get_run_flow_events(
            acquired.row.owner_run_id,
            event_kind="quality_structural_reject",
        )
        assert json.loads(events[0].issues_json) == ["dialogue misses target"]
    finally:
        await repos.close()


async def test_finalize_rejects_target_surface_drift_even_after_validator_accepts(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    generator = FakeSupplyGenerator()

    async def drifted(target, work):
        generated = await generator(target, work)
        generated.unit.target_form_fi = "wrong"
        return generated

    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=drifted,
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "save_failed"
        assert "immutable supply target mismatch" in result.error_text
        assert await repos.shared.get_active_card_version_id(target.learning_item_id) is None
    finally:
        await repos.close()


async def test_finalize_rejects_case_only_target_identity_drift(tmp_path):
    repos = supply_repos(tmp_path)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)
    generator = FakeSupplyGenerator()

    async def drifted(target, work):
        generated = await generator(target, work)
        generated.unit.target_form_fi = generated.unit.target_form_fi.upper()
        return generated

    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=drifted,
        validator=FakeSupplyValidator(),
        provider="fake",
    )
    try:
        result = await SupplyCardWorkDriver(repos.store).drive(
            acquired.row.id,
            lease_owner="worker:test",
            executor=executor,
            ownership_granted=True,
        )
        assert result.status == "save_failed"
        assert "target_form_fi" in result.error_text
        assert await repos.shared.get_active_card_version_id(target.learning_item_id) is None
    finally:
        await repos.close()
