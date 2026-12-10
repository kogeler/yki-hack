"""Tests for BatchLLMCollector and FakeBatchCollector."""

from __future__ import annotations

import hashlib
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from google.genai import types as genai_types
from openai.lib._pydantic import to_strict_json_schema

from tests.llm_support import (
    make_gradation_assessment,
    make_learning_unit,
    make_topic_seeds,
)
from yki.adapters.fake import FakeBatchCollector, FakeLLMClient
from yki.db.llm_trace_repo import LLMTraceRepo
from yki.llm.batch_collector import (
    BatchJobTerminalError,
    BatchLLMCollector,
    BatchRequest,
    BatchResult,
    BatchTerminalError,
)
from yki.llm.client import GOOGLE_REASONING_EFFORT_TO_THINKING_BUDGET, LLMTokenUsageTotals
from yki.llm.prompts import (
    build_generate_unit_user_prompt,
    build_topic_seeds_user_prompt,
    build_validate_unit_user_prompt,
)
from yki.llm.prompt_spec import LEARNING_UNIT_GENERATION, get_prompt_spec
from yki.llm.schemas import (
    LearningUnitOutput,
    LemmaFormsOutput,
    TopicSeedsOutput,
    UnitValidationOutput,
)
from yki.llm.trace_sink import (
    CALL_KIND_BATCH_ITEM,
    CALL_KIND_BATCH_JOB,
    LLMTraceSink,
    bind_trace_context,
)


class TestBatchResult:
    def test_success_result(self) -> None:
        seeds = make_topic_seeds("hei", "moi")
        result = BatchResult(custom_id="req-1", parsed=seeds)
        assert result.custom_id == "req-1"
        assert result.parsed is seeds
        assert result.error is None

    def test_error_result(self) -> None:
        result = BatchResult(custom_id="req-2", error="quota exceeded")
        assert result.custom_id == "req-2"
        assert result.parsed is None
        assert result.error == "quota exceeded"


class TestBuildJsonl:
    def test_single_request_format(self) -> None:
        req = BatchRequest(
            custom_id="test-1",
            model="gemini-3.1-pro-preview",
            system_prompt="You are a teacher.",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=1024,
        )
        collector = _make_collector()
        payload = collector._build_request_payload(req)
        jsonl = collector._build_jsonl([payload])
        lines = [line for line in jsonl.strip().split("\n") if line.strip()]
        assert len(lines) == 1

        entry = json.loads(lines[0])
        request = entry["request"]
        assert request["contents"] == [{"role": "user", "parts": [{"text": "Generate seeds."}]}]
        assert request["systemInstruction"] == {"parts": [{"text": "You are a teacher."}]}
        assert request["generationConfig"]["maxOutputTokens"] == 1024
        assert request["generationConfig"]["responseMimeType"] == "application/json"
        assert "responseJsonSchema" in request["generationConfig"]
        assert "custom_id" not in entry

    def test_reasoning_effort_maps_to_thinking_config(self) -> None:
        req = BatchRequest(
            custom_id="test-1",
            model="gemini-3.1-pro-preview",
            system_prompt="You are a teacher.",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=1024,
            reasoning_effort="high",
        )
        collector = _make_collector()

        payload = collector._build_request_payload(req)

        assert payload["request"]["generationConfig"]["thinkingConfig"] == {
            "thinkingBudget": GOOGLE_REASONING_EFFORT_TO_THINKING_BUDGET["high"]
        }

    def test_unknown_reasoning_effort_is_rejected_in_batch_payload(self) -> None:
        req = BatchRequest(
            custom_id="test-invalid-effort",
            model="gemini-2.5-pro",
            system_prompt="You are a teacher.",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=1024,
            reasoning_effort="xhigh",
        )

        with pytest.raises(ValueError, match="Unsupported Google reasoning effort"):
            BatchLLMCollector._build_request_payload(req)

    def test_multiple_requests(self) -> None:
        requests = [
            BatchRequest(
                custom_id=f"req-{i}",
                model="gemini-3.1-pro-preview",
                system_prompt="system",
                user_prompt=f"prompt {i}",
                schema=TopicSeedsOutput,
                max_tokens=512,
            )
            for i in range(5)
        ]
        collector = _make_collector()
        payloads = [collector._build_request_payload(req) for req in requests]
        jsonl = collector._build_jsonl(payloads)
        lines = [line for line in jsonl.strip().split("\n") if line.strip()]
        assert len(lines) == 5
        prompts = [
            json.loads(line)["request"]["contents"][0]["parts"][0]["text"] for line in lines
        ]
        assert prompts == ["prompt 0", "prompt 1", "prompt 2", "prompt 3", "prompt 4"]

    def test_nested_schema_is_inlined_for_vertex_batch(self) -> None:
        req = BatchRequest(
            custom_id="forms-1",
            model="gemini-3.1-pro-preview",
            system_prompt="You are a teacher.",
            user_prompt="Generate forms.",
            schema=LemmaFormsOutput,
            max_tokens=1024,
        )
        collector = _make_collector()

        payload = collector._build_request_payload(req)

        response_schema = payload["request"]["generationConfig"]["responseJsonSchema"]
        serialized = json.dumps(response_schema, ensure_ascii=False)
        assert '"$ref"' not in serialized
        assert '"$defs"' not in serialized
        assert response_schema["title"] == "LemmaFormsOutput"
        slot_schema = response_schema["properties"]["slot_results"]["items"]
        assert slot_schema["title"] == "LemmaSlotResult"
        variant_schema = slot_schema["properties"]["variants"]["items"]
        assert variant_schema["title"] == "LemmaFormVariant"
        assert "form_fi" in variant_schema["properties"]

    def test_response_schema_is_inlined_exact_prompt_spec_strict_schema(self) -> None:
        req = BatchRequest(
            custom_id="strict-unit",
            model="gemini-3.1-pro-preview",
            system_prompt="You are a teacher.",
            user_prompt="Generate one unit.",
            schema=LearningUnitOutput,
            max_tokens=2048,
        )

        payload = BatchLLMCollector._build_request_payload(req)
        response_schema = payload["request"]["generationConfig"]["responseJsonSchema"]
        strict_schema = to_strict_json_schema(LearningUnitOutput)

        assert response_schema == BatchLLMCollector._inline_response_json_schema(strict_schema)
        canonical_strict_schema = json.dumps(
            strict_schema,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        assert (
            hashlib.sha256(canonical_strict_schema.encode("utf-8")).hexdigest()
            == get_prompt_spec(LEARNING_UNIT_GENERATION).schema_hash
        )

    def test_response_schema_requires_every_declared_object_property(self) -> None:
        req = BatchRequest(
            custom_id="strict-forms",
            model="gemini-3.1-pro-preview",
            system_prompt="You are a teacher.",
            user_prompt="Generate forms.",
            schema=LemmaFormsOutput,
            max_tokens=2048,
        )

        payload = BatchLLMCollector._build_request_payload(req)
        response_schema = payload["request"]["generationConfig"]["responseJsonSchema"]

        def assert_closed_and_required(node: object) -> None:
            if isinstance(node, list):
                for item in node:
                    assert_closed_and_required(item)
                return
            if not isinstance(node, dict):
                return
            properties = node.get("properties")
            if isinstance(properties, dict):
                assert node.get("additionalProperties") is False
                assert set(node.get("required", [])) == set(properties)
            for value in node.values():
                assert_closed_and_required(value)

        assert_closed_and_required(response_schema)
        assert "$ref" not in json.dumps(response_schema, ensure_ascii=False)

        unit_payload = BatchLLMCollector._build_request_payload(
            BatchRequest(
                custom_id="strict-hints",
                model="gemini-3.1-pro-preview",
                system_prompt="You are a teacher.",
                user_prompt="Generate one unit.",
                schema=LearningUnitOutput,
                max_tokens=2048,
            )
        )
        unit_schema = unit_payload["request"]["generationConfig"]["responseJsonSchema"]
        assert "hints" in unit_schema["required"]

    def test_cyclic_ref_raises(self) -> None:
        """Cyclic $ref in schema must raise ValueError, not infinite loop."""
        schema = {
            "$defs": {
                "Node": {
                    "type": "object",
                    "properties": {
                        "child": {"$ref": "#/$defs/Node"},
                    },
                },
            },
            "type": "object",
            "properties": {
                "root": {"$ref": "#/$defs/Node"},
            },
        }
        with pytest.raises(ValueError, match="Cyclic schema"):
            BatchLLMCollector._inline_response_json_schema(schema)

    def test_empty_defs_handled(self) -> None:
        """Schema with empty $defs should be inlined without error."""
        schema = {
            "$defs": {},
            "type": "object",
            "properties": {
                "name": {"type": "string"},
            },
        }
        result = BatchLLMCollector._inline_response_json_schema(schema)
        assert "$defs" not in result
        assert result["properties"]["name"] == {"type": "string"}


class TestRequestFingerprint:
    def test_request_fingerprint_is_opaque_digest(self) -> None:
        collector = _make_collector()
        first_request = BatchRequest(
            custom_id="req-fingerprint-1",
            model="gemini",
            system_prompt="SYSTEM-FP-MARKER",
            user_prompt="USER-FP-MARKER",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        second_request = BatchRequest(
            custom_id="req-fingerprint-2",
            model="gemini",
            system_prompt="SYSTEM-FP-MARKER",
            user_prompt="USER-FP-MARKER-CHANGED",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )

        first_payload = collector._build_request_payload(first_request)
        second_payload = collector._build_request_payload(second_request)
        canonical_first_payload = json.dumps(
            first_payload["request"],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

        fingerprint = collector._request_fingerprint(first_payload["request"])
        same_fingerprint = collector._request_fingerprint(first_payload["request"])
        changed_fingerprint = collector._request_fingerprint(second_payload["request"])

        assert fingerprint == same_fingerprint
        assert fingerprint != changed_fingerprint
        assert fingerprint != canonical_first_payload
        assert "SYSTEM-FP-MARKER" not in fingerprint
        assert "USER-FP-MARKER" not in fingerprint
        assert len(fingerprint) < len(canonical_first_payload)


class TestParseResults:
    def test_success_parsing(self) -> None:
        seeds = make_topic_seeds("hei", "moi", "terve")
        req = BatchRequest(
            custom_id="req-1",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        collector = _make_collector()
        payload = collector._build_request_payload(req)
        lookup = collector._build_request_lookup([req], [payload])
        output_line = _output_line(payload, seeds.model_dump_json())

        results, usage = BatchLLMCollector._parse_results(output_line, lookup)

        assert "req-1" in results
        assert isinstance(results["req-1"].parsed, TopicSeedsOutput)
        assert [item.lemma for item in results["req-1"].parsed.candidates] == [
            "hei",
            "moi",
            "terve",
        ]
        assert usage.requests_with_usage == 1
        assert usage.total_tokens == 18

    def test_status_error_in_result(self) -> None:
        req = BatchRequest(
            custom_id="req-err",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        collector = _make_collector()
        payload = collector._build_request_payload(req)
        lookup = collector._build_request_lookup([req], [payload])
        output_line = json.dumps({"request": payload["request"], "status": "quota exceeded"})

        results, _ = BatchLLMCollector._parse_results(output_line, lookup)

        assert results["req-err"].parsed is None
        assert results["req-err"].error == "quota exceeded"
        assert results["req-err"].provider_status == "quota exceeded"
        assert results["req-err"].response_payload == {"status": "quota exceeded"}

    def test_invalid_json_content(self) -> None:
        req = BatchRequest(
            custom_id="req-bad",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        collector = _make_collector()
        payload = collector._build_request_payload(req)
        lookup = collector._build_request_lookup([req], [payload])
        output_line = _output_line(payload, "not valid json")

        results, _ = BatchLLMCollector._parse_results(output_line, lookup)

        assert results["req-bad"].parsed is None
        assert results["req-bad"].raw_content == "not valid json"

    def test_response_with_vertex_extra_fields_is_accepted(self) -> None:
        seeds = make_topic_seeds("kauppa", "hinta")
        req = BatchRequest(
            custom_id="req-extra",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        collector = _make_collector()
        payload = collector._build_request_payload(req)
        lookup = collector._build_request_lookup([req], [payload])
        output_line = _output_line(
            payload,
            seeds.model_dump_json(),
            response_overrides={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": seeds.model_dump_json()}],
                        },
                        "score": -1267.549615269521,
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 11,
                    "candidatesTokenCount": 7,
                    "totalTokenCount": 18,
                    "billablePromptUsage": {"textCount": 11},
                },
            },
        )

        results, usage = BatchLLMCollector._parse_results(output_line, lookup)

        assert results["req-extra"].parsed == seeds
        assert results["req-extra"].error is None
        assert usage.total_tokens == 18

    def test_unmatched_request_is_skipped_when_counts_differ(self) -> None:
        """An unmatched line with fewer lines than expected requests is a
        partial-output situation: skip it (missing_result self-healing),
        do not raise the echo-mismatch error."""
        reqs = [
            BatchRequest(
                custom_id=f"req-{index}",
                model="gemini",
                system_prompt="sys",
                user_prompt=f"Generate seeds {index}.",
                schema=TopicSeedsOutput,
                max_tokens=512,
            )
            for index in (1, 2)
        ]
        collector = _make_collector()
        payloads = [collector._build_request_payload(req) for req in reqs]
        other_payload = collector._build_request_payload(
            BatchRequest(
                custom_id="req-other",
                model="gemini",
                system_prompt="sys",
                user_prompt="Other prompt",
                schema=TopicSeedsOutput,
                max_tokens=512,
            )
        )
        lookup = collector._build_request_lookup(reqs, payloads)
        output_line = _output_line(other_payload, make_topic_seeds("x").model_dump_json())

        results, _ = BatchLLMCollector._parse_results(output_line, lookup)

        assert results == {}


class TestSubmitRequests:
    @pytest.mark.asyncio
    async def test_submit_requests_does_not_clean_gcs_artifacts(self, monkeypatch) -> None:
        """After submit_and_wait, GCS artifacts remain — cleanup is a separate CLI step."""
        gcs_client = _FakeGcsClient()
        collector = _make_collector(gcs_client=gcs_client)
        request = BatchRequest(
            custom_id="req-clean",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        payload = collector._build_request_payload(request)

        def fake_create_batch_job(*, input_gcs_uri: str, output_gcs_prefix: str):
            bucket_name, output_prefix = collector._parse_gcs_uri(output_gcs_prefix)
            bucket = gcs_client.bucket(bucket_name)
            bucket.objects[f"{output_prefix}predictions.jsonl"] = _output_line(
                payload,
                make_topic_seeds("hei").model_dump_json(),
            )
            bucket.objects[f"{output_prefix}metadata.json"] = "{}"
            return SimpleNamespace(
                name="jobs/1",
                state=genai_types.JobState.JOB_STATE_PENDING,
                completion_stats={"successful": 1},
                error=None,
            )

        monkeypatch.setattr(collector, "_create_batch_job", fake_create_batch_job)
        monkeypatch.setattr(
            collector,
            "_poll_until_done",
            AsyncMock(
                return_value=SimpleNamespace(
                    name="jobs/1",
                    state=genai_types.JobState.JOB_STATE_SUCCEEDED,
                    completion_stats={"successful": 1},
                    error=None,
                )
            ),
        )

        results = await collector.submit_requests([request])

        assert results["req-clean"].parsed == make_topic_seeds("hei")
        bucket = gcs_client.bucket("test-bucket")
        # GCS artifacts should NOT be cleaned up automatically
        assert len(bucket.objects) > 0, "GCS blobs should remain after submit_and_wait"
        assert len(bucket.deleted) == 0, "No blobs should be deleted automatically"

    @pytest.mark.asyncio
    async def test_detached_lifecycle_round_trip(self, monkeypatch) -> None:
        gcs_client = _FakeGcsClient()
        collector = _make_collector(gcs_client=gcs_client)
        request = BatchRequest(
            custom_id="req-detached",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        payload = collector._build_request_payload(request)

        def fake_create_batch_job(*, input_gcs_uri: str, output_gcs_prefix: str):
            bucket_name, output_prefix = collector._parse_gcs_uri(output_gcs_prefix)
            bucket = gcs_client.bucket(bucket_name)
            bucket.objects[f"{output_prefix}predictions.jsonl"] = _output_line(
                payload,
                make_topic_seeds("hei").model_dump_json(),
            )
            return SimpleNamespace(
                name="jobs/detached",
                state=genai_types.JobState.JOB_STATE_PENDING,
                completion_stats={"successful": 1},
                error=None,
            )

        monkeypatch.setattr(collector, "_create_batch_job", fake_create_batch_job)
        monkeypatch.setattr(
            collector,
            "_poll_until_done",
            AsyncMock(
                return_value=SimpleNamespace(
                    name="jobs/detached",
                    state=genai_types.JobState.JOB_STATE_SUCCEEDED,
                    completion_stats={"successful": 1},
                    error=None,
                )
            ),
        )

        prepared = await collector.prepare_and_upload([request])
        job_name = await collector.create_vertex_job(
            prepared.input_gcs_uri,
            prepared.output_gcs_prefix,
        )
        batch_job = await collector.poll_job(job_name)
        results, usage = await collector.download_results(
            prepared.output_gcs_prefix,
            prepared.request_lookup,
        )
        assert job_name == "jobs/detached"
        assert collector._state_value(batch_job.state) == "JOB_STATE_SUCCEEDED"
        assert results["req-detached"].parsed == make_topic_seeds("hei")
        assert usage.total_tokens == 18

    @pytest.mark.asyncio
    async def test_prepare_and_upload_records_batch_job_trace(self, tmp_path) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        collector = _make_collector()
        collector._trace_sink = sink
        request = BatchRequest(
            custom_id="req-trace",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )

        try:
            prepared = await collector.prepare_and_upload([request])

            traces = await repo.list_traces()
            assert len(traces) == 1
            assert traces[0]["call_kind"] == CALL_KIND_BATCH_JOB
            trace = await repo.read_trace_file(traces[0]["trace_id"])
            assert trace is not None
            assert trace["request"]["provider_payload"]["input_gcs_uri"] == prepared.input_gcs_uri
            assert trace["request"]["provider_payload"]["requests"][0]["custom_id"] == "req-trace"
        finally:
            await sink.close()

    @pytest.mark.asyncio
    async def test_prepare_and_upload_batch_job_trace_keeps_bound_context(self, tmp_path) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        collector = _make_collector()
        collector._trace_sink = sink
        request = BatchRequest(
            custom_id="req-context",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )

        try:
            with bind_trace_context(
                workflow="prefetch",
                run_kind="top_up_round",
                run_id=17,
                stage_key="unit_generate",
                attempt_no=1,
            ):
                prepared = await collector.prepare_and_upload([request])

            traces = await repo.list_traces(run_id=17)
            assert len(traces) == 1
            assert traces[0]["call_kind"] == CALL_KIND_BATCH_JOB
            assert traces[0]["workflow"] == "prefetch"
            assert traces[0]["run_kind"] == "top_up_round"
            assert traces[0]["run_id"] == 17
            assert traces[0]["stage_key"] == "unit_generate"
            assert traces[0]["attempt_no"] == 1
            assert traces[0]["batch_job_name"] == ""

            trace = await repo.read_trace_file(traces[0]["trace_id"])
            assert trace is not None
            assert trace["context"]["run_id"] == 17
            assert trace["context"]["run_kind"] == "top_up_round"
            assert trace["context"]["stage_key"] == "unit_generate"
            assert trace["context"]["attempt_no"] == 1
            assert trace["request"]["provider_payload"]["input_gcs_uri"] == prepared.input_gcs_uri
            assert (
                trace["request"]["provider_payload"]["requests"][0]["custom_id"] == "req-context"
            )
        finally:
            await sink.close()

    @pytest.mark.asyncio
    async def test_prepare_and_upload_records_batch_job_error_trace_on_upload_failure(
        self, tmp_path
    ) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        collector = _make_collector()
        collector._trace_sink = sink
        request = BatchRequest(
            custom_id="req-fail",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )

        def fail_upload(input_gcs_uri: str, content: str) -> None:
            _ = input_gcs_uri, content
            raise RuntimeError("upload failed")

        collector._upload_to_gcs = fail_upload  # type: ignore[method-assign]

        try:
            with pytest.raises(RuntimeError, match="upload failed"):
                await collector.prepare_and_upload([request])

            traces = await repo.list_traces()
            assert len(traces) == 1
            assert traces[0]["call_kind"] == CALL_KIND_BATCH_JOB
            assert traces[0]["error_text"] == "RuntimeError: upload failed"
        finally:
            await sink.close()

    def test_fork_keeps_pending_isolated(self) -> None:
        collector = _make_collector()
        collector.add_request(
            system_prompt="sys",
            user_prompt="prompt a",
            schema=TopicSeedsOutput,
            max_tokens=128,
        )
        forked = collector.fork()
        forked.add_request(
            system_prompt="sys",
            user_prompt="prompt b",
            schema=TopicSeedsOutput,
            max_tokens=128,
        )

        assert collector.pending_count == 1
        assert forked.pending_count == 1


class TestParseGcsUri:
    def test_normal_uri(self) -> None:
        bucket, path = BatchLLMCollector._parse_gcs_uri("gs://my-bucket/path/to/file.jsonl")
        assert bucket == "my-bucket"
        assert path == "path/to/file.jsonl"

    def test_bucket_only(self) -> None:
        bucket, path = BatchLLMCollector._parse_gcs_uri("gs://my-bucket")
        assert bucket == "my-bucket"
        assert path == ""

    def test_invalid_uri(self) -> None:
        with pytest.raises(ValueError, match="Invalid GCS URI"):
            BatchLLMCollector._parse_gcs_uri("s3://bucket/key")


class TestFakeBatchCollector:
    @pytest.mark.asyncio
    async def test_basic_flow(self) -> None:
        fake_llm = FakeLLMClient()
        collector = FakeBatchCollector(fake_llm)

        cid = collector.add_request(
            system_prompt="sys",
            user_prompt=build_generate_unit_user_prompt(
                topic_name="Домашние животные",
                topic_id="home.pets",
                cefr="A1",
                mode="yki",
                seed_vector=["koira"],
                target_lemma="koira",
                required_target_form="koiran",
                required_form_focus="gen_sg",
                lemma_type="noun_countable",
                part_of_speech="noun",
                lexical_register="standard",
                sense_gloss_ru="собака",
                has_consonant_gradation=False,
                consonant_gradation=make_gradation_assessment(),
                target_form_register="standard",
            ),
            schema=LearningUnitOutput,
            max_tokens=2048,
        )

        results = await collector.submit_and_wait()

        assert collector.pending_count == 0
        assert isinstance(results[cid].parsed, LearningUnitOutput)
        assert results[cid].parsed.target_lemma == "koira"

    @pytest.mark.asyncio
    async def test_multiple_schemas(self) -> None:
        fake_llm = FakeLLMClient()
        collector = FakeBatchCollector(fake_llm)

        cid1 = collector.add_request(
            system_prompt="sys",
            user_prompt=build_topic_seeds_user_prompt(
                topic_name="Приветствия",
                topic_id="greetings.basic_hello",
                mode="yki",
                cefr="A1",
                seed_vector=["hei", "moi"],
                existing_lemmas=[],
                corpus_weight_profile=[
                    {"corpus": "KLK", "purpose": "frequency prior", "weight": 1.0}
                ],
                target_count=2,
            ),
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        cid2 = collector.add_request(
            system_prompt="sys",
            user_prompt=build_validate_unit_user_prompt(
                mode="yki",
                topic_name="Приветствия",
                topic_id="greetings.basic_hello",
                cefr="A1",
                seed_vector=["hei"],
                target_lemma="hei",
                required_target_form="hei",
                required_form_focus="base",
                lemma_type="invariant",
                part_of_speech="particle",
                lexical_register="standard",
                sense_gloss_ru="привет",
                has_consonant_gradation=False,
                consonant_gradation=make_gradation_assessment("not_applicable"),
                target_form_register="standard",
                candidate=make_learning_unit(),
            ),
            schema=UnitValidationOutput,
            max_tokens=512,
        )

        results = await collector.submit_and_wait()

        assert isinstance(results[cid1].parsed, TopicSeedsOutput)
        assert isinstance(results[cid2].parsed, UnitValidationOutput)

    @pytest.mark.asyncio
    async def test_empty_batch(self) -> None:
        fake_llm = FakeLLMClient()
        collector = FakeBatchCollector(fake_llm)
        assert await collector.submit_and_wait() == {}


def _make_collector(gcs_client: _FakeGcsClient | None = None) -> BatchLLMCollector:
    return BatchLLMCollector(
        genai_client=SimpleNamespace(batches=SimpleNamespace(create=None, get=None)),  # type: ignore[arg-type]
        gcs_client=gcs_client or _FakeGcsClient(),  # type: ignore[arg-type]
        gcs_bucket_name="test-bucket",
        model="gemini-3.1-pro-preview",
        poll_interval_sec=0.01,
    )


def _output_line(
    payload: dict[str, Any],
    response_text: str,
    *,
    response_overrides: dict[str, Any] | None = None,
) -> str:
    response = {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [{"text": response_text}],
                }
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 11,
            "candidatesTokenCount": 7,
            "totalTokenCount": 18,
        },
    }
    if response_overrides:
        response.update(response_overrides)

    return json.dumps(
        {
            "request": payload["request"],
            "status": "",
            "response": response,
        }
    )


class _FakeBlob:
    def __init__(self, bucket: _FakeBucket, name: str) -> None:
        self._bucket = bucket
        self.name = name

    def upload_from_string(self, content: str, content_type: str | None = None) -> None:
        _ = content_type
        self._bucket.objects[self.name] = content

    def download_as_text(self, encoding: str = "utf-8") -> str:
        _ = encoding
        return self._bucket.objects[self.name]

    def delete(self) -> None:
        self._bucket.deleted.append(self.name)
        self._bucket.objects.pop(self.name, None)


class _FakeBucket:
    def __init__(self, name: str) -> None:
        self.name = name
        self.objects: dict[str, str] = {}
        self.deleted: list[str] = []
        self._exists = True

    def exists(self) -> bool:
        return self._exists

    def blob(self, name: str) -> _FakeBlob:
        return _FakeBlob(self, name)

    def list_blobs(self, prefix: str) -> list[_FakeBlob]:
        return [self.blob(name) for name in sorted(self.objects) if name.startswith(prefix)]


class _FakeGcsClient:
    def __init__(self) -> None:
        self._buckets: dict[str, _FakeBucket] = {}
        self.created: list[tuple[str, str | None]] = []

    def bucket(self, name: str) -> _FakeBucket:
        return self._buckets.setdefault(name, _FakeBucket(name))

    def create_bucket(self, bucket: _FakeBucket, location: str | None = None) -> _FakeBucket:
        bucket._exists = True
        self.created.append((bucket.name, location))
        return bucket


# ---------------------------------------------------------------------------
# _merge_token_usage: batch_jobs counter
# ---------------------------------------------------------------------------


def test_merge_token_usage_increments_batch_jobs_by_one():
    collector = _make_collector()
    collector._merge_token_usage(
        LLMTokenUsageTotals(requests_with_usage=5, input_tokens=100, output_tokens=40)
    )
    totals = collector.token_usage_totals()
    assert totals.batch_jobs == 1  # Exactly 1 per call, not 5
    assert totals.requests_with_usage == 5
    assert totals.input_tokens == 100


def test_merge_token_usage_accumulates_across_multiple_calls():
    collector = _make_collector()
    collector._merge_token_usage(
        LLMTokenUsageTotals(requests_with_usage=2, input_tokens=80, output_tokens=30)
    )
    collector._merge_token_usage(
        LLMTokenUsageTotals(requests_with_usage=3, input_tokens=120, output_tokens=50)
    )
    collector._merge_token_usage(
        LLMTokenUsageTotals(requests_with_usage=1, input_tokens=40, output_tokens=20)
    )
    totals = collector.token_usage_totals()
    assert totals.batch_jobs == 3
    assert totals.requests_with_usage == 6
    assert totals.input_tokens == 240
    assert totals.output_tokens == 100


def test_merge_token_usage_once_dedups_repeat_download_of_same_job():
    collector = _make_collector()
    totals = LLMTokenUsageTotals(requests_with_usage=2, input_tokens=80, output_tokens=30)
    assert collector.merge_token_usage_once("projects/p/jobs/1", totals) is True
    assert collector.merge_token_usage_once("projects/p/jobs/1", totals) is False
    merged = collector.token_usage_totals()
    assert merged.batch_jobs == 1
    assert merged.requests_with_usage == 2
    assert merged.input_tokens == 80


def test_merge_token_usage_once_counts_distinct_jobs_separately():
    collector = _make_collector()
    totals = LLMTokenUsageTotals(requests_with_usage=1, input_tokens=10, output_tokens=5)
    assert collector.merge_token_usage_once("projects/p/jobs/1", totals) is True
    assert collector.merge_token_usage_once("projects/p/jobs/2", totals) is True
    assert collector.token_usage_totals().batch_jobs == 2


def test_merge_token_usage_once_without_job_name_always_merges():
    collector = _make_collector()
    totals = LLMTokenUsageTotals(requests_with_usage=1, input_tokens=10, output_tokens=5)
    assert collector.merge_token_usage_once("", totals) is True
    assert collector.merge_token_usage_once("", totals) is True
    assert collector.token_usage_totals().batch_jobs == 2


def test_merge_token_usage_once_dedup_is_shared_with_fork():
    collector = _make_collector()
    fork = collector.fork()
    totals = LLMTokenUsageTotals(requests_with_usage=1, input_tokens=10, output_tokens=5)
    assert collector.merge_token_usage_once("projects/p/jobs/1", totals) is True
    assert fork.merge_token_usage_once("projects/p/jobs/1", totals) is False
    assert collector.token_usage_totals().batch_jobs == 1


def test_download_output_missing_raises_typed_error():
    from yki.llm.batch_collector import BatchOutputMissingError

    collector = _make_collector()
    with pytest.raises(BatchOutputMissingError):
        collector._download_output_from_gcs("gs://test-bucket/missing-prefix/")


# ---------------------------------------------------------------------------
# FS02: result-stitching integrity (F-04-1, F-04-2, F-04-4, F-04-5)
# ---------------------------------------------------------------------------


def _seed_request(custom_id: str, user_prompt: str) -> BatchRequest:
    return BatchRequest(
        custom_id=custom_id,
        model="gemini",
        system_prompt="sys",
        user_prompt=user_prompt,
        schema=TopicSeedsOutput,
        max_tokens=512,
    )


def _mutated_echo_line(payload: dict[str, Any], response_text: str) -> str:
    """Output line whose request echo differs from the submitted payload."""
    entry = json.loads(_output_line(payload, response_text))
    entry["request"]["vertexAddedDefaultField"] = True
    return json.dumps(entry)


class TestRebuildLookupAttribution:
    """F-04-1: input-line attribution must never rely on line position."""

    def _input_jsonl(
        self, collector: BatchLLMCollector, requests: list[BatchRequest]
    ) -> tuple[list[dict[str, Any]], str]:
        payloads = [collector._build_request_payload(req) for req in requests]
        return payloads, "".join(f"{json.dumps(payload)}\n" for payload in payloads)

    @pytest.mark.asyncio
    async def test_reversed_custom_ids_attributed_by_fingerprint(self, monkeypatch) -> None:
        collector = _make_collector()
        req_a = _seed_request("cid-a", "prompt A")
        req_b = _seed_request("cid-b", "prompt B")
        payloads, jsonl = self._input_jsonl(collector, [req_a, req_b])
        fp_a = collector._request_fingerprint(payloads[0]["request"])
        fp_b = collector._request_fingerprint(payloads[1]["request"])
        monkeypatch.setattr(collector, "_download_text_from_gcs_uri", lambda uri: jsonl)

        lookup = await collector.build_request_lookup_from_gcs_input(
            input_gcs_uri="gs://test-bucket/input.jsonl",
            schema=TopicSeedsOutput,
            custom_ids=["cid-b", "cid-a"],  # reversed vs input line order
            max_tokens=512,
            fingerprints_by_custom_id={"cid-a": fp_a, "cid-b": fp_b},
        )

        assert lookup[fp_a].custom_id == "cid-a"
        assert lookup[fp_b].custom_id == "cid-b"
        assert lookup[fp_a].user_prompt == "prompt A"
        assert lookup[fp_b].user_prompt == "prompt B"

    @pytest.mark.asyncio
    async def test_end_to_end_reversed_order_results_attributed_correctly(
        self, monkeypatch
    ) -> None:
        """Lookup rebuilt with shuffled custom_ids + real parse: every
        custom_id receives its own content, not a neighbour's."""
        collector = _make_collector()
        req_a = _seed_request("cid-a", "prompt A")
        req_b = _seed_request("cid-b", "prompt B")
        payloads, jsonl = self._input_jsonl(collector, [req_a, req_b])
        fingerprints = {
            "cid-a": collector._request_fingerprint(payloads[0]["request"]),
            "cid-b": collector._request_fingerprint(payloads[1]["request"]),
        }
        monkeypatch.setattr(collector, "_download_text_from_gcs_uri", lambda uri: jsonl)

        lookup = await collector.build_request_lookup_from_gcs_input(
            input_gcs_uri="gs://test-bucket/input.jsonl",
            schema=TopicSeedsOutput,
            custom_ids=["cid-b", "cid-a"],
            max_tokens=512,
            fingerprints_by_custom_id=fingerprints,
        )
        output = "\n".join(
            [
                _output_line(payloads[1], make_topic_seeds("bbb").model_dump_json()),
                _output_line(payloads[0], make_topic_seeds("aaa").model_dump_json()),
            ]
        )

        results, _ = BatchLLMCollector._parse_results(output, lookup)

        assert [item.lemma for item in results["cid-a"].parsed.candidates] == ["aaa"]
        assert [item.lemma for item in results["cid-b"].parsed.candidates] == ["bbb"]

    @pytest.mark.asyncio
    async def test_multi_request_without_fingerprints_fails_loudly(self, monkeypatch) -> None:
        collector = _make_collector()
        _, jsonl = self._input_jsonl(
            collector, [_seed_request("cid-a", "A"), _seed_request("cid-b", "B")]
        )
        monkeypatch.setattr(collector, "_download_text_from_gcs_uri", lambda uri: jsonl)

        with pytest.raises(BatchTerminalError, match="positional attribution"):
            await collector.build_request_lookup_from_gcs_input(
                input_gcs_uri="gs://test-bucket/input.jsonl",
                schema=TopicSeedsOutput,
                custom_ids=["cid-a", "cid-b"],
                max_tokens=512,
            )

    @pytest.mark.asyncio
    async def test_single_request_without_fingerprint_is_rebuilt(self, monkeypatch) -> None:
        collector = _make_collector()
        payloads, jsonl = self._input_jsonl(collector, [_seed_request("cid-solo", "solo")])
        fingerprint = collector._request_fingerprint(payloads[0]["request"])
        monkeypatch.setattr(collector, "_download_text_from_gcs_uri", lambda uri: jsonl)

        lookup = await collector.build_request_lookup_from_gcs_input(
            input_gcs_uri="gs://test-bucket/input.jsonl",
            schema=TopicSeedsOutput,
            custom_ids=["cid-solo"],
            max_tokens=512,
        )

        assert lookup[fingerprint].custom_id == "cid-solo"

    @pytest.mark.asyncio
    async def test_persisted_fingerprint_matching_no_input_line_fails_loudly(
        self, monkeypatch
    ) -> None:
        collector = _make_collector()
        payloads, jsonl = self._input_jsonl(
            collector, [_seed_request("cid-a", "A"), _seed_request("cid-b", "B")]
        )
        fp_a = collector._request_fingerprint(payloads[0]["request"])
        monkeypatch.setattr(collector, "_download_text_from_gcs_uri", lambda uri: jsonl)

        with pytest.raises(BatchTerminalError, match="match no input JSONL line"):
            await collector.build_request_lookup_from_gcs_input(
                input_gcs_uri="gs://test-bucket/input.jsonl",
                schema=TopicSeedsOutput,
                custom_ids=["cid-a", "cid-b"],
                max_tokens=512,
                fingerprints_by_custom_id={"cid-a": fp_a, "cid-b": "stale-fingerprint"},
            )

    @pytest.mark.asyncio
    async def test_invalid_immutable_input_jsonl_is_terminal(self, monkeypatch) -> None:
        collector = _make_collector()
        monkeypatch.setattr(
            collector,
            "_download_text_from_gcs_uri",
            lambda uri: '{"request":',
        )

        with pytest.raises(BatchTerminalError, match="input JSONL is invalid"):
            await collector.build_request_lookup_from_gcs_input(
                input_gcs_uri="gs://test-bucket/input.jsonl",
                schema=TopicSeedsOutput,
                custom_ids=["cid-a"],
                max_tokens=512,
            )


class TestParseResultsEchoMismatch:
    """F-04-2: 100% unmatched at full line count must fail loudly."""

    def _two_request_lookup(
        self, collector: BatchLLMCollector
    ) -> tuple[list[dict[str, Any]], dict[str, BatchRequest]]:
        reqs = [_seed_request("cid-1", "first"), _seed_request("cid-2", "second")]
        payloads = [collector._build_request_payload(req) for req in reqs]
        return payloads, collector._build_request_lookup(reqs, payloads)

    def test_all_unmatched_equal_count_raises_echo_mismatch(self) -> None:
        from yki.llm.batch_collector import BatchEchoMismatchError

        collector = _make_collector()
        payloads, lookup = self._two_request_lookup(collector)
        seeds_json = make_topic_seeds("x").model_dump_json()
        output = "\n".join(_mutated_echo_line(payload, seeds_json) for payload in payloads)

        with pytest.raises(BatchEchoMismatchError, match="echo format has likely changed"):
            BatchLLMCollector._parse_results(output, lookup)

    def test_partial_unmatched_logs_error_summary_and_returns_matched(self, caplog) -> None:
        collector = _make_collector()
        payloads, lookup = self._two_request_lookup(collector)
        seeds_json = make_topic_seeds("x").model_dump_json()
        output = "\n".join(
            [
                _output_line(payloads[0], seeds_json),
                _mutated_echo_line(payloads[1], seeds_json),
            ]
        )

        with caplog.at_level(logging.ERROR, logger="yki.llm.batch_collector"):
            results, _ = BatchLLMCollector._parse_results(output, lookup)

        assert set(results) == {"cid-1"}
        assert any(
            "matched no request fingerprint" in record.getMessage()
            for record in caplog.records
            if record.levelno == logging.ERROR
        )

    def test_all_unmatched_count_mismatch_does_not_raise(self) -> None:
        """Fewer unmatched lines than expected requests is a partial output,
        not an echo-format change — stay on missing_result self-healing."""
        collector = _make_collector()
        payloads, lookup = self._two_request_lookup(collector)
        output = _mutated_echo_line(payloads[0], make_topic_seeds("x").model_dump_json())

        results, _ = BatchLLMCollector._parse_results(output, lookup)

        assert results == {}


class TestParseResultsDuplicateLines:
    """F-04-4: a duplicate output line must never silently win over a parsed one."""

    def _single_request_lookup(
        self, collector: BatchLLMCollector
    ) -> tuple[dict[str, Any], dict[str, BatchRequest]]:
        req = _seed_request("cid-dup", "dup prompt")
        payload = collector._build_request_payload(req)
        return payload, collector._build_request_lookup([req], [payload])

    def test_error_line_does_not_overwrite_parsed_line(self, caplog) -> None:
        collector = _make_collector()
        payload, lookup = self._single_request_lookup(collector)
        output = "\n".join(
            [
                _output_line(payload, make_topic_seeds("keep").model_dump_json()),
                json.dumps({"request": payload["request"], "status": "quota exceeded"}),
            ]
        )

        with caplog.at_level(logging.WARNING, logger="yki.llm.batch_collector"):
            results, _ = BatchLLMCollector._parse_results(output, lookup)

        assert results["cid-dup"].parsed is not None
        assert [item.lemma for item in results["cid-dup"].parsed.candidates] == ["keep"]
        assert results["cid-dup"].error is None
        assert any("Duplicate batch output line" in record.message for record in caplog.records)

    def test_parsed_line_replaces_earlier_error_line(self) -> None:
        collector = _make_collector()
        payload, lookup = self._single_request_lookup(collector)
        output = "\n".join(
            [
                json.dumps({"request": payload["request"], "status": "quota exceeded"}),
                _output_line(payload, make_topic_seeds("keep").model_dump_json()),
            ]
        )

        results, _ = BatchLLMCollector._parse_results(output, lookup)

        assert results["cid-dup"].parsed is not None
        assert [item.lemma for item in results["cid-dup"].parsed.candidates] == ["keep"]

    def test_duplicate_parsed_lines_first_wins(self) -> None:
        collector = _make_collector()
        payload, lookup = self._single_request_lookup(collector)
        output = "\n".join(
            [
                _output_line(payload, make_topic_seeds("first").model_dump_json()),
                _output_line(payload, make_topic_seeds("second").model_dump_json()),
            ]
        )

        results, _ = BatchLLMCollector._parse_results(output, lookup)

        assert [item.lemma for item in results["cid-dup"].parsed.candidates] == ["first"]


class TestSubmitAndWaitPendingSafety:
    """F-04-5: pending requests survive a submit failure and are cleared
    exactly after a successful submit (no re-submit after job creation)."""

    @pytest.mark.asyncio
    async def test_pending_preserved_when_submit_fails(self) -> None:
        collector = _make_collector()
        collector.add_request(
            system_prompt="sys",
            user_prompt="keep me",
            schema=TopicSeedsOutput,
            max_tokens=64,
        )
        collector.submit_detached = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("vertex submit 500")
        )

        with pytest.raises(RuntimeError, match="vertex submit 500"):
            await collector.submit_and_wait()

        assert collector.pending_count == 1

    @pytest.mark.asyncio
    async def test_pending_cleared_after_submit_even_if_poll_fails(self) -> None:
        collector = _make_collector()
        collector.add_request(
            system_prompt="sys",
            user_prompt="submitted",
            schema=TopicSeedsOutput,
            max_tokens=64,
        )
        collector.submit_detached = AsyncMock(  # type: ignore[method-assign]
            return_value=SimpleNamespace(
                job_name="jobs/submitted-1",
                input_gcs_uri="gs://test-bucket/in.jsonl",
                output_gcs_prefix="gs://test-bucket/out/",
                request_count=1,
                request_lookup={},
                record_batch_job_trace=False,
                record_item_traces=False,
            )
        )
        collector.poll_and_download = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("poll failed")
        )

        with pytest.raises(RuntimeError, match="poll failed"):
            await collector.submit_and_wait()

        # The job exists in Vertex — re-submitting the requests would violate
        # single-submit (P27/C16), so pending must be empty.
        assert collector.pending_count == 0


# ---------------------------------------------------------------------------
# Batch job failure state handling
# ---------------------------------------------------------------------------

from yki.llm.batch_collector import (  # noqa: E402
    SUCCESS_STATES,
    TERMINAL_STATES,
    SubmittedBatchJob,
)


def _make_batch_job(state_value: str, *, error: str | None = None) -> SimpleNamespace:
    """Build a fake batch job object with the given state."""
    state = SimpleNamespace(value=state_value)
    job = SimpleNamespace(state=state, error=error, completion_stats=None, dest=None, src=None)
    return job


_FAILURE_STATES = [
    genai_types.JobState.JOB_STATE_FAILED.value,
    genai_types.JobState.JOB_STATE_CANCELLED.value,
    genai_types.JobState.JOB_STATE_EXPIRED.value,
]


class TestPollAndDownloadFailureStates:
    """poll_and_download must type every non-success terminal state."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", _FAILURE_STATES)
    async def test_raises_on_failure_state(self, state: str) -> None:
        collector = _make_collector()
        collector.poll_job = AsyncMock(return_value=_make_batch_job(state))  # type: ignore[method-assign]

        submitted = SubmittedBatchJob(
            job_name="jobs/test-fail",
            input_gcs_uri="gs://b/in.jsonl",
            output_gcs_prefix="gs://b/out/",
            request_count=1,
            request_lookup={},
        )
        with pytest.raises(BatchJobTerminalError, match=f"state={state}") as exc_info:
            await collector.poll_and_download(submitted)
        assert exc_info.value.job_name == submitted.job_name
        assert exc_info.value.state == state

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", _FAILURE_STATES)
    async def test_error_detail_included_in_exception(self, state: str) -> None:
        error_msg = "Quota exhausted for project"
        collector = _make_collector()
        collector.poll_job = AsyncMock(  # type: ignore[method-assign]
            return_value=_make_batch_job(state, error=error_msg)
        )

        submitted = SubmittedBatchJob(
            job_name="jobs/test-err",
            input_gcs_uri="gs://b/in.jsonl",
            output_gcs_prefix="gs://b/out/",
            request_count=1,
            request_lookup={},
        )
        with pytest.raises(BatchJobTerminalError, match=error_msg):
            await collector.poll_and_download(submitted)

    @pytest.mark.asyncio
    async def test_partially_succeeded_is_treated_as_success(self) -> None:
        """PARTIALLY_SUCCEEDED is in SUCCESS_STATES — results are downloaded, no error."""
        state = genai_types.JobState.JOB_STATE_PARTIALLY_SUCCEEDED.value
        collector = _make_collector()
        collector.poll_job = AsyncMock(return_value=_make_batch_job(state))  # type: ignore[method-assign]
        collector.download_results = AsyncMock(  # type: ignore[method-assign]
            return_value=({}, LLMTokenUsageTotals())
        )

        submitted = SubmittedBatchJob(
            job_name="jobs/test-partial",
            input_gcs_uri="gs://b/in.jsonl",
            output_gcs_prefix="gs://b/out/",
            request_count=1,
            request_lookup={},
        )
        results = await collector.poll_and_download(submitted)
        assert results == {}
        collector.download_results.assert_awaited_once_with(
            submitted.output_gcs_prefix,
            submitted.request_lookup,
            batch_job_name=submitted.job_name,
            record_item_traces=True,
        )

    @pytest.mark.asyncio
    async def test_poll_and_download_records_batch_item_traces(self, tmp_path) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        gcs_client = _FakeGcsClient()
        collector = _make_collector(gcs_client=gcs_client)
        collector._trace_sink = sink
        seeds = make_topic_seeds("hei", "moi")
        request = BatchRequest(
            custom_id="req-poll-trace",
            model="gemini",
            system_prompt="resume system",
            user_prompt="resume user",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        payload = collector._build_request_payload(request)
        request_lookup = collector._build_request_lookup([request], [payload])

        bucket = gcs_client.bucket("test-bucket")
        bucket.objects["out/predictions.jsonl"] = _output_line(payload, seeds.model_dump_json())
        collector.poll_job = AsyncMock(  # type: ignore[method-assign]
            return_value=_make_batch_job(genai_types.JobState.JOB_STATE_SUCCEEDED.value)
        )

        submitted = SubmittedBatchJob(
            job_name="jobs/test-poll-trace",
            input_gcs_uri="gs://test-bucket/in.jsonl",
            output_gcs_prefix="gs://test-bucket/out/",
            request_count=1,
            request_lookup=request_lookup,
        )

        try:
            results = await collector.poll_and_download(submitted)

            assert results["req-poll-trace"].parsed == seeds
            assert results["req-poll-trace"].trace_id != ""
            traces = await repo.list_traces()
            assert len(traces) == 1
            assert traces[0]["call_kind"] == CALL_KIND_BATCH_ITEM
            trace = await repo.read_trace_file(results["req-poll-trace"].trace_id)
            assert trace is not None
            assert trace["context"]["custom_id"] == "req-poll-trace"
            assert trace["context"]["batch_job_name"] == "jobs/test-poll-trace"
        finally:
            await sink.close()

    @pytest.mark.asyncio
    async def test_submit_requests_records_single_batch_job_and_item_trace(
        self, monkeypatch, tmp_path
    ) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        gcs_client = _FakeGcsClient()
        collector = _make_collector(gcs_client=gcs_client)
        collector._trace_sink = sink
        request = BatchRequest(
            custom_id="req-submit-trace",
            model="gemini",
            system_prompt="sys",
            user_prompt="Generate seeds.",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        payload = collector._build_request_payload(request)

        def fake_create_batch_job(*, input_gcs_uri: str, output_gcs_prefix: str):
            bucket_name, output_prefix = collector._parse_gcs_uri(output_gcs_prefix)
            bucket = gcs_client.bucket(bucket_name)
            bucket.objects[f"{output_prefix}predictions.jsonl"] = _output_line(
                payload,
                make_topic_seeds("hei").model_dump_json(),
            )
            return SimpleNamespace(
                name="jobs/submit-trace",
                state=genai_types.JobState.JOB_STATE_PENDING,
                completion_stats={"successful": 1},
                error=None,
            )

        monkeypatch.setattr(collector, "_create_batch_job", fake_create_batch_job)
        monkeypatch.setattr(
            collector,
            "_poll_until_done",
            AsyncMock(
                return_value=SimpleNamespace(
                    name="jobs/submit-trace",
                    state=genai_types.JobState.JOB_STATE_SUCCEEDED,
                    completion_stats={"successful": 1},
                    error=None,
                )
            ),
        )

        try:
            results = await collector.submit_requests([request])

            assert results["req-submit-trace"].parsed == make_topic_seeds("hei")
            traces = await repo.list_traces()
            assert len(traces) == 2
            assert {trace["call_kind"] for trace in traces} == {
                CALL_KIND_BATCH_JOB,
                CALL_KIND_BATCH_ITEM,
            }
        finally:
            await sink.close()


class TestResumeJobFailureStates:
    """resume_job must type every non-success terminal state."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", _FAILURE_STATES)
    async def test_raises_on_already_terminal_failure(self, state: str) -> None:
        """Job is already in a failure terminal state when resume fetches it."""
        job = _make_batch_job(state, error="job failed")
        collector = _make_collector()
        collector._genai_client.batches.get = lambda name: job  # type: ignore[attr-defined]

        with pytest.raises(BatchJobTerminalError, match=f"state={state}") as exc_info:
            await collector.resume_job("jobs/test-resume-fail", request_lookup={})
        assert exc_info.value.job_name == "jobs/test-resume-fail"
        assert exc_info.value.state == state

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", _FAILURE_STATES)
    async def test_raises_after_polling_to_failure(self, state: str) -> None:
        """Job is still running initially, then polls to a failure terminal state."""
        running_job = _make_batch_job(genai_types.JobState.JOB_STATE_RUNNING.value)
        failed_job = _make_batch_job(state, error="crashed during processing")
        collector = _make_collector()
        collector._genai_client.batches.get = lambda name: running_job  # type: ignore[attr-defined]
        collector.poll_job = AsyncMock(return_value=failed_job)  # type: ignore[method-assign]

        with pytest.raises(BatchJobTerminalError, match=f"state={state}"):
            await collector.resume_job("jobs/test-poll-fail", request_lookup={})

    @pytest.mark.asyncio
    async def test_resume_partially_succeeded_downloads_results(self) -> None:
        state = genai_types.JobState.JOB_STATE_PARTIALLY_SUCCEEDED.value
        job = _make_batch_job(state)
        job.dest = "gs://b/out/"
        job.src = "gs://b/in.jsonl"
        collector = _make_collector()
        collector._genai_client.batches.get = lambda name: job  # type: ignore[attr-defined]
        collector.download_results = AsyncMock(  # type: ignore[method-assign]
            return_value=({}, LLMTokenUsageTotals())
        )

        results = await collector.resume_job("jobs/test-partial-resume", request_lookup={})
        assert results == {}
        collector.download_results.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_resume_single_request_falls_back_to_output_request_echo_when_src_missing(
        self,
    ) -> None:
        seeds = make_topic_seeds("hei", "moi")
        request = BatchRequest(
            custom_id="resume-echo",
            model="gemini",
            system_prompt="resume system",
            user_prompt="resume user",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        collector = _make_collector()
        payload = collector._build_request_payload(request)
        bucket = collector._gcs_client.bucket("test-bucket")  # type: ignore[attr-defined]
        bucket.objects["output/predictions.jsonl"] = _output_line(payload, seeds.model_dump_json())

        job = _make_batch_job(genai_types.JobState.JOB_STATE_SUCCEEDED.value)
        job.dest = SimpleNamespace(gcs_uri="gs://test-bucket/output/")
        job.src = SimpleNamespace()
        collector._genai_client.batches.get = lambda name: job  # type: ignore[attr-defined]

        results = await collector.resume_job(
            "jobs/test-resume-echo",
            schema=TopicSeedsOutput,
            custom_ids=["resume-echo"],
            max_tokens=512,
        )

        assert results["resume-echo"].parsed == seeds
        assert results["resume-echo"].request_system_prompt == "resume system"
        assert results["resume-echo"].request_user_prompt == "resume user"

    @pytest.mark.asyncio
    async def test_resume_job_records_batch_item_trace_and_result_trace_id(self, tmp_path) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        collector = _make_collector()
        collector._trace_sink = sink
        seeds = make_topic_seeds("hei", "moi")
        request = BatchRequest(
            custom_id="resume-echo",
            model="gemini",
            system_prompt="resume system",
            user_prompt="resume user",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        payload = collector._build_request_payload(request)
        bucket = collector._gcs_client.bucket("test-bucket")  # type: ignore[attr-defined]
        bucket.objects["output/predictions.jsonl"] = _output_line(payload, seeds.model_dump_json())

        job_name = "jobs/test-resume-echo"
        job = _make_batch_job(genai_types.JobState.JOB_STATE_SUCCEEDED.value)
        job.dest = SimpleNamespace(gcs_uri="gs://test-bucket/output/")
        job.src = SimpleNamespace()
        collector._genai_client.batches.get = lambda name: job  # type: ignore[attr-defined]

        try:
            results = await collector.resume_job(
                job_name,
                schema=TopicSeedsOutput,
                custom_ids=["resume-echo"],
                max_tokens=512,
            )

            assert results["resume-echo"].parsed == seeds
            assert results["resume-echo"].trace_id != ""
            traces = await repo.list_traces()
            assert len(traces) == 1
            assert traces[0]["call_kind"] == CALL_KIND_BATCH_ITEM
            trace = await repo.read_trace_file(results["resume-echo"].trace_id)
            assert trace is not None
            assert trace["context"]["custom_id"] == "resume-echo"
            assert trace["context"]["batch_job_name"] == job_name
            assert trace["request"]["system_prompt"] == "resume system"
            assert trace["request"]["user_prompt"] == "resume user"
        finally:
            await sink.close()

    @pytest.mark.asyncio
    async def test_resume_job_can_suppress_collector_item_trace(self, tmp_path) -> None:
        repo = LLMTraceRepo(tmp_path / "llm_trace.sqlite", tmp_path / "llm_traces")
        sink = LLMTraceSink(repo)
        collector = _make_collector()
        collector._trace_sink = sink
        seeds = make_topic_seeds("hei", "moi")
        request = BatchRequest(
            custom_id="resume-client-trace",
            model="gemini",
            system_prompt="resume system",
            user_prompt="resume user",
            schema=TopicSeedsOutput,
            max_tokens=512,
        )
        payload = collector._build_request_payload(request)
        bucket = collector._gcs_client.bucket("test-bucket")  # type: ignore[attr-defined]
        bucket.objects["output/predictions.jsonl"] = _output_line(
            payload,
            seeds.model_dump_json(),
        )

        job_name = "jobs/test-resume-client-trace"
        job = _make_batch_job(genai_types.JobState.JOB_STATE_SUCCEEDED.value)
        job.dest = SimpleNamespace(gcs_uri="gs://test-bucket/output/")
        job.src = SimpleNamespace()
        collector._genai_client.batches.get = lambda name: job  # type: ignore[attr-defined]

        try:
            results = await collector.resume_job(
                job_name,
                schema=TopicSeedsOutput,
                custom_ids=["resume-client-trace"],
                max_tokens=512,
                record_item_traces=False,
            )

            assert results["resume-client-trace"].parsed == seeds
            assert results["resume-client-trace"].trace_id == ""
            assert await repo.list_traces() == []
        finally:
            await sink.close()


class TestTerminalAndSuccessStateSets:
    """Verify TERMINAL_STATES and SUCCESS_STATES are correct and consistent."""

    def test_all_failure_states_are_terminal(self) -> None:
        for state in _FAILURE_STATES:
            assert state in TERMINAL_STATES, f"{state} should be terminal"

    def test_failure_states_not_in_success(self) -> None:
        for state in _FAILURE_STATES:
            assert state not in SUCCESS_STATES, f"{state} should not be success"

    def test_success_states_are_subset_of_terminal(self) -> None:
        assert SUCCESS_STATES <= TERMINAL_STATES

    def test_partially_succeeded_is_success(self) -> None:
        assert genai_types.JobState.JOB_STATE_PARTIALLY_SUCCEEDED.value in SUCCESS_STATES

    def test_terminal_states_complete(self) -> None:
        expected_terminal = {
            genai_types.JobState.JOB_STATE_SUCCEEDED.value,
            genai_types.JobState.JOB_STATE_FAILED.value,
            genai_types.JobState.JOB_STATE_CANCELLED.value,
            genai_types.JobState.JOB_STATE_EXPIRED.value,
            genai_types.JobState.JOB_STATE_PARTIALLY_SUCCEEDED.value,
        }
        assert TERMINAL_STATES == expected_terminal
