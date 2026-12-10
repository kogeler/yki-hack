"""Shared service database for cross-user operational data."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import cast

import aiosqlite

from yki.db.service_migrations import apply_service_migrations
from yki.db.sqlite_lock import SQLiteOperationLock
from yki.db.types import (
    REPAIR_DEMAND_SOURCE_PREFIX,
    FormSupplyDemandRecord,
    FormSupplyDemandSourceRecord,
    FormSupplyDemandSpec,
    SupplyCardWorkAcquireResult,
    SupplyCardWorkRecord,
    SupplyDispatchStateRecord,
    SupplyPairLaneStateRecord,
    SupplyPrerequisiteWorkAcquireResult,
    SupplyPrerequisiteWorkRecord,
    SupplyRunRecord,
)
from yki.llm.thread_scope import (
    LLMThreadAttemptRecord,
    LLMThreadScope,
    LLMThreadScopeKind,
)
from yki.prefetch_state import (
    SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL,
    SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL,
    SUPPLY_CARD_ACTIVE_STATUSES_SQL,
    SUPPLY_CARD_TERMINAL_STATUSES_SQL,
    WORK_LEASE_TTL_SEC,
    SupplyPrerequisiteWorkState,
    SupplyCardWorkStatus,
    ensure_allowed_prerequisite_transition,
    ensure_allowed_card_transition,
)

LOGGER = logging.getLogger(__name__)

ACTIVE_RUN_STATUSES = frozenset({"queued", "running", "waiting_children", "finalizing"})
RUN_STATUSES = frozenset((*ACTIVE_RUN_STATUSES, "completed", "failed"))
RECOVERABLE_RUN_STATUSES = frozenset({"running", "waiting_children", "finalizing"})
RECOVERABLE_JOB_STATUSES = frozenset(
    {"submitting", "submitted", "polling", "succeeded", "finalizing"}
)
TERMINAL_JOB_STATUSES = frozenset(
    {"completed", "failed", "submit_failed", "checkpoint_completed", "checkpoint_failed"}
)
LEASE_DURATION_SEC = 300
SUPPLY_CARD_CUSTOM_ID_PREFIX = "scw:"


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_timestamp(value: str, *, field_name: str = "timestamp") -> datetime:
    """Parse a persisted timestamp, treating legacy naive values as UTC."""
    raw = value.strip()
    if not raw:
        raise ValueError(f"{field_name} must not be empty")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timestamp_is_live(expires_at: str | None, *, now: str) -> bool:
    if expires_at is None:
        return False
    try:
        return _parse_timestamp(expires_at) >= _parse_timestamp(now)
    except ValueError:
        # A malformed persisted lease must never fence valid work forever.
        return False


def build_supply_card_custom_id(card_work_id: int, attempt_no: int) -> str:
    """Build an opaque provider echo key from durable numeric identity."""
    if card_work_id <= 0 or attempt_no <= 0:
        raise ValueError("card_work_id and attempt_no must be positive")
    return f"{SUPPLY_CARD_CUSTOM_ID_PREFIX}{card_work_id}:{attempt_no}"


def parse_supply_card_custom_id(custom_id: str) -> tuple[int, int] | None:
    raw = custom_id.strip()
    if not raw.startswith(SUPPLY_CARD_CUSTOM_ID_PREFIX):
        return None
    parts = raw.split(":")
    if len(parts) != 3:
        return None
    try:
        card_work_id, attempt_no = int(parts[1]), int(parts[2])
    except ValueError:
        return None
    if card_work_id <= 0 or attempt_no <= 0:
        return None
    return card_work_id, attempt_no


def build_supply_request_fingerprint(
    *,
    pair_id: int,
    pair_lemma_id: int,
    lexeme_id: int,
    lexeme_form_id: int,
    learning_item_id: int,
    content_policy_version: str,
    projection_signature: str,
    attempt_no: int,
) -> str:
    """Hash only stable IDs, signed policy versions, and the attempt number."""
    payload = {
        "attempt_no": attempt_no,
        "content_policy_version": content_policy_version,
        "learning_item_id": learning_item_id,
        "lexeme_form_id": lexeme_form_id,
        "lexeme_id": lexeme_id,
        "pair_id": pair_id,
        "pair_lemma_id": pair_lemma_id,
        "projection_signature": projection_signature,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class PrefetchBatchJobRow:
    id: int
    run_id: int
    stage_key: str
    vertex_job_name: str = ""
    input_gcs_uri: str = ""
    output_gcs_prefix: str = ""
    request_count: int = 0
    status: str = "submitting"
    usage_json: str = "{}"
    error_text: str = ""
    lease_owner: str = ""
    lease_expires_at: str | None = None
    last_polled_at: str | None = None
    created_at: str = ""
    updated_at: str = ""
    finished_at: str | None = None
    prerequisite_work_id: int | None = None
    card_work_id: int | None = None


@dataclass
class PrefetchStageCallRow:
    id: int
    run_id: int
    stage_key: str
    attempt_no: int = 1
    provider: str = ""
    requested_transport: str = ""
    actual_transport: str = ""
    schema_name: str = ""
    prompt_task_id: str = ""
    prompt_version: str = ""
    prompt_fingerprint: str = ""
    schema_hash: str = ""
    batch_job_id: int | None = None
    custom_id: str = ""
    request_keys_json: str = "[]"
    trace_id: str = ""
    checkpoint_json: str = ""
    status: str = ""
    error_text: str = ""
    created_at: str = ""
    updated_at: str = ""
    finished_at: str | None = None
    prerequisite_work_id: int | None = None
    card_work_id: int | None = None


class WorkAcquireDisposition(str, Enum):
    """Canonical dispositions describing how an active work item was acquired.

    Stable work acquisition separates a newly owned row, ready reuse, and
    live/abandoned foreign leases. Drivers claim abandoned rows before work.
    """

    CREATED_NEW = "created_new"
    REUSED_READY = "reused_ready"
    ALREADY_OWNED_ACTIVE = "already_owned_active"
    FOREIGN_ACTIVE = "foreign_active"
    ABANDONED_ACTIVE = "abandoned_active"
    CLAIMED_ABANDONED_ACTIVE = "claimed_abandoned_active"


FLOW_EVENT_KINDS = frozenset(
    {
        "state_transition",
        "recovery_resumed",
        "quality_structural_reject",
        "quality_llm_reject",
        "quality_accepted",
        "quality_accepted_after_retries",
        "quality_gate_exhausted",
        "token_limit_expanded",
        "client_transient_retry",
        "lemma_type_nondeterminism",
        "batch_job_timeout",
        "stage_call_error",
        "checkpoint_reused",
        "save_duplicate",
        "save_failed",
    }
)


@dataclass
class PrefetchFlowEventRow:
    id: int
    run_id: int
    scope_kind: str
    scope_id: int
    card_work_id: int | None = None
    batch_job_id: int | None = None
    stage_call_id: int | None = None
    stage_key: str = ""
    attempt_no: int | None = None
    generation_attempt: int | None = None
    event_kind: str = ""
    state_from: str = ""
    state_to: str = ""
    message: str = ""
    issues_json: str = "[]"
    trace_id: str = ""
    extra_json: str = "{}"
    created_at: str = ""


class ServiceRepo:
    """Repository over shared service SQLite storage."""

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
            db = await aiosqlite.connect(self._db_path, timeout=30.0)
            db.row_factory = aiosqlite.Row
            try:
                # Install the busy handler before negotiating WAL. Two service
                # processes may open a fresh database at the same time, and
                # journal-mode negotiation itself briefly takes an exclusive
                # lock.
                await db.execute("PRAGMA busy_timeout=30000")
                for attempt in range(5):
                    try:
                        await db.execute("PRAGMA journal_mode=WAL")
                        break
                    except sqlite3.OperationalError as exc:
                        if "locked" not in str(exc).lower() or attempt == 4:
                            raise
                        await asyncio.sleep(0.05 * (2**attempt))
                await apply_service_migrations(db)
            except BaseException:
                await db.close()
                raise
            self._db = db
            LOGGER.info("Service DB initialized path=%s", self._db_path)
        return self._db

    async def create_llm_provider_thread_attempt(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
        thread_scope: LLMThreadScope,
        task_id: str,
        task_role: str,
        prompt_fingerprint: str,
        model: str,
        thread_id: str,
    ) -> None:
        """Persist one fresh provider thread before its turn is submitted."""
        normalized_provider = provider.strip().lower()
        values = {
            "provider_attempt_id": provider_attempt_id.strip(),
            "task_id": task_id.strip(),
            "task_role": task_role.strip(),
            "prompt_fingerprint": prompt_fingerprint.strip(),
            "model": model.strip(),
            "thread_id": thread_id.strip(),
        }
        if not normalized_provider:
            raise ValueError("provider must not be empty")
        for field_name, value in values.items():
            if not value:
                raise ValueError(f"{field_name} must not be empty")
        fingerprint = values["prompt_fingerprint"]
        if len(fingerprint) != 64 or any(
            character not in "0123456789abcdef" for character in fingerprint
        ):
            raise ValueError(
                "prompt_fingerprint must be a lowercase 64-character SHA-256 hex digest"
            )
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute(
                """INSERT INTO llm_provider_thread_attempts (
                       provider_attempt_id, provider, scope_kind, user_id, topic_id,
                       cefr_level, mode, task_id, task_role, prompt_fingerprint,
                       model, thread_id, lifecycle_state
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'started')""",
                (
                    values["provider_attempt_id"],
                    *self._llm_thread_scope_params(normalized_provider, thread_scope),
                    values["task_id"],
                    values["task_role"],
                    values["prompt_fingerprint"],
                    values["model"],
                    values["thread_id"],
                ),
            )
            await db.commit()

    async def finalize_llm_provider_thread_attempt(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
        lifecycle_state: str,
        outcome: str,
        cleanup_error: str = "",
    ) -> None:
        """Finalize one attempt and record whether SDK archival succeeded."""
        normalized_provider = provider.strip().lower()
        normalized_attempt_id = provider_attempt_id.strip()
        normalized_state = lifecycle_state.strip()
        normalized_outcome = outcome.strip()
        if not normalized_provider:
            raise ValueError("provider must not be empty")
        if not normalized_attempt_id:
            raise ValueError("provider_attempt_id must not be empty")
        if normalized_state not in {"completed", "failed"}:
            raise ValueError("lifecycle_state must be completed or failed")
        if not normalized_outcome:
            raise ValueError("outcome must not be empty")
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE llm_provider_thread_attempts
                   SET lifecycle_state = ?, outcome = ?, cleanup_error = ?,
                       archived_at = CASE WHEN ? = '' THEN datetime('now') ELSE NULL END,
                       updated_at = datetime('now')
                   WHERE provider = ? AND provider_attempt_id = ?
                     AND lifecycle_state = 'started'""",
                (
                    normalized_state,
                    normalized_outcome,
                    cleanup_error.strip(),
                    cleanup_error.strip(),
                    normalized_provider,
                    normalized_attempt_id,
                ),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                raise RuntimeError("provider thread attempt is missing or already terminal")
            await db.commit()

    async def list_llm_provider_thread_attempts(
        self,
        provider: str,
        *,
        user_id: int | None = None,
    ) -> list[LLMThreadAttemptRecord]:
        """List isolated attempt records, optionally for one learner."""
        normalized_provider = provider.strip().lower()
        if not normalized_provider:
            raise ValueError("provider must not be empty")
        if user_id is not None and user_id <= 0:
            raise ValueError("user_id must be positive")
        where = "provider = ?"
        params: tuple[object, ...] = (normalized_provider,)
        if user_id is not None:
            where += " AND scope_kind = 'learner_feedback' AND user_id = ?"
            params = (normalized_provider, user_id)
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                f"""SELECT * FROM llm_provider_thread_attempts
                    WHERE {where}
                    ORDER BY created_at, provider_attempt_id""",
                params,
            ) as cursor:
                rows = await cursor.fetchall()
        return [
            LLMThreadAttemptRecord(
                provider_attempt_id=str(row["provider_attempt_id"]),
                provider=str(row["provider"]),
                thread_scope=LLMThreadScope(
                    scope_kind=cast(LLMThreadScopeKind, str(row["scope_kind"])),
                    user_id=int(row["user_id"]),
                    topic_id=str(row["topic_id"]),
                    cefr_level=str(row["cefr_level"]),
                    mode=str(row["mode"]),
                ),
                task_id=str(row["task_id"]),
                task_role=str(row["task_role"]),
                prompt_fingerprint=str(row["prompt_fingerprint"]),
                model=str(row["model"]),
                thread_id=str(row["thread_id"]),
                lifecycle_state=str(row["lifecycle_state"]),
                outcome=str(row["outcome"]),
                cleanup_error=str(row["cleanup_error"]),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
                archived_at=str(row["archived_at"]) if row["archived_at"] else None,
            )
            for row in rows
        ]

    async def mark_llm_provider_thread_attempt_archived(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
    ) -> None:
        """Persist successful archival completed outside normal finalization."""
        normalized_provider = provider.strip().lower()
        normalized_attempt_id = provider_attempt_id.strip()
        if not normalized_provider:
            raise ValueError("provider must not be empty")
        if not normalized_attempt_id:
            raise ValueError("provider_attempt_id must not be empty")
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE llm_provider_thread_attempts
                   SET cleanup_error = '', archived_at = COALESCE(archived_at, datetime('now')),
                       updated_at = datetime('now')
                   WHERE provider = ? AND provider_attempt_id = ?""",
                (normalized_provider, normalized_attempt_id),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                raise RuntimeError("provider thread attempt is missing")
            await db.commit()

    async def delete_archived_llm_provider_feedback_attempts(
        self,
        provider: str,
        *,
        user_id: int,
    ) -> int:
        """Delete only feedback attempts with durable successful archive evidence."""
        normalized_provider = provider.strip().lower()
        if not normalized_provider:
            raise ValueError("provider must not be empty")
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """DELETE FROM llm_provider_thread_attempts
                   WHERE provider = ? AND scope_kind = 'learner_feedback' AND user_id = ?
                     AND archived_at IS NOT NULL""",
                (normalized_provider, user_id),
            )
            await db.commit()
        return cursor.rowcount

    @staticmethod
    def _llm_thread_scope_params(
        provider: str,
        thread_scope: LLMThreadScope,
    ) -> tuple[str, str, int, str, str, str]:
        return (
            provider,
            thread_scope.scope_kind,
            thread_scope.user_id,
            thread_scope.topic_id,
            thread_scope.cefr_level,
            thread_scope.mode,
        )

    # ---- canonical V10 supply demand and dispatch ----

    async def create_supply_run(
        self,
        *,
        run_kind: str,
        pair_id: int,
        lane: str,
        work_key: str = "",
        stage: str,
        status: str = "queued",
        context_json: str = "{}",
        lease_owner: str = "",
    ) -> int:
        """Create stable-ID orchestration state for one pair/lane run."""
        _validate_supply_run_fields(
            run_kind=run_kind,
            pair_id=pair_id,
            lane=lane,
            stage=stage,
            status=status,
            context_json=context_json,
            lease_owner=lease_owner,
        )
        db = await self._ensure_db()
        now = _utcnow()
        lease_expires = _lease_expires_at() if lease_owner else None
        async with self._op_lock:
            cursor = await db.execute(
                """INSERT INTO prefetch_runs (
                       run_kind, pair_id, lane, work_key, stage, status, context_json,
                       lease_owner, lease_expires_at, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_kind.strip(),
                    pair_id,
                    lane.strip(),
                    work_key.strip(),
                    stage.strip(),
                    status,
                    context_json,
                    lease_owner,
                    lease_expires,
                    now,
                    now,
                ),
            )
            await db.commit()
        return int(cursor.lastrowid)

    async def get_or_create_active_supply_run(
        self,
        *,
        run_kind: str,
        pair_id: int,
        lane: str,
        work_key: str = "",
        stage: str,
        status: str = "running",
        context_json: str = "{}",
        lease_owner: str = "",
    ) -> tuple[SupplyRunRecord, bool]:
        _validate_supply_run_fields(
            run_kind=run_kind,
            pair_id=pair_id,
            lane=lane,
            stage=stage,
            status=status,
            context_json=context_json,
            lease_owner=lease_owner,
        )
        if status.strip() not in ACTIVE_RUN_STATUSES:
            raise ValueError("get-or-create requires an active run status")
        db = await self._ensure_db()
        now = _utcnow()
        lease_expires = _lease_expires_at() if lease_owner else None
        normalized_run_kind = run_kind.strip()
        normalized_lane = lane.strip()
        normalized_work_key = work_key.strip()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    """SELECT * FROM prefetch_runs
                       WHERE run_kind = ? AND pair_id = ? AND lane = ?
                         AND work_key = ?
                         AND status IN ('queued', 'running', 'waiting_children', 'finalizing')
                       ORDER BY id DESC LIMIT 1""",
                    (normalized_run_kind, pair_id, normalized_lane, normalized_work_key),
                ) as cursor:
                    existing = await cursor.fetchone()
                if existing is not None:
                    await db.rollback()
                    return _row_to_supply_run(existing), False
                cursor = await db.execute(
                    """INSERT INTO prefetch_runs (
                           run_kind, pair_id, lane, work_key, stage, status, context_json,
                           lease_owner, lease_expires_at, created_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        normalized_run_kind,
                        pair_id,
                        normalized_lane,
                        normalized_work_key,
                        stage.strip(),
                        status.strip(),
                        context_json,
                        lease_owner,
                        lease_expires,
                        now,
                        now,
                    ),
                )
                run_id = int(cursor.lastrowid)
                async with db.execute(
                    "SELECT * FROM prefetch_runs WHERE id = ?", (run_id,)
                ) as result:
                    created = await result.fetchone()
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        assert created is not None
        return _row_to_supply_run(created), True

    async def get_supply_run(self, run_id: int) -> SupplyRunRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute("SELECT * FROM prefetch_runs WHERE id = ?", (run_id,)) as cursor:
                row = await cursor.fetchone()
        return _row_to_supply_run(row) if row else None

    async def list_supply_runs(self) -> list[SupplyRunRecord]:
        """Return every stable-ID supply run in creation order."""
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute("SELECT * FROM prefetch_runs ORDER BY id ASC") as cursor:
                rows = await cursor.fetchall()
        return [_row_to_supply_run(row) for row in rows]

    async def find_recoverable_supply_runs(self) -> list[SupplyRunRecord]:
        db = await self._ensure_db()
        statuses = sorted(RECOVERABLE_RUN_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        async with self._op_lock:
            async with db.execute(
                f"""SELECT * FROM prefetch_runs
                    WHERE status IN ({placeholders})
                      AND (lease_expires_at IS NULL
                           OR julianday(lease_expires_at) IS NULL
                           OR julianday(lease_expires_at) < julianday(?))
                    ORDER BY id""",
                (*statuses, _utcnow()),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_supply_run(row) for row in rows]

    async def update_supply_run(
        self,
        run_id: int,
        *,
        stage: str | None = None,
        status: str | None = None,
        context_json: str | None = None,
        error_text: str | None = None,
        expected_lease_owner: str | None = None,
    ) -> bool:
        normalized_status = status.strip() if status is not None else None
        if stage is not None and not stage.strip():
            raise ValueError("stage must not be empty")
        if normalized_status is not None and normalized_status not in RUN_STATUSES:
            raise ValueError("unsupported supply run status")
        if context_json is not None:
            _validate_json_object(context_json, field_name="context_json")
        if expected_lease_owner is not None and not expected_lease_owner.strip():
            raise ValueError("expected_lease_owner must not be empty")
        assignments = ["updated_at = ?"]
        values: list[object] = [_utcnow()]
        for column, value in (
            ("stage", stage.strip() if stage is not None else None),
            ("status", normalized_status),
            ("context_json", context_json),
            ("error_text", error_text),
        ):
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(value)
        if normalized_status is not None:
            assignments.append("finished_at = ?")
            values.append(_utcnow() if normalized_status in {"completed", "failed"} else None)
        where = ["id = ?", "status NOT IN ('completed', 'failed')"]
        values.append(run_id)
        if expected_lease_owner is not None:
            where.append("lease_owner = ?")
            values.append(expected_lease_owner)
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                f"UPDATE prefetch_runs SET {', '.join(assignments)} WHERE {' AND '.join(where)}",
                values,
            )
            await db.commit()
        return cursor.rowcount == 1

    async def upsert_form_supply_demand_source(
        self,
        *,
        pair_id: int,
        learning_item_id: int,
        requester_key: str,
        request_generation: str,
        source_key: str,
        urgency: int,
        lease_expires_at: str,
        availability_checked: bool = False,
        ready_card_version_id: int | None = None,
        now: str | None = None,
    ) -> FormSupplyDemandRecord:
        """Idempotently renew one opaque source and recompute aggregate demand."""
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        _parse_timestamp(lease_expires_at, field_name="lease_expires_at")
        _validate_demand_identity(
            pair_id=pair_id,
            learning_item_id=learning_item_id,
            requester_key=requester_key,
            request_generation=request_generation,
            source_key=source_key,
        )
        if ready_card_version_id is not None and ready_card_version_id <= 0:
            raise ValueError("ready_card_version_id must be positive")
        if ready_card_version_id is not None and not availability_checked:
            raise ValueError("ready card identity requires an availability check")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                demand_id = await self._upsert_demand_source_locked(
                    db,
                    pair_id=pair_id,
                    learning_item_id=learning_item_id,
                    requester_key=requester_key,
                    request_generation=request_generation,
                    source_key=source_key,
                    urgency=urgency,
                    lease_expires_at=lease_expires_at,
                    now=timestamp,
                )
                if availability_checked:
                    await db.execute(
                        """UPDATE form_supply_demands
                           SET satisfied_card_version_id = ?,
                               status = CASE
                                   WHEN ? IS NOT NULL THEN 'satisfied'
                                   WHEN status = 'blocked' THEN 'blocked'
                                   ELSE 'pending'
                               END,
                               not_before = CASE
                                   WHEN ? IS NOT NULL THEN NULL ELSE not_before END,
                               blocked_reason = CASE
                                   WHEN ? IS NOT NULL THEN '' ELSE blocked_reason END,
                               state_version = state_version + 1,
                               updated_at = ?
                           WHERE id = ?""",
                        (
                            ready_card_version_id,
                            ready_card_version_id,
                            ready_card_version_id,
                            ready_card_version_id,
                            timestamp,
                            demand_id,
                        ),
                    )
                await self._recompute_demand_locked(db, demand_id, timestamp)
                row = await self._get_demand_locked(db, demand_id)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        assert row is not None
        return _row_to_demand(row)

    async def reconcile_requester_demands(
        self,
        *,
        requester_key: str,
        request_generation: str,
        desired: tuple[FormSupplyDemandSpec, ...],
        lease_expires_at: str,
        reconciliation_id: str,
        immediate_withdraw_absent: bool = False,
        grace_source_prefixes: tuple[str, ...] = (),
        now: str | None = None,
    ) -> list[FormSupplyDemandRecord]:
        """Renew exact desired sources and withdraw absent sources atomically.

        This is the authoritative managed-user reconciliation boundary. Source
        age alone never reaches this withdrawal path. Restricted-access callers
        may withdraw ordinary absent sources immediately while retaining normal
        lease grace for explicitly exempt source families such as item repair.
        """
        if not requester_key.strip() or not request_generation.strip():
            raise ValueError("requester_key and request_generation must not be empty")
        if not reconciliation_id.strip():
            raise ValueError("reconciliation_id must not be empty")
        source_keys = [item.source_key for item in desired]
        if len(source_keys) != len(set(source_keys)):
            raise ValueError("desired source keys must be unique")
        if type(immediate_withdraw_absent) is not bool:
            raise ValueError("immediate absent-source withdrawal flag must be boolean")
        if any(not isinstance(prefix, str) or not prefix for prefix in grace_source_prefixes):
            raise ValueError("grace source prefixes must be non-empty strings")
        if len(grace_source_prefixes) != len(set(grace_source_prefixes)):
            raise ValueError("grace source prefixes must be unique")
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        _parse_timestamp(lease_expires_at, field_name="lease_expires_at")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                touched: set[int] = set()
                for spec in sorted(desired, key=lambda item: item.source_key):
                    _validate_demand_identity(
                        pair_id=spec.pair_id,
                        learning_item_id=spec.learning_item_id,
                        requester_key=requester_key,
                        request_generation=request_generation,
                        source_key=spec.source_key,
                    )
                    demand_id = await self._upsert_demand_source_locked(
                        db,
                        pair_id=spec.pair_id,
                        learning_item_id=spec.learning_item_id,
                        requester_key=requester_key,
                        request_generation=request_generation,
                        source_key=spec.source_key,
                        urgency=spec.urgency,
                        lease_expires_at=lease_expires_at,
                        now=timestamp,
                    )
                    touched.add(demand_id)
                    if spec.ready_card_version_id is not None and not spec.availability_checked:
                        raise ValueError("ready card identity requires an availability check")
                    if spec.availability_checked:
                        await self._apply_demand_availability_locked(
                            db,
                            demand_id=demand_id,
                            ready_card_version_id=spec.ready_card_version_id,
                            now=timestamp,
                        )

                placeholders = ",".join("?" for _ in source_keys)
                exclusion = f"AND source_key NOT IN ({placeholders})" if source_keys else ""
                async with db.execute(
                    f"""SELECT id, demand_id, source_key, lease_expires_at
                        FROM form_supply_demand_sources
                        WHERE requester_key = ? AND active = 1 {exclusion}""",
                    (requester_key, *source_keys),
                ) as cursor:
                    absent_rows = await cursor.fetchall()
                for source in absent_rows:
                    touched.add(int(source["demand_id"]))
                    keep_grace = not immediate_withdraw_absent or any(
                        str(source["source_key"]).startswith(prefix)
                        for prefix in grace_source_prefixes
                    )
                    if keep_grace:
                        await db.execute(
                            """UPDATE form_supply_demand_sources
                               SET absent_reconciliation_id = ?,
                                   withdrawal_eligible_at = lease_expires_at,
                                   updated_at = ?
                               WHERE id = ?""",
                            (
                                reconciliation_id,
                                timestamp,
                                source["id"],
                            ),
                        )
                    else:
                        await db.execute(
                            """UPDATE form_supply_demand_sources
                               SET active = 0, absent_reconciliation_id = ?,
                                   withdrawal_eligible_at = ?, withdrawn_at = ?,
                                   updated_at = ?
                               WHERE id = ?""",
                            (
                                reconciliation_id,
                                timestamp,
                                timestamp,
                                timestamp,
                                source["id"],
                            ),
                        )
                for demand_id in sorted(touched):
                    await self._recompute_demand_locked(db, demand_id, timestamp)
                rows = []
                for demand_id in sorted(touched):
                    row = await self._get_demand_locked(db, demand_id)
                    if row is not None:
                        rows.append(row)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return [_row_to_demand(row) for row in rows]

    async def expire_reconciled_absent_demand_sources(self, *, now: str | None = None) -> int:
        """Expire only sources first proven absent by managed-user reconciliation."""
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    """SELECT id, demand_id FROM form_supply_demand_sources
                       WHERE active = 1
                         AND absent_reconciliation_id IS NOT NULL
                         AND withdrawal_eligible_at IS NOT NULL
                         AND julianday(withdrawal_eligible_at) <= julianday(?)
                       ORDER BY id""",
                    (timestamp,),
                ) as cursor:
                    rows = await cursor.fetchall()
                touched = {int(row["demand_id"]) for row in rows}
                if rows:
                    ids = [int(row["id"]) for row in rows]
                    placeholders = ",".join("?" for _ in ids)
                    await db.execute(
                        f"""UPDATE form_supply_demand_sources
                            SET active = 0, withdrawn_at = ?, updated_at = ?
                            WHERE id IN ({placeholders})""",
                        (timestamp, timestamp, *ids),
                    )
                for demand_id in sorted(touched):
                    await self._recompute_demand_locked(db, demand_id, timestamp)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return len(rows)

    async def withdraw_form_supply_demand_source(
        self,
        source_key: str,
        *,
        reconciliation_id: str,
        now: str | None = None,
    ) -> bool:
        """Withdraw exactly one source without affecting other requesters."""
        if not source_key.strip() or not reconciliation_id.strip():
            raise ValueError("source_key and reconciliation_id must not be empty")
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    """SELECT demand_id, active FROM form_supply_demand_sources
                       WHERE source_key = ?""",
                    (source_key,),
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None or not bool(row["active"]):
                    await db.rollback()
                    return False
                await db.execute(
                    """UPDATE form_supply_demand_sources
                       SET active = 0, absent_reconciliation_id = ?,
                           withdrawal_eligible_at = ?, withdrawn_at = ?, updated_at = ?
                       WHERE source_key = ?""",
                    (reconciliation_id, timestamp, timestamp, timestamp, source_key),
                )
                await self._recompute_demand_locked(db, int(row["demand_id"]), timestamp)
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def withdraw_requester_sources(
        self,
        *,
        requester_key: str,
        reconciliation_id: str,
        now: str | None = None,
    ) -> int:
        """Immediately withdraw every active source owned by one requester."""
        if not requester_key.strip() or not reconciliation_id.strip():
            raise ValueError("requester_key and reconciliation_id must not be empty")
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    """SELECT id, demand_id
                       FROM form_supply_demand_sources
                       WHERE requester_key = ? AND active = 1
                       ORDER BY id""",
                    (requester_key,),
                ) as cursor:
                    rows = await cursor.fetchall()
                if rows:
                    ids = [int(row["id"]) for row in rows]
                    placeholders = ",".join("?" for _ in ids)
                    await db.execute(
                        f"""UPDATE form_supply_demand_sources
                            SET active = 0, absent_reconciliation_id = ?,
                                withdrawal_eligible_at = ?, withdrawn_at = ?, updated_at = ?
                            WHERE id IN ({placeholders})""",
                        (
                            reconciliation_id,
                            timestamp,
                            timestamp,
                            timestamp,
                            *ids,
                        ),
                    )
                for demand_id in sorted({int(row["demand_id"]) for row in rows}):
                    await self._recompute_demand_locked(db, demand_id, timestamp)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return len(rows)

    async def withdraw_requester_pair_sources(
        self,
        *,
        requester_key: str,
        pair_id: int,
        reconciliation_id: str,
        now: str | None = None,
    ) -> int:
        """Withdraw one requester's sources for a deactivated pair only."""
        if not requester_key.strip() or pair_id <= 0:
            raise ValueError("requester_key and pair_id are required")
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    """SELECT s.id, s.demand_id
                       FROM form_supply_demand_sources AS s
                       JOIN form_supply_demands AS d ON d.id = s.demand_id
                       WHERE s.requester_key = ? AND d.pair_id = ? AND s.active = 1""",
                    (requester_key, pair_id),
                ) as cursor:
                    rows = await cursor.fetchall()
                for row in rows:
                    await db.execute(
                        """UPDATE form_supply_demand_sources
                           SET active = 0, absent_reconciliation_id = ?,
                               withdrawal_eligible_at = ?, withdrawn_at = ?, updated_at = ?
                           WHERE id = ?""",
                        (
                            reconciliation_id,
                            timestamp,
                            timestamp,
                            timestamp,
                            row["id"],
                        ),
                    )
                for demand_id in sorted({int(row["demand_id"]) for row in rows}):
                    await self._recompute_demand_locked(db, demand_id, timestamp)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return len(rows)

    async def mark_form_supply_demand_satisfied(
        self,
        *,
        pair_id: int,
        learning_item_id: int,
        card_version_id: int,
        now: str | None = None,
    ) -> bool:
        if card_version_id <= 0:
            raise ValueError("card_version_id must be positive")
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE form_supply_demands
                   SET status = 'satisfied', satisfied_card_version_id = ?,
                       not_before = NULL, blocked_reason = '',
                       state_version = state_version + 1, updated_at = ?
                   WHERE pair_id = ? AND learning_item_id = ? AND desired = 1""",
                (card_version_id, now or _utcnow(), pair_id, learning_item_id),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def block_form_supply_demand(
        self,
        *,
        demand_id: int,
        expected_version: int,
        reason: str,
        not_before: str,
        now: str | None = None,
    ) -> bool:
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        _parse_timestamp(not_before, field_name="not_before")
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE form_supply_demands
                   SET status = 'blocked', blocked_reason = ?, not_before = ?,
                       state_version = state_version + 1, updated_at = ?
                   WHERE id = ? AND state_version = ? AND desired = 1""",
                (reason, not_before, timestamp, demand_id, expected_version),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def get_form_supply_demand(
        self, pair_id: int, learning_item_id: int
    ) -> FormSupplyDemandRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT d.*,
                          EXISTS (
                              SELECT 1 FROM form_supply_demand_sources AS s
                              WHERE s.demand_id = d.id
                                AND s.active = 1
                                AND s.source_key LIKE ?
                          ) AS repair_requested
                   FROM form_supply_demands AS d
                   WHERE d.pair_id = ? AND d.learning_item_id = ?""",
                (f"{REPAIR_DEMAND_SOURCE_PREFIX}%", pair_id, learning_item_id),
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_demand(row) if row else None

    async def list_form_supply_demand_sources(
        self, demand_id: int
    ) -> list[FormSupplyDemandSourceRecord]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT * FROM form_supply_demand_sources
                   WHERE demand_id = ? ORDER BY source_key""",
                (demand_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_demand_source(row) for row in rows]

    async def list_active_demand_requester_keys(self) -> tuple[str, ...]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT DISTINCT requester_key
                   FROM form_supply_demand_sources
                   WHERE active = 1 ORDER BY requester_key"""
            ) as cursor:
                rows = await cursor.fetchall()
        return tuple(str(row["requester_key"]) for row in rows)

    async def list_dispatchable_form_demands(
        self, *, now: str | None = None
    ) -> tuple[FormSupplyDemandRecord, ...]:
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT d.*,
                          EXISTS (
                              SELECT 1 FROM form_supply_demand_sources AS s
                              WHERE s.demand_id = d.id
                                AND s.active = 1
                                AND s.source_key LIKE ?
                          ) AS repair_requested
                   FROM form_supply_demands AS d
                   WHERE d.desired = 1
                     AND d.status IN ('pending', 'blocked')
                     AND (d.not_before IS NULL
                          OR julianday(d.not_before) <= julianday(?))
                   ORDER BY d.urgency DESC, d.first_requested_at, d.id""",
                (f"{REPAIR_DEMAND_SOURCE_PREFIX}%", timestamp),
            ) as cursor:
                rows = await cursor.fetchall()
        return tuple(_row_to_demand(row) for row in rows)

    async def get_supply_dispatch_state(self) -> SupplyDispatchStateRecord:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM supply_dispatch_state WHERE singleton_id = 1"
            ) as cursor:
                row = await cursor.fetchone()
        assert row is not None
        return _row_to_dispatch_state(row)

    async def list_pair_lane_states(
        self, lane: str | None = None
    ) -> tuple[SupplyPairLaneStateRecord, ...]:
        db = await self._ensure_db()
        query = "SELECT * FROM supply_pair_lane_state"
        params: tuple[object, ...] = ()
        if lane is not None:
            query += " WHERE lane = ?"
            params = (lane,)
        query += " ORDER BY pair_id, lane"
        async with self._op_lock:
            async with db.execute(query, params) as cursor:
                rows = await cursor.fetchall()
        return tuple(_row_to_pair_lane_state(row) for row in rows)

    async def advance_supply_dispatch(
        self, *, expected_version: int, now: str | None = None
    ) -> SupplyDispatchStateRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE supply_dispatch_state
                   SET cycle_sequence = cycle_sequence + 1,
                       lane_cursor = (lane_cursor + 1) % 6,
                       state_version = state_version + 1,
                       updated_at = ?
                   WHERE singleton_id = 1 AND state_version = ?""",
                (now or _utcnow(), expected_version),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                return None
            async with db.execute(
                "SELECT * FROM supply_dispatch_state WHERE singleton_id = 1"
            ) as result:
                row = await result.fetchone()
            await db.commit()
        assert row is not None
        return _row_to_dispatch_state(row)

    async def commit_supply_dispatch(
        self,
        *,
        expected_version: int,
        served_pair_id: int | None,
        served_lane: str | None,
        now: str | None = None,
    ) -> SupplyDispatchStateRecord | None:
        """Atomically advance the lane cycle and optional pair fairness clock."""
        if (served_pair_id is None) != (served_lane is None):
            raise ValueError("served pair and lane must be supplied together")
        timestamp = now or _utcnow()
        db = await self._ensure_db()
        async with self._op_lock:
            try:
                await db.execute("BEGIN IMMEDIATE")
                cursor = await db.execute(
                    """UPDATE supply_dispatch_state
                       SET cycle_sequence = cycle_sequence + 1,
                           lane_cursor = (lane_cursor + 1) % 6,
                           state_version = state_version + 1,
                           updated_at = ?
                       WHERE singleton_id = 1 AND state_version = ?""",
                    (timestamp, expected_version),
                )
                if cursor.rowcount != 1:
                    await db.rollback()
                    return None
                async with db.execute(
                    "SELECT * FROM supply_dispatch_state WHERE singleton_id = 1"
                ) as result:
                    state = await result.fetchone()
                assert state is not None
                if served_pair_id is not None and served_lane is not None:
                    await db.execute(
                        """INSERT INTO supply_pair_lane_state (
                               pair_id, lane, service_count,
                               last_dispatch_sequence, state_version, updated_at
                           ) VALUES (?, ?, 1, ?, 1, ?)
                           ON CONFLICT(pair_id, lane) DO UPDATE SET
                               service_count = supply_pair_lane_state.service_count + 1,
                               last_dispatch_sequence = excluded.last_dispatch_sequence,
                               state_version = supply_pair_lane_state.state_version + 1,
                               updated_at = excluded.updated_at""",
                        (
                            served_pair_id,
                            served_lane,
                            int(state["cycle_sequence"]),
                            timestamp,
                        ),
                    )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return _row_to_dispatch_state(state)

    async def record_pair_lane_service(
        self,
        *,
        pair_id: int,
        lane: str,
        dispatch_sequence: int,
        expected_version: int | None = None,
        now: str | None = None,
    ) -> SupplyPairLaneStateRecord | None:
        if pair_id <= 0 or not lane.strip() or dispatch_sequence < 0:
            raise ValueError("invalid pair/lane service identity")
        db = await self._ensure_db()
        timestamp = now or _utcnow()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    """SELECT * FROM supply_pair_lane_state
                       WHERE pair_id = ? AND lane = ?""",
                    (pair_id, lane),
                ) as cursor:
                    existing = await cursor.fetchone()
                if existing is None:
                    if expected_version not in (None, 0):
                        await db.rollback()
                        return None
                    await db.execute(
                        """INSERT INTO supply_pair_lane_state (
                               pair_id, lane, service_count,
                               last_dispatch_sequence, state_version, updated_at
                           ) VALUES (?, ?, 1, ?, 1, ?)""",
                        (pair_id, lane, dispatch_sequence, timestamp),
                    )
                else:
                    current_version = int(existing["state_version"])
                    if expected_version is not None and current_version != expected_version:
                        await db.rollback()
                        return None
                    await db.execute(
                        """UPDATE supply_pair_lane_state
                           SET service_count = service_count + 1,
                               last_dispatch_sequence = ?,
                               state_version = state_version + 1,
                               updated_at = ?
                           WHERE pair_id = ? AND lane = ? AND state_version = ?""",
                        (dispatch_sequence, timestamp, pair_id, lane, current_version),
                    )
                async with db.execute(
                    """SELECT * FROM supply_pair_lane_state
                       WHERE pair_id = ? AND lane = ?""",
                    (pair_id, lane),
                ) as cursor:
                    row = await cursor.fetchone()
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        assert row is not None
        return _row_to_pair_lane_state(row)

    async def _upsert_demand_source_locked(
        self,
        db: aiosqlite.Connection,
        *,
        pair_id: int,
        learning_item_id: int,
        requester_key: str,
        request_generation: str,
        source_key: str,
        urgency: int,
        lease_expires_at: str,
        now: str,
    ) -> int:
        await db.execute(
            """INSERT INTO form_supply_demands (
                   pair_id, learning_item_id, desired, status, urgency,
                   first_requested_at, last_requested_at, updated_at
               ) VALUES (?, ?, 1, 'pending', ?, ?, ?, ?)
               ON CONFLICT(pair_id, learning_item_id) DO UPDATE SET
                   desired = 1,
                   last_requested_at = excluded.last_requested_at,
                   updated_at = excluded.updated_at,
                   state_version = form_supply_demands.state_version + 1""",
            (pair_id, learning_item_id, urgency, now, now, now),
        )
        async with db.execute(
            """SELECT id FROM form_supply_demands
               WHERE pair_id = ? AND learning_item_id = ?""",
            (pair_id, learning_item_id),
        ) as cursor:
            demand_row = await cursor.fetchone()
        assert demand_row is not None
        demand_id = int(demand_row["id"])
        async with db.execute(
            """SELECT demand_id, requester_key, request_generation
               FROM form_supply_demand_sources WHERE source_key = ?""",
            (source_key,),
        ) as cursor:
            existing = await cursor.fetchone()
        if existing is not None and (
            int(existing["demand_id"]) != demand_id
            or str(existing["requester_key"]) != requester_key
            or str(existing["request_generation"]) != request_generation
        ):
            raise ValueError("source_key is already bound to another demand identity")
        await db.execute(
            """INSERT INTO form_supply_demand_sources (
                   demand_id, requester_key, request_generation, source_key,
                   urgency, active, lease_expires_at, last_reconciled_at,
                   created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
               ON CONFLICT(source_key) DO UPDATE SET
                   urgency = excluded.urgency,
                   active = 1,
                   lease_expires_at = excluded.lease_expires_at,
                   last_reconciled_at = excluded.last_reconciled_at,
                   absent_reconciliation_id = NULL,
                   withdrawal_eligible_at = NULL,
                   withdrawn_at = NULL,
                   updated_at = excluded.updated_at""",
            (
                demand_id,
                requester_key,
                request_generation,
                source_key,
                urgency,
                lease_expires_at,
                now,
                now,
                now,
            ),
        )
        return demand_id

    async def _recompute_demand_locked(
        self, db: aiosqlite.Connection, demand_id: int, now: str
    ) -> None:
        async with db.execute(
            """SELECT COUNT(*) AS source_count, MAX(urgency) AS max_urgency
               FROM form_supply_demand_sources
               WHERE demand_id = ? AND active = 1""",
            (demand_id,),
        ) as cursor:
            aggregate = await cursor.fetchone()
        desired = int(aggregate["source_count"] or 0) > 0
        urgency = int(aggregate["max_urgency"] or 0)
        if desired:
            await db.execute(
                """UPDATE form_supply_demands
                   SET desired = 1, urgency = ?,
                       status = CASE
                           WHEN satisfied_card_version_id IS NOT NULL THEN 'satisfied'
                           WHEN status = 'blocked' THEN 'blocked'
                           ELSE 'pending'
                       END,
                       state_version = state_version + 1,
                       updated_at = ?
                   WHERE id = ?""",
                (urgency, now, demand_id),
            )
        else:
            await db.execute(
                """UPDATE form_supply_demands
                   SET desired = 0, status = 'withdrawn', urgency = 0,
                       not_before = NULL, blocked_reason = '',
                       satisfied_card_version_id = NULL,
                       state_version = state_version + 1, updated_at = ?
                   WHERE id = ?""",
                (now, demand_id),
            )

    @staticmethod
    async def _apply_demand_availability_locked(
        db: aiosqlite.Connection,
        *,
        demand_id: int,
        ready_card_version_id: int | None,
        now: str,
    ) -> None:
        await db.execute(
            """UPDATE form_supply_demands
               SET satisfied_card_version_id = ?,
                   status = CASE
                       WHEN ? IS NOT NULL THEN 'satisfied'
                       WHEN status = 'blocked' THEN 'blocked'
                       ELSE 'pending'
                   END,
                   not_before = CASE
                       WHEN ? IS NOT NULL THEN NULL ELSE not_before END,
                   blocked_reason = CASE
                       WHEN ? IS NOT NULL THEN '' ELSE blocked_reason END,
                   state_version = state_version + 1,
                   updated_at = ?
               WHERE id = ?""",
            (
                ready_card_version_id,
                ready_card_version_id,
                ready_card_version_id,
                ready_card_version_id,
                now,
                demand_id,
            ),
        )

    async def _get_demand_locked(
        self, db: aiosqlite.Connection, demand_id: int
    ) -> aiosqlite.Row | None:
        async with db.execute(
            """SELECT d.*,
                      EXISTS (
                          SELECT 1 FROM form_supply_demand_sources AS s
                          WHERE s.demand_id = d.id
                            AND s.active = 1
                            AND s.source_key LIKE ?
                      ) AS repair_requested
               FROM form_supply_demands AS d
               WHERE d.id = ?""",
            (f"{REPAIR_DEMAND_SOURCE_PREFIX}%", demand_id),
        ) as cursor:
            return await cursor.fetchone()

    # ---- canonical V10 stable prerequisite/card work ----

    async def acquire_supply_prerequisite_work(
        self,
        *,
        owner_run_id: int | None,
        resource_kind: str,
        lexeme_id: int,
        lexeme_form_id: int | None,
        catalog_content_signature: str,
        projection_signature: str,
        policy_version: str,
        lease_owner: str = "",
    ) -> SupplyPrerequisiteWorkAcquireResult:
        _validate_prerequisite_identity(
            resource_kind=resource_kind,
            lexeme_id=lexeme_id,
            lexeme_form_id=lexeme_form_id,
            catalog_content_signature=catalog_content_signature,
            projection_signature=projection_signature,
            policy_version=policy_version,
        )
        db = await self._ensure_db()
        now = _utcnow()
        lease_expires = _work_lease_expires_at() if lease_owner else None
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await self._find_prerequisite_by_identity_locked(
                    db,
                    resource_kind=resource_kind,
                    lexeme_id=lexeme_id,
                    lexeme_form_id=lexeme_form_id,
                    catalog_content_signature=catalog_content_signature,
                    projection_signature=projection_signature,
                    policy_version=policy_version,
                )
                if row is not None:
                    await db.rollback()
                    state = str(row["state"])
                    disposition = (
                        WorkAcquireDisposition.REUSED_READY.value
                        if state == SupplyPrerequisiteWorkState.READY.value
                        else _classify_work_acquire_disposition(
                            existing_owner=str(row["lease_owner"]),
                            existing_expires_at=row["lease_expires_at"],
                            requested_owner=lease_owner,
                            same_owner_disposition=(
                                WorkAcquireDisposition.ALREADY_OWNED_ACTIVE.value
                            ),
                        )
                    )
                    return SupplyPrerequisiteWorkAcquireResult(
                        row=_row_to_supply_prerequisite(row),
                        disposition=disposition,
                    )
                cursor = await db.execute(
                    """INSERT INTO supply_prerequisite_work (
                           owner_run_id, resource_kind, lexeme_id, lexeme_form_id,
                           catalog_content_signature, projection_signature,
                           policy_version, state, lease_owner, lease_expires_at,
                           created_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)""",
                    (
                        owner_run_id,
                        resource_kind,
                        lexeme_id,
                        lexeme_form_id,
                        catalog_content_signature,
                        projection_signature,
                        policy_version,
                        lease_owner,
                        lease_expires,
                        now,
                        now,
                    ),
                )
                work_id = int(cursor.lastrowid)
                async with db.execute(
                    "SELECT * FROM supply_prerequisite_work WHERE id = ?", (work_id,)
                ) as result:
                    created = await result.fetchone()
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        assert created is not None
        return SupplyPrerequisiteWorkAcquireResult(
            row=_row_to_supply_prerequisite(created),
            disposition=WorkAcquireDisposition.CREATED_NEW.value,
        )

    async def get_supply_prerequisite_work(
        self, work_id: int
    ) -> SupplyPrerequisiteWorkRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM supply_prerequisite_work WHERE id = ?", (work_id,)
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_supply_prerequisite(row) if row else None

    async def find_recoverable_supply_prerequisite_work(
        self, now: str | None = None
    ) -> list[SupplyPrerequisiteWorkRecord]:
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        states = sorted(SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL)
        placeholders = ",".join("?" for _ in states)
        async with self._op_lock:
            async with db.execute(
                f"""SELECT * FROM supply_prerequisite_work
                    WHERE state IN ({placeholders})
                      AND (lease_expires_at IS NULL
                           OR julianday(lease_expires_at) IS NULL
                           OR julianday(lease_expires_at) < julianday(?))
                    ORDER BY id""",
                (*states, timestamp),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_supply_prerequisite(row) for row in rows]

    async def list_supply_prerequisite_work_for_run(
        self, owner_run_id: int
    ) -> tuple[SupplyPrerequisiteWorkRecord, ...]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT * FROM supply_prerequisite_work
                   WHERE owner_run_id = ? ORDER BY id""",
                (owner_run_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return tuple(_row_to_supply_prerequisite(row) for row in rows)

    async def claim_supply_prerequisite_transition(
        self,
        work_id: int,
        *,
        expected_state: str,
        expected_version: int,
        new_state: str,
        lease_owner: str = "",
        checkpoint_json: str | None = None,
        error_text: str | None = None,
    ) -> bool:
        ensure_allowed_prerequisite_transition(expected_state, new_state)
        terminal = new_state in SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL
        assignments = [
            "state = ?",
            "state_version = state_version + 1",
            "updated_at = ?",
            "finished_at = ?",
            "lease_owner = ?",
            "lease_expires_at = ?",
        ]
        now = _utcnow()
        values: list[object] = [
            new_state,
            now,
            now if terminal else None,
            "" if terminal else lease_owner,
            None if terminal or not lease_owner else _work_lease_expires_at(),
        ]
        if checkpoint_json is not None:
            assignments.append("checkpoint_json = ?")
            values.append(checkpoint_json)
        if error_text is not None:
            assignments.append("error_text = ?")
            values.append(error_text)
        values.extend((work_id, expected_state, expected_version, lease_owner, lease_owner))
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                f"""UPDATE supply_prerequisite_work SET {", ".join(assignments)}
                    WHERE id = ? AND state = ? AND state_version = ?
                      AND (? = '' OR lease_owner = ?)""",
                values,
            )
            await db.commit()
        return cursor.rowcount == 1

    async def heartbeat_supply_prerequisite_lease(self, work_id: int, lease_owner: str) -> bool:
        if not lease_owner.strip():
            raise ValueError("lease_owner must not be empty")
        db = await self._ensure_db()
        states = sorted(SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL)
        placeholders = ",".join("?" for _ in states)
        async with self._op_lock:
            cursor = await db.execute(
                f"""UPDATE supply_prerequisite_work
                    SET lease_expires_at = ?, updated_at = ?
                    WHERE id = ? AND lease_owner = ?
                      AND state IN ({placeholders})""",
                (_work_lease_expires_at(), _utcnow(), work_id, lease_owner, *states),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def claim_supply_prerequisite_lease(
        self,
        work_id: int,
        *,
        expected_version: int,
        lease_owner: str,
        now: str | None = None,
    ) -> bool:
        if not lease_owner.strip():
            raise ValueError("lease_owner must not be empty")
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        states = sorted(SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL)
        placeholders = ",".join("?" for _ in states)
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                f"""UPDATE supply_prerequisite_work
                    SET lease_owner = ?, lease_expires_at = ?,
                        state_version = state_version + 1, updated_at = ?
                    WHERE id = ? AND state_version = ?
                      AND state IN ({placeholders})
                      AND (lease_owner = '' OR lease_owner = ?
                           OR lease_expires_at IS NULL
                           OR julianday(lease_expires_at) IS NULL
                           OR julianday(lease_expires_at) < julianday(?))""",
                (
                    lease_owner,
                    _work_lease_expires_at(),
                    timestamp,
                    work_id,
                    expected_version,
                    *states,
                    lease_owner,
                    timestamp,
                ),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def complete_supply_prerequisite_ready(
        self,
        work_id: int,
        *,
        expected_version: int,
        checkpoint_json: str,
    ) -> bool:
        db = await self._ensure_db()
        now = _utcnow()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    "SELECT state, checkpoint_json FROM supply_prerequisite_work WHERE id = ?",
                    (work_id,),
                ) as cursor:
                    current = await cursor.fetchone()
                if current is None:
                    await db.rollback()
                    return False
                state = str(current["state"])
                if state in SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL:
                    await db.rollback()
                    if state != SupplyPrerequisiteWorkState.READY.value:
                        return False
                    if str(current["checkpoint_json"]) != checkpoint_json:
                        raise ValueError(
                            "ready prerequisite identity was reused for another checkpoint"
                        )
                    return True
                ensure_allowed_prerequisite_transition(
                    state, SupplyPrerequisiteWorkState.READY.value
                )
                cursor = await db.execute(
                    """UPDATE supply_prerequisite_work
                       SET state = 'ready', state_version = state_version + 1,
                           checkpoint_json = ?, lease_owner = '', lease_expires_at = NULL,
                           updated_at = ?, finished_at = ?
                       WHERE id = ? AND state_version = ?""",
                    (checkpoint_json, now, now, work_id, expected_version),
                )
                await db.commit()
                return cursor.rowcount == 1
            except BaseException:
                await db.rollback()
                raise

    async def fail_supply_prerequisite_work(self, work_id: int, *, error_text: str) -> bool:
        db = await self._ensure_db()
        now = _utcnow()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    "SELECT state FROM supply_prerequisite_work WHERE id = ?",
                    (work_id,),
                ) as cursor:
                    current = await cursor.fetchone()
                if current is None:
                    await db.rollback()
                    return False
                state = str(current["state"])
                if state in SUPPLY_PREREQUISITE_TERMINAL_STATES_SQL:
                    await db.rollback()
                    return True
                ensure_allowed_prerequisite_transition(
                    state, SupplyPrerequisiteWorkState.FAILED.value
                )
                await db.execute(
                    """UPDATE supply_prerequisite_work
                       SET state = 'failed', state_version = state_version + 1,
                           error_text = ?, lease_owner = '', lease_expires_at = NULL,
                           updated_at = ?, finished_at = ?
                       WHERE id = ?""",
                    (error_text, now, now, work_id),
                )
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def acquire_supply_card_work(
        self,
        *,
        owner_run_id: int | None,
        pair_id: int,
        pair_lemma_id: int,
        lexeme_id: int,
        lexeme_form_id: int,
        learning_item_id: int,
        lane: str,
        pair_rank: int,
        content_policy_version: str,
        projection_signature: str,
        attempt_no: int = 1,
        lease_owner: str = "",
        ready_card_version_id: int | None = None,
    ) -> SupplyCardWorkAcquireResult:
        _validate_card_work_identity(
            pair_id=pair_id,
            pair_lemma_id=pair_lemma_id,
            lexeme_id=lexeme_id,
            lexeme_form_id=lexeme_form_id,
            learning_item_id=learning_item_id,
            lane=lane,
            pair_rank=pair_rank,
            content_policy_version=content_policy_version,
            projection_signature=projection_signature,
            attempt_no=attempt_no,
        )
        if ready_card_version_id is not None:
            await self.mark_form_supply_demand_satisfied(
                pair_id=pair_id,
                learning_item_id=learning_item_id,
                card_version_id=ready_card_version_id,
            )
            return SupplyCardWorkAcquireResult(
                row=None,
                disposition=WorkAcquireDisposition.REUSED_READY.value,
                ready_card_version_id=ready_card_version_id,
            )

        db = await self._ensure_db()
        now = _utcnow()
        lease_expires = _work_lease_expires_at() if lease_owner else None
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                row = await self._find_active_card_work_locked(
                    db,
                    pair_id=pair_id,
                    learning_item_id=learning_item_id,
                    content_policy_version=content_policy_version,
                )
                if row is not None:
                    self._assert_active_card_work_identity(
                        row,
                        pair_lemma_id=pair_lemma_id,
                        lexeme_id=lexeme_id,
                        lexeme_form_id=lexeme_form_id,
                        pair_rank=pair_rank,
                        projection_signature=projection_signature,
                    )
                    await db.rollback()
                    return SupplyCardWorkAcquireResult(
                        row=_row_to_supply_card_work(row),
                        disposition=_classify_work_acquire_disposition(
                            existing_owner=str(row["lease_owner"]),
                            existing_expires_at=row["lease_expires_at"],
                            requested_owner=lease_owner,
                            same_owner_disposition=(
                                WorkAcquireDisposition.ALREADY_OWNED_ACTIVE.value
                            ),
                        ),
                    )
                cursor = await db.execute(
                    """INSERT INTO supply_card_work (
                           owner_run_id, pair_id, pair_lemma_id, lexeme_id,
                           lexeme_form_id, learning_item_id, lane, pair_rank,
                           content_policy_version, projection_signature, attempt_no,
                           status, lease_owner, lease_expires_at, created_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?)""",
                    (
                        owner_run_id,
                        pair_id,
                        pair_lemma_id,
                        lexeme_id,
                        lexeme_form_id,
                        learning_item_id,
                        lane,
                        pair_rank,
                        content_policy_version,
                        projection_signature,
                        attempt_no,
                        lease_owner,
                        lease_expires,
                        now,
                        now,
                    ),
                )
                work_id = int(cursor.lastrowid)
                custom_id = build_supply_card_custom_id(work_id, attempt_no)
                fingerprint = build_supply_request_fingerprint(
                    pair_id=pair_id,
                    pair_lemma_id=pair_lemma_id,
                    lexeme_id=lexeme_id,
                    lexeme_form_id=lexeme_form_id,
                    learning_item_id=learning_item_id,
                    content_policy_version=content_policy_version,
                    projection_signature=projection_signature,
                    attempt_no=attempt_no,
                )
                await db.execute(
                    """UPDATE supply_card_work
                       SET custom_id = ?, request_fingerprint = ? WHERE id = ?""",
                    (custom_id, fingerprint, work_id),
                )
                async with db.execute(
                    "SELECT * FROM supply_card_work WHERE id = ?", (work_id,)
                ) as result:
                    created = await result.fetchone()
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        assert created is not None
        return SupplyCardWorkAcquireResult(
            row=_row_to_supply_card_work(created),
            disposition=WorkAcquireDisposition.CREATED_NEW.value,
        )

    async def get_supply_card_work(self, work_id: int) -> SupplyCardWorkRecord | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM supply_card_work WHERE id = ?", (work_id,)
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_supply_card_work(row) if row else None

    async def find_recoverable_supply_card_work(
        self, now: str | None = None
    ) -> list[SupplyCardWorkRecord]:
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        db = await self._ensure_db()
        statuses = sorted(SUPPLY_CARD_ACTIVE_STATUSES_SQL)
        placeholders = ",".join("?" for _ in statuses)
        async with self._op_lock:
            async with db.execute(
                f"""SELECT * FROM supply_card_work
                    WHERE status IN ({placeholders})
                      AND (lease_expires_at IS NULL
                           OR julianday(lease_expires_at) IS NULL
                           OR julianday(lease_expires_at) < julianday(?))
                    ORDER BY id""",
                (*statuses, timestamp),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_supply_card_work(row) for row in rows]

    async def list_supply_card_work_for_run(
        self, owner_run_id: int
    ) -> tuple[SupplyCardWorkRecord, ...]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM supply_card_work WHERE owner_run_id = ? ORDER BY id",
                (owner_run_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return tuple(_row_to_supply_card_work(row) for row in rows)

    async def claim_supply_card_work_transition(
        self,
        work_id: int,
        *,
        expected_status: str,
        expected_version: int,
        new_status: str,
        lease_owner: str = "",
        quality_issues_json: str | None = None,
        error_text: str | None = None,
    ) -> bool:
        ensure_allowed_card_transition(expected_status, new_status)
        terminal = new_status in SUPPLY_CARD_TERMINAL_STATUSES_SQL
        assignments = [
            "status = ?",
            "state_version = state_version + 1",
            "updated_at = ?",
            "finished_at = ?",
            "lease_owner = ?",
            "lease_expires_at = ?",
        ]
        now = _utcnow()
        values: list[object] = [
            new_status,
            now,
            now if terminal else None,
            "" if terminal else lease_owner,
            None if terminal or not lease_owner else _work_lease_expires_at(),
        ]
        if quality_issues_json is not None:
            assignments.append("quality_issues_json = ?")
            values.append(quality_issues_json)
        if error_text is not None:
            assignments.append("error_text = ?")
            values.append(error_text)
        values.extend((work_id, expected_status, expected_version, lease_owner, lease_owner))
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                f"""UPDATE supply_card_work SET {", ".join(assignments)}
                    WHERE id = ? AND status = ? AND state_version = ?
                      AND (? = '' OR lease_owner = ?)""",
                values,
            )
            await db.commit()
        return cursor.rowcount == 1

    async def complete_supply_card_work_saved(
        self,
        work_id: int,
        *,
        expected_version: int,
        saved_card_version_id: int,
    ) -> bool:
        if saved_card_version_id <= 0:
            raise ValueError("saved_card_version_id must be positive")
        db = await self._ensure_db()
        now = _utcnow()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    "SELECT status, saved_card_version_id FROM supply_card_work WHERE id = ?",
                    (work_id,),
                ) as cursor:
                    current = await cursor.fetchone()
                if current is None:
                    await db.rollback()
                    return False
                if str(current["status"]) in SUPPLY_CARD_TERMINAL_STATUSES_SQL:
                    await db.rollback()
                    if str(current["status"]) != SupplyCardWorkStatus.SAVED.value:
                        return False
                    if int(current["saved_card_version_id"]) != saved_card_version_id:
                        raise ValueError("saved work identity was reused for another card version")
                    return True
                ensure_allowed_card_transition(
                    str(current["status"]), SupplyCardWorkStatus.SAVED.value
                )
                cursor = await db.execute(
                    """UPDATE supply_card_work
                       SET status = 'saved', state_version = state_version + 1,
                           saved_card_version_id = ?, lease_owner = '',
                           lease_expires_at = NULL, updated_at = ?, finished_at = ?
                       WHERE id = ? AND state_version = ?""",
                    (saved_card_version_id, now, now, work_id, expected_version),
                )
                await db.commit()
                return cursor.rowcount == 1
            except BaseException:
                await db.rollback()
                raise

    async def fail_supply_card_work(self, work_id: int, *, error_text: str) -> bool:
        db = await self._ensure_db()
        now = _utcnow()
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    "SELECT status FROM supply_card_work WHERE id = ?", (work_id,)
                ) as cursor:
                    current = await cursor.fetchone()
                if current is None:
                    await db.rollback()
                    return False
                status = str(current["status"])
                if status in SUPPLY_CARD_TERMINAL_STATUSES_SQL:
                    await db.rollback()
                    return True
                ensure_allowed_card_transition(status, SupplyCardWorkStatus.FAILED.value)
                await db.execute(
                    """UPDATE supply_card_work
                       SET status = 'failed', state_version = state_version + 1,
                           error_text = ?, lease_owner = '', lease_expires_at = NULL,
                           updated_at = ?, finished_at = ?
                       WHERE id = ?""",
                    (error_text, now, now, work_id),
                )
                await db.commit()
                return True
            except BaseException:
                await db.rollback()
                raise

    async def heartbeat_supply_card_work_lease(self, work_id: int, lease_owner: str) -> bool:
        if not lease_owner.strip():
            raise ValueError("lease_owner must not be empty")
        db = await self._ensure_db()
        statuses = sorted(SUPPLY_CARD_ACTIVE_STATUSES_SQL)
        placeholders = ",".join("?" for _ in statuses)
        async with self._op_lock:
            cursor = await db.execute(
                f"""UPDATE supply_card_work
                    SET lease_expires_at = ?, updated_at = ?
                    WHERE id = ? AND lease_owner = ?
                      AND status IN ({placeholders})""",
                (_work_lease_expires_at(), _utcnow(), work_id, lease_owner, *statuses),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def claim_supply_card_work_lease(
        self,
        work_id: int,
        *,
        expected_version: int,
        lease_owner: str,
        now: str | None = None,
    ) -> bool:
        if not lease_owner.strip():
            raise ValueError("lease_owner must not be empty")
        timestamp = now or _utcnow()
        _parse_timestamp(timestamp, field_name="now")
        statuses = sorted(SUPPLY_CARD_ACTIVE_STATUSES_SQL)
        placeholders = ",".join("?" for _ in statuses)
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                f"""UPDATE supply_card_work
                    SET lease_owner = ?, lease_expires_at = ?,
                        state_version = state_version + 1, updated_at = ?
                    WHERE id = ? AND state_version = ?
                      AND status IN ({placeholders})
                      AND (lease_owner = '' OR lease_owner = ?
                           OR lease_expires_at IS NULL
                           OR julianday(lease_expires_at) IS NULL
                           OR julianday(lease_expires_at) < julianday(?))""",
                (
                    lease_owner,
                    _work_lease_expires_at(),
                    timestamp,
                    work_id,
                    expected_version,
                    *statuses,
                    lease_owner,
                    timestamp,
                ),
            )
            await db.commit()
        return cursor.rowcount == 1

    async def release_supply_work_leases(self, owner_prefix: str) -> int:
        """Release prerequisite/card leases owned by one process namespace."""
        if not owner_prefix.strip():
            raise ValueError("owner_prefix must not be empty")
        db = await self._ensure_db()
        timestamp = _utcnow()
        pattern = owner_prefix + ":%"
        released = 0
        async with self._op_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                for table in ("supply_prerequisite_work", "supply_card_work"):
                    cursor = await db.execute(
                        f"""UPDATE {table}
                            SET lease_owner = '', lease_expires_at = NULL,
                                updated_at = ?
                            WHERE lease_owner = ? OR lease_owner LIKE ?""",
                        (timestamp, owner_prefix, pattern),
                    )
                    released += int(cursor.rowcount or 0)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return released

    async def _find_prerequisite_by_identity_locked(
        self,
        db: aiosqlite.Connection,
        *,
        resource_kind: str,
        lexeme_id: int,
        lexeme_form_id: int | None,
        catalog_content_signature: str,
        projection_signature: str,
        policy_version: str,
    ) -> aiosqlite.Row | None:
        states = sorted(
            (*SUPPLY_PREREQUISITE_ACTIVE_STATES_SQL, SupplyPrerequisiteWorkState.READY.value)
        )
        placeholders = ",".join("?" for _ in states)
        async with db.execute(
            f"""SELECT * FROM supply_prerequisite_work
                WHERE resource_kind = ? AND lexeme_id = ?
                  AND lexeme_form_id IS ?
                  AND catalog_content_signature = ?
                  AND projection_signature = ? AND policy_version = ?
                  AND state IN ({placeholders})
                ORDER BY CASE WHEN state = 'ready' THEN 0 ELSE 1 END, id DESC
                LIMIT 1""",
            (
                resource_kind,
                lexeme_id,
                lexeme_form_id,
                catalog_content_signature,
                projection_signature,
                policy_version,
                *states,
            ),
        ) as cursor:
            return await cursor.fetchone()

    async def _find_active_card_work_locked(
        self,
        db: aiosqlite.Connection,
        *,
        pair_id: int,
        learning_item_id: int,
        content_policy_version: str,
    ) -> aiosqlite.Row | None:
        statuses = sorted(SUPPLY_CARD_ACTIVE_STATUSES_SQL)
        placeholders = ",".join("?" for _ in statuses)
        async with db.execute(
            f"""SELECT * FROM supply_card_work
                WHERE pair_id = ? AND learning_item_id = ?
                  AND content_policy_version = ?
                  AND status IN ({placeholders})
                ORDER BY id DESC LIMIT 1""",
            (pair_id, learning_item_id, content_policy_version, *statuses),
        ) as cursor:
            return await cursor.fetchone()

    @staticmethod
    def _assert_active_card_work_identity(
        row: aiosqlite.Row,
        *,
        pair_lemma_id: int,
        lexeme_id: int,
        lexeme_form_id: int,
        pair_rank: int,
        projection_signature: str,
    ) -> None:
        actual = (
            int(row["pair_lemma_id"]),
            int(row["lexeme_id"]),
            int(row["lexeme_form_id"]),
            int(row["pair_rank"]),
            str(row["projection_signature"]),
        )
        expected = (
            pair_lemma_id,
            lexeme_id,
            lexeme_form_id,
            pair_rank,
            projection_signature,
        )
        if actual != expected:
            raise ValueError("active card work key was reused for another stable identity")

    # ---- prefetch_batch_jobs CRUD ----

    async def create_batch_job(
        self,
        *,
        run_id: int,
        stage_key: str,
        input_gcs_uri: str = "",
        output_gcs_prefix: str = "",
        request_count: int,
        status: str = "submitting",
        vertex_job_name: str = "",
        lease_owner: str = "",
        prerequisite_work_id: int | None = None,
        card_work_id: int | None = None,
    ) -> int:
        db = await self._ensure_db()
        now = _utcnow()
        lease_expires = _lease_expires_at() if lease_owner else None
        async with self._op_lock:
            cursor = await db.execute(
                """INSERT INTO prefetch_batch_jobs
                   (run_id, stage_key, vertex_job_name, input_gcs_uri, output_gcs_prefix,
                    request_count, status, lease_owner, lease_expires_at,
                    prerequisite_work_id, card_work_id,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    stage_key,
                    vertex_job_name,
                    input_gcs_uri,
                    output_gcs_prefix,
                    request_count,
                    status,
                    lease_owner,
                    lease_expires,
                    prerequisite_work_id,
                    card_work_id,
                    now,
                    now,
                ),
            )
            await db.commit()
        return cursor.lastrowid  # type: ignore[return-value]

    async def get_batch_job(self, job_id: int) -> PrefetchBatchJobRow | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM prefetch_batch_jobs WHERE id = ?", (job_id,)
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_batch_job(row) if row else None

    async def find_batch_job_by_vertex_job_name(
        self, vertex_job_name: str
    ) -> PrefetchBatchJobRow | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM prefetch_batch_jobs WHERE vertex_job_name = ? ORDER BY id DESC LIMIT 1",
                (vertex_job_name,),
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_batch_job(row) if row else None

    async def update_batch_job(
        self,
        job_id: int,
        *,
        vertex_job_name: str | None = None,
        status: str | None = None,
        usage_json: str | None = None,
        error_text: str | None = None,
        last_polled_at: str | None = None,
        finished_at: str | None = None,
        prerequisite_work_id: int | None = None,
        card_work_id: int | None = None,
    ) -> None:
        sets: list[str] = ["updated_at = ?"]
        params: list[object] = [_utcnow()]
        if vertex_job_name is not None:
            sets.append("vertex_job_name = ?")
            params.append(vertex_job_name)
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if usage_json is not None:
            sets.append("usage_json = ?")
            params.append(usage_json)
        if error_text is not None:
            sets.append("error_text = ?")
            params.append(error_text)
        if last_polled_at is not None:
            sets.append("last_polled_at = ?")
            params.append(last_polled_at)
        if finished_at is not None:
            sets.append("finished_at = ?")
            params.append(finished_at)
        if prerequisite_work_id is not None:
            sets.append("prerequisite_work_id = ?")
            params.append(prerequisite_work_id)
        if card_work_id is not None:
            sets.append("card_work_id = ?")
            params.append(card_work_id)
        params.append(job_id)
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute(
                f"UPDATE prefetch_batch_jobs SET {', '.join(sets)} WHERE id = ?", params
            )
            await db.commit()

    async def find_batch_jobs_for_run(self, run_id: int) -> list[PrefetchBatchJobRow]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM prefetch_batch_jobs WHERE run_id = ? ORDER BY id",
                (run_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_batch_job(r) for r in rows]

    async def find_batch_jobs_for_prerequisite_work(
        self,
        prerequisite_work_id: int,
    ) -> list[PrefetchBatchJobRow]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM prefetch_batch_jobs WHERE prerequisite_work_id = ? ORDER BY id",
                (prerequisite_work_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_batch_job(r) for r in rows]

    async def find_batch_jobs_for_card_work(
        self,
        card_work_id: int,
    ) -> list[PrefetchBatchJobRow]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM prefetch_batch_jobs WHERE card_work_id = ? ORDER BY id",
                (card_work_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_batch_job(r) for r in rows]

    async def find_recoverable_batch_jobs(self) -> list[PrefetchBatchJobRow]:
        db = await self._ensure_db()
        placeholders = ", ".join("?" for _ in RECOVERABLE_JOB_STATUSES)
        async with self._op_lock:
            async with db.execute(
                f"""SELECT * FROM prefetch_batch_jobs
                    WHERE status IN ({placeholders})
                    ORDER BY id ASC""",
                tuple(RECOVERABLE_JOB_STATUSES),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_batch_job(r) for r in rows]

    async def find_checkpoint_unresolved_batch_jobs(self) -> list[PrefetchBatchJobRow]:
        """Find checkpoint batch jobs that may not reflect actual Vertex state.

        Includes:
        - ``checkpoint_submitted``: never resolved against Vertex API.
        - ``checkpoint_failed`` with no ``finished_at``: non-domain-error
          residue that still needs defensive re-checking
          against Vertex before recovery decisions. Regular ``CancelledError``
          handling no longer writes this state.
        """
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT * FROM prefetch_batch_jobs
                   WHERE status = 'checkpoint_submitted'
                      OR (status = 'checkpoint_failed' AND finished_at IS NULL)
                   ORDER BY id ASC""",
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_batch_job(r) for r in rows]

    # ---- prefetch_stage_calls CRUD ----

    async def create_stage_call(
        self,
        *,
        run_id: int,
        stage_key: str,
        attempt_no: int,
        provider: str,
        requested_transport: str,
        actual_transport: str,
        schema_name: str,
        status: str,
        prompt_task_id: str = "",
        prompt_version: str = "",
        prompt_fingerprint: str = "",
        schema_hash: str = "",
        batch_job_id: int | None = None,
        custom_id: str = "",
        request_keys_json: str = "[]",
        trace_id: str = "",
        checkpoint_json: str = "",
        error_text: str = "",
        finished_at: str | None = None,
        prerequisite_work_id: int | None = None,
        card_work_id: int | None = None,
    ) -> int:
        prompt_identity = {
            "prompt_task_id": prompt_task_id,
            "prompt_version": prompt_version,
            "prompt_fingerprint": prompt_fingerprint,
            "schema_hash": schema_hash,
        }
        if any(value != value.strip() for value in prompt_identity.values()):
            raise ValueError("prompt identity fields must not contain surrounding whitespace")
        if any(prompt_identity.values()) and not all(prompt_identity.values()):
            raise ValueError("prompt identity fields must be all empty or all populated")
        for field_name in ("prompt_fingerprint", "schema_hash"):
            digest = prompt_identity[field_name]
            if digest and (
                len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)
            ):
                raise ValueError(
                    f"{field_name} must be a lowercase 64-character SHA-256 hex digest"
                )
        db = await self._ensure_db()
        now = _utcnow()
        async with self._op_lock:
            cursor = await db.execute(
                """INSERT INTO prefetch_stage_calls
                   (run_id, stage_key, attempt_no, provider,
                    requested_transport, actual_transport, schema_name,
                    prompt_task_id, prompt_version, prompt_fingerprint, schema_hash,
                    batch_job_id, custom_id, request_keys_json,
                    trace_id, checkpoint_json,
                    prerequisite_work_id, card_work_id,
                    status, error_text, created_at, updated_at, finished_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    stage_key,
                    attempt_no,
                    provider,
                    requested_transport,
                    actual_transport,
                    schema_name,
                    prompt_task_id,
                    prompt_version,
                    prompt_fingerprint,
                    schema_hash,
                    batch_job_id,
                    custom_id,
                    request_keys_json,
                    trace_id,
                    checkpoint_json,
                    prerequisite_work_id,
                    card_work_id,
                    status,
                    error_text,
                    now,
                    now,
                    finished_at,
                ),
            )
            await db.commit()
        return cursor.lastrowid  # type: ignore[return-value]

    async def get_stage_call(
        self,
        *,
        run_id: int,
        stage_key: str,
        attempt_no: int,
    ) -> PrefetchStageCallRow | None:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                """SELECT * FROM prefetch_stage_calls
                   WHERE run_id = ? AND stage_key = ? AND attempt_no = ?""",
                (run_id, stage_key, attempt_no),
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_stage_call(row) if row else None

    async def find_stage_calls_for_run(
        self,
        run_id: int,
        *,
        stage_key: str | None = None,
    ) -> list[PrefetchStageCallRow]:
        db = await self._ensure_db()
        query = "SELECT * FROM prefetch_stage_calls WHERE run_id = ?"
        params: list[object] = [run_id]
        if stage_key is not None:
            query += " AND stage_key = ?"
            params.append(stage_key)
        query += " ORDER BY stage_key ASC, attempt_no ASC, id ASC"
        async with self._op_lock:
            async with db.execute(query, tuple(params)) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_stage_call(r) for r in rows]

    async def find_stage_calls_for_prerequisite_work(
        self,
        prerequisite_work_id: int,
        *,
        stage_key: str | None = None,
    ) -> list[PrefetchStageCallRow]:
        db = await self._ensure_db()
        query = "SELECT * FROM prefetch_stage_calls WHERE prerequisite_work_id = ?"
        params: list[object] = [prerequisite_work_id]
        if stage_key is not None:
            query += " AND stage_key = ?"
            params.append(stage_key)
        query += " ORDER BY stage_key ASC, attempt_no ASC, id ASC"
        async with self._op_lock:
            async with db.execute(query, tuple(params)) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_stage_call(r) for r in rows]

    async def find_stage_calls_for_card_work(
        self,
        card_work_id: int,
        *,
        stage_key: str | None = None,
    ) -> list[PrefetchStageCallRow]:
        db = await self._ensure_db()
        query = "SELECT * FROM prefetch_stage_calls WHERE card_work_id = ?"
        params: list[object] = [card_work_id]
        if stage_key is not None:
            query += " AND stage_key = ?"
            params.append(stage_key)
        query += " ORDER BY stage_key ASC, attempt_no ASC, id ASC"
        async with self._op_lock:
            async with db.execute(query, tuple(params)) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_stage_call(r) for r in rows]

    async def update_stage_call(
        self,
        stage_call_id: int,
        *,
        status: str | None = None,
        requested_transport: str | None = None,
        actual_transport: str | None = None,
        batch_job_id: int | None = None,
        custom_id: str | None = None,
        request_keys_json: str | None = None,
        trace_id: str | None = None,
        checkpoint_json: str | None = None,
        error_text: str | None = None,
        finished_at: str | None = None,
        clear_finished_at: bool = False,
        prerequisite_work_id: int | None = None,
        card_work_id: int | None = None,
    ) -> None:
        sets: list[str] = ["updated_at = ?"]
        params: list[object] = [_utcnow()]
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if requested_transport is not None:
            sets.append("requested_transport = ?")
            params.append(requested_transport)
        if actual_transport is not None:
            sets.append("actual_transport = ?")
            params.append(actual_transport)
        if batch_job_id is not None:
            sets.append("batch_job_id = ?")
            params.append(batch_job_id)
        if custom_id is not None:
            sets.append("custom_id = ?")
            params.append(custom_id)
        if request_keys_json is not None:
            sets.append("request_keys_json = ?")
            params.append(request_keys_json)
        if trace_id is not None:
            sets.append("trace_id = ?")
            params.append(trace_id)
        if checkpoint_json is not None:
            sets.append("checkpoint_json = ?")
            params.append(checkpoint_json)
        if error_text is not None:
            sets.append("error_text = ?")
            params.append(error_text)
        if prerequisite_work_id is not None:
            sets.append("prerequisite_work_id = ?")
            params.append(prerequisite_work_id)
        if card_work_id is not None:
            sets.append("card_work_id = ?")
            params.append(card_work_id)
        if clear_finished_at:
            sets.append("finished_at = NULL")
        elif finished_at is not None:
            sets.append("finished_at = ?")
            params.append(finished_at)
        params.append(stage_call_id)
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute(
                f"UPDATE prefetch_stage_calls SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            await db.commit()

    # ---- prefetch_flow_events CRUD ----

    async def create_flow_event(
        self,
        *,
        run_id: int,
        scope_kind: str,
        scope_id: int,
        event_kind: str,
        card_work_id: int | None = None,
        batch_job_id: int | None = None,
        stage_call_id: int | None = None,
        stage_key: str = "",
        attempt_no: int | None = None,
        generation_attempt: int | None = None,
        state_from: str = "",
        state_to: str = "",
        message: str = "",
        issues_json: str = "[]",
        trace_id: str = "",
        extra_json: str = "{}",
    ) -> int:
        if event_kind not in FLOW_EVENT_KINDS:
            raise ValueError(
                f"Unknown event_kind {event_kind!r}; allowed values: {sorted(FLOW_EVENT_KINDS)}"
            )
        db = await self._ensure_db()
        async with self._op_lock:
            cursor = await db.execute(
                """INSERT INTO prefetch_flow_events
                   (run_id, scope_kind, scope_id,
                    card_work_id, batch_job_id, stage_call_id,
                    stage_key, attempt_no, generation_attempt,
                    event_kind, state_from, state_to, message,
                    issues_json, trace_id, extra_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    scope_kind,
                    scope_id,
                    card_work_id,
                    batch_job_id,
                    stage_call_id,
                    stage_key,
                    attempt_no,
                    generation_attempt,
                    event_kind,
                    state_from,
                    state_to,
                    message,
                    issues_json,
                    trace_id,
                    extra_json,
                ),
            )
            await db.commit()
        return cursor.lastrowid  # type: ignore[return-value]

    async def get_flow_events(
        self,
        stage_call_id: int,
    ) -> list[PrefetchFlowEventRow]:
        db = await self._ensure_db()
        async with self._op_lock:
            async with db.execute(
                "SELECT * FROM prefetch_flow_events WHERE stage_call_id = ? ORDER BY id",
                (stage_call_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_flow_event(r) for r in rows]

    async def get_run_flow_events(
        self,
        run_id: int,
        event_kind: str | None = None,
    ) -> list[PrefetchFlowEventRow]:
        db = await self._ensure_db()
        query = "SELECT * FROM prefetch_flow_events WHERE run_id = ?"
        params: list[object] = [run_id]
        if event_kind is not None:
            query += " AND event_kind = ?"
            params.append(event_kind)
        query += " ORDER BY id"
        async with self._op_lock:
            async with db.execute(query, tuple(params)) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_flow_event(r) for r in rows]

    # ---- Lease helpers ----

    async def try_acquire_run_lease(
        self,
        run_id: int,
        owner: str,
    ) -> bool:
        if not owner.strip():
            raise ValueError("owner must not be empty")
        db = await self._ensure_db()
        now = _utcnow()
        expires = _lease_expires_at()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE prefetch_runs
                   SET lease_owner = ?, lease_expires_at = ?, updated_at = ?
                   WHERE id = ?
                     AND (lease_owner = '' OR lease_owner = ?
                          OR lease_expires_at IS NULL
                          OR julianday(lease_expires_at) IS NULL
                          OR julianday(lease_expires_at) < julianday(?))""",
                (owner, expires, now, run_id, owner, now),
            )
            await db.commit()
        return (cursor.rowcount or 0) > 0

    async def try_acquire_job_lease(
        self,
        job_id: int,
        owner: str,
    ) -> bool:
        if not owner.strip():
            raise ValueError("owner must not be empty")
        db = await self._ensure_db()
        now = _utcnow()
        expires = _lease_expires_at()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE prefetch_batch_jobs
                   SET lease_owner = ?, lease_expires_at = ?, updated_at = ?
                   WHERE id = ?
                     AND (lease_owner = '' OR lease_owner = ?
                          OR lease_expires_at IS NULL
                          OR julianday(lease_expires_at) IS NULL
                          OR julianday(lease_expires_at) < julianday(?))""",
                (owner, expires, now, job_id, owner, now),
            )
            await db.commit()
        return (cursor.rowcount or 0) > 0

    async def heartbeat_run_lease(self, run_id: int, owner: str) -> bool:
        if not owner.strip():
            raise ValueError("owner must not be empty")
        db = await self._ensure_db()
        expires = _lease_expires_at()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE prefetch_runs
                   SET lease_expires_at = ?, updated_at = ?
                   WHERE id = ? AND lease_owner = ?""",
                (expires, _utcnow(), run_id, owner),
            )
            await db.commit()
        return (cursor.rowcount or 0) > 0

    async def heartbeat_job_lease(self, job_id: int, owner: str) -> bool:
        if not owner.strip():
            raise ValueError("owner must not be empty")
        db = await self._ensure_db()
        expires = _lease_expires_at()
        async with self._op_lock:
            cursor = await db.execute(
                """UPDATE prefetch_batch_jobs
                   SET lease_expires_at = ?, updated_at = ?
                   WHERE id = ? AND lease_owner = ?""",
                (expires, _utcnow(), job_id, owner),
            )
            await db.commit()
        return (cursor.rowcount or 0) > 0

    async def release_run_lease(self, run_id: int, owner: str) -> None:
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute(
                """UPDATE prefetch_runs
                   SET lease_owner = '', lease_expires_at = NULL, updated_at = ?
                   WHERE id = ? AND lease_owner = ?""",
                (_utcnow(), run_id, owner),
            )
            await db.commit()

    async def release_job_lease(self, job_id: int, owner: str) -> None:
        db = await self._ensure_db()
        async with self._op_lock:
            await db.execute(
                """UPDATE prefetch_batch_jobs
                   SET lease_owner = '', lease_expires_at = NULL, updated_at = ?
                   WHERE id = ? AND lease_owner = ?""",
                (_utcnow(), job_id, owner),
            )
            await db.commit()

    async def release_all_run_job_leases(self, owner_prefix: str) -> int:
        """Bulk-release run/job leases minted by one process.

        Run/job lease owners are namespaced as ``<process-owner>:<role>-<id>``,
        so graceful shutdown can release every lease the process still holds
        (active supply paths keep theirs until task cancellation) and a restarted
        process can reclaim the rows on its first recovery tick instead of
        waiting for lease TTL expiry. Returns total rows released.
        """
        db = await self._ensure_db()
        now = _utcnow()
        prefix = owner_prefix + ":"
        released = 0
        async with self._op_lock:
            cur = await db.execute(
                """UPDATE prefetch_runs
                   SET lease_owner = '', lease_expires_at = NULL, updated_at = ?
                   WHERE substr(lease_owner, 1, ?) = ?""",
                (now, len(prefix), prefix),
            )
            released += cur.rowcount or 0
            cur = await db.execute(
                """UPDATE prefetch_batch_jobs
                   SET lease_owner = '', lease_expires_at = NULL, updated_at = ?
                   WHERE substr(lease_owner, 1, ?) = ?""",
                (now, len(prefix), prefix),
            )
            released += cur.rowcount or 0
            await db.commit()
        return released

    # ---- stable supply admin state ----

    async def list_supply_admin_state(self) -> dict[str, list[dict[str, object]]]:
        """Expose durable demand/work/run state for the inventory admin dump."""
        db = await self._ensure_db()
        tables = (
            "form_supply_demands",
            "form_supply_demand_sources",
            "supply_prerequisite_work",
            "supply_card_work",
            "prefetch_runs",
            "prefetch_batch_jobs",
            "prefetch_stage_calls",
        )
        result: dict[str, list[dict[str, object]]] = {}
        async with self._op_lock:
            for table in tables:
                async with db.execute(f"SELECT * FROM {table} ORDER BY id") as cursor:
                    result[table] = [dict(row) for row in await cursor.fetchall()]
        return result

    async def close(self) -> None:
        if self._db is None:
            return
        async with self._init_lock:
            if self._db is not None:
                worker = getattr(self._db, "_thread", None)
                await self._db.close()
                if worker is not None and worker.is_alive():
                    await asyncio.to_thread(worker.join, 1.0)
                self._db = None


def _lease_expires_at() -> str:
    from datetime import timedelta

    dt = datetime.now(timezone.utc) + timedelta(seconds=LEASE_DURATION_SEC)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _work_lease_expires_at() -> str:
    from datetime import timedelta

    dt = datetime.now(timezone.utc) + timedelta(seconds=WORK_LEASE_TTL_SEC)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _classify_work_acquire_disposition(
    *,
    existing_owner: str,
    existing_expires_at: str | None,
    requested_owner: str,
    same_owner_disposition: str,
) -> str:
    now = _utcnow()
    if requested_owner and existing_owner == requested_owner:
        if _timestamp_is_live(existing_expires_at, now=now):
            return same_owner_disposition
    if existing_owner and _timestamp_is_live(existing_expires_at, now=now):
        return WorkAcquireDisposition.FOREIGN_ACTIVE.value
    return WorkAcquireDisposition.ABANDONED_ACTIVE.value


def _validate_demand_identity(
    *,
    pair_id: int,
    learning_item_id: int,
    requester_key: str,
    request_generation: str,
    source_key: str,
) -> None:
    if pair_id <= 0 or learning_item_id <= 0:
        raise ValueError("pair_id and learning_item_id must be positive")
    if not requester_key.strip() or not request_generation.strip() or not source_key.strip():
        raise ValueError("demand source identity must not be empty")


def _validate_supply_run_fields(
    *,
    run_kind: str,
    pair_id: int,
    lane: str,
    stage: str,
    status: str,
    context_json: str,
    lease_owner: str,
) -> None:
    if pair_id <= 0:
        raise ValueError("pair_id must be positive")
    if not run_kind.strip() or not lane.strip() or not stage.strip():
        raise ValueError("run_kind, lane, and stage must not be empty")
    if status.strip() not in RUN_STATUSES:
        raise ValueError("unsupported supply run status")
    if lease_owner and not lease_owner.strip():
        raise ValueError("lease_owner must not be blank")
    _validate_json_object(context_json, field_name="context_json")


def _validate_json_object(value: str, *, field_name: str) -> None:
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must contain valid JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError(f"{field_name} must contain a JSON object")


def _validate_prerequisite_identity(
    *,
    resource_kind: str,
    lexeme_id: int,
    lexeme_form_id: int | None,
    catalog_content_signature: str,
    projection_signature: str,
    policy_version: str,
) -> None:
    if resource_kind not in {"lexeme_metadata", "form_realization"}:
        raise ValueError("unsupported prerequisite resource_kind")
    if lexeme_id <= 0:
        raise ValueError("lexeme_id must be positive")
    if resource_kind == "lexeme_metadata" and lexeme_form_id is not None:
        raise ValueError("lexeme metadata work cannot identify a form")
    if resource_kind == "form_realization" and (lexeme_form_id is None or lexeme_form_id <= 0):
        raise ValueError("form realization work requires lexeme_form_id")
    if not all(
        value.strip()
        for value in (
            catalog_content_signature,
            projection_signature,
            policy_version,
        )
    ):
        raise ValueError("prerequisite signatures and policy version must not be empty")


def _validate_card_work_identity(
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
    attempt_no: int,
) -> None:
    numeric = (
        pair_id,
        pair_lemma_id,
        lexeme_id,
        lexeme_form_id,
        learning_item_id,
        pair_rank,
        attempt_no,
    )
    if any(value <= 0 for value in numeric):
        raise ValueError("supply card stable IDs, rank, and attempt must be positive")
    if not lane.strip() or not content_policy_version.strip() or not projection_signature.strip():
        raise ValueError("lane and signed policy identity must not be empty")


def _row_to_demand(row: aiosqlite.Row) -> FormSupplyDemandRecord:
    return FormSupplyDemandRecord(
        id=int(row["id"]),
        pair_id=int(row["pair_id"]),
        learning_item_id=int(row["learning_item_id"]),
        desired=bool(row["desired"]),
        status=row["status"],
        urgency=int(row["urgency"]),
        not_before=row["not_before"],
        blocked_reason=str(row["blocked_reason"]),
        satisfied_card_version_id=row["satisfied_card_version_id"],
        state_version=int(row["state_version"]),
        first_requested_at=str(row["first_requested_at"]),
        last_requested_at=str(row["last_requested_at"]),
        updated_at=str(row["updated_at"]),
        repair_requested=(
            bool(row["repair_requested"]) if "repair_requested" in row.keys() else False
        ),
    )


def _row_to_demand_source(row: aiosqlite.Row) -> FormSupplyDemandSourceRecord:
    return FormSupplyDemandSourceRecord(
        id=int(row["id"]),
        demand_id=int(row["demand_id"]),
        requester_key=str(row["requester_key"]),
        request_generation=str(row["request_generation"]),
        source_key=str(row["source_key"]),
        urgency=int(row["urgency"]),
        active=bool(row["active"]),
        lease_expires_at=str(row["lease_expires_at"]),
        last_reconciled_at=str(row["last_reconciled_at"]),
        absent_reconciliation_id=row["absent_reconciliation_id"],
        withdrawal_eligible_at=row["withdrawal_eligible_at"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        withdrawn_at=row["withdrawn_at"],
    )


def _row_to_dispatch_state(row: aiosqlite.Row) -> SupplyDispatchStateRecord:
    return SupplyDispatchStateRecord(
        cycle_sequence=int(row["cycle_sequence"]),
        lane_cursor=int(row["lane_cursor"]),
        state_version=int(row["state_version"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_pair_lane_state(row: aiosqlite.Row) -> SupplyPairLaneStateRecord:
    return SupplyPairLaneStateRecord(
        pair_id=int(row["pair_id"]),
        lane=str(row["lane"]),
        service_count=int(row["service_count"]),
        last_dispatch_sequence=int(row["last_dispatch_sequence"]),
        state_version=int(row["state_version"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_supply_run(row: aiosqlite.Row) -> SupplyRunRecord:
    return SupplyRunRecord(
        id=int(row["id"]),
        run_kind=str(row["run_kind"]),
        pair_id=int(row["pair_id"]),
        lane=str(row["lane"]),
        work_key=str(row["work_key"]),
        stage=str(row["stage"]),
        status=str(row["status"]),
        context_json=str(row["context_json"]),
        error_text=str(row["error_text"]),
        lease_owner=str(row["lease_owner"]),
        lease_expires_at=row["lease_expires_at"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        finished_at=row["finished_at"],
    )


def _row_to_supply_prerequisite(row: aiosqlite.Row) -> SupplyPrerequisiteWorkRecord:
    return SupplyPrerequisiteWorkRecord(
        id=int(row["id"]),
        owner_run_id=row["owner_run_id"],
        resource_kind=str(row["resource_kind"]),
        lexeme_id=int(row["lexeme_id"]),
        lexeme_form_id=row["lexeme_form_id"],
        catalog_content_signature=str(row["catalog_content_signature"]),
        projection_signature=str(row["projection_signature"]),
        policy_version=str(row["policy_version"]),
        state=str(row["state"]),
        state_version=int(row["state_version"]),
        checkpoint_json=str(row["checkpoint_json"]),
        error_text=str(row["error_text"]),
        lease_owner=str(row["lease_owner"]),
        lease_expires_at=row["lease_expires_at"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        finished_at=row["finished_at"],
    )


def _row_to_supply_card_work(row: aiosqlite.Row) -> SupplyCardWorkRecord:
    return SupplyCardWorkRecord(
        id=int(row["id"]),
        owner_run_id=row["owner_run_id"],
        pair_id=int(row["pair_id"]),
        pair_lemma_id=int(row["pair_lemma_id"]),
        lexeme_id=int(row["lexeme_id"]),
        lexeme_form_id=int(row["lexeme_form_id"]),
        learning_item_id=int(row["learning_item_id"]),
        lane=str(row["lane"]),
        pair_rank=int(row["pair_rank"]),
        content_policy_version=str(row["content_policy_version"]),
        projection_signature=str(row["projection_signature"]),
        attempt_no=int(row["attempt_no"]),
        custom_id=str(row["custom_id"]),
        request_fingerprint=str(row["request_fingerprint"]),
        status=str(row["status"]),
        state_version=int(row["state_version"]),
        saved_card_version_id=row["saved_card_version_id"],
        quality_issues_json=str(row["quality_issues_json"]),
        error_text=str(row["error_text"]),
        lease_owner=str(row["lease_owner"]),
        lease_expires_at=row["lease_expires_at"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        finished_at=row["finished_at"],
    )


def _row_to_batch_job(row: aiosqlite.Row) -> PrefetchBatchJobRow:
    return PrefetchBatchJobRow(
        id=row["id"],
        run_id=row["run_id"],
        stage_key=row["stage_key"],
        vertex_job_name=row["vertex_job_name"],
        input_gcs_uri=row["input_gcs_uri"],
        output_gcs_prefix=row["output_gcs_prefix"],
        request_count=row["request_count"],
        status=row["status"],
        usage_json=row["usage_json"],
        error_text=row["error_text"],
        lease_owner=row["lease_owner"],
        lease_expires_at=row["lease_expires_at"],
        last_polled_at=row["last_polled_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        finished_at=row["finished_at"],
        prerequisite_work_id=row["prerequisite_work_id"]
        if "prerequisite_work_id" in row.keys()
        else None,
        card_work_id=row["card_work_id"] if "card_work_id" in row.keys() else None,
    )


def _row_to_stage_call(row: aiosqlite.Row) -> PrefetchStageCallRow:
    return PrefetchStageCallRow(
        id=row["id"],
        run_id=row["run_id"],
        stage_key=row["stage_key"],
        attempt_no=row["attempt_no"],
        provider=row["provider"],
        requested_transport=row["requested_transport"],
        actual_transport=row["actual_transport"],
        schema_name=row["schema_name"],
        prompt_task_id=row["prompt_task_id"],
        prompt_version=row["prompt_version"],
        prompt_fingerprint=row["prompt_fingerprint"],
        schema_hash=row["schema_hash"],
        batch_job_id=row["batch_job_id"],
        custom_id=row["custom_id"],
        request_keys_json=row["request_keys_json"],
        trace_id=row["trace_id"],
        checkpoint_json=row["checkpoint_json"],
        status=row["status"],
        error_text=row["error_text"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        finished_at=row["finished_at"],
        prerequisite_work_id=row["prerequisite_work_id"]
        if "prerequisite_work_id" in row.keys()
        else None,
        card_work_id=row["card_work_id"] if "card_work_id" in row.keys() else None,
    )


def _row_to_flow_event(row: aiosqlite.Row) -> PrefetchFlowEventRow:
    return PrefetchFlowEventRow(
        id=row["id"],
        run_id=row["run_id"],
        scope_kind=row["scope_kind"],
        scope_id=row["scope_id"],
        card_work_id=row["card_work_id"],
        batch_job_id=row["batch_job_id"],
        stage_call_id=row["stage_call_id"],
        stage_key=row["stage_key"],
        attempt_no=row["attempt_no"],
        generation_attempt=row["generation_attempt"],
        event_kind=row["event_kind"],
        state_from=row["state_from"],
        state_to=row["state_to"],
        message=row["message"],
        issues_json=row["issues_json"],
        trace_id=row["trace_id"],
        extra_json=row["extra_json"],
        created_at=row["created_at"],
    )
