"""Integration tests for raw trace separation and stable stage linkage."""

from __future__ import annotations

import json

from tests.supply_support import (
    FakeSupplyValidator,
    create_card_work,
    learning_unit,
    prepared_supply_target,
    supply_repos,
)
from yki.core.prefetch.supply_executor import GeneratedSupplyUnit, StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver
from yki.db.llm_trace_repo import LLMTraceRepo
from yki.llm.trace_sink import LLMTraceSink


async def test_raw_request_response_live_only_in_trace_store_and_stage_links_trace_id(tmp_path):
    repos = supply_repos(tmp_path)
    trace_repo = LLMTraceRepo(tmp_path / "trace.sqlite", tmp_path / "traces")
    sink = LLMTraceSink(trace_repo)
    target = await prepared_supply_target(repos.shared)
    acquired = await create_card_work(repos.store, target)

    async def generator(stable_target, work):
        unit = learning_unit(stable_target.lemma)
        unit.target_lemma = stable_target.lemma
        unit.target_form_fi = stable_target.target_form_fi
        unit.form_focus = stable_target.form_focus
        trace_id = await sink.record_online_call(
            provider="fake",
            model="fake-model",
            schema_name="LearningUnitOutput",
            transport_requested="online",
            transport_actual="online",
            system_prompt="raw-system-secret",
            user_prompt="raw-user-secret",
            provider_payload={"request": "raw-provider-secret"},
            response_payload={"response": "raw-response-secret"},
            parsed_output=unit.model_dump(mode="json"),
            workflow="shared_supply",
            run_kind="supply_round",
            run_id=work.owner_run_id,
            stage_key=f"supply_card:{work.id}:generate",
            attempt_no=work.attempt_no,
            custom_id=work.custom_id,
        )
        assert trace_id is not None
        return GeneratedSupplyUnit(unit=unit, trace_id=trace_id)

    executor = StableSequentialSupplyExecutor(
        store=repos.store,
        shared=repos.shared,
        generator=generator,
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
        call = await repos.store.get_stage_call(
            run_id=acquired.row.owner_run_id,
            stage_key=f"supply_card:{acquired.row.id}:generate",
            attempt_no=1,
        )
        assert call is not None and call.trace_id
        raw = await trace_repo.read_trace_file(call.trace_id)
        assert raw is not None
        assert raw["request"]["system_prompt"] == "raw-system-secret"
        assert raw["request"]["provider_payload"] == {"request": "raw-provider-secret"}
        assert raw["response"]["provider_payload"] == {"response": "raw-response-secret"}
        service_dump = json.dumps(await repos.store.list_supply_admin_state())
        assert "raw-system-secret" not in service_dump
        assert "raw-provider-secret" not in service_dump
    finally:
        await sink.close()
        await repos.close()


async def test_trace_id_is_idempotent_and_indexed_once(tmp_path):
    repo = LLMTraceRepo(tmp_path / "trace.sqlite", tmp_path / "traces")
    try:
        first = await repo.record_trace(
            trace_id="stable-trace-id",
            trace_payload={"request": {"value": 1}},
            workflow="shared_supply",
            call_kind="online_call",
            provider="fake",
        )
        second = await repo.record_trace(
            trace_id="stable-trace-id",
            trace_payload={"request": {"value": 2}},
            workflow="shared_supply",
            call_kind="online_call",
            provider="fake",
        )
        assert first == second == "stable-trace-id"
        assert len(await repo.list_traces()) == 1
    finally:
        await repo.close()
