"""Arithmetic and identity tests for pure form-rank-v1-alpha25."""

from __future__ import annotations

import pytest

from tests.learning_support import make_card_content
from yki.core.corpus_profiles import CorpusProfile
from yki.core.form_frequency import (
    FORM_RANKING_POLICY_VERSION,
    ProjectedRealizedForm,
    rank_projected_forms,
    select_anchor,
)
from yki.core.models import InventoryCardContent
from yki.core.prefetch.form_frequency import FormCurriculumPublisher
from yki.korp.client import CorpusInfo, CorpusSurfaceDistribution, SurfaceCount


def _form(
    form_id: int,
    slot: str,
    surface: str,
    *,
    stage: str = "core",
    order: int | None = None,
    anchor: bool = False,
    shape: str = "",
) -> ProjectedRealizedForm:
    return ProjectedRealizedForm(
        lexeme_form_id=form_id,
        slot_id=slot,
        surface_fi=surface,
        surface_shape=shape,
        stage=stage,
        catalog_order=order or form_id,
        anchor_candidate=anchor,
    )


def _observed(
    corpus: str,
    total: int,
    *observations: tuple[str, int],
) -> CorpusSurfaceDistribution:
    return CorpusSurfaceDistribution(
        corpus=corpus,
        status="observed",
        method="surface_only-word-v1",
        cqp_query='[lemma="x"]',
        query_pos="NOUN",
        corpus_info=CorpusInfo(corpus, "r1", 1_000_000, ("word",), ()),
        sum_absolute=total,
        sum_per_million=float(total),
        observations=tuple(
            SurfaceCount(surface, count, float(count)) for surface, count in observations
        ),
    )


def _unavailable(corpus: str) -> CorpusSurfaceDistribution:
    return CorpusSurfaceDistribution(
        corpus=corpus,
        status="unavailable",
        method="surface_only-word-v1",
        cqp_query='[lemma="x"]',
        query_pos="NOUN",
        corpus_info=None,
        sum_absolute=None,
        sum_per_million=None,
        observations=(),
        error_code="missing",
    )


def _rank(forms, evidence, profiles=None, projection="projection-a1-yki"):
    return rank_projected_forms(
        forms=forms,
        distributions=evidence,
        corpus_profiles=profiles or [CorpusProfile(corpus="YLEN", purpose="test", weight=1.0)],
        projection_signature=projection,
        corpus_profile_version="profile-v1",
        evidence_fingerprint="evidence-v1",
    )


def test_alpha25_smoothing_and_priority_arithmetic():
    ranked = _rank(
        [_form(1, "nom_sg", "kauppa"), _form(2, "gen_sg", "kaupan")],
        [_observed("YLEN", 100, ("kauppa", 75), ("kaupan", 25))],
    )
    assert [item.slot_id for item in ranked] == ["nom_sg", "gen_sg"]
    confidence = 100 / 125
    share_nom = (75 + 12.5) / 125
    share_gen = (25 + 12.5) / 125
    assert ranked[0].weighted_share == pytest.approx(share_nom)
    assert ranked[0].confidence == pytest.approx(confidence)
    assert ranked[0].priority_score == pytest.approx(1.0)
    assert ranked[1].priority_score == pytest.approx(confidence * (share_gen / share_nom))


@pytest.mark.parametrize("alpha", [float("nan"), float("inf"), 0.0, -1.0])
def test_ranking_rejects_non_finite_or_non_positive_alpha(alpha):
    with pytest.raises(ValueError, match="finite and positive"):
        rank_projected_forms(
            forms=[_form(1, "base", "x")],
            distributions=[_unavailable("YLEN")],
            corpus_profiles=[CorpusProfile("YLEN", "test", 1.0)],
            projection_signature="projection-a1-yki",
            corpus_profile_version="profile-v1",
            evidence_fingerprint="evidence-v1",
            alpha=alpha,
        )


def test_partial_corpus_coverage_renormalizes_share_but_reduces_confidence():
    forms = [_form(1, "nom_sg", "kauppa"), _form(2, "gen_sg", "kaupan")]
    profiles = [
        CorpusProfile("YLEN", "available", 0.7),
        CorpusProfile("KLK", "missing", 0.3),
    ]
    ranked = _rank(
        forms,
        [_observed("YLEN", 100, ("kauppa", 75), ("kaupan", 25)), _unavailable("KLK")],
        profiles,
    )
    assert ranked[0].weighted_share == pytest.approx((75 + 12.5) / 125)
    assert ranked[0].confidence == pytest.approx(0.7 * 100 / 125)


def test_duplicate_corpus_blocks_are_rejected():
    block = _observed("YLEN", 10, ("x", 10))
    with pytest.raises(ValueError, match="unique corpus names"):
        _rank([_form(1, "base", "x")], [block, block])


def test_casefold_equivalent_observations_are_summed_defensively():
    ranked = _rank(
        [_form(1, "base", "hei"), _form(2, "other", "moi")],
        [_observed("YLEN", 10, ("Hei", 3), ("hei", 4), ("moi", 3))],
    )
    assert ranked[0].slot_id == "base"
    assert ranked[0].weighted_share == pytest.approx((7 + 12.5) / 35)


def test_all_zero_stage_uses_catalog_prior_with_zero_confidence():
    ranked = _rank(
        [_form(1, "first", "x"), _form(2, "second", "y")],
        [_observed("YLEN", 0)],
    )
    assert [item.slot_id for item in ranked] == ["first", "second"]
    assert [item.priority_score for item in ranked] == [1.0, 0.0]
    assert all(item.confidence == 0.0 for item in ranked)
    assert all(item.evidence_status == "observed_zero" for item in ranked)


def test_syncretic_surface_marks_every_slot_ambiguous_and_keeps_both():
    ranked = _rank(
        [_form(1, "slot_a", "sama"), _form(2, "slot_b", "SAMA")],
        [_observed("YLEN", 10, ("sama", 10))],
    )
    assert [item.slot_id for item in ranked] == ["slot_a", "slot_b"]
    assert all(item.evidence_status == "ambiguous_surface" for item in ranked)
    assert all(item.confidence == 0.0 for item in ranked)


def test_analytic_form_is_unsupported_not_observed_zero():
    ranked = _rank(
        [
            _form(1, "simple", "tekee"),
            _form(2, "negative", "ei tee", shape="analytic"),
        ],
        [_observed("YLEN", 10, ("tekee", 10))],
    )
    analytic = next(item for item in ranked if item.slot_id == "negative")
    assert analytic.evidence_status == "unsupported_analytic"
    assert analytic.confidence == 0.0


def test_frequency_never_moves_a_form_across_stage_boundary():
    ranked = _rank(
        [
            _form(1, "core", "harvinainen", stage="core"),
            _form(2, "rare", "yleinen", stage="rare"),
        ],
        [_observed("YLEN", 101, ("harvinainen", 1), ("yleinen", 100))],
    )
    assert [(item.stage, item.slot_id) for item in ranked] == [
        ("core", "core"),
        ("rare", "rare"),
    ]


def test_deterministic_ties_use_catalog_order_slot_then_stable_id():
    ranked = _rank(
        [
            _form(30, "b", "b", order=2),
            _form(20, "a", "a", order=2),
            _form(10, "first", "first", order=1),
        ],
        [_unavailable("YLEN")],
    )
    assert [item.slot_id for item in ranked] == ["first", "a", "b"]


def test_priority_identity_carries_every_external_signature_dimension():
    forms = [_form(1, "base", "x", anchor=True)]
    left = _rank(forms, [_unavailable("YLEN")], projection="projection-a1-yki")
    right = _rank(forms, [_unavailable("YLEN")], projection="projection-b2-real-life")
    assert left[0].projection_signature != right[0].projection_signature
    assert left[0].corpus_profile_version == "profile-v1"
    assert left[0].ranking_policy_version == FORM_RANKING_POLICY_VERSION
    assert left[0].evidence_fingerprint == "evidence-v1"


def test_anchor_selection_uses_stage_priority_order_and_stable_ties():
    ranked = _rank(
        [
            _form(2, "rare_anchor", "rare", stage="rare", anchor=True),
            _form(1, "core_anchor", "core", stage="core", anchor=True),
        ],
        [_unavailable("YLEN")],
    )
    assert select_anchor(ranked).slot_id == "core_anchor"


def test_anchor_selection_rejects_anchorless_realization():
    ranked = _rank([_form(1, "base", "x")], [_unavailable("YLEN")])
    with pytest.raises(ValueError, match="no realized compatible anchor"):
        select_anchor(ranked)


def test_anchor_content_validation_accepts_established_dialogue_shape() -> None:
    content = InventoryCardContent(
        phrase_fi="Kauppa on suljettu.",
        phrase_ru="Магазин закрыт.",
        dialogue_fi="— Onko kauppa auki?\n— Kauppa on suljettu.",
        dialogue_ru="— Магазин открыт?\n— Магазин закрыт.",
        exercise_type="fill_blank",
        exercise_prompt="Вставь форму в полную фразу: Kauppa on ___.",
        correct_answer="Kauppa on suljettu.",
        grammar_note_standard="Начальная форма: suljettu",
        grammar_note_advanced="Начальная форма: suljettu\nЗначение: закрытый",
    )

    FormCurriculumPublisher._validate_anchor_content(content)


def test_anchor_content_validation_rejects_blank_required_field() -> None:
    valid = make_card_content(
        phrase_fi="Hei!",
        phrase_ru="Привет!",
        dialogue_fi="— Hei!\n— Moi!",
        dialogue_ru="— Привет!\n— Привет!",
        exercise_prompt="Напиши полную фразу: ___!",
        correct_answer="Hei!",
    )
    invalid = InventoryCardContent(
        phrase_fi=valid.phrase_fi,
        phrase_ru=valid.phrase_ru,
        dialogue_fi=valid.dialogue_fi,
        dialogue_ru=valid.dialogue_ru,
        exercise_type=valid.exercise_type,
        exercise_prompt="  ",
        correct_answer=valid.correct_answer,
        grammar_note_standard=valid.grammar_note_standard,
        grammar_note_advanced=valid.grammar_note_advanced,
        hints=valid.hints,
    )

    with pytest.raises(ValueError, match="quality-validated and complete"):
        FormCurriculumPublisher._validate_anchor_content(invalid)
