"""Offline integration coverage for the production stable-supply adapter."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from yki.adapters.fake import FakeKorpClient, FakeLLMClient
from yki.core.lemma_form_catalog import LemmaFormCatalog
from yki.core.models import Mode
from yki.core.prefetch.frontier import finite_anchor_target, plan_anchor_supply
from yki.core.prefetch.runtime import (
    TOPIC_EXISTING_LEMMA_PROMPT_LIMIT,
    RuntimeSupplyAdapter,
    RuntimeSupplyContentGenerator,
    RuntimeSupplyTuning,
    RuntimeSupplyValidator,
)
from yki.core.prefetch.supply_planner import SupplyWorkCandidate, anchor_candidate
from yki.core.prefetch.supply_work import SupplyWorkRetryLater
from yki.core.themes import ThemeCatalog
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.llm.client import LLM_TRANSPORT_ONLINE
from yki.llm.prompt_spec import LEMMA_TYPE_RESOLUTION, get_prompt_spec
from yki.llm.schemas import (
    LemmaFormsOutput,
    LemmaSlotResult,
    LemmaTypeOutput,
    LexicalRegister,
    TopicSeedsOutput,
    UnitValidationIssue,
    UnitValidationOutput,
)
from yki.llm.thread_scope import LLMThreadScope
from tests.llm_support import make_lemma_type_output, make_lexical_candidate
from tests.shared_inventory_support import lemma_type_resolution_json, lexeme_metadata
from tests.supply_support import (
    FakeSupplyValidator,
    create_card_work,
    prepared_supply_target,
)


def _tuning() -> RuntimeSupplyTuning:
    return RuntimeSupplyTuning(
        provider="codex",
        effort="low",
        topic_seeds_effort="low",
        unit_max_tokens=4096,
        topic_seeds_max_tokens=4096,
        lemma_type_max_tokens=2048,
        lemma_forms_max_tokens=4096,
    )


async def test_checkpoint_reuse_requires_complete_prompt_identity(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=ThemeCatalog.load(),
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    run_id = await store.create_supply_run(
        run_kind="supply_round",
        pair_id=1,
        lane="anchor",
        stage="prepare",
        status="running",
    )
    prompt_spec = get_prompt_spec(LEMMA_TYPE_RESOLUTION)
    await store.create_stage_call(
        run_id=run_id,
        stage_key="anchor:1:lemma_type",
        attempt_no=1,
        provider="codex",
        requested_transport="online",
        actual_transport="online",
        schema_name=LemmaTypeOutput.__name__,
        prompt_task_id=prompt_spec.task_id,
        prompt_version=prompt_spec.semantic_version,
        prompt_fingerprint=prompt_spec.fingerprint,
        schema_hash="f" * 64,
        status="succeeded",
        checkpoint_json=RuntimeSupplyAdapter._canonical_model_json(
            make_lemma_type_output("noun_countable", lemma="kauppa")
        ),
    )
    try:
        with pytest.raises(RuntimeError, match="stale prompt checkpoint"):
            await adapter._checkpointed_generate(
                run_id=run_id,
                stage_key="anchor:1:lemma_type",
                system_prompt="system",
                user_prompt="{}",
                schema=LemmaTypeOutput,
                max_tokens=2048,
                effort="low",
                thread_scope=LLMThreadScope.shared_content(
                    topic_id="shopping.grocery_store",
                    cefr_level="A1",
                    mode="yki",
                ),
                prompt_spec=prompt_spec,
            )
        assert llm.call_log == []
    finally:
        await store.close()
        await shared.close()


async def test_metadata_checkpoint_replay_is_provider_neutral_but_retry_is_not(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=ThemeCatalog.load(),
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    prompt_spec = get_prompt_spec(LEMMA_TYPE_RESOLUTION)
    checkpoint = make_lemma_type_output("noun_countable", lemma="kauppa")
    try:
        running_run_id = await store.create_supply_run(
            run_kind="supply_round",
            pair_id=1,
            lane="anchor",
            stage="prepare",
            status="running",
        )
        await store.create_stage_call(
            run_id=running_run_id,
            stage_key="anchor:1:lemma_type",
            attempt_no=1,
            provider="openai",
            requested_transport="online",
            actual_transport="online",
            schema_name=LemmaTypeOutput.__name__,
            prompt_task_id=prompt_spec.task_id,
            prompt_version=prompt_spec.semantic_version,
            prompt_fingerprint=prompt_spec.fingerprint,
            schema_hash=prompt_spec.schema_hash,
            status="running",
        )
        with pytest.raises(RuntimeError, match="stale execution identity"):
            await adapter._checkpointed_generate(
                run_id=running_run_id,
                stage_key="anchor:1:lemma_type",
                system_prompt="unused",
                user_prompt="{}",
                schema=LemmaTypeOutput,
                max_tokens=2048,
                effort="low",
                thread_scope=LLMThreadScope.shared_content(
                    topic_id="shopping.grocery_store",
                    cefr_level="A1",
                    mode="yki",
                ),
                prompt_spec=prompt_spec,
            )

        succeeded_run_id = await store.create_supply_run(
            run_kind="supply_round",
            pair_id=2,
            lane="anchor",
            stage="prepare",
            status="running",
        )
        await store.create_stage_call(
            run_id=succeeded_run_id,
            stage_key="anchor:2:lemma_type",
            attempt_no=1,
            provider="openai",
            requested_transport="online",
            actual_transport="online",
            schema_name=LemmaTypeOutput.__name__,
            prompt_task_id=prompt_spec.task_id,
            prompt_version=prompt_spec.semantic_version,
            prompt_fingerprint=prompt_spec.fingerprint,
            schema_hash=prompt_spec.schema_hash,
            status="succeeded",
            checkpoint_json=RuntimeSupplyAdapter._canonical_model_json(checkpoint),
        )
        replayed = await adapter._checkpointed_generate(
            run_id=succeeded_run_id,
            stage_key="anchor:2:lemma_type",
            system_prompt="unused",
            user_prompt="{}",
            schema=LemmaTypeOutput,
            max_tokens=2048,
            effort="low",
            thread_scope=LLMThreadScope.shared_content(
                topic_id="shopping.grocery_store",
                cefr_level="A1",
                mode="yki",
            ),
            prompt_spec=prompt_spec,
        )
        assert replayed == checkpoint
        assert llm.call_log == []
    finally:
        await store.close()
        await shared.close()


class _BlockingMetadataLLM(FakeLLMClient):
    def __init__(self) -> None:
        super().__init__()
        self.metadata_started = asyncio.Event()
        self.release_metadata = asyncio.Event()
        self.metadata_start_count = 0

    async def generate(self, system_prompt, user_prompt, schema, **kwargs):
        if schema.__name__ == "LemmaTypeOutput":
            self.metadata_start_count += 1
            self.metadata_started.set()
            await self.release_metadata.wait()
        return await super().generate(system_prompt, user_prompt, schema, **kwargs)


class _ValidationVerdictLLM(FakeLLMClient):
    def __init__(self, verdict: UnitValidationOutput) -> None:
        super().__init__()
        self._verdict = verdict

    async def generate(self, system_prompt, user_prompt, schema, **kwargs):
        parsed, response_id = await super().generate(
            system_prompt,
            user_prompt,
            schema,
            **kwargs,
        )
        if schema is UnitValidationOutput:
            return self._verdict, response_id
        return parsed, response_id


class _FailingMetadataLLM(FakeLLMClient):
    async def generate(self, system_prompt, user_prompt, schema, **kwargs):
        if schema.__name__ == "LemmaTypeOutput":
            raise RuntimeError("provider timed out")
        return await super().generate(system_prompt, user_prompt, schema, **kwargs)


class _ResolvedRegisterLLM(FakeLLMClient):
    def __init__(self, lexical_register: LexicalRegister) -> None:
        super().__init__()
        self._lexical_register = lexical_register

    async def generate(self, system_prompt, user_prompt, schema, **kwargs):
        parsed, response_id = await super().generate(
            system_prompt,
            user_prompt,
            schema,
            **kwargs,
        )
        if schema is LemmaTypeOutput:
            parsed = parsed.model_copy(update={"lexical_register": self._lexical_register})
        return parsed, response_id


class _FailingFormsLLM(FakeLLMClient):
    async def generate(self, system_prompt, user_prompt, schema, **kwargs):
        if schema is LemmaFormsOutput:
            raise RuntimeError("form provider timed out")
        return await super().generate(system_prompt, user_prompt, schema, **kwargs)


class _NonApplicableAnchorLLM(FakeLLMClient):
    async def generate(self, system_prompt, user_prompt, schema, **kwargs):
        parsed, response_id = await super().generate(
            system_prompt,
            user_prompt,
            schema,
            **kwargs,
        )
        if schema is not LemmaFormsOutput:
            return parsed, response_id
        slot_results = list(parsed.slot_results)
        anchor = slot_results[0]
        slot_results[0] = LemmaSlotResult(
            slot_id=anchor.slot_id,
            applicability="not_applicable",
            applicability_evidence="Deterministic terminal non-applicability.",
            variants=[],
        )
        return parsed.model_copy(update={"slot_results": slot_results}), response_id


async def _next_anchor_candidate(
    shared: SharedInventoryRepo,
    pair_id: int,
    *,
    now: datetime | None = None,
) -> SupplyWorkCandidate:
    now = now or datetime.now(timezone.utc)
    state = await shared.get_pair_supply_state(pair_id)
    target = finite_anchor_target(state.requested_lemma_high_watermark)
    plan = plan_anchor_supply(
        supply_state=state,
        ranks=await shared.list_pair_anchor_ranks(pair_id, through_rank=target),
        now=now,
    )
    candidate = anchor_candidate(
        plan,
        active_pair_ids=frozenset({pair_id}),
        requested_at=now,
    )
    assert candidate is not None
    return candidate


def test_topic_seed_output_must_match_requested_cardinality():
    output = TopicSeedsOutput(candidates=[make_lexical_candidate("kauppa")])

    with pytest.raises(ValueError, match="requested target_count"):
        RuntimeSupplyAdapter._validate_topic_seed_count(output, target_count=2)


def test_provider_candidate_with_unknown_register_fails_local_boundary():
    candidate = make_lexical_candidate("kauppa").model_copy(
        update={"lexical_register": LexicalRegister.UNKNOWN}
    )

    assert RuntimeSupplyAdapter._safe_provider_candidates([candidate], mode=Mode.REAL_LIFE) == []


@pytest.mark.parametrize(
    ("resolved_register", "error_pattern"),
    [
        (LexicalRegister.UNKNOWN, "not publishable"),
        (LexicalRegister.REGIONAL, "not publishable"),
        (LexicalRegister.GENERAL_SPOKEN, "incompatible with yki"),
        (LexicalRegister.INFORMAL, "incompatible with yki"),
    ],
)
async def test_final_resolved_register_fails_closed_before_publication(
    tmp_path,
    resolved_register,
    error_pattern,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=_ResolvedRegisterLLM(resolved_register),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    try:
        with pytest.raises(ValueError, match=error_pattern):
            await adapter(await _next_anchor_candidate(shared, pair.id))

        assert await shared.get_pair_lemma_by_rank(pair_id=pair.id, learning_rank=1) is None
    finally:
        await store.close()
        await shared.close()


async def test_runtime_anchor_then_demand_uses_durable_production_path(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    korp = FakeKorpClient()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=korp,
        tuning=_tuning(),
    )
    try:
        anchor = await adapter(
            SupplyWorkCandidate(
                candidate_key=f"anchor:{pair.id}:1:reserve",
                lane="anchor",
                pair_id=pair.id,
                urgency=6,
                requested_at=datetime.now(timezone.utc),
                learning_rank=1,
                action="reserve",
            )
        )
        assert anchor is not None and anchor.saved
        assert (await shared.get_pair_supply_state(pair.id)).ready_anchor_frontier == 1

        rows = await shared.list_inventory_admin_rows()
        planned = next(
            row
            for row in rows
            if row["pair_id"] == pair.id
            and row["learning_rank"] == 1
            and not row["is_anchor"]
            and row["availability_state"] == "planned"
        )
        demand = await adapter(
            SupplyWorkCandidate(
                candidate_key=f"demand:{planned['learning_item_id']}",
                lane="demand",
                pair_id=pair.id,
                urgency=10,
                requested_at=datetime.now(timezone.utc),
                learning_item_id=int(planned["learning_item_id"]),
                action="generate_card_content",
            )
        )
        assert demand is not None and demand.saved
        assert int(planned["learning_item_id"]) in await shared.hydrate_items(
            [int(planned["learning_item_id"])]
        )

        schemas = [entry["schema"] for entry in llm.call_log]
        assert schemas[:5] == [
            "LemmaTypeOutput",
            "LemmaFormsOutput",
            "LemmaFormsOutput",
            "LearningUnitOutput",
            "UnitValidationOutput",
        ]
        assert schemas[-2:] == ["LearningUnitOutput", "UnitValidationOutput"]
        unit_prompts = [
            json.loads(entry["user_prompt"])
            for entry in llm.call_log
            if entry["schema"] == "LearningUnitOutput"
        ]
        assert unit_prompts
        assert all(prompt["lexical_register"] == "standard" for prompt in unit_prompts)
        assert all(entry["transport"] == LLM_TRANSPORT_ONLINE for entry in llm.call_log)
        assert any(call["method"] == "lemma_surface_distribution" for call in korp.call_log)

        runs = await store.list_supply_runs()
        assert [run.status for run in runs] == ["completed", "completed"]
        stage_calls = []
        for run in runs:
            stage_calls.extend(await store.find_stage_calls_for_run(run.id))
        assert stage_calls
        assert all(call.trace_id == "" for call in stage_calls)
        metadata_calls = [call for call in stage_calls if call.stage_key.endswith(":lemma_type")]
        assert metadata_calls
        assert all(call.status == "succeeded" for call in metadata_calls)
        assert all(call.finished_at is not None for call in metadata_calls)
    finally:
        await store.close()
        await shared.close()


async def test_real_life_local_spoken_seed_resolves_register_before_publication(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.market_and_sales")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.REAL_LIFE,
        cefr_level=topic.cefr,
    )
    for rank, lemma in enumerate(("tori", "kirpputori", "tarjous"), start=1):
        lexeme = await shared.upsert_lexeme(
            lemma=lemma,
            lemma_type="invariant",
            source="test",
            lexical_register="standard",
            **lexeme_metadata("invariant"),
        )
        await shared.reserve_pair_rank(
            pair_id=pair.id,
            learning_rank=rank,
            lexeme_id=lexeme.id,
            lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
        )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    try:
        result = await adapter(
            SupplyWorkCandidate(
                candidate_key=f"anchor:{pair.id}:4:reserve",
                lane="anchor",
                pair_id=pair.id,
                urgency=6,
                requested_at=datetime.now(timezone.utc),
                learning_rank=4,
                action="reserve",
            )
        )

        assert result is not None and result.saved
        pair_lemma = await shared.get_pair_lemma_by_rank(
            pair_id=pair.id,
            learning_rank=4,
        )
        assert pair_lemma is not None
        lexeme = await shared.get_lexeme(pair_lemma.lexeme_id)
        assert lexeme is not None
        assert lexeme.lemma_display == "ale"
        assert lexeme.lexical_register == "general_spoken"
        checkpoint = json.loads(pair_lemma.lemma_type_resolution_json)
        assert checkpoint["lexical_register"] == "general_spoken"
        unit_prompt = next(
            json.loads(entry["user_prompt"])
            for entry in llm.call_log
            if entry["schema"] == "LearningUnitOutput"
        )
        assert unit_prompt["lexical_register"] == "general_spoken"
        assert pair_lemma.anchor_lexeme_form_id is not None
        item_id = await shared.get_learning_item_id(
            pair_lemma_id=pair_lemma.id,
            lexeme_form_id=pair_lemma.anchor_lexeme_form_id,
        )
        assert item_id is not None
        card = (await shared.hydrate_items([item_id]))[item_id]
        assert "Литературная форма: alennus" in card.content.grammar_note_advanced
    finally:
        await store.close()
        await shared.close()


async def test_real_life_spoken_form_register_reaches_generation_and_validation(
    tmp_path,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    themes = ThemeCatalog.load()
    target = await prepared_supply_target(
        shared,
        topic_id="greetings.basic_hello",
        lemma="moi",
        mode=Mode.REAL_LIFE,
        lexical_register="standard",
        target_form_register="general_spoken",
    )
    try:
        hydrated = await shared.hydrate_supply_target(
            pair_id=target.pair_id,
            pair_lemma_id=target.pair_lemma_id,
            lexeme_id=target.lexeme_id,
            lexeme_form_id=target.lexeme_form_id,
            learning_item_id=target.learning_item_id,
            lane=target.lane,
            pair_rank=target.pair_rank,
            content_policy_version=target.content_policy_version,
            projection_signature=target.projection_signature,
        )
        assert hydrated.lexical_register == "standard"
        assert hydrated.target_form_register == "general_spoken"

        acquired = await create_card_work(store, hydrated)
        work = acquired.row
        generated = await RuntimeSupplyContentGenerator(
            llm=llm,
            shared=shared,
            themes=themes,
            effort="low",
            max_tokens=4096,
        )(hydrated, work)
        validation = await RuntimeSupplyValidator(
            llm=llm,
            shared=shared,
            themes=themes,
            effort="low",
            max_tokens=4096,
        )(hydrated, generated.unit, work)

        assert "Литературная форма: hei" in generated.unit.grammar_note_advanced
        assert validation.issues == ()
        assert [entry["schema"] for entry in llm.call_log] == [
            "LearningUnitOutput",
            "UnitValidationOutput",
        ]
        prompt_payloads = [json.loads(entry["user_prompt"]) for entry in llm.call_log]
        for payload in prompt_payloads:
            assert payload["topic"]["mode"] == "real_life"
            assert payload["lexical_register"] == "standard"
            assert payload["target_form_register"] == "general_spoken"
        assert (
            prompt_payloads[1]["candidate"]["grammar_note_advanced"]
            == generated.unit.grammar_note_advanced
        )
    finally:
        await store.close()
        await shared.close()


async def test_reserved_anchor_recovery_reuses_exact_lemma_type_checkpoint(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.REAL_LIFE,
        cefr_level=topic.cefr,
    )
    resolved = make_lemma_type_output(
        "noun_countable",
        lemma="ale",
        lexical_register=LexicalRegister.GENERAL_SPOKEN,
    )
    paradigm_key = RuntimeSupplyAdapter._paradigm_key(
        lemma=resolved.lemma,
        sense_key=resolved.sense_key,
        lemma_type=resolved.lemma_type,
        number_behavior=resolved.number_behavior.value,
        gradation_status="absent",
    )
    lexeme = await shared.upsert_lexeme(
        lemma=resolved.lemma,
        lemma_type=resolved.lemma_type,
        source="test",
        lexical_register="general_spoken",
        **lexeme_metadata(
            resolved.lemma_type,
            sense_key=resolved.sense_key,
            paradigm_key=paradigm_key,
            number_behavior_evidence=resolved.number_behavior_evidence,
        ),
    )
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=RuntimeSupplyAdapter._canonical_model_json(resolved),
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    try:
        result = await adapter(
            SupplyWorkCandidate(
                candidate_key=f"anchor:{pair.id}:1:resume",
                lane="anchor",
                pair_id=pair.id,
                urgency=6,
                requested_at=datetime.now(timezone.utc),
                learning_rank=1,
                pair_lemma_id=reserved.id,
                action="resume",
            )
        )

        assert result is not None and result.saved
        schemas = [entry["schema"] for entry in llm.call_log]
        assert "TopicSeedsOutput" not in schemas
        assert "LemmaTypeOutput" not in schemas
        assert schemas[:2] == ["LemmaFormsOutput", "LemmaFormsOutput"]
        unit_prompt = next(
            json.loads(entry["user_prompt"])
            for entry in llm.call_log
            if entry["schema"] == "LearningUnitOutput"
        )
        assert unit_prompt["lexical_register"] == "general_spoken"
        assert unit_prompt["target_form_register"] == "standard"
        recovered = await shared.get_pair_lemma(reserved.id)
        assert recovered is not None
        assert recovered.lemma_type_resolution_json == (
            RuntimeSupplyAdapter._canonical_model_json(resolved)
        )
    finally:
        await store.close()
        await shared.close()


async def test_reserved_anchor_metadata_retry_advances_failure_backoff(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    resolved = make_lemma_type_output("noun_countable", lemma="kauppa")
    lexeme = await shared.upsert_lexeme(
        lemma=resolved.lemma,
        lemma_type=resolved.lemma_type,
        source="test",
        **lexeme_metadata(
            resolved.lemma_type,
            sense_key=resolved.sense_key,
            paradigm_key=RuntimeSupplyAdapter._paradigm_key(
                lemma=resolved.lemma,
                sense_key=resolved.sense_key,
                lemma_type=resolved.lemma_type,
                number_behavior=resolved.number_behavior.value,
                gradation_status="absent",
            ),
            number_behavior_evidence=resolved.number_behavior_evidence,
        ),
    )
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=RuntimeSupplyAdapter._canonical_model_json(resolved),
    )
    clock = datetime(2026, 8, 25, 12, 0, tzinfo=timezone.utc)
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=_FailingFormsLLM(),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
        now=lambda: clock,
    )
    try:
        with pytest.raises(RuntimeError, match="form provider timed out"):
            await adapter(
                SupplyWorkCandidate(
                    candidate_key=f"anchor:{pair.id}:1:resume",
                    lane="anchor",
                    pair_id=pair.id,
                    urgency=6,
                    requested_at=clock,
                    learning_rank=1,
                    pair_lemma_id=reserved.id,
                    action="resume",
                )
            )

        failed = (await shared.list_pair_anchor_ranks(pair.id, through_rank=1))[0]
        assert failed.failure_count == 1
        assert failed.last_failure_code == "metadata:RuntimeError"
        assert failed.not_before == (clock + timedelta(seconds=60)).isoformat()
    finally:
        await store.close()
        await shared.close()


async def test_seed_vector_is_prompt_context_not_a_raw_anchor_lemma_pool(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("greetings.basic_hello")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    try:
        for rank, lemma in enumerate(topic.seed_lemmas, start=1):
            lexeme = await shared.upsert_lexeme(
                lemma=lemma,
                lemma_type="invariant",
                source="test",
                **lexeme_metadata("invariant"),
            )
            await shared.reserve_pair_rank(
                pair_id=pair.id,
                learning_rank=rank,
                lexeme_id=lexeme.id,
                lemma_type_resolution_json=lemma_type_resolution_json(lexeme),
            )
        run_id = await store.create_supply_run(
            run_kind="supply_round",
            pair_id=pair.id,
            lane="anchor",
            stage="prepare",
            status="running",
        )

        candidate = await adapter._anchor_lemma(
            pair_id=pair.id,
            topic=topic,
            mode=pair.mode,
            cefr=pair.cefr_level,
            rank=len(topic.seed_lemmas) + 1,
            run_id=run_id,
            thread_scope=LLMThreadScope.shared_content(
                topic_id=pair.topic_id,
                cefr_level=pair.cefr_level,
                mode=pair.mode.value,
            ),
        )

        assert candidate.lemma == "moi"
        assert candidate.sense_key_proposal
        assert [entry["schema"] for entry in llm.call_log] == ["TopicSeedsOutput"]
        assert "huomenta" in topic.seed_vector
    finally:
        await store.close()
        await shared.close()


async def test_topic_expansion_bounds_large_existing_lemma_context(
    tmp_path,
    monkeypatch,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )

    def alphabetic_suffix(index: int) -> str:
        letters = ""
        value = index
        while True:
            value, remainder = divmod(value, 26)
            letters = chr(ord("a") + remainder) + letters
            if value == 0:
                return letters
            value -= 1

    used = tuple(topic.seed_lemmas) + tuple(
        f"sana{alphabetic_suffix(index)}" for index in range(600)
    )

    async def list_used(_pair_id: int) -> tuple[str, ...]:
        return used

    monkeypatch.setattr(shared, "list_pair_lemma_names", list_used)
    run_id = await store.create_supply_run(
        run_kind="supply_round",
        pair_id=pair.id,
        lane="anchor",
        stage="prepare",
        status="running",
    )
    try:
        candidate = await adapter._anchor_lemma(
            pair_id=pair.id,
            topic=topic,
            mode=pair.mode,
            cefr=pair.cefr_level,
            rank=len(used) + 1,
            run_id=run_id,
            thread_scope=LLMThreadScope.shared_content(
                topic_id=pair.topic_id,
                cefr_level=pair.cefr_level,
                mode=pair.mode.value,
            ),
        )

        assert candidate.lemma == "hei"
        payload = json.loads(llm.call_log[0]["user_prompt"])
        prompted = payload["existing_lemmas"]
        assert len(prompted) == TOPIC_EXISTING_LEMMA_PROMPT_LIMIT
        assert prompted[:256] == list(used[:256])
        assert prompted[-256:] == list(used[-256:])
    finally:
        await store.close()
        await shared.close()


async def test_metadata_stage_failure_is_linked_in_default_logs_and_flow_events(
    tmp_path,
    caplog,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=_FailingMetadataLLM(),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    try:
        with caplog.at_level(logging.INFO, logger="yki.core.prefetch.runtime"):
            with pytest.raises(RuntimeError, match="provider timed out"):
                await adapter(await _next_anchor_candidate(shared, pair.id))

        record = next(
            record for record in caplog.records if "supply_stage_problem " in record.message
        )
        payload = json.loads(record.message.split(" ", 1)[1])
        assert record.levelno == logging.INFO
        assert payload["outcome"] == "failed"
        assert payload["stage"].endswith(":lemma_type")
        assert payload["schema_name"] == "LemmaTypeOutput"
        assert payload["error_type"] == "RuntimeError"
        assert payload["error_text"] == "RuntimeError: provider timed out"
        assert "system_prompt" not in payload
        assert "user_prompt" not in payload

        run = (await store.list_supply_runs())[0]
        events = await store.get_run_flow_events(run.id, event_kind="stage_call_error")
        assert len(events) == 1
        assert events[0].stage_key.endswith(":lemma_type")
        assert events[0].message == "RuntimeError: provider timed out"
    finally:
        await store.close()
        await shared.close()


async def test_terminal_anchor_nonapplicability_gets_bounded_rank_backoff(tmp_path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    clock = datetime(2026, 8, 25, 12, 0, tzinfo=timezone.utc)
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=_NonApplicableAnchorLLM(),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
        now=lambda: clock,
    )
    try:
        with pytest.raises(ValueError, match="no realized compatible anchor"):
            await adapter(await _next_anchor_candidate(shared, pair.id, now=clock))

        failed = (await shared.list_pair_anchor_ranks(pair.id, through_rank=1))[0]
        assert failed.state == "reserved"
        assert failed.failure_count == 1
        assert failed.last_failure_code == "metadata:ValueError"
        assert failed.not_before == (clock + timedelta(seconds=60)).isoformat()
        blocked = plan_anchor_supply(
            supply_state=await shared.get_pair_supply_state(pair.id),
            ranks=(failed,),
            now=clock,
        )
        assert blocked.action is None
        assert blocked.reason_code == "lowest_anchor_hole_backoff"
    finally:
        await store.close()
        await shared.close()


@pytest.mark.parametrize(
    ("verdict", "expected_issue"),
    [
        (
            UnitValidationOutput.model_construct(
                is_valid=True,
                issues=[
                    UnitValidationIssue(
                        field="dialogue_fi",
                        code="pragmatic_mismatch",
                        severity="hard",
                        evidence="Remove the unnatural turn.",
                    )
                ],
            ),
            "dialogue_fi:pragmatic_mismatch:hard: Remove the unnatural turn.",
        ),
        (
            UnitValidationOutput.model_construct(is_valid=False, issues=[]),
            "validation: model rejected the unit without hard issue details",
        ),
        (
            UnitValidationOutput(
                is_valid=True,
                issues=[
                    UnitValidationIssue(
                        field="grammar_note_advanced",
                        code="other",
                        severity="advisory",
                        evidence="The explanation could be shorter.",
                    )
                ],
            ),
            None,
        ),
    ],
)
async def test_runtime_validation_honors_typed_severity_and_fails_closed(
    tmp_path,
    verdict,
    expected_issue,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=_ValidationVerdictLLM(verdict),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    try:
        result = await adapter(await _next_anchor_candidate(shared, pair.id))

        assert result is not None
        if expected_issue is None:
            assert result.saved
            assert result.status == "saved"
            assert (await shared.get_pair_supply_state(pair.id)).ready_anchor_frontier == 1
            return
        assert result.status == "quality_rejected"
        assert result.run_id is not None
        assert result.stage_key.endswith(":validate")
        assert result.stage_status == "succeeded"
        assert result.schema_name == "SupplyValidationResult"
        assert result.quality_source == "llm"
        assert result.retry_reason == "quality_rejected"
        assert result.retry_not_before is not None
        assert result.retry_delay_seconds == 60
        work = await store.get_supply_card_work(result.work_id)
        assert work is not None
        assert expected_issue in work.quality_issues_json
        llm_rejects = await store.get_run_flow_events(
            work.owner_run_id,
            event_kind="quality_llm_reject",
        )
        assert len(llm_rejects) == 1
        assert expected_issue in llm_rejects[0].issues_json
        assert not await store.get_run_flow_events(
            work.owner_run_id,
            event_kind="quality_structural_reject",
        )
        assert (await shared.get_pair_supply_state(pair.id)).ready_anchor_frontier == 0
    finally:
        await store.close()
        await shared.close()


async def test_failed_form_demand_gets_durable_retry_backoff(tmp_path, monkeypatch):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    clock = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=FakeLLMClient(),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
        now=lambda: clock,
    )
    try:
        anchor = await adapter(await _next_anchor_candidate(shared, pair.id, now=clock))
        assert anchor is not None and anchor.saved
        planned = next(
            row
            for row in await shared.list_inventory_admin_rows()
            if row["pair_id"] == pair.id
            and row["learning_rank"] == 1
            and not row["is_anchor"]
            and row["availability_state"] == "planned"
        )
        item_id = int(planned["learning_item_id"])
        demand = await store.upsert_form_supply_demand_source(
            pair_id=pair.id,
            learning_item_id=item_id,
            requester_key="requester-test",
            request_generation="generation-1",
            source_key="source-test",
            urgency=10,
            lease_expires_at=(clock + timedelta(days=14)).isoformat(),
            now=clock.isoformat(),
        )
        monkeypatch.setattr(
            adapter.card_executor,
            "_validator",
            FakeSupplyValidator(issues=["reject generated form card"]),
        )

        result = await adapter(
            SupplyWorkCandidate(
                candidate_key=f"demand:{demand.id}",
                lane="demand",
                pair_id=pair.id,
                urgency=10,
                requested_at=clock,
                learning_item_id=item_id,
                action="generate_card_content",
            )
        )

        assert result is not None and result.status == "quality_rejected"
        assert result.retry_reason == "quality_rejected"
        assert result.retry_not_before == (clock + timedelta(seconds=60)).isoformat()
        assert result.retry_delay_seconds == 60
        blocked = await store.get_form_supply_demand(pair.id, item_id)
        assert blocked is not None
        assert blocked.status == "blocked"
        assert blocked.blocked_reason.startswith("quality_rejected")
        assert blocked.not_before == (clock + timedelta(seconds=60)).isoformat()
        assert await store.list_dispatchable_form_demands(now=clock.isoformat()) == ()
        assert [
            row.id
            for row in await store.list_dispatchable_form_demands(
                now=(clock + timedelta(seconds=60)).isoformat()
            )
        ] == [demand.id]
    finally:
        await store.close()
        await shared.close()


async def test_failed_anchor_repair_demand_gets_durable_retry_backoff(
    tmp_path,
    monkeypatch,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    clock = datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=FakeLLMClient(),
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
        now=lambda: clock,
    )
    try:
        generated = await adapter(await _next_anchor_candidate(shared, pair.id, now=clock))
        assert generated is not None and generated.saved
        anchor_row = next(
            row
            for row in await shared.list_inventory_admin_rows()
            if row["pair_id"] == pair.id and row["learning_rank"] == 1 and row["is_anchor"]
        )
        item_id = int(anchor_row["learning_item_id"])
        assert await shared.quarantine_active_card(item_id) is True
        demand = await store.upsert_form_supply_demand_source(
            pair_id=pair.id,
            learning_item_id=item_id,
            requester_key="requester-test",
            request_generation="generation-1",
            source_key="repair-src:test",
            urgency=10,
            lease_expires_at=(clock + timedelta(days=14)).isoformat(),
            now=clock.isoformat(),
        )
        monkeypatch.setattr(
            adapter.card_executor,
            "_validator",
            FakeSupplyValidator(issues=["reject repaired anchor card"]),
        )

        result = await adapter(
            SupplyWorkCandidate(
                candidate_key=f"demand:{demand.id}",
                lane="demand",
                pair_id=pair.id,
                urgency=10,
                requested_at=clock,
                learning_item_id=item_id,
                action="generate_card_content",
            )
        )

        assert result is not None and result.status == "quality_rejected"
        assert result.retry_not_before == (clock + timedelta(seconds=60)).isoformat()
        blocked = await store.get_form_supply_demand(pair.id, item_id)
        assert blocked is not None
        assert blocked.repair_requested is True
        assert blocked.status == "blocked"
        assert blocked.not_before == (clock + timedelta(seconds=60)).isoformat()
        assert await store.list_dispatchable_form_demands(now=clock.isoformat()) == ()
    finally:
        await store.close()
        await shared.close()


async def test_concurrent_runtime_adapters_execute_one_metadata_flow(tmp_path):
    service_path = tmp_path / "service.sqlite"
    shared_path = tmp_path / "shared_inventory.sqlite"
    first_store = ServiceRepo(service_path)
    second_store = ServiceRepo(service_path)
    first_shared = SharedInventoryRepo(shared_path)
    second_shared = SharedInventoryRepo(shared_path)
    llm = _BlockingMetadataLLM()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await first_shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    catalog = LemmaFormCatalog.load()
    first_adapter = RuntimeSupplyAdapter(
        store=first_store,
        shared=first_shared,
        llm=llm,
        themes=themes,
        form_catalog=catalog,
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    second_adapter = RuntimeSupplyAdapter(
        store=second_store,
        shared=second_shared,
        llm=llm,
        themes=themes,
        form_catalog=catalog,
        korp=FakeKorpClient(),
        tuning=_tuning(),
    )
    candidate = SupplyWorkCandidate(
        candidate_key=f"anchor:{pair.id}:1:reserve",
        lane="anchor",
        pair_id=pair.id,
        urgency=6,
        requested_at=datetime.now(timezone.utc),
        learning_rank=1,
        action="reserve",
    )
    first_task = asyncio.create_task(first_adapter(candidate))
    try:
        await asyncio.wait_for(llm.metadata_started.wait(), timeout=2)
        with pytest.raises(SupplyWorkRetryLater, match="live foreign lease"):
            await asyncio.wait_for(second_adapter(candidate), timeout=2)
        assert llm.metadata_start_count == 1

        llm.release_metadata.set()
        first = await asyncio.wait_for(first_task, timeout=5)
        assert first is not None and first.saved
        assert llm.metadata_start_count == 1
        assert [entry["schema"] for entry in llm.call_log] == [
            "LemmaTypeOutput",
            "LemmaFormsOutput",
            "LemmaFormsOutput",
            "LearningUnitOutput",
            "UnitValidationOutput",
        ]
    finally:
        llm.release_metadata.set()
        await asyncio.gather(first_task, return_exceptions=True)
        await first_store.close()
        await second_store.close()
        await first_shared.close()
        await second_shared.close()


async def test_runtime_replaces_poison_anchor_after_bounded_quality_failures(
    tmp_path, monkeypatch
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    shared = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    llm = FakeLLMClient()
    themes = ThemeCatalog.load()
    topic = themes.get_topic("shopping.grocery_store")
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=Mode.YKI,
        cefr_level=topic.cefr,
    )
    clock = [datetime(2026, 8, 23, 12, 0, tzinfo=timezone.utc)]
    adapter = RuntimeSupplyAdapter(
        store=store,
        shared=shared,
        llm=llm,
        themes=themes,
        form_catalog=LemmaFormCatalog.load(),
        korp=FakeKorpClient(),
        tuning=_tuning(),
        now=lambda: clock[0],
    )
    rejecting = FakeSupplyValidator(issues=["retry with another anchor candidate"])
    monkeypatch.setattr(adapter.card_executor, "_validator", rejecting)
    try:
        first_pair_lemma_id = None
        first_lexeme_id = None
        for _attempt in range(3):
            result = await adapter(await _next_anchor_candidate(shared, pair.id, now=clock[0]))
            assert result is not None and result.status == "quality_rejected"
            rank = (await shared.list_pair_anchor_ranks(pair.id, through_rank=1))[0]
            first_pair_lemma_id = first_pair_lemma_id or rank.pair_lemma_id
            first_lexeme_id = first_lexeme_id or rank.lexeme_id
            assert rank.pair_lemma_id == first_pair_lemma_id
            assert rank.lexeme_id == first_lexeme_id
            assert rank.not_before == (clock[0] + timedelta(seconds=60)).isoformat()
            blocked = plan_anchor_supply(
                supply_state=await shared.get_pair_supply_state(pair.id),
                ranks=(rank,),
                now=clock[0],
            )
            assert blocked.reason_code == "lowest_anchor_hole_backoff"
            clock[0] += timedelta(seconds=61)

        replacement = await _next_anchor_candidate(shared, pair.id, now=clock[0])
        assert replacement.action == "replace"
        monkeypatch.setattr(adapter.card_executor, "_validator", FakeSupplyValidator())
        saved = await adapter(replacement)
        assert saved is not None and saved.saved

        replaced = (await shared.list_pair_anchor_ranks(pair.id, through_rank=1))[0]
        assert replaced.pair_lemma_id == first_pair_lemma_id
        assert replaced.lexeme_id != first_lexeme_id
        assert replaced.failure_count == 0
        assert replaced.reservation_attempts == 2
        assert (await shared.get_pair_supply_state(pair.id)).ready_anchor_frontier == 1
    finally:
        await store.close()
        await shared.close()
