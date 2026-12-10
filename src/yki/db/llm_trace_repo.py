"""Repository for the LLM trace SQLite database and JSON file storage."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from yki.db.llm_trace_migrations import apply_llm_trace_migrations

LOGGER = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _generate_trace_id() -> str:
    return uuid.uuid4().hex


def _build_file_relpath(ts: datetime, trace_id: str) -> str:
    """Build a collision-safe date-partitioned path containing the full trace ID."""
    date_part = ts.strftime("%Y/%m/%d")
    ts_part = ts.strftime("%Y%m%dT%H%M%SZ")
    return f"{date_part}/{ts_part}_{trace_id}.json"


class LLMTraceRepo:
    """Append-only repository for raw LLM trace entries.

    Manages both the SQLite index (``llm_trace.sqlite``) and the
    date-partitioned JSON file tree (``llm_traces/``).
    """

    def __init__(self, db_path: Path, trace_dir: Path) -> None:
        self._db_path = db_path
        self._trace_dir = trace_dir
        self._db: aiosqlite.Connection | None = None
        self._init_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()

    async def _ensure_db(self) -> aiosqlite.Connection:
        if self._db is not None:
            return self._db

        async with self._init_lock:
            if self._db is not None:
                return self._db
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            db = await aiosqlite.connect(self._db_path)
            try:
                db.row_factory = aiosqlite.Row
                await db.execute("PRAGMA busy_timeout=5000")
                for attempt in range(5):
                    try:
                        await db.execute("PRAGMA journal_mode=WAL")
                        break
                    except sqlite3.OperationalError as exc:
                        if "locked" not in str(exc).lower() or attempt == 4:
                            raise
                        await asyncio.sleep(0.05 * (2**attempt))
                await apply_llm_trace_migrations(db)
            except BaseException:
                await db.close()
                raise
            self._db = db
            LOGGER.info("LLM trace DB initialized path=%s", self._db_path)
        return self._db

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def record_trace(
        self,
        *,
        trace_payload: dict[str, Any],
        trace_id: str | None = None,
        workflow: str = "unknown",
        call_kind: str,
        provider: str,
        model: str = "",
        transport_requested: str = "",
        transport_actual: str = "",
        schema_name: str = "",
        prompt_task_id: str = "",
        prompt_version: str = "",
        prompt_fingerprint: str = "",
        prompt_content_hash: str = "",
        schema_hash: str = "",
        provider_attempt_id: str = "",
        provider_attempt_no: int | None = None,
        provider_outcome: str = "",
        thread_id: str = "",
        thread_role: str = "",
        tool_attestation: str = "",
        sdk_version: str = "",
        runtime_version: str = "",
        cleanup_status: str = "",
        run_kind: str = "",
        run_id: int | None = None,
        stage_key: str = "",
        attempt_no: int | None = None,
        custom_id: str = "",
        batch_job_name: str = "",
        trace_group_id: str = "",
        error_text: str = "",
    ) -> str:
        """Write a trace JSON file and insert an index row. Returns the trace_id."""
        now = _utcnow()
        if trace_id is not None:
            trace_id = trace_id.strip() or None
        if trace_id is None:
            trace_id = _generate_trace_id()
        file_relpath = _build_file_relpath(now, trace_id)

        payload = dict(trace_payload)
        context_value = payload.get("context")
        if isinstance(context_value, dict):
            context = dict(context_value)
        else:
            context = {}
        if run_id is not None:
            context.setdefault("run_id", run_id)
        if run_kind:
            context.setdefault("run_kind", run_kind)
        if stage_key:
            context.setdefault("stage_key", stage_key)
        if attempt_no is not None:
            context.setdefault("attempt_no", attempt_no)
        if custom_id:
            context.setdefault("custom_id", custom_id)
        if batch_job_name:
            context.setdefault("batch_job_name", batch_job_name)
        if context:
            payload["context"] = context
        payload["trace_id"] = trace_id
        payload["created_at"] = now.isoformat()

        db = await self._ensure_db()
        async with self._write_lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                async with db.execute(
                    "SELECT 1 FROM llm_trace_entries WHERE trace_id = ?",
                    (trace_id,),
                ) as cursor:
                    if await cursor.fetchone() is not None:
                        await db.commit()
                        return trace_id

                if provider_attempt_id:
                    async with db.execute(
                        """SELECT trace_id
                           FROM llm_trace_entries
                           WHERE provider = ? AND provider_attempt_id = ?""",
                        (provider, provider_attempt_id),
                    ) as cursor:
                        existing_attempt = await cursor.fetchone()
                    if existing_attempt is not None:
                        await db.commit()
                        return str(existing_attempt["trace_id"])

                file_path = self._trace_dir / file_relpath
                await asyncio.to_thread(self._write_trace_file_once, file_path, payload)
                await db.execute(
                    """
                    INSERT INTO llm_trace_entries (
                        trace_id, created_at, workflow, call_kind, provider, model,
                        transport_requested, transport_actual, schema_name,
                        prompt_task_id, prompt_version, prompt_fingerprint,
                        prompt_content_hash, schema_hash, provider_attempt_id,
                        provider_attempt_no, provider_outcome, thread_id, thread_role,
                        tool_attestation, sdk_version, runtime_version, cleanup_status,
                        run_kind, run_id, stage_key, attempt_no,
                        custom_id, batch_job_name, trace_group_id,
                        file_relpath, error_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        trace_id,
                        now.strftime("%Y-%m-%d %H:%M:%S"),
                        workflow,
                        call_kind,
                        provider,
                        model,
                        transport_requested,
                        transport_actual,
                        schema_name,
                        prompt_task_id,
                        prompt_version,
                        prompt_fingerprint,
                        prompt_content_hash,
                        schema_hash,
                        provider_attempt_id,
                        provider_attempt_no,
                        provider_outcome,
                        thread_id,
                        thread_role,
                        tool_attestation,
                        sdk_version,
                        runtime_version,
                        cleanup_status,
                        run_kind,
                        run_id,
                        stage_key,
                        attempt_no,
                        custom_id,
                        batch_job_name,
                        trace_group_id,
                        file_relpath,
                        error_text,
                    ),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        return trace_id

    async def get_trace_entry(self, trace_id: str) -> dict[str, Any] | None:
        """Look up a trace index row by trace_id."""
        db = await self._ensure_db()
        async with db.execute(
            "SELECT * FROM llm_trace_entries WHERE trace_id = ?", (trace_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return dict(row)

    async def read_trace_file(self, trace_id: str) -> dict[str, Any] | None:
        """Read the JSON trace file for a given trace_id."""
        entry = await self.get_trace_entry(trace_id)
        if entry is None:
            return None
        file_relpath = entry.get("file_relpath", "")
        if not file_relpath:
            return None
        file_path = self._trace_dir / file_relpath
        try:
            content = await asyncio.to_thread(file_path.read_text, "utf-8")
            return json.loads(content)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    async def list_traces(
        self,
        *,
        workflow: str | None = None,
        run_id: int | None = None,
        trace_group_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List trace index rows matching optional filters."""
        db = await self._ensure_db()
        conditions: list[str] = []
        params: list[Any] = []
        if workflow is not None:
            conditions.append("workflow = ?")
            params.append(workflow)
        if run_id is not None:
            conditions.append("run_id = ?")
            params.append(run_id)
        if trace_group_id is not None:
            conditions.append("trace_group_id = ?")
            params.append(trace_group_id)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(limit)
        async with db.execute(
            f"SELECT * FROM llm_trace_entries{where} ORDER BY id DESC LIMIT ?",
            params,
        ) as cursor:
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _write_trace_file_once(file_path: Path, payload: dict[str, Any]) -> None:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
        try:
            with file_path.open("x", encoding="utf-8") as stream:
                stream.write(serialized)
        except FileExistsError:
            existing = json.loads(file_path.read_text(encoding="utf-8"))
            if existing.get("trace_id") != payload.get("trace_id"):
                raise RuntimeError(f"trace file path collision: {file_path}") from None
