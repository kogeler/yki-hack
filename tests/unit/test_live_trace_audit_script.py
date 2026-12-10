"""Executable checks for the post-live trace audit."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path


def _scope(topic_id: str = "greetings.basic_hello") -> dict[str, object]:
    return {
        "scope_kind": "shared_content",
        "user_id": 0,
        "topic_id": topic_id,
        "cefr_level": "A1",
        "mode": "yki",
    }


def _create_trace_db(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            """CREATE TABLE llm_trace_entries (
                   id INTEGER PRIMARY KEY,
                   trace_id TEXT NOT NULL,
                   provider TEXT NOT NULL,
                   model TEXT NOT NULL,
                   transport_requested TEXT NOT NULL,
                   transport_actual TEXT NOT NULL,
                   schema_name TEXT NOT NULL,
                   file_relpath TEXT NOT NULL,
                   error_text TEXT NOT NULL,
                   prompt_task_id TEXT NOT NULL,
                   prompt_version TEXT NOT NULL,
                   prompt_fingerprint TEXT NOT NULL,
                   prompt_content_hash TEXT NOT NULL,
                   schema_hash TEXT NOT NULL,
                   provider_attempt_id TEXT NOT NULL,
                   provider_attempt_no INTEGER NOT NULL,
                   provider_outcome TEXT NOT NULL,
                   thread_id TEXT NOT NULL,
                   thread_role TEXT NOT NULL,
                   tool_attestation TEXT NOT NULL,
                   sdk_version TEXT NOT NULL,
                   runtime_version TEXT NOT NULL,
                   cleanup_status TEXT NOT NULL
               )"""
        )


def _identity(
    *,
    index: int,
    thread_id: str,
    thread_scope: dict[str, object] | None = None,
) -> dict[str, object]:
    system_prompt = f"developer-policy-{index}"
    output_schema = {
        "additionalProperties": False,
        "properties": {"marker": {"type": "string"}},
        "required": ["marker"],
        "type": "object",
    }
    canonical_schema = json.dumps(
        output_schema,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    prompt_spec = {
        "task_id": "live_codex_echo_generation",
        "role": "generator",
        "semantic_version": "1.0.0",
        "content_hash": hashlib.sha256(system_prompt.encode()).hexdigest(),
        "schema_name": "ScopedEcho",
        "schema_hash": hashlib.sha256(canonical_schema.encode()).hexdigest(),
        "input_contract": "typed_task_json_v1",
        "input_schema_name": "LiveCodexEchoInput",
        "input_schema_hash": "a" * 64,
        "model_policy_id": "configured_text_model",
        "reasoning_policy_id": "call_reasoning_effort",
        "continuity_policy": (
            "codex:fresh_thread_per_attempt;"
            "openai:caller_managed_explicit_response_chaining;"
            "google:stateless"
        ),
        "requires_independent_qa": False,
        "content_policy_ids": [],
    }
    fingerprint_identity = {
        "content_hash": prompt_spec["content_hash"],
        "content_policy_ids": prompt_spec["content_policy_ids"],
        "continuity_policy": prompt_spec["continuity_policy"],
        "input_contract": prompt_spec["input_contract"],
        "input_schema_hash": prompt_spec["input_schema_hash"],
        "input_schema_name": prompt_spec["input_schema_name"],
        "model_policy_id": prompt_spec["model_policy_id"],
        "output_schema_name": prompt_spec["schema_name"],
        "reasoning_policy_id": prompt_spec["reasoning_policy_id"],
        "requires_independent_qa": prompt_spec["requires_independent_qa"],
        "role": prompt_spec["role"],
        "schema_hash": prompt_spec["schema_hash"],
        "semantic_version": prompt_spec["semantic_version"],
        "task_id": prompt_spec["task_id"],
    }
    prompt_spec["fingerprint"] = hashlib.sha256(
        json.dumps(
            fingerprint_identity,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return {
        "trace_id": f"trace-{index}",
        "provider_attempt_id": f"attempt-{index}",
        "thread_id": thread_id,
        "scope": thread_scope or _scope(),
        "task_id": prompt_spec["task_id"],
        "thread_role": prompt_spec["role"],
        "prompt_version": prompt_spec["semantic_version"],
        "prompt_fingerprint": prompt_spec["fingerprint"],
        "prompt_content_hash": prompt_spec["content_hash"],
        "schema_hash": prompt_spec["schema_hash"],
        "system_prompt": system_prompt,
        "output_schema": output_schema,
        "prompt_spec": prompt_spec,
    }


def _insert_trace(db_path: Path, identity: dict[str, object]) -> None:
    index = int(str(identity["trace_id"]).split("-")[-1])
    raw_name = f"trace-{index}.json"
    prompt_identity = {
        "task_id": identity["task_id"],
        "version": identity["prompt_version"],
        "fingerprint": identity["prompt_fingerprint"],
        "content_hash": identity["prompt_content_hash"],
        "schema_hash": identity["schema_hash"],
    }
    attempt = {
        "provider_attempt_id": identity["provider_attempt_id"],
        "provider_attempt_no": 1,
        "provider_outcome": "completed",
        "thread_id": identity["thread_id"],
        "thread_role": identity["thread_role"],
        "tool_attestation": "passed",
        "sdk_version": "0.147.0",
        "runtime_version": "0.147.0",
        "cleanup_status": "archived",
    }
    (db_path.parent / raw_name).write_text(
        json.dumps(
            {
                "call_kind": "online_call",
                "trace_id": identity["trace_id"],
                "provider": "codex",
                "model": "gpt-5.6-sol",
                "transport_requested": "provider_default",
                "transport_actual": "online",
                "schema_name": "ScopedEcho",
                "request": {
                    "provider_payload": {
                        "effort": "xhigh",
                        "max_tokens_budget": 256,
                        "model": "gpt-5.6-sol",
                        "output_schema": identity["output_schema"],
                        "prompt_spec": identity["prompt_spec"],
                        "thread_id": identity["thread_id"],
                        "thread_scope": identity["scope"],
                        "provider_attempt_id": identity["provider_attempt_id"],
                        "provider_attempt_no": 1,
                        "previous_response_id": None,
                        "previous_response_id_behavior": "ignored",
                        "prompt_cache_key": None,
                        "prompt_cache_key_behavior": "ignored",
                        "thread_config": {"web_search": "disabled"},
                        "sdk_version": "0.147.0",
                        "runtime_version": "0.147.0",
                    },
                    "system_prompt": identity["system_prompt"],
                    "user_prompt": json.dumps(
                        {
                            "input_contract": "typed_task_json_v1",
                            "output_budget_hint_tokens": 256,
                            "payload": {"requested_marker": "marker"},
                            "prompt_fingerprint": identity["prompt_fingerprint"],
                            "prompt_version": identity["prompt_version"],
                            "task_id": identity["task_id"],
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                },
                "response": {
                    "error": None,
                    "output_text": '{"marker":"marker"}',
                    "parsed_output": {"marker": "marker"},
                    "provider_payload": {
                        "cleanup_error": "",
                        "error": None,
                        "item_types": ["agentMessage"],
                        "outcome": "completed",
                        "retry_decision": "terminal",
                        "status": "completed",
                        "tool_attestation": "passed",
                        "turn_id": f"turn-{index}",
                        "usage": None,
                    },
                    "usage": None,
                },
                "prompt_identity": prompt_identity,
                "attempt": attempt,
            }
        ),
        encoding="utf-8",
    )
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            """INSERT INTO llm_trace_entries
               (trace_id, provider, model, transport_requested,
                transport_actual, schema_name, file_relpath, error_text,
                prompt_task_id, prompt_version, prompt_fingerprint,
                prompt_content_hash, schema_hash,
                provider_attempt_id, provider_attempt_no, provider_outcome,
                thread_id, thread_role,
                tool_attestation, sdk_version, runtime_version, cleanup_status)
               VALUES (?, 'codex', 'gpt-5.6-sol', 'provider_default',
                       'online', 'ScopedEcho', ?, '', ?, ?, ?, ?, ?, ?, 1, 'completed', ?, ?,
                       'passed', '0.147.0', '0.147.0', 'archived')""",
            (
                identity["trace_id"],
                raw_name,
                identity["task_id"],
                identity["prompt_version"],
                identity["prompt_fingerprint"],
                identity["prompt_content_hash"],
                identity["schema_hash"],
                identity["provider_attempt_id"],
                identity["thread_id"],
                identity["thread_role"],
            ),
        )


def _write_cleanup_evidence(
    root: Path,
    *,
    nodeid: str,
    identities: list[dict[str, object]],
) -> None:
    (root / "codex_thread_evidence.json").write_text(
        json.dumps(
            {
                "archived": True,
                "production_archived": True,
                "nodeid": nodeid,
                "threads": [
                    {
                        "archived": True,
                        "production_archived": True,
                        "provider_attempt_id": identity["provider_attempt_id"],
                        "lifecycle_state": "completed",
                        "outcome": "completed",
                        "prompt_fingerprint": identity["prompt_fingerprint"],
                        "scope": identity["scope"],
                        "task_id": identity["task_id"],
                        "thread_id": identity["thread_id"],
                        "thread_role": identity["thread_role"],
                    }
                    for identity in identities
                ],
            }
        ),
        encoding="utf-8",
    )


def _run_audit(project_root: Path, basetemp: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(project_root / "scripts" / "audit_live_traces.py"),
            "--basetemp",
            str(basetemp),
            "--expected-provider",
            "codex",
            "--expected-model",
            "gpt-5.6-sol",
            "--expected-transport",
            "online",
            "--expected-reasoning-effort",
            "xhigh",
            "--require-traces",
        ],
        check=False,
        capture_output=True,
        text=True,
    )


def test_codex_trace_audit_allows_many_fresh_threads_in_one_scope(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identities = [
        _identity(index=1, thread_id="thread-one"),
        _identity(index=2, thread_id="thread-two"),
    ]
    for identity in identities:
        _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=identities)

    passed = _run_audit(project_root, basetemp)

    assert passed.returncode == 0, passed.stdout + passed.stderr
    summary = json.loads(passed.stdout)
    assert summary["codex_thread_ids"] == ["thread-one", "thread-two"]
    assert summary["codex_provider_attempt_ids"] == ["attempt-1", "attempt-2"]
    assert summary["reasoning_efforts"] == ["xhigh"]


def test_codex_trace_audit_rejects_thread_reuse_between_attempts(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identities = [
        _identity(index=1, thread_id="thread-reused"),
        _identity(index=2, thread_id="thread-reused"),
    ]
    for identity in identities:
        _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=identities)

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "each Codex attempt must use exactly one fresh thread" in failed.stdout


def test_codex_trace_audit_rejects_duplicate_cleanup_thread_identity(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(
        basetemp,
        nodeid="test_one",
        identities=[identity, identity],
    )

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "thread_id must appear exactly once in cleanup evidence" in failed.stdout
    assert "provider_attempt_id must appear exactly once in cleanup evidence" in failed.stdout


def test_codex_trace_audit_rejects_blank_cleanup_identity(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    blank_identity = identity | {"thread_id": "", "provider_attempt_id": ""}
    _write_cleanup_evidence(
        basetemp,
        nodeid="test_one",
        identities=[identity, blank_identity],
    )

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "must contain non-empty thread_id and provider_attempt_id" in failed.stdout


def test_codex_trace_audit_rejects_non_object_cleanup_thread(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    evidence_path = basetemp / "codex_thread_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    evidence["threads"].append("not-an-object")
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "cleanup evidence threads must be JSON objects" in failed.stdout


def test_codex_trace_audit_rejects_inconsistent_cleanup_lifecycle(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    evidence_path = basetemp / "codex_thread_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    evidence["cleanup_error"] = "teardown detected inconsistent lifecycle"
    evidence["threads"][0]["lifecycle_state"] = "failed"
    evidence["threads"][0]["outcome"] = "provider_error"
    evidence["threads"][0]["emergency_archived"] = True
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "cleanup evidence files report an error" in failed.stdout
    assert "lifecycle rows are not completed" in failed.stdout
    assert "cleanup evidence outcomes are not completed" in failed.stdout
    assert "required emergency cleanup" in failed.stdout


def test_codex_trace_audit_requires_distinct_attempts_between_nodeids(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    for index, thread_id in enumerate(("thread-one", "thread-two"), start=1):
        case_root = basetemp / f"case-{index}"
        case_root.mkdir(parents=True)
        db_path = case_root / "llm_trace.sqlite"
        _create_trace_db(db_path)
        identity = _identity(index=index, thread_id=thread_id)
        _insert_trace(db_path, identity)
        _write_cleanup_evidence(
            case_root,
            nodeid=f"test_{index}",
            identities=[identity],
        )

    passed = _run_audit(project_root, basetemp)
    assert passed.returncode == 0, passed.stdout + passed.stderr

    second_db = basetemp / "case-2" / "llm_trace.sqlite"
    second_raw = basetemp / "case-2" / "trace-2.json"
    payload = json.loads(second_raw.read_text(encoding="utf-8"))
    payload["request"]["provider_payload"]["provider_attempt_id"] = "attempt-1"
    payload["attempt"]["provider_attempt_id"] = "attempt-1"
    second_raw.write_text(json.dumps(payload), encoding="utf-8")
    with closing(sqlite3.connect(second_db)) as db, db:
        db.execute("UPDATE llm_trace_entries SET provider_attempt_id = 'attempt-1' WHERE id = 1")
    evidence_path = basetemp / "case-2" / "codex_thread_evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    evidence["threads"][0]["provider_attempt_id"] = "attempt-1"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")

    reused = _run_audit(project_root, basetemp)
    assert reused.returncode == 1
    assert "provider attempt ID was reused between live nodeids" in reused.stdout


def test_codex_trace_audit_rejects_wrong_reasoning_effort(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    raw_path = basetemp / "trace-1.json"
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    payload["request"]["provider_payload"]["effort"] = "high"
    raw_path.write_text(json.dumps(payload), encoding="utf-8")

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "reasoning effort mismatch" in failed.stdout


def test_codex_trace_audit_rejects_missing_prompt_and_cleanup_evidence(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    raw_path = basetemp / "trace-1.json"
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    payload["prompt_identity"]["fingerprint"] = ""
    payload["attempt"]["cleanup_status"] = "failed"
    raw_path.write_text(json.dumps(payload), encoding="utf-8")

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "prompt/attempt evidence is incomplete or inconsistent" in failed.stdout


def test_codex_trace_audit_rejects_legacy_or_untyped_turn_payload(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    raw_path = basetemp / "trace-1.json"
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    envelope = json.loads(payload["request"]["user_prompt"])
    envelope["input_contract"] = "legacy_rendered_request_v1"
    envelope["payload"] = "Requested marker: marker"
    payload["request"]["user_prompt"] = json.dumps(
        envelope,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    raw_path.write_text(json.dumps(payload), encoding="utf-8")

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "invalid turn input_contract" in failed.stdout
    assert "turn payload must be a non-empty typed object" in failed.stdout


def test_codex_trace_audit_rejects_empty_or_tool_item_attestation(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    raw_path = basetemp / "trace-1.json"
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    payload["response"]["provider_payload"]["item_types"] = []
    raw_path.write_text(json.dumps(payload), encoding="utf-8")

    empty = _run_audit(project_root, basetemp)

    assert empty.returncode == 1
    assert "no attested Codex turn item types" in empty.stdout

    payload["response"]["provider_payload"]["item_types"] = [
        "agentMessage",
        "commandExecution",
    ]
    raw_path.write_text(json.dumps(payload), encoding="utf-8")

    tool = _run_audit(project_root, basetemp)

    assert tool.returncode == 1
    assert "tool/unattestable item types" in tool.stdout


def test_codex_trace_audit_rejects_raw_provider_and_prompt_fingerprint_drift(
    tmp_path: Path,
):
    project_root = Path(__file__).resolve().parents[2]
    basetemp = tmp_path / "live"
    basetemp.mkdir()
    db_path = basetemp / "llm_trace.sqlite"
    _create_trace_db(db_path)
    identity = _identity(index=1, thread_id="thread-one")
    _insert_trace(db_path, identity)
    _write_cleanup_evidence(basetemp, nodeid="test_one", identities=[identity])
    raw_path = basetemp / "trace-1.json"
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    payload["provider"] = "google"
    payload["request"]["provider_payload"]["prompt_spec"]["model_policy_id"] = (
        "silently_changed_model_policy"
    )
    raw_path.write_text(json.dumps(payload), encoding="utf-8")

    failed = _run_audit(project_root, basetemp)

    assert failed.returncode == 1
    assert "provider index/raw mismatch" in failed.stdout
    assert "composite fingerprint mismatch" in failed.stdout
