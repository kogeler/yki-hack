"""Tests for provider attestation from persisted live trace rows."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from tests.live_support.trace_attestation import attest_live_trace_provider


def _trace_db(path: Path, rows: list[tuple[str, str]]) -> Path:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            """CREATE TABLE llm_trace_entries (
                   id INTEGER PRIMARY KEY,
                   trace_id TEXT NOT NULL,
                   provider TEXT NOT NULL,
                   model TEXT NOT NULL,
                   transport_requested TEXT NOT NULL,
                   transport_actual TEXT NOT NULL,
                   error_text TEXT NOT NULL
               )"""
        )
        db.executemany(
            """INSERT INTO llm_trace_entries
               (trace_id, provider, model, transport_requested,
                transport_actual, error_text)
               VALUES (?, ?, 'model', 'provider_default', 'online', ?)""",
            [(f"trace-{index}", provider, error) for index, (provider, error) in enumerate(rows)],
        )
    return path


def test_attestation_accepts_only_selected_provider(tmp_path: Path):
    db_path = _trace_db(tmp_path / "trace.sqlite", [("codex", ""), ("codex", "")])

    result = attest_live_trace_provider(
        db_path,
        expected_provider="codex",
        require_traces=True,
    )

    assert result["providers"] == ["codex"]
    assert result["trace_entries"] == 2
    assert result["failures"] == []


def test_attestation_rejects_provider_mismatch_and_trace_error(tmp_path: Path):
    db_path = _trace_db(
        tmp_path / "trace.sqlite",
        [("codex", ""), ("openai", "provider failure")],
    )

    result = attest_live_trace_provider(
        db_path,
        expected_provider="codex",
        require_traces=True,
    )

    assert result["providers"] == ["codex", "openai"]
    assert len(result["failures"]) == 2
    assert result["error_trace_ids"] == ["trace-1"]


def test_attestation_can_require_at_least_one_trace(tmp_path: Path):
    result = attest_live_trace_provider(
        tmp_path / "missing.sqlite",
        expected_provider="codex",
        require_traces=True,
    )

    assert result["trace_entries"] == 0
    assert result["failures"] == ["no LLM trace entries found"]
