"""Repository for stable shared lexical and lesson inventory."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import sqlite3
import unicodedata
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiosqlite

from yki.core.models import (
    InventoryCard,
    InventoryCardContent,
    Mode,
    SchedulableInventoryCandidate,
)
from yki.core.morphology import (
    FormComponentRole,
    FormRegister,
    FormSurfaceShape,
    SlotApplicability,
    enum_values,
)
from yki.db.shared_inventory_migrations import apply_shared_inventory_migrations
from yki.db.sqlite_lock import SQLiteOperationLock
from yki.db.types import (
    LearningPairRecord,
    KorpSnapshotRecord,
    LexemeFormRecord,
    LexemeRecord,
    LexemeSlotAssessmentRecord,
    PairAnchorRankRecord,
    PairFormPublication,
    PairLemmaRecord,
    PairSupplyState,
    PreparedLearningItemRecord,
)

if TYPE_CHECKING:
    from yki.core.prefetch.models import SupplyTarget
    from yki.core.form_frequency import RankedFormPriority
    from yki.korp.client import CorpusInfo, CorpusSurfaceDistribution
    from yki.llm.schemas import LemmaTypeOutput


class SharedInventoryRepo:
    """Transactional access to canonical shared inventory v11."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None
        self._init_lock = asyncio.Lock()
        self._op_lock = SQLiteOperationLock(lambda: self._db)

    async def _ensure_db(self) -> aiosqlite.Connection:
        if self._db is not None:
            return self._db
        async with self._init_lock:
            if self._db is not None:
                return self._db
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            db = await aiosqlite.connect(self._db_path)
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA busy_timeout=5000")
            await self._enable_wal(db)
            await db.execute("PRAGMA foreign_keys=ON")
            try:
                await apply_shared_inventory_migrations(db)
            except BaseException:
                await db.close()
                raise
            self._db = db
        return self._db

    @staticmethod
    async def _enable_wal(db: aiosqlite.Connection) -> None:
        for attempt in range(20):
            try:
                await db.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 19:
                    raise
                await asyncio.sleep(0.05)

    async def ensure_learning_pair(
        self,
        *,
        topic_id: str,
        mode: Mode,
        cefr_level: str,
    ) -> LearningPairRecord:
        topic = self._clean_text(topic_id, field="topic_id")
        level = self._clean_text(cefr_level, field="cefr_level")
        db = await self._ensure_db()
        async with self._op_lock:
            try:
                await db.execute(
                    """
                    INSERT INTO learning_pairs (topic_id, mode, cefr_level)
                    VALUES (?, ?, ?)
                    ON CONFLICT(topic_id, mode) DO NOTHING
                    """,
                    (topic, mode.value, level),
                )
                row = await self._fetchone(
                    db,
                    "SELECT id, topic_id, mode, cefr_level FROM learning_pairs "
                    "WHERE topic_id = ? AND mode = ?",
                    (topic, mode.value),
                )
                if row is None:
                    raise RuntimeError("learning pair UPSERT did not produce a row")
                if str(row["cefr_level"]) != level:
                    raise ValueError("learning pair CEFR is immutable after creation")
                await db.execute(
                    "INSERT INTO pair_supply_state (pair_id) VALUES (?) "
                    "ON CONFLICT(pair_id) DO NOTHING",
                    (int(row["id"]),),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return self._row_to_pair(row)

    async def get_learning_pair(self, *, topic_id: str, mode: Mode) -> LearningPairRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                "SELECT id, topic_id, mode, cefr_level FROM learning_pairs "
                "WHERE topic_id = ? AND mode = ?",
                (topic_id, mode.value),
            )
        return self._row_to_pair(row) if row is not None else None

    async def get_learning_pair_by_id(self, pair_id: int) -> LearningPairRecord | None:
        """Return one stable topic/mode pair by identity."""
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                "SELECT id, topic_id, mode, cefr_level FROM learning_pairs WHERE id = ?",
                (pair_id,),
            )
        return self._row_to_pair(row) if row is not None else None

    async def list_pair_lemma_names(self, pair_id: int) -> tuple[str, ...]:
        """Return reserved and published lemma identities in curriculum order."""
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                """SELECT lx.lemma_normalized
                   FROM pair_lemmas AS pl
                   JOIN lexemes AS lx ON lx.id = pl.lexeme_id
                   WHERE pl.pair_id = ?
                   ORDER BY pl.learning_rank""",
                (pair_id,),
            )
        return tuple(str(row["lemma_normalized"]) for row in rows)

    async def get_pair_lemma(self, pair_lemma_id: int) -> PairLemmaRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                "SELECT * FROM pair_lemmas WHERE id = ?",
                (pair_lemma_id,),
            )
        return self._row_to_pair_lemma(row) if row is not None else None

    async def get_pair_lemma_by_rank(
        self,
        *,
        pair_id: int,
        learning_rank: int,
    ) -> PairLemmaRecord | None:
        if pair_id <= 0 or learning_rank <= 0:
            raise ValueError("pair_id and one-based learning_rank are required")
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                "SELECT * FROM pair_lemmas WHERE pair_id = ? AND learning_rank = ?",
                (pair_id, learning_rank),
            )
        return self._row_to_pair_lemma(row) if row is not None else None

    async def get_canonical_lemma_type_resolution_json(
        self,
        lexeme_id: int,
    ) -> str | None:
        """Return the first durable exact type-resolution checkpoint for a lexeme."""
        if lexeme_id <= 0:
            raise ValueError("lexeme_id must be positive")
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """SELECT lemma_type_resolution_json
                   FROM pair_lemmas
                   WHERE lexeme_id = ? AND lemma_type_resolution_json != '{}'
                   ORDER BY id
                   LIMIT 1""",
                (lexeme_id,),
            )
        return str(row["lemma_type_resolution_json"]) if row is not None else None

    async def get_lexeme(self, lexeme_id: int) -> LexemeRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(db, "SELECT * FROM lexemes WHERE id = ?", (lexeme_id,))
        return self._row_to_lexeme(row) if row is not None else None

    async def upsert_lexeme(
        self,
        *,
        lemma: str,
        lemma_type: str,
        source: str,
        pos: str,
        lexical_register: str = "standard",
        korp_pos: str,
        sense_key: str,
        paradigm_key: str,
        is_proper_name: bool,
        number_behavior: str,
        number_behavior_evidence: str,
        gradation_status: str,
        gradation_evidence: dict[str, object],
        gradation_source: str,
        language: str = "fi",
    ) -> LexemeRecord:
        display = self._clean_text(lemma, field="lemma")
        normalized = self.normalize_finnish(display)
        identity = (
            self._clean_text(language, field="language"),
            normalized,
            self._clean_text(pos, field="pos"),
            self._clean_text(sense_key, field="sense_key"),
            self._clean_text(paradigm_key, field="paradigm_key"),
        )
        lemma_type_value = self._clean_text(lemma_type, field="lemma_type")
        lexical_register_value = self._clean_text(
            lexical_register,
            field="lexical_register",
        )
        if lexical_register_value not in {
            "standard",
            "general_spoken",
            "both",
            "informal",
            "formal",
            "regional",
        }:
            raise ValueError("invalid lexical register")
        source_value = self._clean_text(source, field="source")
        number_behavior_value = self._clean_text(
            number_behavior,
            field="number_behavior",
        )
        if number_behavior_value not in {
            "productive_singular_and_plural",
            "singular_dominant",
            "plural_only",
            "not_applicable",
        }:
            raise ValueError("invalid lexeme number behavior")
        number_evidence = self._clean_text(
            number_behavior_evidence,
            field="number_behavior_evidence",
        )
        gradation_status_value = self._clean_text(
            gradation_status,
            field="gradation_status",
        )
        if gradation_status_value not in {
            "present",
            "absent",
            "not_applicable",
        }:
            raise ValueError("invalid consonant-gradation status")
        gradation_source_value = self._clean_text(
            gradation_source,
            field="gradation_source",
        )
        gradation_json = self._canonical_json(gradation_evidence)
        if not isinstance(json.loads(gradation_json), dict):
            raise ValueError("gradation_evidence must be an object")
        metadata = (
            display,
            lexical_register_value,
            korp_pos.strip(),
            lemma_type_value,
            int(is_proper_name),
            number_behavior_value,
            number_evidence,
            gradation_status_value,
            gradation_json,
            gradation_source_value,
            int(gradation_status_value == "present"),
            source_value,
        )
        db = await self._ensure_db()
        async with self._op_lock:
            try:
                await db.execute(
                    """
                    INSERT INTO lexemes (
                        language, lemma_display, lemma_normalized, pos,
                        lexical_register, korp_pos,
                        lemma_type, sense_key, paradigm_key, is_proper_name,
                        number_behavior, number_behavior_evidence, gradation_status,
                        gradation_evidence_json, gradation_source,
                        has_consonant_gradation, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(
                        language, lemma_normalized, pos, sense_key, paradigm_key
                    ) DO NOTHING
                    """,
                    (
                        identity[0],
                        metadata[0],
                        identity[1],
                        identity[2],
                        metadata[1],
                        metadata[2],
                        metadata[3],
                        identity[3],
                        identity[4],
                        *metadata[4:],
                    ),
                )
                row = await self._fetchone(
                    db,
                    """
                    SELECT * FROM lexemes
                    WHERE language = ? AND lemma_normalized = ? AND pos = ?
                      AND sense_key = ? AND paradigm_key = ?
                    """,
                    identity,
                )
                if row is None:
                    raise RuntimeError("lexeme UPSERT did not produce a row")
                stored_metadata = (
                    str(row["lemma_display"]),
                    str(row["lexical_register"]),
                    str(row["korp_pos"]),
                    str(row["lemma_type"]),
                    int(row["is_proper_name"]),
                    str(row["number_behavior"]),
                    str(row["number_behavior_evidence"]),
                    str(row["gradation_status"]),
                    str(row["gradation_evidence_json"]),
                    str(row["gradation_source"]),
                    int(row["has_consonant_gradation"]),
                    str(row["source"]),
                )
                if stored_metadata != metadata:
                    await db.execute(
                        """
                        UPDATE lexemes
                        SET lemma_display = ?, lexical_register = ?,
                            korp_pos = ?, lemma_type = ?,
                            is_proper_name = ?, number_behavior = ?,
                            number_behavior_evidence = ?, gradation_status = ?,
                            gradation_evidence_json = ?, gradation_source = ?,
                            has_consonant_gradation = ?, source = ?
                        WHERE id = ? AND NOT EXISTS (
                            SELECT 1 FROM pair_lemmas
                            WHERE lexeme_id = lexemes.id
                        )
                        """,
                        (*metadata, int(row["id"])),
                    )
                    row = await self._fetchone(
                        db,
                        "SELECT * FROM lexemes WHERE id = ?",
                        (int(row["id"]),),
                    )
                    if row is None:
                        raise RuntimeError("lexeme UPSERT lost its stable row")
                    refreshed_metadata = (
                        str(row["lemma_display"]),
                        str(row["lexical_register"]),
                        str(row["korp_pos"]),
                        str(row["lemma_type"]),
                        int(row["is_proper_name"]),
                        str(row["number_behavior"]),
                        str(row["number_behavior_evidence"]),
                        str(row["gradation_status"]),
                        str(row["gradation_evidence_json"]),
                        str(row["gradation_source"]),
                        int(row["has_consonant_gradation"]),
                        str(row["source"]),
                    )
                    if refreshed_metadata != metadata:
                        referenced = await self._fetchone(
                            db,
                            """SELECT 1 FROM pair_lemmas
                               WHERE lexeme_id = ?
                               LIMIT 1""",
                            (int(row["id"]),),
                        )
                        if referenced is None:
                            raise RuntimeError("unreferenced lexeme metadata did not converge")
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return self._row_to_lexeme(row)

    async def upsert_lexeme_form(
        self,
        *,
        lexeme_id: int,
        slot_id: str,
        variant_key: str,
        language_register: str,
        surface_fi: str,
        morph: dict[str, str],
        surface_shape: str,
        components: list[dict[str, str]],
        variant_evidence: dict[str, object],
        min_cefr: str,
        catalog_content_signature: str,
    ) -> LexemeFormRecord:
        if lexeme_id <= 0:
            raise ValueError("lexeme_id must be positive")
        slot = self._clean_text(slot_id, field="slot_id")
        variant = self._clean_text(variant_key, field="variant_key")
        register = self._clean_text(language_register, field="language_register")
        if register not in enum_values(FormRegister):
            raise ValueError("invalid form language register")
        surface = self._clean_text(surface_fi, field="surface_fi")
        shape = self._clean_text(surface_shape, field="surface_shape")
        if shape not in enum_values(FormSurfaceShape):
            raise ValueError("invalid form surface shape")
        signature = self._clean_text(
            catalog_content_signature,
            field="catalog_content_signature",
        )
        cefr = self._clean_text(min_cefr, field="min_cefr")
        morph_json = self._canonical_json(morph)
        if not components:
            raise ValueError("form components must not be empty")
        normalized_components: list[dict[str, str]] = []
        for component in components:
            if set(component) != {"role", "text_fi"}:
                raise ValueError("form components require exactly role and text_fi")
            role = self._clean_text(component["role"], field="component.role")
            text_fi = self._clean_text(component["text_fi"], field="component.text_fi")
            if role not in enum_values(FormComponentRole):
                raise ValueError("invalid form component role")
            normalized_components.append({"role": role, "text_fi": text_fi})
        if " ".join(item["text_fi"] for item in normalized_components) != surface:
            raise ValueError("form components must reconstruct surface_fi exactly")
        if shape == FormSurfaceShape.SYNTHETIC.value and (
            len(normalized_components) != 1
            or normalized_components[0]["role"] != FormComponentRole.LEXICAL.value
        ):
            raise ValueError("synthetic form requires one lexical component")
        if shape == FormSurfaceShape.ANALYTIC.value and len(normalized_components) < 2:
            raise ValueError("analytic form requires at least two components")
        components_json = self._canonical_json(normalized_components)
        variant_evidence_json = self._canonical_json(variant_evidence)
        if not isinstance(json.loads(variant_evidence_json), dict):
            raise ValueError("variant_evidence must be an object")
        params = (lexeme_id, slot, variant, register)
        desired = {
            "surface_fi": surface,
            "normalized_surface": self.normalize_finnish(surface),
            "morph_json": morph_json,
            "surface_shape": shape,
            "components_json": components_json,
            "variant_evidence_json": variant_evidence_json,
            "min_cefr": cefr,
            "catalog_content_signature": signature,
        }
        db = await self._ensure_db()
        async with self._op_lock:
            try:
                row = await self._fetchone(
                    db,
                    """
                    SELECT * FROM lexeme_forms
                    WHERE lexeme_id = ? AND slot_id = ?
                      AND variant_key = ? AND language_register = ?
                    """,
                    params,
                )
                if row is None:
                    await db.execute(
                        """
                        INSERT INTO lexeme_forms (
                            lexeme_id, slot_id, surface_fi, normalized_surface,
                            morph_json, surface_shape, variant_key, language_register,
                            components_json, variant_evidence_json, min_cefr,
                            catalog_content_signature
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(
                            lexeme_id, slot_id, variant_key, language_register
                        ) DO NOTHING
                        """,
                        (
                            lexeme_id,
                            slot,
                            surface,
                            desired["normalized_surface"],
                            morph_json,
                            shape,
                            variant,
                            register,
                            components_json,
                            variant_evidence_json,
                            cefr,
                            signature,
                        ),
                    )
                    row = await self._fetchone(
                        db,
                        """
                        SELECT * FROM lexeme_forms
                        WHERE lexeme_id = ? AND slot_id = ?
                          AND variant_key = ? AND language_register = ?
                        """,
                        params,
                    )
                    if row is None:
                        raise RuntimeError("lexeme form UPSERT did not produce a row")
                form_id = int(row["id"])
                changed = any(str(row[key]) != value for key, value in desired.items())
                if changed:
                    await db.execute(
                        """
                        UPDATE lexeme_forms
                        SET surface_fi = ?, normalized_surface = ?, morph_json = ?,
                            surface_shape = ?, components_json = ?,
                            variant_evidence_json = ?, min_cefr = ?,
                            catalog_content_signature = ?
                        WHERE id = ? AND NOT EXISTS (
                            SELECT 1
                            FROM pair_form_items AS pfi
                            JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
                            WHERE pfi.lexeme_form_id = lexeme_forms.id
                              AND pl.state = 'published'
                        )
                        """,
                        (
                            surface,
                            desired["normalized_surface"],
                            morph_json,
                            shape,
                            components_json,
                            variant_evidence_json,
                            cefr,
                            signature,
                            form_id,
                        ),
                    )
                row = await self._fetchone(
                    db,
                    "SELECT * FROM lexeme_forms WHERE id = ?",
                    (form_id,),
                )
                if row is None:
                    raise RuntimeError("lexeme form UPSERT lost its stable row")
                if any(str(row[key]) != value for key, value in desired.items()):
                    published = await self._fetchone(
                        db,
                        """SELECT 1
                           FROM pair_form_items AS pfi
                           JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
                           WHERE pfi.lexeme_form_id = ? AND pl.state = 'published'
                           LIMIT 1""",
                        (form_id,),
                    )
                    if published is None:
                        raise RuntimeError("unpublished lexeme form content did not converge")
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        if row is None:
            raise RuntimeError("lexeme form UPSERT did not produce a row")
        return self._row_to_lexeme_form(row)

    async def upsert_lexeme_slot_assessment(
        self,
        *,
        lexeme_id: int,
        slot_id: str,
        applicability: str,
        applicability_evidence: str,
        catalog_content_signature: str,
    ) -> LexemeSlotAssessmentRecord:
        """Persist one terminal result and return the canonical stored winner."""
        if lexeme_id <= 0:
            raise ValueError("lexeme_id must be positive")
        slot = self._clean_text(slot_id, field="slot_id")
        state = self._clean_text(applicability, field="applicability")
        if state not in {
            SlotApplicability.APPLICABLE.value,
            SlotApplicability.NOT_APPLICABLE.value,
            SlotApplicability.DEFECTIVE.value,
            SlotApplicability.RARE_BUT_VALID.value,
        }:
            raise ValueError("invalid slot applicability")
        evidence = self._clean_text(
            applicability_evidence,
            field="applicability_evidence",
        )
        signature = self._clean_text(
            catalog_content_signature,
            field="catalog_content_signature",
        )
        db = await self._ensure_db()
        async with self._op_lock:
            try:
                await db.execute(
                    """
                    INSERT INTO lexeme_slot_assessments (
                        lexeme_id, slot_id, applicability,
                        applicability_evidence, catalog_content_signature
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(lexeme_id, slot_id, catalog_content_signature)
                    DO NOTHING
                    """,
                    (lexeme_id, slot, state, evidence, signature),
                )
                row = await self._fetchone(
                    db,
                    """SELECT lexeme_id, slot_id, applicability,
                              applicability_evidence, catalog_content_signature
                       FROM lexeme_slot_assessments
                       WHERE lexeme_id = ? AND slot_id = ?
                         AND catalog_content_signature = ?""",
                    (lexeme_id, slot, signature),
                )
                if row is None:
                    raise RuntimeError("lexeme slot assessment UPSERT lost its stable row")
                stored = (
                    str(row["applicability"]),
                    str(row["applicability_evidence"]),
                )
                if stored != (state, evidence):
                    await db.execute(
                        """UPDATE lexeme_slot_assessments
                           SET applicability = ?, applicability_evidence = ?,
                               updated_at = datetime('now')
                           WHERE lexeme_id = ? AND slot_id = ?
                             AND catalog_content_signature = ?
                             AND NOT EXISTS (
                                 SELECT 1 FROM pair_lemmas AS pl
                                 WHERE pl.lexeme_id = lexeme_slot_assessments.lexeme_id
                                   AND pl.state = 'published'
                             )""",
                        (state, evidence, lexeme_id, slot, signature),
                    )
                    row = await self._fetchone(
                        db,
                        """SELECT lexeme_id, slot_id, applicability,
                                  applicability_evidence, catalog_content_signature
                           FROM lexeme_slot_assessments
                           WHERE lexeme_id = ? AND slot_id = ?
                             AND catalog_content_signature = ?""",
                        (lexeme_id, slot, signature),
                    )
                    if row is None:
                        raise RuntimeError("lexeme slot assessment UPSERT lost its stable row")
                    stored = (
                        str(row["applicability"]),
                        str(row["applicability_evidence"]),
                    )
                    if stored != (state, evidence):
                        published = await self._fetchone(
                            db,
                            """SELECT 1 FROM pair_lemmas
                               WHERE lexeme_id = ? AND state = 'published'
                               LIMIT 1""",
                            (lexeme_id,),
                        )
                        if published is None:
                            raise RuntimeError(
                                "unpublished lexeme slot assessment did not converge"
                            )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return LexemeSlotAssessmentRecord(
            lexeme_id=int(row["lexeme_id"]),
            slot_id=str(row["slot_id"]),
            applicability=str(row["applicability"]),
            applicability_evidence=str(row["applicability_evidence"]),
            catalog_content_signature=str(row["catalog_content_signature"]),
        )

    async def get_lexeme_form_by_identity(
        self,
        *,
        lexeme_id: int,
        slot_id: str,
        variant_key: str,
        language_register: str,
    ) -> LexemeFormRecord | None:
        """Return one stable realization identity without mutating its winner."""
        if lexeme_id <= 0:
            raise ValueError("lexeme_id must be positive")
        params = (
            lexeme_id,
            self._clean_text(slot_id, field="slot_id"),
            self._clean_text(variant_key, field="variant_key"),
            self._clean_text(language_register, field="language_register"),
        )
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """SELECT * FROM lexeme_forms
                   WHERE lexeme_id = ? AND slot_id = ?
                     AND variant_key = ? AND language_register = ?""",
                params,
            )
        return self._row_to_lexeme_form(row) if row is not None else None

    async def reserve_pair_rank(
        self,
        *,
        pair_id: int,
        learning_rank: int,
        lexeme_id: int,
        lemma_type_resolution_json: str,
        expected_lexical_register: str | None = None,
    ) -> PairLemmaRecord:
        if learning_rank < 1 or pair_id <= 0 or lexeme_id <= 0:
            raise ValueError("pair_id, lexeme_id, and one-based learning_rank are required")
        resolution_json, resolution = self._canonical_lemma_type_resolution(
            lemma_type_resolution_json
        )
        lexical_register = (
            self._clean_text(expected_lexical_register, field="expected_lexical_register")
            if expected_lexical_register is not None
            else None
        )
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                lexeme = await self._fetchone(
                    db,
                    "SELECT * FROM lexemes WHERE id = ?",
                    (lexeme_id,),
                )
                if lexeme is None:
                    raise ValueError("reserved pair lemma references an unknown lexeme")
                expected_resolution_identity = (
                    str(lexeme["lemma_display"]),
                    str(lexeme["lemma_type"]),
                    str(lexeme["pos"]),
                    str(lexeme["sense_key"]),
                    bool(lexeme["is_proper_name"]),
                    str(lexeme["number_behavior"]),
                    str(lexeme["number_behavior_evidence"]),
                    str(lexeme["lexical_register"]),
                )
                if (
                    self._lemma_type_resolution_identity(resolution)
                    != expected_resolution_identity
                ):
                    raise ValueError(
                        "lemma-type resolution checkpoint disagrees with current lexeme"
                    )
                if lexical_register is not None and (
                    resolution.lexical_register.value != lexical_register
                ):
                    raise ValueError(
                        "lemma-type resolution checkpoint disagrees with lexical register"
                    )

                canonical_row = await self._fetchone(
                    db,
                    """SELECT lemma_type_resolution_json
                       FROM pair_lemmas
                       WHERE lexeme_id = ? AND lemma_type_resolution_json != '{}'
                       ORDER BY id
                       LIMIT 1""",
                    (lexeme_id,),
                )
                if canonical_row is not None:
                    canonical_json, canonical_resolution = self._canonical_lemma_type_resolution(
                        str(canonical_row["lemma_type_resolution_json"])
                    )
                    if (
                        self._lemma_type_resolution_identity(canonical_resolution)
                        != expected_resolution_identity
                    ):
                        raise ValueError(
                            "canonical lemma-type checkpoint disagrees with current lexeme"
                        )
                    resolution_json = canonical_json
                row = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE pair_id = ? AND learning_rank = ?",
                    (pair_id, learning_rank),
                )
                if row is None:
                    cursor = await db.execute(
                        """
                        INSERT INTO pair_lemmas (
                            pair_id, learning_rank, lexeme_id, state,
                            lemma_type_resolution_json
                        ) VALUES (?, ?, ?, 'reserved', ?)
                        """,
                        (pair_id, learning_rank, lexeme_id, resolution_json),
                    )
                    row_id = cursor.lastrowid
                else:
                    row_id = int(row["id"])
                    if str(row["state"]) == "published":
                        if int(row["lexeme_id"]) != lexeme_id:
                            raise ValueError("published pair lemma identity is immutable")
                        await db.commit()
                        return self._row_to_pair_lemma(row)
                    if int(row["lexeme_id"]) != lexeme_id:
                        await db.execute(
                            "DELETE FROM pair_form_items WHERE pair_lemma_id = ?",
                            (row_id,),
                        )
                        await db.execute(
                            """
                        UPDATE pair_lemmas
                        SET lexeme_id = ?, anchor_lexeme_form_id = NULL,
                            catalog_content_signature = '', projection_signature = '',
                            ranking_policy_version = '', lemma_type_resolution_json = ?,
                            reservation_attempts = reservation_attempts + 1,
                            failure_count = 0, last_failure_code = '',
                            not_before = NULL, reserved_at = datetime('now')
                        WHERE id = ? AND state = 'reserved'
                            """,
                            (lexeme_id, resolution_json, row_id),
                        )
                    elif str(row["lemma_type_resolution_json"]) != resolution_json:
                        raise ValueError(
                            "reserved pair lemma checkpoint disagrees with canonical resolution"
                        )
                if row_id is None:
                    raise RuntimeError("rank reservation returned no id")
                row = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE id = ?",
                    (int(row_id),),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        if row is None:
            raise RuntimeError("rank reservation did not produce a row")
        return self._row_to_pair_lemma(row)

    async def record_reserved_pair_failure(
        self,
        pair_lemma_id: int,
        *,
        failure_code: str,
        not_before: datetime | None = None,
    ) -> PairAnchorRankRecord:
        """Record bounded retry evidence without changing published identity."""
        if pair_lemma_id <= 0:
            raise ValueError("pair_lemma_id must be positive")
        if not_before is not None and (
            not_before.tzinfo is None or not_before.utcoffset() is None
        ):
            raise ValueError("not_before must be offset-aware")
        code = self._clean_text(failure_code, field="failure_code")
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """
                UPDATE pair_lemmas
                SET failure_count = failure_count + 1,
                    last_failure_code = ?, not_before = ?,
                    reserved_at = datetime('now')
                WHERE id = ? AND state = 'reserved'
                """,
                (
                    code,
                    not_before.astimezone(timezone.utc).isoformat()
                    if not_before is not None
                    else None,
                    pair_lemma_id,
                ),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                raise ValueError("only an unpublished reserved rank may record failure")
            row = await self._fetchone(
                db,
                """SELECT pl.id AS pair_lemma_id, pl.pair_id, pl.learning_rank,
                          pl.lexeme_id, pl.state, 0 AS anchor_ready,
                          pl.reservation_attempts, pl.failure_count,
                          pl.last_failure_code, pl.not_before
                   FROM pair_lemmas AS pl WHERE pl.id = ?""",
                (pair_lemma_id,),
            )
            await db.commit()
        assert row is not None
        return self._row_to_anchor_rank(row)

    async def list_pair_anchor_ranks(
        self, pair_id: int, *, through_rank: int
    ) -> tuple[PairAnchorRankRecord, ...]:
        """Return every one-based anchor rank, including explicit holes."""
        if through_rank < 0:
            raise ValueError("through_rank cannot be negative")
        if through_rank == 0:
            return ()
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                """
                WITH RECURSIVE ranks(rank_value) AS (
                    SELECT 1
                    UNION ALL
                    SELECT rank_value + 1 FROM ranks WHERE rank_value < ?
                )
                SELECT pl.id AS pair_lemma_id, ? AS pair_id,
                       ranks.rank_value AS learning_rank, pl.lexeme_id,
                       COALESCE(pl.state, 'missing') AS state,
                       CASE WHEN pl.state = 'published'
                                 AND li.availability_state = 'ready'
                                 AND cv.id IS NOT NULL
                            THEN 1 ELSE 0 END AS anchor_ready,
                       COALESCE(pl.reservation_attempts, 0) AS reservation_attempts,
                       COALESCE(pl.failure_count, 0) AS failure_count,
                       COALESCE(pl.last_failure_code, '') AS last_failure_code,
                       pl.not_before
                FROM ranks
                LEFT JOIN pair_lemmas AS pl
                  ON pl.pair_id = ? AND pl.learning_rank = ranks.rank_value
                LEFT JOIN pair_form_items AS pfi
                  ON pfi.pair_lemma_id = pl.id AND pfi.is_anchor = 1
                LEFT JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
                LEFT JOIN card_versions AS cv
                  ON cv.learning_item_id = li.id AND cv.state = 'active'
                ORDER BY ranks.rank_value
                """,
                (through_rank, pair_id, pair_id),
            )
        return tuple(self._row_to_anchor_rank(row) for row in rows)

    async def publish_pair_lemma(
        self,
        *,
        pair_lemma_id: int,
        anchor_lexeme_form_id: int,
        catalog_content_signature: str,
        projection_signature: str,
        ranking_policy_version: str,
        forms: Sequence[PairFormPublication],
        anchor_content: InventoryCardContent,
        anchor_quality: dict[str, Any] | None = None,
        anchor_provenance: dict[str, Any] | None = None,
    ) -> PairLemmaRecord:
        if pair_lemma_id <= 0 or anchor_lexeme_form_id <= 0:
            raise ValueError("pair lemma and anchor form IDs must be positive")
        catalog_content_signature = self._clean_text(
            catalog_content_signature,
            field="catalog_content_signature",
        )
        projection_signature = self._clean_text(
            projection_signature,
            field="projection_signature",
        )
        ranking_policy_version = self._clean_text(
            ranking_policy_version,
            field="ranking_policy_version",
        )
        self._validate_card_content(anchor_content)
        self._validate_metadata_json(
            quality=anchor_quality,
            provenance=anchor_provenance,
        )
        form_rows = tuple(forms)
        if not form_rows:
            raise ValueError("published pair lemma requires a non-empty form projection")
        anchors = [form for form in form_rows if form.is_anchor]
        if len(anchors) != 1 or anchors[0].lexeme_form_id != anchor_lexeme_form_id:
            raise ValueError("published pair lemma requires exactly one matching anchor")
        if any(form.projection_signature != projection_signature for form in form_rows):
            raise ValueError("all frozen forms must use the publication projection signature")
        if any(form.ranking_policy_version != ranking_policy_version for form in form_rows):
            raise ValueError("all frozen forms must use the publication ranking policy")
        self._validate_form_publications(form_rows)

        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                pair_lemma = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE id = ?",
                    (pair_lemma_id,),
                )
                if pair_lemma is None:
                    raise ValueError("unknown pair lemma")
                if str(pair_lemma["state"]) == "published":
                    self._assert_same_publication(
                        pair_lemma,
                        anchor_lexeme_form_id=anchor_lexeme_form_id,
                        catalog_content_signature=catalog_content_signature,
                        projection_signature=projection_signature,
                        ranking_policy_version=ranking_policy_version,
                    )
                    await self._assert_frozen_projection(
                        db,
                        pair_lemma_id=pair_lemma_id,
                        forms=form_rows,
                    )
                    await self._assert_catalog_signature_for_forms(
                        db,
                        form_ids=tuple(form.lexeme_form_id for form in form_rows),
                        catalog_content_signature=catalog_content_signature,
                    )
                    await self._assert_initial_anchor_content(
                        db,
                        pair_lemma_id=pair_lemma_id,
                        content=anchor_content,
                        quality=anchor_quality,
                        provenance=anchor_provenance,
                    )
                    await db.commit()
                    return self._row_to_pair_lemma(pair_lemma)

                form_ids = tuple(form.lexeme_form_id for form in form_rows)
                lexeme_ids = await self._lexeme_ids_for_forms(db, form_ids)
                if lexeme_ids != {int(pair_lemma["lexeme_id"])}:
                    raise ValueError("every published form must belong to the reserved lexeme")
                await self._assert_catalog_signature_for_forms(
                    db,
                    form_ids=form_ids,
                    catalog_content_signature=catalog_content_signature,
                )

                await db.execute(
                    "DELETE FROM pair_form_items WHERE pair_lemma_id = ?",
                    (pair_lemma_id,),
                )
                anchor_learning_item_id: int | None = None
                for form in form_rows:
                    cursor = await db.execute(
                        """
                        INSERT INTO pair_form_items (
                            pair_lemma_id, lexeme_form_id, stage, stage_rank,
                            priority_score, evidence_status, evidence_confidence,
                            is_anchor, projection_signature, ranking_policy_version,
                            evidence_fingerprint
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pair_lemma_id,
                            form.lexeme_form_id,
                            form.stage,
                            form.stage_rank,
                            form.priority_score,
                            form.evidence_status,
                            form.evidence_confidence,
                            int(form.is_anchor),
                            form.projection_signature,
                            form.ranking_policy_version,
                            form.evidence_fingerprint,
                        ),
                    )
                    pair_form_item_id = cursor.lastrowid
                    if pair_form_item_id is None:
                        raise RuntimeError("pair form publication returned no id")
                    item_cursor = await db.execute(
                        "INSERT INTO learning_items (pair_form_item_id) VALUES (?)",
                        (pair_form_item_id,),
                    )
                    if form.is_anchor:
                        if item_cursor.lastrowid is None:
                            raise RuntimeError("anchor learning item insert returned no id")
                        anchor_learning_item_id = int(item_cursor.lastrowid)
                if anchor_learning_item_id is None:
                    raise RuntimeError("pair publication did not create its anchor item")
                await db.execute(
                    """
                    INSERT INTO card_versions (
                        learning_item_id, content_version, state, phrase_fi,
                        phrase_ru, grammar_note_standard, grammar_note_advanced,
                        dialogue_fi, dialogue_ru,
                        exercise_type, exercise_prompt, correct_answer, hints_json,
                        quality_json, provenance_json, activated_at
                    ) VALUES (
                        ?, 1, 'active',
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        datetime('now')
                    )
                    """,
                    (
                        anchor_learning_item_id,
                        anchor_content.phrase_fi,
                        anchor_content.phrase_ru,
                        anchor_content.grammar_note_standard,
                        anchor_content.grammar_note_advanced,
                        anchor_content.dialogue_fi,
                        anchor_content.dialogue_ru,
                        anchor_content.exercise_type,
                        anchor_content.exercise_prompt,
                        anchor_content.correct_answer,
                        self._canonical_json(list(anchor_content.hints)),
                        self._canonical_json(anchor_quality or {}),
                        self._canonical_json(anchor_provenance or {}),
                    ),
                )
                await db.execute(
                    """
                    UPDATE learning_items
                    SET availability_state = 'ready', updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (anchor_learning_item_id,),
                )
                await db.execute(
                    """
                    UPDATE pair_lemmas
                    SET state = 'published', anchor_lexeme_form_id = ?,
                        catalog_content_signature = ?, projection_signature = ?,
                        ranking_policy_version = ?, published_at = datetime('now')
                    WHERE id = ? AND state = 'reserved'
                    """,
                    (
                        anchor_lexeme_form_id,
                        catalog_content_signature,
                        projection_signature,
                        ranking_policy_version,
                        pair_lemma_id,
                    ),
                )
                pair_lemma = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE id = ?",
                    (pair_lemma_id,),
                )
                await self._recompute_frontier_unlocked(
                    db,
                    int(pair_lemma["pair_id"]),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        if pair_lemma is None:
            raise RuntimeError("pair publication did not produce a row")
        return self._row_to_pair_lemma(pair_lemma)

    async def prepare_pair_projection(
        self,
        *,
        pair_lemma_id: int,
        forms: Sequence[PairFormPublication],
    ) -> tuple[PreparedLearningItemRecord, ...]:
        """Create stable logical item IDs while the pair rank remains unpublished."""
        form_rows = tuple(forms)
        if not form_rows or sum(form.is_anchor for form in form_rows) != 1:
            raise ValueError("prepared projection requires exactly one anchor")
        projection_signatures = {form.projection_signature for form in form_rows}
        ranking_versions = {form.ranking_policy_version for form in form_rows}
        if len(projection_signatures) != 1 or len(ranking_versions) != 1:
            raise ValueError("prepared projection must use one signed policy identity")
        self._validate_form_publications(form_rows)

        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                pair_lemma = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE id = ?",
                    (pair_lemma_id,),
                )
                if pair_lemma is None:
                    raise ValueError("unknown pair lemma")
                lexeme_ids = await self._lexeme_ids_for_forms(
                    db,
                    tuple(form.lexeme_form_id for form in form_rows),
                )
                if lexeme_ids != {int(pair_lemma["lexeme_id"])}:
                    raise ValueError("every prepared form must belong to the reserved lexeme")

                existing = await self._fetchall(
                    db,
                    """SELECT pfi.*, li.id AS learning_item_id
                       FROM pair_form_items AS pfi
                       JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
                       WHERE pfi.pair_lemma_id = ? ORDER BY pfi.stage, pfi.stage_rank""",
                    (pair_lemma_id,),
                )
                if existing:
                    await self._assert_frozen_projection(
                        db,
                        pair_lemma_id=pair_lemma_id,
                        forms=form_rows,
                    )
                else:
                    if str(pair_lemma["state"]) != "reserved":
                        raise ValueError("published projection cannot be recreated")
                    for form in form_rows:
                        cursor = await db.execute(
                            """INSERT INTO pair_form_items (
                                   pair_lemma_id, lexeme_form_id, stage, stage_rank,
                                   priority_score, evidence_status, evidence_confidence,
                                   is_anchor, projection_signature,
                                   ranking_policy_version, evidence_fingerprint
                               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                pair_lemma_id,
                                form.lexeme_form_id,
                                form.stage,
                                form.stage_rank,
                                form.priority_score,
                                form.evidence_status,
                                form.evidence_confidence,
                                int(form.is_anchor),
                                form.projection_signature,
                                form.ranking_policy_version,
                                form.evidence_fingerprint,
                            ),
                        )
                        if cursor.lastrowid is None:
                            raise RuntimeError("prepared pair form insert returned no id")
                        await db.execute(
                            "INSERT INTO learning_items (pair_form_item_id) VALUES (?)",
                            (int(cursor.lastrowid),),
                        )
                rows = await self._fetchall(
                    db,
                    """SELECT pfi.id AS pair_form_item_id,
                              li.id AS learning_item_id, pfi.pair_lemma_id,
                              pfi.lexeme_form_id, pfi.is_anchor
                       FROM pair_form_items AS pfi
                       JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
                       WHERE pfi.pair_lemma_id = ?
                       ORDER BY pfi.stage, pfi.stage_rank""",
                    (pair_lemma_id,),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return tuple(
            PreparedLearningItemRecord(
                pair_form_item_id=int(row["pair_form_item_id"]),
                learning_item_id=int(row["learning_item_id"]),
                pair_lemma_id=int(row["pair_lemma_id"]),
                lexeme_form_id=int(row["lexeme_form_id"]),
                is_anchor=bool(row["is_anchor"]),
            )
            for row in rows
        )

    async def publish_prepared_pair_lemma(
        self,
        *,
        pair_lemma_id: int,
        anchor_lexeme_form_id: int,
        catalog_content_signature: str,
        projection_signature: str,
        ranking_policy_version: str,
    ) -> PairLemmaRecord:
        """Publish a prepared rank only after its stable anchor item is ready."""
        if pair_lemma_id <= 0 or anchor_lexeme_form_id <= 0:
            raise ValueError("pair lemma and anchor form IDs must be positive")
        catalog_content_signature = self._clean_text(
            catalog_content_signature,
            field="catalog_content_signature",
        )
        projection_signature = self._clean_text(
            projection_signature,
            field="projection_signature",
        )
        ranking_policy_version = self._clean_text(
            ranking_policy_version,
            field="ranking_policy_version",
        )
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                pair_lemma = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE id = ?",
                    (pair_lemma_id,),
                )
                if pair_lemma is None:
                    raise ValueError("unknown pair lemma")
                prepared_forms = await self._fetchall(
                    db,
                    """
                    SELECT pfi.lexeme_form_id, pfi.is_anchor,
                           pfi.projection_signature, pfi.ranking_policy_version,
                           lf.catalog_content_signature
                    FROM pair_form_items AS pfi
                    JOIN lexeme_forms AS lf ON lf.id = pfi.lexeme_form_id
                    WHERE pfi.pair_lemma_id = ?
                    """,
                    (pair_lemma_id,),
                )
                if not prepared_forms:
                    raise ValueError("prepared pair lemma has no frozen form projection")
                prepared_anchors = [row for row in prepared_forms if bool(row["is_anchor"])]
                if (
                    len(prepared_anchors) != 1
                    or int(prepared_anchors[0]["lexeme_form_id"]) != anchor_lexeme_form_id
                ):
                    raise ValueError("prepared projection anchor identity mismatch")
                if any(
                    str(row["catalog_content_signature"]) != catalog_content_signature
                    for row in prepared_forms
                ):
                    raise ValueError("prepared projection catalog signature mismatch")
                if any(
                    str(row["projection_signature"]) != projection_signature
                    or str(row["ranking_policy_version"]) != ranking_policy_version
                    for row in prepared_forms
                ):
                    raise ValueError("prepared projection policy identity mismatch")
                if str(pair_lemma["state"]) == "published":
                    self._assert_same_publication(
                        pair_lemma,
                        anchor_lexeme_form_id=anchor_lexeme_form_id,
                        catalog_content_signature=catalog_content_signature,
                        projection_signature=projection_signature,
                        ranking_policy_version=ranking_policy_version,
                    )
                    await db.commit()
                    return self._row_to_pair_lemma(pair_lemma)
                anchor = await self._fetchone(
                    db,
                    """SELECT pfi.projection_signature,
                              pfi.ranking_policy_version,
                              li.availability_state, cv.id AS card_version_id
                       FROM pair_form_items AS pfi
                       JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
                       LEFT JOIN card_versions AS cv
                         ON cv.learning_item_id = li.id AND cv.state = 'active'
                       WHERE pfi.pair_lemma_id = ?
                         AND pfi.lexeme_form_id = ? AND pfi.is_anchor = 1""",
                    (pair_lemma_id, anchor_lexeme_form_id),
                )
                if anchor is None or anchor["card_version_id"] is None:
                    raise ValueError("prepared anchor content is not active")
                if str(anchor["availability_state"]) != "ready":
                    raise ValueError("prepared anchor item is not ready")
                if (
                    str(anchor["projection_signature"]) != projection_signature
                    or str(anchor["ranking_policy_version"]) != ranking_policy_version
                ):
                    raise ValueError("prepared anchor policy identity mismatch")
                await db.execute(
                    """UPDATE pair_lemmas
                       SET state = 'published', anchor_lexeme_form_id = ?,
                           catalog_content_signature = ?, projection_signature = ?,
                           ranking_policy_version = ?, published_at = datetime('now')
                       WHERE id = ? AND state = 'reserved'""",
                    (
                        anchor_lexeme_form_id,
                        catalog_content_signature,
                        projection_signature,
                        ranking_policy_version,
                        pair_lemma_id,
                    ),
                )
                pair_lemma = await self._fetchone(
                    db,
                    "SELECT * FROM pair_lemmas WHERE id = ?",
                    (pair_lemma_id,),
                )
                await self._recompute_frontier_unlocked(
                    db,
                    int(pair_lemma["pair_id"]),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        assert pair_lemma is not None
        return self._row_to_pair_lemma(pair_lemma)

    async def get_learning_item_id(
        self,
        *,
        pair_lemma_id: int,
        lexeme_form_id: int,
    ) -> int | None:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """
                SELECT li.id
                FROM learning_items AS li
                JOIN pair_form_items AS pfi ON pfi.id = li.pair_form_item_id
                WHERE pfi.pair_lemma_id = ? AND pfi.lexeme_form_id = ?
                """,
                (pair_lemma_id, lexeme_form_id),
            )
        return int(row["id"]) if row is not None else None

    async def activate_card_version(
        self,
        *,
        learning_item_id: int,
        content: InventoryCardContent,
        quality: dict[str, Any] | None = None,
        provenance: dict[str, Any] | None = None,
    ) -> int:
        self._validate_card_content(content)
        self._validate_metadata_json(quality=quality, provenance=provenance)
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                exists = await self._fetchone(
                    db,
                    "SELECT id FROM learning_items WHERE id = ?",
                    (learning_item_id,),
                )
                if exists is None:
                    raise ValueError("unknown learning item")
                row = await self._fetchone(
                    db,
                    "SELECT COALESCE(MAX(content_version), 0) AS value "
                    "FROM card_versions WHERE learning_item_id = ?",
                    (learning_item_id,),
                )
                next_version = int(row["value"]) + 1 if row else 1
                cursor = await db.execute(
                    """
                    INSERT INTO card_versions (
                        learning_item_id, content_version, state, phrase_fi,
                        phrase_ru, grammar_note_standard, grammar_note_advanced,
                        dialogue_fi, dialogue_ru,
                        exercise_type, exercise_prompt, correct_answer, hints_json,
                        quality_json, provenance_json
                    ) VALUES (
                        ?, ?, 'candidate',
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?
                    )
                    """,
                    (
                        learning_item_id,
                        next_version,
                        content.phrase_fi,
                        content.phrase_ru,
                        content.grammar_note_standard,
                        content.grammar_note_advanced,
                        content.dialogue_fi,
                        content.dialogue_ru,
                        content.exercise_type,
                        content.exercise_prompt,
                        content.correct_answer,
                        self._canonical_json(list(content.hints)),
                        self._canonical_json(quality or {}),
                        self._canonical_json(provenance or {}),
                    ),
                )
                version_id = cursor.lastrowid
                if version_id is None:
                    raise RuntimeError("card version insert returned no id")
                await db.execute(
                    """
                    UPDATE card_versions
                    SET state = 'superseded'
                    WHERE learning_item_id = ? AND state = 'active'
                    """,
                    (learning_item_id,),
                )
                await db.execute(
                    """
                    UPDATE card_versions
                    SET state = 'active', activated_at = datetime('now')
                    WHERE id = ? AND state = 'candidate'
                    """,
                    (version_id,),
                )
                await db.execute(
                    """
                    UPDATE learning_items
                    SET availability_state = 'ready', updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (learning_item_id,),
                )
                pair_id = await self._pair_id_for_learning_item(db, learning_item_id)
                await self._recompute_frontier_unlocked(db, pair_id)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return int(version_id)

    async def save_candidate_card_version(
        self,
        *,
        learning_item_id: int,
        source_work_id: int,
        content: InventoryCardContent,
        quality: dict[str, Any] | None = None,
        provenance: dict[str, Any] | None = None,
    ) -> int:
        """Persist one idempotent validated candidate before activation."""
        if source_work_id <= 0:
            raise ValueError("source_work_id must be positive")
        self._validate_card_content(content)
        self._validate_metadata_json(quality=quality, provenance=provenance)
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                existing = await self._fetchone(
                    db,
                    """SELECT * FROM card_versions
                       WHERE learning_item_id = ? AND source_work_id = ?""",
                    (learning_item_id, source_work_id),
                )
                if existing is not None:
                    self._assert_same_card_version(
                        existing,
                        content=content,
                        quality=quality,
                        provenance=provenance,
                    )
                    await db.commit()
                    return int(existing["id"])
                item = await self._fetchone(
                    db,
                    "SELECT id FROM learning_items WHERE id = ?",
                    (learning_item_id,),
                )
                if item is None:
                    raise ValueError("unknown learning item")
                version = await self._fetchone(
                    db,
                    "SELECT COALESCE(MAX(content_version), 0) AS value "
                    "FROM card_versions WHERE learning_item_id = ?",
                    (learning_item_id,),
                )
                cursor = await db.execute(
                    """INSERT INTO card_versions (
                           learning_item_id, content_version, state, phrase_fi,
                           phrase_ru, grammar_note_standard, grammar_note_advanced,
                           dialogue_fi, dialogue_ru,
                           exercise_type, exercise_prompt, correct_answer,
                           hints_json, quality_json, provenance_json, source_work_id
                       ) VALUES (
                           ?, ?, 'candidate',
                           ?, ?, ?, ?,
                           ?, ?, ?, ?,
                           ?, ?, ?, ?,
                           ?
                       )""",
                    (
                        learning_item_id,
                        int(version["value"]) + 1,
                        content.phrase_fi,
                        content.phrase_ru,
                        content.grammar_note_standard,
                        content.grammar_note_advanced,
                        content.dialogue_fi,
                        content.dialogue_ru,
                        content.exercise_type,
                        content.exercise_prompt,
                        content.correct_answer,
                        self._canonical_json(list(content.hints)),
                        self._canonical_json(quality or {}),
                        self._canonical_json(provenance or {}),
                        source_work_id,
                    ),
                )
                if cursor.lastrowid is None:
                    raise RuntimeError("candidate card insert returned no id")
                version_id = int(cursor.lastrowid)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return version_id

    async def activate_candidate_card_version(self, card_version_id: int) -> int:
        """Atomically activate one persisted candidate and preserve item identity."""
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                version = await self._fetchone(
                    db,
                    "SELECT * FROM card_versions WHERE id = ?",
                    (card_version_id,),
                )
                if version is None:
                    raise ValueError("unknown card version")
                if str(version["state"]) == "active":
                    await db.commit()
                    return card_version_id
                if str(version["state"]) != "candidate":
                    raise ValueError("only a candidate card version may be activated")
                self._validate_stored_card_version(version)
                learning_item_id = int(version["learning_item_id"])
                await db.execute(
                    """UPDATE card_versions SET state = 'superseded'
                       WHERE learning_item_id = ? AND state = 'active'""",
                    (learning_item_id,),
                )
                await db.execute(
                    """UPDATE card_versions
                       SET state = 'active', activated_at = datetime('now')
                       WHERE id = ? AND state = 'candidate'""",
                    (card_version_id,),
                )
                await db.execute(
                    """UPDATE learning_items
                       SET availability_state = 'ready', updated_at = datetime('now')
                       WHERE id = ?""",
                    (learning_item_id,),
                )
                pair_id = await self._pair_id_for_learning_item(db, learning_item_id)
                await self._recompute_frontier_unlocked(db, pair_id)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return card_version_id

    async def get_active_card_version_id(self, learning_item_id: int) -> int | None:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """SELECT id FROM card_versions
                   WHERE learning_item_id = ? AND state = 'active'""",
                (learning_item_id,),
            )
        return int(row["id"]) if row is not None else None

    async def get_source_work_card_version(
        self, *, learning_item_id: int, source_work_id: int
    ) -> tuple[int, str] | None:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """SELECT id, state FROM card_versions
                   WHERE learning_item_id = ? AND source_work_id = ?""",
                (learning_item_id, source_work_id),
            )
        return (int(row["id"]), str(row["state"])) if row is not None else None

    async def hydrate_supply_target(
        self,
        *,
        pair_id: int,
        pair_lemma_id: int,
        lexeme_id: int,
        lexeme_form_id: int,
        learning_item_id: int,
        lane: str,
        pair_rank: int,
        content_policy_version: str,
        projection_signature: str,
    ) -> SupplyTarget:
        """Reconstruct prompt payload from stable work identity after restart."""
        from yki.core.prefetch.models import SupplyTarget

        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """SELECT lp.id AS pair_id, pl.id AS pair_lemma_id,
                          pl.lexeme_id, pfi.lexeme_form_id, li.id AS learning_item_id,
                          pl.learning_rank, lx.lemma_display, lx.lemma_type, lx.pos,
                          lx.lexical_register,
                          lx.has_consonant_gradation,
                          lx.gradation_evidence_json,
                          json_extract(pl.lemma_type_resolution_json, '$.sense_gloss_ru')
                              AS sense_gloss_ru,
                          lf.surface_fi, lf.slot_id, lf.language_register,
                          pfi.stage, pfi.stage_rank,
                          lf.catalog_content_signature,
                          pfi.projection_signature, pfi.ranking_policy_version,
                          pfi.is_anchor
                   FROM learning_items AS li
                   JOIN pair_form_items AS pfi ON pfi.id = li.pair_form_item_id
                   JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
                   JOIN learning_pairs AS lp ON lp.id = pl.pair_id
                   JOIN lexemes AS lx ON lx.id = pl.lexeme_id
                   JOIN lexeme_forms AS lf ON lf.id = pfi.lexeme_form_id
                   WHERE lp.id = ? AND pl.id = ? AND pl.lexeme_id = ?
                     AND pfi.lexeme_form_id = ? AND li.id = ?""",
                (
                    pair_id,
                    pair_lemma_id,
                    lexeme_id,
                    lexeme_form_id,
                    learning_item_id,
                ),
            )
        if row is None:
            raise ValueError("stable supply target does not match shared inventory")
        if int(row["learning_rank"]) != pair_rank:
            raise ValueError("stable supply target pair rank mismatch")
        if str(row["projection_signature"]) != projection_signature:
            raise ValueError("stable supply target projection signature mismatch")
        return SupplyTarget(
            pair_id=pair_id,
            pair_lemma_id=pair_lemma_id,
            lexeme_id=lexeme_id,
            lexeme_form_id=lexeme_form_id,
            learning_item_id=learning_item_id,
            lane=lane,
            pair_rank=pair_rank,
            content_policy_version=content_policy_version,
            catalog_content_signature=str(row["catalog_content_signature"]),
            projection_signature=projection_signature,
            ranking_policy_version=str(row["ranking_policy_version"]),
            lemma=str(row["lemma_display"]),
            target_form_fi=str(row["surface_fi"]),
            form_focus=str(row["slot_id"]),
            lemma_type=str(row["lemma_type"]),
            part_of_speech=str(row["pos"]),
            lexical_register=str(row["lexical_register"]),
            sense_gloss_ru=self._stored_required_text(
                row["sense_gloss_ru"],
                field="sense_gloss_ru",
            ),
            has_consonant_gradation=bool(row["has_consonant_gradation"]),
            consonant_gradation=self._stored_gradation_assessment(row["gradation_evidence_json"]),
            target_form_register=str(row["language_register"]),
            stage=str(row["stage"]),
            stage_rank=int(row["stage_rank"]),
            is_anchor=bool(row["is_anchor"]),
        )

    async def hydrate_supply_target_for_item(
        self,
        *,
        learning_item_id: int,
        lane: str,
        content_policy_version: str,
    ) -> SupplyTarget:
        """Resolve a repair/demand target from one stable learning-item ID."""
        db = await self._ensure_db()
        async with self._op_lock:
            return await self._hydrate_supply_target_for_item_unlocked(
                db,
                learning_item_id=learning_item_id,
                lane=lane,
                content_policy_version=content_policy_version,
            )

    async def hydrate_prepared_anchor_target(
        self,
        *,
        pair_lemma_id: int,
        content_policy_version: str,
    ) -> SupplyTarget | None:
        """Return the stable prepared anchor target for a reserved/published rank."""
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                """SELECT li.id AS learning_item_id
                   FROM pair_form_items AS pfi
                   JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
                   WHERE pfi.pair_lemma_id = ? AND pfi.is_anchor = 1""",
                (pair_lemma_id,),
            )
            if row is None:
                return None
            return await self._hydrate_supply_target_for_item_unlocked(
                db,
                learning_item_id=int(row["learning_item_id"]),
                lane="anchor",
                content_policy_version=content_policy_version,
            )

    async def list_inventory_admin_rows(self) -> list[dict[str, object]]:
        """Return identity, evidence, frontier, and version state for operators."""
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                """SELECT lp.id AS pair_id, lp.topic_id, lp.mode, lp.cefr_level,
                      pss.requested_lemma_high_watermark AS high_watermark,
                      pss.ready_anchor_frontier AS ready_frontier,
                      pss.active_user_count,
                      pl.id AS pair_lemma_id, pl.learning_rank, pl.state AS lemma_state,
                      lx.id AS lexeme_id, lx.lemma_display, lx.lemma_type,
                      lx.has_consonant_gradation,
                      lf.id AS lexeme_form_id, lf.slot_id, lf.surface_fi,
                      lf.catalog_content_signature,
                      pfi.id AS pair_form_item_id, pfi.stage, pfi.stage_rank,
                      pfi.priority_score, pfi.evidence_status,
                      pfi.evidence_confidence, pfi.evidence_fingerprint,
                      pfi.is_anchor, pfi.projection_signature,
                      pfi.ranking_policy_version,
                      li.id AS learning_item_id, li.availability_state,
                      cv.id AS card_version_id, cv.content_version,
                      cv.state AS card_version_state, cv.source_work_id,
                      cv.created_at AS version_created_at,
                      cv.activated_at, cv.quarantined_at
               FROM learning_pairs AS lp
               JOIN pair_supply_state AS pss ON pss.pair_id = lp.id
               LEFT JOIN pair_lemmas AS pl ON pl.pair_id = lp.id
               LEFT JOIN lexemes AS lx ON lx.id = pl.lexeme_id
               LEFT JOIN pair_form_items AS pfi ON pfi.pair_lemma_id = pl.id
               LEFT JOIN lexeme_forms AS lf ON lf.id = pfi.lexeme_form_id
               LEFT JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
               LEFT JOIN card_versions AS cv ON cv.learning_item_id = li.id
                   ORDER BY lp.id, pl.learning_rank, pfi.stage_rank,
                            li.id, cv.content_version""",
            )
        return [dict(row) for row in rows]

    async def quarantine_active_card(self, learning_item_id: int) -> bool:
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cursor = await db.execute(
                    """
                    UPDATE card_versions
                    SET state = 'quarantined', quarantined_at = datetime('now')
                    WHERE learning_item_id = ? AND state = 'active'
                    """,
                    (learning_item_id,),
                )
                changed = (cursor.rowcount or 0) > 0
                if changed:
                    await db.execute(
                        """
                        UPDATE learning_items
                        SET availability_state = 'quarantined', updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (learning_item_id,),
                    )
                    pair_id = await self._pair_id_for_learning_item(db, learning_item_id)
                    await self._recompute_frontier_unlocked(db, pair_id)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return changed

    async def advance_requested_high_watermark(self, pair_id: int, requested_rank: int) -> int:
        if requested_rank < 0:
            raise ValueError("requested rank cannot be negative")
        db = await self._ensure_db()
        async with self._op_lock:
            try:
                await db.execute(
                    """
                    INSERT INTO pair_supply_state (pair_id, requested_lemma_high_watermark)
                    VALUES (?, ?)
                    ON CONFLICT(pair_id) DO UPDATE SET
                        requested_lemma_high_watermark = MAX(
                            pair_supply_state.requested_lemma_high_watermark,
                            excluded.requested_lemma_high_watermark
                        ),
                        updated_at = datetime('now')
                    """,
                    (pair_id, requested_rank),
                )
                row = await self._fetchone(
                    db,
                    "SELECT requested_lemma_high_watermark "
                    "FROM pair_supply_state WHERE pair_id = ?",
                    (pair_id,),
                )
                if row is None:
                    raise RuntimeError("high-watermark update did not produce state")
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return int(row["requested_lemma_high_watermark"])

    async def recompute_ready_anchor_frontier(self, pair_id: int) -> int:
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                frontier = await self._recompute_frontier_unlocked(db, pair_id)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return frontier

    async def get_pair_supply_state(self, pair_id: int) -> PairSupplyState:
        db = await self._ensure_db()
        async with self._op_lock:
            row = await self._fetchone(
                db,
                "SELECT * FROM pair_supply_state WHERE pair_id = ?",
                (pair_id,),
            )
        if row is None:
            raise ValueError("unknown pair supply state")
        return PairSupplyState(
            pair_id=int(row["pair_id"]),
            requested_lemma_high_watermark=int(row["requested_lemma_high_watermark"]),
            ready_anchor_frontier=int(row["ready_anchor_frontier"]),
            active_user_count=int(row["active_user_count"]),
            dispatcher_cursor=int(row["dispatcher_cursor"]),
            policy_version=str(row["policy_version"]),
        )

    async def replace_active_learning_pairs(self, user_counts: dict[int, int]) -> None:
        """Replace derived active-pair counts without touching inventory/work."""
        normalized = {
            int(pair_id): int(count) for pair_id, count in user_counts.items() if int(count) > 0
        }
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute("DELETE FROM active_learning_pairs")
                for pair_id, count in sorted(normalized.items()):
                    await db.execute(
                        """INSERT INTO active_learning_pairs (pair_id, user_count)
                           VALUES (?, ?)""",
                        (pair_id, count),
                    )
                await db.execute("UPDATE pair_supply_state SET active_user_count = 0")
                for pair_id, count in sorted(normalized.items()):
                    await db.execute(
                        """UPDATE pair_supply_state
                           SET active_user_count = ?, updated_at = datetime('now')
                           WHERE pair_id = ?""",
                        (count, pair_id),
                    )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def list_active_learning_pair_ids(self) -> tuple[int, ...]:
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                "SELECT pair_id FROM active_learning_pairs ORDER BY pair_id",
            )
        return tuple(int(row["pair_id"]) for row in rows)

    async def persist_korp_distribution(
        self,
        *,
        lexeme_id: int,
        distribution: CorpusSurfaceDistribution,
        fetched_at: datetime | None = None,
    ) -> KorpSnapshotRecord:
        """Persist one immutable raw corpus block and its complete observations."""
        observed = distribution.status == "observed"
        if observed != (distribution.sum_absolute is not None):
            raise ValueError("only observed Korp evidence may define totals")
        if observed != (distribution.sum_per_million is not None):
            raise ValueError("only observed Korp evidence may define relative totals")
        if not observed and distribution.observations:
            raise ValueError("unavailable/error Korp evidence cannot contain observations")
        self._validate_korp_distribution(distribution)
        query_fingerprint = self.korp_query_fingerprint(distribution)
        evidence_fingerprint = self.korp_evidence_fingerprint(distribution)
        info = distribution.corpus_info
        fetched = fetched_at or datetime.now(timezone.utc)
        if fetched.tzinfo is None or fetched.utcoffset() is None:
            raise ValueError("Korp fetched_at must be offset-aware")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute(
                    """
                    INSERT INTO korp_lexeme_snapshots (
                        lexeme_id, corpus_id, corpus_revision, corpus_size,
                        query_pos, query_fingerprint, method_version, status,
                        evidence_fingerprint, lemma_total, lemma_per_million,
                        error_code, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(
                        lexeme_id, corpus_id, query_fingerprint,
                        method_version, evidence_fingerprint
                    ) DO NOTHING
                    """,
                    (
                        lexeme_id,
                        distribution.corpus,
                        info.revision if info is not None else "",
                        info.size if info is not None else None,
                        distribution.query_pos,
                        query_fingerprint,
                        distribution.method,
                        distribution.status,
                        evidence_fingerprint,
                        distribution.sum_absolute,
                        distribution.sum_per_million,
                        distribution.error_code,
                        fetched.astimezone(timezone.utc).isoformat(),
                    ),
                )
                row = await self._fetchone(
                    db,
                    """
                    SELECT * FROM korp_lexeme_snapshots
                    WHERE lexeme_id = ? AND corpus_id = ?
                      AND query_fingerprint = ? AND method_version = ?
                      AND evidence_fingerprint = ?
                    """,
                    (
                        lexeme_id,
                        distribution.corpus,
                        query_fingerprint,
                        distribution.method,
                        evidence_fingerprint,
                    ),
                )
                if row is None:
                    raise RuntimeError("Korp snapshot UPSERT did not produce a row")
                snapshot_id = int(row["id"])
                if observed:
                    total = int(distribution.sum_absolute or 0)
                    for observation in distribution.observations:
                        normalized = self.normalize_finnish(observation.surface)
                        within_share = observation.absolute / total if total > 0 else 0.0
                        await db.execute(
                            """
                            INSERT INTO korp_surface_observations (
                                snapshot_id, surface_fi, normalized_surface,
                                absolute_count, per_million, within_lemma_share
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(snapshot_id, normalized_surface) DO NOTHING
                            """,
                            (
                                snapshot_id,
                                observation.surface,
                                normalized,
                                observation.absolute,
                                observation.per_million,
                                within_share,
                            ),
                        )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return self._row_to_korp_snapshot(
            row,
            evidence_fingerprint=evidence_fingerprint,
        )

    async def list_korp_snapshots(self, lexeme_id: int) -> list[KorpSnapshotRecord]:
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                """
                SELECT * FROM korp_lexeme_snapshots
                WHERE lexeme_id = ? ORDER BY id
                """,
                (lexeme_id,),
            )
        return [
            self._row_to_korp_snapshot(
                row,
                evidence_fingerprint=str(row["evidence_fingerprint"]),
            )
            for row in rows
        ]

    async def get_observed_korp_distribution(
        self,
        *,
        lexeme_id: int,
        corpus: str,
        corpus_info: CorpusInfo,
        method: str,
        query_pos: str,
        cqp_query: str,
    ) -> CorpusSurfaceDistribution | None:
        """Hydrate reusable observed evidence for an exact corpus revision."""
        from yki.korp.client import CorpusSurfaceDistribution, SurfaceCount

        if corpus_info.corpus != corpus:
            raise ValueError("Korp corpus metadata identity mismatch")
        if corpus_info.size is not None and corpus_info.size < 0:
            raise ValueError("Korp corpus size must be non-negative")
        query_fingerprint = self.korp_query_fingerprint_values(
            corpus=corpus,
            cqp_query=cqp_query,
            query_pos=query_pos,
            method=method,
        )
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN")
            try:
                row = await self._fetchone(
                    db,
                    """
                    SELECT * FROM korp_lexeme_snapshots
                    WHERE lexeme_id = ? AND corpus_id = ? AND corpus_revision = ?
                      AND corpus_size IS ?
                      AND method_version = ? AND query_pos = ?
                      AND query_fingerprint = ? AND status = 'observed'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (
                        lexeme_id,
                        corpus,
                        corpus_info.revision,
                        corpus_info.size,
                        method,
                        query_pos,
                        query_fingerprint,
                    ),
                )
                if row is None:
                    await db.commit()
                    return None
                observations = await self._fetchall(
                    db,
                    """
                    SELECT surface_fi, absolute_count, per_million
                    FROM korp_surface_observations
                    WHERE snapshot_id = ?
                    ORDER BY normalized_surface, surface_fi
                    """,
                    (int(row["id"]),),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return CorpusSurfaceDistribution(
            corpus=corpus,
            status="observed",
            method=method,
            cqp_query=cqp_query,
            query_pos=query_pos,
            corpus_info=corpus_info,
            sum_absolute=int(row["lemma_total"]),
            sum_per_million=float(row["lemma_per_million"]),
            observations=tuple(
                SurfaceCount(
                    surface=str(item["surface_fi"]),
                    absolute=int(item["absolute_count"]),
                    per_million=float(item["per_million"]),
                )
                for item in observations
            ),
        )

    async def persist_form_priorities(
        self,
        priorities: Sequence[RankedFormPriority],
    ) -> None:
        """Persist immutable projection-specific derived priority cache rows."""
        if not priorities:
            return
        for item in priorities:
            if item.lexeme_form_id <= 0 or item.stage_rank <= 0:
                raise ValueError("form priority IDs and ranks must be positive")
            if not all(
                value.strip()
                for value in (
                    item.projection_signature,
                    item.corpus_profile_version,
                    item.ranking_policy_version,
                    item.evidence_fingerprint,
                    item.evidence_status,
                )
            ):
                raise ValueError("form priority identity and evidence status are required")
            if not all(
                math.isfinite(value)
                for value in (item.weighted_share, item.confidence, item.priority_score)
            ):
                raise ValueError("form priority values must be finite")
            if item.weighted_share < 0 or not 0.0 <= item.confidence <= 1.0:
                raise ValueError("form priority share/confidence is out of range")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                for item in priorities:
                    await db.execute(
                        """
                        INSERT INTO lemma_form_priorities (
                            lexeme_form_id, projection_signature,
                            corpus_profile_version, ranking_policy_version,
                            evidence_fingerprint, evidence_status, weighted_share,
                            confidence, priority_score, effective_rank
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(
                            lexeme_form_id, projection_signature,
                            corpus_profile_version, ranking_policy_version,
                            evidence_fingerprint
                        ) DO NOTHING
                        """,
                        (
                            item.lexeme_form_id,
                            item.projection_signature,
                            item.corpus_profile_version,
                            item.ranking_policy_version,
                            item.evidence_fingerprint,
                            item.evidence_status,
                            item.weighted_share,
                            item.confidence,
                            item.priority_score,
                            item.stage_rank,
                        ),
                    )
                    row = await self._fetchone(
                        db,
                        """SELECT evidence_status, weighted_share, confidence,
                                  priority_score, effective_rank
                           FROM lemma_form_priorities
                           WHERE lexeme_form_id = ? AND projection_signature = ?
                             AND corpus_profile_version = ?
                             AND ranking_policy_version = ?
                             AND evidence_fingerprint = ?""",
                        (
                            item.lexeme_form_id,
                            item.projection_signature,
                            item.corpus_profile_version,
                            item.ranking_policy_version,
                            item.evidence_fingerprint,
                        ),
                    )
                    if row is None:
                        raise RuntimeError("form priority UPSERT did not produce a row")
                    stored = (
                        str(row["evidence_status"]),
                        float(row["weighted_share"]),
                        float(row["confidence"]),
                        float(row["priority_score"]),
                        int(row["effective_rank"]),
                    )
                    expected = (
                        item.evidence_status,
                        item.weighted_share,
                        item.confidence,
                        item.priority_score,
                        item.stage_rank,
                    )
                    if stored != expected:
                        raise ValueError(
                            "form priority identity was reused for different derived values"
                        )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    @classmethod
    def korp_query_fingerprint(cls, distribution: CorpusSurfaceDistribution) -> str:
        return cls.korp_query_fingerprint_values(
            corpus=distribution.corpus,
            cqp_query=distribution.cqp_query,
            query_pos=distribution.query_pos,
            method=distribution.method,
        )

    @classmethod
    def korp_query_fingerprint_values(
        cls,
        *,
        corpus: str,
        cqp_query: str,
        query_pos: str,
        method: str,
    ) -> str:
        payload = {
            "corpus": corpus,
            "cqp_query": cqp_query,
            "query_pos": query_pos,
            "method": method,
        }
        return hashlib.sha256(cls._canonical_json(payload).encode("utf-8")).hexdigest()

    @classmethod
    def korp_evidence_fingerprint(cls, distribution: CorpusSurfaceDistribution) -> str:
        info = distribution.corpus_info
        payload = {
            "corpus": distribution.corpus,
            "corpus_revision": info.revision if info is not None else "",
            "corpus_size": info.size if info is not None else None,
            "cqp_query": distribution.cqp_query,
            "error_code": distribution.error_code,
            "method": distribution.method,
            "observations": [
                {
                    "absolute": observation.absolute,
                    "normalized_surface": cls.normalize_finnish(observation.surface),
                    "per_million": observation.per_million,
                    "surface": observation.surface,
                }
                for observation in sorted(
                    distribution.observations,
                    key=lambda item: (cls.normalize_finnish(item.surface), item.surface),
                )
            ],
            "query_pos": distribution.query_pos,
            "status": distribution.status,
            "sum_absolute": distribution.sum_absolute,
            "sum_per_million": distribution.sum_per_million,
        }
        canonical = cls._canonical_json(payload).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    @classmethod
    def _validate_korp_distribution(cls, distribution: CorpusSurfaceDistribution) -> None:
        if not distribution.corpus.strip() or not distribution.method.strip():
            raise ValueError("Korp corpus and method must not be empty")
        info = distribution.corpus_info
        if info is not None:
            if info.corpus != distribution.corpus:
                raise ValueError("Korp corpus metadata identity mismatch")
            if info.size is not None and info.size < 0:
                raise ValueError("Korp corpus size must be non-negative")
        normalized = [
            cls.normalize_finnish(observation.surface) for observation in distribution.observations
        ]
        if any(not surface for surface in normalized):
            raise ValueError("Korp observations must use non-empty surfaces")
        if len(normalized) != len(set(normalized)):
            raise ValueError("Korp observations must use unique normalized surfaces")
        if any(
            observation.absolute < 0
            or not math.isfinite(observation.per_million)
            or observation.per_million < 0
            for observation in distribution.observations
        ):
            raise ValueError("Korp observation counts must be finite and non-negative")
        if distribution.sum_absolute is not None and distribution.sum_absolute < 0:
            raise ValueError("Korp absolute total must be non-negative")
        if distribution.sum_per_million is not None and (
            not math.isfinite(distribution.sum_per_million) or distribution.sum_per_million < 0
        ):
            raise ValueError("Korp relative total must be finite and non-negative")
        if distribution.sum_absolute is not None and any(
            observation.absolute > distribution.sum_absolute
            for observation in distribution.observations
        ):
            raise ValueError("Korp surface count cannot exceed the lemma total")
        if (
            distribution.sum_absolute is not None
            and sum(observation.absolute for observation in distribution.observations)
            != distribution.sum_absolute
        ):
            raise ValueError("Korp surface counts must equal the lemma total")

    async def hydrate_items(self, learning_item_ids: Sequence[int]) -> dict[int, InventoryCard]:
        ids = tuple(dict.fromkeys(int(value) for value in learning_item_ids))
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                self._inventory_select()
                + f" WHERE li.id IN ({placeholders}) AND li.availability_state = 'ready'"
                + " ORDER BY li.id",
                ids,
            )
        return {int(row["learning_item_id"]): self._row_to_inventory_card(row) for row in rows}

    async def hydrate_card_versions(
        self,
        card_version_ids: Sequence[int],
    ) -> dict[int, InventoryCard]:
        """Hydrate exact usable versions pinned by unfinished user decisions."""
        ids = tuple(dict.fromkeys(int(value) for value in card_version_ids))
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                self._inventory_select(card_version_predicate="1 = 1")
                + f" WHERE cv.id IN ({placeholders})"
                + " AND cv.state IN ('active', 'superseded')"
                + " ORDER BY cv.id",
                ids,
            )
        return {int(row["card_version_id"]): self._row_to_inventory_card(row) for row in rows}

    async def hydrate_pairs(self, pair_ids: Sequence[int]) -> list[InventoryCard]:
        ids = tuple(dict.fromkeys(int(value) for value in pair_ids))
        if not ids:
            return []
        placeholders = ", ".join("?" for _ in ids)
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                self._inventory_select()
                + f" WHERE lp.id IN ({placeholders}) AND li.availability_state = 'ready'"
                + " ORDER BY lp.id, pl.learning_rank, pfi.stage, pfi.stage_rank",
                ids,
            )
        return [self._row_to_inventory_card(row) for row in rows]

    async def hydrate_schedulable_candidates(
        self,
        pair_ids: Sequence[int],
    ) -> tuple[SchedulableInventoryCandidate, ...]:
        """Load ready and missing-content shared candidates in one query."""
        ids = tuple(dict.fromkeys(int(value) for value in pair_ids))
        if not ids:
            return ()
        placeholders = ", ".join("?" for _ in ids)
        db = await self._ensure_db()
        async with self._op_lock:
            rows = await self._fetchall(
                db,
                f"""
            SELECT lp.id AS pair_id, lp.topic_id, lp.mode,
                   pl.id AS pair_lemma_id, pl.learning_rank,
                   l.id AS lexeme_id, l.lemma_display,
                   l.has_consonant_gradation,
                   pfi.lexeme_form_id, pfi.stage, pfi.stage_rank, pfi.is_anchor,
                   pfi.projection_signature, pfi.ranking_policy_version,
                   lf.slot_id, lf.surface_fi, lf.catalog_content_signature,
                   li.id AS learning_item_id, li.availability_state,
                   cv.id AS card_version_id, cv.content_version,
                   cv.phrase_fi, cv.phrase_ru,
                   cv.grammar_note_standard, cv.grammar_note_advanced,
                   cv.dialogue_fi, cv.dialogue_ru,
                   cv.exercise_type, cv.exercise_prompt, cv.correct_answer,
                   cv.hints_json
            FROM learning_pairs AS lp
            JOIN pair_lemmas AS pl
              ON pl.pair_id = lp.id AND pl.state = 'published'
            JOIN lexemes AS l ON l.id = pl.lexeme_id
            JOIN pair_form_items AS pfi ON pfi.pair_lemma_id = pl.id
            JOIN lexeme_forms AS lf ON lf.id = pfi.lexeme_form_id
            JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
            LEFT JOIN card_versions AS cv
              ON cv.learning_item_id = li.id AND cv.state = 'active'
            WHERE lp.id IN ({placeholders})
            ORDER BY lp.id, pl.learning_rank,
                     CASE pfi.stage
                         WHEN 'core' THEN 0 WHEN 'common' THEN 1
                         WHEN 'secondary' THEN 2 ELSE 3 END,
                     pfi.stage_rank, pfi.lexeme_form_id
            """,
                ids,
            )
        return tuple(self._row_to_schedulable_candidate(row) for row in rows)

    async def close(self) -> None:
        async with self._init_lock:
            if self._db is not None:
                worker = getattr(self._db, "_thread", None)
                await self._db.close()
                if worker is not None and worker.is_alive():
                    await asyncio.to_thread(worker.join, 1.0)
                self._db = None

    async def _recompute_frontier_unlocked(
        self,
        db: aiosqlite.Connection,
        pair_id: int,
    ) -> int:
        rows = await self._fetchall(
            db,
            """
            SELECT pl.learning_rank,
                   CASE WHEN pl.state = 'published'
                             AND li.availability_state = 'ready'
                             AND cv.id IS NOT NULL
                        THEN 1 ELSE 0 END AS usable
            FROM pair_lemmas AS pl
            LEFT JOIN pair_form_items AS pfi
              ON pfi.pair_lemma_id = pl.id AND pfi.is_anchor = 1
            LEFT JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
            LEFT JOIN card_versions AS cv
              ON cv.learning_item_id = li.id AND cv.state = 'active'
            WHERE pl.pair_id = ?
            ORDER BY pl.learning_rank
            """,
            (pair_id,),
        )
        frontier = 0
        for row in rows:
            rank = int(row["learning_rank"])
            if rank != frontier + 1 or not bool(row["usable"]):
                break
            frontier = rank
        await db.execute(
            """
            INSERT INTO pair_supply_state (pair_id, ready_anchor_frontier)
            VALUES (?, ?)
            ON CONFLICT(pair_id) DO UPDATE SET
                ready_anchor_frontier = excluded.ready_anchor_frontier,
                updated_at = datetime('now')
            """,
            (pair_id, frontier),
        )
        return frontier

    async def _hydrate_supply_target_for_item_unlocked(
        self,
        db: aiosqlite.Connection,
        *,
        learning_item_id: int,
        lane: str,
        content_policy_version: str,
    ) -> SupplyTarget:
        from yki.core.prefetch.models import SupplyTarget

        row = await self._fetchone(
            db,
            """SELECT lp.id AS pair_id, pl.id AS pair_lemma_id,
                      pl.lexeme_id, pfi.lexeme_form_id, li.id AS learning_item_id,
                      pl.learning_rank, lx.lemma_display, lx.lemma_type, lx.pos,
                      lx.lexical_register,
                      lx.has_consonant_gradation,
                      lx.gradation_evidence_json,
                      json_extract(pl.lemma_type_resolution_json, '$.sense_gloss_ru')
                          AS sense_gloss_ru,
                      lf.surface_fi, lf.slot_id, lf.language_register,
                      pfi.stage, pfi.stage_rank,
                      lf.catalog_content_signature,
                      pfi.projection_signature,
                      pfi.ranking_policy_version, pfi.is_anchor
               FROM learning_items AS li
               JOIN pair_form_items AS pfi ON pfi.id = li.pair_form_item_id
               JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
               JOIN learning_pairs AS lp ON lp.id = pl.pair_id
               JOIN lexemes AS lx ON lx.id = pl.lexeme_id
               JOIN lexeme_forms AS lf ON lf.id = pfi.lexeme_form_id
               WHERE li.id = ?""",
            (learning_item_id,),
        )
        if row is None:
            raise ValueError("unknown learning item")
        return SupplyTarget(
            pair_id=int(row["pair_id"]),
            pair_lemma_id=int(row["pair_lemma_id"]),
            lexeme_id=int(row["lexeme_id"]),
            lexeme_form_id=int(row["lexeme_form_id"]),
            learning_item_id=int(row["learning_item_id"]),
            lane=lane,
            pair_rank=int(row["learning_rank"]),
            content_policy_version=content_policy_version,
            catalog_content_signature=str(row["catalog_content_signature"]),
            projection_signature=str(row["projection_signature"]),
            ranking_policy_version=str(row["ranking_policy_version"]),
            lemma=str(row["lemma_display"]),
            target_form_fi=str(row["surface_fi"]),
            form_focus=str(row["slot_id"]),
            lemma_type=str(row["lemma_type"]),
            part_of_speech=str(row["pos"]),
            lexical_register=str(row["lexical_register"]),
            sense_gloss_ru=self._stored_required_text(
                row["sense_gloss_ru"],
                field="sense_gloss_ru",
            ),
            has_consonant_gradation=bool(row["has_consonant_gradation"]),
            consonant_gradation=self._stored_gradation_assessment(row["gradation_evidence_json"]),
            target_form_register=str(row["language_register"]),
            stage=str(row["stage"]),
            stage_rank=int(row["stage_rank"]),
            is_anchor=bool(row["is_anchor"]),
        )

    @staticmethod
    async def _pair_id_for_learning_item(db: aiosqlite.Connection, item_id: int) -> int:
        row = await SharedInventoryRepo._fetchone(
            db,
            """
            SELECT pl.pair_id
            FROM learning_items AS li
            JOIN pair_form_items AS pfi ON pfi.id = li.pair_form_item_id
            JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
            WHERE li.id = ?
            """,
            (item_id,),
        )
        if row is None:
            raise ValueError("unknown learning item")
        return int(row["pair_id"])

    @staticmethod
    async def _lexeme_ids_for_forms(
        db: aiosqlite.Connection,
        form_ids: tuple[int, ...],
    ) -> set[int]:
        placeholders = ", ".join("?" for _ in form_ids)
        rows = await SharedInventoryRepo._fetchall(
            db,
            f"SELECT id, lexeme_id FROM lexeme_forms WHERE id IN ({placeholders})",
            form_ids,
        )
        if len(rows) != len(set(form_ids)):
            raise ValueError("publication references an unknown lexeme form")
        return {int(row["lexeme_id"]) for row in rows}

    @staticmethod
    async def _assert_catalog_signature_for_forms(
        db: aiosqlite.Connection,
        *,
        form_ids: tuple[int, ...],
        catalog_content_signature: str,
    ) -> None:
        placeholders = ", ".join("?" for _ in form_ids)
        rows = await SharedInventoryRepo._fetchall(
            db,
            f"SELECT id, catalog_content_signature FROM lexeme_forms WHERE id IN ({placeholders})",
            form_ids,
        )
        if len(rows) != len(set(form_ids)):
            raise ValueError("publication references an unknown lexeme form")
        if any(str(row["catalog_content_signature"]) != catalog_content_signature for row in rows):
            raise ValueError("published forms do not match the catalog content signature")

    @staticmethod
    def _assert_same_publication(
        row: aiosqlite.Row,
        *,
        anchor_lexeme_form_id: int,
        catalog_content_signature: str,
        projection_signature: str,
        ranking_policy_version: str,
    ) -> None:
        expected = (
            anchor_lexeme_form_id,
            catalog_content_signature,
            projection_signature,
            ranking_policy_version,
        )
        actual = (
            int(row["anchor_lexeme_form_id"]),
            str(row["catalog_content_signature"]),
            str(row["projection_signature"]),
            str(row["ranking_policy_version"]),
        )
        if actual != expected:
            raise ValueError("published pair lemma identity is immutable")

    @staticmethod
    async def _assert_frozen_projection(
        db: aiosqlite.Connection,
        *,
        pair_lemma_id: int,
        forms: tuple[PairFormPublication, ...],
    ) -> None:
        rows = await SharedInventoryRepo._fetchall(
            db,
            """
            SELECT lexeme_form_id, stage, stage_rank, priority_score,
                   evidence_status, evidence_confidence, is_anchor,
                   projection_signature, ranking_policy_version,
                   evidence_fingerprint
            FROM pair_form_items
            WHERE pair_lemma_id = ?
            ORDER BY lexeme_form_id
            """,
            (pair_lemma_id,),
        )
        actual = [
            (
                int(row["lexeme_form_id"]),
                str(row["stage"]),
                int(row["stage_rank"]),
                float(row["priority_score"]),
                str(row["evidence_status"]),
                float(row["evidence_confidence"]),
                bool(row["is_anchor"]),
                str(row["projection_signature"]),
                str(row["ranking_policy_version"]),
                str(row["evidence_fingerprint"]),
            )
            for row in rows
        ]
        expected = sorted(
            (
                form.lexeme_form_id,
                form.stage,
                form.stage_rank,
                form.priority_score,
                form.evidence_status,
                form.evidence_confidence,
                form.is_anchor,
                form.projection_signature,
                form.ranking_policy_version,
                form.evidence_fingerprint,
            )
            for form in forms
        )
        if actual != expected:
            raise ValueError("published pair form projection is immutable")

    @classmethod
    async def _assert_initial_anchor_content(
        cls,
        db: aiosqlite.Connection,
        *,
        pair_lemma_id: int,
        content: InventoryCardContent,
        quality: dict[str, Any] | None,
        provenance: dict[str, Any] | None,
    ) -> None:
        row = await cls._fetchone(
            db,
            """SELECT cv.*
               FROM pair_form_items AS pfi
               JOIN learning_items AS li ON li.pair_form_item_id = pfi.id
               JOIN card_versions AS cv ON cv.learning_item_id = li.id
               WHERE pfi.pair_lemma_id = ? AND pfi.is_anchor = 1
                 AND cv.content_version = 1""",
            (pair_lemma_id,),
        )
        if row is None:
            raise ValueError("published anchor lacks its initial content version")
        cls._assert_same_card_version(
            row,
            content=content,
            quality=quality,
            provenance=provenance,
        )

    @classmethod
    def _assert_same_card_version(
        cls,
        row: aiosqlite.Row,
        *,
        content: InventoryCardContent,
        quality: dict[str, Any] | None,
        provenance: dict[str, Any] | None,
    ) -> None:
        actual = (
            str(row["phrase_fi"]),
            str(row["phrase_ru"]),
            str(row["grammar_note_standard"]),
            str(row["grammar_note_advanced"]),
            str(row["dialogue_fi"]),
            str(row["dialogue_ru"]),
            str(row["exercise_type"]),
            str(row["exercise_prompt"]),
            str(row["correct_answer"]),
            str(row["hints_json"]),
            str(row["quality_json"]),
            str(row["provenance_json"]),
        )
        expected = (
            content.phrase_fi,
            content.phrase_ru,
            content.grammar_note_standard,
            content.grammar_note_advanced,
            content.dialogue_fi,
            content.dialogue_ru,
            content.exercise_type,
            content.exercise_prompt,
            content.correct_answer,
            cls._canonical_json(list(content.hints)),
            cls._canonical_json(quality or {}),
            cls._canonical_json(provenance or {}),
        )
        if actual != expected:
            raise ValueError("card version identity was reused for different content")

    @staticmethod
    def _validate_form_publications(forms: tuple[PairFormPublication, ...]) -> None:
        if len({form.lexeme_form_id for form in forms}) != len(forms):
            raise ValueError("published form IDs must be unique")
        if len({(form.stage, form.stage_rank) for form in forms}) != len(forms):
            raise ValueError("published stage ranks must be unique within each stage")
        for form in forms:
            if form.lexeme_form_id <= 0 or form.stage_rank <= 0:
                raise ValueError("published form IDs and stage ranks must be positive")
            if not math.isfinite(form.priority_score):
                raise ValueError("published form priority must be finite")
            if form.priority_score < 0:
                raise ValueError("published form priority must be non-negative")
            if not math.isfinite(form.evidence_confidence) or not (
                0.0 <= form.evidence_confidence <= 1.0
            ):
                raise ValueError("published form confidence must be between zero and one")
            if not all(
                value.strip()
                for value in (
                    form.stage,
                    form.evidence_status,
                    form.projection_signature,
                    form.ranking_policy_version,
                    form.evidence_fingerprint,
                )
            ):
                raise ValueError("published form policy and evidence identity is required")

    @staticmethod
    def _validate_card_content(content: InventoryCardContent) -> None:
        if not isinstance(content, InventoryCardContent):
            raise ValueError("card content must use InventoryCardContent")
        required = (
            content.phrase_fi,
            content.phrase_ru,
            content.dialogue_fi,
            content.dialogue_ru,
            content.grammar_note_standard,
            content.grammar_note_advanced,
            content.exercise_prompt,
            content.correct_answer,
        )
        if any(not isinstance(value, str) or not value.strip() for value in required):
            raise ValueError("card content must contain every required learning phase field")
        if content.exercise_type not in {"fill_blank", "rewrite", "answer"}:
            raise ValueError("card content exercise type is invalid")
        if not isinstance(content.hints, tuple) or any(
            not isinstance(value, str) for value in content.hints
        ):
            raise ValueError("card hints must be a tuple of strings")

    @classmethod
    def _validate_metadata_json(
        cls,
        *,
        quality: dict[str, Any] | None,
        provenance: dict[str, Any] | None,
    ) -> None:
        if quality is not None and not isinstance(quality, dict):
            raise ValueError("card quality metadata must be an object")
        if provenance is not None and not isinstance(provenance, dict):
            raise ValueError("card provenance metadata must be an object")
        try:
            cls._canonical_json(quality or {})
            cls._canonical_json(provenance or {})
        except (TypeError, ValueError) as exc:
            raise ValueError("card metadata must be JSON-serializable") from exc

    @classmethod
    def _validate_stored_card_version(cls, row: aiosqlite.Row) -> None:
        try:
            hints = json.loads(str(row["hints_json"]))
            quality = json.loads(str(row["quality_json"]))
            provenance = json.loads(str(row["provenance_json"]))
        except (TypeError, ValueError) as exc:
            raise ValueError("stored candidate card metadata is not valid JSON") from exc
        if not isinstance(hints, list):
            raise ValueError("stored candidate card hints must be a JSON array")
        content = InventoryCardContent(
            phrase_fi=str(row["phrase_fi"]),
            phrase_ru=str(row["phrase_ru"]),
            grammar_note_standard=str(row["grammar_note_standard"]),
            grammar_note_advanced=str(row["grammar_note_advanced"]),
            dialogue_fi=str(row["dialogue_fi"]),
            dialogue_ru=str(row["dialogue_ru"]),
            exercise_type=str(row["exercise_type"]),
            exercise_prompt=str(row["exercise_prompt"]),
            correct_answer=str(row["correct_answer"]),
            hints=tuple(str(value) for value in hints),
        )
        cls._validate_card_content(content)
        cls._validate_metadata_json(quality=quality, provenance=provenance)

    @staticmethod
    def _inventory_select(*, card_version_predicate: str = "cv.state = 'active'") -> str:
        return f"""
            SELECT li.id AS learning_item_id,
                   cv.id AS card_version_id, cv.content_version,
                   lp.id AS pair_id, lp.topic_id, lp.mode,
                   pl.id AS pair_lemma_id, pl.learning_rank,
                   pfi.id AS pair_form_item_id, pfi.stage, pfi.stage_rank,
                   pfi.is_anchor, pfi.projection_signature,
                   pfi.ranking_policy_version,
                   l.id AS lexeme_id, l.lemma_display,
                   l.has_consonant_gradation,
                   lf.id AS lexeme_form_id, lf.slot_id, lf.surface_fi,
                   lf.catalog_content_signature,
                   cv.phrase_fi, cv.phrase_ru,
                   cv.grammar_note_standard, cv.grammar_note_advanced,
                   cv.dialogue_fi, cv.dialogue_ru, cv.exercise_type,
                   cv.exercise_prompt, cv.correct_answer, cv.hints_json
            FROM learning_items AS li
            JOIN pair_form_items AS pfi ON pfi.id = li.pair_form_item_id
            JOIN pair_lemmas AS pl ON pl.id = pfi.pair_lemma_id
            JOIN learning_pairs AS lp ON lp.id = pl.pair_id
            JOIN lexemes AS l ON l.id = pl.lexeme_id
            JOIN lexeme_forms AS lf ON lf.id = pfi.lexeme_form_id
            JOIN card_versions AS cv
              ON cv.learning_item_id = li.id AND {card_version_predicate}
        """

    @staticmethod
    async def _fetchone(
        db: aiosqlite.Connection,
        sql: str,
        params: Sequence[object] = (),
    ) -> aiosqlite.Row | None:
        async with db.execute(sql, tuple(params)) as cursor:
            return await cursor.fetchone()

    @staticmethod
    async def _fetchall(
        db: aiosqlite.Connection,
        sql: str,
        params: Sequence[object] = (),
    ) -> list[aiosqlite.Row]:
        async with db.execute(sql, tuple(params)) as cursor:
            return list(await cursor.fetchall())

    @staticmethod
    def normalize_finnish(value: str) -> str:
        return unicodedata.normalize("NFC", value).strip().casefold()

    @staticmethod
    def _clean_text(value: str, *, field: str) -> str:
        cleaned = unicodedata.normalize("NFC", value).strip()
        if not cleaned:
            raise ValueError(f"{field} is required")
        return cleaned

    @staticmethod
    def _canonical_lemma_type_resolution(value: str) -> tuple[str, LemmaTypeOutput]:
        from yki.llm.json_validation import validate_json_strict
        from yki.llm.schemas import LemmaTypeOutput

        resolved = validate_json_strict(LemmaTypeOutput, value)
        return (
            json.dumps(
                resolved.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            resolved,
        )

    @staticmethod
    def _lemma_type_resolution_identity(
        resolution: LemmaTypeOutput,
    ) -> tuple[object, ...]:
        return (
            resolution.lemma,
            resolution.lemma_type,
            resolution.part_of_speech.value,
            resolution.sense_key,
            resolution.is_proper_name,
            resolution.number_behavior.value,
            resolution.number_behavior_evidence,
            resolution.lexical_register.value,
        )

    @staticmethod
    def _stored_required_text(value: object, *, field: str) -> str:
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError(f"stored {field} must be trimmed and non-empty")
        return value

    @staticmethod
    def _stored_gradation_assessment(value: object):
        from yki.llm.json_validation import validate_json_strict
        from yki.llm.schemas import ConsonantGradationAssessment

        if not isinstance(value, str):
            raise ValueError("stored gradation evidence must be JSON text")
        return validate_json_strict(ConsonantGradationAssessment, value)

    @staticmethod
    def _canonical_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @classmethod
    def _canonical_json_object_text(cls, value: str, *, field: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a JSON object string")
        try:
            payload = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"{field} must encode a JSON object")
        return cls._canonical_json(payload)

    @staticmethod
    def _row_to_pair(row: aiosqlite.Row) -> LearningPairRecord:
        return LearningPairRecord(
            id=int(row["id"]),
            topic_id=str(row["topic_id"]),
            mode=Mode(str(row["mode"])),
            cefr_level=str(row["cefr_level"]),
        )

    @staticmethod
    def _row_to_anchor_rank(row: aiosqlite.Row) -> PairAnchorRankRecord:
        return PairAnchorRankRecord(
            pair_lemma_id=(
                int(row["pair_lemma_id"]) if row["pair_lemma_id"] is not None else None
            ),
            pair_id=int(row["pair_id"]),
            learning_rank=int(row["learning_rank"]),
            lexeme_id=int(row["lexeme_id"]) if row["lexeme_id"] is not None else None,
            state=str(row["state"]),
            anchor_ready=bool(row["anchor_ready"]),
            reservation_attempts=int(row["reservation_attempts"]),
            failure_count=int(row["failure_count"]),
            last_failure_code=str(row["last_failure_code"]),
            not_before=row["not_before"],
        )

    @staticmethod
    def _row_to_lexeme(row: aiosqlite.Row) -> LexemeRecord:
        gradation_evidence = json.loads(str(row["gradation_evidence_json"]))
        if not isinstance(gradation_evidence, dict):
            raise ValueError("stored gradation evidence must be an object")
        return LexemeRecord(
            id=int(row["id"]),
            lemma_display=str(row["lemma_display"]),
            lemma_normalized=str(row["lemma_normalized"]),
            pos=str(row["pos"]),
            lexical_register=str(row["lexical_register"]),
            lemma_type=str(row["lemma_type"]),
            sense_key=str(row["sense_key"]),
            paradigm_key=str(row["paradigm_key"]),
            korp_pos=str(row["korp_pos"]),
            is_proper_name=bool(row["is_proper_name"]),
            number_behavior=str(row["number_behavior"]),
            number_behavior_evidence=str(row["number_behavior_evidence"]),
            gradation_status=str(row["gradation_status"]),
            gradation_evidence=gradation_evidence,
            gradation_source=str(row["gradation_source"]),
            has_consonant_gradation=bool(row["has_consonant_gradation"]),
        )

    @staticmethod
    def _row_to_lexeme_form(row: aiosqlite.Row) -> LexemeFormRecord:
        morph = json.loads(str(row["morph_json"]))
        components = json.loads(str(row["components_json"]))
        variant_evidence = json.loads(str(row["variant_evidence_json"]))
        if not isinstance(morph, dict):
            raise ValueError("stored form morphology must be an object")
        if not isinstance(components, list) or not all(
            isinstance(component, dict) for component in components
        ):
            raise ValueError("stored form components must be an array of objects")
        if not isinstance(variant_evidence, dict):
            raise ValueError("stored variant evidence must be an object")
        return LexemeFormRecord(
            id=int(row["id"]),
            lexeme_id=int(row["lexeme_id"]),
            slot_id=str(row["slot_id"]),
            surface_fi=str(row["surface_fi"]),
            normalized_surface=str(row["normalized_surface"]),
            morph={str(key): str(value) for key, value in morph.items()},
            surface_shape=str(row["surface_shape"]),
            variant_key=str(row["variant_key"]),
            language_register=str(row["language_register"]),
            components=tuple(
                {str(key): str(value) for key, value in component.items()}
                for component in components
            ),
            variant_evidence=variant_evidence,
            min_cefr=str(row["min_cefr"]),
            catalog_content_signature=str(row["catalog_content_signature"]),
        )

    @staticmethod
    def _row_to_pair_lemma(row: aiosqlite.Row) -> PairLemmaRecord:
        anchor = row["anchor_lexeme_form_id"]
        return PairLemmaRecord(
            id=int(row["id"]),
            pair_id=int(row["pair_id"]),
            learning_rank=int(row["learning_rank"]),
            lexeme_id=int(row["lexeme_id"]),
            state=str(row["state"]),
            anchor_lexeme_form_id=int(anchor) if anchor is not None else None,
            catalog_content_signature=str(row["catalog_content_signature"]),
            projection_signature=str(row["projection_signature"]),
            ranking_policy_version=str(row["ranking_policy_version"]),
            lemma_type_resolution_json=str(row["lemma_type_resolution_json"]),
        )

    @staticmethod
    def _row_to_inventory_card(row: aiosqlite.Row) -> InventoryCard:
        hints = json.loads(str(row["hints_json"]))
        return InventoryCard(
            learning_item_id=int(row["learning_item_id"]),
            card_version_id=int(row["card_version_id"]),
            content_version=int(row["content_version"]),
            pair_id=int(row["pair_id"]),
            pair_lemma_id=int(row["pair_lemma_id"]),
            pair_form_item_id=int(row["pair_form_item_id"]),
            lexeme_id=int(row["lexeme_id"]),
            lexeme_form_id=int(row["lexeme_form_id"]),
            topic_id=str(row["topic_id"]),
            mode=Mode(str(row["mode"])),
            learning_rank=int(row["learning_rank"]),
            lemma=str(row["lemma_display"]),
            slot_id=str(row["slot_id"]),
            target_form_fi=str(row["surface_fi"]),
            stage=str(row["stage"]),
            stage_rank=int(row["stage_rank"]),
            is_anchor=bool(row["is_anchor"]),
            catalog_content_signature=str(row["catalog_content_signature"]),
            projection_signature=str(row["projection_signature"]),
            ranking_policy_version=str(row["ranking_policy_version"]),
            has_consonant_gradation=bool(row["has_consonant_gradation"]),
            content=InventoryCardContent(
                phrase_fi=str(row["phrase_fi"]),
                phrase_ru=str(row["phrase_ru"]),
                grammar_note_standard=str(row["grammar_note_standard"]),
                grammar_note_advanced=str(row["grammar_note_advanced"]),
                dialogue_fi=str(row["dialogue_fi"]),
                dialogue_ru=str(row["dialogue_ru"]),
                exercise_type=str(row["exercise_type"]),
                exercise_prompt=str(row["exercise_prompt"]),
                correct_answer=str(row["correct_answer"]),
                hints=tuple(str(value) for value in hints),
            ),
        )

    @staticmethod
    def _row_to_schedulable_candidate(
        row: aiosqlite.Row,
    ) -> SchedulableInventoryCandidate:
        card_version_id = (
            int(row["card_version_id"]) if row["card_version_id"] is not None else None
        )
        content = None
        if card_version_id is not None:
            content = InventoryCardContent(
                phrase_fi=str(row["phrase_fi"]),
                phrase_ru=str(row["phrase_ru"]),
                grammar_note_standard=str(row["grammar_note_standard"]),
                grammar_note_advanced=str(row["grammar_note_advanced"]),
                dialogue_fi=str(row["dialogue_fi"]),
                dialogue_ru=str(row["dialogue_ru"]),
                exercise_type=str(row["exercise_type"]),
                exercise_prompt=str(row["exercise_prompt"]),
                correct_answer=str(row["correct_answer"]),
                hints=tuple(str(value) for value in json.loads(str(row["hints_json"]))),
            )
        return SchedulableInventoryCandidate(
            pair_id=int(row["pair_id"]),
            pair_lemma_id=int(row["pair_lemma_id"]),
            learning_item_id=int(row["learning_item_id"]),
            lexeme_id=int(row["lexeme_id"]),
            lexeme_form_id=int(row["lexeme_form_id"]),
            card_version_id=card_version_id,
            content_version=(
                int(row["content_version"]) if row["content_version"] is not None else None
            ),
            topic_id=str(row["topic_id"]),
            mode=Mode(str(row["mode"])),
            learning_rank=int(row["learning_rank"]),
            lemma=str(row["lemma_display"]),
            slot_id=str(row["slot_id"]),
            target_form_fi=str(row["surface_fi"]),
            stage=str(row["stage"]),
            stage_rank=int(row["stage_rank"]),
            is_anchor=bool(row["is_anchor"]),
            catalog_content_signature=str(row["catalog_content_signature"]),
            projection_signature=str(row["projection_signature"]),
            ranking_policy_version=str(row["ranking_policy_version"]),
            has_consonant_gradation=bool(row["has_consonant_gradation"]),
            availability_state=str(row["availability_state"]),
            content=content,
        )

    @staticmethod
    def _row_to_korp_snapshot(
        row: aiosqlite.Row,
        *,
        evidence_fingerprint: str,
    ) -> KorpSnapshotRecord:
        total = row["lemma_total"]
        relative = row["lemma_per_million"]
        return KorpSnapshotRecord(
            id=int(row["id"]),
            lexeme_id=int(row["lexeme_id"]),
            corpus_id=str(row["corpus_id"]),
            status=str(row["status"]),
            lemma_total=int(total) if total is not None else None,
            lemma_per_million=float(relative) if relative is not None else None,
            evidence_fingerprint=evidence_fingerprint,
        )


def is_shared_inventory_integrity_error(exc: BaseException) -> bool:
    """Identify SQLite constraint failures at repository boundaries."""
    return isinstance(exc, sqlite3.IntegrityError)
