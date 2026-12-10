"""Codex-only live attempt lifecycle attestation and emergency cleanup."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from yki.db.service_repo import ServiceRepo
from yki.llm.codex_client import CodexLLMClient

CODEX_LIVE_THREAD_EVIDENCE_FILENAME = "codex_thread_evidence.json"


async def archive_codex_live_threads(
    *,
    client: Any,
    thread_store: ServiceRepo,
    nodeid: str,
    evidence_dir: Path,
) -> dict[str, object] | None:
    """Attest per-attempt archival and clean only leaked test-owned threads.

    The production adapter must archive every fresh attempt thread before it
    returns. This live-only teardown does not rearchive successful attempts: it
    records their durable lifecycle and uses SDK archival only as emergency
    cleanup for a leaked resource. A leak remains a test failure even when the
    emergency cleanup succeeds.
    """
    if not isinstance(client, CodexLLMClient):
        return None

    records = await thread_store.list_llm_provider_thread_attempts("codex")
    if not records:
        raise AssertionError(f"Codex live nodeid created no persisted attempts: {nodeid}")

    payload: dict[str, object] = {
        "archived": False,
        "production_archived": False,
        "nodeid": nodeid,
        "threads": [],
    }
    evidence_path = evidence_dir / CODEX_LIVE_THREAD_EVIDENCE_FILENAME
    failures: list[str] = []
    evidence_threads: list[dict[str, object]] = []
    codex = client._codex
    try:
        for record in sorted(records, key=lambda item: item.provider_attempt_id):
            production_archived = record.archived_at is not None
            evidence: dict[str, object] = {
                "archived": production_archived,
                "production_archived": production_archived,
                "provider_attempt_id": record.provider_attempt_id,
                "lifecycle_state": record.lifecycle_state,
                "outcome": record.outcome,
                "prompt_fingerprint": record.prompt_fingerprint,
                "scope": record.thread_scope.as_dict(),
                "task_id": record.task_id,
                "thread_id": record.thread_id,
                "thread_role": record.task_role,
            }
            if record.cleanup_error:
                evidence["production_cleanup_error"] = record.cleanup_error

            if record.lifecycle_state not in {"completed", "failed"}:
                failures.append(
                    f"{record.thread_id}: non-terminal lifecycle {record.lifecycle_state!r}"
                )
            if not record.outcome:
                failures.append(f"{record.thread_id}: missing terminal outcome")
            if len(record.prompt_fingerprint) != 64:
                failures.append(f"{record.thread_id}: invalid prompt fingerprint")

            if not production_archived:
                failures.append(f"{record.thread_id}: not archived by production adapter")
                if codex is None:
                    evidence["emergency_cleanup_error"] = "SDK transport is unavailable"
                    failures.append(f"{record.thread_id}: SDK transport is unavailable")
                else:
                    try:
                        await codex.thread_archive(record.thread_id)
                        evidence["archived"] = True
                        evidence["emergency_archived"] = True
                    except Exception as exc:
                        error = f"{type(exc).__name__}: {exc}"
                        evidence["emergency_cleanup_error"] = error
                        failures.append(f"{record.thread_id}: {error}")
            evidence_threads.append(evidence)

        payload["threads"] = evidence_threads
        payload["archived"] = all(item["archived"] is True for item in evidence_threads)
        payload["production_archived"] = all(
            item["production_archived"] is True for item in evidence_threads
        )
        if failures:
            payload["cleanup_error"] = "; ".join(failures)
    finally:
        evidence_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if failures:
        raise RuntimeError(str(payload["cleanup_error"]))
    return payload
