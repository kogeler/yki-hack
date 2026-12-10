"""Shared deterministic fixtures for stable supply/recovery tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from yki.core.models import Mode
from yki.core.prefetch.models import SupplyTarget
from yki.core.prefetch.supply_batch import PreparedSupplyBatch
from yki.core.prefetch.supply_executor import GeneratedSupplyUnit
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication, SupplyCardWorkRecord
from yki.defaults import DEFAULT_CONTENT_POLICY_VERSION
from yki.llm.schemas import (
    ConsonantGradationAssessment,
    LearningUnitOutput,
    LexicalRegister,
)

from tests.llm_support import make_lemma_type_output
from tests.shared_inventory_support import form_metadata, lexeme_metadata


def learning_unit(label: str = "hei") -> LearningUnitOutput:
    return LearningUnitOutput(
        dialogue_fi=f"— {label}!\n— Moi!",
        dialogue_ru=f"— {label}!\n— Привет!",
        target_lemma=label,
        target_form_fi=label,
        form_focus="base",
        target_phrase_fi=f"{label}!",
        target_phrase_ru=f"{label}!",
        grammar_note_standard=f"Начальная форма: {label}",
        grammar_note_advanced=f"Начальная форма: {label}\nЗначение: тестовое значение",
        exercise_type="rewrite",
        exercise_prompt=f"Напиши {label}.",
        correct_answer=label,
        hints=[label[0]],
    )


async def prepared_supply_target(
    shared: SharedInventoryRepo,
    *,
    topic_id: str = "topic.supply",
    rank: int = 1,
    lemma: str = "hei",
    lane: str = "anchor",
    is_anchor: bool = True,
    mode: Mode = Mode.YKI,
    lexical_register: str = "standard",
    target_form_register: str = "standard",
) -> SupplyTarget:
    pair = await shared.ensure_learning_pair(
        topic_id=topic_id,
        mode=mode,
        cefr_level="A1",
    )
    resolved = make_lemma_type_output(
        "invariant",
        lemma=lemma,
        lexical_register=LexicalRegister(lexical_register),
    )
    lexeme = await shared.upsert_lexeme(
        lemma=lemma,
        lemma_type="invariant",
        source="test",
        lexical_register=lexical_register,
        **lexeme_metadata(
            "invariant",
            sense_key=resolved.sense_key,
            number_behavior_evidence=resolved.number_behavior_evidence,
        ),
    )
    form = await shared.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id="base",
        surface_fi=lemma,
        morph={"form": "base"},
        min_cefr="A1",
        catalog_content_signature="catalog-v3",
        **form_metadata(lemma, language_register=target_form_register),
    )
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=rank,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=resolved.model_dump_json(),
        expected_lexical_register=resolved.lexical_register.value,
    )
    publication = PairFormPublication(
        lexeme_form_id=form.id,
        stage="core",
        stage_rank=1,
        priority_score=1.0,
        evidence_status="catalog_prior",
        evidence_confidence=0.0,
        is_anchor=is_anchor,
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        evidence_fingerprint="none",
    )
    items = await shared.prepare_pair_projection(
        pair_lemma_id=reserved.id,
        forms=(publication,),
    )
    return SupplyTarget(
        pair_id=pair.id,
        pair_lemma_id=reserved.id,
        lexeme_id=lexeme.id,
        lexeme_form_id=form.id,
        learning_item_id=items[0].learning_item_id,
        lane=lane,
        pair_rank=rank,
        content_policy_version=DEFAULT_CONTENT_POLICY_VERSION,
        catalog_content_signature="catalog-v3",
        projection_signature="projection-a1-yki",
        ranking_policy_version="form-rank-v1",
        lemma=lemma,
        target_form_fi=lemma,
        form_focus="base",
        lemma_type="invariant",
        part_of_speech="particle",
        lexical_register=lexical_register,
        sense_gloss_ru=resolved.sense_gloss_ru,
        has_consonant_gradation=False,
        consonant_gradation=ConsonantGradationAssessment(
            status="not_applicable",
            evidence_basis="not_applicable",
            explanation="Deterministic invariant test assessment.",
            alternations=[],
        ),
        target_form_register=target_form_register,
        stage="core",
        stage_rank=1,
        is_anchor=is_anchor,
    )


async def create_card_work(
    store: ServiceRepo,
    target: SupplyTarget,
    *,
    run_id: int | None = None,
    attempt_no: int = 1,
    lease_owner: str = "worker:test",
):
    if run_id is None:
        run_id = await store.create_supply_run(
            run_kind="supply_round",
            pair_id=target.pair_id,
            lane=target.lane,
            stage="card",
            status="running",
        )
    return await store.acquire_supply_card_work(
        owner_run_id=run_id,
        pair_id=target.pair_id,
        pair_lemma_id=target.pair_lemma_id,
        lexeme_id=target.lexeme_id,
        lexeme_form_id=target.lexeme_form_id,
        learning_item_id=target.learning_item_id,
        lane=target.lane,
        pair_rank=target.pair_rank,
        content_policy_version=target.content_policy_version,
        projection_signature=target.projection_signature,
        attempt_no=attempt_no,
        lease_owner=lease_owner,
    )


@dataclass
class FakeSupplyGenerator:
    calls: int = 0
    label: str = "hei"

    async def __call__(self, target: SupplyTarget, work: SupplyCardWorkRecord):
        self.calls += 1
        unit = learning_unit(self.label)
        unit.target_lemma = target.lemma
        unit.target_form_fi = target.target_form_fi
        unit.form_focus = target.form_focus
        return GeneratedSupplyUnit(unit=unit, trace_id=f"trace-{work.id}")


@dataclass
class FakeSupplyValidator:
    issues: list[str] = field(default_factory=list)
    calls: int = 0

    async def __call__(self, target, unit, work):
        self.calls += 1
        return list(self.issues)


@dataclass
class FakeSupplyBatchTransport:
    unit: LearningUnitOutput = field(default_factory=learning_unit)
    prepare_calls: int = 0
    submit_calls: int = 0
    resume_calls: int = 0
    job_name: str = "projects/test/locations/global/batchJobs/job-1"
    resume_error: BaseException | None = None
    terminal_error: BaseException | None = None
    crash_after_registration: BaseException | None = None

    async def prepare(self, work: SupplyCardWorkRecord) -> PreparedSupplyBatch:
        self.prepare_calls += 1
        return PreparedSupplyBatch(
            input_gcs_uri=f"gs://bucket/input/{work.id}.jsonl",
            output_gcs_prefix=f"gs://bucket/output/{work.id}/",
            request_count=1,
        )

    async def submit(self, prepared, *, on_submitted):
        self.submit_calls += 1
        await on_submitted(self.job_name)
        if self.crash_after_registration is not None:
            raise self.crash_after_registration
        return self.job_name

    async def resume(self, **kwargs):
        self.resume_calls += 1
        if self.terminal_error is not None:
            raise self.terminal_error
        if self.resume_error is not None:
            raise self.resume_error
        return GeneratedSupplyUnit(
            unit=self.unit,
            trace_id="trace-batch",
            actual_transport="batch",
        )


@dataclass
class SupplyRepos:
    store: ServiceRepo
    shared: SharedInventoryRepo

    async def close(self) -> None:
        await self.store.close()
        await self.shared.close()


def supply_repos(tmp_path: Path) -> SupplyRepos:
    return SupplyRepos(
        store=ServiceRepo(tmp_path / "service.sqlite"),
        shared=SharedInventoryRepo(tmp_path / "shared.sqlite"),
    )
