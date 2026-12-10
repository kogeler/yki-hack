"""Tests for Korp maintenance utility helpers."""

from __future__ import annotations

import pytest

from yki.defaults import DEFAULT_KORP_BASE_URL
from yki.tools.korp_catalog import (
    build_recommendations,
    extract_year,
    upsert_env_lines,
)


def test_extract_year_returns_max_embedded_year():
    assert extract_year("KLK_FI_V2_2021") == 2021
    assert extract_year("YLENEWS_FI_2011_2018_SELKO_S") == 2018
    assert extract_year("NO_YEAR_CORPUS") == -1


def test_build_recommendations_prefers_latest_klk_and_ylenews():
    recommendations = build_recommendations(
        yki_candidates=[
            "KLK_FI_V2_2020",
            "KLK_FI_V2_2021",
            "YLENEWS_FI_2023_S",
            "YLENEWS_FI_2024_S",
        ],
        real_life_candidates=["OPENSUB_FI_2016", "OPENSUB_FI_2017"],
        hits_by_corpus={
            "KLK_FI_V2_2020": 100,
            "KLK_FI_V2_2021": 200,
            "YLENEWS_FI_2023_S": 300,
            "YLENEWS_FI_2024_S": 400,
            "OPENSUB_FI_2016": 50,
            "OPENSUB_FI_2017": 60,
        },
    )

    assert recommendations.default_corpora == ["KLK_FI_V2_2021"]
    assert recommendations.yki_corpora == ["KLK_FI_V2_2021", "YLENEWS_FI_2024_S"]
    assert recommendations.real_life_corpora == ["OPENSUB_FI_2017"]


def test_build_recommendations_uses_fallback_when_klk_missing():
    recommendations = build_recommendations(
        yki_candidates=["YLENEWS_FI_2024_S", "YLENEWS_FI_2023_S"],
        real_life_candidates=["OPENSUB_FI_2017"],
        hits_by_corpus={
            "YLENEWS_FI_2023_S": 100,
            "YLENEWS_FI_2024_S": 200,
            "OPENSUB_FI_2017": 150,
        },
    )

    assert recommendations.default_corpora == ["YLENEWS_FI_2024_S"]
    assert recommendations.yki_corpora[0] == "YLENEWS_FI_2024_S"
    assert recommendations.real_life_corpora == ["OPENSUB_FI_2017"]


def test_build_recommendations_raises_when_no_viable_corpora():
    with pytest.raises(RuntimeError, match="No viable Korp corpora found"):
        build_recommendations(
            yki_candidates=["KLK_FI_V2_2021"],
            real_life_candidates=["OPENSUB_FI_2017"],
            hits_by_corpus={"KLK_FI_V2_2021": 0, "OPENSUB_FI_2017": 0},
        )


def test_upsert_env_lines_replaces_and_appends():
    lines = [
        "YKI_TELEGRAM_TOKEN=abc",
        "YKI_KORP_BASE_URL=https://old.example/korp.cgi",
    ]
    lines = upsert_env_lines(
        lines,
        "YKI_KORP_BASE_URL",
        DEFAULT_KORP_BASE_URL,
    )
    lines = upsert_env_lines(lines, "YKI_LOG_LEVEL", "DEBUG")

    assert f"YKI_KORP_BASE_URL={DEFAULT_KORP_BASE_URL}" in lines
    assert "YKI_LOG_LEVEL=DEBUG" in lines
