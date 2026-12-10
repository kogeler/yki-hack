"""Canonical fresh-only bootstrap for the LLM trace SQLite database."""

from __future__ import annotations

import logging

import aiosqlite

from yki.db.sqlite_script import execute_sql_script

LOGGER = logging.getLogger(__name__)
LLM_TRACE_SCHEMA_VERSION = 2

SCHEMA_VERSION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);
"""

LLM_TRACE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS llm_trace_entries (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id            TEXT    NOT NULL UNIQUE,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    workflow            TEXT    NOT NULL DEFAULT 'unknown',
    call_kind           TEXT    NOT NULL,
    provider            TEXT    NOT NULL,
    model               TEXT    NOT NULL DEFAULT '',
    transport_requested TEXT    NOT NULL DEFAULT '',
    transport_actual    TEXT    NOT NULL DEFAULT '',
    schema_name         TEXT    NOT NULL DEFAULT '',
    prompt_task_id      TEXT    NOT NULL DEFAULT '',
    prompt_version      TEXT    NOT NULL DEFAULT '',
    prompt_fingerprint  TEXT    NOT NULL DEFAULT '',
    prompt_content_hash TEXT    NOT NULL DEFAULT '',
    schema_hash         TEXT    NOT NULL DEFAULT '',
    provider_attempt_id TEXT    NOT NULL DEFAULT '',
    provider_attempt_no INTEGER,
    provider_outcome    TEXT    NOT NULL DEFAULT '',
    thread_id           TEXT    NOT NULL DEFAULT '',
    thread_role         TEXT    NOT NULL DEFAULT '',
    tool_attestation    TEXT    NOT NULL DEFAULT '',
    sdk_version         TEXT    NOT NULL DEFAULT '',
    runtime_version     TEXT    NOT NULL DEFAULT '',
    cleanup_status      TEXT    NOT NULL DEFAULT '',
    run_kind            TEXT    NOT NULL DEFAULT '',
    run_id              INTEGER,
    stage_key           TEXT    NOT NULL DEFAULT '',
    attempt_no          INTEGER,
    custom_id           TEXT    NOT NULL DEFAULT '',
    batch_job_name      TEXT    NOT NULL DEFAULT '',
    trace_group_id      TEXT    NOT NULL DEFAULT '',
    file_relpath        TEXT    NOT NULL DEFAULT '',
    error_text          TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_llm_trace_entries_workflow
    ON llm_trace_entries (workflow, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_trace_entries_run
    ON llm_trace_entries (run_id, stage_key);
CREATE INDEX IF NOT EXISTS idx_llm_trace_entries_group
    ON llm_trace_entries (trace_group_id)
    WHERE trace_group_id != '';
CREATE INDEX IF NOT EXISTS idx_llm_trace_entries_batch_job
    ON llm_trace_entries (batch_job_name)
    WHERE batch_job_name != '';
CREATE INDEX IF NOT EXISTS idx_llm_trace_entries_prompt
    ON llm_trace_entries (prompt_task_id, prompt_fingerprint, created_at)
    WHERE prompt_fingerprint != '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_llm_trace_entries_provider_attempt
    ON llm_trace_entries (provider, provider_attempt_id)
    WHERE provider_attempt_id != '';
"""


async def apply_llm_trace_migrations(db: aiosqlite.Connection) -> None:
    """Create canonical V2 atomically or reject incompatible databases."""
    LOGGER.debug("Ensuring canonical LLM trace schema version=%d", LLM_TRACE_SCHEMA_VERSION)
    await db.execute("PRAGMA busy_timeout=5000")
    await db.execute("BEGIN IMMEDIATE")
    try:
        await execute_sql_script(db, SCHEMA_VERSION_TABLE_SQL)
        current_version = await _get_current_version(db)

        if current_version == 0:
            non_version_tables = await _has_non_version_tables(db)
            if non_version_tables:
                raise RuntimeError(
                    "Incompatible unversioned LLM trace database detected. "
                    "Wipe llm_trace.sqlite for this application version."
                )
            await execute_sql_script(db, LLM_TRACE_SCHEMA_SQL)
            await _set_current_version(db, LLM_TRACE_SCHEMA_VERSION)
        elif current_version != LLM_TRACE_SCHEMA_VERSION:
            raise RuntimeError(
                "Incompatible LLM trace schema version detected: "
                f"found={current_version} expected={LLM_TRACE_SCHEMA_VERSION}. "
                "Wipe llm_trace.sqlite for this application version."
            )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise

    LOGGER.debug("LLM trace schema ready version=%d", LLM_TRACE_SCHEMA_VERSION)


async def _get_current_version(db: aiosqlite.Connection) -> int:
    async with db.execute(
        "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
    ) as cursor:
        row = await cursor.fetchone()
    return int(row[0]) if row else 0


async def _set_current_version(db: aiosqlite.Connection, version: int) -> None:
    await db.execute("DELETE FROM schema_version")
    await db.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))


async def _has_non_version_tables(db: aiosqlite.Connection) -> bool:
    async with db.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
          AND name != 'schema_version'
        LIMIT 1
        """
    ) as cursor:
        row = await cursor.fetchone()
    return row is not None
