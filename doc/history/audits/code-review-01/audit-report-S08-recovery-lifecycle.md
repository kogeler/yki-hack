# Audit S08: Recovery, reconciliation, lifecycle/shutdown - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-11. Scope status: complete by priorities (see "Not covered").
Zones: `src/yki/core/prefetch.py`: lifecycle `start`/`close`/`_release_all_work_leases`
(1855-1943), recovery loop and phase order (2106-2153), `_recover_batch_jobs_once`
(2326-2374), `_recover_orphan_runs_once` - full decision tree (2447-2691),
`_recover_single_batch_job` - key branches (2692-2980), `_recover_single_stage_run`
(5946-6088), `_recover_run_dependent_target_children` (6089-6154);
`_recover_stale_work_items_once` (2375-2444, read in S02).

## Summary for later sessions

- Orphan-recovery decision tree is implemented exactly per section 16 (including
  priority of branch 1.5 finalizing-top_up_round over skip of recoverable jobs); lease is
  passed into resume tasks and released in finally; task exceptions do not drop the loop;
  `_recovery_ready` unblocks pairs even on errors.
- **Previously open chains confirmed**:
  (a) **F-02-1/F-06-4**: all recovery child drives use `lease_owner=
  self._work_lease_owner` WITHOUT `ownership_granted=True` (`:5999`, `:2436`) - recovery
  is powerless for same-owner-expired children; worse, non-terminal result marks run
  `failed` while child is still live-active (F-08-1).
  (b) **F-05-1**: stage-resume exception "SUCCEEDED-but-unparseable" is logged and
  repeated every 30 s forever; run stays active -> pair blocked by cross-kind guard -
  permanent churn confirmed.
  (c) **F-07-1 is reproducible in recovery too** (`:2948-2967`): download-fail ->
  terminal job/run fail. One transient GCS error on either of two paths loses a succeeded
  batch forever - **recommend escalation of F-07-1 to HIGH** (done: escalated in S07
  report). Fixed: 8953ceb (FS01) - both paths plus finalization resume.
  (d) **F-04-1 (tail)**: positional rebuild of lookup from input JSONL is main replay
  path (`:2907-2922`), while safe fingerprint fallback (`_build_recovery_request_lookup`)
  is only backup. Order currently matches (ORDER BY id == submit order), but invariant
  is implicit and not locked by test. Fixed: 3dd1e67 (FS02) - replay paths pass
  persistent {custom_id: fingerprint} pairs, positional multi-request attribution
  forbidden.
- New: no run-lease heartbeat in stage-resume (F-08-2; interprocess risk - inside one
  process ticks are serialized by gathering resume tasks). F-08-3 (recovery serialized
  by longest Vertex job) was WITHDRAWN after re-check: `_recover_single_batch_job` does
  not poll a job to terminal.

## Findings

### F-08-1: Recovery marks run `failed` while live active child remains; same-owner children non-recoverable - orphaned active rows block lemma+form forever [MEDIUM, root is F-02-1 (HIGH)] [confidence: high]
- Where: `src/yki/core/prefetch.py:5999-6008` (`drive` without `ownership_granted` ->
  `_finish_stage_run_from_result` -> `_update_run_from_target_result`: any non-saved/
  non-duplicate result, including NON-TERMINAL early exit `claimed=False`, moves run to
  `failed`); `:2436` (stale-work fail branch); `prefetch_work.py:505-506, 893-894`
  (root).
- What happens: (1) child with expired same-owner lease -> drive returns active row
  without execution -> run `failed`, child remains active without parent;
  (2) `_recover_stale_work_items_once` for it hits the same dead-end;
  (3) partial unique index for active resource blocks new work for same lemma+form until
  restart. Additionally, even with foreign-owner child, lost `claim_existing` (live lease
  of another owner) also gives non-terminal -> run failed prematurely, while child is
  working.
- Fix plan: (1) primary fix is F-02-1 in `_claim_if_needed`;
  (2) in `_update_run_from_target_result`, distinguish terminal and active result
  statuses: active -> `waiting_children` (+ merge dependent id), NOT `failed`;
  (3) recovery drives of children of its own run with `ownership_granted=True` after
  `try_acquire_run_lease` (run lease already guarantees exclusivity). Integration test:
  child with expired same-owner lease -> recovery drives to terminal, run completed.
- Fixed: 50f613b (FS03) - items (1)+(2); option (3) rejected as more invasive
  (bypasses per-row CAS).

### F-08-2: Run lease (300 s) is not renewed in stage-resume/finalization-resume - concurrent double resume of one run (interprocess) [MEDIUM] [confidence: high]
- Where: `_dispatch_stage_resume`/`_finalization_resume_and_release`
  (`prefetch.py:2497-2574`) - tasks hold lease from `try_acquire_run_lease`, but neither
  `_recover_single_stage_run` nor `_resume_finalizing_top_up_round` heartbeats run lease
  (heartbeat exists only in batch top-up `_heartbeat_batch_leases` and in work-item
  drivers for targets). Driving child with batch transport can take minutes-hours.
- What happens: after 300 s, lease expires and no longer protects the run. Inside one
  process, double resume does NOT happen: the only recovery loop waits for `gather` of
  all dispatched stage/finalization resume tasks (`:2680-2688`) before next iteration.
  But recovery in ANOTHER process (or same one after switching to detached dispatch) sees
  run with expired lease in `find_recoverable_runs`, `try_acquire_run_lease` succeeds
  (expired) -> second parallel resume task for same run. CAS work-items protect against
  double LLM work, but run status is written by both tasks without coordination
  (`failed` <-> `completed` last-writer-wins), events/stage-calls duplicate, extra
  Vertex state-check requests appear. Section 16 says "leases ... are renewed during
  long batch polling/finalization" - false for these paths (documentation mismatch
  confirmed independently of scenario).
- Fix plan: shared heartbeat helper (following `_periodic_parent_heartbeat`) around
  resume-task bodies; or local "runs-in-recovery" registry in addition to live-registry.
  Test: resume longer than TTL -> second tick does not pick up run.
- Fixed: 1d4c8fd (FS06) - shared async context manager `_lease_heartbeat` wraps
  stage-resume and finalization-resume task bodies (and replaced local
  `_periodic_parent_heartbeat` in parallel evaluation); section 16 (lease renewal)
  aligned.

### F-08-3: [WITHDRAWN] Recovery serialized by longest Vertex job - not confirmed
- Initial claim (MEDIUM: "`_recover_single_batch_job` polls submitted/polling job to
  terminal without timeout - a live hour-long job blocks all other jobs, stale-work phase,
  and next ticks") was wrong on re-check: for non-terminal state, function performs ONE
  `get_job_state`, writes `polling`+`last_polled_at`, and returns immediately
  (`prefetch.py:2782-2808`) - no poll-to-terminal in recovery.
- Residual observation (not a finding): recovery phases are strictly sequential
  (`:2124-2152`), so delay of a single API/GCS call (state check, download results of
  succeeded job) delays the rest of the tick by its duration - bounded and acceptable.
- Documentation tail: docstring `_recover_inflight_runs_once` ("Phase 2 ... may block
  while polling Vertex for running jobs") describes behavior that no longer exists -
  update when convenient.

### F-08-4: Graceful shutdown does not release run/job leases of live top-up paths - recovery after restart waits up to 300 s [LOW] [confidence: high]
- Where: `prefetch.py:1896-1925` (`close()` -> only `_release_all_work_leases`, i.e.
  lemma_work/target_work); live batch top-up creates run/job immediately with process
  `lease_owner` (`:7087-7408`) and renews by heartbeat; there are no release calls for
  them outside recovery paths.
- What happens: recovery paths are not affected - batch-recovery and
  stage/finalization-resume release run/job leases in `finally` of their tasks
  (`:2368-2373`, `:2500-2505`, `:2561-2565`), including cancellation on shutdown. The
  uncovered class is live top-up: their `prefetch_runs`/`prefetch_batch_jobs` leases
  remain with live `lease_expires_at`, and after restart the new process (new owner uuid)
  cannot acquire that run/job until lease expiry (up to 5 minutes from last heartbeat) -
  `try_acquire_*_lease` rejects, pair recovery is delayed.
- Fix plan: bulk-release for runs/jobs by process owner prefix (requires stable prefix in
  owner strings: `proc-X:batch-...`), or release lease in finally of live top-up paths on
  cancellation. Test: close during live top-up -> restart -> run/job picked up on first
  tick.
- Fixed: 1d4c8fd (FS06) - run/job lease owner strings minted by `_mint_run_lease_owner`
  with stable process prefix (`proc-X:role-Y`); `close()` bulk-releases by prefix
  (`ServiceRepo.release_all_run_job_leases`).

### F-08-5: Orphan `topic_seed_expand` run for inactive pair stays active forever [LOW] [confidence: high]
- Where: `prefetch.py:2582-2588, 2600-2602, 2635-2641, 2650-2656` - all branches for
  pair-reuse kinds defer; re-entry possible only from `_expand_ranked_pool_batch()` on
  next top-up for the pair.
- What happens: if user removed topic (pair disappeared from `active_topic_modes`), run
  hangs active forever: every 30 s lease is acquired and released, log fills with
  `wait_for_pair_reuse`. Functionally harmless (unique pair index allows reuse of same
  row on reactivation), but permanent garbage + noise.
- Fix plan: in defer branch, check pair activity (via `active_topic_modes`); inactive ->
  move run to `failed` with `error_text="pair deactivated"` (reuse helper will still
  create/update row on reactivation). Test: pair deactivation -> run closed on next tick.
- Fixed: 1d4c8fd (FS06) - orphan-recovery defer branches check pair activity; inactive
  and no potentially live checkpoint job -> run `failed` ("pair deactivated"); with live
  job, defer remains (no-orphaned-batches).

## Checked - no issues found

- **Decision tree** (`_recover_orphan_runs_once`): all 5+1 branches from section 16 are
  implemented and reachable; branch 1.5 (finalizing top_up_round) runs BEFORE skip of
  recoverable jobs (comment explains why); terminal-success/fail/mixed classification
  correct; 4a closes only through barrier `_complete_run_if_targets_terminal`.
- **Lease discipline in classification**: acquire -> finally-release; for dispatched
  tasks, lease moves into task and is released when it completes (`_skip_lease_release`);
  double pick-up of one run within one tick impossible.
- **Error isolation**: resume tasks collected with `gather(return_exceptions=True)` and
  logged - one exception does not drop recovery loop; loop itself catches Exception and
  continues after 30 s; `_recovery_ready.set()` guaranteed even on failure (pairs do not
  block forever).
- **Live registry**: all phases skip runs live in current process (`_is_run_live_locally`
  in phases 1 and 2; reconcile by contract tests).
- **CancelledError invariant**: recovery paths log and re-raise without domain writes.
- **`_recover_run_dependent_target_children`**: missing dependencies -> loud failed;
  active -> waiting_children; terminal -> outcome by saved>duplicate>failed - matches
  section 5 contract for dependent ids.
- **Phase order 0->1->2->3** matches section 16 (orphan before batch - docstring
  rationale matches reality).
- **`close()`**: idempotent (`_close_lock`+flag), task cancellation with 5 s timeout,
  work-item leases released, store closed last; tasks that fail to cancel in time produce
  only log noise about closed DB (shutdown order in `bot/app.py` correct - prefetch
  before pools).
- **`_recover_batch_jobs_once`**: job lease + run lease (except completed runs),
  finally-release both; missing run - warning and skip.

## Passed to other sessions

- **S10**: `clear_user` in prefetch only refreshes pairs (personal data cleaned by bot
  layer; verify /reset completeness).
- **S11 (consolidation)**: escalate F-07-1 to HIGH (double path of succeeded-batch loss);
  link cluster F-02-1 + F-08-1 + F-06-4 into one priority fix package; F-04-1 - lock
  order invariant with test or change lookup-path priority; F-08-5 + stale-runs -
  general cleanup.

## Not covered

- `_resume_finalizing_top_up_round` (3041-3371) and candidate reconstruction
  (3751-3901, 3957-4045) were read fragmentarily; "fails loudly" branches are locked by
  C22 contract tests (three `test_finalizing_top_up_round_fails_*`), deep reading when
  fixing F-08-2.
- `_reconcile_checkpoint_batch_jobs_once` (2154-2252) - behavior locked by C23 tests
  (`test_reconciliation_*`); skimmed.
- Dynamic simulation of crash windows was not performed (deterministic tests with
  `_BatchPollCrashInterceptor` exist).
