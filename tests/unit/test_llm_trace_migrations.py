"""Tests for LLM trace DB versioned migrations."""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from yki.db.llm_trace_migrations import (
    LLM_TRACE_SCHEMA_VERSION,
    apply_llm_trace_migrations,
)


@pytest.fixture
async def fresh_db(tmp_path):
    db_path = tmp_path / "llm_trace.sqlite"
    db = await aiosqlite.connect(db_path)
    db.row_factory = aiosqlite.Row
    yield db
    await db.close()


async def _table_names(db: aiosqlite.Connection) -> set[str]:
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ) as cur:
        return {row[0] for row in await cur.fetchall()}


async def _table_columns(db: aiosqlite.Connection, table_name: str) -> set[str]:
    async with db.execute(f"PRAGMA table_info({table_name})") as cur:
        return {str(row[1]) for row in await cur.fetchall()}


async def _get_version(db: aiosqlite.Connection) -> int:
    async with db.execute(
        "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
    ) as cur:
        row = await cur.fetchone()
    return int(row[0]) if row else 0


@pytest.mark.asyncio
async def test_fresh_db_creates_all_tables(fresh_db):
    await apply_llm_trace_migrations(fresh_db)

    tables = await _table_names(fresh_db)
    expected = {"schema_version", "llm_trace_entries"}
    assert tables == expected

    version = await _get_version(fresh_db)
    assert version == LLM_TRACE_SCHEMA_VERSION


@pytest.mark.asyncio
async def test_llm_trace_entries_columns(fresh_db):
    await apply_llm_trace_migrations(fresh_db)

    columns = await _table_columns(fresh_db, "llm_trace_entries")
    expected = {
        "id",
        "trace_id",
        "created_at",
        "workflow",
        "call_kind",
        "provider",
        "model",
        "transport_requested",
        "transport_actual",
        "schema_name",
        "prompt_task_id",
        "prompt_version",
        "prompt_fingerprint",
        "prompt_content_hash",
        "schema_hash",
        "provider_attempt_id",
        "provider_attempt_no",
        "provider_outcome",
        "thread_id",
        "thread_role",
        "tool_attestation",
        "sdk_version",
        "runtime_version",
        "cleanup_status",
        "run_kind",
        "run_id",
        "stage_key",
        "attempt_no",
        "custom_id",
        "batch_job_name",
        "trace_group_id",
        "file_relpath",
        "error_text",
    }
    assert columns == expected


@pytest.mark.asyncio
async def test_idempotent_migration(fresh_db):
    await apply_llm_trace_migrations(fresh_db)
    await apply_llm_trace_migrations(fresh_db)

    version = await _get_version(fresh_db)
    assert version == LLM_TRACE_SCHEMA_VERSION


@pytest.mark.asyncio
async def test_concurrent_fresh_bootstrap_is_atomic(tmp_path):
    path = tmp_path / "concurrent-llm-trace.sqlite"
    first = await aiosqlite.connect(path, timeout=30)
    second = await aiosqlite.connect(path, timeout=30)
    try:
        await asyncio.gather(
            apply_llm_trace_migrations(first),
            apply_llm_trace_migrations(second),
        )
        assert await _get_version(first) == await _get_version(second) == LLM_TRACE_SCHEMA_VERSION
        assert await _table_names(first) == await _table_names(second)
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_incompatible_future_version_raises(fresh_db):
    await apply_llm_trace_migrations(fresh_db)
    await fresh_db.execute("DELETE FROM schema_version")
    await fresh_db.execute(
        "INSERT INTO schema_version (version) VALUES (?)",
        (LLM_TRACE_SCHEMA_VERSION + 99,),
    )
    await fresh_db.commit()

    with pytest.raises(RuntimeError, match="Incompatible"):
        await apply_llm_trace_migrations(fresh_db)


@pytest.mark.asyncio
async def test_incompatible_old_version_raises(fresh_db):
    await fresh_db.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
    await fresh_db.execute("INSERT INTO schema_version (version) VALUES (-1)")
    await fresh_db.commit()

    with pytest.raises(RuntimeError, match="Incompatible"):
        await apply_llm_trace_migrations(fresh_db)


@pytest.mark.asyncio
async def test_incompatible_unversioned_tables_raises(fresh_db):
    await fresh_db.executescript(
        "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY);"
    )
    await fresh_db.executescript("CREATE TABLE IF NOT EXISTS some_random_table (id INTEGER);")

    with pytest.raises(RuntimeError, match="Incompatible"):
        await apply_llm_trace_migrations(fresh_db)
