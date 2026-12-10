"""Live integration tests for Kielipankki Korp API.

These tests perform real HTTP calls.
Even though they do not use the LLM directly, live runs still require an explicit
`YKI_LLM_PROVIDER` selection so the whole live suite stays deterministic.
Run with:
    make live LIVE_PROVIDER=codex LIVE_NODEIDS=tests/live/test_korp_client_live.py
"""

from __future__ import annotations

import logging

import pytest

from yki.core.corpus_profiles import default_corpus_profiles_for_mode
from yki.core.lemma_form_catalog import LemmaFormCatalog
from yki.core.models import Mode
from yki.config import Settings
from yki.korp.client import FREQUENCY_STRATEGY_QUERY_HITS, HttpKorpClient

# Source corpora from the runtime profile map instead of local literals so a
# corpus-name drift in default_corpus_profiles_for_mode() is caught by the live
# Korp canary, preserving the LT15 runtime-default profile requirement.
_YKI_CORPORA = [profile.corpus for profile in default_corpus_profiles_for_mode(Mode.YKI)]
_REAL_LIFE_CORPORA = [
    profile.corpus for profile in default_corpus_profiles_for_mode(Mode.REAL_LIFE)
]
# Unique corpora across both modes, order-preserving: covers KLK_FI_V2_2021,
# YLENEWS_FI_2024_S and OPENSUB_FI_2017.
_ALL_RUNTIME_CORPORA = list(dict.fromkeys(_YKI_CORPORA + _REAL_LIFE_CORPORA))
_FIRST_CORPUS_BY_MODE = {
    "yki": _YKI_CORPORA[0],
    "real_life": _REAL_LIFE_CORPORA[0],
}

pytestmark = [
    pytest.mark.live_api,
]


# Use a moderately-frequent lemma that lets command=count return within the
# production client timeout, exercising the exact runtime parser/fallback path.
_COUNT_PROBE_LEMMA = "kauppa"


@pytest.fixture(scope="module")
def korp_client(live_settings: Settings) -> HttpKorpClient:
    return HttpKorpClient(
        base_url=live_settings.korp_base_url,
        frequency_strategy=live_settings.korp_frequency_strategy,
    )


@pytest.fixture(scope="module")
def korp_query_hits_client(live_settings: Settings) -> HttpKorpClient:
    return HttpKorpClient(
        base_url=live_settings.korp_base_url,
        frequency_strategy=FREQUENCY_STRATEGY_QUERY_HITS,
    )


@pytest.mark.parametrize("corpus", _ALL_RUNTIME_CORPORA)
async def test_live_word_frequencies_single_lemma(korp_client: HttpKorpClient, corpus: str):
    results = await korp_client.word_frequencies(
        cqp_query=f'[lemma="{_COUNT_PROBE_LEMMA}"]',
        corpora=[corpus],
        groupby="lemma",
    )

    assert len(results) == 1
    assert results[0].lemma == _COUNT_PROBE_LEMMA
    assert results[0].corpus == corpus
    assert results[0].frequency > 0


async def test_live_query_hits_single_lemma_returns_positive(
    korp_query_hits_client: HttpKorpClient,
):
    """Live canary for the explicit query.hits frequency strategy (command=query + hits)."""
    corpus = _FIRST_CORPUS_BY_MODE["yki"]
    results = await korp_query_hits_client.word_frequencies(
        cqp_query='[lemma="olla"]',
        corpora=[corpus],
        groupby="lemma",
    )

    assert len(results) == 1
    assert results[0].lemma == "olla"
    assert results[0].corpus == corpus
    assert results[0].frequency > 0


async def test_live_korp_kauppa_surface_distribution_is_internally_consistent(
    korp_client: HttpKorpClient,
):
    """Canary for the production grouped-by-word evidence shape."""
    noun_pos = LemmaFormCatalog.load().lemma_type_definitions["noun_countable"].korp_pos
    assert noun_pos
    distribution = await korp_client.lemma_surface_distribution(
        lemma="kauppa",
        corpora=[_FIRST_CORPUS_BY_MODE["yki"]],
        pos=noun_pos,
    )

    assert len(distribution.corpora) == 1
    block = distribution.corpora[0]
    assert block.status == "observed"
    assert block.query_pos == noun_pos
    assert block.sum_absolute is not None and block.sum_absolute > 0
    assert block.sum_per_million is not None and block.sum_per_million >= 0
    assert block.observations
    assert all(item.absolute >= 0 and item.per_million >= 0 for item in block.observations)
    assert any(item.surface.casefold() == "kauppa" for item in block.observations)
    assert sum(item.absolute for item in block.observations) == block.sum_absolute
    assert sum(item.per_million for item in block.observations) == pytest.approx(
        block.sum_per_million
    )


@pytest.mark.parametrize(
    "corpus",
    [_FIRST_CORPUS_BY_MODE["yki"], _FIRST_CORPUS_BY_MODE["real_life"]],
)
async def test_live_concordance_returns_context(korp_client: HttpKorpClient, corpus: str):
    lines = await korp_client.concordance(
        cqp_query='[word="ja"]',
        corpus=corpus,
        limit=2,
    )

    assert 1 <= len(lines) <= 2
    assert any(line.strip() for line in lines)


async def test_live_invalid_corpus_raw_client_error_canary(
    korp_client: HttpKorpClient, caplog: pytest.LogCaptureFixture
):
    """Raw HttpKorpClient error-propagation canary for an impossible corpus name.

    This is intentionally NOT a runtime corpus-profile health check: stable
    supply records unavailable/error surface evidence and falls back to
    confidence-zero catalog-prior ranking. This canary only proves the raw
    client still surfaces a Korp-side error for an unknown corpus, so real API
    error-format drift is caught early.
    """
    # This test intentionally triggers a Korp-side error; keep the suite output clean.
    with caplog.at_level(logging.ERROR, logger="yki.korp.client"):
        with pytest.raises(RuntimeError, match="Korp API error"):
            await korp_client.concordance(
                cqp_query='[word="hei"]',
                corpus="YKI_LIVE_INVALID_CORPUS_DO_NOT_CREATE",
                limit=1,
            )
