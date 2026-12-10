# yki-hack audit fix plan

> Historical completed audit record. See the [history index](../../README.md); findings and
> commands below are not a current specification.

Date: 2026-06-11. Base: commit `8ab4aec`. Source of truth for findings:
session reports `audit-report-S01..S11-*.md` (after external review on
2026-06-11; the consolidated report was removed and its decisions were moved into the
reports).

Scope: **3 HIGH / 12 MEDIUM / 39 LOW / 1 info** (F-08-3 withdrawn during review).
The plan is split into 14 fix sessions (FS01-FS14), grouped by root causes and code
areas, and ordered so each portion builds on the previous one without conflicts:
data safety first, then dead-end states, then edge correctness, and finally hygiene
and documentation.

---

## 1. Fix-session methodology (mandatory for every session)

**Hard rule (no exceptions): no change is considered complete until it has resulted in
(a) test coverage for the change itself AND/OR (b) contract updates.** Specifically:

- **(a) Tests.** Every behavior change is covered by a test that fails before the
  change and passes after it. A fixed invariant is locked with a guard test (the
  invariant remains checked forever, not only in the fix scenario). Code removal
  (FS13) is covered by an architecture-guard test that prevents the pattern from
  returning, if such a test is appropriate.
- **(b) Contracts.** If the change introduces, changes, or clarifies a behavior
  invariant, it is recorded in contract documents (AGENTS.md sections 5/16/19,
  OBSERVABILITY_CONTRACT C-contracts): new invariants are added, changed ones are
  rewritten, and mismatches are resolved deliberately in one direction or the other.
  "Code fixed, contract left old" means the session is incomplete (the only allowed
  deviation is an explicit tail recorded in FS14; see step 6 below).
- For "code and contract" changes, both items are mandatory; pure documentation changes
  (FS14) require only (b); a test without a behavior change (locking an existing
  invariant, for example in the minimal FS02/F-04-1 variant) requires only (a), with an
  explicit note in the commit.
- Do not create duplicate entities, legacy wrappers, or compatibility layers only to
  avoid changing tests. If a correct change alters an API/result shape and existing
  tests break for technical reasons rather than the meaning of the behavior they
  verify, update all affected fixtures and tests to the new contract. Keep a
  compatibility layer only for a real runtime need and justify it explicitly in the
  final report/commit message.

Session steps:

1. Read this file's section for your session + the full text of linked findings
   (report file -> heading `### F-XX-N`) + referenced AGENTS.md /
   OBSERVABILITY_CONTRACT.md sections. Do not load anything else from reports into
   context.
2. Take a baseline: `make test-unit` (and area-specific tests listed in the relevant
   report header) must be green BEFORE edits.
3. Implement the session fixes. If a session describes an "architectural option",
   first evaluate it against the minimal option using the stated criteria and record
   the choice explicitly in the commit message.
4. Satisfy item (a) of the hard rule: one test per finding (each finding has a sketch
   in the report) that fails before the change; fixed invariants are locked by guard
   tests, not only scenario tests.
5. Run `make lint`, `make test-unit`, `make test-integration`.
6. Satisfy item (b) of the hard rule: bring contracts (AGENTS.md sections 5/16/19,
   OBSERVABILITY_CONTRACT) into alignment with the change. A tail may be deferred to
   FS14 ONLY by writing the specific tail into this file's FS14 section in the same
   commit; an unwritten tail means the session is incomplete.
7. Before finalization, show the operator: `git status`, changed files, check results,
   proposed commit message, and a short summary of what will be committed. Until the
   operator explicitly approves, it is forbidden to commit, mark the session `done`,
   fill date/hash in the tracker (section 6), or add `Fixed: <commit>` lines to reports.
8. Only after explicit operator approval, make a signed commit with the session changes.
   Use one substantive commit per session (or several logical commits). Start the
   message with `fix(FSNN): ...`.
9. The signed-commit requirement must not be bypassed. `--no-gpg-sign`, temporary
   disabling of `commit.gpgsign`, config/env overrides, removal/replacement of signing
   settings, and similar bypasses are forbidden. If signing is unavailable or
   `git commit` cannot sign, the agent stops and asks the operator to perform/unblock a
   signed commit; the tracker and reports are not updated as complete.
10. After a successful signed commit, verify that the commit is actually signed
   (`git log --show-signature -1` or an equivalent check for the configured signature
   type), obtain the actual hash, and only then mark progress: session status in this
   file's tracker (section 6) + add this line to each fixed finding in the session
   report:
   `- Fixed: <commit> (FS<NN>)`. The hash entry cannot be in the same commit whose hash
   it stores; if it must be committed to Git, that is a separate signed bookkeeping/docs
   commit after operator approval.

Safety rules: do not change DB schemas without a migration under the accepted policy
(see S01 "Checked"); do not touch the invariants from section 4 of this plan;
do not swallow `CancelledError` anywhere and do not write domain state from its
handlers (section 16).

---

## 2. Root-cause map (cross-cut threads)

These threads span several subsystems. Fix each as one session, with an architectural
root-cause resolution:

| Thread | Root | Findings | Session |
|------|------|----------|---------|
| Non-recoverable lease | `_claim_if_needed` rejects the owner before checking lease expiry | F-02-1, F-08-1, F-06-4 | FS03 |
| Untyped resume outcomes | generic RuntimeError is indistinguishable from defer / token-limit / permanent unparseability; every consumer interprets it differently | F-05-1, F-09-2, F-03-3, F-09-3, F-05-3, F-05-4 | FS04 |
| Ownerless / non-exception-safe locks | ad hoc acquire/release: exception between them means permanent blocking | F-01-1, F-01-2, F-11-2, F-01-3 | FS05 |
| Transient download failures become terminal | download exception handler treats a network failure as terminal failure | F-07-1 (+ F-04-3) | FS01 |
| Ambiguous card-save result | `save_shared_card` returns a bare id: "created", "deduped by foreign-lemma phrase", and "deduped own row" are indistinguishable | F-06-1, F-06-2, F-06-3, F-01-8 | FS09 |
| Observability drops domain flow | best-effort policy is applied pointwise (suppress at some call sites), not at the event source | F-05-2, F-02-7 | FS08 |
| Deleted DB resurrection | `get_db` creates the file on any access; background tasks survive `/reset` | F-10-2, F-01-5 | FS10 |

---

## 3. Fix sessions

### Phase 1 - data/result safety

#### FS01 - A succeeded batch is never lost [F-07-1 HIGH, F-04-3 LOW]
- Reports: `audit-report-S07-batch-top-up.md` (F-07-1 - main analysis and plan;
  recovery path - `audit-report-S08-recovery-lifecycle.md`, summary item (c)),
  `audit-report-S04-batch-collector.md` (F-04-3).
- Root: download-except on both paths (runtime `prefetch.py:8174-8207`,
  recovery `:2948-2967`) terminally fails the job/run/targets on a transient GCS
  failure - paid results of a SUCCEEDED job are lost forever, contrary to
  "no orphaned batches" (AGENTS section 16) and the fact that `succeeded` is
  deliberately included in `RECOVERABLE_JOB_STATUSES`.
- Approach: in download-except, do NOT terminalize: batch_job remains `succeeded`
  (recoverable), run remains `waiting_children`/`finalizing`, targets remain active;
  log and hand off to recovery. Locally, add bounded download retries. Terminal fail
  only for a confirmed unrecoverable state (for example, GCS output missing for
  SUCCEEDED, and even then only after N repeats). Also require usage dedup (F-04-3):
  maintain a set of already-counted job_names in the collector, otherwise the fix
  multiplies repeated downloads and doubles counters.
- Zones: `prefetch.py` (both download paths), `batch_collector.py`
  (`_merge_token_usage` calls in `resume_job`/`poll_and_download`).
- Tests: integration test "download fails once -> recovery downloads and completes the
  run without new generation" (both paths); "repeated download does not double usage".
  Account for mine #6 (section 5): `FakeBatchCollector` does not implement recovery
  methods - extend the fake.
- Dependencies: none (first session).

#### FS02 - Batch collector result-stitching integrity [F-04-1 MEDIUM, F-04-2, F-04-4, F-04-5 LOW]
- Report: `audit-report-S04-batch-collector.md` (all four; reconstruction-path context -
  S08 summary item (d), S05 summary "Handoff F-04-1").
- Root F-04-1: positional assumption "custom_ids order in `request_keys_json` ==
  input JSONL row order". The invariant is true today but not locked anywhere.
- Architectural option (preferred): remove positionality as a class of problems -
  persist `{custom_id: fingerprint}` pairs (fingerprint is already computed during
  preparation) and build lookup only from them on all reconstruction paths
  (resume + replay). Minimal option: a test that locks the ordering invariant.
  Selection criterion: if the reconstruction-path diff is under ~200 lines, use the
  architectural option.
- Same area: F-04-2 - when 100% unmatched and row counts match, raise a loud "echo
  format changed" error (NOT a positional fallback - output JSONL order is not
  guaranteed); summarize unmatched rows at ERROR instead of warning per row. F-04-4 -
  duplicate custom_id in output JSONL: first row wins + loud log (currently last wins
  silently). F-04-5 - `submit_and_wait` must not lose requests on submit failure
  (return/mark them).
- Tests: reversed custom_ids -> attribution correct/detected; mutated echo -> loud
  degradation; duplicate row; submit error.
- Dependencies: after FS01 (shared download/parse area - avoid conflicts).

### Phase 2 - dead-end states and hangs

#### FS03 - K1: non-recoverable same-owner lease [F-02-1 HIGH, F-08-1 MEDIUM, F-06-4 info]
- Reports: `audit-report-S02-service-repo-state-machine.md` (F-02-1 - root),
  `audit-report-S08-recovery-lifecycle.md` (F-08-1),
  `audit-report-S06-sequential-path.md` (F-06-4 - pair-level consequence).
- Root: `_claim_if_needed` (prefetch_work.py) rejects the owner before checking lease
  expiry -> lemma/target/pair are blocked until restart; recovery is powerless
  (child drives run without `ownership_granted=True`), and worse, it marks the run
  `failed` while the child is still live-active.
- Approach (one change closes all three records):
  1. Same-owner reclaim of expired leases in `_claim_if_needed` for both drivers -
     atomic CAS "owner = me AND lease expired -> extend" (or alternative: recovery drives
     children of its own run with `ownership_granted=True` after `try_acquire_run_lease` -
     `prefetch.py:5999`, `:2436`; the run lease already gives exclusivity). Evaluate both
     and choose the least invasive option for the state machine.
  2. `_update_run_from_target_result`: distinguish terminal and active child-result
     statuses - active -> `waiting_children` (+ merge dependent id), NOT `failed`.
- Tests: integration "child with expired same-owner lease -> recovery drives it to
  terminal, run completed, pair unblocked". Add a shared invariant test (to be completed
  in FS04): "no pair remains blocked when children are terminal and the service is live".
- Dependencies: none; opens phase 2.

#### FS04 - K3: typed resume outcomes and defer contract [F-05-1 MEDIUM, F-09-2 MEDIUM, F-03-3, F-09-3, F-05-3, F-05-4 LOW]
The widest thread: client -> checkpoint core -> lemma/seed pipeline -> recovery.
One design point covers findings from three sessions.
- Reports: `audit-report-S05-stage-checkpoint.md` (F-05-1, F-05-3, F-05-4),
  `audit-report-S09-lemma-form-pipeline.md` (F-09-2 - lists all 5 swallowing points +
  adapters; F-09-3), `audit-report-S03-llm-clients.md` (F-03-3). Contracts:
  AGENTS section 16 ("propagates without fallthrough", token-budget expansion), C22/C23.
- Root: an unsuccessful resume outcome is a generic RuntimeError; defer
  (`PrefetchWorkRetryLater`) is a RuntimeError subclass; MAX_TOKENS is not recognized.
  Consumers catch everything indistinguishably with `except Exception`.
- Architectural fix (recommended, this is the root-cause fix):
  type resume outcomes in one place:
  1. `resume_batch_job` (client.py): detect MAX_TOKENS through
     `_is_incomplete_batch_result` -> typed error (for example `LLMTokenLimitError` with
     metadata) instead of generic (F-03-3).
  2. `_execute_stage_checkpoint`: outcome mapping - defer -> propagate; token-limit ->
     terminalize the ATTEMPT outcome (stage_call -> failed with marker; batch_job is
     closed by reconciliation) + emit `token_limit_expanded`/`stage_call_error` +
     marker for an increased budget in the next durable attempt (F-05-1).
  3. Lemma/seed pipeline: `except PrefetchWorkRetryLater: raise` before
     `except Exception` at all 5 points from F-09-2 + propagate past conversion into
     error-result in `_lemma_execute_*` (driver already supports it, prefetch_work.py:629);
     decide the fate of re-raise at `:5172` (probably also typed propagation).
- Same branches: F-09-3 - `lw_row is None` guard in the "generation failed, no fallback"
  branch (meaningful error_text instead of AttributeError); F-05-3 -
  `clear_accumulated_retry_stats()` before both resume paths + `record_retry_metrics` in
  the pre-reconciled branch (C26 parity); F-05-4 - when batch_job is terminal and resume
  unsuccessful, give the operator a distinguishable error instead of infinite churn
  (+ test that locks current recovery by redownload when GCS outputs are available).
- Tests: lemma analogue of `test_prefetch_target_driver_boundaries` (executor raises
  RetryLater -> lemma_work remains active, plan not written, type not cached); resume
  MAX_TOKENS job -> attempt outcome terminal, event emitted, recovery tick does not loop;
  retry-metrics parity for fresh/resume/pre-reconciled. Complete the invariant test from
  FS03.
- Dependencies: after FS03 (recovery area stabilized; shared invariant test).

#### FS05 - K2: owned locks, TTL, and exception safety [F-01-1 HIGH, F-01-2 MEDIUM, F-11-2 LOW, F-01-3 MEDIUM]
- Reports: `audit-report-S01-storage-foundation.md` (F-01-1, F-01-2, F-01-3),
  `audit-report-S11-periphery-crosscut.md` (F-11-2).
- Root: ad hoc lock acquire/release. Expansion lock: acquire is not exception-safe
  (DB exception -> pool expansion permanently blocked), stale timeout is 10 minutes
  shorter than real batch expansion, release does not check owner, and `finally: release`
  has no suppress (can mask the original exception/cancellation). `DBManager.get_db` -
  check-then-create without a lock (connection and worker-thread leak).
- Architectural option (preferred): async context manager
  `expansion_lock(topic_id, mode)` that encapsulates exception-safe acquire, owner string,
  adequate TTL (longer than maximum batch expansion, or heartbeat), and suppressing +
  owner-checked release. All callers (`_ensure_ranked_pool_capacity`, etc.) move to it -
  the class of errors "forgot release / repeated release / foreign release" disappears.
- F-01-3: per-user `asyncio.Lock` (or common init lock) + double-check following
  `SharedPoolRepo._ensure_db`; connect+migrations in try/except with `await db.close()`
  on failure.
- Tests: DB exception inside acquire -> lock not stuck; process B release does not clear
  process A lock; two concurrent `get_db` calls for one user_id -> one connection,
  worker threads do not grow.
- Dependencies: independent; phase 2 because it includes HIGH priority.

#### FS06 - Run/job lease lifecycle: heartbeat, release, orphan runs [F-08-2 MEDIUM, F-08-4, F-08-5 LOW]
- Report: `audit-report-S08-recovery-lifecycle.md`.
- Root: long holders of run/job leases do not renew and release them uniformly:
  stage/finalization-resume do not heartbeat (risk of multi-process double resume +
  false promise in section 16); live top-up leases are not released on shutdown (recovery
  after restart waits up to 300 s); orphan `topic_seed_expand` run for an inactive pair
  lives forever.
- Architectural option: unified heartbeat helper (generalize existing
  `_periodic_parent_heartbeat`/`_heartbeat_batch_leases`) as a wrapper around bodies of
  all long holders (resume tasks, live top-up) + stable process owner prefix in owner
  strings (`proc-<uuid>:...`) with bulk release by prefix in `close()`. F-08-5: in the
  pair-reuse defer branch, check pair activity through `active_topic_modes`; inactive ->
  run `failed` ("pair deactivated") - the reuse helper recreates the row on reactivation.
- Tests: resume longer than TTL -> lease alive, second acquire rejected; close during
  live top-up -> restart -> run/job picked up on first tick; pair deactivation -> run
  closed on next tick.
- Tail in FS14: align section 16 (lease renewal).
- Dependencies: after FS03 and FS04 (same recovery area; changes layer on top).

### Phase 3 - edge correctness

#### FS07 - State machine and driver hardening [F-02-2 MEDIUM, F-02-3 MEDIUM, F-02-6, F-02-4, F-02-5, F-07-2 LOW]
- Reports: `audit-report-S02-service-repo-state-machine.md` (F-02-2/3/4/5/6),
  `audit-report-S07-batch-top-up.md` (F-07-2 - consequence of F-02-2).
- Contents: F-02-2 - `fail_*`/`complete_lemma_work_ready` idempotent on an already
  terminal row (no-op + warning instead of `InvalidTransitionError` inside exception
  handlers) - this also closes the main known exception leak in parallel evaluation;
  additionally F-07-2 - `return_exceptions=True` in the evaluation gather
  (`_drive_batch_targets_to_evaluated`). F-02-3 - check CAS result in `_drive_loop` for
  both drivers (loss -> log + correct outcome instead of silently lost artifacts).
  F-02-6 - catch IntegrityError in get-or-create (second process) -> reread row.
  F-02-4 - set `finished_at` in terminal transitions via direct CAS (or deliberately
  correct section 5 instead - then tail in FS14). F-02-5 - remove or implement the
  disposition referenced by `should_execute` but never returned by classifier.
- Tests: double-fail terminal row -> no-op; CAS loss in _drive_loop -> fixed outcome;
  concurrent get-or-create from "two processes".
- Dependencies: after FS03 (shared file prefetch_work.py).

#### FS08 - Observability as best-effort at source [F-05-2 MEDIUM, F-02-7 LOW]
- Reports: `audit-report-S05-stage-checkpoint.md` (F-05-2 - list of bare points),
  `audit-report-S02-service-repo-state-machine.md` (F-02-7),
  `audit-report-S09-lemma-form-pipeline.md` (summary - additional bare points
  9650/9898/9942/10007, seeds 8951/8996/9044).
- Root: "events = best-effort" policy is applied pointwise (suppress at some call
  sites), not at the source - every new event write site is bare again.
- Architectural fix (preferred): best-effort at emitter level - wrapper
  `_emit_event_best_effort` / suppress+log inside helpers
  `record_*`/`create_flow_event` call path (keep ValueError for unknown kind in tests via
  strict mode if needed). Pointwise suppress blocks can then be removed gradually as
  redundant.
- Tests: extend a guard test in the spirit of `test_prefetch_observability_guard`:
  monkeypatch event writes to raise -> quality gate drives unit to accepted, seed
  expansion and nondeterminism path do not fail.
- Dependencies: independent.

#### FS09 - K5: card finalization and duplicates [F-06-1, F-06-2, F-06-3, F-01-8 LOW]
- Reports: `audit-report-S06-sequential-path.md` (F-06-1/2/3),
  `audit-report-S01-storage-foundation.md` (F-01-8).
- Root: `save_shared_card` returns a bare id - "created new", "deduped by foreign-lemma
  phrase", and "deduped own previous output" are indistinguishable; UPDATE branches do
  not check rowcount.
- Architectural fix (preferred): typed save result
  (`created` | `deduped_by_phrase(existing_id, foreign_lemma?)` |
  `deduped_by_lemma_form(existing_id)`), plus rowcount check in UPDATE. Mapping in
  executors: phrase dedup by foreign lemma -> `is_duplicate=True` WITHOUT
  `_commit_generated_form` (F-06-1, closes TOCTOU window by consequence); match with own
  previous output (compare `generated_phrase_fi`/`generated_target_form`) -> `saved` +
  `saved_shared_card_id=existing.id` (F-06-3); `sqlite3.IntegrityError` -> reread card
  -> duplicate, not `save_failed` (F-06-2); rowcount=0 -> loud error (F-01-8a).
- Tests: two lemmas with the same phrase in one round -> second duplicate, slot not
  closed; re-drive finalizing row -> saved with link; concurrent insert -> duplicate;
  UPDATE nonexistent id -> error.
- Dependencies: after FS07 (terminal-transition semantics stable).

#### FS10 - Bot and lesson orchestrator [F-10-1 MEDIUM; F-10-2+F-01-5, F-10-3, F-10-4, F-10-5 LOW]
- Reports: `audit-report-S10-telegram-orchestrator.md` (all F-10-*),
  `audit-report-S01-storage-foundation.md` (F-01-5).
- Thread K4 "/reset" (root: `get_db` creates file on any access, background survives
  reset) - fix both sides together: (1) in `reset_callback`, before `delete_user`, cancel
  the lesson-wait task (`_cancel_pending_lesson_wait_task`); (2) in the prefetch sync
  cycle, before `get_db`, check file existence (`get_db(..., create=False)` /
  `db_exists`) - closes both deterministic (F-10-2) and racing (F-01-5) resurrection
  paths. For TTS cache - make a product decision (clear on reset or explicitly mention
  it in confirmation text) and lock it.
- Other items: F-10-1 - fallback feedback in lesson path following
  `_evaluate_review_answer` (LLM failure does not destroy the session). F-10-3 - in
  mixed review, on wrong answer call `complete_unit(was_correct=False)` (unified SRS
  semantics; contract already locked by orchestrator test). F-10-5 - route
  `/stop_lesson`/`/cancel` when a live DB session exists after restart (instead of
  "Unknown command"). F-10-4 - `html.escape` LLM content in all production sends +
  decide chunking for >4096 (can revive naive splitting from dead `TelegramMessageSink`
  - coordinate with FS13, which removes it).
- Tests: reset with active wait task -> DB file is not recreated; fake LLM raising ->
  session remains alive; wrong answer in mixed review -> SRS penalty; "poisoned" card
  with HTML special chars -> sent safely.
- Dependencies: independent (bot layer).

#### FS11 - LLM clients: config and accounting [F-03-1 MEDIUM; F-03-2, F-03-4, F-03-5, F-03-6 LOW]
- Report: `audit-report-S03-llm-clients.md`.
- Contents: F-03-1 - pass reasoning effort into Google client (OpenAI-compat
  `reasoning_effort` / batch `generationConfig.thinkingConfig`) - preferred, because
  config already promises this behavior; alternative - document OpenAI-only (tail in
  FS14). F-03-2 - decide expansion policy: proportional step (x1.5 with clamp to
  ceiling) or final retry directly at ceiling; or document actual maximum +768.
  F-03-4 - refresh Vertex access token before every attempt/by TTL, not only before the
  first. F-03-5 - usage accounting for non-shared collectors. F-03-6 - limit Vertex-job
  multiplication on untracked batch path (to ~13 per logical call).
- Tests: online call kwargs and batch payload contain reasoning config; expansion reaches
  ceiling in <=3 retries (under chosen policy).
- Dependencies: after FS04 (FS04 already changed `resume_batch_job` in this file).

### Phase 4 - hygiene and documentation

#### FS12 - Storage hygiene [F-01-4, F-01-6, F-01-7, F-01-9 LOW]
- Report: `audit-report-S01-storage-foundation.md`.
- Contents: F-01-4 - minimum invariant comment; better: `_op_lock` in
  `get_ranked_pool`/`get_lemma_form_plan` (readers are rare, contention insignificant) -
  closes the latent window permanently. F-01-6 - write `created_at` in UTC
  (`datetime.now(timezone.utc)`), keep comparison with `'localtime'`; lock chosen window
  semantics. F-01-7 - version per-user DBs following shared-pool pattern (fail-fast on
  incompatible version, fixed version row). F-01-9 - `record_trace` works with a copy of
  payload.
- Tests: from finding sketches (concurrent reader sees old plan; card at 23:30 local ->
  DAY window; incompatible version -> RuntimeError; payload is not mutated).
- Dependencies: independent.

#### FS13 - Dead code [F-04-6, F-07-3, F-09-1, F-09-4, F-10-6 LOW]
- Reports: S04 (F-04-6), S07 (F-07-3), S09 (F-09-1, F-09-4), S10 (F-10-6).
- Contents: remove write-only `_last_output_blob_paths`; dead branch in target-collection
  loop condition; `_driver_managed=False` branch (`assert _driver_managed` or delegate to
  driver) + architecture-guard test "no direct calls with False in src/"; either reduce
  production `_resolve_lemma_type` to a single implementation (preferred; if FS04 did not
  already do it) or move `resolve_lemma_type_with_retries` to a test helper; bot-layer
  dead code (UNIT_DISPLAY, make_allowlist_check, TelegramMessageSink, LearningUnit) -
  subject to the FS10 chunking decision (if TelegramMessageSink was revived, do not
  remove it).
- Dependencies: strictly after FS04 and FS10 (their decisions define what is dead).

#### FS14 - Documentation and final reconciliation [F-11-1 LOW + tails]
- Reports: `audit-report-S11-periphery-crosscut.md` (F-11-1) + tails passed by
  FS06/FS07/FS11 (and any added during the process).
- Contents: section 19 Timeout Inventory - add 4 missing constants (F-11-1) +
  `EXPANSION_HEARTBEAT_INTERVAL_SEC` (new FS05 constant, shared_pool_repo.py; record it
  near `STALE_LOCK_TIMEOUT_MINUTES`);
  section 16 - lease renewal wording - closed in FS06 (contract updated in that session,
  FS14 only final reconciliation); section 5 - `finished_at` on direct CAS transitions
  (if FS07 chose doc option); docstring `_recover_inflight_runs_once` ("may block" -
  outdated, tail of withdrawn F-08-3); record FS10 product decisions (TTS on reset,
  chunking).
- Final reconciliation: go through tracker section 6 - all findings in session reports
  marked `Fixed`/`Deferred (reason)`; `make lint && make test-unit &&
  make test-integration` green on final state.
- Dependencies: strictly last.

---

## 4. Supporting invariants - aggregated "Checked - no issues found"

Confirmed by the audit on `8ab4aec`; fixes may rely on this and must not break it
(details are in "Checked" sections of the relevant reports):

- **Storage (S01)**: migration policy (shared v6 / service v6 / trace v1) fail-fast is
  correct; corrupted card_progress rows "fail loudly" - locked by tests as specification.
- **State machine (S02)**: CAS transitions are atomic (single UPDATE with
  WHERE state+version); transition matrices = AGENTS section 5 = partial unique indexes;
  every active state has a path to terminal.
- **LLM clients (S03)**: single-submit C22 is respected in all retry branches; all retry
  loops are finite; MAX_TOKENS from batch response triggers the same expansion as online;
  SDK retries disabled (no multiplication).
- **Batch collector (S04)**: detached phases are clean; `$ref`/`$defs` inlining is
  correct; bucket race handled; parsing tolerant; `_poll_until_done` cancellable;
  fork() shares usage totals.
- **Checkpoint core (S05)**: all 5 branches of `_execute_stage_checkpoint` are correct
  by C22; protective request_keys_json guard; literal CancelledError invariant; submit
  hook writes durable batch_job before polling.
- **Sequential path (S06)**: quality gate is finite; attempt_no values unique; deleted-card
  regeneration is consistent and restartable.
- **Batch top-up (S07)**: durable write order is correct; parallel evaluation is isolated;
  finalization does not depend on persisted stage-call rows; `_complete_run_if_targets_terminal`
  barrier is not bypassed.
- **Recovery (S08)**: orphan-recovery tree is implemented exactly per section 16; lease
  in finally; task exceptions do not drop the loop.
- **Lemma/forms (S09)**: driver and voting termination; C21 (failed validation does not
  promote `source="llm"`); plan normalization and catalog fail-fast; topic-seeds
  expansion is bounded and closes its runs.
- **Bot (S10)**: conversation map has no lost states; lesson-wait task has full lifecycle;
  snapshot/restore is robust; SM-2 canonical; shutdown order correct; PTB 22.6 processes
  updates sequentially.
- **Cross-cut (S11)**: section 19 - 32/32 matches; all create_task calls owned;
  CancelledError swallowed nowhere; all while True loops governed; busy_timeout uniform.

## 5. Mines - account for these during fixes (no findings, but easy to step on)

1. Enabling `concurrent_updates` in PTB will make bot-layer races live (TTS tmp file,
   user_data, duplicate wait tasks) - do not enable it incidentally.
2. Changing morph content of a catalog slot without bumping `catalog_id` does not
   invalidate stored form plans - catalog editing discipline.
3. Topic id uniqueness in themes.toml is not validated by the loader.
4. busy_timeout (5 s) has no retry layer: expiry flows into generic error paths -
   acceptable, but do not create new long transactions.
5. `--cleanup-gcs` deletes all blobs in the bucket, including input/output of live jobs
   from another process - use only when the service is stopped.
6. `FakeBatchCollector` does not implement recovery methods (`resume_job`, etc.) -
   tests for recovery paths will need fake expansion (relevant for FS01/FS04/FS06).
7. F-01-4 after downgrade: if a second shared_pool writer process or readers outside
   per-pair serialization appear, re-check (FS12 closes the window with a lock).
8. Lemma stages on Google use batch even with `transport="live"`
   (`_resolve_transport_label`) - account for this when debugging FS04 latency.

---

## 6. Progress tracker

| Session | Topic | Findings | Status | Date | Commit |
|--------|------|----------|--------|------|--------|
| FS01 | Succeeded batch is not lost | F-07-1, F-04-3 | done | 2026-06-11 | 8953ceb |
| FS02 | Collector result stitching | F-04-1, F-04-2, F-04-4, F-04-5 | done | 2026-06-11 | 3dd1e67 |
| FS03 | K1: same-owner lease reclaim | F-02-1, F-08-1, F-06-4 | done | 2026-06-11 | 50f613b |
| FS04 | K3: typed resume outcomes | F-05-1, F-09-2, F-03-3, F-09-3, F-05-3, F-05-4 | done | 2026-06-12 | 602e0fd |
| FS05 | K2: locks (expansion, get_db) | F-01-1, F-01-2, F-11-2, F-01-3 | done | 2026-06-12 | babe333 |
| FS06 | Lease lifecycle (heartbeat/release) | F-08-2, F-08-4, F-08-5 | done | 2026-06-12 | 1d4c8fd |
| FS07 | State machine hardening | F-02-2, F-02-3, F-02-6, F-02-4, F-02-5, F-07-2 | done | 2026-06-12 | 33076ff |
| FS08 | Observability best-effort | F-05-2, F-02-7 | done | 2026-06-26 | 37aee2a |
| FS09 | K5: finalization/duplicates | F-06-1, F-06-2, F-06-3, F-01-8 | done | 2026-06-27 | 6acb432 |
| FS10 | Bot/orchestrator (+/reset) | F-10-1, F-10-2, F-01-5, F-10-3, F-10-4, F-10-5 | done | 2026-06-27 | 9923157 |
| FS11 | LLM clients | F-03-1, F-03-2, F-03-4, F-03-5, F-03-6 | done | 2026-06-27 | 540d39b |
| FS12 | Storage hygiene | F-01-4, F-01-6, F-01-7, F-01-9 | done | 2026-06-27 | 096c6bf |
| FS13 | Dead code | F-04-6, F-07-3, F-09-1, F-09-4, F-10-6 | done | 2026-06-27 | 3d5c6e4 |
| FS14 | Documentation + reconciliation | F-11-1 + tails | done | 2026-06-29 | 7792633 |

Fields `Status=done`, `Date`, and `Commit` are filled only after explicit operator
approval, a successful signed commit with the session fixes, and signature verification.
Draft/expected hashes, unsigned commits, and commits created by bypassing signing
settings are not entered into the tracker.

Order: FS01 -> FS02 -> FS03 -> FS04 -> FS05 -> FS06 -> FS07 -> FS08 -> FS09 -> FS10 ->
FS11 -> FS12 -> FS13 -> FS14. Hard dependencies: FS02 after FS01; FS04 after FS03;
FS06 after FS04; FS07 after FS03; FS09 after FS07; FS11 after FS04; FS13 after FS04 and
FS10; FS14 last. The others (FS05, FS08, FS10, FS12) may be reordered if needed.

## 7. Operator prompt (for each session)

> Read `FIX_PLAN.md` and run the next fix session
> with status `todo` (respecting dependencies from section 6) according to the
> methodology in section 1. Before finalization, show the operator the summary, check
> results, and proposed commit message; commit, marking the session `done`, writing the
> hash to tracker section 6, and adding `Fixed: <commit>` lines to session reports may
> happen only after explicit operator approval. The commit must be signed; do not bypass
> signing settings (`--no-gpg-sign`, disabling `commit.gpgsign`, config/env overrides, and
> equivalents are forbidden).
