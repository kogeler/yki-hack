"""Unit tests for the source-backed v3 Finnish lemma-form catalog."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from yki.core.lemma_form_catalog import (
    ALLOWED_COMPONENT_ROLES,
    ALLOWED_FORM_STAGES,
    ALLOWED_VARIANT_REGISTERS,
    CEFR_LEVEL_ORDER,
    LemmaFormCatalog,
)
from yki.core.morphology import (
    ConsonantGradationPolicy,
    ConsonantGradationStatus,
    validate_consonant_gradation_policy,
)

CATALOG_PATH = Path(__file__).resolve().parents[2] / "content" / "lemma_form_catalog.yml"


@pytest.fixture(scope="module")
def catalog() -> LemmaFormCatalog:
    return LemmaFormCatalog.load(CATALOG_PATH)


def _catalog_payload() -> dict[str, object]:
    payload = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _write_catalog(tmp_path: Path, payload: dict[str, object]) -> Path:
    path = tmp_path / "lemma_form_catalog.yml"
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def test_loads_source_backed_v3_catalog(catalog: LemmaFormCatalog):
    assert catalog.version == 3
    assert catalog.catalog_id == "cefr_yki_lemma_form_catalog"
    assert catalog.review_status == {
        "linguistic_pre_review": "completed_2026-08-25",
        "finnish_reviewer": "pending",
        "gold_fixtures": "pending_human_review",
    }
    assert len(catalog.sources) == 14
    assert len(catalog.review_policies) == 16
    assert set(catalog.lemma_forms) == set(catalog.lemma_type_definitions)
    assert len(catalog.catalog_content_signature) == 64


def test_catalog_contains_exactly_287_unique_active_slots(catalog: LemmaFormCatalog):
    assert sum(len(forms) for forms in catalog.lemma_forms.values()) == 287
    assert len(catalog.audit_rows()) == 287
    for lemma_type, forms in catalog.lemma_forms.items():
        slot_ids = [slot.id for slot in forms]
        assert len(slot_ids) == len(set(slot_ids)), lemma_type


def test_required_cumulative_projection_counts(catalog: LemmaFormCatalog):
    expected = {
        "noun_countable": (10, 18, 22, 23),
        "noun_mass": (9, 9, 11, 12),
        "noun_plural_only": (9, 9, 11, 11),
        "proper_noun": (9, 9, 11, 11),
        "adjective_non_comparable": (10, 18, 22, 25),
        "adjective_comparable": (10, 20, 25, 29),
        "verb_full": (15, 51, 79, 101),
        "pronoun_nominal": (10, 18, 22, 23),
        "pronoun_personal": (10, 10, 12, 12),
        "numeral_cardinal": (3, 9, 11, 11),
        "numeral_ordinal": (10, 18, 22, 25),
        "adverb_comparable": (1, 2, 3, 3),
        "invariant": (1, 1, 1, 1),
    }
    for lemma_type, counts in expected.items():
        assert (
            tuple(
                catalog.get_projection(lemma_type, level, "yki").desired_count
                for level in CEFR_LEVEL_ORDER
            )
            == counts
        )


def test_verb_progression_adds_active_compound_tenses_before_later_forms(
    catalog: LemmaFormCatalog,
):
    a2 = catalog.get_projection("verb_full", "A2", "yki").slot_ids
    b1 = catalog.get_projection("verb_full", "B1", "yki").slot_ids
    b2 = catalog.get_projection("verb_full", "B2", "yki").slot_ids

    assert "ind_perf_act_aff_1sg" in a2
    assert "ind_perf_act_neg_3pl" in a2
    assert a2.index("ind_perf_act_aff_1sg") < a2.index("pass_pres_aff")
    assert "ind_plup_act_aff_1sg" in b1
    assert "ind_plup_act_neg_3pl" in b1
    assert b1.index("ind_plup_act_aff_1sg") < b1.index("pass_cond_aff")
    assert "cond_perf_act_aff_1sg" in b2
    assert "cond_perf_act_neg_3pl" in b2
    assert b2.index("cond_perf_act_aff_1sg") < b2.index("pass_perf_aff")


def test_underspecified_or_derivational_v2_slots_are_removed(catalog: LemmaFormCatalog):
    active = {
        f"{lemma_type}:{slot.id}"
        for lemma_type, slots in catalog.lemma_forms.items()
        for slot in slots
    }
    removed = {str(item["identity"]) for item in catalog.removed_slots}
    assert {
        "verb_full:inf4_minen",
        "verb_full:inf1_long_tra_poss",
        "noun_countable:com_pl",
        "noun_countable:ins_pl",
        "noun_plural_only:com_pl",
        "noun_plural_only:ins_pl",
    }.issubset(removed)
    assert active.isdisjoint(removed)


def test_canonical_standard_variants_remain_available_in_both_modes(
    catalog: LemmaFormCatalog,
):
    for lemma_type in catalog.lemma_forms:
        for level in CEFR_LEVEL_ORDER:
            yki = catalog.get_projection(lemma_type, level, "yki")
            real_life = catalog.get_projection(lemma_type, level, "real_life")
            assert yki.slot_ids == real_life.slot_ids
            for slot in yki.forms:
                identities = {
                    (variant.variant_key, variant.language_register)
                    for variant in slot.variants_for_mode("yki")
                }
                assert ("canonical", "standard") in identities


def test_every_projection_has_one_core_anchor(catalog: LemmaFormCatalog):
    for lemma_type in catalog.lemma_forms:
        for level in CEFR_LEVEL_ORDER:
            for mode in ("yki", "real_life"):
                projection = catalog.get_projection(lemma_type, level, mode)
                assert len(projection.anchor_candidates) == 1
                assert projection.anchor_candidates[0].stage == "core"


def test_prompt_payload_exposes_only_realization_relevant_contract(
    catalog: LemmaFormCatalog,
):
    projection = catalog.get_projection("verb_full", "A2", "real_life")
    prompt = projection.to_prompt_dict()
    assert prompt["lemma_type"] == "verb_full"
    assert prompt["gradation_policy"] == "assess_full_paradigm"
    assert len(prompt["target_slots"]) == 51
    slot = next(
        item for item in prompt["target_slots"] if item["slot_id"] == "ind_perf_act_neg_1sg"
    )
    assert slot == {
        "slot_id": "ind_perf_act_neg_1sg",
        "morph": {
            "verb_form": "finite",
            "mood": "indicative",
            "tense": "perfect",
            "voice": "active",
            "polarity": "negative",
            "person": "1",
            "number": "singular",
        },
        "surface_shape": "analytic",
        "component_roles": [
            "negative_verb",
            "auxiliary_connegative",
            "lexical_past_participle",
        ],
        "variants": [{"variant_key": "canonical", "language_register": "standard"}],
        "allow_rare_but_valid": False,
    }


def test_every_active_slot_has_sources_and_rationale(
    catalog: LemmaFormCatalog,
):
    rows = catalog.audit_rows()
    assert len(rows) == sum(len(forms) for forms in catalog.lemma_forms.values())
    for row in rows:
        assert row["source_ids"]
        assert set(row["source_ids"]).issubset(catalog.sources)
        assert row["review_policy"] in catalog.review_policies
        assert row["reviewer_status"] == "pending"


def test_rare_forms_explicitly_allow_rare_but_valid_resolution(
    catalog: LemmaFormCatalog,
):
    verb = catalog.get_projection("verb_full", "B2", "yki")
    for slot in verb.forms:
        if slot.stage == "rare":
            assert slot.allow_rare_but_valid


def test_lemma_type_definitions_are_source_backed_and_publishability_is_explicit(
    catalog: LemmaFormCatalog,
):
    for definition in catalog.lemma_type_definitions.values():
        assert definition.source_ids
        assert set(definition.source_ids).issubset(catalog.sources)
    assert catalog.lemma_type_definitions["proper_noun"].publishable is False
    assert (
        catalog.lemma_type_definitions["noun_countable"].number_behavior
        == "productive_singular_and_plural"
    )
    assert catalog.lemma_type_definitions["noun_mass"].number_behavior == "singular_dominant"
    assert all(
        definition.gradation_policy == "assess_full_paradigm"
        for lemma_type, definition in catalog.lemma_type_definitions.items()
        if lemma_type != "invariant"
    )
    assert catalog.lemma_type_definitions["invariant"].gradation_policy == "not_applicable"
    assert not any("tie toward noun_countable" in rule for rule in catalog.selection_rules)


def test_gradation_policy_distinguishes_inflecting_and_invariant_lemma_types():
    validate_consonant_gradation_policy(
        policy=ConsonantGradationPolicy.ASSESS_FULL_PARADIGM,
        status=ConsonantGradationStatus.ABSENT,
    )
    validate_consonant_gradation_policy(
        policy=ConsonantGradationPolicy.NOT_APPLICABLE,
        status=ConsonantGradationStatus.NOT_APPLICABLE,
    )
    with pytest.raises(ValueError, match="non-inflecting"):
        validate_consonant_gradation_policy(
            policy=ConsonantGradationPolicy.NOT_APPLICABLE,
            status=ConsonantGradationStatus.ABSENT,
        )
    with pytest.raises(ValueError, match="full-paradigm"):
        validate_consonant_gradation_policy(
            policy=ConsonantGradationPolicy.ASSESS_FULL_PARADIGM,
            status=ConsonantGradationStatus.NOT_APPLICABLE,
        )


def test_catalog_and_projection_signatures_cover_v3_policy(catalog: LemmaFormCatalog):
    assert LemmaFormCatalog.load(CATALOG_PATH).catalog_content_signature == (
        catalog.catalog_content_signature
    )
    assert catalog.durable_projection_signature("A1", "yki") != (
        catalog.durable_projection_signature("A1", "real_life")
    )
    assert catalog.durable_projection_signature("A1", "yki") != (
        catalog.durable_projection_signature("B2", "yki")
    )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda payload: payload.update(version=2), "expected 3"),
        (lambda payload: payload.update(version="3"), "must define integer version"),
        (
            lambda payload: payload.update(selection_rules="not-a-list"),
            "selection_rules must be a non-empty list",
        ),
        (
            lambda payload: payload["source_registry"]["visk_infinitives"].update(
                url="http://unsafe.example"
            ),
            "must use HTTPS",
        ),
        (
            lambda payload: payload["slot_review_policies"]["verb_present"].update(
                source_ids=["missing"]
            ),
            "unknown sources",
        ),
        (
            lambda payload: payload["lemma_type_definitions"]["invariant"].update(
                gradation_policy="unknown"
            ),
            "invalid gradation_policy",
        ),
        (
            lambda payload: payload["lemma_type_definitions"]["proper_noun"].update(
                publishable="false"
            ),
            "must define boolean publishable",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(
                surface_shape="multiword"
            ),
            "Invalid surface_shape",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(
                component_roles=["negative_verb"]
            ),
            "one lexical component",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(
                variants=[
                    {
                        "variant_key": "canonical",
                        "language_register": "standard",
                        "modes": ["yki"],
                    }
                ]
            ),
            "canonical standard in both modes",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(
                allow_rare_but_valid=True
            ),
            "Only rare slots",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(
                allow_rare_but_valid="false"
            ),
            "must define boolean allow_rare_but_valid",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(
                morph={"part_of_speech": 1}
            ),
            "morph keys and values must be strings",
        ),
        (
            lambda payload: payload["lemma_forms"]["invariant"][0].update(anchor_candidate=False),
            "exactly one anchor candidate",
        ),
    ],
)
def test_rejects_invalid_v3_catalog(
    tmp_path: Path,
    mutation,
    message: str,
):
    payload = deepcopy(_catalog_payload())
    mutation(payload)
    with pytest.raises(ValueError, match=message):
        LemmaFormCatalog.load(_write_catalog(tmp_path, payload))


def test_rejects_unknown_projection_coordinates(catalog: LemmaFormCatalog):
    with pytest.raises(KeyError, match="Unknown catalog CEFR level"):
        catalog.get_projection("verb_full", "C3", "yki")
    with pytest.raises(ValueError, match="Unknown projection mode"):
        catalog.get_projection("verb_full", "A1", "unknown")
    with pytest.raises(KeyError, match="Unknown lemma type"):
        catalog.get_projection("unknown", "A1", "yki")


def test_allowed_vocabularies_match_target_contract():
    assert ALLOWED_FORM_STAGES == ("core", "common", "secondary", "rare")
    assert ALLOWED_VARIANT_REGISTERS == {
        "standard",
        "general_spoken",
        "informal",
        "formal",
        "regional",
    }
    assert "lexical_past_participle" in ALLOWED_COMPONENT_ROLES
