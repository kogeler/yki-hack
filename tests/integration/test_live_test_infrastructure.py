"""Integration guard: live conftest trace_sink wiring.

Verifies that the live test infrastructure (LLMTraceSink → LLMTraceRepo →
llm_trace.sqlite) correctly records traces when generate() is called,
matching the wiring pattern used in tests/live/conftest.py.

This guards against future conftest changes that might break trace wiring.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from yki.db.llm_trace_repo import LLMTraceRepo
from yki.llm.trace_sink import LLMTraceSink


@pytest.mark.asyncio
async def test_trace_sink_records_trace_on_generate(tmp_path: Path):
    """LLMTraceSink.record_online_call produces a trace entry in llm_trace.sqlite.

    Recreates the wiring from live conftest (LLMTraceRepo → LLMTraceSink)
    and verifies that a generate-equivalent call writes to the DB and sets
    last_trace_id().
    """
    trace_dir = tmp_path / "llm_traces"
    trace_dir.mkdir()
    db_path = trace_dir / "llm_trace.sqlite"
    repo = LLMTraceRepo(db_path=db_path, trace_dir=trace_dir)
    sink = LLMTraceSink(repo)

    LLMTraceSink.clear_last_trace_id()
    assert LLMTraceSink.last_trace_id() == ""

    await sink.record_online_call(
        provider="google",
        model="test-model",
        schema_name="TopicSeedsOutput",
        system_prompt="test system prompt",
        user_prompt="test user prompt",
        output_text='{"lemmas": ["olla"]}',
        transport_requested="online",
        transport_actual="online",
    )

    trace_id = LLMTraceSink.last_trace_id()
    assert trace_id, "LLMTraceSink.last_trace_id() should be non-empty after record_online_call"

    # Verify the trace is actually in the DB
    import aiosqlite

    async with aiosqlite.connect(db_path) as db:
        async with db.execute(
            "SELECT trace_id, schema_name, provider FROM llm_trace_entries WHERE trace_id = ?",
            (trace_id,),
        ) as cursor:
            row = await cursor.fetchone()
            assert row is not None, f"trace_id={trace_id} not found in llm_trace.sqlite"
            assert row[1] == "TopicSeedsOutput"
            assert row[2] == "google"

    # Verify the trace file exists on disk
    file_relpath = await repo.read_trace_file(trace_id)
    assert file_relpath is not None, f"Trace file for trace_id={trace_id} not found on disk"

    await sink.close()
