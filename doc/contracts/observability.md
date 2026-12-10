# Observability Contract

This document defines the durable and structured observability boundary for
learner scheduling, shared supply, provider calls, and recovery.

The runtime has two complementary stores:

- `service.sqlite` contains compact stage calls and flow events suitable for
  state-machine diagnosis;
- `llm_trace.sqlite` plus JSON files under `YKI_LLM_TRACE_DIR` contains raw
  request/response evidence.

Raw provider payloads never belong in user, shared-inventory, or service DB
rows.

---

## 1. Structured Runtime Events

- `C1`: Scheduler decisions emit one JSON object with lane, reason code, stable
  pair/item/rank identity, stage/rank, readiness, deterministic tie-break
  evidence, due backlog, debt, demand count, and fallback state. Generated card
  text and learner answers are excluded.

- `C2`: Supply dispatch emits lane, pair, reason, selected stable candidate
  keys/item IDs/ranks, demand age, durable fairness advancement, H, and F.
  Selected work and anomalous outcomes use `INFO`; the periodic
  `no_dispatchable_supply_work` idle event uses `DEBUG`.

- `C3`: Every selected supply attempt emits one terminal `supply_work` event at
  `INFO` with stable candidate/run/work/card identity, worker, action, urgency,
  actual domain work status, bounded latency, and the latest stage/schema/
  provider/transport identity. A returned `quality_rejected`, `failed`, or
  `save_failed` result is that event's outcome; it must never be reported as
  generic `completed` merely because the candidate executor returned normally.

- `C3a`: Failed or deferred supply work includes a bounded operational error or
  retry reason, exact `retry_not_before` and delay when one was scheduled,
  quality source, bounded validator issue messages, and generation/validation
  trace IDs when available. A failing metadata or card LLM stage also emits a
  `supply_stage_problem` event at `INFO` with run/work/stage-call/schema and
  trace linkage, so failures before terminal card work remain diagnosable from
  default logs.

- `C4`: Structured events use a stable event-name prefix followed by one
  sorted JSON object. Serialization failure must not expose arbitrary object
  representations containing provider payloads. Quality messages and errors
  are bounded diagnostic summaries; complete generated units, prompts,
  provider envelopes, and response bodies remain trace-store-only evidence.

Direct tests:

- `tests/unit/test_prefetch_observability.py`;
- `tests/integration/test_prefetch_observability_guard.py`.

## 2. Service-Database Evidence

- `C5`: `prefetch_stage_calls` is the structured checkpoint and trace-link
  table. It records stable run/work linkage, stage key, attempt, provider,
  requested/actual transport, schema, exact prompt task/version/fingerprint and
  schema hash, opaque custom identity, checkpoint JSON, status, errors, and
  timestamps. A succeeded checkpoint with a different active PromptSpec
  fingerprint is stale and fails closed instead of being replayed.
  Succeeded structured output remains provider-neutral replay evidence, while
  a non-succeeded call may issue new provider I/O only if its recorded provider
  and requested transport match the active executor; otherwise recovery fails
  closed without rewriting the original provenance.

- `C6`: Checkpoint JSON contains only parsed structured output required for
  replay. It must not contain raw prompts, complete provider envelopes, secret
  headers, or provider response bodies.

- `C7`: `prefetch_flow_events` records compact state transitions, quality
  acceptance/rejection, retry/recovery evidence, issue lists, trace IDs, and
  small structured extras. Repository validation rejects unknown event kinds.

- `C8`: Generation and validation stage calls link to numeric
  `supply_card_work.id`; calls executed through the reusable prerequisite-work
  driver link to numeric `supply_prerequisite_work.id`. Direct lemma-type/form
  metadata checkpoints are run-scoped and may have neither work ID. Flow
  events link to the matching card work, stage call, or batch job. Textual
  lemma/surface identity is not a recovery key.

- `C9`: A successful sequential card path persists generation and validation
  checkpoints, quality acceptance, and terminal card-work state. A rejected
  unit persists its issue list and never creates an active card version. Local
  structural rejection and provider-QA rejection retain distinct
  `quality_structural_reject` and `quality_llm_reject` event kinds.

- `C10`: Finalization performs a last immutable-target check. A provider output
  whose lemma, form, or slot drifts from the signed shared target fails before
  content activation even if an earlier validator accepted it.

Direct tests:

- `tests/unit/test_service_repo_stage_events.py`;
- `tests/integration/test_prefetch_quality_events.py`;
- `tests/integration/test_supply_card_work_integration.py`;
- `tests/integration/test_prefetch_batch_finalizing_integration.py`.

## 3. Raw LLM Trace Store

- `C11`: When configured, `LLMTraceSink` attempts to write one append-only
  index row to `llm_trace.sqlite` and one date-partitioned JSON file for every
  online call, batch lifecycle call, and batch item result that reaches the
  sink. Trace persistence is deliberately best-effort for production
  generation: a storage failure is logged, clears the context-local last trace
  ID, and does not replace the provider outcome. Live acceptance separately
  requires complete trace evidence. A direct OpenAI or Google online
  `generate()` call makes exactly one logical trace-recording attempt after its
  internal retry loop reaches success or terminal failure; nested helpers must
  not duplicate that same call. Retry counters remain part of the one terminal
  trace. A single-request `GoogleLLMClient` batch generate/resume call likewise
  owns one terminal `batch_single` trace and suppresses the collector's copy of
  the same item trace. A transient resume failure does not consume or occupy
  that stable final-result trace identity; the trace is written only for a
  completed or typed-terminal logical result. Google Batch
  preparation/lifecycle evidence is a distinct call family and is not
  collapsed into either logical-result rule.

- `C12`: A trace row records provider/model/transport/schema, workflow, run,
  stage, attempt, opaque custom ID, batch job, trace group, relative file path,
  and error text. Every prompt-backed Codex, direct OpenAI, and Google result
  trace additionally records prompt task/version, prompt
  content/fingerprint, and exact strict-schema hash. Codex rows also record
  provider-attempt ordinal/outcome, thread ID/role, tool attestation, exact
  SDK/runtime versions, and cleanup status; direct OpenAI/Google rows do not
  claim those Codex-only fields. Provider-neutral staged-supply checkpoints
  retain the same PromptSpec identity under `C5`. Direct learner feedback and
  other non-staged calls have no stage checkpoint, so their trace is the durable
  PromptSpec attribution record. The raw JSON file owns developer instructions,
  canonical turn data, provider-native payloads, response bodies, and parsed
  output when those values exist for the recorded call.

- `C12a`: OpenAI/Google trace evidence records only output accepted from the
  raw provider JSON after strict validation; an SDK-coerced parsed model is not
  independent trust evidence. Each direct trace carries its active PromptSpec
  identity and preserves the attested policy and typed input alongside the
  exact strict-schema hash. Staged supply additionally persists the same
  identity in its durable checkpoint; that checkpoint is not required or
  invented for learner feedback and other non-staged calls.

- `C13`: Trace IDs are stable and idempotent. Recording an existing trace ID
  does not create another index row or silently replace its raw evidence.
  Recording the same `(provider, provider_attempt_id)` also resolves to its first
  trace before another raw file is written. Concurrent claims serialize through
  SQLite, and the date-partitioned filename contains the full trace ID rather
  than a collision-prone prefix.

- `C14`: Service stage calls and flow events copy only `trace_id`; operators
  resolve the raw record through the trace index. Missing trace rows or files
  are observable acceptance failures, not a reason to copy raw payloads into
  service storage.

- `C15`: Trace context is bound to the stable supply run/work before metadata,
  card generation, validation, batch submission, or batch resume. Google batch
  item traces retain the recorded Vertex job name and opaque custom ID.

- `C15a`: Each provider attempt owns its response evidence. If a later retry
  fails before producing a response, including before its fresh Codex thread is
  created or its turn starts, its terminal error trace contains no stale
  response envelope, output text, or prior thread request field. Each Codex
  schema or transport retry has a new provider-attempt ID and, when thread
  creation succeeds, a new thread; the original attempt remains independently
  attributable.

Direct tests:

- `tests/unit/test_llm_trace_migrations.py`;
- `tests/unit/test_llm_trace_repo.py`;
- `tests/unit/test_llm_trace_sink.py`;
- `tests/unit/test_llm_codex_client.py`;
- `tests/integration/test_llm_trace_capture.py`.

## 4. Batch and Recovery Evidence

- `C16`: A Google job row exists before submission, receives the exact Vertex
  job name through the durable submitted callback, and remains the paid-work
  handle across restart. Recovery resumes that row and never submits a second
  job for the same stable work attempt.

- `C17`: Batch job, stage call, and card-work status remain mutually
  diagnosable. Terminal provider state, missing expected output, full request
  echo mismatch, and strictly unusable downloaded output are terminal evidence.
  A transient lookup, poll, or download failure preserves the recorded job for
  another recovery pass and does not occupy the final logical result trace.

- `C18`: Recovery processes recorded provider jobs, prerequisite work, card
  work, and parent runs in that order. A candidate or active version owned by
  the work is reused after restart, retaining original stage/trace linkage and
  avoiding another text-generation call.

- `C19`: `CancelledError` is process lifecycle, not a domain failure. It must
  preserve submitted jobs and durable work for restart.

Direct tests:

- `tests/unit/test_batch_job_tracking.py`;
- `tests/unit/test_prefetch_work_cas.py`;
- `tests/integration/test_prefetch_batch_recovery_integration.py`;
- `tests/integration/test_prefetch_recovery_download_integration.py`;
- `tests/integration/test_supply_card_recovery_integration.py`;
- `tests/integration/test_prefetch_lease_lifecycle_integration.py`.

## 5. Admin and Operational Diagnosis

- `C20`: `python -m yki --dump-inventory-yaml` exposes stable inventory,
  H/F, active version/quarantine state, aggregate demand, and durable work
  identity without raw provider payloads.

- `C21`: `python -m yki --quarantine-learning-item ID` reports whether an
  active version changed and relies on the inventory transaction to recompute
  an affected anchor frontier.

- `C22`: A failed supply/live run is diagnosed from `service.sqlite` first:
  run rows, card/prerequisite work, batch jobs, stage calls, and flow events.
  Raw trace files are resolved only after their linked trace IDs are known.

- `C23`: The trace audit script and live fixture attest provider identity,
  model/transport expectations, raw-file presence, PromptSpec/schema identity,
  exact SDK/runtime, typed completed outcome, passed tool attestation, and
  production archival. Codex raw evidence must also contain the exact
  `web_search="disabled"` thread configuration; this is one explicit control,
  not a claim that the SDK removes every read-only tool affordance. Codex raw
  evidence must contain canonical
  `typed_task_json_v1`, a non-empty object payload, matching input-contract and
  input-schema identity, and the provider-aware continuity declaration
  `codex:fresh_thread_per_attempt;openai:caller_managed_explicit_response_chaining;google:stateless`.
  The audit
  requires a one-to-one mapping among provider attempt, trace, and fresh thread;
  rejects thread reuse within one semantic scope or across nodeids; and treats
  teardown emergency cleanup as a production-lifecycle failure rather than
  evidence of success. Provider-neutral test bodies do not inspect these
  Codex-specific details.

Direct tests:

- `tests/unit/test_main_logging.py`;
- `tests/integration/test_prefetch_observability_guard.py`;
- `tests/unit/test_live_trace_attestation.py`;
- `tests/unit/test_live_trace_audit_script.py`;
- `tests/unit/test_live_test_infrastructure.py`.

## 6. Test Coverage Status

Direct coverage is listed beside each evidence family in sections 1-5. It
includes event shape, sensitive-data separation, stage/work linkage, trace
storage, provider job recovery, and admin inspection.

Known indirect coverage:

- Log aggregation, retention, and alert routing are deployment concerns; tests
  pin event shape and sensitive-data separation, not a particular backend.
- Linguistic validity remains provider-side. Offline observability tests prove
  that validation results and issues are linked, not that every Finnish output
  is correct.
- Live process cleanup and artifact collection are operational rules in the
  [live-testing contract](live-testing.md) and
  [live-testing runbook](../runbooks/live-testing.md), with canonical commands
  in the [agent handbook](../agents/handbook.md#8-live-test-runbook).

## 7. Stop Condition

Observability is closed when structured scheduler/supply events remain
explainable, service rows contain replayable checkpoints but no raw payloads,
every provider call in an accepted traced run is resolvable through a trace ID,
recorded Google jobs survive restart without duplicate submit, and all direct
test families above are green.
