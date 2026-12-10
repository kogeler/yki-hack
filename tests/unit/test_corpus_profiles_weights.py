"""Tests for built-in corpus profile map and weight normalization."""

from __future__ import annotations

import pytest

from yki.core.corpus_profiles import (
    CORPUS_PURPOSES,
    CORPUS_PROFILES_BY_MODE,
    CorpusProfile,
    build_custom_profiles,
    default_corpus_profiles_for_mode,
    normalize_profiles,
)
from yki.core.models import Mode
from yki.core.prefetch.form_frequency import FormCurriculumPublisher


def test_default_profiles_cover_both_modes_and_sum_to_one():
    assert Mode.YKI in CORPUS_PROFILES_BY_MODE
    assert Mode.REAL_LIFE in CORPUS_PROFILES_BY_MODE

    for mode in (Mode.YKI, Mode.REAL_LIFE):
        profiles = default_corpus_profiles_for_mode(mode)
        assert profiles
        total_weight = sum(profile.weight for profile in profiles)
        assert abs(total_weight - 1.0) < 1e-9
        assert all(profile.purpose for profile in profiles)


def test_corpus_descriptions_state_evidence_limitations():
    assert "not a balanced contemporary corpus" in CORPUS_PURPOSES["KLK_FI_V2_2021"]
    assert "not a transcript corpus" in CORPUS_PURPOSES["OPENSUB_FI_2017"]
    assert "standard Finnish" in CORPUS_PURPOSES["YLENEWS_FI_2024_S"]


def test_build_custom_profiles_deduplicates_and_sets_equal_weights():
    profiles = build_custom_profiles(["KLK_FI_V2_2021", "KLK_FI_V2_2021", "YLENEWS_FI_2024_S"])
    assert [profile.corpus for profile in profiles] == ["KLK_FI_V2_2021", "YLENEWS_FI_2024_S"]
    assert profiles[0].weight == profiles[1].weight == 0.5


def test_normalize_profiles_rebalances_positive_weights():
    profiles = build_custom_profiles(["A", "B", "C"])
    # Force unbalanced weights and verify normalization.
    custom = [
        profiles[0].__class__(corpus="A", purpose="x", weight=2.0),
        profiles[1].__class__(corpus="B", purpose="x", weight=1.0),
        profiles[2].__class__(corpus="C", purpose="x", weight=1.0),
    ]
    normalized = normalize_profiles(custom)
    assert abs(sum(profile.weight for profile in normalized) - 1.0) < 1e-9
    assert normalized[0].weight > normalized[1].weight


@pytest.mark.parametrize("weight", [-0.1, float("nan"), float("inf")])
def test_normalize_profiles_rejects_invalid_weights(weight):
    with pytest.raises(ValueError, match="finite and non-negative"):
        normalize_profiles([CorpusProfile("A", "test", weight)])


def test_normalize_profiles_trims_names_and_rejects_ambiguous_identity():
    normalized = normalize_profiles([CorpusProfile(" A ", "test", 1.0)])
    assert normalized[0].corpus == "A"

    with pytest.raises(ValueError, match="unique corpus names"):
        normalize_profiles(
            [
                CorpusProfile(" A ", "first", 1.0),
                CorpusProfile("A", "second", 1.0),
            ]
        )
    with pytest.raises(ValueError, match="must not be empty"):
        normalize_profiles([CorpusProfile("  ", "test", 1.0)])


def test_corpus_profile_version_is_canonical_for_scoring_equivalent_profiles():
    first = [
        CorpusProfile("A", "description one", 2.0),
        CorpusProfile("B", "description two", 1.0),
    ]
    reordered = [
        CorpusProfile("B", "rewritten prose", 2.0),
        CorpusProfile("A", "also rewritten", 4.0),
    ]

    assert FormCurriculumPublisher.corpus_profile_version(
        first
    ) == FormCurriculumPublisher.corpus_profile_version(reordered)
