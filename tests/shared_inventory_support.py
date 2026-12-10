"""Explicit target-schema metadata builders for shared-inventory tests."""

from __future__ import annotations

import json
from collections.abc import Mapping

from yki.db.types import LexemeRecord
from yki.llm.schemas import LemmaTypeOutput


def lemma_type_resolution_json(
    lexeme: LexemeRecord,
    *,
    sense_gloss_ru: str | None = None,
    register_evidence: str = "Deterministic test register evidence.",
    classification_evidence: str = "Deterministic test classification evidence.",
    confidence: float = 0.9,
    overrides: Mapping[str, object] | None = None,
) -> str:
    """Build a complete, strict lemma-type checkpoint for one stored lexeme."""
    payload: dict[str, object] = {
        "lemma": lexeme.lemma_display,
        "lemma_type": lexeme.lemma_type,
        "part_of_speech": lexeme.pos,
        "sense_key": lexeme.sense_key,
        "sense_gloss_ru": (
            sense_gloss_ru
            if sense_gloss_ru is not None
            else f"Тестовое значение: {lexeme.lemma_display}"
        ),
        "is_proper_name": lexeme.is_proper_name,
        "lexical_register": lexeme.lexical_register,
        "register_evidence": register_evidence,
        "number_behavior": lexeme.number_behavior,
        "number_behavior_evidence": lexeme.number_behavior_evidence,
        "classification_evidence": classification_evidence,
        "confidence": confidence,
    }
    if overrides is not None:
        payload.update(overrides)
    resolved = LemmaTypeOutput.model_validate(payload)
    return json.dumps(
        resolved.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def lexeme_metadata(
    lemma_type: str,
    *,
    has_consonant_gradation: bool = False,
    sense_key: str | None = None,
    paradigm_key: str | None = None,
    number_behavior_evidence: str = "Explicit deterministic test evidence.",
) -> dict[str, object]:
    pos = {
        "noun_countable": "noun",
        "noun_mass": "noun",
        "noun_plural_only": "noun",
        "proper_noun": "noun",
        "adjective_non_comparable": "adjective",
        "adjective_comparable": "adjective",
        "verb_full": "verb",
        "pronoun_nominal": "pronoun",
        "pronoun_personal": "pronoun",
        "numeral_cardinal": "numeral",
        "numeral_ordinal": "numeral",
        "adverb_comparable": "adverb",
        "invariant": "particle",
    }[lemma_type]
    korp_pos = {
        "noun": "N",
        "adjective": "A",
        "verb": "V",
        "pronoun": "Pron",
        "numeral": "Num",
        "adverb": "Adv",
        "particle": "",
    }[pos]
    number_behavior = {
        "noun_countable": "productive_singular_and_plural",
        "noun_mass": "singular_dominant",
        "noun_plural_only": "plural_only",
        "proper_noun": "singular_dominant",
    }.get(lemma_type, "not_applicable")
    gradation_status = (
        "not_applicable"
        if lemma_type == "invariant"
        else "present"
        if has_consonant_gradation
        else "absent"
    )
    return {
        "pos": pos,
        "korp_pos": korp_pos,
        "sense_key": sense_key or f"test:{lemma_type}",
        "paradigm_key": paradigm_key or f"test-v3:{lemma_type}",
        "is_proper_name": lemma_type == "proper_noun",
        "number_behavior": number_behavior,
        "number_behavior_evidence": number_behavior_evidence,
        "gradation_status": gradation_status,
        "gradation_evidence": {
            "status": gradation_status,
            "evidence_basis": (
                "not_applicable"
                if gradation_status == "not_applicable"
                else "full_paradigm_analysis"
            ),
            "explanation": "Deterministic test gradation assessment.",
            "alternations": (
                [
                    {
                        "strong_grade": "kk",
                        "weak_grade": "k",
                        "strong_example_fi": "pankki",
                        "weak_example_fi": "pankin",
                    }
                ]
                if gradation_status == "present"
                else []
            ),
        },
        "gradation_source": "deterministic_test_fixture",
    }


def form_metadata(
    surface_fi: str,
    *,
    surface_shape: str = "synthetic",
    component_roles: tuple[str, ...] = ("lexical",),
    variant_key: str = "canonical",
    language_register: str = "standard",
) -> dict[str, object]:
    tokens = surface_fi.split()
    if len(tokens) != len(component_roles):
        raise ValueError("test form surface token count must match component roles")
    return {
        "variant_key": variant_key,
        "language_register": language_register,
        "surface_shape": surface_shape,
        "components": [
            {"role": role, "text_fi": token}
            for role, token in zip(component_roles, tokens, strict=True)
        ],
        "variant_evidence": {"source": "deterministic_test_fixture"},
    }
