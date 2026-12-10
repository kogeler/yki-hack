"""Async client for the Kielipankki Korp API."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

import httpx

from yki.defaults import (
    DEFAULT_KORP_FREQUENCY_STRATEGY,
    KORP_FREQUENCY_STRATEGIES,
    KORP_FREQUENCY_STRATEGY_QUERY_HITS,
)

LOGGER = logging.getLogger(__name__)
FREQUENCY_STRATEGY_COUNT_WITH_FALLBACK = DEFAULT_KORP_FREQUENCY_STRATEGY
FREQUENCY_STRATEGY_QUERY_HITS = KORP_FREQUENCY_STRATEGY_QUERY_HITS
ALLOWED_FREQUENCY_STRATEGIES = set(KORP_FREQUENCY_STRATEGIES)


@dataclass
class FrequencyEntry:
    lemma: str
    corpus: str
    frequency: int


SURFACE_DISTRIBUTION_METHOD = "surface_only-word-v1"
KorpDistributionStatus = Literal["observed", "unavailable", "error"]


@dataclass(frozen=True)
class CorpusInfo:
    """Corpus metadata needed to make evidence reproducible."""

    corpus: str
    revision: str
    size: int | None
    positional_attributes: tuple[str, ...]
    structural_attributes: tuple[str, ...]


@dataclass(frozen=True)
class SurfaceCount:
    surface: str
    absolute: int
    per_million: float


@dataclass(frozen=True)
class CorpusSurfaceDistribution:
    """One corpus block; unavailable and error totals are always null."""

    corpus: str
    status: KorpDistributionStatus
    method: str
    cqp_query: str
    query_pos: str
    corpus_info: CorpusInfo | None
    sum_absolute: int | None
    sum_per_million: float | None
    observations: tuple[SurfaceCount, ...]
    error_code: str = ""


@dataclass(frozen=True)
class LemmaSurfaceDistribution:
    lemma: str
    query_pos: str
    cqp_query: str
    method: str
    corpora: tuple[CorpusSurfaceDistribution, ...]


@runtime_checkable
class KorpClient(Protocol):
    """Protocol for Korp API client."""

    async def word_frequencies(
        self,
        cqp_query: str,
        corpora: list[str],
        groupby: str = "lemma",
    ) -> list[FrequencyEntry]: ...

    async def concordance(
        self,
        cqp_query: str,
        corpus: str,
        limit: int = 10,
    ) -> list[str]: ...

    async def corpus_info(self, corpora: list[str]) -> dict[str, CorpusInfo | None]: ...

    async def lemma_surface_distribution(
        self,
        *,
        lemma: str,
        corpora: list[str],
        pos: str = "",
    ) -> LemmaSurfaceDistribution: ...


class HttpKorpClient:
    """Real HTTP client for the Korp API."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 30.0,
        frequency_strategy: str = FREQUENCY_STRATEGY_COUNT_WITH_FALLBACK,
    ) -> None:
        strategy = frequency_strategy.strip().lower()
        if strategy not in ALLOWED_FREQUENCY_STRATEGIES:
            raise ValueError(
                "Unsupported Korp frequency strategy "
                f"'{frequency_strategy}'. Allowed: {sorted(ALLOWED_FREQUENCY_STRATEGIES)}"
            )
        self._base_url = base_url
        self._timeout = timeout
        self._frequency_strategy = strategy
        self._corpus_info_cache: dict[str, CorpusInfo | None] = {}
        self._corpus_info_tasks: dict[str, asyncio.Task[dict[str, CorpusInfo | None]]] = {}
        self._corpus_info_lock = asyncio.Lock()
        LOGGER.debug(
            "HttpKorpClient initialized base_url=%s timeout=%s frequency_strategy=%s",
            base_url,
            timeout,
            self._frequency_strategy,
        )

    async def word_frequencies(
        self,
        cqp_query: str,
        corpora: list[str],
        groupby: str = "lemma",
    ) -> list[FrequencyEntry]:
        """Resolve frequencies with configurable strategy.

        - count_with_fallback: use command=count, fallback to query.hits on known decode errors
        - query_hits: use command=query+hits for supported single-term lookups
        """
        if self._frequency_strategy == FREQUENCY_STRATEGY_QUERY_HITS:
            query_hits = await self._query_hits_word_frequencies(
                cqp_query=cqp_query,
                corpora=corpora,
                groupby=groupby,
            )
            if query_hits is not None:
                LOGGER.debug("Korp query.hits strategy response entries=%d", len(query_hits))
                return query_hits
            LOGGER.debug(
                "Korp query.hits strategy unsupported for query/groupby; falling back to count query=%s groupby=%s",
                cqp_query,
                groupby,
            )

        return await self._count_word_frequencies(
            cqp_query=cqp_query,
            corpora=corpora,
            groupby=groupby,
        )

    async def corpus_info(self, corpora: list[str]) -> dict[str, CorpusInfo | None]:
        """Fetch and process-memoize corpus metadata with batched single-flight."""
        requested = tuple(dict.fromkeys(corpus.strip() for corpus in corpora if corpus.strip()))
        if not requested:
            return {}

        tasks: set[asyncio.Task[dict[str, CorpusInfo | None]]] = set()
        async with self._corpus_info_lock:
            missing = [
                corpus
                for corpus in requested
                if corpus not in self._corpus_info_cache and corpus not in self._corpus_info_tasks
            ]
            if missing:
                task = asyncio.create_task(
                    self._fetch_corpus_info_batch(tuple(missing)),
                    name=f"korp:corpus-info:{','.join(missing)}",
                )
                task.add_done_callback(self._finish_corpus_info_task)
                for corpus in missing:
                    self._corpus_info_tasks[corpus] = task
            for corpus in requested:
                task = self._corpus_info_tasks.get(corpus)
                if task is not None:
                    tasks.add(task)

        for task in tasks:
            try:
                resolved = await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.done():
                    async with self._corpus_info_lock:
                        for corpus, current in tuple(self._corpus_info_tasks.items()):
                            if current is task:
                                self._corpus_info_tasks.pop(corpus, None)
                raise
            except BaseException:
                async with self._corpus_info_lock:
                    for corpus, current in tuple(self._corpus_info_tasks.items()):
                        if current is task:
                            self._corpus_info_tasks.pop(corpus, None)
                raise
            async with self._corpus_info_lock:
                self._corpus_info_cache.update(resolved)
                for corpus, current in tuple(self._corpus_info_tasks.items()):
                    if current is task:
                        self._corpus_info_tasks.pop(corpus, None)

        return {corpus: self._corpus_info_cache.get(corpus) for corpus in requested}

    def _finish_corpus_info_task(
        self,
        task: asyncio.Task[dict[str, CorpusInfo | None]],
    ) -> None:
        """Publish or discard a metadata task even after all waiters cancel."""
        resolved: dict[str, CorpusInfo | None] | None = None
        if not task.cancelled():
            try:
                resolved = task.result()
            except BaseException:
                resolved = None
        if resolved is not None:
            self._corpus_info_cache.update(resolved)
        for corpus, current in tuple(self._corpus_info_tasks.items()):
            if current is task:
                self._corpus_info_tasks.pop(corpus, None)

    async def lemma_surface_distribution(
        self,
        *,
        lemma: str,
        corpora: list[str],
        pos: str = "",
    ) -> LemmaSurfaceDistribution:
        """Return complete ``groupby=word`` evidence without hit-query fallback."""
        requested = tuple(dict.fromkeys(corpus.strip() for corpus in corpora if corpus.strip()))
        if not requested:
            raise ValueError("at least one corpus is required")
        cqp_query = self.lemma_cqp_query(lemma=lemma, pos=pos)
        info = await self.corpus_info(list(requested))
        data = await self._request_json(
            {
                "command": "count",
                "cqp": cqp_query,
                "corpus": ",".join(requested),
                "groupby": "word",
                "ignore_case": "word",
            }
        )
        error = self._extract_error(data)
        if error:
            error_code = error.split(":", maxsplit=1)[0][:80]
            blocks = tuple(
                CorpusSurfaceDistribution(
                    corpus=corpus,
                    status="error",
                    method=SURFACE_DISTRIBUTION_METHOD,
                    cqp_query=cqp_query,
                    query_pos=pos.strip(),
                    corpus_info=info.get(corpus),
                    sum_absolute=None,
                    sum_per_million=None,
                    observations=(),
                    error_code=error_code,
                )
                for corpus in requested
            )
        else:
            raw_corpora = data.get("corpora")
            corpus_blocks = raw_corpora if isinstance(raw_corpora, dict) else {}
            blocks = tuple(
                self._parse_surface_distribution_block(
                    corpus=corpus,
                    raw_block=corpus_blocks.get(corpus),
                    cqp_query=cqp_query,
                    query_pos=pos.strip(),
                    corpus_info=info.get(corpus),
                )
                for corpus in requested
            )
        return LemmaSurfaceDistribution(
            lemma=lemma.strip(),
            query_pos=pos.strip(),
            cqp_query=cqp_query,
            method=SURFACE_DISTRIBUTION_METHOD,
            corpora=blocks,
        )

    async def _fetch_corpus_info_batch(
        self,
        corpora: tuple[str, ...],
    ) -> dict[str, CorpusInfo | None]:
        data = await self._request_json({"command": "info", "corpus": ",".join(corpora)})
        error = self._extract_error(data)
        if error:
            raise RuntimeError(f"Korp API error for info: {error}")
        raw_corpora = data.get("corpora")
        blocks = raw_corpora if isinstance(raw_corpora, dict) else {}
        return {corpus: self._parse_corpus_info(corpus, blocks.get(corpus)) for corpus in corpora}

    @staticmethod
    def lemma_cqp_query(*, lemma: str, pos: str = "") -> str:
        safe_lemma = HttpKorpClient._escape_cqp_value(lemma)
        cleaned_pos = pos.strip()
        if not cleaned_pos:
            return f'[lemma="{safe_lemma}"]'
        safe_pos = HttpKorpClient._escape_cqp_value(cleaned_pos)
        return f'[lemma="{safe_lemma}" & pos="{safe_pos}"]'

    @staticmethod
    def _escape_cqp_value(value: str) -> str:
        return value.strip().replace("\\", r"\\").replace('"', r"\"")

    @staticmethod
    def _parse_corpus_info(corpus: str, raw: object) -> CorpusInfo | None:
        if not isinstance(raw, dict):
            return None
        raw_info = raw.get("info")
        info = raw_info if isinstance(raw_info, dict) else {}
        raw_attrs = raw.get("attrs")
        attrs = raw_attrs if isinstance(raw_attrs, dict) else {}
        positional = attrs.get("p")
        structural = attrs.get("s")
        size_raw = info.get("Size", raw.get("size"))
        try:
            size = int(size_raw) if size_raw is not None else None
        except (TypeError, ValueError):
            size = None
        revision = str(info.get("Updated") or info.get("LastDate") or raw.get("revision") or "")
        return CorpusInfo(
            corpus=corpus,
            revision=revision,
            size=size,
            positional_attributes=tuple(str(value) for value in positional if str(value).strip())
            if isinstance(positional, list)
            else (),
            structural_attributes=tuple(str(value) for value in structural if str(value).strip())
            if isinstance(structural, list)
            else (),
        )

    @staticmethod
    def _parse_surface_distribution_block(
        *,
        corpus: str,
        raw_block: object,
        cqp_query: str,
        query_pos: str,
        corpus_info: CorpusInfo | None,
    ) -> CorpusSurfaceDistribution:
        if not isinstance(raw_block, dict):
            return CorpusSurfaceDistribution(
                corpus=corpus,
                status="unavailable",
                method=SURFACE_DISTRIBUTION_METHOD,
                cqp_query=cqp_query,
                query_pos=query_pos,
                corpus_info=corpus_info,
                sum_absolute=None,
                sum_per_million=None,
                observations=(),
                error_code="missing_corpus_block",
            )

        sums_raw = raw_block.get("sums")
        sums = sums_raw if isinstance(sums_raw, dict) else {}
        absolute_raw = raw_block.get("absolute")
        relative_raw = raw_block.get("relative")
        observations: list[SurfaceCount] = []
        if isinstance(absolute_raw, dict):
            relative = relative_raw if isinstance(relative_raw, dict) else {}
            for surface, count in absolute_raw.items():
                observations.append(
                    SurfaceCount(
                        surface=str(surface),
                        absolute=HttpKorpClient._non_negative_int(
                            count,
                            field=f"absolute[{surface!r}]",
                        ),
                        per_million=HttpKorpClient._non_negative_float(
                            relative.get(surface, 0.0),
                            field=f"relative[{surface!r}]",
                        ),
                    )
                )
        else:
            rows_raw = raw_block.get("rows")
            if not isinstance(rows_raw, list):
                raise ValueError(f"Korp count block for {corpus} has no count rows")
            rows = rows_raw
            for row in rows:
                if not isinstance(row, dict):
                    continue
                value = row.get("value")
                value_map = value if isinstance(value, dict) else {}
                surface_value = value_map.get("word", "")
                if isinstance(surface_value, list):
                    surface_value = " ".join(str(part) for part in surface_value)
                observations.append(
                    SurfaceCount(
                        surface=str(surface_value),
                        absolute=HttpKorpClient._non_negative_int(
                            row.get("absolute", 0),
                            field="row.absolute",
                        ),
                        per_million=HttpKorpClient._non_negative_float(
                            row.get("relative", 0.0),
                            field="row.relative",
                        ),
                    )
                )

        sum_absolute_raw = sums.get("absolute")
        if sum_absolute_raw is None:
            sum_absolute_raw = sum(item.absolute for item in observations)
        sum_relative_raw = sums.get("relative")
        if sum_relative_raw is None:
            sum_relative_raw = sum(item.per_million for item in observations)
        return CorpusSurfaceDistribution(
            corpus=corpus,
            status="observed",
            method=SURFACE_DISTRIBUTION_METHOD,
            cqp_query=cqp_query,
            query_pos=query_pos,
            corpus_info=corpus_info,
            sum_absolute=HttpKorpClient._non_negative_int(
                sum_absolute_raw,
                field="sums.absolute",
            ),
            sum_per_million=HttpKorpClient._non_negative_float(
                sum_relative_raw,
                field="sums.relative",
            ),
            observations=HttpKorpClient._coalesce_surface_counts(observations),
        )

    @staticmethod
    def _non_negative_int(value: object, *, field: str) -> int:
        try:
            parsed = int(value or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Korp {field} must be a non-negative integer") from exc
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"Korp {field} must be a non-negative integer")
        if parsed < 0:
            raise ValueError(f"Korp {field} must be a non-negative integer")
        return parsed

    @staticmethod
    def _non_negative_float(value: object, *, field: str) -> float:
        try:
            parsed = float(value or 0.0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Korp {field} must be finite and non-negative") from exc
        if not math.isfinite(parsed) or parsed < 0:
            raise ValueError(f"Korp {field} must be finite and non-negative")
        return parsed

    @staticmethod
    def _coalesce_surface_counts(observations: list[SurfaceCount]) -> tuple[SurfaceCount, ...]:
        grouped: dict[str, SurfaceCount] = {}
        for observation in observations:
            normalized = unicodedata.normalize("NFC", observation.surface).strip().casefold()
            if not normalized:
                continue
            existing = grouped.get(normalized)
            if existing is None:
                grouped[normalized] = observation
            else:
                grouped[normalized] = SurfaceCount(
                    surface=existing.surface,
                    absolute=existing.absolute + observation.absolute,
                    per_million=existing.per_million + observation.per_million,
                )
        return tuple(grouped[key] for key in sorted(grouped))

    async def _count_word_frequencies(
        self,
        cqp_query: str,
        corpora: list[str],
        groupby: str,
    ) -> list[FrequencyEntry]:
        """Use Korp command=count and fallback to query.hits when available."""
        LOGGER.debug(
            "Korp count request query=%s corpora=%s groupby=%s",
            cqp_query,
            corpora,
            groupby,
        )
        params = {
            "command": "count",
            "cqp": cqp_query,
            "corpus": ",".join(corpora),
            "groupby": groupby,
        }
        try:
            data = await self._request_json(params)
        except httpx.TimeoutException as exc:
            # count is slow/unreliable for very frequent tokens on large corpora.
            # query.hits returns the same single-term frequency quickly.
            fallback = await self._query_hits_word_frequencies(
                cqp_query=cqp_query,
                corpora=corpora,
                groupby=groupby,
            )
            if fallback is not None:
                LOGGER.warning("Korp count timed out; used query.hits fallback: %s", exc)
                return fallback
            LOGGER.warning("Korp count timed out with no usable query.hits fallback: %s", exc)
            raise
        error = self._extract_error(data)
        if error:
            fallback = await self._fallback_word_frequencies(
                cqp_query=cqp_query,
                corpora=corpora,
                groupby=groupby,
                count_error=error,
            )
            if fallback is not None:
                LOGGER.debug(
                    "Korp count returned error but query.hits fallback succeeded error=%s entries=%d",
                    error,
                    len(fallback),
                )
                return fallback
            LOGGER.warning("Korp count error without usable fallback: %s", error)
            raise RuntimeError(f"Korp API error for count: {error}")

        results: list[FrequencyEntry] = []
        for corpus_name, counts in data.get("corpora", {}).items():
            results.extend(self._parse_count_entries(counts, corpus_name, groupby))
        LOGGER.debug("Korp count response entries=%d", len(results))
        return results

    async def concordance(
        self,
        cqp_query: str,
        corpus: str,
        limit: int = 10,
    ) -> list[str]:
        """Use Korp command=query for KWIC concordance search."""
        LOGGER.debug(
            "Korp query request query=%s corpus=%s limit=%d",
            cqp_query,
            corpus,
            limit,
        )
        params = {
            "command": "query",
            "cqp": cqp_query,
            "corpus": corpus,
            "start": "0",
            "end": str(limit - 1),
            "defaultcontext": "1 sentence",
        }
        data = await self._request_json(params)
        error = self._extract_error(data)
        if error:
            LOGGER.warning("Korp query error: %s", error)
            raise RuntimeError(f"Korp API error for query: {error}")

        sentences = []
        for kwic_entry in data.get("kwic", []):
            tokens = kwic_entry.get("tokens", [])
            sentence = " ".join(t.get("word", "") for t in tokens)
            if sentence.strip():
                sentences.append(sentence.strip())
        LOGGER.debug("Korp query response sentences=%d", len(sentences))
        return sentences

    async def _request_json(self, params: dict[str, str]) -> dict:
        LOGGER.debug("Korp HTTP GET base_url=%s params=%s", self._base_url, params)
        async with httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(self._base_url, params=params)
            resp.raise_for_status()
        LOGGER.debug("Korp HTTP status=%d", resp.status_code)
        return resp.json()

    async def _fallback_word_frequencies(
        self,
        cqp_query: str,
        corpora: list[str],
        groupby: str,
        count_error: str,
    ) -> list[FrequencyEntry] | None:
        # Korp count/count_all currently returns server-side decode errors on some deployments.
        # For a single-term query we can use query.hits as an exact fallback.
        if "decode" not in count_error.lower():
            LOGGER.debug("Korp fallback skipped: non-decode error=%s", count_error)
            return None
        return await self._query_hits_word_frequencies(
            cqp_query=cqp_query,
            corpora=corpora,
            groupby=groupby,
        )

    async def _query_hits_word_frequencies(
        self,
        cqp_query: str,
        corpora: list[str],
        groupby: str,
    ) -> list[FrequencyEntry] | None:
        if groupby not in {"lemma", "word"}:
            LOGGER.debug("Korp query.hits skipped: unsupported groupby=%s", groupby)
            return None

        token = self._extract_single_term(cqp_query=cqp_query, field=groupby)
        if token is None:
            LOGGER.debug("Korp query.hits skipped: non-single-term query=%s", cqp_query)
            return None

        LOGGER.debug("Korp using query.hits token=%s corpora=%d", token, len(corpora))
        results: list[FrequencyEntry] = []
        for corpus in corpora:
            data = await self._request_json(
                {
                    "command": "query",
                    "cqp": cqp_query,
                    "corpus": corpus,
                    "start": "0",
                    "end": "0",
                    "defaultcontext": "1 sentence",
                }
            )
            error = self._extract_error(data)
            if error:
                raise RuntimeError(f"Korp API error for query fallback: {error}")

            hits = int(data.get("hits", 0) or 0)
            results.append(FrequencyEntry(lemma=token, corpus=corpus, frequency=hits))
        return results

    @staticmethod
    def _parse_count_entries(
        counts: object, corpus_name: str, groupby: str
    ) -> list[FrequencyEntry]:
        """Parse one corpus block from a Korp ``command=count`` response.

        Real Korp returns per-corpus counts as a mapping
        ``{"absolute": {value: freq}, "relative": {...}, "sums": {...}}``.
        A legacy list form ``[{"value": {groupby: value}, "freq": n}, ...]`` is
        also accepted defensively so a format change in either direction does not
        silently drop all frequency data.
        """
        if isinstance(counts, dict):
            absolute = counts.get("absolute")
            if isinstance(absolute, dict):
                return [
                    FrequencyEntry(
                        lemma=str(value),
                        corpus=corpus_name,
                        frequency=int(freq or 0),
                    )
                    for value, freq in absolute.items()
                ]
            items = absolute if isinstance(absolute, list) else []
        elif isinstance(counts, list):
            items = counts
        else:
            items = []

        entries: list[FrequencyEntry] = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            value = entry.get("value", {})
            lemma = value.get(groupby, "") if isinstance(value, dict) else ""
            entries.append(
                FrequencyEntry(
                    lemma=str(lemma),
                    corpus=corpus_name,
                    frequency=int(entry.get("freq", 0) or 0),
                )
            )
        return entries

    @staticmethod
    def _extract_error(data: dict) -> str | None:
        error = data.get("ERROR")
        if not error:
            return None
        if isinstance(error, dict):
            err_type = error.get("type", "KorpError")
            err_value = error.get("value", "Unknown error")
            return f"{err_type}: {err_value}"
        return str(error)

    @staticmethod
    def _extract_single_term(cqp_query: str, field: str) -> str | None:
        pattern = rf'^\[\s*{re.escape(field)}\s*=\s*"([^"]+)"\s*\]$'
        match = re.match(pattern, cqp_query.strip())
        if match is None:
            return None
        return match.group(1)
