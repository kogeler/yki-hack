"""Real-provider acceptance for grammar-note templates on durable cards."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from yki.config import Settings
from yki.core.models import Mode
from yki.core.morphology import NumberBehavior
from yki.core.prefetch.runtime import (
    RuntimeSupplyContentGenerator,
    RuntimeSupplyValidator,
)
from yki.core.prefetch.supply_executor import StableSequentialSupplyExecutor
from yki.core.prefetch.supply_work import SupplyCardWorkDriver
from yki.core.themes import ThemeCatalog
from yki.core.unit_quality import has_canonical_dialogue_turns
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.db.types import PairFormPublication
from yki.defaults import DEFAULT_CONTENT_POLICY_VERSION
from yki.llm.client import LLMClient
from yki.llm.schemas import (
    ConsonantGradationAssessment,
    GradationAlternation,
    LemmaTypeOutput,
    LexicalPartOfSpeech,
    LexicalRegister,
)

pytestmark = pytest.mark.live_api


@dataclass(frozen=True)
class _GrammarNoteCase:
    case_id: str
    topic_id: str
    mode: Mode
    lemma: str
    lemma_type: str
    part_of_speech: LexicalPartOfSpeech
    sense_key: str
    sense_gloss_ru: str
    lexical_register: LexicalRegister
    number_behavior: NumberBehavior
    target_form_fi: str
    form_focus: str
    target_form_register: str
    gradation: ConsonantGradationAssessment
    expected_standard_kpt: str | None
    expected_advanced_labels: tuple[str, ...]
    comparison_kind: str | None = None


def _present_gradation(
    *,
    strong_grade: str,
    weak_grade: str,
    strong_example_fi: str,
    weak_example_fi: str,
) -> ConsonantGradationAssessment:
    return ConsonantGradationAssessment(
        status="present",
        evidence_basis="full_paradigm_analysis",
        explanation="Signed full-paradigm evidence for the live grammar-note canary.",
        alternations=[
            GradationAlternation(
                strong_grade=strong_grade,
                weak_grade=weak_grade,
                strong_example_fi=strong_example_fi,
                weak_example_fi=weak_example_fi,
            )
        ],
    )


def _absent_gradation() -> ConsonantGradationAssessment:
    return ConsonantGradationAssessment(
        status="absent",
        evidence_basis="full_paradigm_analysis",
        explanation="Signed full-paradigm evidence finds no consonant gradation.",
        alternations=[],
    )


GRAMMAR_NOTE_CASES = (
    _GrammarNoteCase(
        case_id="spoken_verb_max",
        topic_id="emotions.likes_dislikes",
        mode=Mode.REAL_LIFE,
        lemma="tykätä",
        lemma_type="verb_full",
        part_of_speech=LexicalPartOfSpeech.VERB,
        sense_key="live:tykata.like",
        sense_gloss_ru="нравиться, любить",
        lexical_register=LexicalRegister.INFORMAL,
        number_behavior=NumberBehavior.NOT_APPLICABLE,
        target_form_fi="tykkään",
        form_focus="ind_pres_act_aff_1sg",
        target_form_register="informal",
        gradation=_present_gradation(
            strong_grade="kk",
            weak_grade="k",
            strong_example_fi="tykkään",
            weak_example_fi="tykätä",
        ),
        expected_standard_kpt="KPT: k → kk",
        expected_advanced_labels=(
            "Начальная форма",
            "Значение",
            "KPT",
            "Ректио",
            "Пример",
            "Литературная форма",
        ),
    ),
    _GrammarNoteCase(
        case_id="spoken_noun_max",
        topic_id="housing.apartment_search",
        mode=Mode.REAL_LIFE,
        lemma="kämppä",
        lemma_type="noun_countable",
        part_of_speech=LexicalPartOfSpeech.NOUN,
        sense_key="live:kamppa.apartment",
        sense_gloss_ru="квартира, жильё",
        lexical_register=LexicalRegister.INFORMAL,
        number_behavior=NumberBehavior.PRODUCTIVE_SINGULAR_AND_PLURAL,
        target_form_fi="kämpän",
        form_focus="gen_sg",
        target_form_register="informal",
        gradation=_present_gradation(
            strong_grade="pp",
            weak_grade="p",
            strong_example_fi="kämppä",
            weak_example_fi="kämpän",
        ),
        expected_standard_kpt="KPT: pp → p",
        expected_advanced_labels=(
            "Начальная форма",
            "Значение",
            "KPT",
            "Однокоренные слова",
            "Литературная форма",
        ),
    ),
    _GrammarNoteCase(
        case_id="spoken_comparable_adjective",
        topic_id="emotions.compliments",
        mode=Mode.REAL_LIFE,
        lemma="makee",
        lemma_type="adjective_comparable",
        part_of_speech=LexicalPartOfSpeech.ADJECTIVE,
        sense_key="live:makee.cool",
        sense_gloss_ru="классный, отличный",
        lexical_register=LexicalRegister.GENERAL_SPOKEN,
        number_behavior=NumberBehavior.NOT_APPLICABLE,
        target_form_fi="makeempi",
        form_focus="comparative",
        target_form_register="general_spoken",
        gradation=_absent_gradation(),
        expected_standard_kpt=None,
        expected_advanced_labels=(
            "Начальная форма",
            "Значение",
            "Сравнение",
            "Литературная форма",
        ),
        comparison_kind="comparable",
    ),
    _GrammarNoteCase(
        case_id="standard_noncomparable_adjective",
        topic_id="housing.furniture",
        mode=Mode.YKI,
        lemma="puinen",
        lemma_type="adjective_non_comparable",
        part_of_speech=LexicalPartOfSpeech.ADJECTIVE,
        sense_key="live:puinen.material",
        sense_gloss_ru="деревянный, сделанный из дерева",
        lexical_register=LexicalRegister.STANDARD,
        number_behavior=NumberBehavior.NOT_APPLICABLE,
        target_form_fi="puisen",
        form_focus="gen_sg",
        target_form_register="standard",
        gradation=_absent_gradation(),
        expected_standard_kpt=None,
        expected_advanced_labels=("Начальная форма", "Значение", "Сравнение"),
        comparison_kind="non_comparable",
    ),
)


async def _prepare_target(
    *,
    case: _GrammarNoteCase,
    shared: SharedInventoryRepo,
    themes: ThemeCatalog,
):
    topic = themes.get_topic(case.topic_id)
    assert topic is not None
    pair = await shared.ensure_learning_pair(
        topic_id=topic.id,
        mode=case.mode,
        cefr_level=topic.cefr,
    )
    number_evidence = (
        "The noun has productive singular and plural paradigms."
        if case.number_behavior is NumberBehavior.PRODUCTIVE_SINGULAR_AND_PLURAL
        else "Number behavior is not applicable to this part of speech."
    )
    resolution = LemmaTypeOutput(
        lemma=case.lemma,
        lemma_type=case.lemma_type,
        part_of_speech=case.part_of_speech,
        sense_key=case.sense_key,
        sense_gloss_ru=case.sense_gloss_ru,
        is_proper_name=False,
        lexical_register=case.lexical_register,
        register_evidence="The register is explicitly signed for this live content canary.",
        number_behavior=case.number_behavior,
        number_behavior_evidence=number_evidence,
        classification_evidence="The signed POS and lemma type agree with the target lexeme.",
        confidence=1.0,
    )
    lexeme = await shared.upsert_lexeme(
        lemma=case.lemma,
        lemma_type=case.lemma_type,
        source="live_grammar_note_canary",
        pos=case.part_of_speech.value,
        lexical_register=case.lexical_register.value,
        korp_pos={
            LexicalPartOfSpeech.NOUN: "N",
            LexicalPartOfSpeech.VERB: "V",
            LexicalPartOfSpeech.ADJECTIVE: "A",
        }[case.part_of_speech],
        sense_key=case.sense_key,
        paradigm_key=f"live:{case.case_id}",
        is_proper_name=False,
        number_behavior=case.number_behavior.value,
        number_behavior_evidence=number_evidence,
        gradation_status=case.gradation.status.value,
        gradation_evidence=case.gradation.model_dump(mode="json"),
        gradation_source="signed_live_canary",
    )
    catalog_signature = f"live-grammar-note:{case.case_id}"
    projection_signature = f"live-grammar-note-projection:{case.case_id}"
    form = await shared.upsert_lexeme_form(
        lexeme_id=lexeme.id,
        slot_id=case.form_focus,
        variant_key="live_canary",
        language_register=case.target_form_register,
        surface_fi=case.target_form_fi,
        morph={"signed_slot": case.form_focus},
        surface_shape="synthetic",
        components=[{"role": "lexical", "text_fi": case.target_form_fi}],
        variant_evidence={"source": "signed_live_canary"},
        min_cefr=topic.cefr,
        catalog_content_signature=catalog_signature,
    )
    reserved = await shared.reserve_pair_rank(
        pair_id=pair.id,
        learning_rank=1,
        lexeme_id=lexeme.id,
        lemma_type_resolution_json=resolution.model_dump_json(),
        expected_lexical_register=case.lexical_register.value,
    )
    items = await shared.prepare_pair_projection(
        pair_lemma_id=reserved.id,
        forms=(
            PairFormPublication(
                lexeme_form_id=form.id,
                stage="core",
                stage_rank=1,
                priority_score=1.0,
                evidence_status="signed_live_canary",
                evidence_confidence=1.0,
                is_anchor=True,
                projection_signature=projection_signature,
                ranking_policy_version="live-grammar-note-v1",
                evidence_fingerprint=case.case_id,
            ),
        ),
    )
    return await shared.hydrate_supply_target(
        pair_id=pair.id,
        pair_lemma_id=reserved.id,
        lexeme_id=lexeme.id,
        lexeme_form_id=form.id,
        learning_item_id=items[0].learning_item_id,
        lane="anchor",
        pair_rank=1,
        content_policy_version=DEFAULT_CONTENT_POLICY_VERSION,
        projection_signature=projection_signature,
    )


def _build_executor(
    *,
    settings: Settings,
    store: ServiceRepo,
    shared: SharedInventoryRepo,
    llm: LLMClient,
    themes: ThemeCatalog,
) -> StableSequentialSupplyExecutor:
    return StableSequentialSupplyExecutor(
        store=store,
        shared=shared,
        generator=RuntimeSupplyContentGenerator(
            llm=llm,
            shared=shared,
            themes=themes,
            effort=settings.reasoning_effort,
            max_tokens=settings.prefetch_unit_max_output_tokens,
        ),
        validator=RuntimeSupplyValidator(
            llm=llm,
            shared=shared,
            themes=themes,
            effort=settings.reasoning_effort,
            max_tokens=settings.prefetch_unit_max_output_tokens,
        ),
        provider=settings.llm_provider,
    )


def _assert_note_shape(case: _GrammarNoteCase, *, standard: str, advanced: str) -> None:
    assert standard != advanced
    expected_standard = [f"Начальная форма: {case.lemma}"]
    if case.expected_standard_kpt is not None:
        expected_standard.append(case.expected_standard_kpt)
    assert standard.splitlines() == expected_standard

    advanced_lines = advanced.splitlines()
    assert [line.split(":", 1)[0] for line in advanced_lines] == list(
        case.expected_advanced_labels
    )
    assert advanced_lines[1].removeprefix("Значение: ").strip()
    if case.part_of_speech is LexicalPartOfSpeech.VERB:
        rection = next(line for line in advanced_lines if line.startswith("Ректио: "))
        example = next(line for line in advanced_lines if line.startswith("Пример: "))
        assert rection.startswith(f"Ректио: {case.lemma} + ")
        assert " — " in example
    if case.part_of_speech is LexicalPartOfSpeech.NOUN:
        related_line = next(
            line for line in advanced_lines if line.startswith("Однокоренные слова: ")
        )
        related = related_line.removeprefix("Однокоренные слова: ").split(", ")
        assert 1 <= len(related) <= 4
        assert len({word.casefold() for word in related}) == len(related)
    comparison_lines = [
        line.removeprefix("Сравнение: ")
        for line in advanced_lines
        if line.startswith("Сравнение: ")
    ]
    if case.comparison_kind == "comparable":
        assert len(comparison_lines) == 1
        assert len(comparison_lines[0].split("; ")) == 2
        assert comparison_lines[0] != "не образуется"
    elif case.comparison_kind == "non_comparable":
        assert comparison_lines == ["не образуется"]
    if "Литературная форма" in case.expected_advanced_labels:
        literary = next(
            line.removeprefix("Литературная форма: ")
            for line in advanced_lines
            if line.startswith("Литературная форма: ")
        )
        assert literary and literary.casefold() != case.target_form_fi.casefold()


@pytest.mark.parametrize("case", GRAMMAR_NOTE_CASES, ids=lambda case: case.case_id)
async def test_live_grammar_note_advanced_templates_are_generated_and_persisted(
    case: _GrammarNoteCase,
    live_llm: LLMClient,
    live_settings: Settings,
    tmp_path: Path,
    track_async_repo,
):
    """Generate, independently validate, and persist one signed target card."""
    store = track_async_repo(ServiceRepo(tmp_path / "service.sqlite"))
    shared = track_async_repo(SharedInventoryRepo(tmp_path / "shared_inventory.sqlite"))
    themes = ThemeCatalog.load()
    target = await _prepare_target(case=case, shared=shared, themes=themes)
    run_id = await store.create_supply_run(
        run_kind="supply_round",
        pair_id=target.pair_id,
        lane=target.lane,
        stage="card",
        status="running",
    )
    lease_owner = f"live-grammar-note:{case.case_id}"
    acquired = await store.acquire_supply_card_work(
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
        lease_owner=lease_owner,
    )
    assert acquired.created and acquired.row is not None

    result = await SupplyCardWorkDriver(store).drive(
        acquired.row.id,
        lease_owner=lease_owner,
        executor=_build_executor(
            settings=live_settings,
            store=store,
            shared=shared,
            llm=live_llm,
            themes=themes,
        ),
        ownership_granted=True,
    )
    assert result.saved, f"card generation failed: {result.status}: {result.error_text}"

    card = (await shared.hydrate_items([target.learning_item_id]))[target.learning_item_id]
    assert has_canonical_dialogue_turns(card.content.dialogue_fi)
    assert has_canonical_dialogue_turns(card.content.dialogue_ru)
    _assert_note_shape(
        case,
        standard=card.content.grammar_note_standard,
        advanced=card.content.grammar_note_advanced,
    )
    calls = await store.find_stage_calls_for_card_work(acquired.row.id)
    assert len(calls) == 2
    assert {call.status for call in calls} == {"succeeded"}
    assert {call.actual_transport for call in calls} == {"online"}
    assert all(call.trace_id for call in calls)
    assert await store.find_batch_jobs_for_run(run_id) == []

    (tmp_path / "grammar_note_result.json").write_text(
        json.dumps(
            {
                "case_id": case.case_id,
                "dialogue_fi": card.content.dialogue_fi,
                "dialogue_ru": card.content.dialogue_ru,
                "grammar_note_standard": card.content.grammar_note_standard,
                "grammar_note_advanced": card.content.grammar_note_advanced,
                "generation_trace_id": next(
                    call.trace_id for call in calls if call.stage_key.endswith(":generate")
                ),
                "validation_trace_id": next(
                    call.trace_id for call in calls if call.stage_key.endswith(":validate")
                ),
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
