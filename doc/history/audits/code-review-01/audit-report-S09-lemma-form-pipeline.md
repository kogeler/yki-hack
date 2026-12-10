# Audit S09: Lemma/form pipeline - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-11 (two sessions: initial + finishing). Scope status: **complete**.
Zones (from `8ab4aec`):
- `src/yki/core/prefetch.py`: lemma executors and target_work helpers
  `execute_resolve_type` / `execute_validate_or_generate` / `_lemma_execute_*`,
  `_store_target_work_generated_payload`, `_fail_active_target_work_rows`,
  `_advance_target_work_to_duplicate`, `_complete_lemma_work_ready` (4093-4408)
  line by line;
- full form pipeline: `_ensure_lemma_form_plan` / `_build_resolved_form_plan_from_ready` /
  `_run_lemma_form_pipeline` (9397-10080) line by line, `_resolve_lemma_type`
  (10081-10269), `_validate_lemma_forms` (10271-10376),
  `_coerce_runtime_form_plan` / `_normalize_structured_lemma_form_output` /
  `_build_fallback_form_plan` / `_store_runtime_form_plan` (10402-10692);
- topic seeds / ranked pool: `_ensure_ranked_pool_capacity`,
  `_expand_ranked_pool_batch(_body)`, `_normalize_topic_seed_lemmas`,
  `_enrich_topic_seed_candidates` (8651-9182);
- `core/lemma_type_resolution.py` (whole file), `core/form_selection.py` (whole file),
  `core/lemma_form_catalog.py` (whole file);
- drivers `prefetch_work.py` were covered in S02; here `drive()`/`_drive_loop` of
  `LemmaWorkDriver` were reread as the executor interface contract.

## Summary for later sessions

- **Main new finding (F-09-2, MEDIUM)**: lemma/seed pipeline breaks the defer contract of
  checkpoint layer. `PrefetchWorkRetryLater` ("Vertex job may still be alive",
  prefetch.py:5158) and re-raise "SUCCEEDED-but-unparseable" (5172) are swallowed by
  broad `except Exception` in `_resolve_lemma_type`/form generation/validation and in
  seed body -> instead of deferred retry, pipeline terminally promotes heuristic type /
  fallback plan or fails lemma_work; results of a live batch are never consumed. Driver
  `except PrefetchWorkRetryLater` (prefetch_work.py:629) is unreachable for runtime
  executor. Target path respects the contract (contrast:
  test_prefetch_target_driver_boundaries).
- **Key fact for all sessions**: `_resolve_transport_label` (prefetch.py:4525) maps
  `STAGE_TRANSPORT_LIVE` ("live") to **batch** on Google provider - all lemma stages in
  production go through Vertex batches, so resume scenarios are real for them.
- Confirmations from the first part of the session remain valid: non-ready
  `LemmaWorkResult` -> empty plan -> lemma skipped (F-02-1 consequence localized);
  terminally failed lemma_work self-recovers with a new queued row; type-resolution
  voting terminates (attempt ceiling, deterministic tie-break); C21 confirmed line by
  line - `source="llm"` is written only in successful LLM-validation branches
  (9697, 9863), all other outcomes use `source="fallback"`.
- `lemma_work.form_plan_json` is written in two different formats (driver path -
  `{"items":[...],"meta":{...}}` through 4219; best-effort path - bare list through
  4387), but **nobody parses it** - runtime plan is always reread from shared_pool;
  signatures are computed the same way. Cosmetic, not a bug.
- Form-plan invalidation relies on two mechanisms: manual `catalog_id` bump in YAML
  (lemma_work key) and slot mapping in `_coerce_runtime_form_plan` (bad/removed slot ->
  plan rejected). Changing morph content of a slot without changing id and without
  bumping catalog_id does NOT invalidate the plan - catalog editing discipline required.
- Quality-event write points in lemma pipeline (record_quality_reject/accepted/exhausted,
  9650/9898/9942/10007, seeds 8951/8996/9044) are bare await without suppress:
  additional instances of already open F-05-2 (not opened as a new finding).

## Findings

### F-09-1: Non-driver branch of `_run_lemma_form_pipeline` - live code without lease/claim, waiting for a future caller [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:9510-9557` (`_driver_managed=False`: raw
  `get_or_create_active_lemma_work` without claim, `lw_created` ignored, then inline
  pipeline without lease and without CAS transitions of lemma_work).
- What happens: the only runtime caller (`:4201`) passes `_driver_managed=True`; False
  branch is reachable only from tests/future code - dead-code/future-misuse risk, not
  current runtime defect. If called concurrently with driver for same lemma, two
  pipelines perform LLM stages in parallel and overwrite each other's plan
  (`replace_lemma_form_plan` last-writer-wins), while active lemma_work row is untouched
  by this branch (it writes plan around the state machine).
- Fix plan: either delete the branch and require driver always (simple:
  `assert _driver_managed`), or in False branch delegate to `LemmaWorkDriver.ensure_ready`
  (like `_ensure_lemma_form_plan`). Guard test like `test_prefetch_architecture_guards`:
  no direct calls with `_driver_managed=False` in src/.
- Fixed: 3d5c6e4 (FS13)

### F-09-2: Defer signals from checkpoint layer are swallowed by lemma/seed pipeline - fallback plan/heuristic type are promoted terminally while Vertex job is alive [MEDIUM] [confidence: high]
- Where (swallowing points, all are `except Exception` around `_execute_stage_checkpoint`):
  - `src/yki/core/prefetch.py:10183` - vote loop `_resolve_lemma_type`;
  - `src/yki/core/prefetch.py:9810` - form generation in `_run_lemma_form_pipeline`;
  - `src/yki/core/prefetch.py:10348` - `_validate_lemma_forms`;
  - `src/yki/core/prefetch.py:8845, 8917` - topic seeds in `_expand_ranked_pool_batch_body`;
  - safety adapters `:4167`, `:4236` (`_lemma_execute_*`) - catch everything that might
    leak through. Chain: `_execute_stage_checkpoint:5158` raises
    `PrefetchWorkRetryLater` (subclass of `RuntimeError`!), `:5172` re-raises
    "SUCCEEDED-but-unparseable".
- What happens: AGENTS.md:825 requires resume failure with live job to "propagate
  without fallthrough"; contract locked by `test_batch_job_tracking.py:196` (checkpoint
  must raise RetryLater), and driver has a special defer handler
  (prefetch_work.py:629-636 - work is NOT failed). But in lemma pipeline, signal falls
  into broad except:
  (a) type resolution -> on last attempt `break` -> `heuristic_lemma_type`
  (rough heuristic: common a-vowel ending -> verb_full) is cached (10268) and persisted
  in form plan meta; then short-circuit 10094-10098 makes type permanent;
  (b) form generation -> `generation_failed=True` -> promotion of fallback plan
  (10044-10078) and lemma_work READY - or, if no fallback, branch 10021 with F-09-3;
  (c) validation -> `validation_succeeded=False` -> extra generation attempts ->
  fallback on exhaustion; (d) seeds -> `break` -> expansion declared failed. In all cases
  live Vertex job is later reconciled by recovery, but its result is never consumed
  (lemma_work already terminal ready/failed, plan written).
- What should happen: defer means lemma_work remains active, retry on next recovery pass,
  as in target path (executors propagate RetryLater, `TargetWorkDriver` defers -
  `test_prefetch_target_driver_boundaries.py:65`).
- Reproduction scenario: Google provider (default; `STAGE_TRANSPORT_LIVE` -> batch via
  `_resolve_transport_label:4525-4539`); process restart while lemma-stage batch is live;
  on resume - transient API/GCS error while job still live.
- Impact: permanent quality degradation for the pair (1-form plan
  `source="fallback"` / heuristic type - until catalog_id changes), paid batch result is
  discarded. C22 is not formally violated (duplicates are created only with new
  attempt_no, which is allowed), but "propagates without fallthrough" is violated.
- Test cross-check: "generic API validation failure -> fallback" is intentionally locked
  (`test_lemma_form_validation_failure_does_not_promote_unvalidated_generated_plan`,
  test_prefetch_quality_events.py:762) - this finding concerns ONLY defer signals, for
  which no locking test exists.
- Fix plan: at all five points add `except PrefetchWorkRetryLater: raise` before
  `except Exception` (and decide fate of re-raise 5172 - probably also propagate); in
  `_lemma_execute_*` (4167/4236), propagate RetryLater past conversion to error result
  (driver already supports it, prefetch_work.py:629); for seeds, propagate from
  `_expand_ranked_pool_batch_body` (caller `_ensure_ranked_pool_capacity` releases
  expansion lock in finally). Tests: lemma analogue of driver-boundaries (executor raises
  RetryLater -> lemma_work remains active, plan not written, type not cached).
- Fixed: 602e0fd (FS04) - `except PrefetchWorkRetryLater: raise` at all five points +
  both `_lemma_execute_*` adapters; re-raise `:5172` typed and mapped (terminalization /
  defer by outcome class); tests: `test_prefetch_lemma_defer_contract.py` (adapters,
  seeds) + driver-defer tests in `test_prefetch_lemma_work_integration.py`.

### F-09-3: `lw_row.id` with `lw_row=None` - AttributeError in "generation failed, no fallback available" branch of driver-managed flow [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:10029-10032` (`_run_lemma_form_pipeline`).
- What happens: in runtime driver-managed flow `lw_row` is always `None` (9510-9511),
  and branch `generation_failed and not current_plan.items and not unique_raw` (neither
  old plan nor generated forms) raises `AttributeError: 'NoneType' object has no
  attribute 'id'`. Exception is caught by adapter (4236) -> driver fails lemma_work, but
  with garbage `error_text="'NoneType' object has no attribute 'id'"` instead of
  "generation failed, no fallback available"; intended `return` of empty plan does not
  happen. All neighboring calls carefully use `lw_row.id if lw_row is not None else None`
  / no-op on None (`_complete_lemma_work_ready:4377`) - this one point was missed.
- What should happen: terminal fail lemma_work with meaningful error_text (operator
  diagnostics) without exception.
- Impact: diagnostics/logs only - terminal outcome (failed) is the same. Triggers with
  F-09-2 (generation defer without fallback) and on any generation exhaustion for lemma
  without existing plan.
- Fix plan: wrap in `if lw_row is not None:` (driver-managed fails driver by error
  result) and return error through `LemmaFormPlanResult` - or pass `lemma_work_id` and
  fail by id. Unit test: driver-managed pipeline with failed generation and empty
  current_plan -> lemma_work failed with exact error_text.
- Fixed: 602e0fd (FS04) - driver-managed branch raises exact error "generation failed,
  no fallback available"; adapter converts it into error result; test
  `test_lemma_plan_adapter_returns_precise_error_when_no_fallback`.

### F-09-4: `resolve_lemma_type_with_retries` - test-only duplicate of runtime resolution, violates C23 lineage if reused later [LOW] [confidence: high]
- Where: `src/yki/core/lemma_type_resolution.py:218-431`; runtime imports only helpers
  from the module (prefetch.py:31-38), full resolver is called only by tests/unit and
  tests/live - no current C23 violation.
- What happens: parallel implementation of voting loop without durable checkpoints: all
  votes are attributed to one caller-supplied `stage_call_id` (instead of separate stage
  attempt per vote - runtime wiring would violate C23); trace binding is through
  `LLMTraceSink.last_trace_id()` (343): no race here (`_LAST_TRACE_ID` is `ContextVar`,
  isolated between asyncio tasks, `trace_sink.py:27`), but binding is conventional and
  would remain implicit if reused; plus its own module-level cache `_RESOLUTION_CACHE`,
  unrelated to runtime `_resolved_lemma_type_cache`. No harm today; if a new caller wires
  it into runtime, C23 breaks silently.
- Fix plan: include in dead-code cleanup package with F-09-1 (and F-04-6, F-07-3):
  either reduce runtime `_resolve_lemma_type` to use this module (preferred - single
  implementation), or mark function test-only/move to test helper.
- Fixed: 3d5c6e4 (FS13)

## Checked - no issues found

- **Executors zone 4093-4408 in full**: `update_run_target` does NOT increment
  `state_version` (service_repo.py:729-781) -> writing payload before CAS transition in
  `_advance_target_work_to_duplicate` does not invalidate version; transition itself is
  correct (ordered path reserved->...->duplicate, legacy V4 rows - quiet no-op on status
  mismatch, terminals - early exit, CAS loss - best-effort exit, recovery completes);
  `_fail_active_target_work_rows` - active statuses only, under suppress;
  `_complete_lemma_work_ready` - no-op on None, terminality check before and after
  refresh, best-effort.
- **CancelledError invariant (section 16)** in all new zones: everywhere
  `except Exception` (not BaseException) - cancellation propagates, domain state not
  written.
- **Termination of all pipeline loops**: form generation <= LEMMA_FORMS_GENERATION_RETRIES(3),
  votes <= max(2, LEMMA_TYPE_RESOLUTION_ATTEMPTS)(3), seeds <= TOPIC_SEEDS_GENERATION_RETRIES;
  breaks lead to fallback/exhausted events, not hangs.
- **Fallback cascade 10044-10056**: validated_plan -> current_plan -> synthetic one-form
  plan; promotion of previously rejected current_plan as fallback is intentional "best
  available" (C21 satisfied through source="fallback").
- **`_coerce_runtime_form_plan`**: broken/unknown/duplicate slot_id -> reject entire
  stored plan (invalidation on catalog change); duplicate form -> auto-omit slot with
  recovery if later unique form appears; `omitted_slot_ids` consistent (union auto-omit +
  previous omitted, minus used).
- **`_normalize_structured_lemma_form_output`**: salvage remapping of invalid slots by
  catalog order, clamp to min(MAX_FORM_PLAN_ITEMS, desired_count), exit when slots
  exhausted - terminates; remapping quality is covered by downstream LLM validation.
- **`_validate_lemma_forms`**: empty candidate without omitted -> short success without
  LLM; checkpoint failure -> `validation_succeeded=False` (behavior locked by C21 test).
- **Entire `form_selection.py`**: strict None semantics, `next_required_form_focus`
  terminates (all slots completed -> `FORM_FOCUS_REFRESH`), ValueError on empty slot_id
  unreachable for plans that passed coerce; mixed str/FormPlanItem plans handled strictly.
- **Entire `lemma_form_catalog.py`**: fail-fast load validation (each level must contain
  ALL types - `get_level_type_block` total for valid types; unique/nonempty slot id;
  register registry); `filter_for_mode` with fallback to original block when emptied
  (section 16 OK); `signature()` excludes register - safe because signature is taken
  from already filtered block.
- **`lemma_type_resolution.py` helpers**: lockstep consistency of
  attempted_types/trace_ids/stage_call_ids (append only for valid votes);
  deterministic tie-break (Counter + catalog order + lexicography);
  `chosen_stage_call_id`/`_chosen_trace_id` - correct reverse scan.
- **Topic seeds expansion 8651-9066**: expansion lock acquire/release in try/finally
  (not exception-safe only inside `try_acquire_expansion` - this is F-01-1); loser of
  lock reads fresh pool without blocking; observability-run created/closed only by owner
  (`owns_observability_run`), exhausted paths close run as failed; `validation_trace_id`
  in exhausted branch always bound (batch_rejections>0 implies successful validation
  iteration); checkpoint keys stable (`topic_seeds_*:{topic_id}` + attempt_no=retry) -
  reuse on resume deterministic.
- **`_enrich_topic_seed_candidates`**: early exit on empty input, median/min/max safe,
  `_get_frequency_hint` swallows Korp errors (return None) - Korp failure does not drop
  expansion.
- **`_build_resolved_form_plan_from_ready`** (rechecked with executors): plan built
  strictly from durable shared_pool, `form_plan_json` string in lemma_work is unused
  artifact; ready plan below minimum returned intentionally ("driver already decided").
- Confirmations from first part of session (driver-result consumption, seed
  normalization, type-resolution termination, resolved-type cache) remain valid; see
  summary.

## Passed to other sessions

- **S11 (consolidation)**: F-09-2 is related to F-05-1/F-08-2(b): same resume scenario
  "SUCCEEDED-but-unparseable" gives permanent recovery churn in target path, but terminal
  fallback promotion in lemma path. Fix in one wave (common point - exception handling
  in `_execute_stage_checkpoint`).
- **S11 (dead-code package)**: F-09-1 + F-09-4 (with F-04-6, F-07-3).
- **S11 (`except Exception` sweep)**: five points from F-09-2 - ready candidates for
  general swallowed-exception audit (section 5 checklist S11).
- **S11 (SQLite busy)**: `get_cached_frequency`/`cache_frequency` in
  `_get_frequency_hint` (prefetch.py:10782-10806) outside try - busy_timeout under load
  will drop expansion/context hints (include in general interprocess sweep).
- **Operator/docs**: `catalog_id` discipline - changing morph content of a slot without
  bumping catalog_id does not invalidate stored plans (see summary); check whether this
  is documented in editing docs for `content/lemma_form_catalog.yml`.

## Not covered

Scope covered in full. (Zones listed as "Not covered" in the first report version were
reread in finishing session: 9720-10080 line by line, 10271-10640, form_selection,
lemma_form_catalog, remaining lemma_type_resolution, 8651-9182.)
