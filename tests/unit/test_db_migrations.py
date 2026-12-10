"""Tests for the canonical fresh-only per-user schema v6."""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from yki.db.migrations import (
    SCHEMA_VERSION,
    apply_migrations,
)


@pytest.fixture
async def fresh_db(tmp_path):
    db = await aiosqlite.connect(tmp_path / "user.sqlite")
    db.row_factory = aiosqlite.Row
    yield db
    await db.close()


async def _table_names(db: aiosqlite.Connection) -> set[str]:
    async with db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ) as cursor:
        return {str(row[0]) for row in await cursor.fetchall()}


async def _versions(db: aiosqlite.Connection) -> list[int]:
    async with db.execute("SELECT version FROM schema_version ORDER BY version") as cursor:
        return [int(row[0]) for row in await cursor.fetchall()]


async def test_fresh_db_creates_only_canonical_v6_tables(fresh_db):
    await apply_migrations(fresh_db)

    assert await _table_names(fresh_db) == {
        "schema_version",
        "settings",
        "sessions",
        "user_clock",
        "user_pair_state",
        "user_lemma_state",
        "user_form_state",
        "active_session_state",
        "scheduler_outbox",
        "generation_trigger_events",
    }
    assert await _versions(fresh_db) == [6]
    assert SCHEMA_VERSION == 6
    assert {"card_progress", "topic_card_pointer"}.isdisjoint(await _table_names(fresh_db))


async def test_singletons_defaults_and_foreign_keys_are_initialized(fresh_db):
    await apply_migrations(fresh_db)
    async with fresh_db.execute("PRAGMA foreign_keys") as cursor:
        assert int((await cursor.fetchone())[0]) == 1
    async with fresh_db.execute("SELECT * FROM user_clock") as cursor:
        clock = await cursor.fetchone()
    assert (clock["id"], clock["activity_seq"], clock["next_decision_seq"]) == (1, 0, 1)
    async with fresh_db.execute("SELECT key, value FROM settings") as cursor:
        settings = {str(row["key"]): str(row["value"]) for row in await cursor.fetchall()}
    assert settings == {
        "grammar_note_level": "standard",
        "topics": "[]",
        "tts_speed": "normal",
    }
    async with fresh_db.execute("PRAGMA table_info(user_pair_state)") as cursor:
        pair_columns = {str(row[1]) for row in await cursor.fetchall()}
    async with fresh_db.execute("PRAGMA table_info(active_session_state)") as cursor:
        decision_columns = {str(row[1]) for row in await cursor.fetchall()}
    async with fresh_db.execute("PRAGMA foreign_key_list(generation_trigger_events)") as cursor:
        trigger_foreign_keys = {
            (str(row[2]), str(row[3]), str(row[4])) for row in await cursor.fetchall()
        }
    assert "last_novel_kind" in pair_columns
    assert "policy_version" in decision_columns
    assert trigger_foreign_keys == {
        ("sessions", "session_id", "id"),
    }


async def test_idempotent_apply_keeps_data_and_single_version_row(fresh_db):
    await apply_migrations(fresh_db)
    await fresh_db.execute(
        "INSERT INTO user_pair_state "
        "(pair_id, topic_id, mode, policy_version, created_at, updated_at) "
        "VALUES (1, 'topic', 'yki', 'v1', '2026-01-01', '2026-01-01')"
    )
    await fresh_db.commit()

    await apply_migrations(fresh_db)

    assert await _versions(fresh_db) == [SCHEMA_VERSION]
    async with fresh_db.execute("SELECT COUNT(*) FROM user_pair_state") as cursor:
        assert int((await cursor.fetchone())[0]) == 1


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 7, 100])
async def test_unsupported_versions_require_wipe_without_mutation(fresh_db, version):
    await fresh_db.executescript(
        "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY);"
        "CREATE TABLE retained (value TEXT);"
        f"INSERT INTO schema_version VALUES ({version});"
        "INSERT INTO retained VALUES ('keep');"
    )
    await fresh_db.commit()

    with pytest.raises(RuntimeError, match="Wipe the user SQLite DB"):
        await apply_migrations(fresh_db)

    async with fresh_db.execute("SELECT value FROM retained") as cursor:
        assert str((await cursor.fetchone())[0]) == "keep"
    assert await _versions(fresh_db) == [version]


async def test_populated_unversioned_db_requires_wipe_without_mutation(fresh_db):
    await fresh_db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    await fresh_db.execute("INSERT INTO settings VALUES ('sentinel', 'keep')")
    await fresh_db.commit()

    with pytest.raises(RuntimeError, match="Incompatible unversioned per-user database"):
        await apply_migrations(fresh_db)

    async with fresh_db.execute("SELECT value FROM settings WHERE key = 'sentinel'") as cursor:
        assert str((await cursor.fetchone())[0]) == "keep"
    assert await _table_names(fresh_db) == {"settings"}


async def test_concurrent_fresh_user_bootstrap_is_atomic(tmp_path):
    path = tmp_path / "concurrent-user.sqlite"
    first = await aiosqlite.connect(path, timeout=30)
    second = await aiosqlite.connect(path, timeout=30)
    try:
        await first.execute("PRAGMA busy_timeout=30000")
        await second.execute("PRAGMA busy_timeout=30000")
        await asyncio.gather(apply_migrations(first), apply_migrations(second))
        assert await _versions(first) == await _versions(second) == [SCHEMA_VERSION]
        assert await _table_names(first) == await _table_names(second)
    finally:
        await first.close()
        await second.close()


async def test_schema_constraints_reject_duplicate_pair_and_multiple_pending_shape(fresh_db):
    await apply_migrations(fresh_db)
    await fresh_db.execute(
        "INSERT INTO user_pair_state "
        "(pair_id, topic_id, mode, policy_version, created_at, updated_at) "
        "VALUES (1, 'topic', 'yki', 'v1', '2026-01-01', '2026-01-01')"
    )
    await fresh_db.commit()
    with pytest.raises(aiosqlite.IntegrityError):
        await fresh_db.execute(
            "INSERT INTO user_pair_state "
            "(pair_id, topic_id, mode, policy_version, created_at, updated_at) "
            "VALUES (2, 'topic', 'yki', 'v1', '2026-01-01', '2026-01-01')"
        )
    await fresh_db.rollback()
    with pytest.raises(aiosqlite.IntegrityError):
        await fresh_db.execute(
            "INSERT INTO user_lemma_state "
            "(pair_lemma_id, pair_id, lexeme_id, learning_rank, lemma, "
            "pending_learning_item_id, created_at, updated_at) "
            "VALUES (10, 1, 20, 1, 'hei', 30, '2026-01-01', '2026-01-01')"
        )
    await fresh_db.rollback()
