"""Canonical fresh-only per-user SQLite bootstrap."""

from __future__ import annotations

import asyncio
import logging
import sqlite3

import aiosqlite

from yki.db.sqlite_script import execute_sql_script

SCHEMA_VERSION = 6
LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);
"""

TARGET_SCHEMA_CORE_SQL = """
CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id        TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('yki', 'real_life')),
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    units_completed INTEGER NOT NULL DEFAULT 0 CHECK (units_completed >= 0),
    units_correct   INTEGER NOT NULL DEFAULT 0 CHECK (
        units_correct >= 0 AND units_correct <= units_completed
    )
);

CREATE TABLE user_clock (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    activity_seq      INTEGER NOT NULL DEFAULT 0 CHECK (activity_seq >= 0),
    next_decision_seq INTEGER NOT NULL DEFAULT 1 CHECK (next_decision_seq >= 1),
    updated_at        TEXT NOT NULL
);

CREATE TABLE user_pair_state (
    pair_id                    INTEGER PRIMARY KEY,
    topic_id                   TEXT NOT NULL,
    mode                       TEXT NOT NULL CHECK (mode IN ('yki', 'real_life')),
    next_new_lemma_rank        INTEGER NOT NULL DEFAULT 1 CHECK (next_new_lemma_rank >= 1),
    novel_presentation_seq     INTEGER NOT NULL DEFAULT 0 CHECK (novel_presentation_seq >= 0),
    new_lane_phase             INTEGER NOT NULL DEFAULT 0 CHECK (new_lane_phase BETWEEN 0 AND 3),
    known_form_debt            INTEGER NOT NULL DEFAULT 0 CHECK (known_form_debt BETWEEN 0 AND 8),
    last_novel_decision_id     INTEGER,
    last_novel_kind            TEXT CHECK (last_novel_kind IN ('new_lemma', 'known_form')),
    last_completed_activity_seq INTEGER NOT NULL DEFAULT 0 CHECK (last_completed_activity_seq >= 0),
    policy_version             TEXT NOT NULL,
    created_at                 TEXT NOT NULL,
    updated_at                 TEXT NOT NULL
);

CREATE UNIQUE INDEX idx_user_pair_topic_mode
ON user_pair_state (topic_id, mode);

CREATE TABLE user_lemma_state (
    pair_lemma_id                   INTEGER PRIMARY KEY,
    pair_id                         INTEGER NOT NULL REFERENCES user_pair_state(pair_id) ON DELETE CASCADE,
    lexeme_id                       INTEGER NOT NULL,
    learning_rank                   INTEGER NOT NULL CHECK (learning_rank >= 1),
    lemma                           TEXT NOT NULL,
    first_presented_at              TEXT,
    first_presented_activity_seq    INTEGER CHECK (first_presented_activity_seq >= 0),
    highest_unlocked_stage          TEXT NOT NULL DEFAULT 'core' CHECK (
        highest_unlocked_stage IN ('core', 'common', 'secondary', 'rare')
    ),
    stage_unlocked_at               TEXT,
    stage_unlocked_activity_seq     INTEGER CHECK (stage_unlocked_activity_seq >= 0),
    last_form_presented_at          TEXT,
    last_form_presented_activity_seq INTEGER CHECK (last_form_presented_activity_seq >= 0),
    last_form_presented_novel_seq   INTEGER CHECK (last_form_presented_novel_seq >= 0),
    pending_learning_item_id        INTEGER,
    pending_eligible_at             TEXT,
    pending_eligible_novel_seq      INTEGER CHECK (pending_eligible_novel_seq >= 0),
    state_version                   INTEGER NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    created_at                      TEXT NOT NULL,
    updated_at                      TEXT NOT NULL,
    UNIQUE (pair_id, learning_rank),
    UNIQUE (pair_id, lexeme_id),
    CHECK (
        (pending_learning_item_id IS NULL AND pending_eligible_at IS NULL
         AND pending_eligible_novel_seq IS NULL)
        OR
        (pending_learning_item_id IS NOT NULL AND pending_eligible_at IS NOT NULL
         AND pending_eligible_novel_seq IS NOT NULL)
    )
);

CREATE INDEX idx_user_lemma_pair_rank
ON user_lemma_state (pair_id, learning_rank);

CREATE TABLE user_form_state (
    learning_item_id              INTEGER PRIMARY KEY,
    pair_id                       INTEGER NOT NULL REFERENCES user_pair_state(pair_id) ON DELETE CASCADE,
    pair_lemma_id                 INTEGER NOT NULL REFERENCES user_lemma_state(pair_lemma_id) ON DELETE CASCADE,
    lexeme_id                     INTEGER NOT NULL,
    lexeme_form_id                INTEGER NOT NULL,
    last_card_version_id          INTEGER NOT NULL,
    topic_id                      TEXT NOT NULL,
    mode                          TEXT NOT NULL CHECK (mode IN ('yki', 'real_life')),
    learning_rank                 INTEGER NOT NULL CHECK (learning_rank >= 1),
    lemma                         TEXT NOT NULL,
    slot_id                       TEXT NOT NULL,
    stage                         TEXT NOT NULL CHECK (stage IN ('core', 'common', 'secondary', 'rare')),
    is_anchor                     INTEGER NOT NULL CHECK (is_anchor IN (0, 1)),
    catalog_content_signature     TEXT NOT NULL,
    projection_signature          TEXT NOT NULL,
    ranking_policy_version        TEXT NOT NULL,
    first_presented_at            TEXT NOT NULL,
    last_presented_at             TEXT NOT NULL,
    presentation_count            INTEGER NOT NULL DEFAULT 1 CHECK (presentation_count >= 1),
    last_presentation_decision_id INTEGER NOT NULL UNIQUE,
    failure_application_id        TEXT,
    success_application_id        TEXT,
    last_answer                   TEXT,
    last_quality                  INTEGER CHECK (last_quality BETWEEN 0 AND 5),
    attempts                      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    failures                      INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
    lapses                        INTEGER NOT NULL DEFAULT 0 CHECK (lapses >= 0),
    correct_streak                INTEGER NOT NULL DEFAULT 0 CHECK (correct_streak >= 0),
    easiness                      REAL NOT NULL DEFAULT 2.5 CHECK (easiness >= 1.3),
    repetitions                   INTEGER NOT NULL DEFAULT 0 CHECK (repetitions >= 0),
    interval_days                 INTEGER NOT NULL DEFAULT 0 CHECK (interval_days >= 0),
    next_review_at                TEXT NOT NULL,
    suspended_at                  TEXT,
    suspension_reason             TEXT,
    created_at                    TEXT NOT NULL,
    updated_at                    TEXT NOT NULL,
    UNIQUE (pair_lemma_id, lexeme_form_id)
);

CREATE INDEX idx_user_form_due
ON user_form_state (mode, next_review_at, learning_item_id)
WHERE suspended_at IS NULL;

CREATE INDEX idx_user_form_first_presented
ON user_form_state (mode, first_presented_at, learning_item_id);

CREATE TABLE active_session_state (
    id                      INTEGER PRIMARY KEY CHECK (id = 1),
    decision_id             INTEGER NOT NULL UNIQUE,
    reservation_key         TEXT NOT NULL UNIQUE,
    decision_kind           TEXT NOT NULL CHECK (
        decision_kind IN ('new_lemma', 'new_form', 'review')
    ),
    policy_version          TEXT NOT NULL,
    reason_code             TEXT NOT NULL,
    decision_state          TEXT NOT NULL CHECK (
        decision_state IN ('reserved', 'presented', 'answering', 'completed')
    ),
    pair_id                 INTEGER NOT NULL,
    pair_lemma_id           INTEGER NOT NULL,
    learning_item_id        INTEGER NOT NULL,
    card_version_id         INTEGER NOT NULL,
    lexeme_id               INTEGER NOT NULL,
    lexeme_form_id          INTEGER NOT NULL,
    topic_id                TEXT NOT NULL,
    mode                    TEXT NOT NULL CHECK (mode IN ('yki', 'real_life')),
    learning_rank           INTEGER NOT NULL CHECK (learning_rank >= 1),
    lemma                   TEXT NOT NULL,
    slot_id                 TEXT NOT NULL,
    stage                   TEXT NOT NULL CHECK (stage IN ('core', 'common', 'secondary', 'rare')),
    is_anchor               INTEGER NOT NULL CHECK (is_anchor IN (0, 1)),
    is_novel                INTEGER NOT NULL CHECK (is_novel IN (0, 1)),
    catalog_content_signature TEXT NOT NULL,
    projection_signature    TEXT NOT NULL,
    ranking_policy_version  TEXT NOT NULL,
    payload_json            TEXT NOT NULL,
    presentation_confirmed  INTEGER NOT NULL DEFAULT 0 CHECK (presentation_confirmed IN (0, 1)),
    failure_application_id  TEXT,
    success_application_id  TEXT,
    reserved_at             TEXT NOT NULL,
    presented_at            TEXT,
    completed_at            TEXT,
    updated_at              TEXT NOT NULL
);

CREATE TABLE scheduler_outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key       TEXT NOT NULL UNIQUE,
    event_kind      TEXT NOT NULL CHECK (
        event_kind IN ('anchor_hwm', 'form_demand', 'demand_cancel', 'pair_deactivate')
    ),
    payload_json    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'delivered', 'failed')
    ),
    attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TEXT NOT NULL,
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    delivered_at   TEXT
);

CREATE INDEX idx_scheduler_outbox_delivery
ON scheduler_outbox (status, next_attempt_at, id);
"""

TARGET_SCHEMA_QUOTA_SQL = """
CREATE TABLE generation_trigger_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger_key      TEXT NOT NULL UNIQUE,
    session_id       INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    pair_id          INTEGER NOT NULL CHECK (pair_id >= 1),
    topic_id         TEXT NOT NULL,
    mode             TEXT NOT NULL CHECK (mode IN ('yki', 'real_life')),
    demand_kind      TEXT NOT NULL CHECK (demand_kind IN ('anchor_rank', 'form_item')),
    learning_rank    INTEGER CHECK (learning_rank >= 1),
    learning_item_id INTEGER CHECK (learning_item_id >= 1),
    triggered_at     TEXT NOT NULL,
    CHECK (
        (demand_kind = 'anchor_rank' AND learning_rank IS NOT NULL
         AND learning_item_id IS NULL)
        OR
        (demand_kind = 'form_item' AND learning_rank IS NULL
         AND learning_item_id IS NOT NULL)
    )
);

CREATE INDEX idx_generation_trigger_events_window
ON generation_trigger_events (triggered_at, id);
"""

SCHEMA_SQL = TARGET_SCHEMA_CORE_SQL + TARGET_SCHEMA_QUOTA_SQL


async def apply_migrations(db: aiosqlite.Connection) -> None:
    """Create canonical v6 from an empty database and reject every other shape."""
    LOGGER.debug("Applying DB schema version=%d", SCHEMA_VERSION)
    # The busy handler must exist before WAL negotiation: two processes may
    # open the same fresh user database concurrently, and journal-mode setup
    # itself briefly needs an exclusive lock.
    await db.execute("PRAGMA busy_timeout=5000")
    for attempt in range(5):
        try:
            await db.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == 4:
                raise
            await asyncio.sleep(0.05 * (2**attempt))
    await db.execute("PRAGMA foreign_keys=ON")
    await db.execute("BEGIN IMMEDIATE")
    try:
        if not await _has_schema_version_table(db):
            if await _has_any_user_table(db):
                raise RuntimeError(
                    "Incompatible unversioned per-user database detected. "
                    "Wipe the user SQLite DB for this application version."
                )
            await execute_sql_script(db, SCHEMA_VERSION_TABLE_SQL)
        current_version = await _get_current_version(db)

        if current_version == 0:
            if await _has_non_version_tables(db):
                raise RuntimeError(
                    "Incompatible unversioned per-user database detected. "
                    "Wipe the user SQLite DB for this application version."
                )
            await execute_sql_script(db, SCHEMA_SQL)
            await db.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                (
                    ("topics", "[]"),
                    ("tts_speed", "normal"),
                    ("grammar_note_level", "standard"),
                ),
            )
            await db.execute(
                "INSERT INTO user_clock (id, activity_seq, next_decision_seq, updated_at) "
                "VALUES (1, 0, 1, datetime('now'))"
            )
            await _set_current_version(db, SCHEMA_VERSION)
        elif current_version != SCHEMA_VERSION:
            raise RuntimeError(
                "Incompatible per-user schema version detected: "
                f"found={current_version} expected={SCHEMA_VERSION}. "
                "Wipe the user SQLite DB for this application version."
            )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    LOGGER.debug("DB schema ready version=%d", SCHEMA_VERSION)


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
        SELECT name FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
          AND name != 'schema_version'
        LIMIT 1
        """
    ) as cursor:
        return await cursor.fetchone() is not None


async def _has_schema_version_table(db: aiosqlite.Connection) -> bool:
    async with db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ) as cursor:
        return await cursor.fetchone() is not None


async def _has_any_user_table(db: aiosqlite.Connection) -> bool:
    async with db.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
        LIMIT 1
        """
    ) as cursor:
        return await cursor.fetchone() is not None
