"""Fake adapters for testing: FakeLLMClient, FakeBatchCollector, and FakeKorpClient."""

from __future__ import annotations

import re
from typing import Any, TypeVar

from pydantic import BaseModel

from yki.defaults import DEFAULT_REASONING_EFFORT
from yki.korp.client import (
    SURFACE_DISTRIBUTION_METHOD,
    CorpusInfo,
    CorpusSurfaceDistribution,
    FrequencyEntry,
    HttpKorpClient,
    KorpDistributionStatus,
    LemmaSurfaceDistribution,
    SurfaceCount,
)
from yki.llm.client import (
    LLM_TRANSPORT_PROVIDER_DEFAULT,
    LLMProviderCapabilities,
    LLMTransport,
)
from yki.llm.prompt_spec import PromptSpec
from yki.llm.schemas import (
    ConsonantGradationAssessment,
    FeedbackOutput,
    LemmaFormComponent,
    LemmaFormVariant,
    LearningUnitOutput,
    LemmaFormsOutput,
    LemmaSlotResult,
    LemmaTypeOutput,
    LexicalCandidate,
    LexicalPartOfSpeech,
    LexicalRegister,
    TopicSeedsOutput,
    UnitValidationOutput,
)
from yki.llm.thread_scope import LLMThreadScope

T = TypeVar("T", bound=BaseModel)


# --- Deterministic LLM responses for tests ---

_DEFAULT_UNIT_VALIDATION = UnitValidationOutput(
    is_valid=True,
    issues=[],
)

_DEFAULT_SEEDS = TopicSeedsOutput(
    candidates=[
        LexicalCandidate(
            lemma=lemma,
            part_of_speech=pos,
            sense_gloss_ru=f"Тестовое значение слова {lemma}.",
            sense_key_proposal=f"fake:{index}",
            is_proper_name=False,
            lexical_register=LexicalRegister.BOTH,
            register_evidence="Deterministic fake register evidence.",
            topic_fit="Deterministic fake topic fit.",
            confidence=1.0,
        )
        for index, (lemma, pos) in enumerate(
            (
                ("hei", LexicalPartOfSpeech.INTERJECTION),
                ("moi", LexicalPartOfSpeech.INTERJECTION),
                ("terve", LexicalPartOfSpeech.INTERJECTION),
                ("kiitos", LexicalPartOfSpeech.INTERJECTION),
                ("kauppa", LexicalPartOfSpeech.NOUN),
                ("hinta", LexicalPartOfSpeech.NOUN),
                ("maksaa", LexicalPartOfSpeech.VERB),
                ("ostaa", LexicalPartOfSpeech.VERB),
                ("asua", LexicalPartOfSpeech.VERB),
                ("matka", LexicalPartOfSpeech.NOUN),
                ("terveys", LexicalPartOfSpeech.NOUN),
                ("työ", LexicalPartOfSpeech.NOUN),
                ("luonto", LexicalPartOfSpeech.NOUN),
                ("yhteiskunta", LexicalPartOfSpeech.NOUN),
                ("kulttuuri", LexicalPartOfSpeech.NOUN),
                ("palvelu", LexicalPartOfSpeech.NOUN),
            ),
            start=1,
        )
    ],
)


def _guess_fake_lemma_type(
    lemma: str,
    *,
    part_of_speech: LexicalPartOfSpeech,
    is_proper_name: bool,
) -> str:
    lemma = lemma.strip()
    personal_pronouns = {"minä", "sinä", "hän", "me", "te", "he"}
    nominals_invariant = {"hei", "moi", "kiitos", "päivää"}
    ordinal_numerals = {"ensimmäinen", "toinen"}
    if is_proper_name:
        return "proper_noun"
    if part_of_speech is LexicalPartOfSpeech.NOUN:
        return "noun_countable"
    if part_of_speech is LexicalPartOfSpeech.VERB:
        return "verb_full"
    if part_of_speech is LexicalPartOfSpeech.ADJECTIVE:
        return "adjective_comparable"
    if part_of_speech is LexicalPartOfSpeech.PRONOUN:
        return "pronoun_personal" if lemma in personal_pronouns else "pronoun_nominal"
    if part_of_speech is LexicalPartOfSpeech.NUMERAL:
        return "numeral_ordinal" if lemma in ordinal_numerals else "numeral_cardinal"
    if part_of_speech is LexicalPartOfSpeech.ADVERB:
        return "adverb_comparable"
    if part_of_speech in {
        LexicalPartOfSpeech.PARTICLE,
        LexicalPartOfSpeech.INTERJECTION,
        LexicalPartOfSpeech.ADPOSITION,
    }:
        return "invariant"

    # UNKNOWN exists only so provider output can fail at a later quality gate.
    # Preserve a deterministic lexical fallback for tests that exercise that
    # boundary, but never override a supplied POS with a spelling heuristic.
    if lemma in personal_pronouns:
        return "pronoun_personal"
    if lemma in nominals_invariant:
        return "invariant"
    if lemma in ordinal_numerals:
        return "numeral_ordinal"
    if lemma in {"yksi", "kaksi", "kolme", "neljä", "viisi"}:
        return "numeral_cardinal"
    if lemma.endswith("sti"):
        return "adverb_comparable"
    if lemma.endswith(("a", "ä", "da", "dä", "la", "lä", "na", "nä", "ra", "rä", "sta", "stä")):
        return "verb_full"
    return "noun_countable"


def _fake_pos_for_type(
    lemma_type: str,
    candidate_pos: LexicalPartOfSpeech,
) -> LexicalPartOfSpeech:
    if lemma_type.startswith("noun_") or lemma_type == "proper_noun":
        return LexicalPartOfSpeech.NOUN
    if lemma_type.startswith("adjective_"):
        return LexicalPartOfSpeech.ADJECTIVE
    if lemma_type == "verb_full":
        return LexicalPartOfSpeech.VERB
    if lemma_type.startswith("pronoun_"):
        return LexicalPartOfSpeech.PRONOUN
    if lemma_type.startswith("numeral_"):
        return LexicalPartOfSpeech.NUMERAL
    if lemma_type == "adverb_comparable":
        return LexicalPartOfSpeech.ADVERB
    if candidate_pos in {
        LexicalPartOfSpeech.ADVERB,
        LexicalPartOfSpeech.PARTICLE,
        LexicalPartOfSpeech.INTERJECTION,
        LexicalPartOfSpeech.ADPOSITION,
    }:
        return candidate_pos
    return LexicalPartOfSpeech.PARTICLE


def _fake_number_behavior(lemma_type: str) -> str:
    return {
        "noun_countable": "productive_singular_and_plural",
        "noun_mass": "singular_dominant",
        "noun_plural_only": "plural_only",
        "proper_noun": "singular_dominant",
    }.get(lemma_type, "not_applicable")


def _fake_resolved_register(candidate: LexicalCandidate) -> LexicalRegister:
    if candidate.lexical_register is not LexicalRegister.UNKNOWN:
        return candidate.lexical_register
    if candidate.lemma in {"ale", "moi"}:
        return LexicalRegister.GENERAL_SPOKEN
    return LexicalRegister.STANDARD


def _fake_literary_equivalent(lemma: str, slot_id: str) -> str:
    if lemma == "moi" and slot_id in {"base", "nom"}:
        return "hei"
    if lemma == "ale":
        forms = {
            "nom_sg": "alennus",
            "nom_pl": "alennukset",
            "par_sg": "alennusta",
            "gen_sg": "alennuksen",
            "ine_sg": "alennuksessa",
            "ela_sg": "alennuksesta",
            "ill_sg": "alennukseen",
            "ade_sg": "alennuksella",
            "abl_sg": "alennukselta",
            "all_sg": "alennukselle",
            "par_pl": "alennuksia",
            "gen_pl": "alennusten",
            "ine_pl": "alennuksissa",
            "ela_pl": "alennuksista",
            "ill_pl": "alennuksiin",
            "ade_pl": "alennuksilla",
            "abl_pl": "alennuksilta",
            "all_pl": "alennuksille",
        }
        if slot_id in forms:
            return forms[slot_id]
    raise ValueError(f"FakeLLMClient lacks a verified standard equivalent for {lemma!r}:{slot_id}")


def _fake_form_for_slot(lemma: str, slot_id: str) -> str:
    slot_id = slot_id.strip()
    if not slot_id:
        return lemma
    if slot_id in {"inf1_basic", "nom_sg", "pos_nom_sg", "positive", "base", "nom"}:
        return lemma
    if slot_id.endswith("_pl"):
        return f"{lemma}t"
    if slot_id.endswith("gen_sg") or slot_id == "gen":
        return f"{lemma}n"
    if slot_id.endswith("par_sg") or slot_id == "par":
        return f"{lemma}a"
    if slot_id.endswith("ine_sg") or slot_id == "ine":
        return f"{lemma}ssa"
    if slot_id.endswith("ela_sg") or slot_id == "ela":
        return f"{lemma}sta"
    if slot_id.endswith("ill_sg") or slot_id == "ill":
        return f"{lemma}an"
    if slot_id.endswith("ade_sg") or slot_id == "ade":
        return f"{lemma}lla"
    if slot_id.endswith("abl_sg") or slot_id == "abl":
        return f"{lemma}lta"
    if slot_id.endswith("all_sg") or slot_id == "all":
        return f"{lemma}lle"
    if slot_id.endswith("ess_sg") or slot_id == "ess":
        return f"{lemma}na"
    if slot_id.endswith("tra_sg") or slot_id == "tra":
        return f"{lemma}ksi"
    if slot_id == "ind_pres_act_aff_3sg":
        return f"{lemma[:-1]}u" if lemma.endswith(("a", "ä")) else lemma
    if slot_id == "ind_past_act_aff_3sg":
        return f"{lemma[:-1]}i" if lemma.endswith(("a", "ä")) else f"{lemma}i"
    if slot_id.startswith("ind_pres_act_neg_"):
        return f"ei {lemma}"
    if slot_id.startswith("ind_past_act_neg_"):
        return f"ei {lemma}nut"
    if slot_id.startswith("cond_pres_act_aff_"):
        return f"{lemma[:-1]}isi" if lemma.endswith(("a", "ä")) else f"{lemma}isi"
    if slot_id.startswith("cond_pres_act_neg_"):
        return f"ei {lemma[:-1]}isi" if lemma.endswith(("a", "ä")) else f"ei {lemma}isi"
    if slot_id == "pass_pres_aff":
        return f"{lemma[:-1]}taan" if lemma.endswith(("a", "ä")) else f"{lemma}taan"
    if slot_id == "pass_pres_neg":
        return f"ei {lemma[:-1]}ta" if lemma.endswith(("a", "ä")) else f"ei {lemma}ta"
    if slot_id == "pass_past_aff":
        return f"{lemma[:-1]}ttiin" if lemma.endswith(("a", "ä")) else f"{lemma}ttiin"
    if slot_id == "pass_past_neg":
        return f"ei {lemma[:-1]}ttu" if lemma.endswith(("a", "ä")) else f"ei {lemma}ttu"
    if slot_id == "pass_perf_aff":
        return f"on {lemma[:-1]}ttu" if lemma.endswith(("a", "ä")) else f"on {lemma}ttu"
    if slot_id == "pass_plup_aff":
        return f"oli {lemma[:-1]}ttu" if lemma.endswith(("a", "ä")) else f"oli {lemma}ttu"
    if slot_id.startswith("inf3_"):
        return f"{lemma[:-1]}massa" if lemma.endswith(("a", "ä")) else f"{lemma}massa"
    return f"{lemma}_{slot_id}"


def _fake_learning_unit(user_prompt: str) -> LearningUnitOutput:
    import json

    payload = json.loads(user_prompt)
    target_lemma = str(payload["target_lemma"])
    target_form = str(payload["target_form_fi"])
    form_focus = str(payload["form_focus"])
    has_kpt = bool(payload["has_consonant_gradation"])
    part_of_speech = str(payload["part_of_speech"])
    sense_gloss_ru = str(payload.get("sense_gloss_ru") or "тестовое значение")
    phrase_fi = f"Tämä on {target_form}."
    standard_note = f"Начальная форма: {target_lemma}"
    advanced_lines = [
        f"Начальная форма: {target_lemma}",
        f"Значение: {sense_gloss_ru}",
    ]
    if has_kpt:
        standard_note += "\nKPT: есть"
        advanced_lines.append("KPT: есть")
    if part_of_speech == "adjective":
        if payload["lemma_type"] == "adjective_comparable":
            comparison = {
                "hyvä": "parempi; paras",
                "nopea": "nopeampi; nopein",
            }.get(target_lemma)
            if comparison is None:
                raise ValueError(
                    f"FakeLLMClient lacks verified comparison forms for {target_lemma!r}"
                )
            advanced_lines.append(f"Сравнение: {comparison}")
        else:
            advanced_lines.append("Сравнение: не образуется")
    needs_literary = payload["topic"]["mode"] == "real_life" and bool(
        {payload["lexical_register"], payload["target_form_register"]}
        & {"general_spoken", "informal"}
    )
    if needs_literary:
        literary = _fake_literary_equivalent(target_lemma, form_focus)
        advanced_lines.append(f"Литературная форма: {literary}")
    return LearningUnitOutput(
        dialogue_fi=f"— {phrase_fi}\n— Selvä, kiitos.",
        dialogue_ru="— Вот нужная форма.\n— Понятно, спасибо.",
        target_lemma=target_lemma,
        target_form_fi=target_form,
        form_focus=form_focus,
        target_phrase_fi=phrase_fi,
        target_phrase_ru="Вот нужная форма.",
        grammar_note_standard=standard_note,
        grammar_note_advanced="\n".join(advanced_lines),
        exercise_type="fill_blank",
        exercise_prompt="Напиши фразу, вставив слово: Tämä on ___.",
        correct_answer=phrase_fi,
        hints=["Используй целевую форму."],
    )


def _fake_feedback(user_prompt: str, *, correct: bool) -> FeedbackOutput:
    import json

    payload = json.loads(user_prompt)
    if correct:
        return FeedbackOutput(
            is_correct=True,
            correction="",
            explanation_ru="",
        )
    correction = str(payload["correct_answer"])
    return FeedbackOutput(
        is_correct=False,
        correction=correction,
        explanation_ru="Нужно исправить ключевую форму ответа.",
    )


class FakeLLMClient:
    """Deterministic LLM client for testing. Returns pre-built responses."""

    def __init__(self) -> None:
        self.call_log: list[dict[str, Any]] = []
        self._response_counter = 0
        self._next_feedback_correct = True

    @property
    def capabilities(self) -> LLMProviderCapabilities:
        return LLMProviderCapabilities(
            native_developer_instructions=True,
            strict_structured_output=True,
            output_token_limit="hard",
            explicit_response_chaining=True,
            implicit_thread_history=False,
            prompt_cache_key="native",
            typed_terminal_status=True,
            typed_refusal=True,
            tool_disablement=True,
            turn_item_attestation=True,
            thread_archiving=False,
        )

    def set_next_feedback_correct(self, correct: bool) -> None:
        """Control whether the next feedback call returns correct or incorrect."""
        self._next_feedback_correct = correct

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        max_tokens: int,
        effort: str = DEFAULT_REASONING_EFFORT,
        previous_response_id: str | None = None,
        prompt_cache_key: str | None = None,
        transport: LLMTransport = LLM_TRANSPORT_PROVIDER_DEFAULT,
        thread_scope: LLMThreadScope | None = None,
        prompt_spec: PromptSpec | None = None,
    ) -> tuple[T, str]:
        self._response_counter += 1
        response_id = f"fake-resp-{self._response_counter}"

        self.call_log.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "schema": schema.__name__,
                "effort": effort,
                "max_tokens": max_tokens,
                "previous_response_id": previous_response_id,
                "prompt_cache_key": prompt_cache_key,
                "transport": transport,
                "thread_scope": thread_scope,
                "prompt_spec": prompt_spec,
            }
        )

        if schema is LearningUnitOutput:
            return _fake_learning_unit(user_prompt), response_id  # type: ignore[return-value]
        elif schema is FeedbackOutput:
            return (
                _fake_feedback(user_prompt, correct=self._next_feedback_correct),
                response_id,
            )  # type: ignore[return-value]
        elif schema is TopicSeedsOutput:
            import json

            target_count = int(json.loads(user_prompt)["target_count"])
            return (
                TopicSeedsOutput(candidates=_DEFAULT_SEEDS.candidates[:target_count]),
                response_id,
            )  # type: ignore[return-value]
        elif schema is LemmaTypeOutput:
            import json

            candidate = LexicalCandidate.model_validate(json.loads(user_prompt)["candidate"])
            lemma_type = _guess_fake_lemma_type(
                candidate.lemma,
                part_of_speech=candidate.part_of_speech,
                is_proper_name=candidate.is_proper_name,
            )
            return (
                LemmaTypeOutput(
                    lemma=candidate.lemma,
                    lemma_type=lemma_type,
                    part_of_speech=_fake_pos_for_type(
                        lemma_type,
                        candidate.part_of_speech,
                    ),
                    sense_key=candidate.sense_key_proposal,
                    sense_gloss_ru=candidate.sense_gloss_ru,
                    is_proper_name=lemma_type == "proper_noun",
                    lexical_register=_fake_resolved_register(candidate),
                    register_evidence="Deterministic fake register classification.",
                    number_behavior=_fake_number_behavior(lemma_type),
                    number_behavior_evidence="Deterministic fake number behavior.",
                    classification_evidence="Deterministic fake lemma-type heuristic.",
                    confidence=1.0,
                ),
                response_id,
            )  # type: ignore[return-value]
        elif schema is LemmaFormsOutput:
            import json

            payload = json.loads(user_prompt)
            if "candidate" in payload:
                return (
                    LemmaFormsOutput.model_validate(payload["candidate"]),
                    response_id,
                )  # type: ignore[return-value]
            lemma = str(payload["lemma"])
            resolved_lemma_type = str(payload["resolved_lemma_type"])
            slot_results = []
            for raw_slot in payload["projection"]["target_slots"]:
                slot_id = str(raw_slot["slot_id"])
                raw_surface = _fake_form_for_slot(lemma, slot_id)
                roles = [str(role) for role in raw_slot["component_roles"]]
                tokens = raw_surface.split()
                if len(tokens) != len(roles):
                    tokens = [f"{lemma}_{slot_id}_{index}" for index in range(len(roles))]
                surface = " ".join(tokens)
                variants = [
                    LemmaFormVariant(
                        variant_key=str(raw_variant["variant_key"]),
                        language_register=str(raw_variant["language_register"]),
                        surface_shape=str(raw_slot["surface_shape"]),
                        form_fi=surface,
                        components=[
                            LemmaFormComponent(role=role, text_fi=token)
                            for role, token in zip(roles, tokens, strict=True)
                        ],
                    )
                    for raw_variant in raw_slot["variants"]
                ]
                slot_results.append(
                    LemmaSlotResult(
                        slot_id=slot_id,
                        applicability="applicable",
                        applicability_evidence="Deterministic fake applicability.",
                        variants=variants,
                    )
                )
            gradation_not_applicable = resolved_lemma_type == "invariant"
            return (
                LemmaFormsOutput(
                    lemma=lemma,
                    lemma_type=resolved_lemma_type,
                    slot_results=slot_results,
                    consonant_gradation=ConsonantGradationAssessment(
                        status=("not_applicable" if gradation_not_applicable else "absent"),
                        evidence_basis=(
                            "not_applicable"
                            if gradation_not_applicable
                            else "full_paradigm_analysis"
                        ),
                        explanation=(
                            "Deterministic fake non-inflecting assessment."
                            if gradation_not_applicable
                            else "Deterministic fake full-paradigm assessment."
                        ),
                        alternations=[],
                    ),
                ),
                response_id,
            )  # type: ignore[return-value]
        elif schema is UnitValidationOutput:
            return _DEFAULT_UNIT_VALIDATION, response_id  # type: ignore[return-value]
        else:
            raise ValueError(f"No fake response for schema: {schema.__name__}")


class FakeBatchCollector:
    """Test double for BatchLLMCollector that delegates to FakeLLMClient."""

    def __init__(self, fake_llm: FakeLLMClient) -> None:
        self._fake_llm = fake_llm
        self._pending: list[dict[str, Any]] = []

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def fork(self) -> FakeBatchCollector:
        return FakeBatchCollector(self._fake_llm)

    def add_request(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel],
        max_tokens: int,
        custom_id: str | None = None,
    ) -> str:
        cid = custom_id or f"fake-batch-{len(self._pending)}"
        self._pending.append(
            {
                "custom_id": cid,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "schema": schema,
                "max_tokens": max_tokens,
            }
        )
        return cid

    def clear(self) -> None:
        self._pending.clear()

    async def submit_and_wait(self) -> dict[str, Any]:
        return await self.submit_requests(list(self._pending))

    async def submit_requests(self, requests: list[Any]) -> dict[str, Any]:
        from yki.llm.batch_collector import BatchResult

        results: dict[str, BatchResult] = {}
        pending_entries: list[dict[str, Any]] = []
        for entry in requests:
            if isinstance(entry, dict):
                pending_entries.append(dict(entry))
                continue
            pending_entries.append(
                {
                    "custom_id": entry.custom_id,
                    "system_prompt": entry.system_prompt,
                    "user_prompt": entry.user_prompt,
                    "schema": entry.schema,
                    "max_tokens": entry.max_tokens,
                }
            )
        self._pending.clear()
        for entry in pending_entries:
            cid = entry["custom_id"]
            try:
                parsed, _ = await self._fake_llm.generate(
                    system_prompt=entry["system_prompt"],
                    user_prompt=entry["user_prompt"],
                    schema=entry["schema"],
                    max_tokens=entry["max_tokens"],
                )
                results[cid] = BatchResult(custom_id=cid, parsed=parsed)
            except Exception as exc:
                results[cid] = BatchResult(custom_id=cid, error=str(exc))
        return results

    async def prepare_and_upload(self, requests: list[Any]) -> Any:
        from yki.llm.batch_collector import BatchRequest, PreparedBatch

        entries: list[dict[str, Any]] = []
        for entry in requests:
            if isinstance(entry, dict):
                entries.append(dict(entry))
            else:
                entries.append(
                    {
                        "custom_id": entry.custom_id,
                        "system_prompt": entry.system_prompt,
                        "user_prompt": entry.user_prompt,
                        "schema": entry.schema,
                        "max_tokens": entry.max_tokens,
                    }
                )
        self._last_prepared_entries = entries
        lookup: dict[str, BatchRequest] = {}
        for e in entries:
            br = BatchRequest(
                custom_id=e["custom_id"],
                model="fake",
                system_prompt=e["system_prompt"],
                user_prompt=e["user_prompt"],
                schema=e["schema"],
                max_tokens=e["max_tokens"],
            )
            lookup[e["custom_id"]] = br
        return PreparedBatch(
            input_gcs_uri="gs://fake-bucket/input.jsonl",
            output_gcs_prefix="gs://fake-bucket/output/",
            request_count=len(entries),
            request_lookup=lookup,
        )

    async def create_vertex_job(self, input_gcs_uri: str, output_gcs_prefix: str) -> str:
        return "fake-job-name"

    async def submit_detached(self, requests: list[Any]) -> Any:
        from yki.llm.batch_collector import SubmittedBatchJob

        prepared = await self.prepare_and_upload(requests)
        job_name = await self.create_vertex_job(prepared.input_gcs_uri, prepared.output_gcs_prefix)
        return SubmittedBatchJob(
            job_name=job_name,
            input_gcs_uri=prepared.input_gcs_uri,
            output_gcs_prefix=prepared.output_gcs_prefix,
            request_count=prepared.request_count,
            request_lookup=prepared.request_lookup,
        )

    async def poll_job(self, job_name: str) -> Any:
        return type("FakeJob", (), {"state": type("S", (), {"value": "JOB_STATE_SUCCEEDED"})()})()

    async def get_job_state(self, job_name: str) -> str:
        return self._fake_job_state if hasattr(self, "_fake_job_state") else "JOB_STATE_SUCCEEDED"

    def set_fake_job_state(self, state: str) -> None:
        self._fake_job_state = state

    async def download_results(
        self,
        output_gcs_prefix: str,
        request_lookup: dict[str, Any],
        *,
        batch_job_name: str = "",
        record_item_traces: bool = False,
    ) -> tuple[dict[str, Any], Any]:
        from yki.llm.batch_collector import BatchResult
        from yki.llm.client import LLMTokenUsageTotals

        _ = output_gcs_prefix, batch_job_name, record_item_traces
        results: dict[str, BatchResult] = {}
        requested_custom_ids = {
            getattr(request, "custom_id", "")
            for request in request_lookup.values()
            if getattr(request, "custom_id", "")
        }
        entries = getattr(self, "_last_prepared_entries", [])
        for entry in entries:
            cid = entry["custom_id"]
            if cid not in requested_custom_ids:
                continue
            try:
                parsed, _ = await self._fake_llm.generate(
                    system_prompt=entry["system_prompt"],
                    user_prompt=entry["user_prompt"],
                    schema=entry["schema"],
                    max_tokens=entry["max_tokens"],
                )
                results[cid] = BatchResult(custom_id=cid, parsed=parsed)
            except Exception as exc:
                results[cid] = BatchResult(custom_id=cid, error=str(exc))
        return results, LLMTokenUsageTotals()


class FakeKorpClient:
    """Deterministic in-memory Korp client for tests."""

    def __init__(self) -> None:
        self.call_log: list[dict[str, Any]] = []
        self._frequencies: dict[tuple[str, str], int] = {}
        self._concordance: dict[tuple[str, str], list[str]] = {}
        self._corpus_info: dict[str, CorpusInfo | None] = {}
        self._surface_distributions: dict[tuple[str, str, str], CorpusSurfaceDistribution] = {}
        self._failure: Exception | None = None

    def set_frequency(self, lemma: str, corpus: str, frequency: int) -> None:
        self._frequencies[(lemma, corpus)] = frequency
        if corpus not in self._corpus_info:
            self.set_corpus_info(corpus)
        self.set_surface_distribution(
            lemma=lemma,
            corpus=corpus,
            observations=[(lemma, frequency, float(frequency))] if frequency > 0 else [],
            sum_absolute=frequency,
            sum_per_million=float(frequency),
        )

    def set_concordance(self, lemma: str, corpus: str, lines: list[str]) -> None:
        self._concordance[(lemma, corpus)] = lines

    def set_corpus_info(
        self,
        corpus: str,
        *,
        revision: str = "test-revision",
        size: int | None = 1_000_000,
        positional_attributes: tuple[str, ...] = ("word", "lemma", "pos"),
        structural_attributes: tuple[str, ...] = (),
    ) -> None:
        self._corpus_info[corpus] = CorpusInfo(
            corpus=corpus,
            revision=revision,
            size=size,
            positional_attributes=positional_attributes,
            structural_attributes=structural_attributes,
        )

    def set_surface_distribution(
        self,
        *,
        lemma: str,
        corpus: str,
        observations: list[tuple[str, int, float]],
        pos: str = "",
        status: KorpDistributionStatus = "observed",
        sum_absolute: int | None = None,
        sum_per_million: float | None = None,
        error_code: str = "",
    ) -> None:
        if corpus not in self._corpus_info:
            self.set_corpus_info(corpus)
        typed_observations = tuple(
            SurfaceCount(surface=surface, absolute=absolute, per_million=relative)
            for surface, absolute, relative in observations
        )
        observed = status == "observed"
        self._surface_distributions[(lemma, pos, corpus)] = CorpusSurfaceDistribution(
            corpus=corpus,
            status=status,
            method=SURFACE_DISTRIBUTION_METHOD,
            cqp_query=HttpKorpClient.lemma_cqp_query(lemma=lemma, pos=pos),
            query_pos=pos,
            corpus_info=self._corpus_info.get(corpus),
            sum_absolute=(
                sum(item.absolute for item in typed_observations)
                if observed and sum_absolute is None
                else sum_absolute
            ),
            sum_per_million=(
                sum(item.per_million for item in typed_observations)
                if observed and sum_per_million is None
                else sum_per_million
            ),
            observations=typed_observations if observed else (),
            error_code=error_code,
        )

    def set_failure(self, exc: Exception | None) -> None:
        """Make every Korp call raise *exc*, simulating a Korp outage.

        Calls are still recorded in ``call_log`` first, so tests can assert the
        production code actually consulted Korp before degrading.
        """
        self._failure = exc

    async def word_frequencies(
        self,
        cqp_query: str,
        corpora: list[str],
        groupby: str = "lemma",
    ) -> list[FrequencyEntry]:
        lemma = self._extract_lemma(cqp_query)
        self.call_log.append(
            {
                "method": "word_frequencies",
                "cqp_query": cqp_query,
                "corpora": corpora,
                "groupby": groupby,
            }
        )
        if self._failure is not None:
            raise self._failure
        return [
            FrequencyEntry(
                lemma=lemma,
                corpus=corpus,
                frequency=self._frequencies.get((lemma, corpus), 0),
            )
            for corpus in corpora
        ]

    async def corpus_info(self, corpora: list[str]) -> dict[str, CorpusInfo | None]:
        self.call_log.append({"method": "corpus_info", "corpora": list(corpora)})
        if self._failure is not None:
            raise self._failure
        return {corpus: self._corpus_info.get(corpus) for corpus in corpora}

    async def lemma_surface_distribution(
        self,
        *,
        lemma: str,
        corpora: list[str],
        pos: str = "",
    ) -> LemmaSurfaceDistribution:
        query = HttpKorpClient.lemma_cqp_query(lemma=lemma, pos=pos)
        self.call_log.append(
            {
                "method": "lemma_surface_distribution",
                "lemma": lemma,
                "corpora": list(corpora),
                "pos": pos,
                "cqp_query": query,
            }
        )
        if self._failure is not None:
            raise self._failure
        blocks = []
        for corpus in corpora:
            configured = self._surface_distributions.get((lemma, pos, corpus))
            if configured is not None:
                blocks.append(configured)
                continue
            blocks.append(
                CorpusSurfaceDistribution(
                    corpus=corpus,
                    status="unavailable",
                    method=SURFACE_DISTRIBUTION_METHOD,
                    cqp_query=query,
                    query_pos=pos,
                    corpus_info=self._corpus_info.get(corpus),
                    sum_absolute=None,
                    sum_per_million=None,
                    observations=(),
                    error_code="not_configured",
                )
            )
        return LemmaSurfaceDistribution(
            lemma=lemma,
            query_pos=pos,
            cqp_query=query,
            method=SURFACE_DISTRIBUTION_METHOD,
            corpora=tuple(blocks),
        )

    async def concordance(
        self,
        cqp_query: str,
        corpus: str,
        limit: int = 10,
    ) -> list[str]:
        lemma = self._extract_lemma(cqp_query)
        self.call_log.append(
            {
                "method": "concordance",
                "cqp_query": cqp_query,
                "corpus": corpus,
                "limit": limit,
            }
        )
        if self._failure is not None:
            raise self._failure
        return self._concordance.get((lemma, corpus), [])[:limit]

    @staticmethod
    def _extract_lemma(cqp_query: str) -> str:
        match = re.search(r'lemma="([^"]+)"', cqp_query)
        return match.group(1) if match else ""
