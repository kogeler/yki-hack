#!/usr/bin/env python3
"""Audit live provider identity and isolated Codex-attempt evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

EXPECTED_CODEX_INPUT_CONTRACT = "typed_task_json_v1"
EXPECTED_PROVIDER_CONTINUITY_POLICY = (
    "codex:fresh_thread_per_attempt;"
    "openai:caller_managed_explicit_response_chaining;"
    "google:stateless"
)
_CODEX_NON_TOOL_ITEM_TYPES = frozenset({"userMessage", "agentMessage", "reasoning"})


def _installed_version(distribution: str) -> str:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return "unknown"


EXPECTED_CODEX_SDK_VERSION = _installed_version("openai-codex")
EXPECTED_CODEX_RUNTIME_VERSION = _installed_version("openai-codex-cli-bin")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--basetemp", required=True, type=Path)
    parser.add_argument("--expected-provider", required=True)
    parser.add_argument("--expected-model")
    parser.add_argument("--expected-transport")
    parser.add_argument("--expected-reasoning-effort")
    parser.add_argument("--require-traces", action="store_true")
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def _read_entries(db_path: Path) -> list[dict[str, object]]:
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM llm_trace_entries ORDER BY id").fetchall()
    return [dict(row) | {"trace_db": str(db_path)} for row in rows]


def _reasoning_effort_from_provider_payload(payload: object) -> str:
    """Extract the normalized effort from any supported provider request shape."""
    if not isinstance(payload, dict):
        return ""
    direct = payload.get("effort") or payload.get("reasoning_effort")
    if direct:
        return str(direct).strip().lower()
    reasoning = payload.get("reasoning")
    if isinstance(reasoning, dict) and reasoning.get("effort"):
        return str(reasoning["effort"]).strip().lower()
    thinking_config = payload.get("thinkingConfig")
    if isinstance(thinking_config, dict):
        budget_to_effort = {1024: "low", 8192: "medium", 24576: "high"}
        try:
            budget = int(thinking_config.get("thinkingBudget"))
        except (TypeError, ValueError):
            budget = -1
        if budget in budget_to_effort:
            return budget_to_effort[budget]
    for nested_key in ("request", "generationConfig"):
        nested_effort = _reasoning_effort_from_provider_payload(payload.get(nested_key))
        if nested_effort:
            return nested_effort
    return ""


def _text(value: object) -> str:
    return str(value or "").strip()


def _sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _content_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json_hash(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _content_hash(canonical)


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def main() -> int:
    args = _parse_args()
    trace_dbs = sorted(args.basetemp.rglob("llm_trace.sqlite"))
    entries = [entry for db_path in trace_dbs for entry in _read_entries(db_path)]
    providers = sorted({_text(entry.get("provider")) for entry in entries})
    models = sorted({_text(entry.get("model")) for entry in entries})
    requested_transports = sorted({_text(entry.get("transport_requested")) for entry in entries})
    actual_transports = sorted({_text(entry.get("transport_actual")) for entry in entries})
    error_entries = [entry for entry in entries if _text(entry.get("error_text"))]
    missing_raw_traces: list[str] = []
    malformed_raw_traces: list[str] = []
    reasoning_efforts: set[str] = set()
    traces_without_reasoning_effort: list[str] = []

    codex_thread_ids: set[str] = set()
    codex_attempt_ids: set[str] = set()
    codex_thread_ids_by_trace_db: dict[str, set[str]] = {}
    codex_scope_threads_by_trace_db: dict[str, dict[str, set[str]]] = {}
    codex_thread_trace_dbs: dict[str, set[str]] = {}
    codex_attempt_trace_dbs: dict[str, set[str]] = {}
    codex_thread_trace_counts: Counter[str] = Counter()
    codex_attempt_trace_counts: Counter[str] = Counter()
    codex_traces_without_thread: list[str] = []
    codex_traces_without_scope: list[str] = []
    codex_traces_without_attempt: list[str] = []
    codex_attempt_evidence: dict[str, dict[str, str]] = {}
    codex_identity_failures: list[str] = []

    for entry in entries:
        trace_id = _text(entry.get("trace_id"))
        trace_db = Path(_text(entry.get("trace_db")))
        raw_path = trace_db.parent / _text(entry.get("file_relpath"))
        if not raw_path.is_file():
            missing_raw_traces.append(str(raw_path))
            continue
        payload = _load_json(raw_path)
        if payload is None:
            malformed_raw_traces.append(str(raw_path))
            traces_without_reasoning_effort.append(trace_id)
            if _text(entry.get("provider")).lower() == "codex":
                codex_traces_without_thread.append(trace_id)
            continue

        request = payload.get("request")
        request = request if isinstance(request, dict) else {}
        provider_payload = request.get("provider_payload")
        provider_payload = provider_payload if isinstance(provider_payload, dict) else {}
        response = payload.get("response")
        response = response if isinstance(response, dict) else {}
        response_provider_payload = response.get("provider_payload")
        response_provider_payload = (
            response_provider_payload if isinstance(response_provider_payload, dict) else {}
        )
        reasoning_effort = _reasoning_effort_from_provider_payload(provider_payload)
        if reasoning_effort:
            reasoning_efforts.add(reasoning_effort)
        else:
            traces_without_reasoning_effort.append(trace_id)

        if _text(entry.get("provider")).lower() != "codex":
            continue

        prompt_identity = payload.get("prompt_identity")
        prompt_identity = prompt_identity if isinstance(prompt_identity, dict) else {}
        attempt_payload = payload.get("attempt")
        attempt_payload = attempt_payload if isinstance(attempt_payload, dict) else {}
        thread_scope = provider_payload.get("thread_scope")
        thread_id = _text(entry.get("thread_id") or provider_payload.get("thread_id"))
        provider_attempt_id = _text(
            entry.get("provider_attempt_id")
            or attempt_payload.get("provider_attempt_id")
            or provider_payload.get("provider_attempt_id")
        )
        task_id = _text(entry.get("prompt_task_id") or prompt_identity.get("task_id"))
        prompt_version = _text(entry.get("prompt_version") or prompt_identity.get("version"))
        prompt_fingerprint = _text(
            entry.get("prompt_fingerprint") or prompt_identity.get("fingerprint")
        )
        prompt_content_hash = _text(
            entry.get("prompt_content_hash") or prompt_identity.get("content_hash")
        )
        schema_hash = _text(entry.get("schema_hash") or prompt_identity.get("schema_hash"))
        provider_attempt_no = entry.get("provider_attempt_no") or attempt_payload.get(
            "provider_attempt_no"
        )
        thread_role = _text(entry.get("thread_role") or attempt_payload.get("thread_role"))
        provider_outcome = _text(
            entry.get("provider_outcome") or attempt_payload.get("provider_outcome")
        )
        tool_attestation = _text(
            entry.get("tool_attestation") or attempt_payload.get("tool_attestation")
        )
        cleanup_status = _text(
            entry.get("cleanup_status") or attempt_payload.get("cleanup_status")
        )
        sdk_version = _text(entry.get("sdk_version") or attempt_payload.get("sdk_version"))
        runtime_version = _text(
            entry.get("runtime_version") or attempt_payload.get("runtime_version")
        )

        for field in (
            "provider",
            "model",
            "transport_requested",
            "transport_actual",
            "schema_name",
        ):
            if _text(entry.get(field)) != _text(payload.get(field)):
                codex_identity_failures.append(f"{trace_id}: {field} index/raw mismatch")
        if _text(payload.get("trace_id")) != trace_id:
            codex_identity_failures.append(f"{trace_id}: trace_id index/raw mismatch")
        if _text(payload.get("call_kind")) != "online_call":
            codex_identity_failures.append(f"{trace_id}: raw call_kind is not online_call")

        if thread_id:
            codex_thread_ids.add(thread_id)
            codex_thread_ids_by_trace_db.setdefault(str(trace_db), set()).add(thread_id)
            codex_thread_trace_dbs.setdefault(thread_id, set()).add(str(trace_db))
            codex_thread_trace_counts[thread_id] += 1
        else:
            codex_traces_without_thread.append(trace_id)
        if provider_attempt_id:
            codex_attempt_ids.add(provider_attempt_id)
            codex_attempt_trace_dbs.setdefault(provider_attempt_id, set()).add(str(trace_db))
            codex_attempt_trace_counts[provider_attempt_id] += 1
        else:
            codex_traces_without_attempt.append(trace_id)
        if not isinstance(thread_scope, dict):
            codex_traces_without_scope.append(trace_id)
            scope_key = ""
        else:
            scope_key = json.dumps(thread_scope, sort_keys=True, separators=(",", ":"))
            codex_scope_threads_by_trace_db.setdefault(str(trace_db), {}).setdefault(
                scope_key,
                set(),
            ).add(thread_id)

        evidence = {
            "provider_attempt_id": provider_attempt_id,
            "thread_id": thread_id,
            "scope_key": scope_key,
            "task_id": task_id,
            "thread_role": thread_role,
            "prompt_fingerprint": prompt_fingerprint,
        }
        if thread_id:
            codex_attempt_evidence[thread_id] = evidence

        indexed_raw_pairs = (
            ("thread_id", entry.get("thread_id"), provider_payload.get("thread_id")),
            (
                "provider_attempt_id",
                entry.get("provider_attempt_id"),
                attempt_payload.get("provider_attempt_id"),
            ),
            ("prompt_task_id", entry.get("prompt_task_id"), prompt_identity.get("task_id")),
            (
                "prompt_fingerprint",
                entry.get("prompt_fingerprint"),
                prompt_identity.get("fingerprint"),
            ),
            (
                "prompt_version",
                entry.get("prompt_version"),
                prompt_identity.get("version"),
            ),
            (
                "prompt_content_hash",
                entry.get("prompt_content_hash"),
                prompt_identity.get("content_hash"),
            ),
            ("schema_hash", entry.get("schema_hash"), prompt_identity.get("schema_hash")),
            (
                "provider_attempt_no",
                entry.get("provider_attempt_no"),
                attempt_payload.get("provider_attempt_no"),
            ),
            (
                "provider_outcome",
                entry.get("provider_outcome"),
                attempt_payload.get("provider_outcome"),
            ),
            (
                "tool_attestation",
                entry.get("tool_attestation"),
                attempt_payload.get("tool_attestation"),
            ),
            (
                "cleanup_status",
                entry.get("cleanup_status"),
                attempt_payload.get("cleanup_status"),
            ),
            ("thread_role", entry.get("thread_role"), attempt_payload.get("thread_role")),
            ("sdk_version", entry.get("sdk_version"), attempt_payload.get("sdk_version")),
            (
                "runtime_version",
                entry.get("runtime_version"),
                attempt_payload.get("runtime_version"),
            ),
        )
        for field, indexed, raw in indexed_raw_pairs:
            if _text(indexed) != _text(raw):
                codex_identity_failures.append(f"{trace_id}: {field} index/raw mismatch")
        provider_payload_pairs = (
            ("model", entry.get("model"), provider_payload.get("model")),
            ("thread_id", entry.get("thread_id"), provider_payload.get("thread_id")),
            (
                "provider_attempt_id",
                entry.get("provider_attempt_id"),
                provider_payload.get("provider_attempt_id"),
            ),
            (
                "provider_attempt_no",
                entry.get("provider_attempt_no"),
                provider_payload.get("provider_attempt_no"),
            ),
            ("sdk_version", entry.get("sdk_version"), provider_payload.get("sdk_version")),
            (
                "runtime_version",
                entry.get("runtime_version"),
                provider_payload.get("runtime_version"),
            ),
        )
        for field, indexed, raw in provider_payload_pairs:
            if _text(indexed) != _text(raw):
                codex_identity_failures.append(
                    f"{trace_id}: {field} index/provider-payload mismatch"
                )
        if provider_payload.get("previous_response_id_behavior") != "ignored":
            codex_identity_failures.append(
                f"{trace_id}: previous_response_id behavior is not ignored"
            )
        if provider_payload.get("prompt_cache_key_behavior") != "ignored":
            codex_identity_failures.append(f"{trace_id}: prompt_cache_key behavior is not ignored")
        if provider_payload.get("thread_config") != {"web_search": "disabled"}:
            codex_identity_failures.append(
                f"{trace_id}: Codex thread does not explicitly disable web search"
            )
        required_values = {
            "task_id": task_id,
            "prompt_version": prompt_version,
            "thread_role": thread_role,
            "sdk_version": sdk_version,
            "runtime_version": runtime_version,
        }
        for field, value in required_values.items():
            if not value:
                codex_identity_failures.append(f"{trace_id}: missing {field}")
        if sdk_version != EXPECTED_CODEX_SDK_VERSION:
            codex_identity_failures.append(
                f"{trace_id}: sdk_version={sdk_version!r}, expected {EXPECTED_CODEX_SDK_VERSION!r}"
            )
        if runtime_version != EXPECTED_CODEX_RUNTIME_VERSION:
            codex_identity_failures.append(
                f"{trace_id}: runtime_version={runtime_version!r}, "
                f"expected {EXPECTED_CODEX_RUNTIME_VERSION!r}"
            )
        if not _sha256(prompt_fingerprint):
            codex_identity_failures.append(f"{trace_id}: invalid prompt_fingerprint")
        if not _sha256(prompt_content_hash):
            codex_identity_failures.append(f"{trace_id}: invalid prompt_content_hash")
        if not _sha256(schema_hash):
            codex_identity_failures.append(f"{trace_id}: invalid schema_hash")
        if not isinstance(provider_attempt_no, int) or provider_attempt_no < 1:
            codex_identity_failures.append(f"{trace_id}: invalid provider_attempt_no")

        expected_scope_fields = {
            "scope_kind",
            "user_id",
            "topic_id",
            "cefr_level",
            "mode",
        }
        if isinstance(thread_scope, dict):
            if set(thread_scope) != expected_scope_fields:
                codex_identity_failures.append(f"{trace_id}: thread_scope fields mismatch")
            scope_kind = thread_scope.get("scope_kind")
            user_id = thread_scope.get("user_id")
            topic_id = thread_scope.get("topic_id")
            cefr_level = thread_scope.get("cefr_level")
            mode = thread_scope.get("mode")
            if scope_kind not in {"shared_content", "learner_feedback"}:
                codex_identity_failures.append(f"{trace_id}: invalid thread_scope kind")
            if (
                not isinstance(user_id, int)
                or isinstance(user_id, bool)
                or (scope_kind == "shared_content" and user_id != 0)
                or (scope_kind == "learner_feedback" and user_id <= 0)
            ):
                codex_identity_failures.append(f"{trace_id}: invalid thread_scope user_id")
            if not isinstance(topic_id, str) or not topic_id or topic_id != topic_id.strip():
                codex_identity_failures.append(f"{trace_id}: invalid thread_scope topic_id")
            if cefr_level not in {"A1", "A2", "B1", "B2"}:
                codex_identity_failures.append(f"{trace_id}: invalid thread_scope cefr_level")
            if mode not in {"yki", "real_life"}:
                codex_identity_failures.append(f"{trace_id}: invalid thread_scope mode")

        system_prompt = request.get("system_prompt")
        if (
            not isinstance(system_prompt, str)
            or _content_hash(system_prompt) != prompt_content_hash
        ):
            codex_identity_failures.append(
                f"{trace_id}: developer instructions do not match prompt_content_hash"
            )
        output_schema = provider_payload.get("output_schema")
        if not isinstance(output_schema, dict) or _json_hash(output_schema) != schema_hash:
            codex_identity_failures.append(
                f"{trace_id}: strict output schema does not match schema_hash"
            )
        provider_prompt_spec = provider_payload.get("prompt_spec")
        if not isinstance(provider_prompt_spec, dict):
            codex_identity_failures.append(f"{trace_id}: missing provider prompt_spec")
        else:
            expected_prompt_spec = {
                "task_id": task_id,
                "semantic_version": prompt_version,
                "fingerprint": prompt_fingerprint,
                "content_hash": prompt_content_hash,
                "schema_hash": schema_hash,
                "role": thread_role,
            }
            for field, expected in expected_prompt_spec.items():
                if _text(provider_prompt_spec.get(field)) != _text(expected):
                    codex_identity_failures.append(
                        f"{trace_id}: provider prompt_spec {field} mismatch"
                    )
            if _text(provider_prompt_spec.get("input_contract")) != (
                EXPECTED_CODEX_INPUT_CONTRACT
            ):
                codex_identity_failures.append(
                    f"{trace_id}: provider prompt_spec input_contract mismatch"
                )
            if not _text(provider_prompt_spec.get("input_schema_name")):
                codex_identity_failures.append(
                    f"{trace_id}: provider prompt_spec missing input_schema_name"
                )
            if not _sha256(_text(provider_prompt_spec.get("input_schema_hash"))):
                codex_identity_failures.append(
                    f"{trace_id}: provider prompt_spec invalid input_schema_hash"
                )
            if _text(provider_prompt_spec.get("continuity_policy")) != (
                EXPECTED_PROVIDER_CONTINUITY_POLICY
            ):
                codex_identity_failures.append(
                    f"{trace_id}: provider prompt_spec continuity_policy mismatch"
                )
            fingerprint_identity = {
                "content_hash": _text(provider_prompt_spec.get("content_hash")),
                "content_policy_ids": provider_prompt_spec.get("content_policy_ids"),
                "continuity_policy": _text(provider_prompt_spec.get("continuity_policy")),
                "input_contract": _text(provider_prompt_spec.get("input_contract")),
                "input_schema_hash": _text(provider_prompt_spec.get("input_schema_hash")),
                "input_schema_name": _text(provider_prompt_spec.get("input_schema_name")),
                "model_policy_id": _text(provider_prompt_spec.get("model_policy_id")),
                "output_schema_name": _text(provider_prompt_spec.get("schema_name")),
                "reasoning_policy_id": _text(provider_prompt_spec.get("reasoning_policy_id")),
                "requires_independent_qa": provider_prompt_spec.get("requires_independent_qa"),
                "role": _text(provider_prompt_spec.get("role")),
                "schema_hash": _text(provider_prompt_spec.get("schema_hash")),
                "semantic_version": _text(provider_prompt_spec.get("semantic_version")),
                "task_id": _text(provider_prompt_spec.get("task_id")),
            }
            if (
                not isinstance(fingerprint_identity["content_policy_ids"], list)
                or not all(
                    isinstance(value, str) for value in fingerprint_identity["content_policy_ids"]
                )
                or not isinstance(fingerprint_identity["requires_independent_qa"], bool)
                or any(
                    not value
                    for key, value in fingerprint_identity.items()
                    if key
                    not in {
                        "content_policy_ids",
                        "requires_independent_qa",
                    }
                )
            ):
                codex_identity_failures.append(
                    f"{trace_id}: provider prompt_spec fingerprint inputs are incomplete"
                )
            elif _json_hash(fingerprint_identity) != prompt_fingerprint:
                codex_identity_failures.append(
                    f"{trace_id}: provider prompt_spec composite fingerprint mismatch"
                )

        user_prompt = request.get("user_prompt")
        try:
            turn_envelope = json.loads(user_prompt) if isinstance(user_prompt, str) else None
        except json.JSONDecodeError:
            turn_envelope = None
        if not isinstance(turn_envelope, dict):
            codex_identity_failures.append(f"{trace_id}: invalid canonical turn envelope")
        else:
            canonical_envelope = json.dumps(
                turn_envelope,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            if user_prompt != canonical_envelope:
                codex_identity_failures.append(f"{trace_id}: turn envelope is not canonical JSON")
            expected_envelope_fields = {
                "input_contract",
                "output_budget_hint_tokens",
                "payload",
                "prompt_fingerprint",
                "prompt_version",
                "task_id",
            }
            if set(turn_envelope) != expected_envelope_fields:
                codex_identity_failures.append(f"{trace_id}: turn envelope fields mismatch")
            for field, expected in (
                ("task_id", task_id),
                ("prompt_version", prompt_version),
                ("prompt_fingerprint", prompt_fingerprint),
            ):
                if _text(turn_envelope.get(field)) != expected:
                    codex_identity_failures.append(f"{trace_id}: turn envelope {field} mismatch")
            if turn_envelope.get("input_contract") != EXPECTED_CODEX_INPUT_CONTRACT:
                codex_identity_failures.append(f"{trace_id}: invalid turn input_contract")
            if isinstance(provider_prompt_spec, dict) and turn_envelope.get(
                "input_contract"
            ) != provider_prompt_spec.get("input_contract"):
                codex_identity_failures.append(
                    f"{trace_id}: turn/provider input_contract mismatch"
                )
            turn_payload = turn_envelope.get("payload")
            if not isinstance(turn_payload, dict) or not turn_payload:
                codex_identity_failures.append(
                    f"{trace_id}: turn payload must be a non-empty typed object"
                )
            budget = turn_envelope.get("output_budget_hint_tokens")
            if not isinstance(budget, int) or isinstance(budget, bool) or budget < 1:
                codex_identity_failures.append(f"{trace_id}: invalid turn output budget")
            elif budget != provider_payload.get("max_tokens_budget"):
                codex_identity_failures.append(f"{trace_id}: turn/provider output budget mismatch")
        item_types = response_provider_payload.get("item_types")
        if not isinstance(item_types, list) or not item_types:
            codex_identity_failures.append(
                f"{trace_id}: response has no attested Codex turn item types"
            )
        elif not all(isinstance(item_type, str) and item_type for item_type in item_types):
            codex_identity_failures.append(
                f"{trace_id}: response contains invalid Codex turn item types"
            )
        else:
            disallowed_item_types = sorted(set(item_types) - _CODEX_NON_TOOL_ITEM_TYPES)
            if disallowed_item_types:
                codex_identity_failures.append(
                    f"{trace_id}: response contains tool/unattestable item types "
                    f"{disallowed_item_types!r}"
                )
        if _text(response_provider_payload.get("status")) != "completed":
            codex_identity_failures.append(f"{trace_id}: raw terminal status is not completed")
        if not _text(response_provider_payload.get("turn_id")):
            codex_identity_failures.append(f"{trace_id}: raw response has no turn_id")
        if response_provider_payload.get("error") is not None:
            codex_identity_failures.append(f"{trace_id}: raw terminal response contains an error")
        if _text(response_provider_payload.get("outcome")) != provider_outcome:
            codex_identity_failures.append(f"{trace_id}: raw response outcome mismatch")
        if _text(response_provider_payload.get("tool_attestation")) != tool_attestation:
            codex_identity_failures.append(f"{trace_id}: raw response tool attestation mismatch")
        if _text(response_provider_payload.get("retry_decision")) != "terminal":
            codex_identity_failures.append(
                f"{trace_id}: completed response retry decision is not terminal"
            )
        if _text(response_provider_payload.get("cleanup_error")):
            codex_identity_failures.append(f"{trace_id}: raw response contains a cleanup error")
        if response.get("error") is not None:
            codex_identity_failures.append(f"{trace_id}: raw trace response contains an error")
        parsed_output = response.get("parsed_output")
        if not isinstance(parsed_output, dict):
            codex_identity_failures.append(f"{trace_id}: raw trace has no parsed output object")
        output_text = response.get("output_text")
        try:
            decoded_output = json.loads(output_text) if isinstance(output_text, str) else None
        except json.JSONDecodeError:
            decoded_output = None
        if not isinstance(output_text, str) or not output_text:
            codex_identity_failures.append(f"{trace_id}: raw trace has no output text")
        elif decoded_output != parsed_output:
            codex_identity_failures.append(
                f"{trace_id}: raw output text and parsed output do not match"
            )
        if response.get("usage") != response_provider_payload.get("usage"):
            codex_identity_failures.append(f"{trace_id}: raw response usage mismatch")
        if provider_outcome != "completed":
            codex_identity_failures.append(
                f"{trace_id}: provider_outcome={provider_outcome!r}, expected 'completed'"
            )
        if tool_attestation != "passed":
            codex_identity_failures.append(
                f"{trace_id}: tool_attestation={tool_attestation!r}, expected 'passed'"
            )
        if cleanup_status != "archived":
            codex_identity_failures.append(
                f"{trace_id}: cleanup_status={cleanup_status!r}, expected 'archived'"
            )

    codex_evidence: list[dict[str, object]] = []
    malformed_codex_evidence: list[str] = []
    for evidence_path in sorted(args.basetemp.rglob("codex_thread_evidence.json")):
        payload = _load_json(evidence_path)
        if payload is None:
            malformed_codex_evidence.append(str(evidence_path))
            continue
        codex_evidence.append(payload | {"evidence_path": str(evidence_path)})

    failures: list[str] = []
    expected_provider = args.expected_provider.strip().lower()
    if trace_dbs and not entries:
        failures.append("LLM trace database exists but contains no entries")
    elif args.require_traces and not entries:
        failures.append("no LLM trace entries found")
    if entries and providers != [expected_provider]:
        failures.append(
            f"provider mismatch: expected={[expected_provider]!r} actual={providers!r}"
        )
    if args.expected_model and entries and models != [args.expected_model]:
        failures.append(f"model mismatch: expected={[args.expected_model]!r} actual={models!r}")
    if args.expected_transport and entries and actual_transports != [args.expected_transport]:
        failures.append(
            "actual transport mismatch: "
            f"expected={[args.expected_transport]!r} actual={actual_transports!r}"
        )
    if args.expected_reasoning_effort and entries:
        expected_effort = args.expected_reasoning_effort.strip().lower()
        if reasoning_efforts != {expected_effort}:
            failures.append(
                "reasoning effort mismatch: "
                f"expected={[expected_effort]!r} actual={sorted(reasoning_efforts)!r}"
            )
        if traces_without_reasoning_effort:
            failures.append(
                f"{len(traces_without_reasoning_effort)} raw traces have no reasoning effort"
            )
    if error_entries:
        failures.append(f"{len(error_entries)} trace entries contain errors")
    if missing_raw_traces:
        failures.append(f"{len(missing_raw_traces)} indexed raw trace files are missing")
    if malformed_raw_traces:
        failures.append(f"{len(malformed_raw_traces)} indexed raw trace files are malformed")

    if expected_provider == "codex" and entries:
        if codex_traces_without_thread:
            failures.append(f"{len(codex_traces_without_thread)} Codex traces have no thread_id")
        if codex_traces_without_scope:
            failures.append(f"{len(codex_traces_without_scope)} Codex traces have no thread_scope")
        if codex_traces_without_attempt:
            failures.append(
                f"{len(codex_traces_without_attempt)} Codex traces have no provider_attempt_id"
            )
        duplicate_threads = {
            thread_id: count
            for thread_id, count in codex_thread_trace_counts.items()
            if count != 1
        }
        if duplicate_threads:
            failures.append(
                "each Codex attempt must use exactly one fresh thread and trace: "
                f"thread_counts={duplicate_threads!r}"
            )
        duplicate_attempts = {
            attempt_id: count
            for attempt_id, count in codex_attempt_trace_counts.items()
            if count != 1
        }
        if duplicate_attempts:
            failures.append(
                "each Codex provider_attempt_id must identify exactly one trace: "
                f"attempt_counts={duplicate_attempts!r}"
            )
        reused_threads = {
            thread_id: sorted(db_paths)
            for thread_id, db_paths in codex_thread_trace_dbs.items()
            if len(db_paths) != 1
        }
        if reused_threads:
            failures.append(
                f"Codex thread ID was reused between live nodeids: threads={reused_threads!r}"
            )
        reused_attempts = {
            attempt_id: sorted(db_paths)
            for attempt_id, db_paths in codex_attempt_trace_dbs.items()
            if len(db_paths) != 1
        }
        if reused_attempts:
            failures.append(
                "Codex provider attempt ID was reused between live nodeids: "
                f"attempts={reused_attempts!r}"
            )
        if codex_identity_failures:
            failures.append(
                "Codex prompt/attempt evidence is incomplete or inconsistent: "
                + "; ".join(codex_identity_failures)
            )
        if malformed_codex_evidence:
            failures.append(
                f"{len(malformed_codex_evidence)} Codex cleanup evidence files are malformed"
            )

        evidence_thread_values = [
            thread
            for item in codex_evidence
            for thread in (
                item.get("threads", []) if isinstance(item.get("threads"), list) else []
            )
        ]
        evidence_threads = [
            thread for thread in evidence_thread_values if isinstance(thread, dict)
        ]
        if any(not isinstance(item.get("threads"), list) for item in codex_evidence):
            failures.append("one or more Codex cleanup evidence files have no threads list")
        if len(evidence_threads) != len(evidence_thread_values):
            failures.append("Codex cleanup evidence threads must be JSON objects")
        if len(codex_evidence) != len(codex_thread_ids_by_trace_db):
            failures.append(
                "Codex cleanup evidence count does not match live nodeids: "
                f"evidence={len(codex_evidence)} trace_databases="
                f"{len(codex_thread_ids_by_trace_db)}"
            )
        if any(item.get("archived") is not True for item in codex_evidence):
            failures.append("one or more Codex live attempts were not finally archived")
        if any(item.get("production_archived") is not True for item in codex_evidence):
            failures.append("one or more Codex attempts required teardown archival")
        if any(_text(item.get("cleanup_error")) for item in codex_evidence):
            failures.append("one or more Codex cleanup evidence files report an error")
        if any(item.get("archived") is not True for item in evidence_threads):
            failures.append("one or more Codex attempt threads were not archived")
        if any(item.get("production_archived") is not True for item in evidence_threads):
            failures.append("one or more Codex attempt threads were not archived in production")
        if any(_text(item.get("lifecycle_state")) != "completed" for item in evidence_threads):
            failures.append("one or more Codex attempt lifecycle rows are not completed")
        if any(_text(item.get("outcome")) != "completed" for item in evidence_threads):
            failures.append("one or more Codex cleanup evidence outcomes are not completed")
        if any(
            _text(item.get("production_cleanup_error"))
            or _text(item.get("emergency_cleanup_error"))
            or item.get("emergency_archived") is True
            for item in evidence_threads
        ):
            failures.append("one or more Codex attempt threads required emergency cleanup")

        evidence_nodeids = {
            _text(item.get("nodeid")) for item in codex_evidence if _text(item.get("nodeid"))
        }
        if len(evidence_nodeids) != len(codex_evidence):
            failures.append("Codex cleanup evidence must contain one unique nodeid per file")
        evidence_thread_counts = Counter(_text(item.get("thread_id")) for item in evidence_threads)
        evidence_attempt_counts = Counter(
            _text(item.get("provider_attempt_id")) for item in evidence_threads
        )
        if evidence_thread_counts.get("") or evidence_attempt_counts.get(""):
            failures.append(
                "each Codex cleanup evidence thread must contain non-empty thread_id and "
                "provider_attempt_id"
            )
        duplicate_evidence_threads = {
            thread_id: count
            for thread_id, count in evidence_thread_counts.items()
            if thread_id and count != 1
        }
        if duplicate_evidence_threads:
            failures.append(
                "each Codex thread_id must appear exactly once in cleanup evidence: "
                f"thread_counts={duplicate_evidence_threads!r}"
            )
        duplicate_evidence_attempts = {
            attempt_id: count
            for attempt_id, count in evidence_attempt_counts.items()
            if attempt_id and count != 1
        }
        if duplicate_evidence_attempts:
            failures.append(
                "each Codex provider_attempt_id must appear exactly once in cleanup evidence: "
                f"attempt_counts={duplicate_evidence_attempts!r}"
            )
        evidence_by_thread: dict[str, dict[str, str]] = {}
        for item in evidence_threads:
            thread_id = _text(item.get("thread_id"))
            scope = item.get("scope")
            evidence_by_thread[thread_id] = {
                "provider_attempt_id": _text(item.get("provider_attempt_id")),
                "thread_id": thread_id,
                "scope_key": (
                    json.dumps(scope, sort_keys=True, separators=(",", ":"))
                    if isinstance(scope, dict)
                    else ""
                ),
                "task_id": _text(item.get("task_id")),
                "thread_role": _text(item.get("thread_role")),
                "prompt_fingerprint": _text(item.get("prompt_fingerprint")),
            }
        if set(evidence_by_thread) != codex_thread_ids:
            failures.append(
                "Codex cleanup evidence thread IDs do not match raw traces: "
                f"evidence={sorted(evidence_by_thread)!r} traces={sorted(codex_thread_ids)!r}"
            )
        if evidence_by_thread != codex_attempt_evidence:
            failures.append(
                "Codex cleanup evidence identities do not match raw traces: "
                f"evidence={evidence_by_thread!r} traces={codex_attempt_evidence!r}"
            )

    summary = {
        "actual_transports": actual_transports,
        "codex_provider_attempt_ids": sorted(codex_attempt_ids),
        "codex_thread_ids": sorted(codex_thread_ids),
        "codex_thread_ids_by_trace_db": {
            path: sorted(thread_ids)
            for path, thread_ids in sorted(codex_thread_ids_by_trace_db.items())
        },
        "codex_thread_cleanup_evidence": codex_evidence,
        "codex_scope_threads_by_trace_db": {
            path: {scope: sorted(thread_ids) for scope, thread_ids in sorted(scopes.items())}
            for path, scopes in sorted(codex_scope_threads_by_trace_db.items())
        },
        "codex_traces_without_attempt": codex_traces_without_attempt,
        "codex_traces_without_thread": codex_traces_without_thread,
        "codex_traces_without_scope": codex_traces_without_scope,
        "errors": len(error_entries),
        "failures": failures,
        "malformed_raw_traces": malformed_raw_traces,
        "missing_raw_traces": missing_raw_traces,
        "malformed_codex_thread_evidence": malformed_codex_evidence,
        "models": models,
        "providers": providers,
        "requested_transports": requested_transports,
        "reasoning_efforts": sorted(reasoning_efforts),
        "trace_databases": [str(path) for path in trace_dbs],
        "trace_entries": len(entries),
        "traces_without_reasoning_effort": traces_without_reasoning_effort,
    }
    rendered = json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True)
    print(rendered)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(f"{rendered}\n", encoding="utf-8")
    return 1 if failures else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
