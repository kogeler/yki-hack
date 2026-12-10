"""Deterministic lemma-type resolution helpers."""

from __future__ import annotations

import json
import logging
from collections import Counter

LOGGER = logging.getLogger(__name__)
LEMMA_TYPE_RESOLUTION_ATTEMPTS = 3


def advance_lemma_type_resolution(
    *,
    candidate: str,
    attempted_types: list[str],
    had_nondeterminism: bool,
) -> tuple[bool, str | None]:
    """Record one valid vote and report whether resolution can stop now."""

    attempted_types.append(candidate)
    updated_nondeterminism = had_nondeterminism or len(set(attempted_types)) > 1
    if len(attempted_types) < 2:
        return updated_nondeterminism, None
    if attempted_types.count(candidate) >= 2:
        return updated_nondeterminism, candidate
    return updated_nondeterminism, None


def choose_lemma_type_tie_break(
    *,
    valid_types: list[str],
    attempted_types: list[str],
) -> str:
    """Choose a deterministic winner from conflicting valid votes."""

    precedence = {lemma_type: index for index, lemma_type in enumerate(valid_types)}
    counts = Counter(attempted_types)
    return min(
        counts,
        key=lambda lemma_type: (
            -counts[lemma_type],
            precedence.get(lemma_type, len(precedence)),
            lemma_type,
        ),
    )


def _chosen_trace_id(
    *,
    chosen_type: str,
    attempted_types: list[str],
    attempted_trace_ids: list[str],
) -> str:
    """Return the latest non-empty trace_id recorded for the chosen lemma type."""
    for lemma_type, trace_id in zip(
        reversed(attempted_types),
        reversed(attempted_trace_ids),
        strict=False,
    ):
        if lemma_type == chosen_type and trace_id:
            return trace_id
    return ""


def chosen_stage_call_id(
    *,
    chosen_type: str,
    attempted_types: list[str],
    attempted_stage_call_ids: list[int | None],
) -> int | None:
    """Return the latest non-null stage_call_id recorded for the chosen type."""

    for lemma_type, stage_call_id in zip(
        reversed(attempted_types),
        reversed(attempted_stage_call_ids),
        strict=False,
    ):
        if lemma_type == chosen_type and stage_call_id is not None:
            return stage_call_id
    return None


async def record_lemma_type_nondeterminism(
    *,
    service_repo: object | None,
    durable_run_id: int | None,
    stage_call_id: int | None,
    stage_key: str,
    generation_attempt: int,
    lemma: str,
    attempted_types: list[str],
    attempted_trace_ids: list[str],
    chosen_type: str,
) -> None:
    """Persist nondeterminism observability on the chosen attempt, if possible."""

    if service_repo is None or durable_run_id is None or stage_call_id is None:
        return
    _create = getattr(service_repo, "create_flow_event", None)
    if _create is None:
        return
    trace_id = _chosen_trace_id(
        chosen_type=chosen_type,
        attempted_types=attempted_types,
        attempted_trace_ids=attempted_trace_ids,
    )
    try:
        await _create(
            run_id=durable_run_id,
            scope_kind="stage_call",
            scope_id=stage_call_id,
            stage_call_id=stage_call_id,
            stage_key=stage_key,
            generation_attempt=generation_attempt,
            event_kind="lemma_type_nondeterminism",
            trace_id=trace_id,
            extra_json=json.dumps(
                {
                    "lemma": lemma,
                    "attempted_types": list(attempted_types),
                    "chosen": chosen_type,
                },
                ensure_ascii=False,
            ),
        )
    except Exception:
        LOGGER.warning(
            "Failed to record lemma-type nondeterminism event run_id=%s stage_call_id=%s "
            "lemma=%s chosen=%s",
            durable_run_id,
            stage_call_id,
            lemma,
            chosen_type,
            exc_info=True,
        )


def heuristic_lemma_type(lemma: str) -> str:
    """Cheap fallback used when live lemma-type resolution fails."""
    lowered = lemma.strip().lower()
    if lowered in {"minä", "sinä", "hän", "me", "te", "he"}:
        return "pronoun_personal"
    if lowered in {"hei", "moi", "kiitos", "päivää"}:
        return "invariant"
    if lowered.endswith("sti"):
        return "adverb_comparable"
    if lowered in {"yksi", "kaksi", "kolme", "neljä", "viisi"}:
        return "numeral_cardinal"
    if lowered.endswith(("da", "dä", "la", "lä", "na", "nä", "ra", "rä", "sta", "stä", "a", "ä")):
        return "verb_full"
    return "noun_countable"
