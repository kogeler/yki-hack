"""Tests for LLM trace repository: DB operations and file layout."""

from __future__ import annotations

import asyncio
import json

import pytest

from yki.db.llm_trace_migrations import LLM_TRACE_SCHEMA_VERSION
from yki.db.llm_trace_repo import LLMTraceRepo, _build_file_relpath


@pytest.fixture
async def trace_repo(tmp_path):
    db_path = tmp_path / "llm_trace.sqlite"
    trace_dir = tmp_path / "llm_traces"
    repo = LLMTraceRepo(db_path, trace_dir)
    yield repo
    await repo.close()


async def test_concurrent_fresh_trace_bootstrap_converges(tmp_path) -> None:
    path = tmp_path / "concurrent-trace.sqlite"
    first = LLMTraceRepo(path, tmp_path / "first-traces")
    second = LLMTraceRepo(path, tmp_path / "second-traces")
    try:
        first_db, second_db = await asyncio.gather(first._ensure_db(), second._ensure_db())
        for db in (first_db, second_db):
            async with db.execute("PRAGMA integrity_check") as cursor:
                assert (await cursor.fetchone())[0] == "ok"
            async with db.execute("SELECT version FROM schema_version") as cursor:
                assert (await cursor.fetchone())[0] == LLM_TRACE_SCHEMA_VERSION
    finally:
        await first.close()
        await second.close()


class TestBuildFileRelpath:
    def test_date_based_path_format(self):
        from datetime import datetime, timezone

        ts = datetime(2026, 3, 19, 18, 45, 12, tzinfo=timezone.utc)
        trace_id = "6f4d2e8abcdef123"
        result = _build_file_relpath(ts, trace_id)
        assert result == "2026/03/19/20260319T184512Z_6f4d2e8abcdef123.json"

    def test_full_trace_id_prevents_filename_collisions(self):
        from datetime import datetime, timezone

        ts = datetime(2026, 1, 5, 9, 0, 0, tzinfo=timezone.utc)
        trace_id = "abcdef1234567890"
        result = _build_file_relpath(ts, trace_id)
        assert result.endswith("_abcdef1234567890.json")
        assert result.startswith("2026/01/05/")


@pytest.mark.asyncio
class TestRecordTrace:
    async def test_concurrent_duplicate_trace_id_preserves_first_raw_evidence(self, tmp_path):
        db_path = tmp_path / "shared-trace.sqlite"
        trace_dir = tmp_path / "shared-traces"
        first = LLMTraceRepo(db_path, trace_dir)
        second = LLMTraceRepo(db_path, trace_dir)
        trace_id = "stable-trace-id"
        try:
            await asyncio.gather(
                first.record_trace(
                    trace_payload={"winner": "first"},
                    trace_id=trace_id,
                    call_kind="batch_item",
                    provider="google",
                ),
                second.record_trace(
                    trace_payload={"winner": "second"},
                    trace_id=trace_id,
                    call_kind="batch_item",
                    provider="google",
                ),
            )
            original = await first.read_trace_file(trace_id)
            assert original is not None
            assert original["winner"] in {"first", "second"}

            await second.record_trace(
                trace_payload={"winner": "replacement"},
                trace_id=trace_id,
                call_kind="batch_item",
                provider="google",
            )

            assert await second.read_trace_file(trace_id) == original
            assert len(await first.list_traces()) == 1
            assert len(list(trace_dir.rglob("*.json"))) == 1
        finally:
            await first.close()
            await second.close()

    async def test_record_creates_file_and_db_entry(self, trace_repo, tmp_path):
        trace_id = await trace_repo.record_trace(
            trace_payload={"request": {"system_prompt": "test", "user_prompt": "hello"}},
            call_kind="online_call",
            provider="openai",
            model="gpt-5.4",
            schema_name="TestSchema",
        )

        assert isinstance(trace_id, str)
        assert len(trace_id) == 32  # hex uuid without dashes

        # Check DB entry exists
        entry = await trace_repo.get_trace_entry(trace_id)
        assert entry is not None
        assert entry["trace_id"] == trace_id
        assert entry["call_kind"] == "online_call"
        assert entry["provider"] == "openai"
        assert entry["model"] == "gpt-5.4"
        assert entry["schema_name"] == "TestSchema"

        # Check file exists and is valid JSON
        file_relpath = entry["file_relpath"]
        trace_dir = tmp_path / "llm_traces"
        file_path = trace_dir / file_relpath
        assert file_path.exists()
        content = json.loads(file_path.read_text("utf-8"))
        assert content["trace_id"] == trace_id
        assert "created_at" in content

    async def test_file_relpath_is_date_based(self, trace_repo):
        trace_id = await trace_repo.record_trace(
            trace_payload={"test": True},
            call_kind="online_call",
            provider="google",
        )
        entry = await trace_repo.get_trace_entry(trace_id)
        relpath = entry["file_relpath"]
        parts = relpath.split("/")
        assert len(parts) == 4  # YYYY/MM/DD/file.json
        assert parts[3].endswith(".json")

    async def test_record_with_all_context_fields(self, trace_repo):
        trace_id = await trace_repo.record_trace(
            trace_payload={"data": "value"},
            call_kind="batch_item",
            provider="google",
            model="gemini-2.5-pro",
            workflow="prefetch",
            transport_requested="batch",
            transport_actual="batch",
            schema_name="LearningUnitOutput",
            run_kind="top_up_round",
            run_id=42,
            stage_key="unit_generate:ostaa:ostaa",
            attempt_no=2,
            custom_id="unit:ostaa:ostaa",
            batch_job_name="projects/123/batchJobs/456",
            trace_group_id="group-abc",
            error_text="",
        )

        entry = await trace_repo.get_trace_entry(trace_id)
        assert entry["workflow"] == "prefetch"
        assert entry["run_id"] == 42
        assert entry["stage_key"] == "unit_generate:ostaa:ostaa"
        assert entry["attempt_no"] == 2
        assert entry["custom_id"] == "unit:ostaa:ostaa"
        assert entry["batch_job_name"] == "projects/123/batchJobs/456"
        assert entry["trace_group_id"] == "group-abc"

    async def test_record_indexes_prompt_and_isolated_provider_attempt(self, trace_repo):
        fingerprint = "a" * 64
        content_hash = "b" * 64
        schema_hash = "c" * 64

        trace_id = await trace_repo.record_trace(
            trace_payload={"data": "value"},
            call_kind="online_call",
            provider="codex",
            model="gpt-5.6-sol",
            schema_name="LearningUnitOutput",
            prompt_task_id="learning_unit_generation",
            prompt_version="1.0.0",
            prompt_fingerprint=fingerprint,
            prompt_content_hash=content_hash,
            schema_hash=schema_hash,
            provider_attempt_id="attempt-1",
            provider_attempt_no=2,
            provider_outcome="completed",
            thread_id="thread-1",
            thread_role="generator",
            tool_attestation="passed",
            sdk_version="0.147.0",
            runtime_version="0.147.0",
            cleanup_status="archived",
        )

        entry = await trace_repo.get_trace_entry(trace_id)
        assert entry is not None
        assert entry["prompt_task_id"] == "learning_unit_generation"
        assert entry["prompt_version"] == "1.0.0"
        assert entry["prompt_fingerprint"] == fingerprint
        assert entry["prompt_content_hash"] == content_hash
        assert entry["schema_hash"] == schema_hash
        assert entry["provider_attempt_id"] == "attempt-1"
        assert entry["provider_attempt_no"] == 2
        assert entry["provider_outcome"] == "completed"
        assert entry["thread_id"] == "thread-1"
        assert entry["thread_role"] == "generator"
        assert entry["tool_attestation"] == "passed"
        assert entry["sdk_version"] == "0.147.0"
        assert entry["runtime_version"] == "0.147.0"
        assert entry["cleanup_status"] == "archived"

        duplicate_id = await trace_repo.record_trace(
            trace_payload={"replacement": True},
            call_kind="online_call",
            provider="codex",
            provider_attempt_id="attempt-1",
        )
        assert duplicate_id == trace_id
        assert len(await trace_repo.list_traces()) == 1

    async def test_record_trace_does_not_mutate_input_payload(self, trace_repo):
        payload = {
            "request": {"prompt": "hello"},
            "context": {"existing": "keep"},
        }
        original_context = payload["context"].copy()

        trace_id = await trace_repo.record_trace(
            trace_payload=payload,
            call_kind="online_call",
            provider="openai",
            run_id=42,
            stage_key="feedback",
        )

        assert payload == {
            "request": {"prompt": "hello"},
            "context": original_context,
        }
        content = await trace_repo.read_trace_file(trace_id)
        assert content is not None
        assert content["context"] == {
            "existing": "keep",
            "run_id": 42,
            "stage_key": "feedback",
        }
        assert content["trace_id"] == trace_id
        assert "created_at" in content


@pytest.mark.asyncio
class TestReadTraceFile:
    async def test_read_back_trace_file(self, trace_repo):
        original_payload = {"request": {"prompt": "hello"}, "response": {"text": "world"}}
        trace_id = await trace_repo.record_trace(
            trace_payload=original_payload.copy(),
            call_kind="online_call",
            provider="openai",
        )

        content = await trace_repo.read_trace_file(trace_id)
        assert content is not None
        assert content["request"]["prompt"] == "hello"
        assert content["response"]["text"] == "world"
        assert content["trace_id"] == trace_id

    async def test_read_nonexistent_trace_returns_none(self, trace_repo):
        result = await trace_repo.read_trace_file("nonexistent_id")
        assert result is None


@pytest.mark.asyncio
class TestListTraces:
    async def test_list_by_workflow(self, trace_repo):
        await trace_repo.record_trace(
            trace_payload={}, call_kind="online_call", provider="openai", workflow="prefetch"
        )
        await trace_repo.record_trace(
            trace_payload={},
            call_kind="online_call",
            provider="openai",
            workflow="session_feedback",
        )

        prefetch_traces = await trace_repo.list_traces(workflow="prefetch")
        assert len(prefetch_traces) == 1
        assert prefetch_traces[0]["workflow"] == "prefetch"

    async def test_list_by_run_id(self, trace_repo):
        await trace_repo.record_trace(
            trace_payload={}, call_kind="online_call", provider="openai", run_id=10
        )
        await trace_repo.record_trace(
            trace_payload={}, call_kind="online_call", provider="openai", run_id=20
        )

        traces = await trace_repo.list_traces(run_id=10)
        assert len(traces) == 1
        assert traces[0]["run_id"] == 10

    async def test_list_by_trace_group_id(self, trace_repo):
        await trace_repo.record_trace(
            trace_payload={},
            call_kind="batch_item",
            provider="google",
            trace_group_id="grp-1",
        )
        await trace_repo.record_trace(
            trace_payload={},
            call_kind="batch_item",
            provider="google",
            trace_group_id="grp-1",
        )
        await trace_repo.record_trace(
            trace_payload={},
            call_kind="batch_item",
            provider="google",
            trace_group_id="grp-2",
        )

        traces = await trace_repo.list_traces(trace_group_id="grp-1")
        assert len(traces) == 2

    async def test_list_respects_limit(self, trace_repo):
        for _ in range(5):
            await trace_repo.record_trace(
                trace_payload={}, call_kind="online_call", provider="openai"
            )

        traces = await trace_repo.list_traces(limit=3)
        assert len(traces) == 3

    async def test_list_returns_newest_first(self, trace_repo):
        id1 = await trace_repo.record_trace(
            trace_payload={}, call_kind="online_call", provider="openai"
        )
        id2 = await trace_repo.record_trace(
            trace_payload={}, call_kind="online_call", provider="openai"
        )

        traces = await trace_repo.list_traces()
        assert traces[0]["trace_id"] == id2
        assert traces[1]["trace_id"] == id1


@pytest.mark.asyncio
class TestGetTraceEntry:
    async def test_nonexistent_returns_none(self, trace_repo):
        result = await trace_repo.get_trace_entry("does_not_exist")
        assert result is None
