# Audit S02: ServiceRepo and prefetch state machine - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-10. Scope status: complete.
Files: `src/yki/db/service_repo.py` (2,349), `src/yki/prefetch_state.py` (246);
cross-reads: `src/yki/core/prefetch_work.py` (drivers - CAS/lease consumers, acquire/
claim/drive/_drive_loop/recover_stale zones read in full), targeted `prefetch.py` zones
(`_recover_stale_work_items_once`, reserve call sites, lease-owner wiring).
Baseline: 144/144 area-specific tests pass (state machine, work items, recovery,
stage events, target status, lemma/target work integration).

## Summary for later sessions

- **Main finding (F-02-1)**: a work-item row whose lease has the current process owner
  and has expired is **non-recoverable inside that process**: `_claim_if_needed` in both
  drivers returns `claimed=False` on owner equality BEFORE checking expiry. All re-entry
  paths (reserve -> skip, drive -> early exit, recover_stale -> early exit) reject it.
  Only restart fixes it (new `proc-<uuid>`).
- The ServiceRepo layer itself is solid: CAS transitions are atomic (single UPDATE with
  WHERE state+state_version), `claim_existing_*` increments version (a stolen lease
  invalidates previous owner's CAS), all reads are under `_op_lock` (no dirty-read issue
  from S01/F-01-4 - that is specific to shared_pool).
- Transition matrices in `prefetch_state.py` exactly match AGENTS.md section 5 and the
  active-status lists in service-schema partial unique indexes (S01 handoff closed).
- Every active state has a path to terminal; there are no holes in the transition graph.
- Two-level leases: runs/batch jobs - 300 s (`LEASE_DURATION_SEC`), work items - 120 s
  (`WORK_LEASE_TTL_SEC`) with 40 s heartbeat; comparison is lexicographic over fixed UTC
  format `%Y-%m-%d %H:%M:%S` - correct.
- `create_prefetch_run_targets` (bulk insert without lease) is NOT used by runtime -
  only by tests; all runtime target rows are created through `reserve()` with
  lease_owner.
- Lease owners: stable `proc-<uuid12>` per process (sequential/regen/stale-recovery),
  one-shot `batch-<uuid8>` per batch round, `recovery-<uuid8>`/`run-recovery-<uuid8>` in
  recovery - one-shot owners are not affected by F-02-1, stable owner is affected.

## Findings

### F-02-1: Same-owner row with expired lease is non-recoverable inside the process - permanent lemma/target skip until restart [HIGH] [confidence: high (mechanics) / medium (impact scale)]
- Where: `src/yki/core/prefetch_work.py:505-506` (lemma `_claim_if_needed`),
  `:893-894` (target `_claim_if_needed`) - shortcut `if row.lease_owner == lease_owner:
  return row, False` without checking `lease_expires_at`; classifier
  `src/yki/db/service_repo.py:2180-2192` (same-owner with expired lease ->
  `"abandoned_active"`); consumers: `ensure_ready` (`prefetch_work.py:568-573`),
  `reserve` (`:942-958`), `drive` (`:617-622`, `:988-993`),
  `_recover_stale_work_items_once` (`prefetch.py:2375-2444`).
- What happens: suppose an active lemma_work/target_work row has `lease_owner = proc-X`
  (stable owner of process X) and the lease expired (row is "abandoned": driver exited
  non-terminally - see triggers below). Any later attempt by process X to take it goes:
  classifier -> `abandoned_active` -> `_claim_if_needed` -> owner matches ->
  `claimed=False` -> early exit without execution (in `reserve` this becomes
  `already_owned_active`, `should_execute=False` - call sites `prefetch.py:5793/6921/7292`
  log "skipping"). This also kills the only background safety mechanism:
  `recover_stale`/`_recover_stale_work_items_once` uses the same
  `self._work_lease_owner` -> `drive()` exits on `not claimed` without doing work. The
  partial unique index on active resources meanwhile blocks creating a new row for the
  same (topic, mode, lemma[, required_target_form]).
- Triggers for "abandoned" rows with stable owner lease (normal paths, not exotic):
  `_drive_loop` lemma exit on downstream block (`prefetch_work.py:751-759`) - returns
  with active state and uncleared lease; `PrefetchWorkRetryLater`; early exits on lost
  CAS; pair task crash between transitions. During normal work, lease is never released
  (only bulk-release on shutdown).
- What should happen: an expired lease should be reacquirable by anyone, including the
  previous owner (`claim_existing_*` in SQL already allows this: WHERE
  `lease_expires_at < now` does not exclude same-owner - the driver shortcut is what
  blocks it).
- Reproduction scenario: lemma_work enters `validating_current`, detects active
  downstream target -> early exit (120 s lease remains); target completes after >120 s
  (common for batch transport); the next `ensure_ready` for this lemma - and all later
  attempts - returns the non-terminal row without executing. The lemma stops producing
  new cards until restart.
- Impact: silent block of specific lemmas/forms (and, if the selector keeps choosing the
  same slot, potentially pairs) for the whole process lifetime; recovery safety path
  fails exactly for rows owned by its own process.
- Fix plan:
  1. In both `_claim_if_needed` methods: use same-owner shortcut only with a live lease
     (`row.lease_expires_at is not None and row.lease_expires_at >= _utcnow()`),
     otherwise go to `claim_existing_*` (it will correctly reclaim expired same-owner
     lease).
  2. Symmetrically adjust `_classify_work_acquire_disposition`: same-owner + expired ->
     separate disposition (or same `abandoned_active`; after fix (1) that is enough).
  3. Tests: same-owner with expired lease -> `ensure_ready`/`reserve` reclaim and drive
     to terminal; `recover_stale` with same owner actually drives the row.
- Fixed: 50f613b (FS03) - same-owner shortcut only with live lease; classifier unchanged
  (already correct).

### F-02-2: `fail_lemma_work` / `fail_target_work` / `complete_lemma_work_ready` raise `InvalidTransitionError` on already-terminal row - inside exception handlers [MEDIUM] [confidence: high]
- Where: `src/yki/db/service_repo.py:1604-1649` (`complete_lemma_work_ready`,
  `fail_lemma_work`), `:2035-2054` (`fail_target_work`) - all read the row and pass
  `expected_state=row.state` to `claim_*_transition`, which validates transition;
  terminal states have no outgoing transitions -> `ensure_allowed_*` raises. Unprotected
  calls from error handlers: `prefetch_work.py:645` and `:1019` (inside
  `except Exception` in `drive()`).
- What happens: if a row became terminal concurrently (CAS race with recovery, or
  exception in `_drive_loop` after terminal transition), `fail_*` inside the exception
  handler raises `InvalidTransitionError`, masking the original error and violating the
  `drive()` contract "always returns a result". In `_recover_stale_work_items_once`, the
  lemma branch has one broad `suppress(Exception)` around the entire `recover_stale` -
  an exception on row N silently cancels recovery for rows N+1...N+k in that tick.
- What should happen: fail on terminal row is idempotent no-op (False);
  complete_ready on already-ready is no-op (True).
- Fix plan: in `fail_lemma_work`/`fail_target_work`, early `return False` when
  `row.state`/`row.status` is terminal; in `complete_lemma_work_ready`, `return True`
  when `state == ready`. In `drive()` handlers, add defensive try/except around fail.
  Test: double fail and fail-after-saved do not raise.
- Fixed: 33076ff (FS07)

### F-02-3: Unchecked CAS results in `_drive_loop` of both drivers - silent artifact/progress loss [MEDIUM] [confidence: high]
- Where: lemma - `prefetch_work.py:725-732` (resolve -> next_state, result ignored),
  `:777-783` (->validating_generated), `:789-799` (->ready: **plan artifacts**),
  `:802-809` (->failed); target - `:1102-1110` (->unit_generated:
  **generated unit**), `:1117-1123`, `:1138-1145`, `:1150-1193`
  (accepted/retry/rejected), `:1219-1225` (->finalizing); compare with reference
  `:1065-1076` (Step 1 - checked).
- What happens: on CAS loss (version increased by a competitor - for example
  `claim_existing_*` from recovery), code either silently continues with reread state or
  returns a non-terminal result. Worst cases: (a) lemma ->READY lost - completed LLM work
  (form plan) is discarded, row remains in `validating_*` (and with stable owner enters
  F-02-1 trap); (b) target finalize: card already saved by `execute_finalize`, but CAS
  to `saved` lost -> `transition_ok=False` is ignored (used only for flow event,
  `prefetch_work.py:1296`) - row remains `finalizing` while the card exists; repeated
  drive calls finalize again (outcome depends on executor idempotency - check in S06/S07).
- What should happen: every CAS is checked; loss -> loud log + early exit with reread
  state (as in Step 1).
- Fix plan: add `ok` check after every `claim_*_transition` in `_drive_loop` following
  Step 1 pattern; for ->READY/->saved additionally log artifact loss as WARNING with
  work_id/versions. Test: concurrent version increment between steps -> driver returns
  actual state and does not lose terminality.
- Fixed: 33076ff (FS07) - all CAS calls in `_drive_loop` of both drivers are checked;
  loss -> WARNING + early exit with reread state (`tests/unit/test_prefetch_work_cas.py`).

### F-02-4: Terminal transitions through direct CAS do not set `finished_at` - contract section 5 violation [LOW] [confidence: high]
- Where: target - `prefetch_work.py:1091-1098` (->failed/missing_result through
  `error_status`), `:1138-1145` (->failed), `:1180-1193` (->quality_rejected),
  `:1239-1252`, `:1279-1292` (->save_failed); lemma - `:708-715`, `:802-809`
  (->failed), `:789-799` (->ready). Only convenience helpers pass `finished_at`
  (`complete_target_work_saved/duplicate`, `fail_*`, `complete_lemma_work_ready`).
- What happens: AGENTS.md section 5 promises "terminal states persist finished_at", but
  most terminal rows get `finished_at = NULL`. Recovery logic is not currently broken
  (target classification uses status), but observability invariants and D7 queries by
  completion time are broken.
- Fix plan: centralize in `claim_lemma_work_transition` /
  `claim_target_work_transition`: if `new_state`/`new_status` is terminal and
  `finished_at is None`, fill `_utcnow()`. Remove duplicate passing from helpers. Test:
  every terminal transition gets non-null `finished_at`.
- Fixed: 33076ff (FS07)

### F-02-5: Repository-level `should_execute` references a disposition that classifier never returns [LOW] [confidence: high]
- Where: `src/yki/db/service_repo.py:187-189, 205-207` (`should_execute` checks
  `"claimed_abandoned_active"`), `:2180-2192` (classifier returns only
  `already_owned_active` / `foreign_active` / `abandoned_active`).
- What happens: `"claimed_abandoned_active"` is produced only by wrapper
  `TargetWorkDriver.reserve()` (`prefetch_work.py:948-951`). For raw results of
  `acquire_active_*`, property `should_execute` is effectively equivalent to
  `created_new` - misleading semantics: a future consumer of raw acquire gets False for
  an abandoned row and silently skips work. Today all runtime consumers go through
  reserve()/ensure_ready, so there is no functional bug.
- Fix plan: move "claimed" classification into repository (acquire with actual lease
  takeover atomically) or remove `should_execute` from the raw result and keep it only in
  the driver wrapper. Record disposition set in one place (enum).
- Fixed: 33076ff (FS07) - second option selected: enum `WorkAcquireDisposition`,
  `should_execute` only on driver-level `TargetWorkReservation`.

### F-02-6: Get-or-create atomicity is only in-process - second process gets raw `IntegrityError` [LOW] [confidence: high]
- Where: `service_repo.py:442-511` (`get_or_create_active_prefetch_run`),
  `:1343-1426` (`acquire_active_lemma_work`), `:1697-1797`
  (`acquire_active_target_work`) - check-then-insert under asyncio `_op_lock`;
  interprocess race is caught only by partial unique indexes, and `IntegrityError` is not
  handled.
- Impact: zero in single-process deploy; with a second process (CLI/second bot) -
  unhandled exception instead of reuse. Same family as F-01-2 (S01).
- Fix plan: wrap INSERT in try/except IntegrityError -> reread active row and return
  reuse; or document single-process invariant in repository.
- Fixed: 33076ff (FS07) - first option, in all three get-or-create/acquire paths.

### F-02-7: Flow-event write can drop caller path (ValueError on kind, SQLite errors) - safety depends on call site [LOW] [confidence: medium]
- Where: `service_repo.py:1187-1190` (`create_flow_event` raises on unknown kind);
  `src/yki/core/prefetch_observability.py` - all 9 helpers call
  `store.create_flow_event` without internal protection; protected example -
  `prefetch_work.py:1296-1316` (`suppress(Exception)`).
- What happens: static kinds are all canonical today (checked against `FLOW_EVENT_KINDS`,
  14 values == section 5), but two helpers accept kind as a parameter
  (`prefetch_observability.py:111, 140, 228`) - a caller typo drops the stage; SQLite
  errors while writing event also propagate if the call site is not wrapped.
- Fix plan: one policy - either all helper calls use `suppress` (events = best-effort),
  or kind validation is moved to the helper boundary with logging instead of raise.
  Passed to S05 to check all call sites in `_execute_stage_checkpoint`.
- Fixed: 37aee2a (FS08) - `ServiceRepo.create_flow_event` remained strict, while runtime
  helpers became best-effort at the source; SQLite/ValueError errors during event writes
  no longer propagate into prefetch hot path.

## Checked - no issues found

- **S01 handoff check**: active-status lists in partial indexes
  (`service_migrations.py:58-60, 208-210, 231-234`) ==
  `ACTIVE_RUN_STATUSES`, `LEMMA_WORK_ACTIVE_STATES_SQL`,
  `TARGET_WORK_ACTIVE_STATUSES_SQL`. No drift (but lists are hardcoded in SQL twice -
  change synchronously if modified).
- **Transition matrices** == section 5 canon; terminal reachable from every active state;
  terminals have no outgoing transitions. `ensure_allowed_*` correctly normalizes
  str/enum.
- **CAS**: single UPDATE `WHERE id+state+state_version`, `state_version+1` - atomic;
  `claim_existing_*` also increments version -> lease takeover invalidates in-flight CAS
  from previous owner (no double application of transitions).
- **Lease time semantics**: fixed UTC format, lexicographic comparison correct;
  `lease_expires_at IS NULL` treated as "claimable" in `claim_existing_*` and
  "recoverable" in `find_recoverable_*` - consistent.
- **`find_checkpoint_unresolved_batch_jobs`** == documentation
  (`checkpoint_submitted` + `checkpoint_failed` without `finished_at`);
  `TERMINAL_JOB_STATUSES` == section 5.
- **`update_run_target`** blocks raw status updates of canonical rows (ValueError).
- **FLOW_EVENT_KINDS** == section 5 table (14 kinds), all static helper kinds canonical.
- **ServiceRepo reads under `_op_lock`** - no in-process dirty reads of multi-step writes
  (unlike shared_pool, see F-01-4).
- **`get_or_create_active_prefetch_run`** on reuse clears `error_text`/`finished_at` and
  updates stage/status/context - matches section 5/16.
- **`prefetched_units`**: INSERT OR IGNORE/COALESCE-upsert correct; runtime lesson does
  not consume the table (as documented).
- **Work-item heartbeats**: periodic task (40 s) + event refresh after every executor
  step; TTL 120 s - 3x margin; heartbeat on stolen lease is quiet no-op (correct).
  Heartbeat task cancellation in `finally` with CancelledError suppressed.
- **`release_all_work_leases`** covers both work tables (run/job leases released by
  separate methods - check calls in S08).
- **`_recover_stale_work_items_once`**: top_up_round targets with a live parent run are
  correctly delegated to run-level recovery (`continue`); orphans fail with clear
  error_text; `virtual_*` sets are created fresh (C35 satisfied).
- **`build/parse_target_work_custom_id`** - symmetric, fail-safe parser.
- 144/144 area-specific tests pass.

## Passed to other sessions

- **S05**: F-02-7 - check all observability-helper calls in `_execute_stage_checkpoint`
  for protection; `attempt_no` selection policy under `UNIQUE(run_id, stage_key,
  attempt_no)` (risk of IntegrityError in attempt races).
- **S06/S07**: idempotency of `execute_finalize` when driving again a row that remained
  in `finalizing` with card already saved (tail of F-02-3); lease lifetime of
  `accepted` rows between evaluated pass and finalization in batch flow (one-shot
  `batch-<uuid>` owner mitigates F-02-1 - confirm finalization always runs with
  `ownership_granted=True`).
- **S08**: confirm all run-level recovery paths drive targets with
  `ownership_granted=True` (saw `prefetch.py:3434, 5733, 6957` - but `:2436`, `:5999`,
  `:6183` do not pass explicit flag and will hit F-02-1); granularity of
  `suppress(Exception)` in recovery loops (one failure must not cancel the rest of the
  tick).
- **S09**: main F-02-1 trigger - downstream-block early exit
  (`prefetch_work.py:751-759`): confirm that after targets finish the lemma really needs
  re-drive, and how non-terminal `LemmaWorkResult`
  (`resolving_type`/`validating_*`) is consumed in `_run_lemma_form_pipeline`.

## Not covered

- `error_status` semantics in `gen_result` (which exact terminal statuses executor passes
  through `error_status` - `missing_result` vs `failed`) - executor area, S06/S07.
- `TargetDriveGoal.EVALUATED` behavior on evaluated->finalizing races - S07.
- Dynamic behavior with two processes was not modeled (F-02-6 is a static conclusion).
