# Audit S06: Sequential path - quality gate, duplicates, regeneration - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-11. Scope status: complete (`unit_quality.py` by tests, see "Not covered").
Zones: `src/yki/core/prefetch.py`: `_SequentialTargetExecutor.execute_finalize` +
`_run_llm_validation` (699-906), `_DeletedCardRegenerationTargetExecutor` (906-1064),
`_run_stage_recoverable_attempt`/`_finish_stage_run_from_result`/
`_update_run_from_target_result` (5688-5946), regen flow (6742-6906),
quality gate `_generate_validated_unit_for_target` (7438-7833),
selection/`_commit_generated_form` (9182-9397).
Baseline: 85/85 (unit_quality + buffer integration) pass.

## Summary for later sessions

- Sequential path is correct overall: quality gate is finite, attempt_no values are
  unique (offset + retry_index), `PrefetchWorkRetryLater` propagates, C22 clause about
  restoring stage_call_id of crashed validator is implemented.
- **S01 handoffs closed**: (a) F-01-8(b) - regeneration updates content while
  `is_deleted=1` (partial unique indexes not touched), restore is a separate step, its
  IntegrityError is caught -> `save_failed`, card remains deleted - consistent and
  restartable; (b) mapping of `save_shared_card` race exists, but IntegrityError is
  marked as `save_failed`, not `duplicate` (F-06-2).
- **S02/F-02-3 handoff (tail) closed**: repeated finalize of a row with an already saved
  card is data-idempotent (duplicate card is not created), but terminal status becomes
  `duplicate` without `saved_shared_card_id` link (F-06-3).
- **F-02-1 chain (S02, HIGH) confirmed and strengthened**: skip branch in
  `_run_stage_recoverable_attempt` (`:5793-5818`) moves the run to `waiting_children` on
  its own non-reclaimable child -> pair is blocked by cross-kind duplicate guard until
  restart. This is pair-level consequence of F-02-1 on runtime path.
- For S07: phrase duplicates between DIFFERENT lemmas (F-06-1) in batch path appear to
  be caught by `_collect_phrase_conflict_issues` - check (S07 outcome: confirmed, gate is
  wired in all paths; F-06-1 narrowed to TOCTOU window "check->save"); accepted-link sink
  semantics are the same.

## Findings

### F-06-1: Phrase duplicate between different lemmas in "check->save" window silently marks target `saved` with foreign card_id [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:720-740` (executor finalization rechecks duplicate
  only by lemma+form), `src/yki/db/shared_pool_repo.py:213-220` (insert path
  `save_shared_card` dedupes also by phrase_fi WITHOUT considering lemma and returns id
  of foreign card), `prefetch.py:777-791` (return is interpreted as successful save).
- What happens: normal path almost closes this window - quality gate of all three
  executors checks phrase conflict BEFORE finalization (`_collect_phrase_conflict_issues`:
  sequential `:556`, prepared `:1277/:1501`, batch `:7368` - verified by S07), so a unit
  whose phrase exactly matches an existing active card for another lemma is normally
  rejected during evaluation. Remaining TOCTOU window "check->save": (a) in-process - in
  batch top-up, all evaluations in the round run in parallel before finalizations, and
  two targets of DIFFERENT lemmas with the same generated phrase both pass the gate;
  finalization of the second returns `saved_shared_card_id` of foreign card;
  (b) interprocess window. In both cases target terminalizes as `saved`,
  `_commit_generated_form` marks slot covered - but no card exists for its lemma: slot
  is permanently counted generated without content.
- Impact: rare holes in form coverage; broken target->card link in durable data.
- Fix plan: in insert path `save_shared_card`, distinguish outcomes - return
  `deduped_by_phrase` marker (or raise typed conflict); executor maps it to
  `is_duplicate=True` WITHOUT `_commit_generated_form` for its lemma. Test: two lemmas,
  same phrase -> second target duplicate, slot not closed.
- Fixed: 6acb432 (FS09)

### F-06-2: Insert race in `save_shared_card` terminalizes as `save_failed`, not `duplicate` [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:761-775` - `except Exception` around
  `save_shared_card` without distinguishing `sqlite3.IntegrityError` (partial unique
  index for active cards); same in regen-restore (`:1026-1039`).
- What happens: check-then-insert race (see F-01-8) gives IntegrityError ->
  `error="save failed: ..."` -> terminal `save_failed` and `failed` run, though
  semantically this is duplicate (card exists). In-process intertask reachability was not
  shown: operations for one pair and batch finalization are serialized; practical trigger
  is a second process or future path bypassing per-pair serialization. Observability
  (`save_failed` events, D7 queries) misstates cause; run marked failed instead of
  completed.
- Fix plan: catch IntegrityError separately -> reread card by lemma+form/phrase ->
  return `is_duplicate=True`. Test: concurrent insert of same lemma+form -> duplicate,
  not save_failed.
- Fixed: 6acb432 (FS09)

### F-06-3: Repeated finalize of already saved target loses `saved_shared_card_id` link [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:720-740` - when re-driving `finalizing` row (after
  lost CAS from F-02-3 or restart), duplicate check finds the card created by the same
  target and returns `is_duplicate=True` -> terminal `duplicate` without
  `saved_shared_card_id`.
- What happens: data is not duplicated (good), but section 5 contract
  ("saved_shared_card_id links to the shared card created from this target for
  idempotent finalization") is not satisfied in this outcome: link is absent, status is
  misleading.
- Fix plan: during duplicate check, compare `existing` with this target's previous
  output (phrase/form from `target.generated_phrase_fi`/`generated_target_form`): match
  -> return `saved_shared_card_id=existing.id` (idempotent saved). Test:
  drive->crash-after-save->re-drive -> `saved` with link.
- Fixed: 6acb432 (FS09)

### F-06-4: Confirmation of pair-level consequence of F-02-1 - `waiting_children` on non-reclaimable child blocks pair until restart [informational; strengthens F-02-1 (HIGH)] [confidence: high]
- Where: `src/yki/core/prefetch.py:5793-5818`: `should_execute=False` (including
  disposition `already_owned_active`, into which the same-owner-expired case F-02-1
  degenerates) -> run `waiting_children` -> `STAGE_RUN_WAITING_ON_CHILDREN`; run closure
  depends on recovery driving the child to completion (`_recover_run_dependent_target_children`,
  S08), which uses the same `_work_lease_owner` and hits the same `_claim_if_needed`
  dead-end.
- Action: no new finding opened; recorded as runtime confirmation of F-02-1 impact - add
  integration test with its fix: "same-owner-expired child -> run completes, pair is not
  blocked".
- Fixed: 50f613b (FS03) - test added
  (`test_recovery_reclaims_same_owner_expired_child_and_completes_run`).

## Checked - no issues found

- **Deleted-card regeneration** (S01 F-01-8(b) closed): two-phase scheme -
  UPDATE content with `is_deleted=1` (outside partial unique indexes) -> separate
  `restore_shared_card` with handled IntegrityError; failure between phases leaves card
  deleted with new content - next pass regenerates again. Pre-checks: empty lemma/form/
  focus, unknown topic, already existing active replacement (skip with warning),
  idempotent outcome for already restored card.
- **Quality gate**: loop strictly bounded by `PREFETCH_GENERATION_RETRIES`;
  `durable_attempt_no = offset + retry_index` - UNIQUE-safe numbering (S05 handoff
  closed); regeneration prompt built from previous issues; reject/accept/exhausted
  events contain correct stage_call links, including recovered stage_call_id of crashed
  validator (C22 clause OK).
- **`_run_llm_validation` / validation in quality gate**: `PrefetchWorkRetryLater`
  propagates (deferred resume is not converted into reject); other errors ->
  `validator unavailable` reject -> retry -> finite outcome.
- **Duplicate pre-check** before reservation + `_advance_target_work_to_duplicate`
  (under suppress) + run completion `completed` - correct fast path.
- **Blocked-by-pending-regen**: lemma+form awaiting regeneration is not generated again
  (no race with regen cycle for one form); run marked failed and recreated next tick.
- **Selection**: `_select_ranked_target` - one pass over pool with wrap-around;
  fallback by seed lemmas bounded by len(seed_lemmas); `FORM_FOCUS_REFRESH` -> monotonic
  `next_rank` advancement (MAX guard in repo); no infinite loops.
- **`_commit_generated_form`**: advances rank only when whole plan is covered; all callers
  pass defaultdict for virtual sets (KeyError impossible).
- **C35**: `_build_stage_run_context` explicitly does NOT serialize virtual sets -
  recovery builds them from durable reservations.
- **`_update_run_from_target_result`** under suppress - failed run-status write does not
  drop result; recovery will catch up.
- 85/85 baseline tests pass.

## Passed to other sessions

- **S07**: check whether `_collect_phrase_conflict_issues` (8628) catches cross-lemma
  phrase duplicates BEFORE finalization in batch path (if yes, F-06-1 is relevant only
  to sequential/regen); confirm batch-finalize idempotency analogous to F-06-3.
- **S08**: F-06-4 - `_recover_run_dependent_target_children` (6089) and
  `_recover_run_without_target_work` - drive/claim parameters (ownership), fate of
  `waiting_children` run with non-reclaimable child; routing of `PrefetchWorkRetryLater`
  from stage-resume.
- **S09**: `_ensure_lemma_form_plan` (9397) - consumption of non-terminal
  `LemmaWorkResult` (F-02-1 trigger); reaction of `_build_target_from_lemma` to empty
  plan (lemma skip is correct, but verify lemma does not get stuck selected).

## Not covered

- `unit_quality.py` read diagonally - it is pure structural checks with its own complete
  unit-test set (85 green); deep verification of text-normalization rules deferred
  (low risk for audit goals).
- Quality-summary helpers (10816-10942) - formatters, zero risk.
