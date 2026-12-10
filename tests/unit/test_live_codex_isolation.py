"""Tests for live-only Codex attempt attestation and emergency cleanup."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.live_support.codex_isolation import archive_codex_live_threads
from yki.db.service_repo import ServiceRepo
from yki.llm.codex_client import CodexLLMClient
from yki.llm.thread_scope import LLMThreadScope

CONTENT_SCOPE = LLMThreadScope.shared_content(
    topic_id="greetings.basic_hello",
    cefr_level="A1",
    mode="yki",
)
FEEDBACK_SCOPE = LLMThreadScope.learner_feedback(
    user_id=111,
    topic_id="greetings.basic_hello",
    cefr_level="A1",
    mode="yki",
)


async def _persist_attempt(
    store: ServiceRepo,
    *,
    provider_attempt_id: str,
    thread_scope: LLMThreadScope,
    thread_id: str,
    finalize: bool = True,
) -> None:
    await store.create_llm_provider_thread_attempt(
        "codex",
        provider_attempt_id=provider_attempt_id,
        thread_scope=thread_scope,
        task_id="test_live_echo",
        task_role="generator",
        prompt_fingerprint="a" * 64,
        model="gpt-5.6-sol",
        thread_id=thread_id,
    )
    if finalize:
        await store.finalize_llm_provider_thread_attempt(
            "codex",
            provider_attempt_id=provider_attempt_id,
            lifecycle_state="completed",
            outcome="completed",
        )


@pytest.mark.asyncio
async def test_live_codex_attestation_accepts_production_archival_without_rearchive(
    tmp_path: Path,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    await _persist_attempt(
        store,
        provider_attempt_id="attempt-content",
        thread_scope=CONTENT_SCOPE,
        thread_id="thread-content",
    )
    await _persist_attempt(
        store,
        provider_attempt_id="attempt-feedback",
        thread_scope=FEEDBACK_SCOPE,
        thread_id="thread-feedback",
    )
    sdk = AsyncMock()
    client = CodexLLMClient(thread_store=store)
    client._codex = sdk

    try:
        payload = await archive_codex_live_threads(
            client=client,
            thread_store=store,
            nodeid="tests/live/test_example.py::test_case",
            evidence_dir=tmp_path,
        )

        sdk.thread_archive.assert_not_awaited()
        assert payload is not None
        assert payload["archived"] is True
        assert payload["production_archived"] is True
        assert [item["thread_id"] for item in payload["threads"]] == [
            "thread-content",
            "thread-feedback",
        ]
        assert all(item["production_archived"] is True for item in payload["threads"])
        evidence = json.loads(
            (tmp_path / "codex_thread_evidence.json").read_text(encoding="utf-8")
        )
        assert evidence == payload
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_live_codex_attestation_emergency_cleans_leak_but_still_fails(
    tmp_path: Path,
):
    store = ServiceRepo(tmp_path / "service.sqlite")
    await _persist_attempt(
        store,
        provider_attempt_id="attempt-leaked",
        thread_scope=CONTENT_SCOPE,
        thread_id="thread-leaked",
        finalize=False,
    )
    sdk = AsyncMock()
    client = CodexLLMClient(thread_store=store)
    client._codex = sdk

    try:
        with pytest.raises(RuntimeError, match="not archived by production adapter"):
            await archive_codex_live_threads(
                client=client,
                thread_store=store,
                nodeid="tests/live/test_example.py::test_case",
                evidence_dir=tmp_path,
            )

        sdk.thread_archive.assert_awaited_once_with("thread-leaked")
        evidence = json.loads(
            (tmp_path / "codex_thread_evidence.json").read_text(encoding="utf-8")
        )
        assert evidence["archived"] is True
        assert evidence["production_archived"] is False
        assert evidence["threads"][0]["emergency_archived"] is True
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_live_codex_cleanup_ignores_other_provider_clients(tmp_path: Path):
    store = ServiceRepo(tmp_path / "service.sqlite")
    try:
        result = await archive_codex_live_threads(
            client=object(),
            thread_store=store,
            nodeid="tests/live/test_example.py::test_case",
            evidence_dir=tmp_path,
        )
        assert result is None
        assert not (tmp_path / "codex_thread_evidence.json").exists()
    finally:
        await store.close()
