"""Machine-readable inventory of the current prompt/runtime surface.

The inventory is intentionally read-only and derived from production symbols.
The immutable Phase-0 snapshot remains a separate historical artifact.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import platform
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from yki.llm import prompts as prompt_module
from yki.llm import prompt_spec as prompt_spec_module
from yki.llm.schemas import (
    ConsonantGradationAssessment,
    LemmaFormComponent,
    LemmaFormVariant,
    LearningUnitOutput,
    LemmaSlotResult,
    LexicalCandidate,
    LexicalPartOfSpeech,
    LexicalRegister,
    LemmaFormsOutput,
)

INVENTORY_VERSION = 5
INVENTORY_REVIEW_DATE = "2026-08-26"
PROJECT_ROOT = Path(__file__).resolve().parents[3]
TEXT_PROVIDER_CONTINUITY = prompt_spec_module.PROVIDER_CONTINUITY_POLICY

TRUST_CLASSES = {
    "trusted_policy": "Versioned local policy or configuration.",
    "validated_persisted": "Persisted domain data that passed application validation.",
    "validated_checkpoint": (
        "Provider-derived structured data that passed the task schema and relevant local "
        "identity checks, then was checkpointed for recovery; it remains task data, not policy."
    ),
    "untrusted_provider": "Text or structured data produced by a provider.",
    "untrusted_user": "Telegram learner input.",
    "mixed_trust_payload": (
        "Typed task data containing validated state and possibly provider/user text; "
        "the adapter keeps the whole payload below developer authority."
    ),
}


def _surface(
    *,
    surface_id: str,
    status: str,
    system_symbol: str | None,
    user_template_symbol: str | None,
    builder: str | None,
    schema: str | None,
    runtime_owner: str,
    provider_path: str,
    thread_scope: str,
    budget_setting: str | None,
    input_trust: dict[str, str],
    prompt_spec_task_id: str | None = None,
    known_gaps: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "id": surface_id,
        "status": status,
        "system_symbol": system_symbol,
        "user_template_symbol": user_template_symbol,
        "builder": builder,
        "schema": schema,
        "runtime_owner": runtime_owner,
        "provider_path": provider_path,
        "thread_scope": thread_scope,
        "budget_setting": budget_setting,
        "prompt_spec_task_id": prompt_spec_task_id,
        "input_trust": input_trust,
        "known_gaps": list(known_gaps),
    }


SURFACE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    _surface(
        surface_id="topic_seed_generation",
        status="production",
        system_symbol="yki.llm.prompts:TOPIC_SEEDS_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_topic_seeds_user_prompt",
        schema="yki.llm.schemas:TopicSeedsOutput",
        runtime_owner="yki.core.prefetch.runtime:RuntimeSupplyAdapter._anchor_lemma",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=shared_content(topic_id,cefr_level,mode)"
        ),
        budget_setting="YKI_TOPIC_SEEDS_MAX_OUTPUT_TOKENS",
        prompt_spec_task_id="topic_seed_generation",
        input_trust={
            "topic/mode/cefr": "trusted_policy",
            "seed_vector/corpus_profile": "trusted_policy",
            "existing_lemmas": "validated_persisted",
        },
        known_gaps=("No production second-pass seed QA.",),
    ),
    _surface(
        surface_id="lemma_type_resolution",
        status="production",
        system_symbol="yki.llm.prompts:LEMMA_TYPE_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_lemma_type_user_prompt",
        schema="yki.llm.schemas:LemmaTypeOutput",
        runtime_owner="yki.core.prefetch.runtime:RuntimeSupplyAdapter._prepare_anchor",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=shared_content(topic_id,cefr_level,mode)"
        ),
        budget_setting="YKI_LEMMA_TYPE_MAX_OUTPUT_TOKENS",
        prompt_spec_task_id="lemma_type_resolution",
        input_trust={
            "candidate": "mixed_trust_payload",
            "topic/mode/cefr": "trusted_policy",
            "lemma_type_definitions/selection_rules": "trusted_policy",
        },
        known_gaps=(),
    ),
    _surface(
        surface_id="lemma_forms_generation",
        status="production",
        system_symbol="yki.llm.prompts:LEMMA_FORMS_GENERATION_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_lemma_forms_user_prompt",
        schema="yki.llm.schemas:LemmaFormsOutput",
        runtime_owner="yki.core.prefetch.runtime:RuntimeSupplyAdapter._prepare_anchor",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=shared_content(topic_id,cefr_level,mode)"
        ),
        budget_setting="YKI_LEMMA_FORMS_MAX_OUTPUT_TOKENS",
        prompt_spec_task_id="lemma_forms_generation",
        input_trust={
            "lemma/sense/resolved_lemma_type": "validated_checkpoint",
            "topic/mode/cefr": "trusted_policy",
            "target_catalog_block": "trusted_policy",
        },
        known_gaps=(),
    ),
    _surface(
        surface_id="lemma_forms_validation",
        status="production",
        system_symbol="yki.llm.prompts:LEMMA_FORMS_VALIDATION_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_lemma_forms_validate_user_prompt",
        schema="yki.llm.schemas:LemmaFormsOutput",
        runtime_owner="yki.core.prefetch.runtime:RuntimeSupplyAdapter._prepare_anchor",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=shared_content(topic_id,cefr_level,mode)"
        ),
        budget_setting="YKI_LEMMA_FORMS_MAX_OUTPUT_TOKENS",
        prompt_spec_task_id="lemma_forms_validation",
        input_trust={
            "lemma/sense/resolved_lemma_type": "validated_checkpoint",
            "topic/mode/cefr": "trusted_policy",
            "candidate_forms": "untrusted_provider",
            "target_catalog_block": "trusted_policy",
        },
        known_gaps=(),
    ),
    _surface(
        surface_id="learning_unit_generation",
        status="production",
        system_symbol="yki.llm.prompts:LEARNING_UNIT_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_generate_unit_user_prompt",
        schema="yki.llm.schemas:LearningUnitOutput",
        runtime_owner="yki.core.prefetch.runtime:RuntimeSupplyContentGenerator",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=shared_content(topic_id,cefr_level,mode)"
        ),
        budget_setting="YKI_PREFETCH_UNIT_MAX_OUTPUT_TOKENS",
        prompt_spec_task_id="learning_unit_generation",
        input_trust={
            "topic/mode/cefr/seed_vector": "trusted_policy",
            "target identity/lexical morphology/register": "validated_persisted",
        },
        known_gaps=(),
    ),
    _surface(
        surface_id="learning_unit_validation",
        status="production",
        system_symbol="yki.llm.prompts:UNIT_VALIDATION_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_validate_unit_user_prompt",
        schema="yki.llm.schemas:UnitValidationOutput",
        runtime_owner="yki.core.prefetch.runtime:RuntimeSupplyValidator",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=shared_content(topic_id,cefr_level,mode)"
        ),
        budget_setting="min(2048,YKI_PREFETCH_UNIT_MAX_OUTPUT_TOKENS)",
        prompt_spec_task_id="learning_unit_validation",
        input_trust={
            "topic/mode/cefr": "trusted_policy",
            "target identity/lexical morphology/register": "validated_persisted",
            "candidate": "untrusted_provider",
        },
        known_gaps=("Blind history isolation still uses the same provider/model for QA.",),
    ),
    _surface(
        surface_id="learner_feedback",
        status="production",
        system_symbol="yki.llm.prompts:FEEDBACK_SYSTEM_PROMPT",
        user_template_symbol=None,
        builder="yki.llm.prompts:build_feedback_user_prompt",
        schema="yki.llm.schemas:FeedbackOutput",
        runtime_owner="yki.core.session:SessionOrchestrator.evaluate_answer",
        provider_path="text",
        thread_scope=(
            f"{TEXT_PROVIDER_CONTINUITY}; audit=learner_feedback(user_id,topic_id,cefr_level,mode)"
        ),
        budget_setting="YKI_FEEDBACK_MAX_OUTPUT_TOKENS",
        prompt_spec_task_id="learner_feedback",
        input_trust={
            "exercise/target identity": "validated_persisted",
            "learner_answer": "untrusted_user",
        },
        known_gaps=(),
    ),
    _surface(
        surface_id="codex_turn_envelope",
        status="production_adapter",
        system_symbol="yki.llm.prompt_spec:CODEX_TASK_AUTHORITY_PREFIX",
        user_template_symbol=None,
        builder="yki.llm.prompt_spec:build_turn_envelope",
        schema=None,
        runtime_owner="yki.llm.codex_client:CodexLLMClient.generate",
        provider_path="codex",
        thread_scope="one fresh persistent thread per provider attempt; caller scope is audit only",
        budget_setting="natural-language hint only",
        input_trust={
            "task system prompt": "trusted_policy",
            "typed task payload": "mixed_trust_payload",
        },
        known_gaps=(),
    ),
    _surface(
        surface_id="openai_tts_instructions",
        status="production_non_codex",
        system_symbol="yki.audio.tts:TTS_INSTRUCTIONS",
        user_template_symbol=None,
        builder=None,
        schema=None,
        runtime_owner="yki.audio.tts:OpenAITTSService.get_or_create_card_audio",
        provider_path="direct_openai_audio",
        thread_scope="none",
        budget_setting=None,
        input_trust={"finnish card text": "validated_persisted"},
        known_gaps=(),
    ),
)

SHARED_PROMPT_FRAGMENTS = (
    "yki.llm.prompts:COMMON_SYSTEM_PROMPT",
    "yki.llm.prompts:_YKI_MODE_RULES",
    "yki.llm.prompts:_REAL_LIFE_MODE_RULES",
    "yki.llm.prompts:_LEMMA_FORMS_MORPHOLOGY_CONTRACT",
)

SCHEMA_RESOURCES = (
    "yki.llm.schemas:LearningUnitOutput",
    "yki.llm.schemas:FeedbackOutput",
    "yki.llm.schemas:UnitValidationOutput",
    "yki.llm.schemas:TopicSeedsOutput",
    "yki.llm.schemas:LemmaTypeOutput",
    "yki.llm.schemas:LemmaFormsOutput",
)

POLICY_SOURCES = {
    "content/lemma_form_catalog.yml": "Morphology and curriculum projection policy.",
    "content/themes.toml": "Topic, seed, and YKI-area context.",
    "src/yki/core/prefetch/runtime.py": "Prompt/runtime bindings and supplied dynamic data.",
    "src/yki/core/unit_quality.py": "Deterministic learning-unit quality checks.",
    "src/yki/llm/prompt_spec.py": "Versioned prompt identity and Codex authority boundary.",
    "src/yki/llm/thread_scope.py": "Semantic audit scope for isolated provider attempts.",
    "doc/contracts/llm-content.md": "Provider, prompt, schema, and content contract.",
    "doc/contracts/learner-flow.md": "Learner-facing pedagogy and session contract.",
    "doc/contracts/storage.md": "Lexical and content identity contract.",
    "doc/contracts/shared-supply.md": "Stable-supply execution contract.",
    "doc/contracts/observability.md": "Trace and evidence contract.",
    "doc/contracts/live-testing.md": "Live acceptance and provider-isolation contract.",
}

SURFACE_CONTRACT_CLAUSES = {
    "topic_seed_generation": (
        "doc/contracts/llm-content.md:LC13,LC34,LC48a",
        "doc/contracts/shared-supply.md:P13",
    ),
    "lemma_type_resolution": (
        "doc/contracts/llm-content.md:LC14,LC35,LC43",
        "doc/contracts/shared-supply.md:P14",
    ),
    "lemma_forms_generation": (
        "doc/contracts/llm-content.md:LC15,LC35,LC45",
        "doc/contracts/shared-supply.md:P14,P15",
        "doc/contracts/storage.md:S17,S18",
    ),
    "lemma_forms_validation": (
        "doc/contracts/llm-content.md:LC15,LC35,LC45,LC46",
        "doc/contracts/shared-supply.md:P14,P15",
        "doc/contracts/storage.md:S17,S18",
    ),
    "learning_unit_generation": (
        "doc/contracts/llm-content.md:LC10,LC16,LC24-LC35",
        "doc/contracts/learner-flow.md:LF2,LF4-LF8",
        "doc/contracts/shared-supply.md:P21",
    ),
    "learning_unit_validation": (
        "doc/contracts/llm-content.md:LC12,LC36-LC40",
        "doc/contracts/shared-supply.md:P21,P23",
    ),
    "learner_feedback": (
        "doc/contracts/llm-content.md:LC11,LC24-LC33",
        "doc/contracts/learner-flow.md:LF9,LF33-LF35",
    ),
    "codex_turn_envelope": (
        "doc/contracts/llm-content.md:LC2a,LC6-LC9a,LC18-LC25",
        "doc/contracts/storage.md:S32a",
    ),
    "openai_tts_instructions": (
        "doc/contracts/llm-content.md:LC9",
        "doc/contracts/learner-flow.md:LF16,LF46",
    ),
}

DUPLICATE_RULE_GROUPS = (
    {
        "id": "structured_json_only",
        "summary": "JSON-only output is reinforced by common policy and Codex authority.",
        "locations": (
            "yki.llm.prompts:COMMON_SYSTEM_PROMPT",
            "yki.llm.prompt_spec:build_turn_envelope",
            "task-specific developer policies",
        ),
    },
    {
        "id": "learning_unit_identity_equality",
        "summary": "Target identity is intentionally checked by generation, QA, and local gates.",
        "locations": (
            "yki.llm.prompts:LEARNING_UNIT_SYSTEM_PROMPT",
            "yki.llm.prompts:UNIT_VALIDATION_SYSTEM_PROMPT",
            "yki.core.unit_quality:collect_unit_quality_issues",
        ),
    },
    {
        "id": "mode_register_policy",
        "summary": "One shared YKI/real-life policy is embedded in relevant PromptSpecs.",
        "locations": (
            "yki.llm.prompts:_YKI_MODE_RULES",
            "yki.llm.prompts:_REAL_LIFE_MODE_RULES",
            "generation and validation system prompts",
        ),
    },
    {
        "id": "lemma_form_constraints",
        "summary": "Distinct generation and validation policies share one morphology contract.",
        "locations": (
            "yki.llm.prompts:LEMMA_FORMS_GENERATION_SYSTEM_PROMPT",
            "yki.llm.prompts:LEMMA_FORMS_VALIDATION_SYSTEM_PROMPT",
            "yki.llm.prompt_inputs:LemmaFormsGenerationInput",
            "yki.llm.prompt_inputs:LemmaFormsValidationInput",
        ),
    },
)

UNUSED_BUILDER_ARGUMENTS: tuple[dict[str, object], ...] = ()


def _resolve(reference: str) -> Any:
    module_name, attribute_path = reference.split(":", maxsplit=1)
    value: Any = import_module(module_name)
    for part in attribute_path.split("."):
        value = getattr(value, part)
    return value


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _artifact(reference: str) -> dict[str, Any]:
    value = _resolve(reference)
    if isinstance(value, str):
        text = value
        artifact_type = "text"
    elif inspect.isfunction(value) or inspect.ismethod(value):
        text = inspect.getsource(value)
        artifact_type = "callable_source"
    else:
        raise TypeError(f"unsupported prompt artifact {reference}: {type(value).__name__}")
    artifact = {
        "reference": reference,
        "type": artifact_type,
        "characters": len(text),
        "sha256": _sha256_text(text),
    }
    if artifact_type == "callable_source":
        artifact["parameters"] = list(inspect.signature(value).parameters)
    return artifact


def _schema_artifact(reference: str) -> dict[str, Any]:
    schema = _resolve(reference)
    if not inspect.isclass(schema) or not issubclass(schema, BaseModel):
        raise TypeError(f"inventory schema is not a Pydantic model: {reference}")
    canonical = json.dumps(
        schema.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return {
        "reference": reference,
        "sha256": _sha256_text(canonical),
        "json_schema_characters": len(canonical),
        "extra_policy": str(schema.model_config.get("extra", "ignore")),
    }


def _file_artifact(relative_path: str, purpose: str) -> dict[str, Any]:
    path = PROJECT_ROOT / relative_path
    payload = path.read_bytes()
    return {
        "path": relative_path,
        "purpose": purpose,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _package_version(package: str) -> str:
    try:
        return version(package)
    except PackageNotFoundError:
        return "not-installed"


def _rendered_samples() -> dict[str, str]:
    unit = LearningUnitOutput(
        dialogue_fi="— Puhutko suomea?\n— Puhun vähän.",
        dialogue_ru="— Ты говоришь по-фински?\n— Я немного говорю.",
        target_lemma="puhua",
        target_form_fi="puhun",
        form_focus="ind_pres_act_aff_1sg",
        target_phrase_fi="Puhun vähän.",
        target_phrase_ru="Я немного говорю.",
        grammar_note_standard="Начальная форма: puhua",
        grammar_note_advanced="Начальная форма: puhua\nЗначение: говорить на языке",
        exercise_type="fill_blank",
        exercise_prompt="Вставь нужную форму: Я немного говорю — ___.",
        correct_answer="Puhun vähän.",
        hints=[],
    )
    lexical_candidate = LexicalCandidate(
        lemma="puhua",
        part_of_speech=LexicalPartOfSpeech.VERB,
        sense_gloss_ru="говорить на языке",
        sense_key_proposal="inventory:puhua",
        is_proper_name=False,
        lexical_register=LexicalRegister.STANDARD,
        register_evidence="Нейтральная общеупотребительная лемма.",
        topic_fit="Подходит к теме работы и языковых навыков.",
        confidence=0.9,
    )
    catalog_block = {
        "lemma_type": "verb_full",
        "gradation_policy": "assess_full_paradigm",
        "target_slots": [
            {
                "slot_id": "inf1_basic",
                "morph": {"verb_form": "infinitive", "variant": "inf1"},
                "surface_shape": "synthetic",
                "component_roles": ["lexical"],
                "variants": [
                    {
                        "variant_key": "canonical",
                        "language_register": "standard",
                    }
                ],
                "allow_rare_but_valid": False,
            }
        ],
    }
    candidate_forms = LemmaFormsOutput(
        lemma="puhua",
        lemma_type="verb_full",
        slot_results=[
            LemmaSlotResult(
                slot_id="inf1_basic",
                applicability="applicable",
                applicability_evidence="Representative inventory realization.",
                variants=[
                    LemmaFormVariant(
                        variant_key="canonical",
                        language_register="standard",
                        form_fi="puhua",
                        surface_shape="synthetic",
                        components=[LemmaFormComponent(role="lexical", text_fi="puhua")],
                    )
                ],
            )
        ],
        consonant_gradation=ConsonantGradationAssessment(
            status="absent",
            evidence_basis="full_paradigm_analysis",
            explanation="Representative inventory assessment.",
            alternations=[],
        ),
    )
    definitions = {
        "verb_full": {
            "family": "verbal",
            "description": "Productive Finnish verb with the signed full projection.",
            "form_key_fields": ["lemma", "sense_key"],
            "korp_pos": "VERB",
            "publishable": True,
            "number_behavior": "not_applicable",
            "gradation_policy": "assess_full_paradigm",
        }
    }
    feedback_render = prompt_module.build_feedback_user_prompt(
        mode="yki",
        exercise_type=unit.exercise_type,
        exercise_prompt=unit.exercise_prompt,
        correct_answer=unit.correct_answer,
        learner_answer="puhun",
        target_lemma="puhua",
        target_form_fi="puhun",
        form_focus="ind_pres_act_aff_1sg",
    )
    return {
        "topic_seed_generation": prompt_module.build_topic_seeds_user_prompt(
            topic_name="Работа",
            topic_id="work.employment",
            mode="yki",
            cefr="A2",
            seed_vector=("työ", "ammatti"),
            existing_lemmas=("työ",),
            corpus_weight_profile=(
                {"corpus": "Yle", "purpose": "frequency prior", "weight": 1.0},
            ),
            target_count=12,
        ),
        "lemma_type_resolution": prompt_module.build_lemma_type_user_prompt(
            candidate=lexical_candidate,
            topic_name="Работа",
            topic_id="work.employment",
            mode="yki",
            cefr="A2",
            seed_vector=("työ", "ammatti"),
            lemma_type_definitions=definitions,
            selection_rules=("Choose the matching type.",),
        ),
        "lemma_forms_generation": prompt_module.build_lemma_forms_user_prompt(
            lemma="puhua",
            topic_name="Работа",
            topic_id="work.employment",
            mode="yki",
            cefr="A2",
            seed_vector=("työ", "ammatti"),
            resolved_lemma_type="verb_full",
            sense_key="inventory:puhua",
            sense_gloss_ru="говорить на языке",
            target_catalog_block=catalog_block,
        ),
        "lemma_forms_validation": prompt_module.build_lemma_forms_validate_user_prompt(
            lemma="puhua",
            topic_name="Работа",
            topic_id="work.employment",
            mode="yki",
            cefr="A2",
            seed_vector=("työ", "ammatti"),
            candidate=candidate_forms,
            resolved_lemma_type="verb_full",
            sense_key="inventory:puhua",
            sense_gloss_ru="говорить на языке",
            target_catalog_block=catalog_block,
        ),
        "learning_unit_generation": prompt_module.build_generate_unit_user_prompt(
            topic_name="Работа",
            topic_id="work.employment",
            cefr="A2",
            mode="yki",
            seed_vector=("työ", "ammatti"),
            target_lemma="puhua",
            required_target_form="puhun",
            required_form_focus="ind_pres_act_aff_1sg",
            lemma_type="verb_full",
            part_of_speech="verb",
            lexical_register="standard",
            sense_gloss_ru="говорить на языке",
            has_consonant_gradation=False,
            consonant_gradation=candidate_forms.consonant_gradation,
            target_form_register="standard",
        ),
        "learning_unit_validation": prompt_module.build_validate_unit_user_prompt(
            mode="yki",
            topic_name="Работа",
            topic_id="work.employment",
            cefr="A2",
            seed_vector=("työ", "ammatti"),
            target_lemma="puhua",
            required_target_form="puhun",
            required_form_focus="ind_pres_act_aff_1sg",
            lemma_type="verb_full",
            part_of_speech="verb",
            lexical_register="standard",
            sense_gloss_ru="говорить на языке",
            has_consonant_gradation=False,
            consonant_gradation=candidate_forms.consonant_gradation,
            target_form_register="standard",
            candidate=unit,
        ),
        "learner_feedback": feedback_render,
        "codex_turn_envelope": prompt_spec_module.build_turn_envelope(
            prompt_spec_module.get_prompt_spec(prompt_spec_module.LEARNER_FEEDBACK),
            rendered_request=feedback_render,
            max_tokens=1024,
        ),
    }


def _validate_declarations() -> None:
    surface_ids = {surface["id"] for surface in SURFACE_DEFINITIONS}
    if len(surface_ids) != len(SURFACE_DEFINITIONS):
        raise RuntimeError("prompt surface ids must be unique")
    if set(SURFACE_CONTRACT_CLAUSES) != surface_ids:
        raise RuntimeError(
            "surface contract mapping drift: "
            f"missing={sorted(surface_ids - set(SURFACE_CONTRACT_CLAUSES))} "
            f"stale={sorted(set(SURFACE_CONTRACT_CLAUSES) - surface_ids)}"
        )
    declared_prompt_specs = {
        str(surface["prompt_spec_task_id"])
        for surface in SURFACE_DEFINITIONS
        if surface["prompt_spec_task_id"] is not None
    }
    if declared_prompt_specs != set(prompt_spec_module.PROMPT_SPECS):
        raise RuntimeError(
            "PromptSpec registry drift: "
            f"missing={sorted(set(prompt_spec_module.PROMPT_SPECS) - declared_prompt_specs)} "
            f"stale={sorted(declared_prompt_specs - set(prompt_spec_module.PROMPT_SPECS))}"
        )

    declared_prompt_symbols = set(SHARED_PROMPT_FRAGMENTS)
    declared_builders: set[str] = set()
    for surface in SURFACE_DEFINITIONS:
        for key in ("system_symbol", "user_template_symbol"):
            reference = surface[key]
            if isinstance(reference, str) and reference.startswith("yki.llm.prompts:"):
                declared_prompt_symbols.add(reference)
        builder = surface["builder"]
        if isinstance(builder, str) and builder.startswith("yki.llm.prompts:"):
            declared_builders.add(builder)

    discovered_prompt_symbols = {
        f"yki.llm.prompts:{name}"
        for name, value in vars(prompt_module).items()
        if isinstance(value, str)
        and (
            "PROMPT" in name
            or name
            in {
                "_YKI_MODE_RULES",
                "_REAL_LIFE_MODE_RULES",
                "_LEMMA_FORMS_MORPHOLOGY_CONTRACT",
            }
        )
    }
    discovered_builders = {
        f"yki.llm.prompts:{name}"
        for name, value in vars(prompt_module).items()
        if inspect.isfunction(value) and name.startswith("build_") and name.endswith("_prompt")
    }
    discovered_schemas = {
        f"yki.llm.schemas:{spec.output_schema_name}"
        for spec in prompt_spec_module.PROMPT_SPECS.values()
    }
    failures: list[str] = []
    if declared_prompt_symbols != discovered_prompt_symbols:
        failures.append(
            "prompt symbols drift: "
            f"missing={sorted(discovered_prompt_symbols - declared_prompt_symbols)} "
            f"stale={sorted(declared_prompt_symbols - discovered_prompt_symbols)}"
        )
    if declared_builders != discovered_builders:
        failures.append(
            "prompt builders drift: "
            f"missing={sorted(discovered_builders - declared_builders)} "
            f"stale={sorted(declared_builders - discovered_builders)}"
        )
    if set(SCHEMA_RESOURCES) != discovered_schemas:
        failures.append(
            "schema resources drift: "
            f"missing={sorted(discovered_schemas - set(SCHEMA_RESOURCES))} "
            f"stale={sorted(set(SCHEMA_RESOURCES) - discovered_schemas)}"
        )
    if failures:
        raise RuntimeError("; ".join(failures))


def build_prompt_surface_inventory() -> dict[str, Any]:
    """Return a deterministic JSON-serializable snapshot of prompt surfaces."""
    _validate_declarations()
    samples = _rendered_samples()
    expected_sample_ids = {
        surface["id"] for surface in SURFACE_DEFINITIONS if surface["builder"] is not None
    }
    if set(samples) != expected_sample_ids:
        raise RuntimeError(
            "rendered sample drift: "
            f"missing={sorted(expected_sample_ids - set(samples))} "
            f"stale={sorted(set(samples) - expected_sample_ids)}"
        )

    surfaces: list[dict[str, Any]] = []
    for definition in SURFACE_DEFINITIONS:
        surface = dict(definition)
        surface["contract_clauses"] = list(SURFACE_CONTRACT_CLAUSES[definition["id"]])
        references = [
            reference
            for reference in (
                definition["system_symbol"],
                definition["user_template_symbol"],
                definition["builder"],
            )
            if reference is not None
        ]
        surface["artifacts"] = [_artifact(reference) for reference in references]
        if definition["schema"] is not None:
            surface["output_schema"] = _schema_artifact(definition["schema"])
        prompt_spec_task_id = definition["prompt_spec_task_id"]
        if prompt_spec_task_id is not None:
            surface["prompt_spec"] = prompt_spec_module.get_prompt_spec(
                prompt_spec_task_id
            ).as_dict()
        if definition["id"] in samples:
            rendered = samples[definition["id"]]
            surface["representative_render"] = {
                "characters": len(rendered),
                "sha256": _sha256_text(rendered),
            }
        surfaces.append(surface)

    from yki import defaults

    return {
        "inventory_version": INVENTORY_VERSION,
        "review_date": INVENTORY_REVIEW_DATE,
        "runtime": {
            "python": platform.python_version(),
            "packages": {
                name: _package_version(name)
                for name in (
                    "openai-codex",
                    "openai-codex-cli-bin",
                    "openai",
                    "pydantic",
                    "pytest",
                    "ruff",
                )
            },
            "default_text_model": defaults.DEFAULT_TEXT_MODEL,
            "default_codex_reasoning_effort": defaults.DEFAULT_CODEX_REASONING_EFFORT,
            "content_policy_version": defaults.DEFAULT_CONTENT_POLICY_VERSION,
            "output_token_defaults": {
                "feedback": defaults.DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
                "topic_seeds": defaults.DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS,
                "lemma_type": defaults.DEFAULT_LEMMA_TYPE_MAX_OUTPUT_TOKENS,
                "lemma_forms": defaults.DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS,
                "learning_unit": defaults.DEFAULT_PREFETCH_UNIT_MAX_OUTPUT_TOKENS,
                "retry_ceiling": defaults.DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
            },
        },
        "trust_classes": TRUST_CLASSES,
        "duplicate_rule_groups": DUPLICATE_RULE_GROUPS,
        "unused_builder_arguments": UNUSED_BUILDER_ARGUMENTS,
        "shared_prompt_fragments": [_artifact(reference) for reference in SHARED_PROMPT_FRAGMENTS],
        "schema_resources": [_schema_artifact(reference) for reference in SCHEMA_RESOURCES],
        "policy_sources": [
            _file_artifact(path, purpose) for path, purpose in POLICY_SOURCES.items()
        ],
        "surfaces": surfaces,
    }


def build_prompt_surface_fingerprint(
    inventory: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the compact content fingerprint used by the checked-in baseline."""
    current = inventory or build_prompt_surface_inventory()
    return {
        "inventory_version": current["inventory_version"],
        "review_date": current["review_date"],
        "runtime": current["runtime"],
        "shared_prompt_fragments": {
            artifact["reference"]: artifact["sha256"]
            for artifact in current["shared_prompt_fragments"]
        },
        "schema_resources": {
            artifact["reference"]: artifact["sha256"] for artifact in current["schema_resources"]
        },
        "policy_sources": {
            artifact["path"]: artifact["sha256"] for artifact in current["policy_sources"]
        },
        "surfaces": {
            surface["id"]: {
                "artifact_hashes": {
                    artifact["reference"]: artifact["sha256"] for artifact in surface["artifacts"]
                },
                "representative_render": surface.get("representative_render"),
                "schema_hash": (
                    surface["output_schema"]["sha256"] if "output_schema" in surface else None
                ),
                "status": surface["status"],
            }
            for surface in current["surfaces"]
        },
    }


def main() -> int:
    """Print the current inventory as stable, human-readable JSON."""
    print(
        json.dumps(
            build_prompt_surface_inventory(),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through the module command
    raise SystemExit(main())
