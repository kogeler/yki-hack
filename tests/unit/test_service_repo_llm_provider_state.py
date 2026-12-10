"""Unit tests for durable isolated LLM provider attempt state."""

from __future__ import annotations

import asyncio

import pytest

from yki.db.service_repo import ServiceRepo
from yki.llm.thread_scope import LLMThreadScope

CONTENT_SCOPE = LLMThreadScope.shared_content(
    topic_id="greetings.basic_hello",
    cefr_level="A1",
    mode="yki",
)
OTHER_CONTENT_SCOPE = LLMThreadScope.shared_content(
    topic_id="daily.shopping",
    cefr_level="A2",
    mode="real_life",
)
FEEDBACK_SCOPE = LLMThreadScope.learner_feedback(
    user_id=111,
    topic_id="greetings.basic_hello",
    cefr_level="A1",
    mode="yki",
)
OTHER_FEEDBACK_SCOPE = LLMThreadScope.learner_feedback(
    user_id=222,
    topic_id="greetings.basic_hello",
    cefr_level="A1",
    mode="yki",
)
FINGERPRINT = "a" * 64


async def _create(
    repo: ServiceRepo,
    *,
    attempt_id: str,
    thread_id: str,
    scope: LLMThreadScope = CONTENT_SCOPE,
    task_id: str = "learning_unit_generation",
    task_role: str = "generator",
) -> None:
    await repo.create_llm_provider_thread_attempt(
        "codex",
        provider_attempt_id=attempt_id,
        thread_scope=scope,
        task_id=task_id,
        task_role=task_role,
        prompt_fingerprint=FINGERPRINT,
        model="gpt-5.6-sol",
        thread_id=thread_id,
    )


@pytest.mark.asyncio
async def test_attempt_records_persist_across_repository_restart(tmp_path):
    db_path = tmp_path / "service.sqlite"
    first = ServiceRepo(db_path)
    try:
        await _create(first, attempt_id="attempt-content", thread_id="thread-content")
        await _create(
            first,
            attempt_id="attempt-feedback",
            thread_id="thread-feedback",
            scope=FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
        )
        await first.finalize_llm_provider_thread_attempt(
            "codex",
            provider_attempt_id="attempt-content",
            lifecycle_state="completed",
            outcome="completed",
        )
        await first.finalize_llm_provider_thread_attempt(
            "codex",
            provider_attempt_id="attempt-feedback",
            lifecycle_state="failed",
            outcome="schema_invalid",
            cleanup_error="archive failed",
        )
    finally:
        await first.close()

    restarted = ServiceRepo(db_path)
    try:
        records = await restarted.list_llm_provider_thread_attempts("CODEX")
        assert [record.provider_attempt_id for record in records] == [
            "attempt-content",
            "attempt-feedback",
        ]
        assert records[0].thread_scope == CONTENT_SCOPE
        assert records[0].lifecycle_state == "completed"
        assert records[0].outcome == "completed"
        assert records[0].archived_at is not None
        assert records[1].thread_scope == FEEDBACK_SCOPE
        assert records[1].lifecycle_state == "failed"
        assert records[1].cleanup_error == "archive failed"
        assert records[1].archived_at is None
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_same_scope_accepts_distinct_attempt_threads_and_roles(tmp_path):
    repo = ServiceRepo(tmp_path / "service.sqlite")
    try:
        await _create(repo, attempt_id="generator", thread_id="thread-generator")
        await _create(
            repo,
            attempt_id="validator",
            thread_id="thread-validator",
            task_id="learning_unit_validation",
            task_role="validator",
        )

        records = await repo.list_llm_provider_thread_attempts("codex")

        assert [record.task_role for record in records] == ["generator", "validator"]
        assert len({record.thread_id for record in records}) == 2
        assert all(record.prompt_fingerprint == FINGERPRINT for record in records)
    finally:
        await repo.close()


@pytest.mark.asyncio
async def test_attempt_can_be_finalized_only_once(tmp_path):
    repo = ServiceRepo(tmp_path / "service.sqlite")
    try:
        await _create(repo, attempt_id="attempt", thread_id="thread")
        await repo.finalize_llm_provider_thread_attempt(
            "codex",
            provider_attempt_id="attempt",
            lifecycle_state="completed",
            outcome="completed",
        )

        with pytest.raises(RuntimeError, match="already terminal"):
            await repo.finalize_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="attempt",
                lifecycle_state="failed",
                outcome="provider_error",
            )
    finally:
        await repo.close()


@pytest.mark.asyncio
async def test_attempt_state_rejects_invalid_identifiers(tmp_path):
    repo = ServiceRepo(tmp_path / "service.sqlite")
    try:
        with pytest.raises(ValueError, match="provider"):
            await repo.list_llm_provider_thread_attempts("  ")
        with pytest.raises(ValueError, match="provider_attempt_id"):
            await repo.create_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id=" ",
                thread_scope=CONTENT_SCOPE,
                task_id="task",
                task_role="generator",
                prompt_fingerprint=FINGERPRINT,
                model="gpt-5.6-sol",
                thread_id="thread",
            )
        for invalid_fingerprint in ("short", "A" * 64, "g" * 64):
            with pytest.raises(ValueError, match="lowercase 64-character SHA-256"):
                await repo.create_llm_provider_thread_attempt(
                    "codex",
                    provider_attempt_id="attempt",
                    thread_scope=CONTENT_SCOPE,
                    task_id="task",
                    task_role="generator",
                    prompt_fingerprint=invalid_fingerprint,
                    model="gpt-5.6-sol",
                    thread_id="thread",
                )
    finally:
        await repo.close()


@pytest.mark.asyncio
async def test_concurrent_repositories_append_independent_attempts(tmp_path):
    db_path = tmp_path / "service.sqlite"
    first = ServiceRepo(db_path)
    second = ServiceRepo(db_path)
    try:
        await asyncio.gather(
            _create(first, attempt_id="attempt-a", thread_id="thread-a"),
            _create(second, attempt_id="attempt-b", thread_id="thread-b"),
            _create(
                first,
                attempt_id="attempt-other",
                thread_id="thread-other",
                scope=OTHER_CONTENT_SCOPE,
            ),
        )

        records = await second.list_llm_provider_thread_attempts("codex")
        assert {record.provider_attempt_id for record in records} == {
            "attempt-a",
            "attempt-b",
            "attempt-other",
        }
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_feedback_reset_deletes_only_archived_selected_user_mappings(tmp_path):
    repo = ServiceRepo(tmp_path / "service.sqlite")
    try:
        await _create(
            repo,
            attempt_id="feedback-111",
            thread_id="thread-111",
            scope=FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
        )
        await _create(
            repo,
            attempt_id="feedback-222",
            thread_id="thread-222",
            scope=OTHER_FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
        )
        await _create(repo, attempt_id="content", thread_id="thread-content")
        await repo.finalize_llm_provider_thread_attempt(
            "codex",
            provider_attempt_id="feedback-111",
            lifecycle_state="completed",
            outcome="completed",
        )
        await repo.finalize_llm_provider_thread_attempt(
            "codex",
            provider_attempt_id="feedback-222",
            lifecycle_state="failed",
            outcome="provider_error",
            cleanup_error="archive failed",
        )

        assert await repo.delete_archived_llm_provider_feedback_attempts("codex", user_id=111) == 1

        records = await repo.list_llm_provider_thread_attempts("codex")
        assert {record.provider_attempt_id for record in records} == {
            "feedback-222",
            "content",
        }

        await repo.mark_llm_provider_thread_attempt_archived(
            "codex",
            provider_attempt_id="feedback-222",
        )
        assert await repo.delete_archived_llm_provider_feedback_attempts("codex", user_id=222) == 1
    finally:
        await repo.close()
