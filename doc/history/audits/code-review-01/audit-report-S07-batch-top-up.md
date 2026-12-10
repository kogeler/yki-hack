# Audit S07: Shared-batch top-up - bulk path, parallel evaluation, finalization - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-11. Scope status: complete by priorities (see "Not covered").
Zones: `src/yki/core/prefetch.py`: `_batch_top_up_phase(_body)` (7054-7437),
`_batch_generate_units` (7833-8257), `_drive_batch_targets_to_evaluated` /
`_evaluate_batch_results_with_executor` (8258-8562), `_finalize_ready_targets_with_executor`
(3414-3439), `_complete_run_if_targets_terminal` (4045-4082),
`_collect_phrase_conflict_issues` (8628-8649), lookup/meta helpers (3488-3533).

## Summary for later sessions

- Batch path is designed with discipline: durable write order is correct
  (fingerprints -> batch_job(submitting) -> Vertex job -> submitted -> waiting_children),
  polling failure correctly LEAVES run/job to recovery (no-orphaned-batches for live
  jobs), parallel evaluation is isolated (frozen snapshots of virtual sets, isolated
  executors, heartbeat of leases), finalization is sequential, completion barrier is not
  bypassed.
- **Main finding (F-07-1, escalated to HIGH)**: transient DOWNLOAD error for results of
  an already successful Vertex job terminally fails batch_job/run/targets - results are
  never collected. This directly violates "no orphaned batches", while status
  `succeeded` is deliberately included in `RECOVERABLE_JOB_STATUSES`; S08 reproduced the
  same outcome on a second path in recovery.
- **Handoff F-04-1 (S04) almost closed**: runtime batch path stitches results by
  persisted fingerprints and canonical custom_id (`tw:<id>:<attempt>`), with no
  positional assumptions. Remaining check is only resume reconstruction in recovery
  (S08).
- **S06 handoff closed**: phrase conflicts are caught by quality gate BEFORE finalization
  in both paths (`_collect_phrase_conflict_issues` wired in batch at 7368, in sequential
  executor at 556, in prepared executor at 1277/1501) - F-06-1 remains only as TOCTOU
  window "check->save".
- **S02 handoff (EVALUATED lease)**: finalization always runs with
  `ownership_granted=True` (3434) - F-02-1 dead-end does not affect happy-path
  finalization; only recovery completion paths are vulnerable (S08).
- For S08: fate of run `finalizing` when barrier fails (non-terminal targets after
  cancelled evaluation); `attempt_numbers_by_custom_id` replay (C22 identity) lives in
  recovery paths 2998/3334.

## Findings

### F-07-1: Download failure for successful batch-job results terminally fails job/run/targets - results lost despite "no orphaned batches" [HIGH, escalated from MEDIUM] [confidence: high]
- Where: `src/yki/core/prefetch.py:8174-8207` (`except` around
  `collector.download_results`): `_fail_active_target_work_rows(...)` + batch_job ->
  `status="failed"` + run -> `status="failed"`.
- What happens: Vertex job reached SUCCEEDED (line 8153-8155: job already marked
  `succeeded`), but download failed (GCS network failure, temporary 5xx). Code moves job
  to terminal `failed` and fails run with targets. `failed` is not in
  `RECOVERABLE_JOB_STATUSES`, run `failed` is not in `RECOVERABLE_RUN_STATUSES` - no
  recovery loop will attempt to download ready results again. Batch money is lost, all
  targets of the round will be regenerated. AGENTS section 16: "If a Vertex batch job was
  submitted and recorded, its results MUST be collected on recovery. There are no
  exceptions". Status `succeeded` is in RECOVERABLE_JOB_STATUSES exactly for this
  scenario, but the error branch overwrites it.
- Scenario: any transient GCS failure at download time (after multi-minute batch wait,
  probability nonzero).
- Impact: systematic loss of batch results under unstable network; violation of core
  recovery invariant.
- Fix plan: in download-except, do NOT fail anything: keep batch_job `succeeded`
  (recoverable), run in `waiting_children`/`finalizing`, targets active; log and return
  None (recovery picks up via `_recover_batch_jobs_once` /
  `_resume_finalizing_top_up_round`). Terminal fail only after confirmed unrecoverable
  state (for example, GCS output absent for SUCCEEDED - preferably after N repeats).
  Integration test: download fails once -> recovery downloads and completes run without
  new generation.
- Escalation MEDIUM -> HIGH (consolidation): S08 reproduced a second independent path of
  the same loss in recovery (`prefetch.py:2948-2967`) - a single transient GCS error on
  ANY of two paths permanently loses succeeded-batch results, despite `succeeded` being
  deliberately included in `RECOVERABLE_JOB_STATUSES`.
- Fixed: 8953ceb (FS01)

### F-07-2: `gather` without `return_exceptions` in parallel evaluation - one escaped exception cancels evaluation of whole round [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:8351-8367` (`_drive_batch_targets_to_evaluated`).
- What happens: `drive()` normally does not raise (catches Exception internally), but
  there is a known exception leak path - `fail_target_work` on terminal row inside
  exception handler (`InvalidTransitionError`, F-02-2). One such exception cancels all
  sibling tasks in the middle of evaluation; cancelled targets remain active until
  recovery, run remains `finalizing` without barrier completion. Self-recoverable, but
  one "poisoned" target costs the whole round an extra recovery cycle.
- Fix plan: primary fix is F-02-2 (no-op instead of raise); additionally use
  `gather(..., return_exceptions=True)` with mapping exceptions to
  `BatchTargetEvaluationResult(status="failed_eval")` so target isolation is complete.
  Test: one drive raises -> others are evaluated.
- Fixed: 33076ff (FS07) - both items; integration test for old "sibling abort" contract
  rewritten to isolation
  (`test_parallel_batch_driver_dispatch_unexpected_exception_isolates_poisoned_target`).

### F-07-3: Dead condition in target-collection loop [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:7158-7162` - condition
  `available + len(targets_with_meta) < effective_buffer_size + len(targets_with_meta)`
  is algebraically equivalent to `available < effective_buffer_size` and does not change
  inside loop (`available += 0` at 7204 - no-op).
- Impact: no functional bug (limits are provided by `collect_limit` and `max_attempts`),
  but condition misleads reader about accounting for already collected targets: likely
  INTENT was `available + len(...) < effective_buffer_size + ...something`, i.e. stop
  collecting once buffer is reached including queue - currently collection can exceed
  real need (extra targets -> extra generation in large buffers).
- Fix plan: replace with explicit `len(targets_with_meta) < collect_limit` (already
  present) and delete dead condition, or implement intended accounting; turn
  `available += 0` into meaningful form (comment "card already exists - buffer does not
  grow" instead of code).
- Fixed: 3d5c6e4 (FS13)

## Checked - no issues found

- **Durable write order** (section 16): fingerprints persisted on targets before
  batch_job row creation; batch_job created as `submitting` BEFORE Vertex call;
  `submitted` only after name received; Vertex creation failure -> `submit_failed` +
  run failed + targets failed (no job exists - nothing to lose).
- **Polling failure** (8106-8113): run remains `waiting_children`, job `polling`, targets
  active -> recovery resumes live job. CancelledError propagates without domain writes.
- **Result stitching**: only fingerprint + canonical custom_id
  (`_resolve_batch_db_target` parses `tw:<id>:<attempt>`); no positional zip (handoff
  F-04-1 OK for runtime path).
- **Parallel evaluation**: isolated executor per target
  (`_build_isolated_evaluated_batch_executor`), frozen snapshots of virtual sets
  (C35 OK), run/job lease heartbeat every 40 s, heartbeat cancelled in finally; results
  collected in durable input order.
- **Replay identity of attempts** (C22): `attempt_numbers_by_custom_id` substitutes
  persisted numbers for sequential numbering on replay.
- **Missing/token-limit results**: classified into
  `PreparedTargetCandidate.for_missing_result` / token_limit_results;
  `LLM_TOKEN_LIMIT_HIT/RECOVERED` logs present (live-test contract section 16).
- **Finalization**: strictly sequential by target (`ownership_granted=True`,
  goal=TERMINAL) - no concurrent `save_shared_card` within a pair (handoff S01/S07 OK);
  only `accepted`/`finalizing` are finalized.
- **Completion barrier**: `_complete_run_if_targets_terminal` rereads targets, refuses
  with active targets (run remains recoverable); empty set -> completed with warning;
  no direct `status='completed'` bypass in batch flow (checked 7254, 7353, 7419).
- **Reservation skip branch** (7292-7308): dependent work ids are merged into run context
  (`dependent_target_work_ids`) - reconciliation on recovery (section 5) OK.
- **min_requests**: double check (before and after dedupe), leftovers terminalized before
  barrier; `return available, 0` resets attempt counter for sequential path OK (comment
  matches code).
- **Phrase conflicts**: checked as quality issue BEFORE finalization in batch,
  sequential, and prepared-executor paths (S06 handoff OK).

## Passed to other sessions

- **S08**: F-07-1 - make sure recovery classification "all-terminal batch jobs" has no
  similar force-fail branch for succeeded jobs; residual F-04-1 -
  `_recover_single_batch_job` -> `resume_job(request_lookup=...)`: source and order of
  custom_ids; behavior of run `finalizing` after cancelled evaluation (F-07-2);
  replay `attempt_numbers_by_custom_id` at 2998/3334.
- **S11**: F-07-3 - small loop-condition refactor together with other dead-code findings
  (F-04-6).

## Not covered

- `_PreparedBatchTargetExecutor.execute_unit_generate/execute_unit_validate/
  execute_finalize` (1317-1707) and `_run_live_fallback_generation` (1249-1317) were read
  fragmentarily (through calls and S02/S05 context): C22 fallback-metadata clauses are
  confirmed by contract tests
  (`test_batch_fallback_uses_target_metadata_and_skips_post_success_replay_query`);
  targeted reread should happen when fixing F-07-1/F-06-3.
- `_top_up_round` sequential loop (6477-6742) - partial (through S06); deep check of
  cross-kind duplicate guard is S08.
