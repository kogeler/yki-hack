"""Canonical v11 bootstrap for shared inventory SQLite."""

from __future__ import annotations

import logging

import aiosqlite

from yki.db.sqlite_script import execute_sql_script

LOGGER = logging.getLogger(__name__)
SHARED_INVENTORY_SCHEMA_VERSION = 11

SCHEMA_VERSION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);
"""

SHARED_INVENTORY_SCHEMA_SQL = """
CREATE TABLE lexemes (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    language            TEXT NOT NULL DEFAULT 'fi',
    lemma_display       TEXT NOT NULL,
    lemma_normalized    TEXT NOT NULL,
    pos                 TEXT NOT NULL CHECK (trim(pos) != ''),
    lexical_register    TEXT NOT NULL CHECK (
                            lexical_register IN (
                                'standard', 'general_spoken', 'both', 'informal',
                                'formal', 'regional'
                            )
                        ),
    korp_pos            TEXT NOT NULL DEFAULT '',
    lemma_type          TEXT NOT NULL,
    sense_key           TEXT NOT NULL CHECK (trim(sense_key) != ''),
    paradigm_key        TEXT NOT NULL CHECK (trim(paradigm_key) != ''),
    is_proper_name      INTEGER NOT NULL DEFAULT 0
                            CHECK (is_proper_name IN (0, 1)),
    number_behavior     TEXT NOT NULL CHECK (
                            number_behavior IN (
                                'productive_singular_and_plural',
                                'singular_dominant', 'plural_only', 'not_applicable'
                            )
                        ),
    number_behavior_evidence TEXT NOT NULL
                            CHECK (trim(number_behavior_evidence) != ''),
    gradation_status    TEXT NOT NULL CHECK (
                            gradation_status IN (
                                'present', 'absent', 'not_applicable'
                            )
                        ),
    gradation_evidence_json TEXT NOT NULL CHECK (
                            json_valid(gradation_evidence_json)
                            AND json_type(gradation_evidence_json) = 'object'
                        ),
    gradation_source    TEXT NOT NULL CHECK (trim(gradation_source) != ''),
    has_consonant_gradation INTEGER NOT NULL
                            CHECK (has_consonant_gradation IN (0, 1)),
    source              TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (language, lemma_normalized, pos, sense_key, paradigm_key),
    CHECK (has_consonant_gradation = (gradation_status = 'present'))
);

CREATE TABLE lexeme_forms (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    lexeme_id                   INTEGER NOT NULL
                                    REFERENCES lexemes(id) ON DELETE CASCADE,
    slot_id                     TEXT NOT NULL,
    surface_fi                  TEXT NOT NULL,
    normalized_surface          TEXT NOT NULL,
    morph_json                  TEXT NOT NULL,
    surface_shape               TEXT NOT NULL DEFAULT '',
    variant_key                 TEXT NOT NULL CHECK (trim(variant_key) != ''),
    language_register           TEXT NOT NULL CHECK (
                                    language_register IN (
                                        'standard', 'general_spoken', 'informal',
                                        'formal', 'regional'
                                    )
                                ),
    components_json             TEXT NOT NULL CHECK (
                                    json_valid(components_json)
                                    AND json_type(components_json) = 'array'
                                    AND json_array_length(components_json) >= 1
                                ),
    variant_evidence_json       TEXT NOT NULL CHECK (
                                    json_valid(variant_evidence_json)
                                    AND json_type(variant_evidence_json) = 'object'
                                ),
    min_cefr                    TEXT NOT NULL,
    catalog_content_signature   TEXT NOT NULL,
    created_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (lexeme_id, slot_id, variant_key, language_register)
);

CREATE TABLE lexeme_slot_assessments (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    lexeme_id                   INTEGER NOT NULL
                                    REFERENCES lexemes(id) ON DELETE CASCADE,
    slot_id                     TEXT NOT NULL CHECK (trim(slot_id) != ''),
    applicability               TEXT NOT NULL CHECK (
                                    applicability IN (
                                        'applicable', 'not_applicable', 'defective',
                                        'rare_but_valid'
                                    )
                                ),
    applicability_evidence      TEXT NOT NULL
                                    CHECK (trim(applicability_evidence) != ''),
    catalog_content_signature   TEXT NOT NULL
                                    CHECK (trim(catalog_content_signature) != ''),
    created_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (lexeme_id, slot_id, catalog_content_signature)
);

CREATE TABLE learning_pairs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id    TEXT NOT NULL,
    mode        TEXT NOT NULL CHECK (mode IN ('yki', 'real_life')),
    cefr_level  TEXT NOT NULL CHECK (cefr_level IN ('A1', 'A2', 'B1', 'B2')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (topic_id, mode)
);

CREATE TABLE pair_lemmas (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id                     INTEGER NOT NULL
                                    REFERENCES learning_pairs(id) ON DELETE CASCADE,
    learning_rank               INTEGER NOT NULL CHECK (learning_rank >= 1),
    lexeme_id                   INTEGER NOT NULL
                                    REFERENCES lexemes(id) ON DELETE RESTRICT,
    state                       TEXT NOT NULL
                                    CHECK (state IN ('reserved', 'published')),
    anchor_lexeme_form_id       INTEGER
                                    REFERENCES lexeme_forms(id) ON DELETE RESTRICT,
    catalog_content_signature   TEXT NOT NULL DEFAULT '',
    projection_signature        TEXT NOT NULL DEFAULT '',
    ranking_policy_version      TEXT NOT NULL DEFAULT '',
    lemma_type_resolution_json  TEXT NOT NULL CHECK (
                                    json_valid(lemma_type_resolution_json)
                                    AND json_type(lemma_type_resolution_json) = 'object'
                                    AND lemma_type_resolution_json != '{}'
                                ),
    reservation_attempts        INTEGER NOT NULL DEFAULT 1
                                    CHECK (reservation_attempts >= 1),
    failure_count               INTEGER NOT NULL DEFAULT 0
                                    CHECK (failure_count >= 0),
    last_failure_code           TEXT NOT NULL DEFAULT '',
    not_before                  TEXT,
    reserved_at                 TEXT NOT NULL DEFAULT (datetime('now')),
    published_at                TEXT,
    UNIQUE (pair_id, learning_rank),
    UNIQUE (pair_id, lexeme_id),
    CHECK (
        (state = 'reserved' AND published_at IS NULL)
        OR
        (state = 'published' AND published_at IS NOT NULL
         AND anchor_lexeme_form_id IS NOT NULL
         AND catalog_content_signature != ''
         AND projection_signature != ''
         AND ranking_policy_version != '')
    )
);

CREATE TABLE pair_form_items (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_lemma_id           INTEGER NOT NULL
                                REFERENCES pair_lemmas(id) ON DELETE CASCADE,
    lexeme_form_id          INTEGER NOT NULL
                                REFERENCES lexeme_forms(id) ON DELETE RESTRICT,
    stage                   TEXT NOT NULL
                                CHECK (stage IN ('core', 'common', 'secondary', 'rare')),
    stage_rank              INTEGER NOT NULL CHECK (stage_rank >= 1),
    priority_score          REAL NOT NULL,
    evidence_status         TEXT NOT NULL,
    evidence_confidence     REAL NOT NULL CHECK (
                                evidence_confidence >= 0.0
                                AND evidence_confidence <= 1.0
                            ),
    is_anchor               INTEGER NOT NULL DEFAULT 0 CHECK (is_anchor IN (0, 1)),
    projection_signature    TEXT NOT NULL,
    ranking_policy_version  TEXT NOT NULL,
    evidence_fingerprint    TEXT NOT NULL,
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (pair_lemma_id, lexeme_form_id),
    UNIQUE (pair_lemma_id, stage, stage_rank)
);

CREATE UNIQUE INDEX idx_pair_form_items_one_anchor
ON pair_form_items (pair_lemma_id)
WHERE is_anchor = 1;

CREATE TABLE learning_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_form_item_id   INTEGER NOT NULL UNIQUE
                            REFERENCES pair_form_items(id) ON DELETE CASCADE,
    availability_state  TEXT NOT NULL DEFAULT 'planned'
                            CHECK (availability_state IN ('planned', 'ready', 'quarantined')),
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE card_versions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    learning_item_id    INTEGER NOT NULL
                            REFERENCES learning_items(id) ON DELETE CASCADE,
    content_version     INTEGER NOT NULL CHECK (content_version >= 1),
    state               TEXT NOT NULL
                            CHECK (state IN ('candidate', 'active', 'superseded', 'quarantined')),
    phrase_fi           TEXT NOT NULL CHECK (trim(phrase_fi) != ''),
    phrase_ru           TEXT NOT NULL CHECK (trim(phrase_ru) != ''),
    grammar_note_standard TEXT NOT NULL CHECK (trim(grammar_note_standard) != ''),
    grammar_note_advanced TEXT NOT NULL CHECK (trim(grammar_note_advanced) != ''),
    dialogue_fi         TEXT NOT NULL CHECK (trim(dialogue_fi) != ''),
    dialogue_ru         TEXT NOT NULL CHECK (trim(dialogue_ru) != ''),
    exercise_type       TEXT NOT NULL
                            CHECK (exercise_type IN ('fill_blank', 'rewrite', 'answer')),
    exercise_prompt     TEXT NOT NULL CHECK (trim(exercise_prompt) != ''),
    correct_answer      TEXT NOT NULL CHECK (trim(correct_answer) != ''),
    hints_json          TEXT NOT NULL DEFAULT '[]'
                            CHECK (json_valid(hints_json) AND json_type(hints_json) = 'array'),
    quality_json        TEXT NOT NULL DEFAULT '{}'
                            CHECK (json_valid(quality_json) AND json_type(quality_json) = 'object'),
    provenance_json     TEXT NOT NULL DEFAULT '{}'
                            CHECK (
                                json_valid(provenance_json)
                                AND json_type(provenance_json) = 'object'
                            ),
    source_work_id      INTEGER CHECK (source_work_id IS NULL OR source_work_id > 0),
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    activated_at        TEXT,
    quarantined_at      TEXT,
    UNIQUE (learning_item_id, content_version),
    CHECK (
        (state = 'candidate' AND activated_at IS NULL AND quarantined_at IS NULL)
        OR
        (state IN ('active', 'superseded')
         AND activated_at IS NOT NULL AND quarantined_at IS NULL)
        OR
        (state = 'quarantined'
         AND activated_at IS NOT NULL AND quarantined_at IS NOT NULL)
    )
);

CREATE UNIQUE INDEX idx_card_versions_source_work
ON card_versions (learning_item_id, source_work_id)
WHERE source_work_id IS NOT NULL;

CREATE UNIQUE INDEX idx_card_versions_one_active
ON card_versions (learning_item_id)
WHERE state = 'active';

CREATE TABLE pair_supply_state (
    pair_id                             INTEGER PRIMARY KEY
                                            REFERENCES learning_pairs(id) ON DELETE CASCADE,
    requested_lemma_high_watermark     INTEGER NOT NULL DEFAULT 0
                                            CHECK (requested_lemma_high_watermark >= 0),
    ready_anchor_frontier               INTEGER NOT NULL DEFAULT 0
                                            CHECK (ready_anchor_frontier >= 0),
    active_user_count                   INTEGER NOT NULL DEFAULT 0
                                            CHECK (active_user_count >= 0),
    dispatcher_cursor                   INTEGER NOT NULL DEFAULT 0
                                            CHECK (dispatcher_cursor >= 0),
    policy_version                      TEXT NOT NULL DEFAULT '',
    updated_at                          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE active_learning_pairs (
    pair_id         INTEGER PRIMARY KEY
                        REFERENCES learning_pairs(id) ON DELETE CASCADE,
    user_count      INTEGER NOT NULL CHECK (user_count > 0),
    activated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE pair_expansion_leases (
    pair_id         INTEGER PRIMARY KEY
                        REFERENCES learning_pairs(id) ON DELETE CASCADE,
    owner_token     TEXT NOT NULL,
    fence           INTEGER NOT NULL CHECK (fence >= 1),
    heartbeat_at    TEXT NOT NULL,
    acquired_at     TEXT NOT NULL
);

CREATE TABLE korp_lexeme_snapshots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    lexeme_id           INTEGER NOT NULL
                            REFERENCES lexemes(id) ON DELETE CASCADE,
    corpus_id           TEXT NOT NULL,
    corpus_revision     TEXT NOT NULL DEFAULT '',
    corpus_size         INTEGER CHECK (corpus_size IS NULL OR corpus_size >= 0),
    query_pos           TEXT NOT NULL DEFAULT '',
    query_fingerprint   TEXT NOT NULL,
    evidence_fingerprint TEXT NOT NULL,
    method_version      TEXT NOT NULL,
    status              TEXT NOT NULL
                            CHECK (status IN ('observed', 'unavailable', 'error')),
    lemma_total         INTEGER CHECK (lemma_total IS NULL OR lemma_total >= 0),
    lemma_per_million   REAL CHECK (lemma_per_million IS NULL OR lemma_per_million >= 0),
    error_code          TEXT NOT NULL DEFAULT '',
    fetched_at          TEXT NOT NULL,
    UNIQUE (
        lexeme_id, corpus_id, query_fingerprint,
        method_version, evidence_fingerprint
    )
);

CREATE TABLE korp_surface_observations (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id         INTEGER NOT NULL
                            REFERENCES korp_lexeme_snapshots(id) ON DELETE CASCADE,
    surface_fi          TEXT NOT NULL,
    normalized_surface  TEXT NOT NULL,
    absolute_count      INTEGER NOT NULL CHECK (absolute_count >= 0),
    per_million         REAL NOT NULL CHECK (per_million >= 0),
    within_lemma_share  REAL NOT NULL CHECK (
                            within_lemma_share >= 0.0
                            AND within_lemma_share <= 1.0
                        ),
    UNIQUE (snapshot_id, normalized_surface)
);

CREATE TABLE lemma_form_priorities (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    lexeme_form_id              INTEGER NOT NULL
                                    REFERENCES lexeme_forms(id) ON DELETE CASCADE,
    projection_signature        TEXT NOT NULL,
    corpus_profile_version      TEXT NOT NULL,
    ranking_policy_version      TEXT NOT NULL,
    evidence_fingerprint        TEXT NOT NULL,
    evidence_status             TEXT NOT NULL,
    weighted_share              REAL NOT NULL CHECK (weighted_share >= 0),
    confidence                  REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    priority_score              REAL NOT NULL,
    effective_rank              INTEGER NOT NULL CHECK (effective_rank >= 1),
    created_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (
        lexeme_form_id, projection_signature, corpus_profile_version,
        ranking_policy_version, evidence_fingerprint
    )
);

CREATE INDEX idx_pair_lemmas_publication
ON pair_lemmas (pair_id, state, learning_rank);

CREATE INDEX idx_pair_form_items_hydration
ON pair_form_items (pair_lemma_id, stage, stage_rank);

CREATE INDEX idx_learning_items_state
ON learning_items (availability_state, id);

CREATE TRIGGER protect_learning_pair_identity
BEFORE UPDATE OF topic_id, mode, cefr_level, created_at
ON learning_pairs
BEGIN
    SELECT RAISE(ABORT, 'learning pair identity is immutable');
END;

CREATE TRIGGER protect_lexeme_identity
BEFORE UPDATE OF language, lemma_normalized, pos, sense_key,
                 paradigm_key, created_at
ON lexemes
BEGIN
    SELECT RAISE(ABORT, 'lexeme identity is immutable');
END;

CREATE TRIGGER protect_published_pair_lemma_identity
BEFORE UPDATE
ON pair_lemmas
WHEN OLD.state = 'published'
BEGIN
    SELECT RAISE(ABORT, 'published pair lemma identity is immutable');
END;

CREATE TRIGGER protect_published_pair_lemma_delete
BEFORE DELETE ON pair_lemmas
WHEN OLD.state = 'published'
BEGIN
    SELECT RAISE(ABORT, 'published pair lemma identity is immutable');
END;

CREATE TRIGGER protect_pair_lemma_type_checkpoint
BEFORE UPDATE OF lemma_type_resolution_json
ON pair_lemmas
WHEN NEW.lexeme_id = OLD.lexeme_id
BEGIN
    SELECT RAISE(ABORT, 'pair lemma type checkpoint is immutable');
END;

CREATE TRIGGER protect_referenced_lexeme_metadata
BEFORE UPDATE OF lemma_display, lexical_register, korp_pos, lemma_type, is_proper_name,
                 number_behavior, number_behavior_evidence, gradation_status,
                 gradation_evidence_json, gradation_source,
                 has_consonant_gradation, source
ON lexemes
WHEN EXISTS (
    SELECT 1 FROM pair_lemmas AS pl
    WHERE pl.lexeme_id = OLD.id
)
BEGIN
    SELECT RAISE(ABORT, 'referenced lexeme metadata is immutable');
END;

CREATE TRIGGER protect_lexeme_form_identity
BEFORE UPDATE OF lexeme_id, slot_id, variant_key, language_register, created_at
ON lexeme_forms
BEGIN
    SELECT RAISE(ABORT, 'lexeme form identity is immutable');
END;

CREATE TRIGGER protect_published_lexeme_form_identity
BEFORE UPDATE
ON lexeme_forms
WHEN EXISTS (
    SELECT 1
    FROM pair_form_items AS pfi
    JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
    WHERE pfi.lexeme_form_id = OLD.id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published lexeme form identity is immutable');
END;

CREATE TRIGGER protect_published_slot_assessment
BEFORE UPDATE ON lexeme_slot_assessments
WHEN EXISTS (
    SELECT 1 FROM pair_lemmas AS pl
    WHERE pl.lexeme_id = OLD.lexeme_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published lexeme slot assessment is immutable');
END;

CREATE TRIGGER protect_published_slot_assessment_delete
BEFORE DELETE ON lexeme_slot_assessments
WHEN EXISTS (
    SELECT 1 FROM pair_lemmas AS pl
    WHERE pl.lexeme_id = OLD.lexeme_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published lexeme slot assessment is immutable');
END;

CREATE TRIGGER protect_published_learning_item_identity
BEFORE UPDATE OF pair_form_item_id, created_at
ON learning_items
WHEN EXISTS (
    SELECT 1
    FROM pair_form_items AS pfi
    JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
    WHERE pfi.id = OLD.pair_form_item_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published learning item identity is immutable');
END;

CREATE TRIGGER protect_published_learning_item_delete
BEFORE DELETE ON learning_items
WHEN EXISTS (
    SELECT 1
    FROM pair_form_items AS pfi
    JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
    WHERE pfi.id = OLD.pair_form_item_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published learning item identity is immutable');
END;

CREATE TRIGGER require_ready_item_active_card
BEFORE UPDATE OF availability_state ON learning_items
WHEN NEW.availability_state = 'ready'
 AND NOT EXISTS (
    SELECT 1 FROM card_versions AS cv
    WHERE cv.learning_item_id = OLD.id AND cv.state = 'active'
 )
BEGIN
    SELECT RAISE(ABORT, 'ready learning item requires active card content');
END;

CREATE TRIGGER require_quarantined_item_without_active_card
BEFORE UPDATE OF availability_state ON learning_items
WHEN NEW.availability_state = 'quarantined'
 AND EXISTS (
    SELECT 1 FROM card_versions AS cv
    WHERE cv.learning_item_id = OLD.id AND cv.state = 'active'
 )
BEGIN
    SELECT RAISE(ABORT, 'quarantined learning item cannot retain active content');
END;

CREATE TRIGGER require_next_card_content_version
BEFORE INSERT ON card_versions
WHEN NEW.content_version != (
    SELECT COALESCE(MAX(cv.content_version), 0) + 1
    FROM card_versions AS cv
    WHERE cv.learning_item_id = NEW.learning_item_id
)
BEGIN
    SELECT RAISE(ABORT, 'card content version must be the next monotonic value');
END;

CREATE TRIGGER protect_card_version_content
BEFORE UPDATE OF learning_item_id, content_version, phrase_fi, phrase_ru,
                 grammar_note_standard, grammar_note_advanced,
                 dialogue_fi, dialogue_ru, exercise_type,
                 exercise_prompt, correct_answer, hints_json, quality_json,
                 provenance_json, source_work_id, created_at
ON card_versions
BEGIN
    SELECT RAISE(ABORT, 'card version content is immutable');
END;

CREATE TRIGGER enforce_card_version_state_transition
BEFORE UPDATE OF state, activated_at, quarantined_at
ON card_versions
WHEN NOT (
    (OLD.state = NEW.state
     AND NEW.activated_at IS OLD.activated_at
     AND NEW.quarantined_at IS OLD.quarantined_at)
    OR
    (OLD.state = 'candidate' AND NEW.state = 'active'
     AND OLD.activated_at IS NULL AND NEW.activated_at IS NOT NULL
     AND NEW.quarantined_at IS NULL)
    OR
    (OLD.state = 'active' AND NEW.state = 'superseded'
     AND NEW.activated_at IS OLD.activated_at
     AND NEW.quarantined_at IS NULL)
    OR
    (OLD.state = 'active' AND NEW.state = 'quarantined'
     AND NEW.activated_at IS OLD.activated_at
     AND NEW.quarantined_at IS NOT NULL)
)
BEGIN
    SELECT RAISE(ABORT, 'invalid card version state transition');
END;

CREATE TRIGGER protect_published_card_version_delete
BEFORE DELETE ON card_versions
WHEN EXISTS (
    SELECT 1
    FROM learning_items AS li
    JOIN pair_form_items AS pfi ON pfi.id = li.pair_form_item_id
    JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
    WHERE li.id = OLD.learning_item_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published card version history is immutable');
END;

CREATE TRIGGER protect_published_pair_form_item_update
BEFORE UPDATE ON pair_form_items
WHEN EXISTS (
    SELECT 1 FROM pair_lemmas AS pl
    WHERE pl.id = OLD.pair_lemma_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published pair form identity is immutable');
END;

CREATE TRIGGER protect_published_pair_form_item_delete
BEFORE DELETE ON pair_form_items
WHEN EXISTS (
    SELECT 1 FROM pair_lemmas AS pl
    WHERE pl.id = OLD.pair_lemma_id AND pl.state = 'published'
)
BEGIN
    SELECT RAISE(ABORT, 'published pair form identity is immutable');
END;
"""


async def apply_shared_inventory_migrations(db: aiosqlite.Connection) -> None:
    """Create canonical v11 or reject every incompatible persisted database."""
    LOGGER.debug(
        "Applying shared inventory schema target_version=%d",
        SHARED_INVENTORY_SCHEMA_VERSION,
    )
    await db.execute("PRAGMA foreign_keys=ON")
    await db.execute("BEGIN IMMEDIATE")
    try:
        if not await _has_schema_version_table(db):
            if await _has_any_user_table(db):
                raise RuntimeError(
                    "Incompatible unversioned shared inventory database detected. "
                    "Wipe shared_pool.sqlite for this application version."
                )
            await execute_sql_script(db, SCHEMA_VERSION_TABLE_SQL)
        current_version = await _get_current_version(db)

        if current_version == 0:
            if await _has_non_version_tables(db):
                raise RuntimeError(
                    "Incompatible unversioned shared inventory database detected. "
                    "Wipe shared_pool.sqlite for this application version."
                )
            await execute_sql_script(db, SHARED_INVENTORY_SCHEMA_SQL)
            await _set_current_version(db, SHARED_INVENTORY_SCHEMA_VERSION)
        elif current_version != SHARED_INVENTORY_SCHEMA_VERSION:
            raise RuntimeError(
                "Incompatible shared inventory schema version detected. "
                "Wipe shared_pool.sqlite for this application version."
            )
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    LOGGER.debug(
        "Shared inventory schema bootstrap completed version=%d",
        SHARED_INVENTORY_SCHEMA_VERSION,
    )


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
