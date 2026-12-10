"""Canonical strict LLM-output fixtures shared by offline tests."""

from __future__ import annotations

from yki.llm.schemas import (
    ConsonantGradationAssessment,
    FeedbackOutput,
    GradationAlternation,
    LearningUnitOutput,
    LexicalCandidate,
    LexicalPartOfSpeech,
    LexicalRegister,
    LemmaFormComponent,
    LemmaFormVariant,
    LemmaFormsOutput,
    LemmaSlotResult,
    LemmaTypeOutput,
    TopicSeedsOutput,
)


def make_gradation_assessment(
    status: str = "absent",
) -> ConsonantGradationAssessment:
    present = status == "present"
    return ConsonantGradationAssessment(
        status=status,
        evidence_basis=(
            "not_applicable" if status == "not_applicable" else "full_paradigm_analysis"
        ),
        explanation="Тестовая оценка чередования полной парадигмы.",
        alternations=(
            [
                GradationAlternation(
                    strong_grade="kk",
                    weak_grade="k",
                    strong_example_fi="pankki",
                    weak_example_fi="pankin",
                )
            ]
            if present
            else []
        ),
    )


def make_learning_unit(
    *,
    lemma: str = "hei",
    form: str | None = None,
) -> LearningUnitOutput:
    target_form = form or lemma
    return LearningUnitOutput(
        dialogue_fi=f"— {target_form}!\n— Moi!",
        dialogue_ru="— Привет!\n— Привет!",
        target_lemma=lemma,
        target_form_fi=target_form,
        form_focus="base",
        target_phrase_fi=f"{target_form}!",
        target_phrase_ru="Привет!",
        grammar_note_standard=f"Начальная форма: {lemma}",
        grammar_note_advanced=f"Начальная форма: {lemma}\nЗначение: тестовое значение",
        exercise_type="fill_blank",
        exercise_prompt="Вставь нужную форму: ___!",
        correct_answer=target_form,
        hints=[],
    )


def make_correct_feedback() -> FeedbackOutput:
    return FeedbackOutput(
        is_correct=True,
        correction="",
        explanation_ru="",
    )


def make_lexical_candidate(
    lemma: str,
    *,
    part_of_speech: LexicalPartOfSpeech = LexicalPartOfSpeech.NOUN,
) -> LexicalCandidate:
    return LexicalCandidate(
        lemma=lemma,
        part_of_speech=part_of_speech,
        sense_gloss_ru=f"Тестовое значение: {lemma}",
        sense_key_proposal=f"test:{lemma.casefold()}",
        is_proper_name=False,
        lexical_register=LexicalRegister.BOTH,
        register_evidence="Нейтральная тестовая лексема.",
        topic_fit="Соответствует тестовой теме.",
        confidence=0.9,
    )


def make_topic_seeds(*lemmas: str) -> TopicSeedsOutput:
    return TopicSeedsOutput(candidates=[make_lexical_candidate(lemma) for lemma in lemmas])


def make_lemma_type_output(
    lemma_type: str,
    *,
    lemma: str = "raha",
    evidence: str = "Тестовая классификация.",
    lexical_register: LexicalRegister = LexicalRegister.STANDARD,
) -> LemmaTypeOutput:
    part_of_speech = {
        "noun_countable": LexicalPartOfSpeech.NOUN,
        "noun_mass": LexicalPartOfSpeech.NOUN,
        "noun_plural_only": LexicalPartOfSpeech.NOUN,
        "proper_noun": LexicalPartOfSpeech.NOUN,
        "adjective_non_comparable": LexicalPartOfSpeech.ADJECTIVE,
        "adjective_comparable": LexicalPartOfSpeech.ADJECTIVE,
        "verb_full": LexicalPartOfSpeech.VERB,
        "pronoun_nominal": LexicalPartOfSpeech.PRONOUN,
        "pronoun_personal": LexicalPartOfSpeech.PRONOUN,
        "numeral_cardinal": LexicalPartOfSpeech.NUMERAL,
        "numeral_ordinal": LexicalPartOfSpeech.NUMERAL,
        "adverb_comparable": LexicalPartOfSpeech.ADVERB,
        "invariant": LexicalPartOfSpeech.PARTICLE,
    }.get(lemma_type, LexicalPartOfSpeech.UNKNOWN)
    number_behavior = {
        "noun_countable": "productive_singular_and_plural",
        "noun_mass": "singular_dominant",
        "noun_plural_only": "plural_only",
        "proper_noun": "singular_dominant",
    }.get(lemma_type, "not_applicable")
    return LemmaTypeOutput(
        lemma=lemma,
        lemma_type=lemma_type,
        part_of_speech=part_of_speech,
        sense_key=f"test:{lemma.casefold()}",
        sense_gloss_ru=f"Тестовое значение: {lemma}",
        is_proper_name=lemma_type == "proper_noun",
        lexical_register=lexical_register,
        register_evidence="Тестовое свидетельство регистра.",
        number_behavior=number_behavior,
        number_behavior_evidence="Тестовое свидетельство поведения числа.",
        classification_evidence=evidence,
        confidence=0.9,
    )


def make_lemma_forms(
    lemma: str,
    lemma_type: str,
    forms: list[tuple[str, str]],
    *,
    omitted_slot_ids: list[str] | None = None,
) -> LemmaFormsOutput:
    omissions = omitted_slot_ids or []
    gradation_not_applicable = lemma_type == "invariant"
    return LemmaFormsOutput(
        lemma=lemma,
        lemma_type=lemma_type,
        slot_results=[
            LemmaSlotResult(
                slot_id=slot_id,
                applicability="applicable",
                applicability_evidence="Тестовая применимость.",
                variants=[
                    LemmaFormVariant(
                        variant_key="canonical",
                        language_register="standard",
                        form_fi=form_fi,
                        surface_shape="synthetic",
                        components=[LemmaFormComponent(role="lexical", text_fi=form_fi)],
                    )
                ],
            )
            for slot_id, form_fi in forms
        ]
        + [
            LemmaSlotResult(
                slot_id=slot_id,
                applicability="not_applicable",
                applicability_evidence="Тестовая неприменимость.",
                variants=[],
            )
            for slot_id in omissions
        ],
        consonant_gradation=ConsonantGradationAssessment(
            status="not_applicable" if gradation_not_applicable else "absent",
            evidence_basis=(
                "not_applicable" if gradation_not_applicable else "full_paradigm_analysis"
            ),
            explanation=(
                "Для неизменяемой лексемы градация неприменима."
                if gradation_not_applicable
                else "Тестовая оценка полной парадигмы."
            ),
            alternations=[],
        ),
    )
