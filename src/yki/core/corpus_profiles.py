"""Built-in corpus profile map with per-mode purpose and weights.

This module is the single source of truth for:
1) which Korp corpora are used for each learning mode,
2) why each corpus is included,
3) how strongly each corpus influences projected-form ranking.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from yki.core.models import Mode


@dataclass(frozen=True)
class CorpusProfile:
    """Weighted corpus metadata used in projected-form ranking."""

    corpus: str
    purpose: str
    weight: float


CORPUS_PURPOSES: dict[str, str] = {
    "KLK_FI_V2_2021": (
        "Historical Finnish newspaper and periodical archive used as broad written-language "
        "evidence; it is not a balanced contemporary corpus."
    ),
    "YLENEWS_FI_2024_S": (
        "Contemporary Yle news and public-information register for practical standard Finnish."
    ),
    "OPENSUB_FI_2017": (
        "Subtitle dialogue used as a proxy for conversational exposure; translated/scripted "
        "subtitles are not a transcript corpus of spontaneous Finnish speech."
    ),
}

CORPUS_PROFILES_BY_MODE: dict[Mode, tuple[CorpusProfile, ...]] = {
    Mode.YKI: (
        CorpusProfile(
            corpus="KLK_FI_V2_2021",
            purpose=CORPUS_PURPOSES["KLK_FI_V2_2021"],
            weight=0.7,
        ),
        CorpusProfile(
            corpus="YLENEWS_FI_2024_S",
            purpose=CORPUS_PURPOSES["YLENEWS_FI_2024_S"],
            weight=0.3,
        ),
    ),
    Mode.REAL_LIFE: (
        CorpusProfile(
            corpus="OPENSUB_FI_2017",
            purpose=CORPUS_PURPOSES["OPENSUB_FI_2017"],
            weight=0.75,
        ),
        CorpusProfile(
            corpus="KLK_FI_V2_2021",
            purpose=CORPUS_PURPOSES["KLK_FI_V2_2021"],
            weight=0.25,
        ),
    ),
}


def default_corpus_profiles_for_mode(mode: Mode) -> list[CorpusProfile]:
    """Return built-in normalized corpus profiles for a mode."""
    return normalize_profiles(list(CORPUS_PROFILES_BY_MODE[mode]))


def normalize_profiles(profiles: list[CorpusProfile]) -> list[CorpusProfile]:
    """Normalize profile weights so the sum equals 1.0."""
    if not profiles:
        return []
    corpora = [profile.corpus.strip() for profile in profiles]
    if any(not corpus for corpus in corpora):
        raise ValueError("corpus profile names must not be empty")
    if len(corpora) != len(set(corpora)):
        raise ValueError("corpus profiles must use unique corpus names")
    if any(not math.isfinite(profile.weight) or profile.weight < 0 for profile in profiles):
        raise ValueError("corpus profile weights must be finite and non-negative")
    positive_sum = sum(profile.weight for profile in profiles)
    if positive_sum <= 0:
        equal_weight = 1.0 / len(profiles)
        return [
            CorpusProfile(
                corpus=corpus,
                purpose=profile.purpose,
                weight=equal_weight,
            )
            for profile, corpus in zip(profiles, corpora, strict=True)
        ]
    return [
        CorpusProfile(
            corpus=corpus,
            purpose=profile.purpose,
            weight=profile.weight / positive_sum,
        )
        for profile, corpus in zip(profiles, corpora, strict=True)
    ]


def build_custom_profiles(corpora: list[str]) -> list[CorpusProfile]:
    """Build equal-weight profiles for an explicit corpus override list."""
    normalized: list[str] = []
    seen: set[str] = set()
    for corpus in corpora:
        value = corpus.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    if not normalized:
        return []
    weight = 1.0 / len(normalized)
    return [
        CorpusProfile(
            corpus=corpus,
            purpose=CORPUS_PURPOSES.get(corpus, "Custom override corpus."),
            weight=weight,
        )
        for corpus in normalized
    ]
