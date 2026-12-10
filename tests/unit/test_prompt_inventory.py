from __future__ import annotations

import json
import re
from importlib import import_module
from pathlib import Path

from yki.llm.prompt_inventory import (
    PROJECT_ROOT,
    TEXT_PROVIDER_CONTINUITY,
    TRUST_CLASSES,
    build_prompt_surface_fingerprint,
    build_prompt_surface_inventory,
    main,
)
from yki.llm.prompt_spec import PROVIDER_CONTINUITY_POLICY

BASELINE_PATH = PROJECT_ROOT / "tests" / "fixtures" / "prompts" / "prompt_surface_baseline.json"
EXPECTED_SURFACE_IDS = {
    "codex_turn_envelope",
    "learner_feedback",
    "learning_unit_generation",
    "learning_unit_validation",
    "lemma_forms_generation",
    "lemma_forms_validation",
    "lemma_type_resolution",
    "openai_tts_instructions",
    "topic_seed_generation",
}
HISTORICAL_SURFACE_IDS = EXPECTED_SURFACE_IDS | {
    "lemma_forms_regeneration_diagnostic",
    "topic_seed_validation_diagnostic",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _resolve(reference: str) -> object:
    module_name, attribute_path = reference.split(":", maxsplit=1)
    value: object = import_module(module_name)
    for part in attribute_path.split("."):
        value = getattr(value, part)
    return value


def test_prompt_inventory_is_complete_deterministic_and_json_serializable() -> None:
    first = build_prompt_surface_inventory()
    second = build_prompt_surface_inventory()

    assert first == second
    assert TEXT_PROVIDER_CONTINUITY == PROVIDER_CONTINUITY_POLICY
    json.dumps(first, ensure_ascii=False, sort_keys=True)
    surfaces = {surface["id"]: surface for surface in first["surfaces"]}
    assert set(surfaces) == EXPECTED_SURFACE_IDS
    assert {surface["status"] for surface in surfaces.values()} == {
        "production",
        "production_adapter",
        "production_non_codex",
    }
    assert all(surface["contract_clauses"] for surface in surfaces.values())
    assert all(
        trust_class in TRUST_CLASSES
        for surface in surfaces.values()
        for trust_class in surface["input_trust"].values()
    )
    structured = {
        surface["id"]: surface for surface in surfaces.values() if surface["schema"] is not None
    }
    assert all(
        surface["prompt_spec"]["task_id"] == surface_id
        for surface_id, surface in structured.items()
    )
    assert all(
        SHA256_RE.fullmatch(surface["prompt_spec"]["fingerprint"])
        for surface in structured.values()
    )
    for surface_id in ("lemma_forms_generation", "lemma_forms_validation"):
        trust = surfaces[surface_id]["input_trust"]
        assert trust["lemma/sense/resolved_lemma_type"] == "validated_checkpoint"
        assert trust["target_catalog_block"] == "trusted_policy"
        assert all("projection" not in field_name for field_name in trust)
    assert surfaces["lemma_type_resolution"]["input_trust"]["candidate"] == ("mixed_trust_payload")
    for surface_id in EXPECTED_SURFACE_IDS - {
        "codex_turn_envelope",
        "openai_tts_instructions",
    }:
        assert surfaces[surface_id]["thread_scope"].startswith(TEXT_PROVIDER_CONTINUITY)


def test_prompt_inventory_references_real_runtime_owners_and_builders() -> None:
    inventory = build_prompt_surface_inventory()

    for surface in inventory["surfaces"]:
        if surface["runtime_owner"] != "none":
            assert _resolve(surface["runtime_owner"])
        if surface["builder"] is not None:
            assert callable(_resolve(surface["builder"]))


def test_prompt_inventory_records_hashes_without_embedding_rendered_prompts() -> None:
    inventory = build_prompt_surface_inventory()

    for artifact in inventory["shared_prompt_fragments"]:
        assert SHA256_RE.fullmatch(artifact["sha256"])
    for artifact in inventory["schema_resources"]:
        assert SHA256_RE.fullmatch(artifact["sha256"])
    for artifact in inventory["policy_sources"]:
        assert SHA256_RE.fullmatch(artifact["sha256"])
    for surface in inventory["surfaces"]:
        for artifact in surface["artifacts"]:
            assert SHA256_RE.fullmatch(artifact["sha256"])
        rendered = surface.get("representative_render")
        if rendered is not None:
            assert set(rendered) == {"characters", "sha256"}
            assert rendered["characters"] > 0
            assert SHA256_RE.fullmatch(rendered["sha256"])


def test_checked_in_phase0_baseline_remains_an_immutable_historical_snapshot() -> None:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    current = build_prompt_surface_fingerprint()

    assert baseline["baseline_id"] == "prompt-system-phase0-2026-08-25"
    assert baseline["provider_calls"] == 0
    assert GIT_SHA_RE.fullmatch(baseline["source_revision"])
    assert baseline["fingerprint"]["inventory_version"] == 1
    assert current["inventory_version"] > baseline["fingerprint"]["inventory_version"]
    assert set(baseline["fingerprint"]["surfaces"]) == HISTORICAL_SURFACE_IDS


def test_prompt_inventory_cli_prints_valid_json(capsys) -> None:
    assert main() == 0
    output = json.loads(capsys.readouterr().out)
    assert {surface["id"] for surface in output["surfaces"]} == EXPECTED_SURFACE_IDS
    assert output["runtime"]["default_text_model"] == "gpt-5.6-sol"


def test_phase0_baseline_path_is_inside_the_repository() -> None:
    assert isinstance(BASELINE_PATH, Path)
    assert BASELINE_PATH.is_relative_to(PROJECT_ROOT)
