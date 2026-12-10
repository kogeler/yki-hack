"""Tests for deterministic lemma-type resolution."""

from __future__ import annotations

import logging

import pytest

from tests.llm_support import make_lemma_type_output
from yki.core.lemma_form_catalog import LemmaFormCatalog
from tests.lemma_type_resolution_helper import (
    LemmaTypeResolutionResult,
    resolve_lemma_type_with_retries,
)
from yki.core.lemma_type_resolution import (
    advance_lemma_type_resolution,
    choose_lemma_type_tie_break,
    heuristic_lemma_type,
    record_lemma_type_nondeterminism,
)
from yki.defaults import DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS, DEFAULT_REASONING_EFFORT
from yki.llm.client import LLM_TRANSPORT_ONLINE, LLM_TRANSPORT_PROVIDER_DEFAULT


class _SequenceLLM:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.call_log: list[dict[str, object]] = []

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema,
        *,
        max_tokens: int,
        effort: str = DEFAULT_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: str = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope=None,
        prompt_spec=None,
    ):
        _ = system_prompt, user_prompt, schema, effort, previous_response_id
        _ = thread_scope, prompt_spec
        self.call_log.append(
            {
                "max_tokens": max_tokens,
                "prompt_cache_key": prompt_cache_key,
                "transport": transport,
            }
        )
        if not self._responses:
            raise AssertionError("No fake responses left")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response, f"seq-{len(self.call_log)}"


class _FailingFlowEventStore:
    def __init__(self) -> None:
        self.calls = 0

    async def create_flow_event(self, **kwargs) -> None:
        _ = kwargs
        self.calls += 1
        raise RuntimeError("sqlite busy")


@pytest.fixture
def catalog() -> LemmaFormCatalog:
    return LemmaFormCatalog.load()


async def test_resolution_accepts_matching_second_vote_without_warning(
    catalog: LemmaFormCatalog, caplog: pytest.LogCaptureFixture
):
    llm = _SequenceLLM(
        [
            make_lemma_type_output("noun_mass", evidence="first"),
            make_lemma_type_output("noun_mass", evidence="second"),
        ]
    )

    with caplog.at_level(logging.WARNING):
        result = await resolve_lemma_type_with_retries(
            llm=llm,  # type: ignore[arg-type]
            catalog=catalog,
            topic_id="shopping.grocery_store",
            topic_name="Покупки в магазине",
            mode="yki",
            lemma="raha",
            cefr="A1",
            effort=DEFAULT_REASONING_EFFORT,
            max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
            prompt_cache_key_prefix="test:stable",
        )

    assert result == LemmaTypeResolutionResult(
        lemma_type="noun_mass",
        attempted_types=("noun_mass", "noun_mass"),
        had_nondeterminism=False,
        used_fallback=False,
    )
    assert [entry["max_tokens"] for entry in llm.call_log] == [
        DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
    ]
    assert "Non-deterministic lemma-type resolution detected" not in caplog.text


def test_advance_lemma_type_resolution_requires_second_matching_vote():
    attempted_types: list[str] = []

    had_nondeterminism, chosen = advance_lemma_type_resolution(
        candidate="noun_mass",
        attempted_types=attempted_types,
        had_nondeterminism=False,
    )
    assert had_nondeterminism is False
    assert chosen is None
    assert attempted_types == ["noun_mass"]

    had_nondeterminism, chosen = advance_lemma_type_resolution(
        candidate="noun_countable",
        attempted_types=attempted_types,
        had_nondeterminism=had_nondeterminism,
    )
    assert had_nondeterminism is True
    assert chosen is None
    assert attempted_types == ["noun_mass", "noun_countable"]

    had_nondeterminism, chosen = advance_lemma_type_resolution(
        candidate="noun_countable",
        attempted_types=attempted_types,
        had_nondeterminism=had_nondeterminism,
    )
    assert had_nondeterminism is True
    assert chosen == "noun_countable"
    assert attempted_types == ["noun_mass", "noun_countable", "noun_countable"]


def test_choose_lemma_type_tie_break_prefers_catalog_order_after_counts():
    chosen = choose_lemma_type_tie_break(
        valid_types=["noun_countable", "noun_mass", "proper_noun"],
        attempted_types=["noun_mass", "proper_noun", "noun_countable"],
    )

    assert chosen == "noun_countable"


async def test_resolution_logs_warning_and_retries_on_conflicting_votes(
    catalog: LemmaFormCatalog, caplog: pytest.LogCaptureFixture
):
    llm = _SequenceLLM(
        [
            make_lemma_type_output("noun_mass", evidence="first"),
            make_lemma_type_output("noun_countable", evidence="second"),
            make_lemma_type_output("noun_countable", evidence="third"),
        ]
    )

    with caplog.at_level(logging.WARNING):
        result = await resolve_lemma_type_with_retries(
            llm=llm,  # type: ignore[arg-type]
            catalog=catalog,
            topic_id="shopping.grocery_store",
            topic_name="Покупки в магазине",
            mode="yki",
            lemma="raha",
            cefr="A1",
            effort=DEFAULT_REASONING_EFFORT,
            max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
            prompt_cache_key_prefix="test:nondeterministic",
        )

    assert result.lemma_type == "noun_countable"
    assert result.attempted_types == ("noun_mass", "noun_countable", "noun_countable")
    assert result.had_nondeterminism is True
    assert result.used_fallback is False
    assert len(llm.call_log) == 3
    assert "Non-deterministic lemma-type resolution detected; retrying" in caplog.text


async def test_resolution_uses_catalog_order_as_deterministic_tie_break(
    catalog: LemmaFormCatalog, caplog: pytest.LogCaptureFixture
):
    llm = _SequenceLLM(
        [
            make_lemma_type_output("noun_mass", evidence="first"),
            make_lemma_type_output("noun_countable", evidence="second"),
            make_lemma_type_output("proper_noun", evidence="third"),
        ]
    )

    with caplog.at_level(logging.WARNING):
        result = await resolve_lemma_type_with_retries(
            llm=llm,  # type: ignore[arg-type]
            catalog=catalog,
            topic_id="shopping.grocery_store",
            topic_name="Покупки в магазине",
            mode="yki",
            lemma="raha",
            cefr="A1",
            effort=DEFAULT_REASONING_EFFORT,
            max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
            prompt_cache_key_prefix="test:tiebreak",
        )

    assert result.lemma_type == "noun_countable"
    assert result.had_nondeterminism is True
    assert "Resolved non-deterministic lemma-type via deterministic tie-break" in caplog.text


async def test_resolution_falls_back_when_all_attempts_fail(catalog: LemmaFormCatalog):
    llm = _SequenceLLM([RuntimeError("boom"), RuntimeError("boom"), RuntimeError("boom")])

    result = await resolve_lemma_type_with_retries(
        llm=llm,  # type: ignore[arg-type]
        catalog=catalog,
        topic_id="shopping.grocery_store",
        topic_name="Покупки в магазине",
        mode="yki",
        lemma="raha",
        cefr="A1",
        effort=DEFAULT_REASONING_EFFORT,
        max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        prompt_cache_key_prefix="test:fallback",
    )

    assert result.lemma_type == heuristic_lemma_type("raha")
    assert result.used_fallback is True


async def test_resolution_reuses_cached_non_fallback_result_for_same_inputs(
    catalog: LemmaFormCatalog,
):
    llm = _SequenceLLM(
        [
            make_lemma_type_output("noun_countable", evidence="first"),
            make_lemma_type_output("noun_countable", evidence="second"),
        ]
    )

    first = await resolve_lemma_type_with_retries(
        llm=llm,  # type: ignore[arg-type]
        catalog=catalog,
        topic_id="shopping.grocery_store",
        topic_name="Покупки в магазине",
        mode="yki",
        lemma="raha",
        cefr="A1",
        effort=DEFAULT_REASONING_EFFORT,
        max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        prompt_cache_key_prefix="test:cache:first",
    )
    second = await resolve_lemma_type_with_retries(
        llm=llm,  # type: ignore[arg-type]
        catalog=catalog,
        topic_id="shopping.grocery_store",
        topic_name="Покупки в магазине",
        mode="yki",
        lemma="raha",
        cefr="A1",
        effort=DEFAULT_REASONING_EFFORT,
        max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        prompt_cache_key_prefix="test:cache:second",
    )

    assert first == second
    assert len(llm.call_log) == 2


async def test_record_lemma_type_nondeterminism_is_best_effort_on_write_error(
    caplog: pytest.LogCaptureFixture,
):
    store = _FailingFlowEventStore()

    with caplog.at_level(logging.WARNING, logger="yki.core.lemma_type_resolution"):
        await record_lemma_type_nondeterminism(
            service_repo=store,
            durable_run_id=1,
            stage_call_id=10,
            stage_key="lemma_type_resolve:olla",
            generation_attempt=3,
            lemma="olla",
            attempted_types=["verb_full", "noun_countable", "verb_full"],
            attempted_trace_ids=["tr-1", "tr-2", "tr-3"],
            chosen_type="verb_full",
        )

    assert store.calls == 1
    assert "Failed to record lemma-type nondeterminism event" in caplog.text


async def test_resolution_maps_live_transport_alias_to_provider_default(catalog: LemmaFormCatalog):
    llm = _SequenceLLM(
        [
            make_lemma_type_output("noun_countable", evidence="first"),
            make_lemma_type_output("noun_countable", evidence="second"),
        ]
    )

    await resolve_lemma_type_with_retries(
        llm=llm,  # type: ignore[arg-type]
        catalog=catalog,
        topic_id="shopping.grocery_store",
        topic_name="Покупки в магазине",
        mode="yki",
        lemma="raha",
        cefr="A1",
        effort=DEFAULT_REASONING_EFFORT,
        max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        prompt_cache_key_prefix="test:transport:live",
        transport="live",
    )

    assert [entry["transport"] for entry in llm.call_log] == [
        LLM_TRANSPORT_PROVIDER_DEFAULT,
        LLM_TRANSPORT_PROVIDER_DEFAULT,
    ]


async def test_resolution_cache_is_scoped_by_transport(catalog: LemmaFormCatalog):
    llm = _SequenceLLM(
        [
            make_lemma_type_output("noun_countable", evidence="first-online"),
            make_lemma_type_output("noun_countable", evidence="second-online"),
            make_lemma_type_output("noun_countable", evidence="first-default"),
            make_lemma_type_output("noun_countable", evidence="second-default"),
        ]
    )

    await resolve_lemma_type_with_retries(
        llm=llm,  # type: ignore[arg-type]
        catalog=catalog,
        topic_id="shopping.grocery_store",
        topic_name="Покупки в магазине",
        mode="yki",
        lemma="raha",
        cefr="A1",
        effort=DEFAULT_REASONING_EFFORT,
        max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        prompt_cache_key_prefix="test:transport:online",
        transport=LLM_TRANSPORT_ONLINE,
    )
    await resolve_lemma_type_with_retries(
        llm=llm,  # type: ignore[arg-type]
        catalog=catalog,
        topic_id="shopping.grocery_store",
        topic_name="Покупки в магазине",
        mode="yki",
        lemma="raha",
        cefr="A1",
        effort=DEFAULT_REASONING_EFFORT,
        max_tokens=DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
        prompt_cache_key_prefix="test:transport:default",
        transport=LLM_TRANSPORT_PROVIDER_DEFAULT,
    )

    assert len(llm.call_log) == 4
    assert [entry["transport"] for entry in llm.call_log] == [
        LLM_TRANSPORT_ONLINE,
        LLM_TRANSPORT_ONLINE,
        LLM_TRANSPORT_PROVIDER_DEFAULT,
        LLM_TRANSPORT_PROVIDER_DEFAULT,
    ]
