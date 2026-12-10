"""Tests for Korp API client with mocked HTTP."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
import respx

from yki.adapters.fake import FakeKorpClient
from yki.korp.client import CorpusInfo, HttpKorpClient

BASE_URL = "https://korp.csc.fi/cgi-bin/korp/korp.cgi"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "korp"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def korp_client():
    return HttpKorpClient(base_url=BASE_URL)


class TestWordFrequencies:
    def test_rejects_unknown_frequency_strategy(self):
        with pytest.raises(ValueError, match="Unsupported Korp frequency strategy"):
            HttpKorpClient(base_url=BASE_URL, frequency_strategy="count_only")

    @respx.mock
    async def test_parses_frequency_response(self, korp_client):
        # Real Korp count returns per-corpus {"absolute": {value: freq}, ...}.
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "corpora": {
                        "KLK_FI": {
                            "absolute": {"hei": 42000, "moi": 15000},
                            "relative": {"hei": 4.2, "moi": 1.5},
                            "sums": {"absolute": 57000, "relative": 5.7},
                        }
                    }
                },
            )
        )

        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei" | lemma="moi"]',
            corpora=["KLK_FI"],
        )
        assert len(results) == 2
        assert results[0].lemma == "hei"
        assert results[0].frequency == 42000
        assert results[0].corpus == "KLK_FI"

    @respx.mock
    async def test_parses_legacy_list_frequency_response(self, korp_client):
        # Defensive: a legacy list form must still parse if Korp ever returns it.
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "corpora": {
                        "KLK_FI": [
                            {"value": {"lemma": "hei"}, "freq": 42000},
                            {"value": {"lemma": "moi"}, "freq": 15000},
                        ]
                    }
                },
            )
        )

        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei" | lemma="moi"]',
            corpora=["KLK_FI"],
        )
        assert len(results) == 2
        assert results[0].lemma == "hei"
        assert results[0].frequency == 42000
        assert results[0].corpus == "KLK_FI"

    @respx.mock
    async def test_empty_response(self, korp_client):
        respx.get(BASE_URL).mock(return_value=httpx.Response(200, json={"corpora": {}}))
        results = await korp_client.word_frequencies(
            cqp_query='[lemma="xyznonexistent"]',
            corpora=["KLK_FI"],
        )
        assert results == []

    @respx.mock
    async def test_http_error_raises(self, korp_client):
        respx.get(BASE_URL).mock(return_value=httpx.Response(500))
        with pytest.raises(httpx.HTTPStatusError):
            await korp_client.word_frequencies(
                cqp_query='[lemma="hei"]',
                corpora=["KLK_FI"],
            )

    @respx.mock
    async def test_multiple_corpora(self, korp_client):
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "corpora": {
                        "KLK_FI": {"absolute": {"hei": 100}},
                        "SUOMI24": {"absolute": {"hei": 200}},
                    }
                },
            )
        )
        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei"]',
            corpora=["KLK_FI", "SUOMI24"],
        )
        assert len(results) == 2
        freqs = {r.corpus: r.frequency for r in results}
        assert freqs["KLK_FI"] == 100
        assert freqs["SUOMI24"] == 200

    @respx.mock
    async def test_api_error_raises(self, korp_client):
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={"ERROR": {"type": "CQPError", "value": "Corpus undefined"}},
            )
        )
        with pytest.raises(RuntimeError, match="Korp API error for count"):
            await korp_client.word_frequencies(
                cqp_query='[lemma="hei"]',
                corpora=["KLK_FI"],
            )

    @respx.mock
    async def test_falls_back_to_query_hits_on_count_decode_error(self, korp_client):
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "ERROR": {
                            "type": "AttributeError",
                            "value": "'str' object has no attribute 'decode'",
                        }
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "kwic": [{"tokens": [{"word": "Hei"}]}],
                        "hits": 123,
                        "corpus_hits": {"KLK_FI": 123},
                        "corpus_order": ["KLK_FI"],
                    },
                ),
            ]
        )

        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei"]',
            corpora=["KLK_FI"],
        )

        assert route.call_count == 2
        assert len(results) == 1
        assert results[0].lemma == "hei"
        assert results[0].corpus == "KLK_FI"
        assert results[0].frequency == 123

    @respx.mock
    async def test_count_timeout_falls_back_to_query_hits(self, korp_client):
        # count can time out for very frequent tokens on large corpora; the
        # single-term query.hits path must recover the frequency.
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.ReadTimeout("count timed out"),
                httpx.Response(
                    200,
                    json={
                        "kwic": [],
                        "hits": 88,
                        "corpus_hits": {"KLK_FI": 88},
                        "corpus_order": ["KLK_FI"],
                    },
                ),
            ]
        )

        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei"]',
            corpora=["KLK_FI"],
        )

        assert route.call_count == 2
        assert route.calls[1].request.url.params["command"] == "query"
        assert len(results) == 1
        assert results[0].lemma == "hei"
        assert results[0].corpus == "KLK_FI"
        assert results[0].frequency == 88

    @respx.mock
    async def test_count_timeout_without_single_term_reraises(self, korp_client):
        # Multi-term count timeout cannot use the single-term query.hits fallback.
        respx.get(BASE_URL).mock(side_effect=httpx.ReadTimeout("count timed out"))
        with pytest.raises(httpx.ReadTimeout):
            await korp_client.word_frequencies(
                cqp_query='[lemma="hei" | lemma="moi"]',
                corpora=["KLK_FI"],
            )

    @respx.mock
    async def test_query_hits_strategy_skips_count_for_single_lemma(self):
        korp_client = HttpKorpClient(base_url=BASE_URL, frequency_strategy="query_hits")
        route = respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "kwic": [{"tokens": [{"word": "Hei"}]}],
                    "hits": 321,
                    "corpus_hits": {"KLK_FI": 321},
                    "corpus_order": ["KLK_FI"],
                },
            )
        )

        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei"]',
            corpora=["KLK_FI"],
            groupby="lemma",
        )

        assert route.call_count == 1
        assert route.calls[0].request.url.params["command"] == "query"
        assert len(results) == 1
        assert results[0].lemma == "hei"
        assert results[0].corpus == "KLK_FI"
        assert results[0].frequency == 321

    @respx.mock
    async def test_query_hits_strategy_falls_back_to_count_for_multi_term_query(self):
        korp_client = HttpKorpClient(base_url=BASE_URL, frequency_strategy="query_hits")
        route = respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "corpora": {
                        "KLK_FI": {"absolute": {"hei": 42000, "moi": 15000}},
                    }
                },
            )
        )

        results = await korp_client.word_frequencies(
            cqp_query='[lemma="hei" | lemma="moi"]',
            corpora=["KLK_FI"],
            groupby="lemma",
        )

        assert route.call_count == 1
        assert route.calls[0].request.url.params["command"] == "count"
        assert len(results) == 2


class TestConcordance:
    @respx.mock
    async def test_parses_kwic_response(self, korp_client):
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "kwic": [
                        {
                            "tokens": [
                                {"word": "Hei"},
                                {"word": ","},
                                {"word": "mitä"},
                                {"word": "kuuluu"},
                                {"word": "?"},
                            ]
                        },
                        {
                            "tokens": [
                                {"word": "Hei"},
                                {"word": "kaikki"},
                                {"word": "!"},
                            ]
                        },
                    ]
                },
            )
        )
        results = await korp_client.concordance(
            cqp_query='[word="Hei"]',
            corpus="KLK_FI",
            limit=5,
        )
        assert len(results) == 2
        assert "Hei" in results[0]

    @respx.mock
    async def test_empty_kwic(self, korp_client):
        respx.get(BASE_URL).mock(return_value=httpx.Response(200, json={"kwic": []}))
        results = await korp_client.concordance(
            cqp_query='[word="xyz"]',
            corpus="KLK_FI",
        )
        assert results == []

    @respx.mock
    async def test_timeout(self, korp_client):
        respx.get(BASE_URL).mock(side_effect=httpx.ConnectTimeout("timeout"))
        with pytest.raises(httpx.ConnectTimeout):
            await korp_client.concordance(
                cqp_query='[word="hei"]',
                corpus="KLK_FI",
            )

    @respx.mock
    async def test_api_error_raises(self, korp_client):
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={"ERROR": {"type": "CQPError", "value": "Corpus undefined"}},
            )
        )
        with pytest.raises(RuntimeError, match="Korp API error for query"):
            await korp_client.concordance(
                cqp_query='[word="hei"]',
                corpus="KLK_FI",
            )


class TestFakeKorpClient:
    async def test_returns_configured_frequency(self):
        fake = FakeKorpClient()
        fake.set_frequency("hei", "KLK_FI", 123)
        result = await fake.word_frequencies(
            cqp_query='[lemma="hei"]',
            corpora=["KLK_FI"],
        )
        assert len(result) == 1
        assert result[0].lemma == "hei"
        assert result[0].frequency == 123

    async def test_returns_configured_concordance(self):
        fake = FakeKorpClient()
        fake.set_concordance("hei", "KLK_FI", ["Hei kaikki !", "Hei taas !"])
        result = await fake.concordance(
            cqp_query='[lemma="hei"]',
            corpus="KLK_FI",
            limit=1,
        )
        assert result == ["Hei kaikki !"]


class TestKorpFallbackErrorFormats:
    """Test that _fallback_word_frequencies triggers only on decode-related errors."""

    @respx.mock
    async def test_json_decode_error_triggers_fallback(self, korp_client):
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(
                    200, json={"ERROR": {"type": "JSONDecodeError", "value": "Expecting value"}}
                ),
                httpx.Response(
                    200,
                    json={
                        "kwic": [],
                        "hits": 50,
                        "corpus_hits": {"KLK_FI": 50},
                        "corpus_order": ["KLK_FI"],
                    },
                ),
            ]
        )
        results = await korp_client.word_frequencies(cqp_query='[lemma="hei"]', corpora=["KLK_FI"])
        assert route.call_count == 2
        assert len(results) == 1
        assert results[0].frequency == 50

    @respx.mock
    async def test_decode_failed_triggers_fallback(self, korp_client):
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(
                    200, json={"ERROR": {"type": "AttributeError", "value": "decode failed"}}
                ),
                httpx.Response(
                    200,
                    json={
                        "kwic": [],
                        "hits": 77,
                        "corpus_hits": {"KLK_FI": 77},
                        "corpus_order": ["KLK_FI"],
                    },
                ),
            ]
        )
        results = await korp_client.word_frequencies(cqp_query='[lemma="hei"]', corpora=["KLK_FI"])
        assert route.call_count == 2
        assert results[0].frequency == 77

    @respx.mock
    async def test_server_timeout_does_not_trigger_fallback(self, korp_client):
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200, json={"ERROR": {"type": "TimeoutError", "value": "server timeout"}}
            ),
        )
        with pytest.raises(RuntimeError, match="Korp API error"):
            await korp_client.word_frequencies(cqp_query='[lemma="hei"]', corpora=["KLK_FI"])

    @respx.mock
    async def test_connection_refused_does_not_trigger_fallback(self, korp_client):
        respx.get(BASE_URL).mock(
            return_value=httpx.Response(
                200, json={"ERROR": {"type": "ConnectionError", "value": "Connection refused"}}
            ),
        )
        with pytest.raises(RuntimeError, match="Korp API error"):
            await korp_client.word_frequencies(cqp_query='[lemma="hei"]', corpora=["KLK_FI"])


class TestTypedSurfaceDistribution:
    @respx.mock
    async def test_corpus_info_is_typed_memoized_and_single_flight(self, korp_client):
        route = respx.get(BASE_URL).mock(
            return_value=httpx.Response(200, json=_fixture("info_ylenews_2024.json"))
        )
        left, right = await asyncio.gather(
            korp_client.corpus_info(["YLENEWS_FI_2024_S"]),
            korp_client.corpus_info(["YLENEWS_FI_2024_S"]),
        )
        assert route.call_count == 1
        info = left["YLENEWS_FI_2024_S"]
        assert info is not None
        assert info.revision == "2025-01-15"
        assert info.size == 25_000_000
        assert info.positional_attributes == ("word", "lemma", "pos", "msd")
        assert right == left

    async def test_cancelling_one_corpus_info_waiter_preserves_shared_request(self):
        class BlockingInfoClient(HttpKorpClient):
            def __init__(self):
                super().__init__(base_url=BASE_URL)
                self.started = asyncio.Event()
                self.release = asyncio.Event()
                self.calls = 0

            async def _fetch_corpus_info_batch(self, corpora):
                self.calls += 1
                self.started.set()
                await self.release.wait()
                return {
                    corpus: CorpusInfo(corpus, "r1", 1000, ("word",), ()) for corpus in corpora
                }

        client = BlockingInfoClient()
        cancelled = asyncio.create_task(client.corpus_info(["TEST_FI"]))
        await client.started.wait()
        survivor = asyncio.create_task(client.corpus_info(["TEST_FI"]))
        await asyncio.sleep(0)

        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        client.release.set()

        result = await survivor
        assert result["TEST_FI"].revision == "r1"
        assert client.calls == 1

    async def test_cancelled_only_corpus_info_waiter_still_cleans_and_caches(self):
        class BlockingInfoClient(HttpKorpClient):
            def __init__(self):
                super().__init__(base_url=BASE_URL)
                self.started = asyncio.Event()
                self.release = asyncio.Event()

            async def _fetch_corpus_info_batch(self, corpora):
                self.started.set()
                await self.release.wait()
                return {
                    corpus: CorpusInfo(corpus, "r1", 1000, ("word",), ()) for corpus in corpora
                }

        client = BlockingInfoClient()
        caller = asyncio.create_task(client.corpus_info(["TEST_FI"]))
        await client.started.wait()
        background = client._corpus_info_tasks["TEST_FI"]

        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        client.release.set()
        await background
        await asyncio.sleep(0)

        assert client._corpus_info_tasks == {}
        assert client._corpus_info_cache["TEST_FI"].revision == "r1"

    @respx.mock
    async def test_distribution_uses_one_grouped_count_and_parses_all_values(self, korp_client):
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(200, json=_fixture("info_ylenews_2024.json")),
                httpx.Response(200, json=_fixture("count_kauppa_by_word.json")),
            ]
        )
        result = await korp_client.lemma_surface_distribution(
            lemma='kaup"pa\\x',
            pos="NOUN",
            corpora=["YLENEWS_FI_2024_S"],
        )
        assert route.call_count == 2
        count_request = route.calls[1].request.url.params
        assert count_request["command"] == "count"
        assert count_request["groupby"] == "word"
        assert count_request["ignore_case"] == "word"
        assert count_request["cqp"] == '[lemma="kaup\\"pa\\\\x" & pos="NOUN"]'

        block = result.corpora[0]
        assert block.status == "observed"
        assert block.method == "surface_only-word-v1"
        assert block.sum_absolute == 225
        assert block.sum_per_million == 9.0
        assert [
            (item.surface, item.absolute, item.per_million) for item in block.observations
        ] == [
            ("kaupan", 65, 2.6),
            ("kaupassa", 40, 1.6),
            ("kauppa", 120, 4.8),
        ]

    @respx.mock
    async def test_observed_zero_and_missing_corpus_are_distinct(self, korp_client):
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(200, json=_fixture("info_ylenews_2024.json")),
                httpx.Response(200, json=_fixture("count_zero_by_word.json")),
            ]
        )
        result = await korp_client.lemma_surface_distribution(
            lemma="tuntematon",
            corpora=["YLENEWS_FI_2024_S", "MISSING_FI"],
        )
        assert route.call_count == 2
        observed, missing = result.corpora
        assert observed.status == "observed"
        assert observed.sum_absolute == 0
        assert observed.sum_per_million == 0.0
        assert observed.observations == ()
        assert missing.status == "unavailable"
        assert missing.sum_absolute is None
        assert missing.sum_per_million is None
        assert missing.error_code == "missing_corpus_block"

    @pytest.mark.parametrize(
        "bad_value, field",
        [(-1, "absolute"), ("Infinity", "relative")],
    )
    @respx.mock
    async def test_distribution_rejects_invalid_provider_counts(
        self,
        korp_client,
        bad_value,
        field,
    ):
        block = {
            "absolute": {"kauppa": 1},
            "relative": {"kauppa": 1.0},
            "sums": {"absolute": 1, "relative": 1.0},
        }
        block[field]["kauppa"] = bad_value
        respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(200, json=_fixture("info_ylenews_2024.json")),
                httpx.Response(
                    200,
                    json={"corpora": {"YLENEWS_FI_2024_S": block}},
                ),
            ]
        )

        with pytest.raises(ValueError, match="non-negative"):
            await korp_client.lemma_surface_distribution(
                lemma="kauppa",
                corpora=["YLENEWS_FI_2024_S"],
            )

    @respx.mock
    async def test_count_error_is_typed_and_never_uses_hit_fallback(self, korp_client):
        route = respx.get(BASE_URL).mock(
            side_effect=[
                httpx.Response(200, json=_fixture("info_ylenews_2024.json")),
                httpx.Response(200, json=_fixture("count_error.json")),
            ]
        )
        result = await korp_client.lemma_surface_distribution(
            lemma="kauppa",
            corpora=["YLENEWS_FI_2024_S"],
            pos="NOUN",
        )
        assert route.call_count == 2
        block = result.corpora[0]
        assert block.status == "error"
        assert block.error_code == "CQPError"
        assert block.sum_absolute is None
        assert block.observations == ()

    async def test_fake_exposes_typed_distribution_and_call_log(self):
        fake = FakeKorpClient()
        fake.set_corpus_info("TEST_FI", revision="r1", size=1000)
        fake.set_surface_distribution(
            lemma="kauppa",
            pos="NOUN",
            corpus="TEST_FI",
            observations=[("kauppa", 3, 3000.0)],
        )
        result = await fake.lemma_surface_distribution(
            lemma="kauppa",
            pos="NOUN",
            corpora=["TEST_FI"],
        )
        assert result.corpora[0].sum_absolute == 3
        assert fake.call_log[-1]["method"] == "lemma_surface_distribution"
