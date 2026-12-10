"""Provider attestation derived exclusively from persisted live LLM traces."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


def attest_live_trace_provider(
    trace_db_path: Path,
    *,
    expected_provider: str,
    require_traces: bool,
) -> dict[str, Any]:
    """Return a falsifiable provider attestation for one worker trace database."""
    normalized_expected = expected_provider.strip().lower()
    failures: list[str] = []
    rows: list[sqlite3.Row] = []
    if trace_db_path.is_file():
        with closing(sqlite3.connect(trace_db_path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT trace_id, provider, model, transport_requested,
                          transport_actual, error_text
                   FROM llm_trace_entries
                   ORDER BY id"""
            ).fetchall()

    providers = sorted({str(row["provider"]).strip().lower() for row in rows})
    models = sorted({str(row["model"]).strip() for row in rows})
    actual_transports = sorted({str(row["transport_actual"]).strip() for row in rows})
    error_trace_ids = [str(row["trace_id"]) for row in rows if str(row["error_text"]).strip()]
    if require_traces and not rows:
        failures.append("no LLM trace entries found")
    if rows and providers != [normalized_expected]:
        failures.append(
            f"provider mismatch: expected={[normalized_expected]!r} actual={providers!r}"
        )
    if error_trace_ids:
        failures.append(f"{len(error_trace_ids)} trace entries contain errors")

    return {
        "actual_transports": actual_transports,
        "error_trace_ids": error_trace_ids,
        "expected_provider": normalized_expected,
        "failures": failures,
        "models": models,
        "providers": providers,
        "trace_database": str(trace_db_path),
        "trace_entries": len(rows),
    }
