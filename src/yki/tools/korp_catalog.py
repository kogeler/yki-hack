"""Service utility for Korp corpus discovery and operational updates.

Usage examples:
    python -m yki.tools.korp_catalog search --query YLENEWS_FI
    python -m yki.tools.korp_catalog recommend
    python -m yki.tools.korp_catalog update-env --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from yki.config import Settings

KLP_V2_PATTERN = re.compile(r"^KLK_FI_V2_(\d{4})$")
YLENEWS_PATTERN = re.compile(r"^YLENEWS_FI_(\d{4})_S$")
OPENSUB_PATTERN = re.compile(r"^OPENSUB_FI_(\d{4})$")
YEAR_PATTERN = re.compile(r"(19\d{2}|20\d{2})")
ENV_KEY_PATTERN_TEMPLATE = r"^\s*(?:export\s+)?{key}\s*=.*$"


@dataclass(frozen=True)
class CorpusRecommendations:
    default_corpora: list[str]
    yki_corpora: list[str]
    real_life_corpora: list[str]


@dataclass(frozen=True)
class ProbeResult:
    corpus: str
    hits: int | None
    error: str | None


class KorpDiscoveryClient:
    """Small client for corpus discovery endpoints."""

    def __init__(self, base_url: str, timeout: float = 30.0) -> None:
        self._base_url = base_url
        self._timeout = timeout

    async def info(self) -> dict[str, Any]:
        return await self._request_json({"command": "info"})

    async def probe_hits(self, corpus: str, lemma: str = "olla") -> ProbeResult:
        safe_lemma = lemma.replace('"', "")
        data = await self._request_json(
            {
                "command": "query",
                "corpus": corpus,
                "cqp": f'[lemma="{safe_lemma}"]',
                "start": "0",
                "end": "0",
                "defaultcontext": "1 sentence",
            }
        )
        error = extract_error(data)
        if error:
            return ProbeResult(corpus=corpus, hits=None, error=error)

        raw_hits = data.get("hits")
        try:
            hits = int(raw_hits) if raw_hits is not None else 0
        except (TypeError, ValueError):
            hits = 0
        return ProbeResult(corpus=corpus, hits=hits, error=None)

    async def _request_json(self, params: dict[str, str]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
        ) as client:
            response = await client.get(self._base_url, params=params)
            response.raise_for_status()
        return response.json()


def extract_error(data: dict[str, Any]) -> str | None:
    error = data.get("ERROR")
    if not error:
        return None
    if isinstance(error, dict):
        err_type = error.get("type", "KorpError")
        err_value = error.get("value", "Unknown error")
        return f"{err_type}: {err_value}"
    return str(error)


def extract_year(corpus: str) -> int:
    years = [int(match) for match in YEAR_PATTERN.findall(corpus)]
    return max(years) if years else -1


def is_finnish_like_corpus(corpus: str) -> bool:
    return "_FI" in corpus or corpus.startswith("FI") or corpus.endswith("FI") or "SUOMI" in corpus


def _sort_corpora(corpora: list[str], hits_by_corpus: dict[str, int]) -> list[str]:
    return sorted(
        corpora,
        key=lambda name: (extract_year(name), hits_by_corpus.get(name, -1), name),
        reverse=True,
    )


def _uniq_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def build_recommendations(
    *,
    yki_candidates: list[str],
    real_life_candidates: list[str],
    hits_by_corpus: dict[str, int],
) -> CorpusRecommendations:
    """Build recommended corpora from candidate lists and probe hit counts."""
    yki_positive = [name for name in yki_candidates if hits_by_corpus.get(name, 0) > 0]
    real_positive = [name for name in real_life_candidates if hits_by_corpus.get(name, 0) > 0]

    yki_ranked = _sort_corpora(yki_positive, hits_by_corpus)
    real_ranked = _sort_corpora(real_positive, hits_by_corpus)

    klk_ranked = [name for name in yki_ranked if KLP_V2_PATTERN.match(name)]
    ylenews_ranked = [name for name in yki_ranked if YLENEWS_PATTERN.match(name)]

    yki_selection: list[str] = []
    if klk_ranked:
        yki_selection.append(klk_ranked[0])
    if ylenews_ranked:
        yki_selection.append(ylenews_ranked[0])
    for name in yki_ranked:
        if len(yki_selection) >= 2:
            break
        yki_selection.append(name)
    yki_selection = _uniq_preserve(yki_selection)

    real_selection = [real_ranked[0]] if real_ranked else []

    if yki_selection:
        default_selection = [yki_selection[0]]
    elif real_selection:
        default_selection = [real_selection[0]]
    else:
        raise RuntimeError("No viable Korp corpora found. Cannot build recommendations.")

    return CorpusRecommendations(
        default_corpora=default_selection,
        yki_corpora=yki_selection,
        real_life_corpora=real_selection,
    )


def upsert_env_lines(lines: list[str], key: str, value: str) -> list[str]:
    """Insert or replace KEY=value line in .env text represented as line list."""
    pattern = re.compile(ENV_KEY_PATTERN_TEMPLATE.format(key=re.escape(key)))
    replaced = False
    updated: list[str] = []
    for line in lines:
        if pattern.match(line):
            updated.append(f"{key}={value}")
            replaced = True
        else:
            updated.append(line)
    if not replaced:
        updated.append(f"{key}={value}")
    return updated


def _load_env_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return text.splitlines()


def _dump_env_lines(path: Path, lines: list[str]) -> None:
    content = "\n".join(lines).rstrip() + "\n"
    path.write_text(content, encoding="utf-8")


async def _probe_many(
    client: KorpDiscoveryClient,
    corpora: list[str],
    lemma: str,
) -> list[ProbeResult]:
    tasks = [client.probe_hits(corpus=name, lemma=lemma) for name in corpora]
    return await asyncio.gather(*tasks)


def _find_candidates(
    *,
    corpora: list[str],
    protected_corpora: set[str],
    include_protected: bool,
) -> tuple[list[str], list[str], list[str]]:
    filtered = corpora if include_protected else [c for c in corpora if c not in protected_corpora]
    finnish_like = [c for c in filtered if is_finnish_like_corpus(c)]

    yki_candidates = [
        c for c in finnish_like if KLP_V2_PATTERN.match(c) or YLENEWS_PATTERN.match(c)
    ]
    real_life_candidates = [c for c in finnish_like if OPENSUB_PATTERN.match(c)]

    yki_candidates = sorted(yki_candidates, key=extract_year, reverse=True)
    real_life_candidates = sorted(real_life_candidates, key=extract_year, reverse=True)
    return finnish_like, yki_candidates, real_life_candidates


async def _discover_recommendations(
    *,
    client: KorpDiscoveryClient,
    lemma: str,
    include_protected: bool,
    probe_limit: int,
) -> tuple[CorpusRecommendations, list[ProbeResult]]:
    info = await client.info()
    corpora: list[str] = list(info.get("corpora", []))
    protected: set[str] = set(info.get("protected_corpora", []))
    _, yki_candidates, real_life_candidates = _find_candidates(
        corpora=corpora,
        protected_corpora=protected,
        include_protected=include_protected,
    )

    if probe_limit <= 0:
        probe_targets = _uniq_preserve(yki_candidates + real_life_candidates)
    else:
        yki_budget = max(1, probe_limit // 2)
        real_budget = max(1, probe_limit - yki_budget)

        primary = yki_candidates[:yki_budget] + real_life_candidates[:real_budget]
        secondary = yki_candidates[yki_budget:] + real_life_candidates[real_budget:]
        probe_targets = _uniq_preserve(primary + secondary)[:probe_limit]

    probe_results = await _probe_many(client=client, corpora=probe_targets, lemma=lemma)

    hits_by_corpus = {
        result.corpus: result.hits
        for result in probe_results
        if result.error is None and result.hits is not None
    }
    recommendations = build_recommendations(
        yki_candidates=yki_candidates,
        real_life_candidates=real_life_candidates,
        hits_by_corpus=hits_by_corpus,
    )
    return recommendations, probe_results


def _json_list(value: list[str]) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _print_search_results(
    *,
    corpora: list[str],
    protected: set[str],
    limit: int,
) -> None:
    print("corpus\tpublic\tyear")
    for corpus in corpora[:limit]:
        public_flag = "yes" if corpus not in protected else "no"
        print(f"{corpus}\t{public_flag}\t{extract_year(corpus)}")


async def _cmd_search(args: argparse.Namespace) -> int:
    client = KorpDiscoveryClient(base_url=args.base_url)
    info = await client.info()
    corpora: list[str] = list(info.get("corpora", []))
    protected: set[str] = set(info.get("protected_corpora", []))

    if not args.include_protected:
        corpora = [c for c in corpora if c not in protected]

    if args.query:
        q = args.query.lower()
        corpora = [c for c in corpora if q in c.lower()]

    if args.regex:
        rx = re.compile(args.regex)
        corpora = [c for c in corpora if rx.search(c)]

    corpora = sorted(corpora, key=lambda c: (extract_year(c), c), reverse=True)
    _print_search_results(corpora=corpora, protected=protected, limit=args.limit)
    return 0


async def _cmd_probe(args: argparse.Namespace) -> int:
    client = KorpDiscoveryClient(base_url=args.base_url)
    results = await _probe_many(client=client, corpora=args.corpora, lemma=args.lemma)
    print("corpus\thits\terror")
    for row in results:
        hits_text = "" if row.hits is None else str(row.hits)
        error_text = row.error or ""
        print(f"{row.corpus}\t{hits_text}\t{error_text}")
    return 0


def _print_recommendations(
    *,
    recommendations: CorpusRecommendations,
    base_url: str,
    probe_results: list[ProbeResult],
    as_json: bool,
) -> None:
    if as_json:
        payload = {
            "korp_base_url": base_url,
            "default_corpora": recommendations.default_corpora,
            "yki_corpora": recommendations.yki_corpora,
            "real_life_corpora": recommendations.real_life_corpora,
            "note": "Update src/yki/core/corpus_profiles.py manually; corpora are no longer configured via .env.",
            "probed": [
                {"corpus": item.corpus, "hits": item.hits, "error": item.error}
                for item in probe_results
            ],
        }
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return

    print("Recommended Korp corpora:")
    print(f"- base_url: {base_url}")
    print(f"- default_corpora: {recommendations.default_corpora}")
    print(f"- yki_corpora: {recommendations.yki_corpora}")
    print(f"- real_life_corpora: {recommendations.real_life_corpora}")
    print(
        "\nNote: corpus names/weights are managed in src/yki/core/corpus_profiles.py "
        "(not in .env)."
    )

    successful = [r for r in probe_results if r.error is None and (r.hits or 0) > 0]
    failed = [r for r in probe_results if r.error is not None]
    print(
        f"\nProbed corpora: total={len(probe_results)} success={len(successful)} failed={len(failed)}"
    )


async def _cmd_recommend(args: argparse.Namespace) -> int:
    client = KorpDiscoveryClient(base_url=args.base_url)
    recommendations, probe_results = await _discover_recommendations(
        client=client,
        lemma=args.lemma,
        include_protected=args.include_protected,
        probe_limit=args.probe_limit,
    )
    _print_recommendations(
        recommendations=recommendations,
        base_url=args.base_url,
        probe_results=probe_results,
        as_json=args.json,
    )
    return 0


async def _cmd_update_env(args: argparse.Namespace) -> int:
    client = KorpDiscoveryClient(base_url=args.base_url)
    recommendations, probe_results = await _discover_recommendations(
        client=client,
        lemma=args.lemma,
        include_protected=args.include_protected,
        probe_limit=args.probe_limit,
    )

    updates = {
        "YKI_KORP_BASE_URL": args.base_url,
    }

    env_path = Path(args.env_file)
    lines = _load_env_lines(env_path)
    for key, value in updates.items():
        lines = upsert_env_lines(lines, key, value)

    if args.dry_run:
        print(f"Dry run: {env_path} will be updated with:")
        for key, value in updates.items():
            print(f"{key}={value}")
    else:
        _dump_env_lines(env_path, lines)
        print(f"Updated {env_path}")
        for key, value in updates.items():
            print(f"{key}={value}")

    successful = [r for r in probe_results if r.error is None and (r.hits or 0) > 0]
    print(f"Validated corpora with positive hits: {len(successful)}")
    print(
        "Recommended corpora were NOT written to .env. "
        "Update src/yki/core/corpus_profiles.py manually if you want to change corpus map/weights."
    )
    print(f"default_corpora={_json_list(recommendations.default_corpora)}")
    print(f"yki_corpora={_json_list(recommendations.yki_corpora)}")
    print(f"real_life_corpora={_json_list(recommendations.real_life_corpora)}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    settings = Settings()

    parser = argparse.ArgumentParser(description="Korp corpus discovery and maintenance utility")
    parser.add_argument(
        "--base-url",
        default=settings.korp_base_url,
        help="Korp API base URL",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    search = subparsers.add_parser("search", help="Search available corpora from Korp info()")
    search.add_argument("--query", default="", help="Case-insensitive substring filter")
    search.add_argument("--regex", default="", help="Regex filter for corpus names")
    search.add_argument("--limit", type=int, default=100, help="Max rows to print")
    search.add_argument(
        "--include-protected",
        action="store_true",
        help="Include corpora requiring authentication",
    )

    probe = subparsers.add_parser("probe", help="Probe specific corpora with a lemma query")
    probe.add_argument(
        "--corpora",
        nargs="+",
        required=True,
        help="Space-separated corpus names",
    )
    probe.add_argument("--lemma", default="olla", help="Lemma for probe query")

    recommend = subparsers.add_parser(
        "recommend",
        help="Recommend best current corpora for YKI and real-life modes",
    )
    recommend.add_argument("--lemma", default="olla", help="Lemma used for corpus validation")
    recommend.add_argument(
        "--probe-limit",
        type=int,
        default=120,
        help="Maximum number of candidate corpora to probe",
    )
    recommend.add_argument("--json", action="store_true", help="Print JSON output")
    recommend.add_argument(
        "--include-protected",
        action="store_true",
        help="Include protected corpora in candidate selection",
    )

    update_env = subparsers.add_parser(
        "update-env",
        help="Update only YKI_KORP_BASE_URL in .env and print corpus recommendations",
    )
    update_env.add_argument("--env-file", default=".env", help="Path to .env file")
    update_env.add_argument("--lemma", default="olla", help="Lemma used for validation")
    update_env.add_argument(
        "--probe-limit",
        type=int,
        default=120,
        help="Maximum number of candidate corpora to probe",
    )
    update_env.add_argument("--dry-run", action="store_true", help="Print changes without writing")
    update_env.add_argument(
        "--include-protected",
        action="store_true",
        help="Include protected corpora in candidate selection",
    )

    return parser


async def _run(args: argparse.Namespace) -> int:
    if args.command == "search":
        return await _cmd_search(args)
    if args.command == "probe":
        return await _cmd_probe(args)
    if args.command == "recommend":
        return await _cmd_recommend(args)
    if args.command == "update-env":
        return await _cmd_update_env(args)
    raise ValueError(f"Unknown command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
