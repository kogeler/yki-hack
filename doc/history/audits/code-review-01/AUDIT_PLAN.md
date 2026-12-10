# Comprehensive audit plan for yki-hack

> Historical completed audit record. See the [history index](../../README.md); findings and
> commands below are not a current specification.

> Created: 2026-06-10. Model: Fable 5.
> Purpose: decompose a full codebase audit into isolated sessions,
> each about 80% of the model's five-hour limit (~4 hours of useful work).
> This file is the single source of truth for audit progress. Each session must
> update the progress tracker (section 6) before finishing.

---

## 1. Audit goal and scope

Look in the code for **real behavioral defects only**, not style issues:

1. **Explicit errors** that break existing business logic: wrong conditions,
   swapped arguments, wrong branches, lost results, incorrect SQL predicates.
2. **Failures in subtle cases**: edge cases, off-by-one errors, empty collections,
   partial results, redelivery, idempotency, uniqueness conflicts, time zones/ISO dates.
3. **Dead-end states**: durable rows/runs/work items with no path to a terminal state
   through either runtime or recovery; stuck leases; topic/mode pairs blocked forever
   by duplicate guards.
4. **Hangs**: infinite waits without timeouts, asyncio lock deadlocks, event-loop blocking
   by synchronous calls, background tasks that never finish, shutdown hangs.
5. **Races and concurrency**: CAS/lease protocols, overlap between recovery and the live
   pipeline, multi-process SQLite access, atomic invariants from AGENTS.md /
   OBSERVABILITY_CONTRACT.md.
6. **Resource leaks**: unclosed connections/files/tasks, memory growth in registries.

**Out of scope**: refactoring, style, performance without correctness impact,
prompt wording quality, and test coverage as such.

The audit is **read-only**: sessions do NOT edit source code. A session result is a
report with a fix plan. Fixes are separate work after the audit, at the operator's
decision.

---

## 2. Methodology (mandatory for every session)

1. **Documentation is the specification.** AGENTS.md (sections 5, 6, 16, 19) and
   OBSERVABILITY_CONTRACT.md (guarantees `C*`) describe how the code MUST behave.
   Any mismatch between code and documentation is a finding (either a code bug or an
   outdated document; say which).
2. **Every finding must be confirmed by reading code**, not by assumption: exact
   references `file:line`, a reproducible scenario ("what should happen, what actually
   happens"), and a call chain when needed. If confidence is below high, mark
   `confidence: medium/low` and describe what must be verified.
3. **Cross-check tests.** Before declaring a bug, check whether there is a test that
   intentionally fixes exactly that behavior (test names are listed in
   OBSERVABILITY_CONTRACT.md and in the structure comments in AGENTS.md section 3).
   A test that locks in wrong behavior is also a finding.
4. **Running tests** is optional evidence gathering (`make test` or a targeted
   `pytest tests/unit/... -k`), using the host Python environment (venv per AGENTS.md
   section 8). Do NOT run live tests. The project has no JS toolchain.
5. **Subagents**: run broad searches (all call sites, all status write sites, etc.)
   through Explore subagents; preserve the main context for deep reading of target files.
6. **False-positive discipline**: before recording a finding, read all relevant callers
   and callees and make sure the "missing" case is not handled one layer above or below.
   Add a separate "Checked - no issues found" section to the report for expensive checks
   so later sessions do not repeat them.
7. **Severity scale**:
   - `CRITICAL` - loss/corruption of user or durable data, permanent service hang,
     dead-end state requiring manual DB intervention.
   - `HIGH` - main flow breaks (lesson, prefetch, recovery), but there is a workaround
     (restart, manual command).
   - `MEDIUM` - edge-case degradation that self-recovers or is rare.
   - `LOW` - incorrectness with no visible effect today (future hazard), documentation
     mismatch.

---

## 3. Session protocol

Every audit session follows this process:

1. **Start**: read this file in full; read the "Summary for later sessions" sections
   from all already completed reports `audit-report-S*.md` (summaries
   only, not full reports). Mark your session as `in_progress` in the tracker
   (section 6).
2. **Work**: stay strictly within your session scope (section 5). Do not investigate
   out-of-scope findings deeply; record them in the report section "Passed to other
   sessions" with the target session number.
3. **Budget**: the target is 80% of the five-hour limit. At about 60% of the budget,
   estimate the remaining scope. If you will not finish, reduce depth according to the
   priorities listed in the session scope and honestly record uncovered work in
   "Not covered".
4. **Finish**: write `audit-report-S<NN>-<slug>.md` using the template
   (section 4), then update the tracker (section 6): status `done`, date, finding
   counts by severity, and report filename. If anything was passed to another session,
   add that note to the target session's scope row in section 5.

---

## 4. Session report template

```markdown
# Audit S<NN>: <title> - report

Date: ...  Scope status: complete / partial (see "Not covered")

## Summary for later sessions
<5-15 lines: main conclusions, what can be relied on, which invariants were confirmed>

## Findings
### F-<NN>-1: <title> [CRITICAL|HIGH|MEDIUM|LOW] [confidence: high|medium|low]
- Where: `file:line` (+ call chain)
- What happens: <actual behavior>
- What should happen: <expected behavior, with a reference to AGENTS.md/contract/common sense>
- Reproduction scenario: <steps/conditions>
- Impact: <on the user/data/service>
- Fix plan: <concrete steps, which files/functions to change, which tests to add>

## Checked - no issues found
<list of expensive checks with short rationale, so they are not repeated>

## Passed to other sessions
<items like "S08: check X because Y">

## Not covered
<what from the scope was not completed and why>
```

---

## 5. Session decomposition

Capacity estimate: deep audit of dense async/state-machine code is ~2.5-3.5k lines
per session (including writing the report); more linear code (CRUD, templates,
prompts) is up to ~4.5k. The scopes below are sized around that. Session order
matters: knowledge accumulates from the foundation (DB) to the core (prefetch) and
then the periphery.

Line ranges are based on commit `8ab4aec`; if the code drifts, use class/method
names rather than line numbers.

---

### S01 - Storage foundation: per-user DB, shared pool, migrations, trace repository
**Size**: ~2,550 lines.
**Files**:
- `src/yki/db/manager.py` (95), `src/yki/db/migrations.py` (88), `src/yki/db/repo.py` (485)
- `src/yki/db/shared_pool_migrations.py` (181), `src/yki/db/shared_pool_repo.py` (938)
- `src/yki/db/service_migrations.py` (379), `src/yki/db/llm_trace_migrations.py` (108)
- `src/yki/db/llm_trace_repo.py` (231), `src/yki/db/types.py` (41)

**Checklist**:
- `DBManager` connection lifecycle (`dict[int, Connection]` cache, worker thread,
  shutdown/`clear_user` closing behavior, concurrent access behavior).
- WAL + `busy_timeout=5000`: what happens on timeout (where
  `sqlite3.OperationalError: database is locked` is caught, and where it drops the
  pipeline).
- Transaction boundaries: read-modify-write without transaction/lock; use of
  `_op_lock` in `SharedPoolRepo`; whether all public methods are under it; whether
  a deadlock is possible with awaits inside the lock.
- `shared_cards` invariants: uniqueness only among `is_deleted=0`; in-place
  regeneration through UPDATE (preserve `id`, clear `is_deleted` only after a
  successful write) - AGENTS.md section 5; is soft-delete hidden from all lesson/
  review/buffer-count selections?
- `lemma_form_plan` / `lemma_form_plan_meta`: consistency of UNIQUE constraints with
  plan replacement logic (are old rows deleted atomically with writing new rows?).
- Migration policy: shared pool v6 / service v6 / per-user v3 - fail-fast for
  incompatible versions, behavior for empty vs populated-but-unversioned DBs.
- `llm_trace_repo`: append-only behavior, `trace_id` collision handling, file writes
  (partial writes/directories/exceptions).
- `repo.py`: `_progress_rows_to_cards` with corrupted data; `topic_card_pointer`
  advances only after successful lesson completion; `active_session_state` has a
  single row id=1.

**Priority if time is short**: shared_pool_repo > repo > migrations > trace.

---

### S02 - ServiceRepo and prefetch state machine (CAS, lease, unique indexes)
**Size**: ~2,600 very dense lines.
**Files**:
- `src/yki/db/service_repo.py` (2,349)
- `src/yki/prefetch_state.py` (246)

**Checklist**:
- Completeness and correctness of `lemma_work`/`target_work` transition matrices in
  `prefetch_state.py` versus canonical statuses from AGENTS.md section 5
  (active: `reserved/unit_generating/unit_generated/unit_validating/accepted/finalizing`;
  terminal: `saved/duplicate/quality_rejected/missing_result/save_failed/failed`).
  Is there any state with no path to terminal?
- CAS helpers `claim_lemma_work_transition()` / `claim_target_work_transition()`:
  are they truly atomic (one UPDATE with WHERE state_version=?), what happens on CAS
  loss, and is `state_version` incremented?
- Lease protocol: acquire/extend/release, `LEASE_DURATION_SEC=300`, time comparisons
  (string ISO comparison? time zones? monotonicity), expired lease in a live process.
- Partial unique indexes for active statuses (runs: UNIQUE(run_kind, topic_id, mode)
  among active; target_work: (topic_id, mode, lemma, required_target_form);
  lemma_work: (topic_id, mode, lemma, catalog_signature)) - does the SQL list of
  "active" statuses match the matrix in `prefetch_state.py`? Any mismatch means
  duplicates or permanent blocking.
- `get_or_create_active_prefetch_run(...)`: get-or-create atomicity, context refresh
  on reuse, `IntegrityError` handling.
- `find_checkpoint_unresolved_batch_jobs`, `TERMINAL_JOB_STATUSES`, batch job status
  transitions: consistency with the two lifecycle chains from AGENTS.md section 5.
- `prefetch_flow_events`: `FLOW_EVENT_KINDS` - canonical set; can event writes fail on
  unexpected kind (observability must not drop the pipeline).
- Do all write methods set `updated_at`/`finished_at` correctly (recovery relies on
  `finished_at` when classifying terminality).

**Priority**: CAS/lease/unique indexes > transitions > events.

---

### S03 - LLM clients: retries, token budgets, transport, trace sink
**Size**: ~3,050 lines.
**Files**:
- `src/yki/llm/client.py` (2,020), `src/yki/llm/schemas.py` (201)
- `src/yki/llm/trace_sink.py` (544)
- `src/yki/config.py` (236), `src/yki/defaults.py` (65)

**Checklist**:
- Retry loops in structured calls: token-limit expansion up to
  `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING` (15360) - termination, exponential
  backoff, behavior when the ceiling is below the starting limit; distinction between
  transient API / JSON parse / missing parsed output; are maximum attempts finite
  everywhere?
- **Single-submit boundary** (AGENTS.md section 16, contract C22): after publishing
  durable batch tracking, client retry must not create a second Vertex job in the same
  stage attempt. Find all paths where retry wraps a batch call.
- `GoogleLLMClient`: `transport` normalization (`live` -> `provider_default` -> batch),
  client forks and shared collector state (usage aggregation), thread safety of shared
  counters.
- Persisting `finishReason` (MAX_TOKENS) from batch responses - does it trigger the
  same retry loop as the online path (AGENTS.md section 16)?
- `trace_sink.py`: best-effort strictly followed (all exceptions swallowed with a log
  and never interrupt generation flow); payload sanitization (`parsed`,
  `output_parsed`, `parsed_arguments` removed); any blocking synchronous file IO in the
  event loop?
- `schemas.py`: strict regex constraints (`exercise_type`), field optionality - can a
  legal provider response cause ValidationError?
- `config.py`/`defaults.py`: value consistency with the AGENTS.md section 4 table;
  default paths; `allowed_user_ids` parsing.

**Priority**: retries/single-submit > transport/usage > sink > schemas/config.

---

### S04 - Batch collector: Vertex Batches API, GCS, JSONL
**Size**: ~2,000 deep lines + ~1,000 review-only lines.
**Files**:
- `src/yki/llm/batch_collector.py` (1,144)
- `src/yki/llm/prompts.py` (874) - review only: builders, substitution, escaping
- `scripts/vertex_batch_jobs.py` (1,021) - review only: convergence with runtime status semantics

**Checklist**:
- Detached lifecycle (prepare/submit/poll/download): what remains in GCS/Vertex on an
  exception in each phase; is each phase idempotent when called again?
- `_poll_until_done()` waits forever (AGENTS.md section 19): who cancels it and how;
  what happens to the task on `service.close()`; can poll survive shutdown?
- Auto bucket creation: two-process race, 409 handling, permissions.
- `$ref`/`$defs` inlining in `responseJsonSchema`: recursive schemas, name collisions,
  nested definitions (AGENTS.md section 16 - without inlining batches fail before
  inference).
- Result parsing: tolerance for extra fields; matching by `custom_id` /
  `request_fingerprint` - robustness against duplicate/missing JSONL rows; empty
  candidates; error rows (per-line status).
- JSONL upload/download: partial writes, encoding, large files, missing output prefix
  when SUCCEEDED.
- Usage aggregation from batch - double-counting on retries/replay?
- `prompts.py`: builders do not fail on empty/special inputs (empty form plan, quotes
  and braces in lexemes - f-string/format injections).

**Priority**: poll/lifecycle/parsing > schemas > usage > prompts.

---

### S05 - Stage-checkpoint core and prefetch observability
**Size**: ~2,350 very dense lines + contract reading.
**Files/zones** (`src/yki/core/prefetch.py`, approximate ranges from `8ab4aec`):
- Stage keys, logging, `_decode_stage_request_keys`, `_ensure_checkpoint_batch_job_id`,
  `_llm_generate` - zone ~3901-4725
- **`_execute_stage_checkpoint`** - zone 4725-5527 (central method, read line by line)
- `_upsert_observation_stage_call`, `_create_observability_run`, `_finish_observability_run`,
  `_build_stage_run_context` - zone 5527-5688
- `src/yki/core/prefetch_observability.py` (292)
- OBSERVABILITY_CONTRACT.md sections 3, 4, 6 (guarantees C20-C26 and neighbors) - specification

**Checklist**:
- `_execute_stage_checkpoint`: all branches (fresh / reuse succeeded / resume batch /
  pre-reconciled `checkpoint_completed` / failed previous attempt). For each outcome:
  correct stage_call statuses, `request_keys_json` is not overwritten while a live
  Vertex job exists (protective RuntimeError guard - C22 / "Batch job tracking safety"
  in section 16), `actual_transport` updated, flow events `state_transition` /
  `recovery_resumed` / `checkpoint_reused` include `generation_attempt` (C26).
- `UNIQUE(run_id, stage_key, attempt_no)`: in what failures can `attempt_no` conflict,
  and what happens?
- One stage attempt = at most one real Vertex job (C22): check `BATCH_JOB_SUBMITTED_HOOK`
  and error paths after submit.
- `CancelledError` invariant (section 16): handlers do not write domain state; find all
  `except` blocks in the zone and make sure `CancelledError` is not caught by
  `except Exception` (or is correctly re-raised).
- Linking `trace_id` -> stage_call -> flow events (C20, C25): nullable paths; if trace
  is not written (sink best-effort), the pipeline must not break.
- `lemma_work_id`/`target_work_id` are set on the stage_call rows that actually
  produced artifacts.

**Priority**: all of `_execute_stage_checkpoint` > events > logs/keys.

---

### S06 - Sequential generation path: quality gate, duplicates, deleted-card regeneration
**Size**: ~2,100 lines.
**Files/zones**:
- `src/yki/core/prefetch.py`: `_SequentialTargetExecutor` (~285-906),
  `_DeletedCardRegenerationTargetExecutor` (~906-1064),
  `_regenerate_deleted_cards_once/_for_pair/_regenerate_deleted_card` +
  `_build_target_from_deleted_card` (~6742-7054),
  `_generate_validated_unit_for_target` (~7438-7833),
  `_run_stage_recoverable_attempt` + `_finish_stage_run_from_result` +
  `_update_run_from_target_result` (~5688-5946),
  `_select_target`/`_select_ranked_target`/`_build_target_from_lemma`/`_commit_generated_form`
  (~9182-9397), quality summary helpers (~10816-10942)
- `src/yki/core/unit_quality.py` (279)

**Checklist**:
- Quality gate: structural checks + LLM validation; retry-loop termination
  (`generation_attempt`), `quality_*` events for every outcome; what happens on
  exhaustion (`quality_gate_exhausted`) - is terminal target_work status set?
- Duplicates: `_advance_target_work_to_duplicate`, shared_cards uniqueness conflict on
  save (`save_duplicate`/`save_failed`) - idempotency of repeated finalize,
  whether `saved_shared_card_id` is written before or after actual insert.
- `used_target_forms_json`/`completed_focuses_json`/`attempt_index`: durable consistency
  on retries; virtual sets do not leak into durable state (C35).
- Deleted-card regeneration: UPDATE in place of the same row, `is_deleted=0` only after
  successful content write; what happens on crash between generation and UPDATE; can
  regeneration revive a card that conflicts with an active uniqueness constraint?
- `_run_stage_recoverable_attempt`: canonical target_work row creation (`reserved`),
  movement only through state machine; exception handling for each stage - any path
  where a target remains in `unit_generating` forever after a non-recoverable error
  (without recovery)?
- Terminal handoff in sequential path (`_complete_run_if_targets_terminal` contract -
  barrier): no direct `update_prefetch_run(status='completed')` bypass.

**Priority**: quality gate + target_work terminality > duplicates/save > regeneration.

---

### S07 - Shared-batch top-up: bulk path, parallel evaluation, finalization
**Size**: ~2,700 lines.
**Files/zones** (`src/yki/core/prefetch.py`):
- Dataclasses/NamedTuple zone ~156-285 (`PrefetchTarget`, `ResolvedFormPlan`,
  `BatchJobHandle`, `BatchGenerationOutcome`, seeds/dispatch/evaluation)
- `_PreparedBatchTargetExecutor` + `_FinalizeStageLink` + runtime state (~1064-1707)
- Pair-task plumbing: `_sync_pair_top_up_tasks`, `request_pair_top_up`, `_top_up`,
  `_top_up_round` (~2007-2106, ~6477-6742)
- `_batch_top_up_phase(_body)` (~7054-7438)
- `_batch_generate_units` (~7833-8258)
- `_drive_batch_targets_to_evaluated`, `_evaluate_batch_results(_with_executor)`,
  `_complete_batch_job_after_finalization`, `_collect_phrase_conflict_issues` (~8258-8651)
- `_finalize_ready_batch_targets`, `_finalize_ready_targets_with_executor`,
  meta/lookup/merge helpers (~3371-3688), `_build_isolated_evaluated_batch_executor`

**Checklist**:
- Full happy path: reserve targets -> submit batch -> poll -> parse -> parallel
  evaluated pass -> finalization. At each step: what happens on a partial result
  (some custom_id missing from output) - does it terminalize as `missing_result`?
- Parallel evaluation: executor isolation (isolated evaluated-pass seeds), races on
  shared used_forms/focuses sets between parallel targets of the same pair,
  last-writer-wins on `prefetch_runs.stage` (allowed by section 16, but only for stage).
- Live fallback from `_PreparedBatchTargetExecutor`: reuse of durable
  `used_target_forms_json`/`attempt_index`, direct accepted stage link write (C22).
- Finalization: reuse of live executor on happy path (does not depend on persisted
  `unit_generate:*` stage_call rows - section 5); `_complete_run_if_targets_terminal`
  barrier; run transitions `running -> waiting_children -> finalizing -> completed` -
  are all paths closed, any outcome where all targets are terminal while the run is
  stuck in `waiting_children`/`finalizing`?
- `batch_min_requests`: branch "too few requests -> sequential" - gap-count correctness.
- Cross-kind duplicate guard (`top_up_round` x `top_up_live_stage`): can it block a
  pair forever because of an old stuck non-terminal run - link to S08.
- `_heartbeat_batch_leases` / `_poll_batch_job_until_terminal` (~3688-3751): lease
  renewal during long polling, cancellation on close.

**Priority**: run/target terminality > parallel evaluation > fallback > min_requests.

---

### S08 - Recovery, reconciliation, service lifecycle/shutdown
**Size**: ~2,500 lines (highest hang/dead-end risk).
**Files/zones** (`src/yki/core/prefetch.py`):
- Lifecycle: `__init__`, `start`, `close`, `_release_all_work_leases`,
  `_ensure_background_task`/`_cancel_background_task`, live-run registry
  (`_track_live_run`, `_track_created_live_run`) (~1707-2041)
- Recovery loops: `_recovery_loop`, `_recover_inflight_runs_once`,
  `_reconcile_checkpoint_batch_jobs_once`, `_reconcile_stage_call_for_completed_batch`,
  `_recover_batch_jobs_once`, `_recover_stale_work_items_once`,
  `_recover_orphan_runs_once`, `_recover_single_batch_job`,
  `_resume_finalizing_top_up_round` (~2106-3371)
- Reconstruction: `_build_recovery_request_lookup`, `_select_replay_unit_stage_call`,
  `_batch_result_from_stage_checkpoint`, `_reconstruct_*` (~3751-3901, 3957-4045)
- Barrier `_complete_run_if_targets_terminal` (~4045-4093)
- `_recover_single_stage_run`, `_recover_run_dependent_target_children`,
  `_recover_run_without_target_work`, `_resume_stage_run_without_targets`,
  `_resume_top_up_round_without_targets` (~5946-6443)
- Cross-read: AGENTS.md section 16 "Google Batch API behavior" (full list of recovery
  invariants), tests `test_shutdown_behavior.py`, recovery integration tests.

**Checklist**:
- `_recover_orphan_runs_once` decision tree (5 paths from section 16): for EACH
  combination (run_kind x batch job state x children state), make sure there is an
  outcome; include a matrix in the report. Special case: `topic_seed_expand`
  (pair-reuse defer) - if the pair is no longer active (user removed topic), does the
  run hang forever?
- **No orphaned batches**: every recorded Vertex job is collected by recovery; paths
  where a job exists in `prefetch_batch_jobs`, but no recovery path can pick it up.
- Recovery phase order (reconcile -> orphan -> batch) and live-run registry: race between
  live-run registration and a recovery pass (atomicity under async lock - section 5);
  refcount: can the counter fail to reach zero (leak -> run invisible to recovery
  forever)?
- Lease 300s: run lives longer than lease during long poll - is renewal present on all
  long paths? What if lease expires, a second process picks up the run, and the first
  process is still alive?
- `_resume_finalizing_top_up_round`: DB-first reconstruction; "fails loudly" - which
  states remain after loud failure (run -> failed, targets? batch job?).
- Shutdown: `close()` - cancel tasks with `asyncio.wait_for(..., 5.0)`, what happens to
  tasks that do not cancel in time; is `_release_all_work_leases` always called?
  `CancelledError` invariant on close paths (no domain state writes).
- `_recover_stale_work_items_once`: lemma_work/target_work with expired lease - are all
  active states covered? What about `accepted`/`finalizing` target without a run?

**Priority**: orphan recovery matrix + no-orphaned-batches > lifecycle/shutdown > stale work.

---

### S09 - Lemma/form pipeline: drivers, type resolution, form plan, topic seeds
**Size**: ~4,000 lines (much of it linear normalization/prompts).
**Files/zones**:
- `src/yki/core/prefetch_work.py` (1,351) - `LemmaWorkDriver`, `TargetWorkDriver`,
  `TargetExecutionContext`, `PreparedTargetCandidate`, `TargetDriveGoal`
- `src/yki/core/prefetch.py`: lemma executors `execute_resolve_type` /
  `execute_validate_or_generate` / `_lemma_execute_*`, `_store_target_work_generated_payload`,
  `_fail_active_target_work_rows`, `_advance_target_work_to_duplicate`,
  `_complete_lemma_work_ready` (~4093-4408); ranked pool + topic seeds
  `_ensure_ranked_pool_capacity`, `_expand_ranked_pool_batch(_body)`,
  `_normalize_topic_seed_lemmas`, `_enrich_topic_seed_candidates` (~8651-9182);
  form pipeline `_ensure_lemma_form_plan` -> `_run_lemma_form_pipeline` ->
  `_resolve_lemma_type` -> `_validate_lemma_forms` plus normalization/fallback
  (~9397-10816)
- `src/yki/core/lemma_type_resolution.py` (431)
- `src/yki/core/form_selection.py` (133), `src/yki/core/lemma_form_catalog.py` (281)

**Checklist**:
- `LemmaWorkDriver`/`TargetWorkDriver.drive()`: loop termination in every state; behavior
  on CAS loss; reuse of `ready` lemma_work by multiple runs; `catalog_signature`
  invalidation (old-catalog plan is invisible).
- `TargetDriveGoal` evaluated-vs-terminal boundaries (unit tests for boundaries already
  exist - compare with code).
- Type resolution: deterministic retry/voting, tie-break, transport-scoped cache; vote
  lineage - every external vote = separate stage attempt (C23, section 16);
  non-termination with endlessly conflicting votes is impossible (hard vote ceiling)?
- Form plan: C21 - failed validation does not promote plan as `source="llm"`;
  fallback plan (`source="fallback"`) - when it is created, whether it is regenerated
  later; `filter_for_mode` register filtering (empty block -> original, section 16);
  `omitted_slot_ids` consistent with the plan; UNIQUE conflicts when writing plan
  (slot_id/form_fi) - atomic replacement of the old plan.
- Topic seeds: `topic_seed_expand` run - pair-scoped reuse; seed normalization (dedupe,
  empty values, case); lemma_pool rank-conflict writes; `topic_generation_progress.next_rank`
  advancement (rank skips/repeats).
- `form_selection.py`: strict slot selection - when no suitable slot remains for a card
  (all completed), outcome is correct and not an infinite loop over the lemma.

**Priority**: drivers (termination) > form-plan C21/fallback > type resolution > seeds.

---

### S10 - Telegram layer and lesson orchestrator
**Size**: ~3,650 lines.
**Files**:
- `src/yki/bot/app.py` (319), `handlers.py` (763), `conversation.py` (1,036),
  `keyboards.py` (159), `middleware.py` (80)
- `src/yki/core/session.py` (729), `message_formatter.py` (76), `srs.py` (57),
  `models.py` (94)
- `src/yki/adapters/telegram.py` (47), `src/yki/__main__.py` (278)
- `src/yki/audio/tts.py` (127) - audio callbacks are tied to conversation

**Checklist**:
- ConversationHandler: state/transition map; paths where the user cannot exit (lost
  fallback, unregistered callback); parallel commands during an active lesson;
  `per_user`/`per_chat` settings.
- Background task waiting for a card (section 16): cancellation on /reset, /stop,
  timeout, shutdown; double lesson start -> two tasks?; `SESSION_ACTIVITY_CHECK_INTERVAL_SEC`
  loop termination.
- `active_session_state`: snapshot/restore - restore with missing shared card (test
  exists - verify), incompatible payload after code update, cleanup after finish/reset.
- SM-2 (`srs.py`): formula correctness (easiness floor 1.3, intervals, repetitions reset
  on failure), `get_due_cards` - date boundary (today included? time zone).
- `topic_card_pointer`: advances only after successful lesson completion; what happens
  on crash between completion and advancement; `is_presented` flip 0->1 - who writes it,
  race between two users on one card.
- `/reset`: complete cleanup (settings/progress/pointer/active_session_state/
  active_topic_modes refcount) - link to `clear_user` in the prefetch service.
- Telegram chunking (`send_text`): 4096 boundaries, reply_markup on last chunk,
  Markdown entities, entity splitting.
- `app.py`/`__main__.py`: shutdown order (PTB stop -> prefetch close -> DB close?),
  error handler does not swallow critical exceptions; `--cleanup-gcs` branch.
- `middleware.py`: allowlist for every update type (callback_query, message, voice).
- `tts.py`: atomic cache write, concurrent requests for the same file.

**Priority**: conversation (hangs/lost state) > session/restore > pointer/SRS > periphery.

---

### S11 - Periphery, cross-cut pass, and consolidation
**Size**: ~1,750 lines of code + synthesis of all reports.
**Files**:
- `src/yki/korp/client.py` (276), `src/yki/tools/korp_catalog.py` (501)
- `src/yki/core/themes.py` (135), `corpus_profiles.py` (109)
- `src/yki/adapters/fake.py` (602) - review only: fakes must not mask real contracts
  (signatures/behavior match production implementations)
- Leftovers passed by previous sessions (see tracker and reports)
- From S09: during consolidation, link F-09-2 with F-05-1/F-08-2 (one fix wave -
  exception handling in `_execute_stage_checkpoint`); dead-code package F-09-1 +
  F-09-4 (+F-04-6, F-07-3); include 5 points from F-09-2 in the `except Exception`
  sweep; in the SQLite busy sweep, include `_get_frequency_hint` (shared_pool cache
  calls outside try, prefetch.py:10782)
- From S10: add F-10-6 to the dead-code package; HTML/length content checks in the
  quality gate idea (closes F-10-4 from the pool side); `--cleanup-gcs` vs
  no-orphaned-batches (link with S04/S08); in the section 19 sweep, include lesson-wait
  without timeout (intentional) and app.py constants; record "if concurrent_updates is
  enabled" hazards (TTS tmp collision, user_data races) in the final report

**Cross-cut checks**:
- Full reconciliation of Timeout Inventory (AGENTS.md section 19) with code: every
  timeout exists, values match, and conversely there are no undocumented infinite waits
  (`while True` without timeout/cancellation, `wait_for` without `TimeoutError` handling).
- Audit all `asyncio.create_task`/`ensure_future` calls for ownership and exception
  handling (lost tasks with swallowed exceptions); all `gather(..., return_exceptions=...)`
  results - are exception results handled?
- All `except Exception`/`except BaseException` in src/: where can `CancelledError` be
  swallowed unintentionally (section 16 invariant violation).
- Interprocess interaction of the three SQLite files: where `busy_timeout` can expire
  under load and cascade-drop a run.
- Korp: fallback `count_with_fallback` -> `query_hits`, network error handling -
  prefetch must not fail entirely because of Korp.

**Consolidation** (main artifact):
- Build `audit-report-FINAL.md`: all findings from all sessions in one
  table sorted by severity; deduplication; dependencies between fixes; recommended fix
  order (waves: data safety -> stuck/hang -> edge cases -> docs); aggregate list of
  "Checked - no issues found".

---

## 6. Progress tracker

| Session | Topic | Status | Date | Findings (C/H/M/L) | Report |
|--------|------|--------|------|--------------------|--------|
| S00 | Decomposition (this plan) | done | 2026-06-10 | - | AUDIT_PLAN.md |
| S01 | Storage foundation | done | 2026-06-10 | 0/1/2/6 | audit-report-S01-storage-foundation.md |
| S02 | ServiceRepo + state machine | done | 2026-06-10 | 0/1/2/4 | audit-report-S02-service-repo-state-machine.md |
| S03 | LLM clients | done | 2026-06-10 | 0/0/1/5 | audit-report-S03-llm-clients.md |
| S04 | Batch collector | done | 2026-06-10 | 0/0/1/5 | audit-report-S04-batch-collector.md |
| S05 | Stage-checkpoint core | done | 2026-06-10 | 0/0/2/2 | audit-report-S05-stage-checkpoint.md |
| S06 | Sequential path + quality gate | done | 2026-06-11 | 0/0/0/3 | audit-report-S06-sequential-path.md |
| S07 | Shared-batch top-up | done | 2026-06-11 | 0/1/0/2 | audit-report-S07-batch-top-up.md |
| S08 | Recovery + lifecycle | done | 2026-06-11 | 0/0/2/2 | audit-report-S08-recovery-lifecycle.md |
| S09 | Lemma/form pipeline | done | 2026-06-11 | 0/0/1/3 | audit-report-S09-lemma-form-pipeline.md |
| S10 | Telegram + orchestrator | done | 2026-06-11 | 0/0/1/5 | audit-report-S10-telegram-orchestrator.md |
| S11 | Periphery + consolidation | done | 2026-06-11 | 0/0/0/2 | audit-report-S11-periphery-crosscut.md |

Note (2026-06-11, after external review): the consolidated
`audit-report-FINAL.md` was removed; its decisions were moved into the session reports
(escalation F-07-1 -> HIGH, downgrade F-01-4 -> LOW, withdrawal of F-08-3, and narrowing
of 12 more findings). The counters in the table reflect final severities.

Rules: sessions run in order (S01 -> S11); S11 is strictly last. If a session finishes
partially, it remains `partial`, and the uncovered scope is either completed by an
extra unplanned session or explicitly moved to S11 (write this in both rows).

## 7. How to run the next session (operator prompt)

> Read `AUDIT_PLAN.md` and run the next audit
> session S<NN> according to its protocol (section 3) and scope (section 5). At the end,
> write the report `audit-report-S<NN>-<slug>.md` using the template
> (section 4) and update the tracker (section 6).
