"""Test-only live lemma-type resolver used outside the durable prefetch runtime."""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from typing import cast
from weakref import WeakKeyDictionary

from tests.llm_support import make_lexical_candidate
from yki.core.lemma_form_catalog import LemmaFormCatalog
from yki.core.lemma_type_resolution import (
    LEMMA_TYPE_RESOLUTION_ATTEMPTS,
    advance_lemma_type_resolution,
    choose_lemma_type_tie_break,
    heuristic_lemma_type,
    record_lemma_type_nondeterminism,
)
from yki.llm.client import (
    ALLOWED_LLM_TRANSPORTS,
    LLM_TRANSPORT_PROVIDER_DEFAULT,
    GoogleLLMClient,
    LLMClient,
    LLMTransport,
    OpenAILLMClient,
)
from yki.llm.codex_client import CodexLLMClient
from yki.llm.prompts import LEMMA_TYPE_SYSTEM_PROMPT, build_lemma_type_user_prompt
from yki.llm.schemas import LemmaTypeOutput
from yki.llm.trace_sink import LLMTraceSink

LOGGER = logging.getLogger(__name__)
LIVE_TRANSPORT_ALIAS = "live"
_ResolutionCacheKey = tuple[str, int, tuple[str, ...], str, str, str, str, str, str, str]
_RESOLUTION_CACHE: "WeakKeyDictionary[object, dict[_ResolutionCacheKey, LemmaTypeResolutionResult]]" = WeakKeyDictionary()


@dataclass(frozen=True)
class LemmaTypeResolutionResult:
    """Final deterministic lemma-type decision with attempt metadata."""

    lemma_type: str
    attempted_types: tuple[str, ...]
    had_nondeterminism: bool
    used_fallback: bool = False


def _llm_supports_transport_kwarg(llm: object) -> bool:
    generate = getattr(llm, "generate", None)
    if generate is None:
        return False
    try:
        signature = inspect.signature(generate)
    except (TypeError, ValueError):
        return True
    if "transport" in signature.parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )


def _normalize_resolution_transport(transport: str) -> LLMTransport:
    normalized = str(transport).strip().lower()
    if normalized == LIVE_TRANSPORT_ALIAS:
        return LLM_TRANSPORT_PROVIDER_DEFAULT
    if normalized not in ALLOWED_LLM_TRANSPORTS:
        raise ValueError(
            f"Unsupported lemma-type transport '{transport}'. Allowed: "
            f"{sorted(ALLOWED_LLM_TRANSPORTS | {LIVE_TRANSPORT_ALIAS})}"
        )
    return cast(LLMTransport, normalized)


def _transport_for_llm_call(
    *, llm: object, transport: str, normalized_transport: LLMTransport
) -> str:
    """Preserve ``live`` only for runtime LLM clients that understand it."""

    if str(transport).strip().lower() == LIVE_TRANSPORT_ALIAS and isinstance(
        llm, (OpenAILLMClient, GoogleLLMClient, CodexLLMClient)
    ):
        return LIVE_TRANSPORT_ALIAS
    return normalized_transport


async def resolve_lemma_type_with_retries(
    *,
    llm: LLMClient,
    catalog: LemmaFormCatalog,
    topic_id: str,
    topic_name: str,
    mode: str,
    lemma: str,
    cefr: str,
    effort: str,
    max_tokens: int,
    prompt_cache_key_prefix: str,
    transport: str = LLM_TRANSPORT_PROVIDER_DEFAULT,
    fallback: str | None = None,
    max_attempts: int = LEMMA_TYPE_RESOLUTION_ATTEMPTS,
    logger: logging.Logger | None = None,
    service_repo: object | None = None,
    durable_run_id: int | None = None,
    stage_call_id: int | None = None,
    stage_key: str = "",
) -> LemmaTypeResolutionResult:
    """Resolve a stable lemma type for tests that do not create durable stages."""

    logger = logger or LOGGER
    fallback_type = (fallback or heuristic_lemma_type(lemma)).strip()
    valid_types = catalog.lemma_type_definitions
    normalized_transport = _normalize_resolution_transport(transport)
    cache_key: _ResolutionCacheKey = (
        catalog.catalog_id,
        catalog.version,
        tuple(valid_types),
        topic_id,
        topic_name,
        mode,
        lemma,
        cefr,
        fallback_type,
        normalized_transport,
    )
    try:
        cached = _RESOLUTION_CACHE.get(llm, {}).get(cache_key)
    except TypeError:
        cached = None
    if cached is not None:
        logger.debug(
            "Using cached lemma-type resolution topic=%s mode=%s lemma=%s cefr=%s lemma_type=%s",
            topic_id,
            mode,
            lemma,
            cefr,
            cached.lemma_type,
        )
        return cached
    attempt_limit = max(2, int(max_attempts))
    attempted_types: list[str] = []
    attempted_trace_ids: list[str] = []
    had_nondeterminism = False
    user_prompt = build_lemma_type_user_prompt(
        candidate=make_lexical_candidate(lemma),
        topic_name=topic_name,
        topic_id=topic_id,
        mode=mode,
        cefr=cefr,
        seed_vector=[lemma],
        lemma_type_definitions=catalog.lemma_type_prompt_payload(),
        selection_rules=catalog.selection_rules_payload(),
    )

    for attempt_index in range(1, attempt_limit + 1):
        try:
            generate_kwargs = {
                "max_tokens": max_tokens,
                "effort": effort,
                "prompt_cache_key": f"{prompt_cache_key_prefix}:attempt:{attempt_index}",
            }
            if _llm_supports_transport_kwarg(llm):
                generate_kwargs["transport"] = _transport_for_llm_call(
                    llm=llm,
                    transport=transport,
                    normalized_transport=normalized_transport,
                )
            output, _ = await llm.generate(
                system_prompt=LEMMA_TYPE_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                schema=LemmaTypeOutput,
                **generate_kwargs,
            )
        except Exception:
            if attempt_index < attempt_limit:
                logger.warning(
                    "Lemma-type resolution call failed; retrying topic=%s mode=%s lemma=%s "
                    "cefr=%s attempt=%d/%d",
                    topic_id,
                    mode,
                    lemma,
                    cefr,
                    attempt_index,
                    attempt_limit,
                    exc_info=True,
                )
                continue
            logger.warning(
                "Lemma-type resolution failed; using fallback topic=%s mode=%s lemma=%s "
                "cefr=%s fallback=%s",
                topic_id,
                mode,
                lemma,
                cefr,
                fallback_type,
                exc_info=True,
            )
            break

        candidate = output.lemma_type.strip()
        if candidate not in valid_types:
            logger.warning(
                "Unknown lemma type returned by LLM during resolution topic=%s mode=%s "
                "lemma=%s cefr=%s lemma_type=%s attempt=%d/%d",
                topic_id,
                mode,
                lemma,
                cefr,
                candidate,
                attempt_index,
                attempt_limit,
            )
            continue

        attempted_trace_ids.append(LLMTraceSink.last_trace_id())
        prior_nondeterminism = had_nondeterminism
        had_nondeterminism, chosen_now = advance_lemma_type_resolution(
            candidate=candidate,
            attempted_types=attempted_types,
            had_nondeterminism=had_nondeterminism,
        )
        if had_nondeterminism and not prior_nondeterminism:
            logger.warning(
                "Non-deterministic lemma-type resolution detected; retrying topic=%s mode=%s "
                "lemma=%s cefr=%s attempts=%s",
                topic_id,
                mode,
                lemma,
                cefr,
                attempted_types,
            )
        if chosen_now is not None:
            if had_nondeterminism:
                await record_lemma_type_nondeterminism(
                    service_repo=service_repo,
                    durable_run_id=durable_run_id,
                    stage_call_id=stage_call_id,
                    stage_key=stage_key,
                    generation_attempt=len(attempted_types),
                    lemma=lemma,
                    attempted_types=attempted_types,
                    attempted_trace_ids=attempted_trace_ids,
                    chosen_type=chosen_now,
                )
            result = LemmaTypeResolutionResult(
                lemma_type=chosen_now,
                attempted_types=tuple(attempted_types),
                had_nondeterminism=had_nondeterminism,
            )
            try:
                _RESOLUTION_CACHE.setdefault(llm, {})[cache_key] = result
            except TypeError:
                pass
            return result

    if attempted_types:
        chosen = choose_lemma_type_tie_break(
            valid_types=list(valid_types),
            attempted_types=attempted_types,
        )
        if had_nondeterminism:
            logger.warning(
                "Resolved non-deterministic lemma-type via deterministic tie-break topic=%s "
                "mode=%s lemma=%s cefr=%s attempts=%s chosen=%s",
                topic_id,
                mode,
                lemma,
                cefr,
                attempted_types,
                chosen,
            )
            await record_lemma_type_nondeterminism(
                service_repo=service_repo,
                durable_run_id=durable_run_id,
                stage_call_id=stage_call_id,
                stage_key=stage_key,
                generation_attempt=len(attempted_types),
                lemma=lemma,
                attempted_types=attempted_types,
                attempted_trace_ids=attempted_trace_ids,
                chosen_type=chosen,
            )
        result = LemmaTypeResolutionResult(
            lemma_type=chosen,
            attempted_types=tuple(attempted_types),
            had_nondeterminism=had_nondeterminism,
        )
        try:
            _RESOLUTION_CACHE.setdefault(llm, {})[cache_key] = result
        except TypeError:
            pass
        return result

    return LemmaTypeResolutionResult(
        lemma_type=fallback_type,
        attempted_types=(),
        had_nondeterminism=had_nondeterminism,
        used_fallback=True,
    )
