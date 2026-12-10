"""Provider-free tests for the Google stable-supply transport boundary."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

import yki.core.prefetch.runtime as runtime_module
from tests.llm_support import make_gradation_assessment
from yki.core.prefetch.runtime import GoogleSupplyBatchTransport
from yki.core.prefetch.supply_batch import SupplyBatchTerminalError
from yki.llm.batch_collector import (
    BatchEchoMismatchError,
    BatchJobTerminalError,
    BatchOutputMissingError,
)
from yki.llm.client import (
    LLMBatchOutputUnparseableError,
    LLMBatchProviderError,
    LLMTokenLimitError,
)
from yki.llm.prompt_spec import LEARNING_UNIT_GENERATION, get_prompt_spec
from yki.llm.prompts import LEARNING_UNIT_SYSTEM_PROMPT, build_generate_unit_user_prompt


def _valid_request() -> str:
    return build_generate_unit_user_prompt(
        topic_name="Kauppa",
        topic_id="shopping.grocery_store",
        cefr="A1",
        mode="yki",
        seed_vector=("kauppa", "ruoka"),
        target_lemma="ostaa",
        required_target_form="ostan",
        required_form_focus="present_1sg",
        lemma_type="verb_full",
        part_of_speech="verb",
        lexical_register="standard",
        sense_gloss_ru="покупать",
        has_consonant_gradation=True,
        consonant_gradation=make_gradation_assessment("present"),
        target_form_register="standard",
    )


class _Generator:
    def __init__(self, *, system_prompt: str, user_prompt: str) -> None:
        self.system_prompt = system_prompt
        self.user_prompt = user_prompt

    async def build_prompt(self, _work):
        return self.system_prompt, self.user_prompt


class _Collector:
    model = "google/test-model"

    def __init__(self) -> None:
        self.prepare_calls = 0

    async def prepare_and_upload(self, _requests):
        self.prepare_calls += 1
        raise AssertionError("transport I/O must not run after PromptSpec drift")


class _ResumeLLM:
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.resume_calls = 0
        self.resume_kwargs = None

    async def resume_batch_job(self, **kwargs):
        self.resume_calls += 1
        self.resume_kwargs = kwargs
        raise self.error


def _work():
    return SimpleNamespace(custom_id="scw:1:1", owner_run_id=1, id=1, attempt_no=1)


@pytest.mark.parametrize("drift", ("policy", "schema", "input"))
async def test_prepare_rejects_prompt_contract_drift_before_transport_io(
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    system_prompt = LEARNING_UNIT_SYSTEM_PROMPT
    user_prompt = _valid_request()
    if drift == "policy":
        system_prompt = f"{system_prompt}\nchanged"
    elif drift == "schema":
        active = get_prompt_spec(LEARNING_UNIT_GENERATION)
        monkeypatch.setattr(
            runtime_module,
            "get_prompt_spec",
            lambda _task_id: replace(active, schema_hash="f" * 64),
        )
    else:
        user_prompt = "{}"

    collector = _Collector()
    transport = GoogleSupplyBatchTransport(
        collector=collector,  # type: ignore[arg-type]
        llm=object(),
        generator=_Generator(  # type: ignore[arg-type]
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        ),
        effort="high",
        max_tokens=4096,
    )

    with pytest.raises(ValueError, match="PromptSpec"):
        await transport.prepare(_work())  # type: ignore[arg-type]

    assert collector.prepare_calls == 0


@pytest.mark.parametrize(
    "error",
    (
        LLMTokenLimitError(
            "batch output hit MAX_TOKENS",
            vertex_job_name="projects/test/jobs/1",
            max_tokens=4096,
        ),
        LLMBatchOutputUnparseableError(
            "terminal batch output is unparseable",
            vertex_job_name="projects/test/jobs/1",
        ),
        LLMBatchProviderError(
            "terminal batch item provider status",
            vertex_job_name="projects/test/jobs/1",
            provider_status="PERMISSION_DENIED",
        ),
        BatchJobTerminalError(
            job_name="projects/test/jobs/1",
            state="JOB_STATE_FAILED",
            error_detail="provider rejected the request",
            resumed=True,
        ),
        BatchOutputMissingError("No output JSONL files found at gs://bucket/output/"),
        BatchEchoMismatchError("Vertex request echo format has changed"),
    ),
)
async def test_resume_maps_typed_unusable_output_to_terminal(error: RuntimeError) -> None:
    llm = _ResumeLLM(error)
    transport = GoogleSupplyBatchTransport(
        collector=SimpleNamespace(model="google/test-model"),  # type: ignore[arg-type]
        llm=llm,
        generator=_Generator(
            system_prompt=LEARNING_UNIT_SYSTEM_PROMPT,
            user_prompt=_valid_request(),
        ),  # type: ignore[arg-type]
        effort="high",
        max_tokens=4096,
    )

    with pytest.raises(SupplyBatchTerminalError, match=str(error)):
        await transport.resume(
            vertex_job_name="projects/test/jobs/1",
            input_gcs_uri="gs://bucket/input.jsonl",
            output_gcs_prefix="gs://bucket/output/",
            work=_work(),  # type: ignore[arg-type]
        )

    assert llm.resume_calls == 1
    assert llm.resume_kwargs["prompt_spec"] == get_prompt_spec(LEARNING_UNIT_GENERATION)
    assert llm.resume_kwargs["system_prompt"] == LEARNING_UNIT_SYSTEM_PROMPT
    assert llm.resume_kwargs["user_prompt"] == _valid_request()


async def test_resume_keeps_transient_error_recoverable() -> None:
    error = OSError("GCS temporarily unavailable")
    llm = _ResumeLLM(error)
    transport = GoogleSupplyBatchTransport(
        collector=SimpleNamespace(model="google/test-model"),  # type: ignore[arg-type]
        llm=llm,
        generator=_Generator(
            system_prompt=LEARNING_UNIT_SYSTEM_PROMPT,
            user_prompt=_valid_request(),
        ),  # type: ignore[arg-type]
        effort="high",
        max_tokens=4096,
    )

    with pytest.raises(OSError, match="temporarily unavailable"):
        await transport.resume(
            vertex_job_name="projects/test/jobs/1",
            input_gcs_uri="gs://bucket/input.jsonl",
            output_gcs_prefix="gs://bucket/output/",
            work=_work(),  # type: ignore[arg-type]
        )

    assert llm.resume_calls == 1
