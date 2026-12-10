"""Canonical wipe-only bootstrap for operational supply state."""

from __future__ import annotations

import logging

import aiosqlite

from yki.db.sqlite_script import execute_sql_script

LOGGER = logging.getLogger(__name__)
SERVICE_SCHEMA_VERSION = 10

SCHEMA_VERSION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);
"""

SERVICE_SCHEMA_SQL = """
CREATE TABLE prefetch_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_kind          TEXT NOT NULL,
    pair_id           INTEGER NOT NULL CHECK (pair_id > 0),
    lane              TEXT NOT NULL,
    work_key          TEXT NOT NULL DEFAULT '',
    stage             TEXT NOT NULL,
    status            TEXT NOT NULL,
    context_json      TEXT NOT NULL DEFAULT '{}',
    error_text        TEXT NOT NULL DEFAULT '',
    lease_owner       TEXT NOT NULL DEFAULT '',
    lease_expires_at  TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at       TEXT,
    CHECK (length(trim(run_kind)) > 0),
    CHECK (length(trim(lane)) > 0)
);

CREATE INDEX idx_prefetch_runs_recovery
ON prefetch_runs (status, lease_expires_at, updated_at);

CREATE UNIQUE INDEX idx_prefetch_runs_active_work
ON prefetch_runs (run_kind, pair_id, lane, work_key)
WHERE status IN ('queued', 'running', 'waiting_children', 'finalizing');

CREATE TABLE form_supply_demands (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id                    INTEGER NOT NULL CHECK (pair_id > 0),
    learning_item_id           INTEGER NOT NULL CHECK (learning_item_id > 0),
    desired                    INTEGER NOT NULL DEFAULT 1 CHECK (desired IN (0, 1)),
    status                     TEXT NOT NULL DEFAULT 'pending'
                               CHECK (status IN ('pending', 'blocked', 'satisfied', 'withdrawn')),
    urgency                    INTEGER NOT NULL DEFAULT 0,
    not_before                 TEXT,
    blocked_reason             TEXT NOT NULL DEFAULT '',
    satisfied_card_version_id  INTEGER CHECK (satisfied_card_version_id > 0),
    state_version              INTEGER NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    first_requested_at         TEXT NOT NULL,
    last_requested_at          TEXT NOT NULL,
    updated_at                 TEXT NOT NULL,
    UNIQUE (pair_id, learning_item_id)
);

CREATE INDEX idx_form_supply_demands_dispatch
ON form_supply_demands (desired, status, not_before, urgency DESC, first_requested_at, id);

CREATE TABLE form_supply_demand_sources (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    demand_id                INTEGER NOT NULL REFERENCES form_supply_demands(id) ON DELETE CASCADE,
    requester_key            TEXT NOT NULL,
    request_generation       TEXT NOT NULL,
    source_key               TEXT NOT NULL,
    urgency                  INTEGER NOT NULL DEFAULT 0,
    active                   INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    lease_expires_at         TEXT NOT NULL,
    last_reconciled_at       TEXT NOT NULL,
    absent_reconciliation_id TEXT,
    withdrawal_eligible_at   TEXT,
    created_at               TEXT NOT NULL,
    updated_at               TEXT NOT NULL,
    withdrawn_at             TEXT,
    CHECK (length(trim(requester_key)) > 0),
    CHECK (length(trim(request_generation)) > 0),
    CHECK (length(trim(source_key)) > 0),
    UNIQUE (source_key)
);

CREATE INDEX idx_form_supply_demand_sources_requester
ON form_supply_demand_sources (requester_key, active, source_key);

CREATE INDEX idx_form_supply_demand_sources_expiry
ON form_supply_demand_sources (active, withdrawal_eligible_at, lease_expires_at);

CREATE TABLE supply_dispatch_state (
    singleton_id      INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    cycle_sequence    INTEGER NOT NULL DEFAULT 0 CHECK (cycle_sequence >= 0),
    lane_cursor       INTEGER NOT NULL DEFAULT 0 CHECK (lane_cursor BETWEEN 0 AND 5),
    state_version     INTEGER NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

INSERT INTO supply_dispatch_state (singleton_id) VALUES (1);

CREATE TABLE supply_pair_lane_state (
    pair_id               INTEGER NOT NULL CHECK (pair_id > 0),
    lane                  TEXT NOT NULL,
    service_count         INTEGER NOT NULL DEFAULT 0 CHECK (service_count >= 0),
    last_dispatch_sequence INTEGER NOT NULL DEFAULT 0 CHECK (last_dispatch_sequence >= 0),
    state_version         INTEGER NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (pair_id, lane),
    CHECK (length(trim(lane)) > 0)
);

CREATE TABLE supply_prerequisite_work (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_run_id               INTEGER REFERENCES prefetch_runs(id),
    resource_kind              TEXT NOT NULL
                               CHECK (resource_kind IN ('lexeme_metadata', 'form_realization')),
    lexeme_id                  INTEGER NOT NULL CHECK (lexeme_id > 0),
    lexeme_form_id             INTEGER CHECK (lexeme_form_id > 0),
    catalog_content_signature  TEXT NOT NULL,
    projection_signature       TEXT NOT NULL,
    policy_version             TEXT NOT NULL,
    state                      TEXT NOT NULL,
    state_version              INTEGER NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    checkpoint_json            TEXT NOT NULL DEFAULT '',
    error_text                 TEXT NOT NULL DEFAULT '',
    lease_owner                TEXT NOT NULL DEFAULT '',
    lease_expires_at           TEXT,
    created_at                 TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at                 TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at                TEXT,
    CHECK (length(trim(catalog_content_signature)) > 0),
    CHECK (length(trim(projection_signature)) > 0),
    CHECK (length(trim(policy_version)) > 0),
    CHECK (
        (resource_kind = 'lexeme_metadata' AND lexeme_form_id IS NULL)
        OR (resource_kind = 'form_realization' AND lexeme_form_id IS NOT NULL)
    )
);

CREATE UNIQUE INDEX idx_supply_prerequisite_work_active_resource
ON supply_prerequisite_work (
    resource_kind, lexeme_id, IFNULL(lexeme_form_id, 0),
    catalog_content_signature, projection_signature, policy_version
)
WHERE state IN (
    'queued', 'resolving_type', 'validating_current',
    'generating_plan', 'validating_generated'
);

CREATE INDEX idx_supply_prerequisite_work_recovery
ON supply_prerequisite_work (state, lease_expires_at, updated_at);

CREATE TABLE supply_card_work (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_run_id            INTEGER REFERENCES prefetch_runs(id),
    pair_id                 INTEGER NOT NULL CHECK (pair_id > 0),
    pair_lemma_id           INTEGER NOT NULL CHECK (pair_lemma_id > 0),
    lexeme_id               INTEGER NOT NULL CHECK (lexeme_id > 0),
    lexeme_form_id          INTEGER NOT NULL CHECK (lexeme_form_id > 0),
    learning_item_id        INTEGER NOT NULL CHECK (learning_item_id > 0),
    lane                    TEXT NOT NULL,
    pair_rank               INTEGER NOT NULL CHECK (pair_rank > 0),
    content_policy_version  TEXT NOT NULL,
    projection_signature    TEXT NOT NULL,
    attempt_no              INTEGER NOT NULL DEFAULT 1 CHECK (attempt_no > 0),
    custom_id               TEXT NOT NULL DEFAULT '',
    request_fingerprint     TEXT NOT NULL DEFAULT '',
    status                  TEXT NOT NULL,
    state_version           INTEGER NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    saved_card_version_id   INTEGER CHECK (saved_card_version_id > 0),
    quality_issues_json     TEXT NOT NULL DEFAULT '[]',
    error_text              TEXT NOT NULL DEFAULT '',
    lease_owner             TEXT NOT NULL DEFAULT '',
    lease_expires_at        TEXT,
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at              TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at             TEXT,
    CHECK (length(trim(lane)) > 0),
    CHECK (length(trim(content_policy_version)) > 0),
    CHECK (length(trim(projection_signature)) > 0)
);

CREATE UNIQUE INDEX idx_supply_card_work_active_resource
ON supply_card_work (pair_id, learning_item_id, content_policy_version)
WHERE status IN (
    'reserved', 'unit_generating', 'unit_generated',
    'unit_validating', 'accepted', 'finalizing'
);

CREATE UNIQUE INDEX idx_supply_card_work_custom_id
ON supply_card_work (custom_id)
WHERE custom_id != '';

CREATE INDEX idx_supply_card_work_recovery
ON supply_card_work (status, lease_expires_at, updated_at);

CREATE TABLE prefetch_batch_jobs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id                INTEGER NOT NULL REFERENCES prefetch_runs(id),
    prerequisite_work_id         INTEGER REFERENCES supply_prerequisite_work(id),
    card_work_id        INTEGER REFERENCES supply_card_work(id),
    stage_key             TEXT NOT NULL,
    vertex_job_name       TEXT NOT NULL DEFAULT '',
    input_gcs_uri         TEXT NOT NULL,
    output_gcs_prefix     TEXT NOT NULL,
    request_count         INTEGER NOT NULL CHECK (request_count > 0),
    status                TEXT NOT NULL,
    usage_json            TEXT NOT NULL DEFAULT '{}',
    error_text            TEXT NOT NULL DEFAULT '',
    lease_owner           TEXT NOT NULL DEFAULT '',
    lease_expires_at      TEXT,
    last_polled_at        TEXT,
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at           TEXT
);

CREATE UNIQUE INDEX idx_prefetch_batch_jobs_name
ON prefetch_batch_jobs (vertex_job_name)
WHERE vertex_job_name != '';

CREATE INDEX idx_prefetch_batch_jobs_recovery
ON prefetch_batch_jobs (status, lease_expires_at, updated_at);

CREATE INDEX idx_prefetch_batch_jobs_prerequisite_work
ON prefetch_batch_jobs (prerequisite_work_id, status, id)
WHERE prerequisite_work_id IS NOT NULL;

CREATE INDEX idx_prefetch_batch_jobs_card_work
ON prefetch_batch_jobs (card_work_id, status, id)
WHERE card_work_id IS NOT NULL;

CREATE TABLE prefetch_stage_calls (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id                INTEGER NOT NULL REFERENCES prefetch_runs(id),
    prerequisite_work_id         INTEGER REFERENCES supply_prerequisite_work(id),
    card_work_id        INTEGER REFERENCES supply_card_work(id),
    stage_key             TEXT NOT NULL,
    attempt_no            INTEGER NOT NULL DEFAULT 1 CHECK (attempt_no > 0),
    provider              TEXT NOT NULL,
    requested_transport   TEXT NOT NULL,
    actual_transport      TEXT NOT NULL,
    schema_name           TEXT NOT NULL,
    prompt_task_id        TEXT NOT NULL DEFAULT '',
    prompt_version        TEXT NOT NULL DEFAULT '',
    prompt_fingerprint    TEXT NOT NULL DEFAULT '',
    schema_hash           TEXT NOT NULL DEFAULT '',
    batch_job_id          INTEGER REFERENCES prefetch_batch_jobs(id),
    custom_id             TEXT NOT NULL DEFAULT '',
    request_keys_json     TEXT NOT NULL DEFAULT '[]',
    trace_id              TEXT NOT NULL DEFAULT '',
    checkpoint_json       TEXT NOT NULL DEFAULT '',
    status                TEXT NOT NULL,
    error_text            TEXT NOT NULL DEFAULT '',
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at           TEXT,
    UNIQUE (run_id, stage_key, attempt_no),
    CHECK (
        (
            prompt_task_id = '' AND prompt_version = ''
            AND prompt_fingerprint = '' AND schema_hash = ''
        )
        OR
        (
            length(prompt_task_id) > 0
            AND prompt_task_id = trim(prompt_task_id)
            AND length(prompt_version) > 0
            AND prompt_version = trim(prompt_version)
            AND length(prompt_fingerprint) = 64
            AND prompt_fingerprint NOT GLOB '*[^0-9a-f]*'
            AND length(schema_hash) = 64
            AND schema_hash NOT GLOB '*[^0-9a-f]*'
        )
    )
);

CREATE INDEX idx_prefetch_stage_calls_run
ON prefetch_stage_calls (run_id, stage_key, status, id);

CREATE INDEX idx_prefetch_stage_calls_trace
ON prefetch_stage_calls (trace_id)
WHERE trace_id != '';

CREATE INDEX idx_prefetch_stage_calls_prerequisite_work
ON prefetch_stage_calls (prerequisite_work_id, stage_key, attempt_no, id)
WHERE prerequisite_work_id IS NOT NULL;

CREATE INDEX idx_prefetch_stage_calls_card_work
ON prefetch_stage_calls (card_work_id, stage_key, attempt_no, id)
WHERE card_work_id IS NOT NULL;

CREATE TABLE prefetch_flow_events (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id               INTEGER NOT NULL REFERENCES prefetch_runs(id),
    scope_kind           TEXT NOT NULL,
    scope_id             INTEGER NOT NULL,
    card_work_id            INTEGER REFERENCES supply_card_work(id),
    batch_job_id         INTEGER REFERENCES prefetch_batch_jobs(id),
    stage_call_id        INTEGER REFERENCES prefetch_stage_calls(id),
    stage_key            TEXT NOT NULL DEFAULT '',
    attempt_no           INTEGER,
    generation_attempt   INTEGER,
    event_kind           TEXT NOT NULL,
    state_from           TEXT NOT NULL DEFAULT '',
    state_to             TEXT NOT NULL DEFAULT '',
    message              TEXT NOT NULL DEFAULT '',
    issues_json          TEXT NOT NULL DEFAULT '[]',
    trace_id             TEXT NOT NULL DEFAULT '',
    extra_json           TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX idx_prefetch_flow_events_run
ON prefetch_flow_events (run_id, id);

CREATE INDEX idx_prefetch_flow_events_scope
ON prefetch_flow_events (scope_kind, scope_id, id);

CREATE INDEX idx_prefetch_flow_events_stage_call
ON prefetch_flow_events (stage_call_id, id);

CREATE INDEX idx_prefetch_flow_events_kind
ON prefetch_flow_events (event_kind, run_id, id);

CREATE TABLE llm_provider_thread_attempts (
    provider_attempt_id  TEXT NOT NULL,
    provider             TEXT NOT NULL,
    scope_kind           TEXT NOT NULL
                         CHECK (scope_kind IN ('shared_content', 'learner_feedback')),
    user_id              INTEGER NOT NULL DEFAULT 0 CHECK (user_id >= 0),
    topic_id             TEXT NOT NULL,
    cefr_level           TEXT NOT NULL,
    mode                 TEXT NOT NULL,
    task_id              TEXT NOT NULL,
    task_role            TEXT NOT NULL
                         CHECK (task_role IN ('generator', 'validator', 'classifier', 'feedback')),
    prompt_fingerprint   TEXT NOT NULL,
    model                TEXT NOT NULL,
    thread_id            TEXT NOT NULL,
    lifecycle_state      TEXT NOT NULL
                         CHECK (lifecycle_state IN ('started', 'completed', 'failed')),
    outcome              TEXT NOT NULL DEFAULT '',
    cleanup_error        TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at           TEXT NOT NULL DEFAULT (datetime('now')),
    archived_at          TEXT,
    PRIMARY KEY (provider, provider_attempt_id),
    UNIQUE (provider, thread_id),
    CHECK (length(trim(provider)) > 0),
    CHECK (length(trim(provider_attempt_id)) > 0),
    CHECK (length(trim(topic_id)) > 0),
    CHECK (length(trim(cefr_level)) > 0),
    CHECK (length(trim(mode)) > 0),
    CHECK (length(trim(task_id)) > 0),
    CHECK (
        length(prompt_fingerprint) = 64
        AND prompt_fingerprint NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (length(trim(model)) > 0),
    CHECK (length(trim(thread_id)) > 0),
    CHECK (
        (scope_kind = 'shared_content' AND user_id = 0)
        OR (scope_kind = 'learner_feedback' AND user_id > 0)
    )
);

CREATE INDEX idx_llm_provider_attempts_user
ON llm_provider_thread_attempts (provider, scope_kind, user_id, created_at);

CREATE INDEX idx_llm_provider_attempts_prompt
ON llm_provider_thread_attempts (provider, task_id, prompt_fingerprint, created_at);
"""


async def apply_service_migrations(db: aiosqlite.Connection) -> None:
    """Create canonical V10 or reject every incompatible existing database."""
    LOGGER.debug("Ensuring canonical service schema version=%d", SERVICE_SCHEMA_VERSION)
    await db.execute("PRAGMA foreign_keys=ON")
    await db.execute("BEGIN IMMEDIATE")
    try:
        await execute_sql_script(db, SCHEMA_VERSION_TABLE_SQL)
        current_version = await _get_current_version(db)
        if current_version == 0:
            if await _has_non_version_tables(db):
                raise RuntimeError(
                    "Incompatible unversioned service database detected. "
                    "Wipe service.sqlite for this application version."
                )
            await execute_sql_script(db, SERVICE_SCHEMA_SQL)
            await _set_current_version(db, SERVICE_SCHEMA_VERSION)
            await db.commit()
            return

        if current_version != SERVICE_SCHEMA_VERSION:
            raise RuntimeError(
                "Incompatible service schema version detected: "
                f"found={current_version} expected={SERVICE_SCHEMA_VERSION}. "
                "Wipe service.sqlite for this application version."
            )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise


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
