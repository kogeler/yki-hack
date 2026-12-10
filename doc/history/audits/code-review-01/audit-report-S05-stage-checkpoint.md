# Audit S05: Stage-checkpoint core and prefetch observability - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-10. Scope status: complete.
Zones: `src/yki/core/prefetch.py` 4552-5687 (`_decode_stage_request_keys`,
`_ensure_checkpoint_batch_job_id`, `_llm_generate`, **`_execute_stage_checkpoint`
line by line**, `_upsert_observation_stage_call`, observability-run helpers),
`src/yki/core/prefetch_observability.py` (292), checked against
OBSERVABILITY_CONTRACT C20-C26.
Baseline: 35/35 tests pass (observability, batch_job_tracking, observability_guard).

## Summary for later sessions

- `_execute_stage_checkpoint` is a solid core: all 5 branches (fresh / reuse succeeded /
  pre-reconciled checkpoint_completed / resume in-flight / resume-fail decomposition by
  Vertex state) are correct by C22; protective `request_keys_json` guard works
  regardless of row status; CancelledError invariant is followed literally (no DB writes,
  finally only resets hook token); submit hook creates durable batch_job BEFORE polling
  and cancels Vertex job if DB write fails.
- **Handoff F-04-1 (S04) narrowed to LOW**: checkpoint layer passes exactly one custom_id
  into the hook (`_generate_batch` -> `[custom_id]`), so positional resume stitching is
  safe for N=1. Residual risk exists only in multi-request batch top-up paths - S07/S08.
- **Handoff F-02-7 (S02) materialized**: inside `_execute_stage_checkpoint` and
  executors all record_* calls are under `suppress(Exception)`, but in hot paths
  `_generate_validated_unit_for_target` / `_expand_ranked_pool_batch_body` /
  nondeterminism writes are bare await (F-05-2).
- **Handoff F-03-3 (S03) confirmed and expanded**: branch "resume failed + Vertex
  SUCCEEDED" emits no token signal and does not terminalize attempt outcome (batch_job
  itself is closed by reconciliation) - permanent recovery churn through stage-resume
  (F-05-1, routes confirmed by S08).
- Phase order and idempotency of `_upsert_observation_stage_call` (for "LLM already
  called" paths) are correct; `_ensure_checkpoint_batch_job_id` handles backfill,
  IntegrityError race, and mismatch cases with loud errors.

## Findings

### F-05-1: "Resume failed + Vertex job SUCCEEDED" gives no token signal and does not terminalize attempt outcome - permanent recovery churn through stage-resume [MEDIUM] [confidence: high]
- Where: `src/yki/core/prefetch.py:5161-5172` (SUCCEEDED/PARTIALLY_SUCCEEDED branch ->
  `raise` without distinguishing cause and without terminalizing attempt outcome);
  linked with `resume_batch_job` (`llm/client.py:1915-2020`, see F-03-3 - MAX_TOKENS
  not recognized) and with reconciliation (`_reconcile_checkpoint_batch_jobs_once`).
- What happens: if a completed Vertex job contains unparseable output (typical case -
  MAX_TOKENS truncation), resume raises generic RuntimeError, and the "job SUCCEEDED"
  branch correctly forbids duplicate submit but re-raises the error as is. The batch_job
  itself does not hang: phase 0 recovery (reconciliation) converts Vertex-success into
  `checkpoint_completed`+`finished_at`, and row leaves `find_checkpoint_unresolved_batch_jobs`;
  the reconciliation attempt to reread stage_call (`_reconcile_stage_call_for_completed_batch`)
  fails on the same parse and is suppressed. The loop happens one layer higher - through
  the active run: every recovery tick stage-resume enters generic resume by
  `request_keys_json` (`:5000-5044`), downloads, parse-fails -> raises again (confirmed
  by S08: log every 30 s, run active). No layer emits `token_limit_expanded`, and the
  next durable attempt (if orchestration creates one) uses the same max_tokens.
- Scenario: checkpoint job with a response that systematically does not fit budget
  (start limit too low for specific lemma/topic) + process restart in window
  "submitted -> not downloaded". After restart, every recovery tick repeats
  download->parse-fail->raise.
- Impact: noisy recovery loop every 30 s + pair blocked (active run does not finish,
  cross-kind duplicate guard holds the pair) - confirmed by S08 via
  `_recover_single_stage_run` route.
- Fix plan:
  1. In `resume_batch_job`, distinguish MAX_TOKENS (`_is_incomplete_batch_result`) and
     raise typed error (see F-03-3 plan).
  2. In SUCCEEDED-but-unparseable branch, terminalize ATTEMPT outcome (batch_job is
     closed by reconciliation): stage_call -> failed with reason marker, and emit
     `token_limit_expanded`/`stage_call_error` so the run does not loop on resume of the
     same attempt.
  3. Next durable attempt must start with increased max_tokens (pass marker into
     orchestration layer).
  4. Test: resume SUCCEEDED job with MAX_TOKENS output -> attempt outcome terminal,
     event emitted, repeated recovery tick does not loop.
- Fixed: 602e0fd (FS04) - typed outcome mapping in SUCCEEDED branch: typed unparseable
  outcome terminalizes attempt (failed + marker, keys cleared, batch_job ->
  checkpoint_completed), token-limit additionally emits `token_limit_expanded` and
  registers increased budget for next durable attempt (consumed by `_llm_generate`);
  transient failure on SUCCEEDED job -> defer (`PrefetchWorkRetryLater`).

### F-05-2: Bare observability writes on hot path - SQLite error drops quality gate and topic-seed expansion [MEDIUM] [confidence: high]
- Where: `src/yki/core/prefetch.py:7726, 7763, 7816` (`record_quality_accepted/
  reject/exhausted` in `_generate_validated_unit_for_target` - without suppress),
  `:8951, 8996` (same in `_expand_ranked_pool_batch_body`),
  `:10123-10126` (`get_flow_events` + `record_lemma_type_nondeterminism` - bare await
  in `_resolve_lemma_type`). Contrast: same events in `_SequentialTargetExecutor` /
  `_PreparedBatchTargetExecutor` (`:592-594, 661-663, 676-678, 1533-1535`) and ALL
  events inside `_execute_stage_checkpoint` are under `with suppress(Exception)`.
- What happens: `create_flow_event` raises on unknown kind (ValueError) and on any SQLite
  error (busy_timeout >5 s under concurrent write - realistic mode: same transactions
  write stage_calls/targets). Exception at these lines interrupts quality-gate loop /
  pool expansion, turning successful LLM work into failed attempt. Policy "events =
  best-effort" is applied inconsistently.
- Impact: rare nondeterministic generation failures under load; lost LLM cost.
- Fix plan: one policy - wrap listed calls in `suppress(Exception)` (or move into shared
  helper `_emit_event_best_effort`); guard test in the spirit of
  `test_prefetch_observability_guard` that monkeypatches `create_flow_event` to raise and
  verifies quality gate drives unit to accepted. (Materialization of F-02-7 from S02.)
- Fixed: 37aee2a (FS08) - all runtime `record_*` helpers moved to best-effort write with
  logging; `lemma_type_nondeterminism` protects both lookup and write; unit/integration
  guards added for flow-event layer failure.

### F-05-3: Retry-metric gaps on recovery paths [LOW] [confidence: high]
- Where: pre-reconciled branch (`prefetch.py:4920-4986`) - recovery_resumed +
  stage_succeeded events exist, `record_retry_metrics` is NOT called (C26 requires
  "same observability events as the fresh execution path (including record_retry_metrics)");
  both resume paths do not call `clear_accumulated_retry_stats()` before
  `resume_batch_job` (fresh path clears at `:5380`) - resume metrics can include counters
  from previous calls in the same task context.
- Impact: observability accuracy only (extra/missing `token_limit_expanded` /
  `client_transient_retry` events on resume).
- Fix plan: add `clear_accumulated_retry_stats()` before both resume paths,
  `record_retry_metrics` in pre-reconciled branch. Test event parity for
  fresh vs resume vs pre-reconciled.
- Fixed: 602e0fd (FS04) - clear before both resume paths; `record_retry_metrics` in
  pre-reconciled branch (C26 extended).

### F-05-4: Corrupted `checkpoint_json` of successful batch attempt: recovery relies only on resume redownload; if resume unavailable/unsuccessful - guard (fail-loud) [LOW] [confidence: high]
- Where: success path `prefetch.py:5470-5478` (update without `request_keys_json="[]"`),
  invalid checkpoint fall-through (`:4894-4901`) -> generic resume (`:5000-5044`) -> on
  failure re-raise `:5172` or guard `:5234-5243` -> RuntimeError.
- What happens: if a succeeded row with batch keys has corrupted `checkpoint_json`
  (bad JSON/incompatible schema after refactor), reuse branch discards it (`:4894-4901`),
  pre-reconciled branch is skipped (`existing.status == "succeeded"`, filter `:4910`),
  but generic resume runs regardless of row status and normally just redownloads results
  of the completed job - attempt recovers. Non-recoverable outcome remains only when
  resume cannot return result: (a) job outputs unavailable (GCS blobs deleted/retention)
  -> SUCCEEDED branch re-raise (`:5172`) - recovery churn like F-05-1; (b) client without
  `resume_batch_job` -> protective guard `:5234-5243` -> RuntimeError. Loud failure is a
  deliberate side of "fail visibly" doctrine (section 16), but case "job completed +
  checkpoint corrupt + output unavailable" is impossible to resolve without resubmit.
- Fix plan: for narrowed case - in invalid-checkpoint branch with linked terminal
  batch_job and unsuccessful resume, give operator a distinguishable error (or
  controlled resubmit as a new attempt) instead of infinite churn. Test: succeeded row
  with corrupt checkpoint_json and available GCS outputs -> recovery by redownload (lock
  current generic resume behavior).
- Fixed: 602e0fd (FS04) - case (a): typed unparseable resume outcome terminalizes
  attempt with distinguishable `error_text` marker instead of permanent churn;
  redownload recovery with corrupt checkpoint_json locked by
  `test_succeeded_stage_call_with_corrupt_checkpoint_recovers_via_redownload`.
  Case (b) (client without `resume_batch_job`) unchanged: loud guard.

## Checked - no issues found

- **C22**: one stage attempt = at most one real Vertex job - satisfied in all branches;
  resubmit possible only after confirmed terminal Vertex-job fail with key cleanup
  (`:5183-5209`); `request_keys_json` guard (`:5234-5243`) triggers on presence of
  `vertex_job_name` regardless of row status (contract wording satisfied literally).
- **C23**: reconciliation pre-check (`:4908-4995`) prevents duplicate for pre-reconciled
  `checkpoint_completed` jobs; `_ensure_checkpoint_batch_job_id` restores/backfills
  durable row with protection against foreign run/stage and insertion race
  (IntegrityError -> reread -> mismatch check).
- **C26**: fresh path - `record_stage_started` (pending->running) and
  `record_stage_succeeded` with `generation_attempt` and transport; resume -
  `recovery_resumed` BEFORE succeeded + retry_metrics; reuse - `checkpoint_reused` with
  original trace_id. (Exception - F-05-3 in pre-reconciled branch.)
- **CancelledError invariant (section 16)**: both CancelledError handlers only log and
  re-raise; no status writes; `finally` resets only hook token.
- **Submit hook**: stage_call -> submitted + request_keys BEFORE creating batch_job row;
  batch_job write failure -> attempt to cancel Vertex job + raise (no untracked jobs);
  unique `vertex_job_name` race -> reuse existing row with mismatch guard.
- **Linkage**: `lemma_work_id`/`target_work_id` set on create and update; mismatch with
  existing row -> loud RuntimeError; reuse fills missing linkage (section 5).
- **trace_id nullable path**: failed sink -> `last_trace_id()==""` -> empty string
  persisted, pipeline not broken (S03 handoff OK).
- **`_decode_stage_request_keys`** robust to garbage (bad JSON/non-dict/non-strings);
  custom_id order preserved as in JSON (handoff F-04-1: N=1 at this layer OK).
- **`_upsert_observation_stage_call`** idempotent by (run, stage, attempt) -
  finalization replay does not fail on UNIQUE; terminal statuses get `finished_at`,
  non-terminals clear it.
- **`_llm_generate`**: transport normalization aligned with client
  (`live` persisted as durable alias only for real providers);
  `bind_trace_context(workflow="prefetch")` wraps all calls.
- **attempt_no (S02 handoff)**: uniqueness (run, stage, attempt) handled: existing row
  reused/reset, new row created only when absent; concurrent creation of same attempt
  would raise IntegrityError from `create_stage_call` - but same-process orchestration
  serializes attempts (S06/S07 confirm attempt_no choice in caller loops).
- **`update_prefetch_run(stage=...)`** - informational last-writer-wins (allowed by
  section 16).
- 35/35 baseline tests pass.

## Passed to other sessions

- **S07**: multiple custom_ids in `request_keys_json` are possible only in batch top-up
  paths - check order reconstruction in `_recover_single_batch_job` ->
  `resume_job(request_lookup=...)` (tail of F-04-1).
- **S08**: routing of exception from F-05-1 in `_recover_single_stage_run` /
  orphan recovery - whether a new durable attempt is created or run loops; fate of
  `PrefetchWorkRetryLater` from branch "job may still be alive" (`:5158`).
- **S06**: `attempt_no` choice in `_run_stage_recoverable_attempt` and quality loop
  (attempt sequence without UNIQUE collisions).
- **S09**: vote lineage `lemma_type_resolve` - separate durable attempt for every
  external vote (C23) - check attempt_no numbering in `_resolve_lemma_type`.

## Not covered

- `_run_stage_recoverable_attempt` (5688-5946) - intentionally: this is S06
  (sequential path).
- Logging helpers `_format_stage_log_message`/stage keys (4408-4552) - skimmed
  (pure formatters, no risk).
