# yki-hack audit fix verification — follow-up plan

> Historical completed audit record. See the [history index](../../README.md); findings and
> commands below are not a current specification.

Date: 2026-07-06. Verified state: HEAD `98c2cd9`. Scope of verification: all 14 fix
sessions FS01–FS14 from `FIX_PLAN.md` (55 findings; F-08-3 withdrawn), checked against
the session commits AND against current HEAD (12 commits landed after FS14, including
the contract restructure `c08e6b1` and the move-only test split `e054bc4`).

Verification method: 7 independent verification passes (2 sessions each), each pass
reading the FIX_PLAN session section + full finding texts in the S01–S11 reports +
the fix commit diff + the current code/tests/contracts at HEAD, and running the
session-relevant test files. Baseline at HEAD: `make lint` clean, `make test-unit`
769 passed, `make test-integration` 429 passed.

## Overall verdict

**All 55 findings are correctly fixed at the code level and the fixes survive at
HEAD.** Every session implemented its plan's approach (or a justified deviation
recorded in the commit message), root causes are closed, invariants are test-locked,
and bookkeeping is complete (55/55 `- Fixed:` lines, tracker consistent, severity
tally matches the plan scope 3 HIGH / 12 MEDIUM / 39 LOW / 1 info).

No HIGH problems were found. The follow-up work splits into four root causes:

| Thread | Root | Worst severity | Session |
|--------|------|----------------|---------|
| Contract text lost/regressed after the fixes | post-FS14 restructure `c08e6b1` split AGENTS.md into contract docs and dropped or mis-condensed several methodology-(b) artifacts written by fix sessions; one surviving point (P61) now states the **pre-fix** semantics | MEDIUM | FF01 |
| Inventory/bookkeeping drift | later test refactors (`e054bc4`, live-test overhaul) moved tests and changed values §19 / OBSERVABILITY_CONTRACT still point at; one FS14 tail was skipped outright | LOW | FF02 |
| Behavioral residuals | six small code-level gaps left open by (or adjacent to) the fixes; none breaks a fixed invariant | LOW | FF03 |
| Test-coverage gaps | invariants that are correct at HEAD by inspection but not locked by a test that would fail on regression | LOW | FF04 |

Methodology: identical to `FIX_PLAN.md` section 1 (hard rule (a) tests and/or
(b) contracts; baseline before edits; `make lint && make test-unit &&
make test-integration` after; operator approval before any commit; signed commits
only; tracker updated only after signature verification). FF01/FF02 are
documentation-only sessions → item (b) only. FF03 items are code changes → items
(a) and (b). FF04 is tests-only → item (a) only.

Recommended order: **FF03 → FF01 → FF04 → FF02.** FF03 first because two of its
items are decisions whose outcome FF01 must document; FF02 last because it is pure
bookkeeping and benefits from the dust settling. FF01 and FF04 are independent of
each other.

> **Implementation status (2026-07-07): all four sessions implemented in the
> working tree** (FF03 and FF04 in parallel, then FF01+FF02 documenting the FF03
> outcomes). Per-item marks are recorded in each session's "Fix marks" block;
> deviations are noted inline. Verified on the combined tree: `make lint` clean,
> 777 unit + 443 integration passed. Not committed — awaiting operator-approved
> signed commit(s) per the methodology.

---

## FF01 — Restore contract text regressed by the `c08e6b1` restructure [MEDIUM]

Root: `c08e6b1` (2026-06-29, "add plans and contracts") split the old AGENTS.md
§5/§6/§16 into PREFETCH_CONTRACT.md / OBSERVABILITY_CONTRACT.md / STORAGE_CONTRACT.md /
LLM_CONTENT_CONTRACT.md / LEARNER_FLOW_CONTRACT.md and, while condensing, dropped or
regressed contract sentences that fix sessions had added as their mandatory item (b).
All invariants below remain **test-locked**, so behavior is safe; but the contracts no
longer describe HEAD behavior, and in one case actively contradict it. Fix all items
in one docs commit; no code changes.

1. **P61 states the pre-fix semantics (the only actively-wrong contract point).**
   `PREFETCH_CONTRACT.md:271-273` says "If one parallel evaluated child raises
   unexpectedly, siblings are cancelled/awaited before the error propagates" — that is
   the behavior FS07/F-07-2 **removed**. At HEAD an unexpected child exception is
   isolated to a `failed_eval` result while siblings keep evaluating
   (`src/yki/core/prefetch.py:8999-9034`); CancelledError propagates and only the
   orchestration-abort path cancels/awaits siblings (`:9002-9016`). Rewrite P61 to the
   isolation wording (FS07's own AGENTS §6 text from commit `33076ff` is the source).
2. **FS06 lease lifecycle (F-08-2/F-08-4/F-08-5) almost entirely undocumented.**
   Only the heartbeat half of P24 survives (`PREFETCH_CONTRACT.md:122-123`). Extend
   P24 with: stage-resume and finalization-resume task bodies run under the shared
   lease heartbeat (`prefetch.py:4076-4115`, wraps at `:2750-2754`, `:2857-2861`);
   run/job lease owners are process-namespaced `proc-<uuid>:<role>-<id>`
   (`prefetch.py:1986`, `:2163-2170`); `close()` bulk-releases run/job leases by
   owner prefix (`prefetch.py:2099-2122`, `service_repo.py:1402-1431`). Extend P57
   (`:259-260`) with the pair-deactivated closure: orphan `topic_seed_expand` run for
   an inactive pair is failed with "pair deactivated", EXCEPT when it may have an
   alive batch checkpoint (`prefetch.py:2793-2834`, `:2882-2887`).
3. **FS03/F-02-1 same-owner reclaim semantics lost.** No contract at HEAD mentions
   expired-lease reclaim (grep `reclaim|expired` over `*.md` is empty). Add a P-bullet
   near P24: a live same-owner work-item lease short-circuits the drivers; an expired
   lease is reclaimable by anyone, including the previous owner, via the
   `claim_existing_*` CAS (`prefetch_work.py:543`, `:994`;
   `service_repo.py:1712-1749`, `:2181-2221`).
4. **FS07/F-02-5 disposition canon lost.** Add a P-point: acquisition dispositions are
   the canonical `WorkAcquireDisposition` enum; raw acquire results carry no execution
   authority (`.created` only); `should_execute` exists only on driver-level
   reservations and is granted only after a successful takeover
   (`service_repo.py:180-238`, `prefetch_work.py:119-141`, `:1044-1056`).
5. **FS07/F-02-6 cross-process IntegrityError absorption lost.** Add near P18/P19:
   get-or-create/acquire paths absorb a concurrent-insert `IntegrityError` by
   rollback + re-read of the active row (`service_repo.py:530-550`, `:1511-1543`,
   `:1960-1993`).
6. **FS01/F-04-3 usage-dedup clause lost.** Add next to P43a: batch token usage is
   merged at most once per `vertex_job_name`; the dedup set is shared across
   collector `fork()` (`batch_collector.py:159`, `:189`, `:192-218`). Also restore
   the P43a detail dropped in condensation: on download failure of a SUCCEEDED job
   the run stays `waiting_children`/`finalizing` and targets stay active (only "must
   not terminalize the job" survives at `PREFETCH_CONTRACT.md:203-205`).
7. **FS02/F-04-5 submit-pending safety clause lost.** Add near P33–P36 (or under C22
   in `OBSERVABILITY_CONTRACT.md:223`): `submit_and_wait` clears pending requests only
   after a successful submit; a poll/download failure after submit never re-submits
   (`batch_collector.py:247-258`).
8. **FS11 numbers lost.** Restore in LC8 (`LLM_CONTENT_CONTRACT.md`): the
   reasoning-effort → `thinkingBudget` mapping low/medium/high → 1024/8192/24576
   (`client.py:55-59`); and the untracked-batch cap: non-checkpointed single-request
   Google batch `generate()` is capped at 6 Vertex jobs per logical call
   (`UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT`, `client.py:54`). In LC20
   (`LLM_CONTENT_CONTRACT.md:98-99`) note the expansion step formula
   `min(ceiling, max(ceil(x*1.5), x+256))` (`client.py:223-233`) and that small
   budgets cannot reach the ceiling within the retry limit (e.g. feedback
   1024 → 3456 after 3 retries) — the ceiling is reachable in one step only from
   budgets ≥ ceiling/1.5.
9. **FS12/F-01-6 timestamp semantics lost.** Add an S-point to STORAGE_CONTRACT.md:
   per-user `created_at` is written as offset-aware UTC ISO
   (`repo.py:170`, `:485-493`) and review windows convert with SQLite
   `date(created_at,'localtime')` (`repo.py:243`) — the intended local-day window;
   locked by `tests/integration/test_db_user_repo_integration.py:271-322`.
10. **Document the FF03 decisions.** Whatever FF03 decides for its items 5 and 6
    (expansion-lock ownership loss; shutdown release window) must be recorded in
    P64 / P24 respectively in this session if FF03 chose the "document as accepted"
    option.

Tests: none required (docs only), but keep the contract-referenced test nodeids you
touch resolvable (see FF02.4 for the checker).

**Fix marks (2026-07-07, working tree) — all 10 items done:**
1. Fixed: P61 rewritten to the `failed_eval` isolation semantics; the same pre-fix
   wording surviving in C30's tail was also aligned (justified extra: it
   contradicted HEAD and its own locking test).
2. Fixed: P24 extended (stage/finalization-resume heartbeats), new P24a
   (`proc-<uuid>:<role>-<id>` owner namespacing + shutdown bulk release), P57
   extended (pair-deactivated closure with the alive-batch exception).
3. Fixed: new P24b (live same-owner short-circuit; expired lease reclaimable by
   anyone incl. previous owner via `claim_existing_*` CAS).
4. Fixed: new P23a (`WorkAcquireDisposition` canon; `should_execute` only on driver
   reservations after successful takeover).
5. Fixed: new P19a (concurrent-insert `IntegrityError` absorbed by rollback +
   re-read on all three get-or-create/acquire paths).
6. Fixed: P43a restored (run stays `waiting_children`/`finalizing`, targets active);
   new P43b (`status=echo_mismatch` distinct non-terminal outcome, per FF03.1); new
   P43c (usage merged once per `vertex_job_name`, dedup set fork-shared).
7. Fixed: new P36c (pending cleared only after successful submit; never re-submits);
   P35 extended with `BatchEchoMismatchError` cross-ref to P43b.
8. Fixed: LC8 extended (thinkingBudget 1024/8192/24576), new LC8a
   (`UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT` = 6 cap), LC20 extended (step formula
   `min(ceiling, max(ceil(x*1.5), x+256))` + small-budget reachability note).
9. Fixed: new S12a + §7 anchor (UTC write / `'localtime'` window pairing).
10. Fixed: P64 extended (caller-provided `ownership_lost` event, abort at
    generation-attempt boundaries) and P24a (bulk release skipped for stuck tasks)
    — documents the FF03.5/FF03.6 **code-fix** outcomes chosen by the operator.

## FF02 — Timeout-inventory and bookkeeping refresh + skipped FS14 tail [LOW]

1. **§19 Korp live row wrong value and locations** (drifted after FS14 by the
   live-test overhaul). `AGENTS.md:880` says `30.0` at
   `tests/live/test_korp_client_live.py:29` and `tests/live/test_prefetch_pipeline_live.py:753`;
   actual: `60.0` at `test_korp_client_live.py:47,54`; the `30.0` fixture is at
   `test_prefetch_pipeline_live.py:524`. Update value + locations (split into two rows
   if values stay different).
2. **§19 stale locations, values still correct:** `LIVE_WAIT_FOR_CARD_TIMEOUT_SEC` now
   at `tests/live_support/prefetch_helpers.py:28`; `scripts/vertex_list_models.py`
   timeouts now at `:142`/`:156`. Also add the missing live-poll literal
   `await asyncio.sleep(0.5)` at `tests/live_support/prefetch_helpers.py:261`
   (the inventory claims completeness).
3. **§19 wrong parameter name:** `AGENTS.md:800` names the collector constructor
   parameter `batch_poll_interval_sec`, but the actual parameter is
   `poll_interval_sec` (`src/yki/llm/batch_collector.py:144`); only `GoogleLLMClient`
   uses `batch_poll_interval_sec` (`client.py:795`, row `:801` is correct). Rename the
   row.
4. **64 stale test nodeids in OBSERVABILITY_CONTRACT.md** after the move-only split
   `e054bc4`: the file `tests/integration/test_prefetch_batch_tracking_integration.py`
   still exists, but 64 referenced tests moved out of it (to
   `test_prefetch_batch_parallel_driver_integration.py`,
   `test_prefetch_recovery_*_integration.py`, etc.). Re-point each reference to the
   test's current file. Detection (run from repo root, re-run until clean):
   ```python
   import re, pathlib
   doc = pathlib.Path('OBSERVABILITY_CONTRACT.md').read_text()
   for f, t in sorted(set(re.findall(r'(tests/[\w/]+\.py)(?:::(\w+))?', doc))):
       p = pathlib.Path(f)
       if not p.exists(): print('missing file', f); continue
       if t and f'def {t}' not in p.read_text(): print('moved', f'{f}::{t}')
   ```
   (Other root docs are clean; the `test_foo.py` hit in AGENTS.md:254 is a
   placeholder example.)
5. **Skipped FS14 tail: the "may block" docstring.** Explicitly listed in FIX_PLAN
   FS14 ("docstring `_recover_inflight_runs_once` ('may block' — outdated, tail of
   withdrawn F-08-3)") but never executed: `src/yki/core/prefetch.py:2366-2367` still
   says "May block while polling Vertex for running jobs", plus the comment at
   `:2380`. Actual HEAD behavior: one `get_job_state` per job per tick
   (`_recover_single_batch_job`, `prefetch.py:2996+`), no poll-to-terminal. Reword to
   e.g. "one state check per job per tick; downloads results of succeeded jobs
   (bounded)".

Tests: none required (docs/comments only). `tests/unit/test_timeout_inventory_contract.py`
must stay green after the §19 edits.

**Fix marks (2026-07-07, working tree) — all 5 items done:**
1. Fixed: Korp row split — `60.0` @ `tests/live/test_korp_client_live.py:47,54`,
   `30.0` @ `tests/live/test_prefetch_pipeline_live.py:524`.
2. Fixed: `LIVE_WAIT_FOR_CARD_TIMEOUT_SEC` re-pointed to
   `tests/live_support/prefetch_helpers.py:28`; new `0.5` card-wait poll-interval
   row (`prefetch_helpers.py:261`); `vertex_list_models.py` rows → `:142`, `:156`.
3. Fixed: constructor row renamed to `poll_interval_sec`
   (`batch_collector.py:144`); `GoogleLLMClient` row location corrected to
   `client.py:800` with a note that it forwards as `poll_interval_sec`.
4. Fixed: 70 stale references re-pointed (the 64 detected + 6
   `TestPrefetchBufferService` class-method refs the plan's regex could not see);
   post-fix sweep over all 7 root docs: 0 stale nodeids. Additionally the §19
   "task cancellation gather 5.0 @ prefetch.py:2105" row was replaced with the new
   `CLOSE_CANCEL_WAIT_TIMEOUT_SEC` constant (see FF03.6) and FF03-drifted line refs
   refreshed (`PREFETCH_POLL_INTERVAL_SEC` :2326, `RECOVERY_READY_WAIT_TIMEOUT_SEC`
   :2302, `BATCH_DOWNLOAD_*` :159/:160/:164). Guard
   `tests/unit/test_timeout_inventory_contract.py` green after all edits.
5. Fixed (within the FF03 code session — same file): docstring and phase-2 comment
   of `_recover_inflight_runs_once` reworded to "one state check per job per tick;
   downloads results of succeeded jobs (bounded)".

## FF03 — Behavioral residuals [LOW, code + tests]

Each item needs its own regression test (hard rule (a)) and, where marked, a contract
line (hard rule (b), coordinated with FF01).

1. **`BatchEchoMismatchError` is retried as transient forever** (FS01/FS02
   interaction). The typed "echo format changed" error (deterministic, raised at
   `batch_collector.py:1192-1202`) is not special-cased in
   `_download_batch_results_with_retries` (`prefetch.py:4133-4160` — only
   `BatchOutputMissingError` bypasses retries), so every recovery tick re-downloads
   and re-parses the full output 3× with backoff, forever, logged as a generic
   transient failure. Fix: `except BatchEchoMismatchError: raise` in the retry
   helper; in the recovery/finalization handlers log it at ERROR with a
   distinguishable outcome status while keeping the job recoverable (no
   terminalization — paid results stay collectable after a code fix). Test: recovery
   tick over an echo-mismatched output → exactly one download attempt, distinct
   status, job still `succeeded`.
2. **`/reset` vs `get_db` microsecond TOCTOU remains** (residual of F-01-5/F-10-2).
   `DBManager.delete_user`/`close_user` (`manager.py:89-112`) do not take
   `_init_locks[user_id]`, while `get_db(create=False)` checks `db_path.exists()` and
   then connects under that lock — deletion interleaving between the check and the
   connect can recreate an empty file and cache the connection. Fix: wrap close+unlink
   in `async with self._init_locks[user_id]`. Test: concurrent `get_db(create=False)`
   + `delete_user` for one user → file stays deleted, no cached connection.
3. **Chunk boundary can emit an unclosed bot-authored tag** (residual of F-10-4).
   `_rewind_from_partial_html_token` (`conversation.py:368-379`) rewinds only from
   inside `<...>`/`&...;` tokens, not from between `<b>` and `</b>`; a boundary
   landing inside a short bold-label region leaves chunk 1 with an unclosed `<b>` →
   Telegram BadRequest. Low probability (label windows ~10 chars; LLM content itself
   is escaped) but the >4096 failure mode F-10-4 closed is not fully closed. Fix:
   track open tags while scanning and rewind to before the last unclosed opening tag
   (or close/reopen tags across chunks). Test: text engineered so the boundary falls
   between `<b>` and `</b>` → every chunk has balanced tags.
4. **Stage token-budget bump ignores the client's configured ceiling** (residual of
   F-05-1). `_register_stage_token_budget_bump` (`prefetch.py:5184-5198`) calls
   `expand_output_token_budget(baseline)` with the default ceiling
   (`DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING`), not the client's
   `_max_output_tokens_retry_ceiling` (`client.py:305`), so a custom client ceiling
   can be exceeded (or undershot) by the service-level bump; registry entries
   (`_stage_token_budget_bumps`) are popped only on stage success (`:6115`), never on
   terminal runs. Fix: expose the effective retry ceiling on the client protocol and
   pass it in; clear registry entries when a run reaches a terminal state. Test:
   client with custom ceiling → bump clamped to it.
5. **DECISION: expansion-lock ownership loss is detected but not acted on** (residual
   of F-01-2). When `heartbeat_expansion` returns False the heartbeat loop logs and
   stops (`shared_pool_repo.py:1067-1073`), but the running expansion body is neither
   cancelled nor flagged — after ≥10 min of failed heartbeats two processes can run
   the same pair expansion concurrently (bounded: ranked-pool PK conflicts catch
   duplicates; strictly better than pre-fix). Either surface loss to the body (e.g.
   an `asyncio.Event` checked at batch boundaries) with a test, or explicitly accept
   and document the residual in P64 (then FF01.10 carries it).
6. **DECISION: shutdown bulk-release can release leases of stuck tasks** (residual of
   F-08-4). `close()` waits at most 5 s for background-task cancellation
   (`prefetch.py:2104-2112`) and then bulk-releases by prefix (`:2122`); a task stuck
   >5 s in its cancellation path still holds work while its run/job lease is
   released, letting a restarted process acquire the same run mid-flight (narrow
   dying-process window, mitigated by work-item CAS). Either skip bulk release for
   leases of tasks that failed to cancel in time (with a test), or accept and
   document the window in P24 (then FF01.2 carries it).

**Fix marks (2026-07-07, working tree) — all 6 items done as code fixes (operator
chose the code-fix option for the two DECISION items); every behavioral change was
verified to fail without its fix via targeted stash runs:**
1. Fixed: `BatchEchoMismatchError` re-raised immediately by
   `_download_batch_results_with_retries`; recovery and finalization handlers catch
   it before the generic branch → ERROR log + distinct `status=echo_mismatch`, job
   stays `succeeded`/recoverable, never terminalized. Test:
   `test_prefetch_recovery_download_integration.py::test_recovery_echo_mismatch_downloads_once_and_keeps_job_recoverable`.
2. Fixed: `DBManager.delete_user` wraps close+unlink in
   `async with self._init_locks[user_id]` (`close_user` stays lock-free — no
   deadlock). Test:
   `test_db_manager_cleanup.py::TestDBManagerCleanup::test_delete_user_racing_get_db_keeps_file_deleted`.
3. Fixed: new `_rewind_from_unclosed_html_tag` (generic tag-stack scan) applied in
   `_telegram_text_boundary` after the partial-token rewind; existing chunking
   behavior preserved. Tests: `test_telegram_chunking.py::TestSendTextChunking::{test_boundary_inside_bold_region_keeps_tags_balanced,
   test_separator_boundary_inside_bold_region_keeps_tags_balanced, test_all_chunks_stay_within_limit_with_tags}`.
4. Fixed: public `max_output_tokens_retry_ceiling` property on both LLM clients;
   `_register_stage_token_budget_bump` passes `ceiling=` via duck-typing with
   default fallback; new `_clear_stage_token_budget_bumps(run_id)` wired into all
   five terminal funnels (deviation: no single terminal choke point exists —
   `_finish_observability_run`, `_update_run_from_target_result` completed+failed,
   `_complete_batch_job_after_finalization`, `_fail_batch_recovery`,
   `_fail_finalization_resume`). Tests:
   `test_batch_job_tracking.py::{test_stage_token_budget_bump_clamps_to_client_retry_ceiling,
   test_terminal_run_clears_its_stage_token_budget_bumps}`.
5. Fixed (code-fix option): `expansion_lock` accepts a caller-provided
   `ownership_lost: asyncio.Event`, set by the heartbeat loop on renewal failure
   (deviation: kwarg instead of a yielded handle — preserves the test-locked bool
   yield and release semantics); `_expand_ranked_pool_batch` checks it at each
   generation-attempt boundary and aborts cleanly ("expansion lock ownership
   lost"). Tests: `test_db_shared_pool.py::TestExpansionLockContextManager::{test_cm_signals_ownership_loss_to_body,
   test_cm_does_not_signal_loss_while_ownership_held}`,
   `test_prefetch_topic_seeds_integration.py::test_topic_seed_expansion_aborts_at_batch_boundary_on_ownership_loss`.
6. Fixed (code-fix option): `close()` uses `asyncio.wait` with the new named
   `CLOSE_CANCEL_WAIT_TIMEOUT_SEC` (5.0, added to §19); when tasks remain
   unfinished, run/job bulk release is SKIPPED (warning names stuck tasks; leases
   expire by TTL); normal path unchanged. Deviation (required for correctness):
   the old `wait_for`+`gather` structure could not expose stuck tasks (it either
   re-cancels children to completion or deadlocks). Tests:
   `test_prefetch_lease_lifecycle_integration.py::test_close_keeps_leases_of_tasks_stuck_in_cancellation`
   + extended control `::test_close_releases_run_and_job_leases_for_immediate_restart_pickup`.

## FF04 — Test hardening [LOW, tests only]

1. **FS01 third download path unlocked.** No test covers download failure during
   finalization resume (`_resume_finalizing_top_up_round`, `prefetch.py:3608-3670`).
   Add: transient collector failure → run stays `finalizing`, nothing failed, next
   tick completes; `BatchOutputMissingError` → terminal only at the
   `BATCH_DOWNLOAD_MISSING_OUTPUT_FAIL_AFTER` threshold on this path.
2. **Two of the five F-09-2 re-raise points untested.** The defer-contract tests all
   raise at the FIRST checkpoint call, so the validation-side points — forms
   validation (`prefetch.py:10952`) and topic-seeds validation (`:9579`) — are
   correct by inspection only. Add two `tests/integration/test_prefetch_lemma_defer_contract.py`
   cases where the checkpoint fake succeeds for generation and raises
   `PrefetchWorkRetryLater` on the validation call.
3. **Planned shared invariant test never landed** (FIX_PLAN FS03→FS04: "no pair
   remains blocked when children are terminal and the service is live"). Coverage
   exists only as the pair-re-acquire assertion in
   `test_recovery_reclaims_same_owner_expired_child_and_completes_run`
   (target-child only). Add a generalized invariant test covering both child kinds
   (target_work and lemma_work), or record the narrowed coverage as an accepted
   deviation in FIX_PLAN/FS14 notes.
4. **Sequential executor's duplicated save-outcome mapping untested** (FS09). The
   typed-save mapping tests exercise only `_PreparedBatchTargetExecutor`
   (`prefetch.py:1824-1876`); the sequential copy (`prefetch.py:836-856`) has no
   direct test of its `deduped_by_phrase`/`deduped_by_lemma_form`/own-output
   branches. Parametrize the three mapping tests over both executors — or better,
   extract the mapping into one shared helper used by both executors and test that
   (removes the duplication FS09 left behind).
5. **Optional (plan-sketch parity, FS09/F-06-1):** batch-round test with two targets
   of different lemmas generating identical phrases → exactly one `saved` + one
   `duplicate`, loser's slot stays open. (The landed pre-seeded-card test locks the
   same save-time invariant; this adds the literal in-round TOCTOU scenario.)
6. **Shared-batch reasoning-effort plumbing unlocked** (FS11/F-03-1). No test asserts
   `reasoning_effort` on the `BatchRequest`s built by the shared multi-request
   prefetch path (`prefetch.py:8580`); a regression there silently reverts to `low`.
   Assert the field on captured BatchRequests in an existing shared-batch prefetch
   integration test.
7. **Seed-expansion observability failure-injection missing** (FS08 plan sketch listed
   quality gate ✓, nondeterminism ✓, seed expansion ✗ — currently covered only
   transitively via the best-effort helpers). Add one integration case: monkeypatch
   `create_flow_event` to raise during `_expand_ranked_pool_batch_body` → pool still
   expands.
8. **Dead-code guard hygiene** (FS13). `tests/unit/test_dead_code_guards.py` uses
   cwd-relative paths (silent false-pass if pytest runs from another cwd) and defines
   unused `SRC_ROOT` (line 8). Anchor paths to `Path(__file__).resolve().parents[2]`
   and drop `SRC_ROOT` (the FS14 guard `test_timeout_inventory_contract.py` already
   does this correctly).

**Fix marks (2026-07-07, working tree) — all 8 items done (tests only; item 4 via
the parametrization option, no src refactor):**
1. Fixed: `test_prefetch_batch_finalizing_integration.py::{test_finalization_resume_transient_download_failure_keeps_run_finalizing,
   test_finalization_resume_missing_output_terminalizes_only_at_threshold}`.
2. Fixed: `test_prefetch_lemma_defer_contract.py::{test_lemma_forms_validation_propagates_retry_later_and_writes_no_plan,
   test_topic_seeds_validation_propagates_retry_later_and_keeps_run_active}`.
3. Fixed: `test_prefetch_recovery_target_work_integration.py::test_recovery_reclaims_same_owner_expired_lemma_work_child_and_unblocks_pair`
   (lemma_work-child analogue; reverted reclaim → child stays active, both
   assertions fail).
4. Fixed: the three typed-save mapping tests in `test_prefetch_quality_events.py`
   parametrized over `[batch, sequential]` (6 nodeids) via a new
   `_sequential_executor_with_unit` helper — the sequential mapping copy is now
   directly covered.
5. Fixed: `test_prefetch_quality_events.py::test_in_round_phrase_dedup_saves_one_and_keeps_loser_slot_open`
   — exactly one `saved` + one `duplicate`, loser slot open (implementation note:
   the shared phrase must contain both target forms to pass the structural quality
   gate).
6. Fixed: `test_prefetch_shared_batch_integration.py::TestPrefetchBufferService::test_batch_top_up_requests_carry_configured_reasoning_effort`
   (capturing collector; `effort="high"` asserted on every captured BatchRequest).
7. Fixed: `test_prefetch_observability_guard.py::test_flow_event_write_failure_does_not_abort_seed_expansion`
   (injected event-write failures asserted > 0; pool still expands).
8. Fixed: guards anchored to `REPO_ROOT = Path(__file__).resolve().parents[2]`,
   `SRC_ROOT` dropped; verified green from a foreign cwd.

---

## Verification summary per session (for the record)

| Session | Commit | Verdict at HEAD | Follow-ups |
|---------|--------|-----------------|-----------|
| FS01 | 8953ceb | OK — all 3 download paths non-terminalizing, retries bounded, usage dedup in place | FF01.6, FF02, FF03.1, FF04.1 |
| FS02 | 3dd1e67 | OK — fingerprint-only stitching on all reconstruction paths, loud degradation | FF01.7, FF03.1 |
| FS03 | 50f613b | OK — same-owner reclaim via CAS, active child → waiting_children | FF01.3, FF04.3 |
| FS04 | 602e0fd | OK — typed outcomes end-to-end, all 5 swallow points re-raise, C26 parity | FF03.4, FF04.2 |
| FS05 | babe333 | OK — exception-safe owner-fenced heartbeat-renewed expansion lock; get_db init lock | FF03.5 |
| FS06 | 1d4c8fd | OK — unified lease heartbeat, proc-prefixed owners, shutdown bulk release, pair-deactivated closure | FF01.2, FF03.6 |
| FS07 | 33076ff | OK — idempotent terminal ops, all CAS checked, disposition canon, central finished_at | FF01.1, FF01.4, FF01.5 |
| FS08 | 37aee2a | OK — best-effort at emitter, strict low-level kind check kept, CancelledError safe | FF04.7 |
| FS09 | 6acb432 | OK — typed save outcomes mapped in both executors, rowcount checks | FF04.4, FF04.5 |
| FS10 | 9923157 | OK — reset cancels waiter + TTS decision, LLM-failure fallback, SRS penalty, escape+chunking, /stop_lesson routing | FF03.2, FF03.3 |
| FS11 | 540d39b | OK — reasoning effort end-to-end, proportional expansion, per-attempt token, collector accounting, 6-job cap | FF01.8, FF04.6 |
| FS12 | 096c6bf | OK — reader locks, UTC created_at, per-user DB versioning, payload copy | FF01.9 |
| FS13 | 3d5c6e4 | OK — all five dead-code targets gone at HEAD, guards in place, FS10-consistent | FF04.8 |
| FS14 | 7792633 | PARTIAL — inventory + guard test correct at commit time; one listed tail (may-block docstring) skipped | FF02.5 |

## Progress tracker

| Session | Topic | Severity | Status | Date | Commit |
|---------|-------|----------|--------|------|--------|
| FF01 | Contract restoration (c08e6b1 regressions) | MEDIUM | implemented | 2026-07-07 | pending |
| FF02 | §19 / nodeid refresh + skipped FS14 tail | LOW | implemented | 2026-07-07 | pending |
| FF03 | Behavioral residuals (6 items, 2 decisions) | LOW | implemented | 2026-07-07 | pending |
| FF04 | Test hardening (8 items) | LOW | implemented | 2026-07-07 | pending |

`Status=implemented` means: all session items are applied to the working tree with
their tests (see per-session "Fix marks" above) and the full offline suite is green
on the combined result — `make lint` clean, `make test-unit` **777 passed**
(baseline 769), `make test-integration` **443 passed** (baseline 429); tests/live
never run. The two FF03 DECISION items were resolved as code fixes per operator
instruction ("fix all problems"). `Status=done` + `Commit` are filled only after
explicit operator approval, a successful signed commit, and signature verification —
same rules as `FIX_PLAN.md` sections 1 and 6 (no signing bypasses; tracker hash
never in the commit it records).

## Operator prompt (for each session)

> Read `plans/review-01/FOLLOWUP_FIX_PLAN.md` and run the next follow-up session with
> status `todo` (recommended order FF03 → FF01 → FF04 → FF02) following the
> methodology of `FIX_PLAN.md` section 1. For FF03 items 5 and 6, present both
> options to the operator and get an explicit decision before implementing. Before
> finalization, show the operator the summary, check results, and proposed commit
> message; commit and tracker updates only after explicit operator approval, signed
> commits only.
