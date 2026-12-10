"""Pure projection-aware form ranking from weak surface-only Korp evidence."""

from __future__ import annotations

import math
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence

from yki.core.corpus_profiles import CorpusProfile, normalize_profiles
from yki.core.lemma_form_catalog import ALLOWED_FORM_STAGES
from yki.korp.client import CorpusSurfaceDistribution

FORM_RANKING_POLICY_VERSION = "form-rank-v1-alpha25"
FORM_RANKING_ALPHA = 25.0


@dataclass(frozen=True)
class ProjectedRealizedForm:
    lexeme_form_id: int
    slot_id: str
    surface_fi: str
    surface_shape: str
    stage: str
    catalog_order: int
    anchor_candidate: bool


@dataclass(frozen=True)
class RankedFormPriority:
    lexeme_form_id: int
    slot_id: str
    stage: str
    stage_rank: int
    catalog_order: int
    anchor_candidate: bool
    priority_score: float
    weighted_share: float
    confidence: float
    evidence_status: str
    projection_signature: str
    corpus_profile_version: str
    ranking_policy_version: str
    evidence_fingerprint: str


def rank_projected_forms(
    *,
    forms: Sequence[ProjectedRealizedForm],
    distributions: Sequence[CorpusSurfaceDistribution],
    corpus_profiles: Sequence[CorpusProfile],
    projection_signature: str,
    corpus_profile_version: str,
    evidence_fingerprint: str,
    alpha: float = FORM_RANKING_ALPHA,
) -> tuple[RankedFormPriority, ...]:
    """Rank only within curated stages using `surface_only-word-v1` evidence."""
    if not math.isfinite(alpha) or alpha <= 0:
        raise ValueError("ranking alpha must be finite and positive")
    if not forms:
        return ()
    if len({form.lexeme_form_id for form in forms}) != len(forms):
        raise ValueError("realized form IDs must be unique")
    if len({form.slot_id for form in forms}) != len(forms):
        raise ValueError("projected slot IDs must be unique")
    if any(
        form.lexeme_form_id <= 0
        or form.catalog_order <= 0
        or not form.slot_id.strip()
        or not form.surface_fi.strip()
        for form in forms
    ):
        raise ValueError("projected forms require positive IDs/order and non-empty identity")
    if any(form.stage not in ALLOWED_FORM_STAGES for form in forms):
        raise ValueError("projected form contains an unknown pedagogical stage")
    if not projection_signature or not corpus_profile_version or not evidence_fingerprint:
        raise ValueError("projection, corpus-profile, and evidence signatures are required")

    profiles = normalize_profiles(list(corpus_profiles))
    profile_weights = {profile.corpus: profile.weight for profile in profiles}
    if len({block.corpus for block in distributions}) != len(distributions):
        raise ValueError("surface distributions must use unique corpus names")
    distribution_by_corpus = {block.corpus: block for block in distributions}
    observed_blocks = {
        corpus: block
        for corpus, block in distribution_by_corpus.items()
        if corpus in profile_weights and block.status == "observed"
    }
    available_weight = sum(profile_weights[corpus] for corpus in observed_blocks)
    normalized_available_weights = (
        {corpus: profile_weights[corpus] / available_weight for corpus in observed_blocks}
        if available_weight > 0
        else {}
    )

    normalized_surface_by_form: dict[int, str | None] = {}
    surface_to_forms: defaultdict[str, list[int]] = defaultdict(list)
    for form in forms:
        normalized = _surface_key(form.surface_fi)
        if form.surface_shape == "analytic" or normalized is None:
            normalized_surface_by_form[form.lexeme_form_id] = None
            continue
        normalized_surface_by_form[form.lexeme_form_id] = normalized
        surface_to_forms[normalized].append(form.lexeme_form_id)
    ambiguous_ids = {
        form_id
        for form_ids in surface_to_forms.values()
        if len(form_ids) > 1
        for form_id in form_ids
    }
    eligible_ids = {
        form_id
        for form_id, surface in normalized_surface_by_form.items()
        if surface is not None and form_id not in ambiguous_ids
    }
    smoothing_k = len(eligible_ids)

    observed_counts: dict[tuple[int, str], int] = {}
    for corpus, block in observed_blocks.items():
        counts: defaultdict[str, int] = defaultdict(int)
        for item in block.observations:
            counts[_normalized_text(item.surface)] += item.absolute
        for form in forms:
            surface = normalized_surface_by_form[form.lexeme_form_id]
            observed_counts[(form.lexeme_form_id, corpus)] = (
                counts.get(surface, 0) if surface is not None else 0
            )

    stage_forms: defaultdict[str, list[ProjectedRealizedForm]] = defaultdict(list)
    for form in forms:
        stage_forms[form.stage].append(form)
    for stage in stage_forms:
        stage_forms[stage].sort(
            key=lambda item: (item.catalog_order, item.slot_id, item.lexeme_form_id)
        )

    result: list[RankedFormPriority] = []
    for stage in ALLOWED_FORM_STAGES:
        members = stage_forms.get(stage, [])
        if not members:
            continue
        stage_has_positive = any(
            observed_counts.get((form.lexeme_form_id, corpus), 0) > 0
            for form in members
            for corpus in observed_blocks
            if form.lexeme_form_id in eligible_ids
        )
        raw: list[tuple[ProjectedRealizedForm, float, float, str, float]] = []
        for ordinal, form in enumerate(members):
            prior = 1.0 - ordinal / max(len(members) - 1, 1)
            form_id = form.lexeme_form_id
            if normalized_surface_by_form[form_id] is None:
                raw.append((form, prior, 0.0, "unsupported_analytic", 0.0))
                continue
            if form_id in ambiguous_ids:
                raw.append((form, prior, 0.0, "ambiguous_surface", 0.0))
                continue
            if not observed_blocks:
                raw.append((form, prior, 0.0, "unavailable", 0.0))
                continue
            positive = any(
                observed_counts.get((form_id, corpus), 0) > 0 for corpus in observed_blocks
            )
            evidence_status = "observed_positive" if positive else "observed_zero"
            if smoothing_k == 0 or not stage_has_positive:
                raw.append((form, prior, 0.0, evidence_status, 0.0))
                continue
            weighted_share = 0.0
            confidence = 0.0
            for corpus, block in observed_blocks.items():
                total = int(block.sum_absolute or 0)
                count = observed_counts.get((form_id, corpus), 0)
                smoothed = (count + alpha / smoothing_k) / (total + alpha)
                weighted_share += normalized_available_weights[corpus] * smoothed
                confidence += profile_weights[corpus] * total / (total + alpha)
            raw.append((form, prior, weighted_share, evidence_status, confidence))

        max_share = max((item[2] for item in raw if item[4] > 0), default=0.0)
        scored: list[tuple[ProjectedRealizedForm, float, float, float, str]] = []
        for form, prior, weighted_share, evidence_status, confidence in raw:
            if confidence <= 0 or max_share <= 0:
                score = prior
                effective_confidence = 0.0
            else:
                frequency_component = weighted_share / max_share
                score = confidence * frequency_component + (1.0 - confidence) * prior
                effective_confidence = confidence
            scored.append((form, score, weighted_share, effective_confidence, evidence_status))
        scored.sort(
            key=lambda item: (
                -item[1],
                item[0].catalog_order,
                item[0].slot_id,
                item[0].lexeme_form_id,
            )
        )
        for stage_rank, (form, score, share, confidence, evidence_status) in enumerate(
            scored,
            start=1,
        ):
            result.append(
                RankedFormPriority(
                    lexeme_form_id=form.lexeme_form_id,
                    slot_id=form.slot_id,
                    stage=stage,
                    stage_rank=stage_rank,
                    catalog_order=form.catalog_order,
                    anchor_candidate=form.anchor_candidate,
                    priority_score=score,
                    weighted_share=share,
                    confidence=confidence,
                    evidence_status=evidence_status,
                    projection_signature=projection_signature,
                    corpus_profile_version=corpus_profile_version,
                    ranking_policy_version=FORM_RANKING_POLICY_VERSION,
                    evidence_fingerprint=evidence_fingerprint,
                )
            )
    return tuple(result)


def select_anchor(priorities: Sequence[RankedFormPriority]) -> RankedFormPriority:
    """Choose a deterministic compatible explicit anchor from ranked forms."""
    candidates = [item for item in priorities if item.anchor_candidate]
    if not candidates:
        raise ValueError("signed projection has no realized compatible anchor")
    stage_order = {stage: index for index, stage in enumerate(ALLOWED_FORM_STAGES)}
    return min(
        candidates,
        key=lambda item: (
            stage_order[item.stage],
            -item.priority_score,
            item.catalog_order,
            item.slot_id,
            item.lexeme_form_id,
        ),
    )


def _surface_key(surface: str) -> str | None:
    normalized = _normalized_text(surface)
    if not normalized or any(character.isspace() for character in normalized):
        return None
    return normalized


def _normalized_text(value: str) -> str:
    return unicodedata.normalize("NFC", value).strip().casefold()
