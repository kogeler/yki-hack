"""Integration tests for typed Korp evidence acquisition and persistence."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from yki.adapters.fake import FakeKorpClient
from yki.core.corpus_profiles import CorpusProfile
from yki.core.lemma_form_catalog import LemmaFormCatalog
from yki.core.models import InventoryCardContent, Mode
from yki.core.prefetch.form_frequency import (
    FormComponentInput,
    FormCurriculumPublisher,
    FormFrequencyEvidenceService,
    RealizedFormInput,
    ResolvedSlotInput,
)
from yki.core.morphology import SlotApplicability
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.korp.client import CorpusInfo, CorpusSurfaceDistribution, SurfaceCount
from tests.learning_support import make_card_content
from tests.shared_inventory_support import lexeme_metadata


@pytest.fixture
async def inventory(tmp_path):
    repo = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    yield repo
    await repo.close()


async def _lexeme(repo: SharedInventoryRepo, lemma: str = "kauppa"):
    return await repo.upsert_lexeme(
        lemma=lemma,
        lemma_type="noun_countable",
        source="test",
        **lexeme_metadata("noun_countable"),
    )


def _content(label: str) -> InventoryCardContent:
    return make_card_content(
        phrase_fi=f"Tämä on {label}.",
        phrase_ru=f"Это {label}.",
        dialogue_fi=f"— Missä {label} on?\n— Tuolla.",
        dialogue_ru=f"— Где {label}?\n— Там.",
        exercise_prompt=f"Sano: {label}",
        correct_answer=label,
    )


def _publisher_metadata(
    lemma_type: str,
    *,
    lemma: str = "kauppa",
    gradation_status: str | None = None,
) -> dict[str, object]:
    number_behavior = {
        "noun_countable": "productive_singular_and_plural",
        "invariant": "not_applicable",
    }[lemma_type]
    status = gradation_status or ("not_applicable" if lemma_type == "invariant" else "absent")
    part_of_speech = "particle" if lemma_type == "invariant" else "noun"
    number_behavior_evidence = "Explicit deterministic integration-test evidence."
    sense_key = f"test:{lemma_type}"
    resolution = {
        "lemma": lemma,
        "lemma_type": lemma_type,
        "part_of_speech": part_of_speech,
        "sense_key": sense_key,
        "sense_gloss_ru": f"Тестовое значение: {lemma}",
        "is_proper_name": False,
        "lexical_register": "standard",
        "register_evidence": "Детерминированное тестовое свидетельство регистра.",
        "number_behavior": number_behavior,
        "number_behavior_evidence": number_behavior_evidence,
        "classification_evidence": "Детерминированная тестовая классификация.",
        "confidence": 0.9,
    }
    return {
        "part_of_speech": part_of_speech,
        "is_proper_name": False,
        "number_behavior": number_behavior,
        "number_behavior_evidence": number_behavior_evidence,
        "gradation_status": status,
        "gradation_evidence": {
            "status": status,
            "evidence_basis": (
                "not_applicable" if status == "not_applicable" else "full_paradigm_analysis"
            ),
            "explanation": "Deterministic integration-test gradation assessment.",
            "alternations": (
                [
                    {
                        "strong_grade": "pp",
                        "weak_grade": "p",
                        "strong_example_fi": "kauppa",
                        "weak_example_fi": "kaupan",
                    }
                ]
                if status == "present"
                else []
            ),
        },
        "gradation_source": "deterministic_integration_fixture",
        "sense_key": sense_key,
        "paradigm_key": f"test-v3:{lemma_type}:{status}",
        "lemma_type_resolution_json": json.dumps(
            resolution,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
    }


def _resolved_forms(
    *,
    lemma_type: str,
    cefr: str,
    mode: Mode,
    lemma: str,
    syncretic: bool = False,
) -> list[ResolvedSlotInput]:
    projection = LemmaFormCatalog.load().get_projection(
        lemma_type,
        cefr,
        mode.value,
    )
    result: list[ResolvedSlotInput] = []
    for index, slot in enumerate(projection.forms):
        if slot.surface_shape != "synthetic" or slot.component_roles != ("lexical",):
            raise AssertionError("integration helper only supports synthetic projections")
        surface = lemma if slot.id == "base" else f"{lemma}-{slot.id}"
        if index == 0 or (syncretic and index == 1):
            surface = lemma
        result.append(
            ResolvedSlotInput(
                slot_id=slot.id,
                applicability=SlotApplicability.APPLICABLE,
                applicability_evidence="Deterministic integration fixture.",
                variants=(
                    RealizedFormInput(
                        slot_id=slot.id,
                        variant_key="canonical",
                        language_register="standard",
                        surface_fi=surface,
                        surface_shape=slot.surface_shape,
                        components=(FormComponentInput(role="lexical", text_fi=surface),),
                    ),
                ),
            )
        )
    return result


def _noun_resolution(*, syncretic: bool = False) -> list[ResolvedSlotInput]:
    return _resolved_forms(
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        lemma="kauppa",
        syncretic=syncretic,
    )


def _profile() -> tuple[CorpusProfile, ...]:
    return (CorpusProfile(corpus="YLEN", purpose="test", weight=1.0),)


async def test_full_grouped_distribution_is_persisted_not_only_projected_surfaces(inventory):
    lexeme = await _lexeme(inventory)
    fake = FakeKorpClient()
    fake.set_corpus_info("YLEN", revision="2025-01-15", size=25_000_000)
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[
            ("kauppa", 120, 4.8),
            ("kaupan", 65, 2.6),
            ("kaupassa", 40, 1.6),
            ("kaupat", 20, 0.8),
        ],
    )
    service = FormFrequencyEvidenceService(korp=fake, inventory=inventory)

    evidence = await service.ensure_evidence(
        lexeme_id=lexeme.id,
        lemma="kauppa",
        pos="NOUN",
        corpora=["YLEN"],
    )
    assert evidence.has_observed_evidence is True
    assert evidence.corpora[0].sum_absolute == 245
    assert len(evidence.corpora[0].observations) == 4

    db = await inventory._ensure_db()
    async with db.execute(
        """
        SELECT o.normalized_surface, o.absolute_count, o.within_lemma_share
        FROM korp_surface_observations AS o
        JOIN korp_lexeme_snapshots AS s ON s.id = o.snapshot_id
        WHERE s.lexeme_id = ? ORDER BY o.normalized_surface
        """,
        (lexeme.id,),
    ) as cursor:
        rows = await cursor.fetchall()
    assert [str(row["normalized_surface"]) for row in rows] == [
        "kaupan",
        "kaupassa",
        "kaupat",
        "kauppa",
    ]
    assert sum(float(row["within_lemma_share"]) for row in rows) == pytest.approx(1.0)


async def test_zero_unavailable_and_error_remain_observably_distinct(inventory):
    lexeme = await _lexeme(inventory, "tuntematon")
    fake = FakeKorpClient()
    fake.set_corpus_info("ZERO", revision="r1")
    fake.set_corpus_info("ERROR", revision="r1")
    fake.set_surface_distribution(
        lemma="tuntematon",
        corpus="ZERO",
        observations=[],
        status="observed",
        sum_absolute=0,
        sum_per_million=0.0,
    )
    fake.set_surface_distribution(
        lemma="tuntematon",
        corpus="ERROR",
        observations=[],
        status="error",
        error_code="CQPError",
    )
    service = FormFrequencyEvidenceService(korp=fake, inventory=inventory)
    evidence = await service.ensure_evidence(
        lexeme_id=lexeme.id,
        lemma="tuntematon",
        corpora=["ZERO", "MISSING", "ERROR"],
    )
    assert [block.status for block in evidence.corpora] == [
        "observed",
        "unavailable",
        "error",
    ]
    assert [block.sum_absolute for block in evidence.corpora] == [0, None, None]
    snapshots = await inventory.list_korp_snapshots(lexeme.id)
    assert {row.corpus_id: (row.status, row.lemma_total) for row in snapshots} == {
        "ZERO": ("observed", 0),
        "MISSING": ("unavailable", None),
        "ERROR": ("error", None),
    }


async def test_korp_outage_returns_and_persists_prior_only_error(inventory):
    lexeme = await _lexeme(inventory)
    fake = FakeKorpClient()
    fake.set_failure(TimeoutError("offline"))
    service = FormFrequencyEvidenceService(korp=fake, inventory=inventory)
    evidence = await service.ensure_evidence(
        lexeme_id=lexeme.id,
        lemma="kauppa",
        pos="NOUN",
        corpora=["YLEN", "KLK"],
    )
    assert evidence.has_observed_evidence is False
    assert [block.status for block in evidence.corpora] == ["error", "error"]
    assert all(block.error_code == "TimeoutError" for block in evidence.corpora)
    assert len(await inventory.list_korp_snapshots(lexeme.id)) == 2


async def test_same_process_single_flight_and_persisted_observed_reuse(inventory):
    lexeme = await _lexeme(inventory)
    fake = FakeKorpClient()
    fake.set_corpus_info("YLEN", revision="r1")
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa", 5, 5.0)],
    )
    service = FormFrequencyEvidenceService(korp=fake, inventory=inventory)
    left, right = await asyncio.gather(
        service.ensure_evidence(
            lexeme_id=lexeme.id,
            lemma="kauppa",
            pos="NOUN",
            corpora=["YLEN"],
        ),
        service.ensure_evidence(
            lexeme_id=lexeme.id,
            lemma="kauppa",
            pos="NOUN",
            corpora=["YLEN"],
        ),
    )
    assert left.evidence_fingerprint == right.evidence_fingerprint
    assert sum(call["method"] == "lemma_surface_distribution" for call in fake.call_log) == 1

    await service.ensure_evidence(
        lexeme_id=lexeme.id,
        lemma="kauppa",
        pos="NOUN",
        corpora=["YLEN"],
    )
    assert sum(call["method"] == "lemma_surface_distribution" for call in fake.call_log) == 1
    assert len(await inventory.list_korp_snapshots(lexeme.id)) == 1


async def test_cancelling_one_evidence_waiter_preserves_shared_acquisition(inventory):
    class BlockingKorp(FakeKorpClient):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.distribution_calls = 0

        async def lemma_surface_distribution(self, *, lemma, corpora, pos=""):
            self.distribution_calls += 1
            self.started.set()
            await self.release.wait()
            return await super().lemma_surface_distribution(
                lemma=lemma,
                corpora=corpora,
                pos=pos,
            )

    lexeme = await _lexeme(inventory)
    fake = BlockingKorp()
    fake.set_corpus_info("YLEN", revision="r1")
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa", 5, 5.0)],
    )
    service = FormFrequencyEvidenceService(korp=fake, inventory=inventory)
    cancelled = asyncio.create_task(
        service.ensure_evidence(
            lexeme_id=lexeme.id,
            lemma="kauppa",
            pos="NOUN",
            corpora=["YLEN"],
        )
    )
    await fake.started.wait()
    survivor = asyncio.create_task(
        service.ensure_evidence(
            lexeme_id=lexeme.id,
            lemma="kauppa",
            pos="NOUN",
            corpora=["YLEN"],
        )
    )
    await asyncio.sleep(0)

    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    fake.release.set()

    evidence = await survivor
    assert evidence.has_observed_evidence is True
    assert fake.distribution_calls == 1
    assert service._tasks == {}


async def test_cancelled_only_evidence_waiter_does_not_leak_completed_task(inventory):
    class BlockingKorp(FakeKorpClient):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def lemma_surface_distribution(self, *, lemma, corpora, pos=""):
            self.started.set()
            await self.release.wait()
            return await super().lemma_surface_distribution(
                lemma=lemma,
                corpora=corpora,
                pos=pos,
            )

    lexeme = await _lexeme(inventory)
    fake = BlockingKorp()
    fake.set_corpus_info("YLEN", revision="r1")
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa", 5, 5.0)],
    )
    service = FormFrequencyEvidenceService(korp=fake, inventory=inventory)
    caller = asyncio.create_task(
        service.ensure_evidence(
            lexeme_id=lexeme.id,
            lemma="kauppa",
            pos="NOUN",
            corpora=["YLEN"],
        )
    )
    await fake.started.wait()
    background = next(iter(service._tasks.values()))

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    fake.release.set()
    await background

    assert service._tasks == {}


async def test_persisted_observed_reuse_requires_the_exact_query_identity(inventory):
    lexeme = await _lexeme(inventory)
    info = CorpusInfo("YLEN", "r1", 1_000_000, ("word",), ())
    block = CorpusSurfaceDistribution(
        corpus="YLEN",
        status="observed",
        method="surface_only-word-v1",
        cqp_query='[lemma="kauppa"]',
        query_pos="NOUN",
        corpus_info=info,
        sum_absolute=5,
        sum_per_million=5.0,
        observations=(SurfaceCount("kauppa", 5, 5.0),),
    )
    await inventory.persist_korp_distribution(
        lexeme_id=lexeme.id,
        distribution=block,
    )

    cached = await inventory.get_observed_korp_distribution(
        lexeme_id=lexeme.id,
        corpus="YLEN",
        corpus_info=info,
        method=block.method,
        query_pos=block.query_pos,
        cqp_query='[lemma="eri"]',
    )

    assert cached is None

    stale_size = await inventory.get_observed_korp_distribution(
        lexeme_id=lexeme.id,
        corpus="YLEN",
        corpus_info=replace(info, size=2_000_000),
        method=block.method,
        query_pos=block.query_pos,
        cqp_query=block.cqp_query,
    )
    assert stale_size is None


async def test_korp_persistence_rejects_inconsistent_metadata_and_partial_counts(inventory):
    lexeme = await _lexeme(inventory)
    valid = CorpusSurfaceDistribution(
        corpus="YLEN",
        status="observed",
        method="surface_only-word-v1",
        cqp_query='[lemma="kauppa"]',
        query_pos="NOUN",
        corpus_info=CorpusInfo("YLEN", "r1", 1_000_000, ("word",), ()),
        sum_absolute=5,
        sum_per_million=5.0,
        observations=(SurfaceCount("kauppa", 5, 5.0),),
    )

    with pytest.raises(ValueError, match="metadata identity mismatch"):
        await inventory.persist_korp_distribution(
            lexeme_id=lexeme.id,
            distribution=replace(
                valid,
                corpus_info=replace(valid.corpus_info, corpus="OTHER"),
            ),
        )
    with pytest.raises(ValueError, match="must equal the lemma total"):
        await inventory.persist_korp_distribution(
            lexeme_id=lexeme.id,
            distribution=replace(valid, sum_absolute=6),
        )


async def test_cross_process_uniqueness_converges_on_one_snapshot(tmp_path):
    path = tmp_path / "shared_inventory.sqlite"
    left_repo = SharedInventoryRepo(path)
    right_repo = SharedInventoryRepo(path)
    try:
        lexeme = await _lexeme(left_repo)
        left_fake = FakeKorpClient()
        right_fake = FakeKorpClient()
        for fake in (left_fake, right_fake):
            fake.set_corpus_info("YLEN", revision="r1")
            fake.set_surface_distribution(
                lemma="kauppa",
                pos="NOUN",
                corpus="YLEN",
                observations=[("kauppa", 5, 5.0)],
            )
        left_service = FormFrequencyEvidenceService(korp=left_fake, inventory=left_repo)
        right_service = FormFrequencyEvidenceService(korp=right_fake, inventory=right_repo)
        await asyncio.gather(
            left_service.ensure_evidence(
                lexeme_id=lexeme.id,
                lemma="kauppa",
                pos="NOUN",
                corpora=["YLEN"],
            ),
            right_service.ensure_evidence(
                lexeme_id=lexeme.id,
                lemma="kauppa",
                pos="NOUN",
                corpora=["YLEN"],
            ),
        )
        assert len(await left_repo.list_korp_snapshots(lexeme.id)) == 1
    finally:
        await left_repo.close()
        await right_repo.close()


def test_evidence_fingerprint_covers_revision_status_totals_and_observations():
    info = CorpusInfo(
        corpus="YLEN",
        revision="r1",
        size=1000,
        positional_attributes=("word",),
        structural_attributes=(),
    )

    def block(**changes):
        values = {
            "corpus": "YLEN",
            "status": "observed",
            "method": "surface_only-word-v1",
            "cqp_query": '[lemma="kauppa"]',
            "query_pos": "",
            "corpus_info": info,
            "sum_absolute": 5,
            "sum_per_million": 5.0,
            "observations": (SurfaceCount("kauppa", 5, 5.0),),
            "error_code": "",
        }
        values.update(changes)
        return CorpusSurfaceDistribution(**values)

    baseline = SharedInventoryRepo.korp_evidence_fingerprint(block())
    assert (
        SharedInventoryRepo.korp_evidence_fingerprint(
            block(observations=tuple(reversed(block().observations)))
        )
        == baseline
    )
    assert (
        SharedInventoryRepo.korp_evidence_fingerprint(
            block(corpus_info=CorpusInfo("YLEN", "r2", 1000, ("word",), ()))
        )
        != baseline
    )
    assert (
        SharedInventoryRepo.korp_evidence_fingerprint(
            block(corpus_info=CorpusInfo("YLEN", "r1", 2000, ("word",), ()))
        )
        != baseline
    )
    assert SharedInventoryRepo.korp_evidence_fingerprint(block(sum_absolute=6)) != baseline
    assert (
        SharedInventoryRepo.korp_evidence_fingerprint(
            block(status="error", sum_absolute=None, sum_per_million=None, observations=())
        )
        != baseline
    )


async def test_slot_safe_curriculum_publication_keeps_syncretic_forms(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="shopping.basic",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    fake = FakeKorpClient()
    fake.set_corpus_info("YLEN", revision="r1", size=1_000_000)
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa", 100, 100.0), ("kauppa-par_sg", 30, 30.0)],
    )
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )

    result = await publisher.publish_ready_pair_lemma(
        pair_id=pair.id,
        learning_rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=_noun_resolution(syncretic=True),
        corpus_profiles=_profile(),
        anchor_content=_content("kauppa"),
        **_publisher_metadata("noun_countable"),
    )

    assert result.pair_lemma.state == "published"
    assert len(result.priorities) == 10
    assert {
        item.slot_id for item in result.priorities if item.evidence_status == "ambiguous_surface"
    } == {"nom_sg", "nom_pl"}
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT COUNT(*), COUNT(DISTINCT lexeme_form_id), SUM(is_anchor) "
        "FROM pair_form_items WHERE pair_lemma_id = ?",
        (result.pair_lemma.id,),
    ) as cursor:
        row = await cursor.fetchone()
    assert tuple(row) == (10, 10, 1)
    state = await inventory.get_pair_supply_state(pair.id)
    assert state.ready_anchor_frontier == 1

    conflicting = replace(
        result.priorities[0],
        priority_score=result.priorities[0].priority_score + 0.01,
    )
    with pytest.raises(ValueError, match="reused for different derived values"):
        await inventory.persist_form_priorities((conflicting,))

    invalid = replace(result.priorities[0], priority_score=float("inf"))
    with pytest.raises(ValueError, match="must be finite"):
        await inventory.persist_form_priorities((invalid,))


async def test_publisher_rejects_gradation_policy_before_lexical_write(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="gradation.invariant",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    fake = FakeKorpClient()
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )

    with pytest.raises(ValueError, match="non-inflecting"):
        await publisher.prepare_pair_lemma(
            pair_id=pair.id,
            learning_rank=1,
            lemma="hei",
            lemma_type="invariant",
            cefr="A1",
            mode=Mode.YKI,
            resolved_slots=_resolved_forms(
                lemma_type="invariant",
                cefr="A1",
                mode=Mode.YKI,
                lemma="hei",
            ),
            corpus_profiles=_profile(),
            **_publisher_metadata("invariant", lemma="hei", gradation_status="absent"),
        )

    db = await inventory._ensure_db()
    async with db.execute("SELECT COUNT(*) FROM lexemes") as cursor:
        assert int((await cursor.fetchone())[0]) == 0


async def test_publisher_rejects_invalid_checkpoint_and_profiles_before_lexical_write(
    inventory,
):
    pair = await inventory.ensure_learning_pair(
        topic_id="checkpoint.invariant",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=FakeKorpClient(), inventory=inventory),
    )
    metadata = _publisher_metadata("invariant", lemma="hei")
    mismatched = json.loads(str(metadata["lemma_type_resolution_json"]))
    mismatched["lemma"] = "moi"
    invalid_metadata = dict(metadata)
    invalid_metadata["lemma_type_resolution_json"] = json.dumps(
        mismatched,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    arguments = {
        "pair_id": pair.id,
        "learning_rank": 1,
        "lemma": "hei",
        "lemma_type": "invariant",
        "cefr": "A1",
        "mode": Mode.YKI,
        "resolved_slots": _resolved_forms(
            lemma_type="invariant",
            cefr="A1",
            mode=Mode.YKI,
            lemma="hei",
        ),
    }

    with pytest.raises(ValueError, match="disagrees with publisher lexical metadata"):
        await publisher.prepare_pair_lemma(
            **arguments,
            corpus_profiles=_profile(),
            **invalid_metadata,
        )
    with pytest.raises(ValueError, match="at least one corpus profile"):
        await publisher.prepare_pair_lemma(
            **arguments,
            corpus_profiles=(),
            **metadata,
        )

    db = await inventory._ensure_db()
    async with db.execute("SELECT COUNT(*) FROM lexemes") as cursor:
        assert int((await cursor.fetchone())[0]) == 0
    async with db.execute("SELECT COUNT(*) FROM pair_lemmas") as cursor:
        assert int((await cursor.fetchone())[0]) == 0


async def test_repeated_realization_reuses_published_lexical_identity(inventory):
    first_pair = await inventory.ensure_learning_pair(
        topic_id="shopping.canonical-first",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    second_pair = await inventory.ensure_learning_pair(
        topic_id="shopping.canonical-second",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    fake = FakeKorpClient()
    fake.set_corpus_info("YLEN", revision="r1", size=1_000_000)
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa", 100, 100.0)],
    )
    catalog = LemmaFormCatalog.load()
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=catalog,
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )
    first_realization = _noun_resolution()
    canonical_metadata = _publisher_metadata(
        "noun_countable",
        gradation_status="present",
    )
    first = await publisher.publish_ready_pair_lemma(
        pair_id=first_pair.id,
        learning_rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=first_realization,
        corpus_profiles=_profile(),
        anchor_content=_content("kauppa"),
        **canonical_metadata,
    )

    conflicting_realization = [
        replace(
            item,
            applicability=(
                SlotApplicability.NOT_APPLICABLE
                if item.slot_id == "gen_sg"
                else item.applicability
            ),
            applicability_evidence="Conflicting later integration-test assessment.",
            variants=() if item.slot_id == "gen_sg" else item.variants,
        )
        for item in first_realization
    ]
    conflicting_metadata = dict(canonical_metadata)
    conflicting_metadata["number_behavior_evidence"] = (
        "Conflicting later number-behavior evidence."
    )
    conflicting_resolution = json.loads(str(conflicting_metadata["lemma_type_resolution_json"]))
    conflicting_resolution["number_behavior_evidence"] = conflicting_metadata[
        "number_behavior_evidence"
    ]
    conflicting_metadata["lemma_type_resolution_json"] = json.dumps(
        conflicting_resolution,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    second = await publisher.publish_ready_pair_lemma(
        pair_id=second_pair.id,
        learning_rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=conflicting_realization,
        corpus_profiles=_profile(),
        anchor_content=_content("kauppa"),
        **conflicting_metadata,
    )

    assert second.pair_lemma.state == "published"
    assert second.lexeme_id == first.lexeme_id
    assert second.anchor_lexeme_form_id == first.anchor_lexeme_form_id
    assert len(second.priorities) == len(first.priorities)
    assert second.priorities[0].projection_signature == first.priorities[0].projection_signature
    assert (
        second.pair_lemma.lemma_type_resolution_json == first.pair_lemma.lemma_type_resolution_json
    )
    canonical_lexeme = await inventory.get_lexeme(first.lexeme_id)
    assert canonical_lexeme is not None
    assert (
        canonical_lexeme.number_behavior_evidence == canonical_metadata["number_behavior_evidence"]
    )
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT slot_id, surface_fi, surface_shape FROM lexeme_forms "
        "WHERE lexeme_id = ? ORDER BY slot_id",
        (first.lexeme_id,),
    ) as cursor:
        persisted = {
            str(row["slot_id"]): (str(row["surface_fi"]), str(row["surface_shape"]))
            for row in await cursor.fetchall()
        }
    expected_surfaces = {item.slot_id: item.variants[0].surface_fi for item in first_realization}
    expected_shapes = {
        slot.id: slot.surface_shape
        for slot in catalog.get_projection("noun_countable", "A1", "yki").forms
    }
    assert persisted == {
        slot_id: (expected_surfaces[slot_id], expected_shapes[slot_id])
        for slot_id in expected_surfaces
    }
    async with db.execute(
        "SELECT applicability, applicability_evidence "
        "FROM lexeme_slot_assessments WHERE lexeme_id = ? AND slot_id = 'gen_sg'",
        (first.lexeme_id,),
    ) as cursor:
        assessment = await cursor.fetchone()
    assert tuple(assessment) == ("applicable", "Deterministic integration fixture.")


async def test_reserved_lexeme_reuses_first_exact_type_checkpoint(inventory):
    first_pair = await inventory.ensure_learning_pair(
        topic_id="shopping.reserved-first",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    second_pair = await inventory.ensure_learning_pair(
        topic_id="shopping.reserved-second",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=FakeKorpClient(), inventory=inventory),
    )
    canonical_metadata = _publisher_metadata("noun_countable")
    first = await publisher.prepare_pair_lemma(
        pair_id=first_pair.id,
        learning_rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=_noun_resolution(),
        corpus_profiles=_profile(),
        **canonical_metadata,
    )
    conflicting_metadata = dict(canonical_metadata)
    conflicting_resolution = json.loads(str(conflicting_metadata["lemma_type_resolution_json"]))
    conflicting_resolution.update(
        {
            "sense_gloss_ru": "Позднее расходящееся значение.",
            "register_evidence": "Позднее расходящееся свидетельство регистра.",
            "classification_evidence": "Поздняя расходящаяся классификация.",
            "confidence": 0.1,
        }
    )
    conflicting_metadata["lemma_type_resolution_json"] = json.dumps(
        conflicting_resolution,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    second = await publisher.prepare_pair_lemma(
        pair_id=second_pair.id,
        learning_rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=_noun_resolution(),
        corpus_profiles=_profile(),
        **conflicting_metadata,
    )

    assert first.pair_lemma.state == second.pair_lemma.state == "reserved"
    assert first.lexeme_id == second.lexeme_id
    assert (
        second.pair_lemma.lemma_type_resolution_json == first.pair_lemma.lemma_type_resolution_json
    )
    first_target = await inventory.hydrate_supply_target_for_item(
        learning_item_id=first.anchor_learning_item_id,
        lane="repair",
        content_policy_version="learning-unit-v2",
    )
    second_target = await inventory.hydrate_supply_target_for_item(
        learning_item_id=second.anchor_learning_item_id,
        lane="repair",
        content_policy_version="learning-unit-v2",
    )
    assert (
        first_target.sense_gloss_ru == second_target.sense_gloss_ru == "Тестовое значение: kauppa"
    )
    canonical_lexeme = await inventory.get_lexeme(first.lexeme_id)
    assert canonical_lexeme is not None
    assert (
        canonical_lexeme.number_behavior_evidence == canonical_metadata["number_behavior_evidence"]
    )


async def test_published_non_applicability_wins_over_later_realization(inventory):
    first_pair = await inventory.ensure_learning_pair(
        topic_id="home.canonical-non-applicable-first",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    second_pair = await inventory.ensure_learning_pair(
        topic_id="home.canonical-non-applicable-second",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    fake = FakeKorpClient()
    fake.set_corpus_info("YLEN", revision="r1", size=1_000_000)
    fake.set_surface_distribution(
        lemma="talo",
        pos="NOUN",
        corpus="YLEN",
        observations=[("talo", 100, 100.0)],
    )
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )
    complete = _resolved_forms(
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        lemma="talo",
    )
    first_resolution = [
        replace(
            item,
            applicability=SlotApplicability.NOT_APPLICABLE,
            applicability_evidence="Canonical non-applicability assessment.",
            variants=(),
        )
        if item.slot_id == "gen_sg"
        else item
        for item in complete
    ]
    metadata = _publisher_metadata("noun_countable", lemma="talo")

    first = await publisher.publish_ready_pair_lemma(
        pair_id=first_pair.id,
        learning_rank=1,
        lemma="talo",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=first_resolution,
        corpus_profiles=_profile(),
        anchor_content=_content("talo"),
        **metadata,
    )
    second = await publisher.publish_ready_pair_lemma(
        pair_id=second_pair.id,
        learning_rank=1,
        lemma="talo",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.YKI,
        resolved_slots=complete,
        corpus_profiles=_profile(),
        anchor_content=_content("talo"),
        **metadata,
    )

    assert {item.slot_id for item in first.priorities} == {
        item.slot_id for item in second.priorities
    }
    assert "gen_sg" not in {item.slot_id for item in second.priorities}
    assert second.priorities[0].projection_signature == first.priorities[0].projection_signature
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT COUNT(*) FROM lexeme_forms WHERE lexeme_id = ? AND slot_id = 'gen_sg'",
        (first.lexeme_id,),
    ) as cursor:
        assert int((await cursor.fetchone())[0]) == 0


async def test_refreshed_evidence_cannot_mutate_published_projection(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="shopping.immutable",
        mode=Mode.YKI,
        cefr_level="A1",
    )
    fake = FakeKorpClient()
    fake.set_corpus_info("YLEN", revision="r1", size=1_000_000)
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa", 10, 10.0)],
    )
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )
    arguments = {
        "pair_id": pair.id,
        "learning_rank": 1,
        "lemma": "kauppa",
        "lemma_type": "noun_countable",
        "cefr": "A1",
        "mode": Mode.YKI,
        "resolved_slots": _noun_resolution(),
        "corpus_profiles": _profile(),
        "anchor_content": _content("kauppa"),
        **_publisher_metadata("noun_countable"),
    }
    first = await publisher.publish_ready_pair_lemma(**arguments)
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT lexeme_form_id, stage_rank, priority_score, evidence_fingerprint "
        "FROM pair_form_items WHERE pair_lemma_id = ? ORDER BY lexeme_form_id",
        (first.pair_lemma.id,),
    ) as cursor:
        frozen_before = [tuple(row) for row in await cursor.fetchall()]

    fake.set_corpus_info("YLEN", revision="r2", size=2_000_000)
    fake.set_surface_distribution(
        lemma="kauppa",
        pos="NOUN",
        corpus="YLEN",
        observations=[("kauppa-gen_sg", 500, 250.0)],
    )
    with pytest.raises(ValueError, match="published pair form projection is immutable"):
        await publisher.publish_ready_pair_lemma(**arguments)

    async with db.execute(
        "SELECT lexeme_form_id, stage_rank, priority_score, evidence_fingerprint "
        "FROM pair_form_items WHERE pair_lemma_id = ? ORDER BY lexeme_form_id",
        (first.pair_lemma.id,),
    ) as cursor:
        frozen_after = [tuple(row) for row in await cursor.fetchall()]
    assert frozen_after == frozen_before


async def test_korp_failure_still_publishes_prior_only_curriculum(inventory):
    pair = await inventory.ensure_learning_pair(
        topic_id="shopping.prior-only",
        mode=Mode.REAL_LIFE,
        cefr_level="A1",
    )
    fake = FakeKorpClient()
    fake.set_failure(TimeoutError("offline"))
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=LemmaFormCatalog.load(),
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )
    result = await publisher.publish_ready_pair_lemma(
        pair_id=pair.id,
        learning_rank=1,
        lemma="kauppa",
        lemma_type="noun_countable",
        cefr="A1",
        mode=Mode.REAL_LIFE,
        resolved_slots=_noun_resolution(),
        corpus_profiles=_profile(),
        anchor_content=_content("kauppa"),
        **_publisher_metadata("noun_countable"),
    )
    assert result.pair_lemma.state == "published"
    assert {item.evidence_status for item in result.priorities} == {"unavailable"}
    assert {item.confidence for item in result.priorities} == {0.0}


async def test_priority_cache_is_partitioned_by_level_and_mode_projection(inventory):
    fake = FakeKorpClient()
    fake.set_frequency("hei", "YLEN", 10)
    catalog = LemmaFormCatalog.load()
    publisher = FormCurriculumPublisher(
        inventory=inventory,
        catalog=catalog,
        evidence=FormFrequencyEvidenceService(korp=fake, inventory=inventory),
    )
    expected_signatures = set()
    for topic_id, cefr, mode in (
        ("projection.a1-yki", "A1", Mode.YKI),
        ("projection.b2-yki", "B2", Mode.YKI),
        ("projection.a1-real", "A1", Mode.REAL_LIFE),
    ):
        pair = await inventory.ensure_learning_pair(
            topic_id=topic_id,
            mode=mode,
            cefr_level=cefr,
        )
        result = await publisher.publish_ready_pair_lemma(
            pair_id=pair.id,
            learning_rank=1,
            lemma="hei",
            lemma_type="invariant",
            cefr=cefr,
            mode=mode,
            resolved_slots=_resolved_forms(
                lemma_type="invariant",
                cefr=cefr,
                mode=mode,
                lemma="hei",
            ),
            corpus_profiles=_profile(),
            anchor_content=_content("hei"),
            **_publisher_metadata("invariant", lemma="hei"),
        )
        expected_signatures.add(result.priorities[0].projection_signature)

    assert len(expected_signatures) == 3
    db = await inventory._ensure_db()
    async with db.execute(
        "SELECT COUNT(*), COUNT(DISTINCT projection_signature) FROM lemma_form_priorities"
    ) as cursor:
        assert tuple(await cursor.fetchone()) == (3, 3)
