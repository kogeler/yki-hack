"""Unit tests for the isolated Codex SDK LLM adapter."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openai_codex import ApprovalMode, Sandbox
from openai_codex.errors import TransportClosedError
from openai_codex.types import ReasoningEffort
from pydantic import BaseModel

import yki.llm.codex_client as codex_client_module
from yki.llm.client import LLMAttemptOutcome, LLMTerminalError
from yki.llm.codex_client import CodexLLMClient
from yki.llm.prompt_spec import PromptSpec, strict_schema_hash
from yki.llm.thread_scope import LLMThreadAttemptRecord, LLMThreadScope


class _Output(BaseModel):
    answer: str


class _Input(BaseModel):
    value: str


def _request(value: str = "user") -> str:
    return _Input(value=value).model_dump_json()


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


def _prompt_spec(
    policy: str = "system rules",
    *,
    task_id: str = "test_generation",
    role: str = "generator",
) -> PromptSpec:
    return PromptSpec(
        task_id=task_id,
        role=role,  # type: ignore[arg-type]
        semantic_version="1.0.0",
        policy_text=policy,
        input_schema=_Input,
        output_schema_name=_Output.__name__,
        schema_hash=strict_schema_hash(_Output),
    )


def _turn_result(
    turn_id: str,
    text: str | None,
    *,
    status: str = "completed",
    item_types: tuple[str, ...] = ("agentMessage",),
    error: object | None = None,
):
    usage = SimpleNamespace(
        last=SimpleNamespace(
            input_tokens=11,
            output_tokens=7,
            total_tokens=18,
            cached_input_tokens=3,
            reasoning_output_tokens=2,
        )
    )
    return SimpleNamespace(
        id=turn_id,
        status=SimpleNamespace(value=status),
        error=error,
        final_response=text,
        items=[SimpleNamespace(type=item_type) for item_type in item_types],
        usage=usage,
    )


class _Thread:
    def __init__(self, thread_id: str, response: object | None = None) -> None:
        self.id = thread_id
        self.response = response or _turn_result(f"turn-{thread_id}", '{"answer":"ok"}')
        self.calls: list[tuple[object, dict[str, object]]] = []
        self.run_started = asyncio.Event()
        self.release_run: asyncio.Event | None = None

    async def run(self, input_value, **kwargs):
        self.calls.append((input_value, kwargs))
        self.run_started.set()
        if self.release_run is not None:
            await self.release_run.wait()
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class _Codex:
    def __init__(self, threads: list[_Thread] | None = None) -> None:
        self.threads = list(threads or [])
        self.start_calls: list[dict[str, object]] = []
        self.resume_calls: list[object] = []
        self.archived: list[str] = []
        self.archive_errors: set[str] = set()
        self.archive_exceptions: dict[str, BaseException] = {}
        self.closed = False

    async def thread_start(self, **kwargs):
        self.start_calls.append(kwargs)
        return self.threads.pop(0)

    async def thread_resume(self, *args, **kwargs):
        self.resume_calls.append((args, kwargs))
        raise AssertionError("isolated Codex calls must never resume a thread")

    async def thread_archive(self, thread_id: str):
        if thread_id in self.archive_exceptions:
            raise self.archive_exceptions[thread_id]
        if thread_id in self.archive_errors:
            raise RuntimeError("archive failed")
        self.archived.append(thread_id)

    async def close(self):
        self.closed = True


class _Store:
    def __init__(self) -> None:
        self.created: list[dict[str, object]] = []
        self.finalized: list[dict[str, object]] = []
        self.feedback_records: list[LLMThreadAttemptRecord] = []
        self.deleted = 0
        self.marked_archived: list[str] = []

    async def create_llm_provider_thread_attempt(self, provider: str, **kwargs) -> None:
        assert provider == "codex"
        self.created.append(dict(kwargs))

    async def finalize_llm_provider_thread_attempt(self, provider: str, **kwargs) -> None:
        assert provider == "codex"
        self.finalized.append(dict(kwargs))

    async def list_llm_provider_thread_attempts(
        self,
        provider: str,
        *,
        user_id: int | None = None,
    ) -> list[LLMThreadAttemptRecord]:
        assert provider == "codex"
        assert user_id == 111
        return list(self.feedback_records)

    async def mark_llm_provider_thread_attempt_archived(
        self,
        provider: str,
        *,
        provider_attempt_id: str,
    ) -> None:
        assert provider == "codex"
        self.marked_archived.append(provider_attempt_id)

    async def delete_archived_llm_provider_feedback_attempts(
        self,
        provider: str,
        *,
        user_id: int,
    ) -> int:
        assert provider == "codex"
        assert user_id == 111
        return self.deleted


class _TraceSink:
    def __init__(self) -> None:
        self.clear_calls = 0
        self.record_online_call = AsyncMock()

    def clear_last_trace_id(self) -> None:
        self.clear_calls += 1


def _client(
    threads: list[_Thread],
    *,
    store: _Store | None = None,
    trace: _TraceSink | None = None,
) -> tuple[CodexLLMClient, _Codex, _Store]:
    codex = _Codex(threads)
    actual_store = store or _Store()
    return (
        CodexLLMClient(
            thread_store=actual_store,
            model="gpt-5.6-sol",
            trace_sink=trace,
            codex_factory=lambda: codex,
        ),
        codex,
        actual_store,
    )


def test_configured_codex_home_is_passed_to_sdk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    codex_home = tmp_path / "data" / "codex"
    captured_configs: list[object] = []

    class _ConfiguredCodex:
        def __init__(self, config=None) -> None:
            captured_configs.append(config)

    monkeypatch.setattr(codex_client_module, "AsyncCodex", _ConfiguredCodex)
    client = CodexLLMClient(thread_store=_Store(), codex_home_dir=codex_home)

    client._codex_client()

    assert len(captured_configs) == 1
    assert captured_configs[0].env == {"CODEX_HOME": str(codex_home.resolve())}


def test_codex_capabilities_describe_isolated_advisory_runtime():
    client = CodexLLMClient(thread_store=_Store())

    assert client.capabilities.native_developer_instructions is True
    assert client.capabilities.strict_structured_output is True
    assert client.capabilities.output_token_limit == "advisory"
    assert client.capabilities.explicit_response_chaining is False
    assert client.capabilities.implicit_thread_history is False
    assert client.capabilities.prompt_cache_key == "ignored"
    assert client.capabilities.tool_disablement is False
    assert client.capabilities.turn_item_attestation is True
    assert client.capabilities.thread_archiving is True


@pytest.mark.asyncio
async def test_codex_requires_scope_and_matching_prompt_spec():
    client = CodexLLMClient(thread_store=_Store())
    spec = _prompt_spec()

    with pytest.raises(ValueError, match="explicit thread_scope"):
        await client.generate(
            "system rules", _request(), _Output, max_tokens=128, prompt_spec=spec
        )
    with pytest.raises(ValueError, match="explicit PromptSpec"):
        await client.generate(
            "system rules", _request(), _Output, max_tokens=128, thread_scope=CONTENT_SCOPE
        )
    with pytest.raises(ValueError, match="does not match"):
        await client.generate(
            "different policy",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )


@pytest.mark.asyncio
async def test_fresh_thread_uses_developer_authority_and_canonical_data_envelope():
    thread = _Thread("fresh")
    trace = _TraceSink()
    client, codex, store = _client([thread], trace=trace)
    spec = _prompt_spec()

    parsed, response_id = await client.generate(
        "system rules",
        _request("user data"),
        _Output,
        max_tokens=512,
        effort="high",
        previous_response_id="ignored-response",
        prompt_cache_key="ignored-cache",
        thread_scope=CONTENT_SCOPE,
        prompt_spec=spec,
    )

    assert parsed == _Output(answer="ok")
    assert response_id == "turn-fresh"
    assert codex.resume_calls == []
    assert codex.archived == ["fresh"]
    start = codex.start_calls[0]
    assert start["developer_instructions"] == spec.developer_instructions
    assert "system rules" in start["developer_instructions"]
    assert start["ephemeral"] is False
    assert start["approval_mode"] is ApprovalMode.deny_all
    assert start["config"] == {"web_search": "disabled"}
    assert start["sandbox"] is Sandbox.read_only

    turn_json, turn_kwargs = thread.calls[0]
    envelope = json.loads(turn_json)
    assert envelope == {
        "input_contract": "typed_task_json_v1",
        "output_budget_hint_tokens": 512,
        "payload": {"value": "user data"},
        "prompt_fingerprint": spec.fingerprint,
        "prompt_version": "1.0.0",
        "task_id": "test_generation",
    }
    assert "system rules" not in turn_json
    assert turn_kwargs["effort"] is ReasoningEffort.high
    assert turn_kwargs["approval_mode"] is ApprovalMode.deny_all
    assert turn_kwargs["sandbox"] is Sandbox.read_only
    assert store.created[0]["thread_id"] == "fresh"
    assert store.created[0]["prompt_fingerprint"] == spec.fingerprint
    assert store.finalized[0]["outcome"] == "completed"
    assert store.finalized[0]["cleanup_error"] == ""

    totals = client.token_usage_totals()
    assert totals.requests_with_usage == 1
    assert totals.online_requests == 1
    assert totals.total_tokens == 18
    trace.record_online_call.assert_awaited_once()
    traced = trace.record_online_call.await_args.kwargs
    assert traced["prompt_fingerprint"] == spec.fingerprint
    assert traced["provider_outcome"] == "completed"
    assert traced["tool_attestation"] == "passed"
    assert traced["cleanup_status"] == "archived"
    assert traced["provider_payload"]["previous_response_id_behavior"] == "ignored"
    assert traced["provider_payload"]["thread_config"] == {"web_search": "disabled"}


@pytest.mark.asyncio
async def test_same_scope_calls_use_distinct_threads_and_can_run_in_parallel():
    release = asyncio.Event()
    first = _Thread("one", _turn_result("turn-one", '{"answer":"one"}'))
    second = _Thread("two", _turn_result("turn-two", '{"answer":"two"}'))
    first.release_run = release
    second.release_run = release
    client, codex, store = _client([first, second])
    spec = _prompt_spec()

    calls = [
        asyncio.create_task(
            client.generate(
                "system rules",
                _request(value),
                _Output,
                max_tokens=128,
                thread_scope=CONTENT_SCOPE,
                prompt_spec=spec,
            )
        )
        for value in ("one", "two")
    ]
    await asyncio.wait_for(
        asyncio.gather(first.run_started.wait(), second.run_started.wait()),
        timeout=1,
    )
    release.set()
    results = await asyncio.gather(*calls)

    assert {result[0].answer for result in results} == {"one", "two"}
    assert {record["thread_id"] for record in store.created} == {"one", "two"}
    assert set(codex.archived) == {"one", "two"}
    assert codex.resume_calls == []


@pytest.mark.asyncio
async def test_schema_retry_is_traced_and_runs_in_a_fresh_thread():
    bad = _Thread("bad", _turn_result("turn-bad", "not-json"))
    good = _Thread("good", _turn_result("turn-good", '{"answer":"fixed"}'))
    trace = _TraceSink()
    client, codex, store = _client([bad, good], trace=trace)
    spec = _prompt_spec()

    parsed, response_id = await client.generate(
        "system rules",
        _request(),
        _Output,
        max_tokens=128,
        thread_scope=CONTENT_SCOPE,
        prompt_spec=spec,
    )

    assert parsed.answer == "fixed"
    assert response_id == "turn-good"
    assert [record["thread_id"] for record in store.created] == ["bad", "good"]
    assert [record["outcome"] for record in store.finalized] == [
        "schema_invalid",
        "completed",
    ]
    assert codex.archived == ["bad", "good"]
    assert trace.record_online_call.await_count == 2
    first_trace = trace.record_online_call.await_args_list[0].kwargs
    second_trace = trace.record_online_call.await_args_list[1].kwargs
    assert first_trace["provider_outcome"] == "schema_invalid"
    assert first_trace["response_payload"]["retry_decision"] == "fresh_thread"
    assert second_trace["provider_outcome"] == "completed"
    assert client.token_usage_totals().transient_json_retries == 1


@pytest.mark.asyncio
async def test_transient_provider_retry_uses_a_fresh_thread():
    failed = _Thread("closed", TransportClosedError("closed"))
    good = _Thread("new", _turn_result("turn-new", '{"answer":"ok"}'))
    codex_instances = [_Codex([failed]), _Codex([good])]
    store = _Store()
    client = CodexLLMClient(
        thread_store=store,
        codex_factory=lambda: codex_instances.pop(0),
    )
    spec = _prompt_spec()

    parsed, _ = await client.generate(
        "system rules",
        _request(),
        _Output,
        max_tokens=128,
        thread_scope=CONTENT_SCOPE,
        prompt_spec=spec,
    )

    assert parsed.answer == "ok"
    assert [record["thread_id"] for record in store.created] == ["closed", "new"]
    assert [record["outcome"] for record in store.finalized] == [
        "provider_error",
        "completed",
    ]
    assert client.token_usage_totals().transient_api_retries == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        (_turn_result("turn-interrupted", None, status="interrupted"), "incomplete"),
        (
            _turn_result(
                "turn-tool",
                '{"answer":"unsafe"}',
                item_types=("agentMessage", "commandExecution"),
            ),
            "policy_violation",
        ),
        (
            _turn_result(
                "turn-unknown",
                '{"answer":"unsafe"}',
                item_types=("agentMessage", "plan"),
            ),
            "policy_violation",
        ),
        (
            _turn_result(
                "turn-empty-items",
                '{"answer":"unattested"}',
                item_types=(),
            ),
            "policy_violation",
        ),
    ],
)
async def test_noncompleted_or_unattestable_turns_fail_closed(result, outcome):
    client, codex, store = _client([_Thread("terminal", result)])
    spec = _prompt_spec()

    with pytest.raises(LLMTerminalError) as error:
        await client.generate(
            "system rules",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )

    assert error.value.outcome.value == outcome
    assert store.finalized[0]["outcome"] == outcome
    assert codex.archived == ["terminal"]


@pytest.mark.asyncio
async def test_archive_failure_fails_closed_and_does_not_reuse_thread():
    thread = _Thread("archive-failure")
    client, codex, store = _client([thread])
    codex.archive_errors.add("archive-failure")
    spec = _prompt_spec()

    with pytest.raises(LLMTerminalError, match="Could not archive Codex attempt") as error:
        await client.generate(
            "system rules",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )

    assert error.value.outcome is LLMAttemptOutcome.PROVIDER_ERROR
    assert error.value.retryable is False
    assert store.finalized[0]["lifecycle_state"] == "failed"
    assert store.finalized[0]["outcome"] == "provider_error"
    assert store.finalized[0]["cleanup_error"] == "RuntimeError: archive failed"
    assert codex.archived == []


@pytest.mark.asyncio
async def test_lifecycle_finalization_failure_withholds_archived_output():
    class _FinalizeFailingStore(_Store):
        async def finalize_llm_provider_thread_attempt(
            self,
            provider: str,
            **kwargs,
        ) -> None:
            raise RuntimeError("service DB finalize unavailable")

    trace = _TraceSink()
    client, codex, store = _client(
        [_Thread("finalize-failure")],
        store=_FinalizeFailingStore(),
        trace=trace,
    )
    spec = _prompt_spec()

    with pytest.raises(LLMTerminalError, match="Could not finalize Codex attempt audit") as error:
        await client.generate(
            "system rules",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )

    assert error.value.outcome is LLMAttemptOutcome.PROVIDER_ERROR
    assert error.value.retryable is False
    assert store.created[0]["thread_id"] == "finalize-failure"
    assert codex.archived == ["finalize-failure"]
    traced = trace.record_online_call.await_args.kwargs
    assert traced["provider_outcome"] == "provider_error"
    assert traced["cleanup_status"] == "archived"
    assert traced["parsed_output"] is None


@pytest.mark.asyncio
async def test_thread_is_archived_when_attempt_persistence_fails():
    class _FailingStore(_Store):
        async def create_llm_provider_thread_attempt(self, provider: str, **kwargs) -> None:
            raise RuntimeError("service DB unavailable")

    trace = _TraceSink()
    client, codex, _store = _client([_Thread("unpublished")], store=_FailingStore(), trace=trace)
    spec = _prompt_spec()

    with pytest.raises(LLMTerminalError, match="service DB unavailable") as error:
        await client.generate(
            "system rules",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )

    assert error.value.outcome is LLMAttemptOutcome.PROVIDER_ERROR
    assert codex.archived == ["unpublished"]
    trace.record_online_call.assert_awaited_once()


@pytest.mark.asyncio
async def test_reset_retains_failed_archive_mapping_for_a_later_retry():
    store = _Store()
    store.deleted = 1
    store.feedback_records = [
        LLMThreadAttemptRecord(
            provider_attempt_id=f"attempt-{index}",
            provider="codex",
            thread_scope=FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
            prompt_fingerprint="a" * 64,
            model="gpt-5.6-sol",
            thread_id=thread_id,
            lifecycle_state="completed",
        )
        for index, thread_id in enumerate(("feedback-one", "feedback-two"), start=1)
    ]
    client, codex, _ = _client([], store=store)
    codex.archive_errors.add("feedback-two")

    result = await client.clear_user_thread_state(111)

    assert result.mapped_threads == 2
    assert result.archived_threads == 1
    assert result.deleted_mappings == 1
    assert result.complete is False
    assert len(result.archive_failures) == 1
    assert codex.archived == ["feedback-one"]
    assert store.marked_archived == ["attempt-1"]


@pytest.mark.asyncio
async def test_reset_reopens_transport_after_archive_transport_closure():
    store = _Store()
    store.deleted = 1
    store.feedback_records = [
        LLMThreadAttemptRecord(
            provider_attempt_id=f"attempt-{index}",
            provider="codex",
            thread_scope=FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
            prompt_fingerprint="a" * 64,
            model="gpt-5.6-sol",
            thread_id=thread_id,
            lifecycle_state="completed",
        )
        for index, thread_id in enumerate(("feedback-one", "feedback-two"), start=1)
    ]
    closed_transport = _Codex()
    closed_transport.archive_exceptions["feedback-one"] = TransportClosedError("closed")
    replacement_transport = _Codex()
    transports = [closed_transport, replacement_transport]
    client = CodexLLMClient(
        thread_store=store,
        codex_factory=lambda: transports.pop(0),
    )

    result = await client.clear_user_thread_state(111)

    assert result.complete is False
    assert len(result.archive_failures) == 1
    assert result.archived_threads == 1
    assert closed_transport.closed is True
    assert replacement_transport.archived == ["feedback-two"]
    assert store.marked_archived == ["attempt-2"]


@pytest.mark.asyncio
async def test_reset_does_not_rearchive_attempts_already_archived_by_normal_cleanup():
    store = _Store()
    store.deleted = 1
    store.feedback_records = [
        LLMThreadAttemptRecord(
            provider_attempt_id="attempt-1",
            provider="codex",
            thread_scope=FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
            prompt_fingerprint="a" * 64,
            model="gpt-5.6-sol",
            thread_id="feedback-one",
            lifecycle_state="completed",
            outcome="completed",
            archived_at="2026-08-25 12:00:00",
        )
    ]
    client, codex, _ = _client([], store=store)

    result = await client.clear_user_thread_state(111)

    assert result.complete is True
    assert result.archived_threads == 1
    assert codex.archived == []
    assert store.marked_archived == []


@pytest.mark.asyncio
async def test_close_closes_sdk_transport():
    client, codex, _ = _client([])
    client._codex_client()

    await client.close()

    assert codex.closed is True


@pytest.mark.asyncio
async def test_close_drains_in_flight_generation_before_closing_transport():
    release = asyncio.Event()
    thread = _Thread("in-flight")
    thread.release_run = release
    client, codex, _ = _client([thread])
    spec = _prompt_spec()
    generation = asyncio.create_task(
        client.generate(
            "system rules",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )
    )
    await asyncio.wait_for(thread.run_started.wait(), timeout=1)

    close = asyncio.create_task(client.close())
    await asyncio.sleep(0)

    assert close.done() is False
    assert codex.closed is False

    release.set()
    parsed, _response_id = await asyncio.wait_for(generation, timeout=1)
    await asyncio.wait_for(close, timeout=1)

    assert parsed.answer == "ok"
    assert codex.archived == ["in-flight"]
    assert codex.closed is True
    with pytest.raises(RuntimeError, match="closed"):
        await client.generate(
            "system rules",
            _request(),
            _Output,
            max_tokens=128,
            thread_scope=CONTENT_SCOPE,
            prompt_spec=spec,
        )


@pytest.mark.asyncio
async def test_close_drains_in_flight_user_cleanup_and_prevents_transport_reopen():
    list_started = asyncio.Event()
    release_list = asyncio.Event()

    class _BlockingStore(_Store):
        async def list_llm_provider_thread_attempts(
            self,
            provider: str,
            *,
            user_id: int | None = None,
        ) -> list[LLMThreadAttemptRecord]:
            list_started.set()
            await release_list.wait()
            return await super().list_llm_provider_thread_attempts(
                provider,
                user_id=user_id,
            )

    store = _BlockingStore()
    store.feedback_records = [
        LLMThreadAttemptRecord(
            provider_attempt_id="attempt-reset",
            provider="codex",
            thread_scope=FEEDBACK_SCOPE,
            task_id="learner_feedback",
            task_role="feedback",
            prompt_fingerprint="a" * 64,
            model="gpt-5.6-sol",
            thread_id="feedback-reset",
            lifecycle_state="failed",
        )
    ]
    store.deleted = 1
    client, codex, _ = _client([], store=store)
    cleanup = asyncio.create_task(client.clear_user_thread_state(111))
    await list_started.wait()
    closing = asyncio.create_task(client.close())
    await asyncio.sleep(0)

    assert codex.closed is False
    release_list.set()
    assert (await cleanup).complete is True
    await closing

    assert codex.archived == ["feedback-reset"]
    assert codex.closed is True
    with pytest.raises(RuntimeError, match="closed"):
        await client.clear_user_thread_state(111)
