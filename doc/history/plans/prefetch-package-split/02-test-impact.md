# 02 — Test Impact Inventory and Fix Instructions

> Historical completed refactor record. See the [history index](../../README.md); current code and
> root contracts are authoritative.

Scope: every test file affected by splitting `src/yki/core/prefetch.py` into
the package of `01-target-architecture.md`. Files that touch only the sibling
modules (`yki.core.prefetch_work`, `yki.core.prefetch_observability`,
`yki.prefetch_state`) are NOT affected and are listed in §7 for completeness.

Totals: **38 affected test files** (22 integration + 14 unit + 2 live) plus
**1 shared helper** (`tests/integration/_prefetch_batch_tracking_support.py`).
All affected files are offline except the two under `tests/live/` — and those
two need either no edit (`test_llm_responses_live.py`) or a mechanical re-aim
(`test_prefetch_pipeline_live.py`) that does not require running them.

## 1. Breakage classes

| Class | Meaning | Fix pattern |
|---|---|---|
| **A** | Imports only names that the package `__init__` keeps re-exporting | No edit; verify import still resolves |
| **B** | String patch target `monkeypatch.setattr("yki.core.prefetch.X", ...)` | Re-aim to the defining submodule (§3 mapping) |
| **B-mod** | `import yki.core.prefetch as prefetch_module` + `setattr(prefetch_module, "CONST", ...)` or attribute reads | Switch to `import yki.core.prefetch.constants as prefetch_constants` and patch/read `prefetch_constants.CONST` |
| **C** | Calls/patches private methods or attrs of `PrefetchBufferService` / executor classes | Re-aim per the symbol map (01 §4): `service._method` → `service.<collab>.method` (underscore dropped); statics → module functions |
| **PATH** | Reads `src/yki/core/prefetch.py` source text by path or via `prefetch.__file__` | Re-aim at package files; prefer `inspect.getsourcefile(symbol)` or globbing `src/yki/core/prefetch/*.py` (§5) |

Classes overlap: most B/B-mod/PATH files are also C.

## 2. Re-aiming rules for class C

1. Method moved to a collaborator: `service._X(...)` →
   `service._<collab>.X(...)` where `<collab>` is the facade attribute from
   01 §4 (e.g. `service._top_up_round` → `service._topup.top_up_round`;
   `service._recover_inflight_runs_once` →
   `service._recovery.recover_inflight_runs_once`).
2. Instance monkeypatching follows the same rule:
   `monkeypatch.setattr(service, "_execute_stage_checkpoint", fake)` →
   `monkeypatch.setattr(service._checkpoints, "execute_stage_checkpoint", fake)`.
   Plain-assignment forms (`service._top_up_round = fake`) likewise become
   assignments on the collaborator instance.
3. Former `staticmethod`s become module functions:
   `PrefetchBufferService._format_stage_log_message(...)` →
   `from yki.core.prefetch.observability import format_stage_log_message`.
   Tests that build a throwaway instance via
   `object.__new__(PrefetchBufferService)` just to call statics switch to the
   module-function import and drop the instance.
4. Attribute reads: `service._catalog`, `service._lemma_form_catalog`,
   `service._target_driver`, `service._work_lease_owner`, `service._tasks`,
   `service._closing`, `service._recovery_ready` — the facade **keeps**
   `_catalog`, `_lemma_form_catalog`, `_target_driver`, `_lemma_driver`,
   `_work_lease_owner`, `_store`, `_shared_pool`, `_llm`, `_batch_collector`
   as constructor-stored attributes (they are the raw deps), and keeps
   `_tasks` inside `PrefetchLifecycle` reachable as
   `service._lifecycle.tasks`; `_closing` → `service._lifecycle.closing`;
   `_recovery_ready` → `service._lifecycle.recovery_ready`. Caches move with
   their subsystem (`_resolved_lemma_type_cache` →
   `service._lemma_forms._resolved_lemma_type_cache`).
5. Executor class imports: `_SequentialTargetExecutor` →
   `SequentialTargetExecutor`, `_PreparedBatchTargetExecutor` →
   `PreparedBatchTargetExecutor` (both re-exported from the package root;
   defining modules are `sequential_executor.py` / `batch_executor.py`).
   Constructor call sites in tests keep the same kwargs until stage 9, then
   adopt the narrowed constructors (03, stage 9 lists the two files).

## 3. Patch-target mapping (classes B and B-mod)

| Old target | New target |
|---|---|
| `"yki.core.prefetch.PREFETCH_POLL_INTERVAL_SEC"` | `"yki.core.prefetch.constants.PREFETCH_POLL_INTERVAL_SEC"` |
| `"yki.core.prefetch.RECOVERY_POLL_INTERVAL_SEC"` | `"yki.core.prefetch.constants.RECOVERY_POLL_INTERVAL_SEC"` |
| `"yki.core.prefetch.DELETED_CARD_REGEN_INTERVAL_SEC"` | `"yki.core.prefetch.constants.DELETED_CARD_REGEN_INTERVAL_SEC"` |
| `"yki.core.prefetch.accumulated_retry_stats"` | `"yki.core.prefetch.checkpoints.accumulated_retry_stats"` |
| `setattr(prefetch_module, "CLOSE_CANCEL_WAIT_TIMEOUT_SEC", ...)` | `setattr(prefetch_constants, "CLOSE_CANCEL_WAIT_TIMEOUT_SEC", ...)` |
| `setattr(prefetch_module, "BATCH_DOWNLOAD_RETRY_BACKOFF_SEC", ...)` | `setattr(prefetch_constants, "BATCH_DOWNLOAD_RETRY_BACKOFF_SEC", ...)` |
| `prefetch_module.BATCH_DOWNLOAD_RETRY_ATTEMPTS` (read) | `prefetch_constants.BATCH_DOWNLOAD_RETRY_ATTEMPTS` |

where `prefetch_constants` is
`import yki.core.prefetch.constants as prefetch_constants`. These work only
because production code follows the
patchable-tunable rule (01 §4.1): tunables are read as `constants.NAME` at
call time.

`accumulated_retry_stats` is a function imported from `yki.llm.client`; its
consuming module after the split is `checkpoints.py`, hence the new target.

## 4. Per-file inventory

### 4.1 Integration tests (offline)

| File | ~tests | Class | Names used → fix |
|---|---|---|---|
| `test_prefetch_active_pair_integration.py` | 14 | B+C | patch targets `PREFETCH_POLL_INTERVAL_SEC`, `RECOVERY_POLL_INTERVAL_SEC` (§3); `_closing`→`_lifecycle.closing`, `_evaluate_batch_results`→`_batch_rounds.evaluate_batch_results`, `_recover_inflight_runs_once`/`_recover_single_batch_job`/`_recover_single_stage_run`→`_recovery.*` / `_batch_recovery.recover_single_batch_job`, `_top_up`/`_top_up_round`→`_topup.*`; instance patch `service._top_up_round`→`service._topup.top_up_round`; caplog logger unchanged |
| `test_prefetch_batch_finalizing_integration.py` | 15 | B-mod+C | `constants` re-aim (§3); imports `BATCH_DOWNLOAD_MISSING_OUTPUT_FAIL_AFTER`, `STAGE_TOP_UP_RUN_KIND` survive via `__init__`; `_llm_generate`→`_checkpoints.llm_generate`, `_recover_inflight_runs_once`/`_recover_orphan_runs_once`/`_recover_single_stage_run`→`_recovery.*`, `_resume_finalizing_top_up_round`→`_batch_recovery.resume_finalizing_top_up_round`, `_target_driver` unchanged |
| `test_prefetch_batch_locally_live_integration.py` | 6 | C | `_is_run_live_locally`/`_mark_run_live`/`_mark_run_not_live`/`_track_created_live_run`/`_track_live_run`→`_live_runs.*` (underscore dropped), `_reconcile_checkpoint_batch_jobs_once`/`_recover_orphan_runs_once`→`_recovery.*`; instance patch `service._recover_single_stage_run`→`service._recovery.recover_single_stage_run` |
| `test_prefetch_batch_orphan_recovery_integration.py` | 13 | C | `_complete_run_if_targets_terminal`→`_work_state.complete_run_if_targets_terminal`, `_recover_orphan_runs_once`→`_recovery.*`, `_recovery_ready`→`_lifecycle.recovery_ready`, `_closing`→`_lifecycle.closing`, `_top_up`/`_top_up_round`→`_topup.*`; instance patches per rule 2 |
| `test_prefetch_batch_recovery_integration.py` | 3 | C | `_top_up_round`→`_topup.top_up_round`, `_recover_inflight_runs_once`→`_recovery.recover_inflight_runs_once` |
| `test_prefetch_batch_tracking_integration.py` | 19 | C | `_catalog` unchanged, `_execute_stage_checkpoint`→`_checkpoints.execute_stage_checkpoint`, `_reconcile_checkpoint_batch_jobs_once`→`_recovery.*`, `_resolve_lemma_type`→`_lemma_forms.resolve_lemma_type` |
| `test_prefetch_buffer_integration.py` | 8 | C | `_execute_stage_checkpoint`→`_checkpoints.*`, `_resolve_transport_label`→`_observability.resolve_transport_label`, `_top_up_round`→`_topup.*` |
| `test_prefetch_deleted_card_integration.py` | 4 | B+C | patch target `DELETED_CARD_REGEN_INTERVAL_SEC` (§3); `_regenerate_deleted_card`/`_regenerate_deleted_cards_once`→`_regen.*`, `_top_up_round`→`_topup.*` |
| `test_prefetch_form_plan_integration.py` | 14 | C | `_ensure_lemma_form_plan`→`_lemma_forms.ensure_lemma_form_plan`, `_lemma_form_catalog` unchanged, `_stage_key_for_*`→`support.stage_key_for_*` (module fns), `_top_up_round`→`_topup.*` |
| `test_prefetch_lease_lifecycle_integration.py` | 6 | B-mod+C | `CLOSE_CANCEL_WAIT_TIMEOUT_SEC` via `constants` (§3); `_mint_run_lease_owner`→`_work_state.mint_run_lease_owner`, `_recover_orphan_runs_once`→`_recovery.*`, `_tasks`→`_lifecycle.tasks`, `_work_lease_owner` unchanged; **parametrized method-name strings** `"_recover_single_stage_run"`, `"_resume_finalizing_top_up_round"` (@63-64) become (`_recovery`, `"recover_single_stage_run"`) / (`_batch_recovery`, `"resume_finalizing_top_up_round"`) — parametrize over (collab-attr, method-name) pairs |
| `test_prefetch_lemma_defer_contract.py` | 6 | C | `_execute_stage_checkpoint` (incl. instance replacement)→`_checkpoints.execute_stage_checkpoint`, `_expand_ranked_pool_batch`→`_topic_seeds.expand_ranked_pool_batch`, `_lemma_execute_resolve_type`/`_lemma_execute_validate_or_generate`→`_lemma_forms.lemma_execute_*`, `_resolved_lemma_type_cache`→`_lemma_forms._resolved_lemma_type_cache` |
| `test_prefetch_observability_guard.py` | 8 | C | `_create_observability_run`→`_observability.create_observability_run`, `_expand_ranked_pool_batch`→`_topic_seeds.*`, `_top_up_round`→`_topup.*`; the inspect-based guard referencing `_expand_ranked_pool_batch_body`, `_execute_stage_checkpoint` by string must point at the new owner classes/modules |
| `test_prefetch_quality_events.py` | 25 | C | imports `_PreparedBatchTargetExecutor`/`_SequentialTargetExecutor` → public names (rule 5); `_build_checkpoint_prepared_candidates`→`_batch_results.build_checkpoint_prepared_candidates`, `_evaluate_batch_results(_with_executor)`→`_batch_rounds.*`, `_generate_validated_unit_for_target`→`_units.generate_validated_unit_for_target` (incl. instance patch), `_NON_TERMINAL_TARGET_STATUSES`→`work_state.NON_TERMINAL_TARGET_STATUSES`, `_recover_generated_unit_checkpoint_from_checkpoints`→`_checkpoints.recover_generated_unit_checkpoint_from_checkpoints` (incl. instance patch), `_target_driver`/`_catalog` unchanged, `_top_up_round`→`_topup.*` |
| `test_prefetch_recovery_checkpoint_events_integration.py` | 10 | B+C | patch target `accumulated_retry_stats` (§3); `_execute_stage_checkpoint`/`_llm_generate`→`_checkpoints.*`, `_top_up_round`→`_topup.*` |
| `test_prefetch_recovery_download_integration.py` | 6 | B-mod+C | `constants` re-aim (§3); `_recover_inflight_runs_once`→`_recovery.*`, `_top_up_round`→`_topup.*` |
| `test_prefetch_recovery_integration.py` | 12 | C | `_lemma_form_catalog` unchanged, `_recover_inflight_runs_once`/`_recover_single_stage_run`→`_recovery.*`, `_top_up_round`→`_topup.*` |
| `test_prefetch_recovery_target_work_integration.py` | 15 | C | `_execute_stage_checkpoint` (incl. instance patch)→`_checkpoints.*`, `_load_run_context`→`_work_state.load_run_context`, `_recover_inflight_runs_once`/`_recover_single_stage_run`→`_recovery.*`, `_run_stage_recoverable_attempt`→`_stage_rounds.run_stage_recoverable_attempt`, `_select_target`→`_targets.select_target`, `_update_run_from_target_result`→`_work_state.update_run_from_target_result`, `_target_driver`/`_work_lease_owner` unchanged; imports `STAGE_RUN_WAITING_ON_CHILDREN` survives |
| `test_prefetch_shared_batch_integration.py` | 14 | B-mod+C | `constants` re-aim (§3); `_batch_generate_units`/`_batch_top_up_phase`/`_batch_top_up_phase_body`→`_batch_rounds.*`, `_recover_inflight_runs_once`→`_recovery.*`, `_select_target`→`_targets.select_target`, `_top_up_round`→`_topup.*` |
| `test_prefetch_topic_seeds_integration.py` | 13 | C | `_ensure_ranked_pool_capacity`→`_topic_seeds.ensure_ranked_pool_capacity`, `_recover_orphan_runs_once`→`_recovery.*`, `_top_up_round`→`_topup.*` |
| `test_db_shared_pool_integration.py` | 8 | C | `_top_up_round`→`_topup.top_up_round` only |
| `test_llm_trace_capture.py` | 24 | C | `_catalog` unchanged, `_ensure_lemma_form_plan`/`_resolve_lemma_type`→`_lemma_forms.*`, `_execute_stage_checkpoint`/`_llm_generate`→`_checkpoints.*`, `_expand_ranked_pool_batch`→`_topic_seeds.*`, `_generate_validated_unit_for_target`→`_units.*` |
| `test_prefetch_batch_parallel_driver_integration.py` | 10 | C | (imports via helper) `_build_isolated_evaluated_batch_executor`/`_evaluate_batch_results_with_executor`→`_batch_rounds.*`, `_heartbeat_batch_leases`→`_work_state.heartbeat_batch_leases`, `_target_driver` unchanged |

### 4.2 Unit tests (offline)

| File | ~tests | Class | Names used → fix |
|---|---|---|---|
| `test_batch_job_tracking.py` | 17 | C | `_execute_stage_checkpoint`/`_llm_generate`→`_checkpoints.*`, `_finish_observability_run`→`_observability.finish_observability_run`, `_register_stage_token_budget_bump`/`_stage_token_budget_bumps`→`_checkpoints.token_budgets.register` / `.bumps` (TokenBudgetRegistry) |
| `test_prefetch_form_plan_normalization.py` | 5 | C | drops `object.__new__(PrefetchBufferService)`; `_normalize_structured_lemma_form_output`/`_coerce_runtime_form_plan`→ methods on a minimally-constructed `LemmaFormPipeline` (or module fns where 01 marks them as such); `_normalize_topic_seed_lemmas`→`topic_seeds.normalize_topic_seed_lemmas` module fn |
| `test_prefetch_logging.py` | 5 | C | `_format_stage_log_message`→`observability.format_stage_log_message` module fn |
| `test_llm_schemas.py` | 2 of 47 | C | `_build_regeneration_prompt`→`prompting.build_regeneration_prompt` module fn |
| `test_prefetch_provider_detection.py` | 9 | C | `_llm_provider_label`/`_resolve_transport_label`→`StageObservability` methods; construct `StageObservability(store=..., llm=fake, token_budgets=...)` directly instead of setting `svc._llm` |
| `test_prefetch_target_status.py` | 15 | C | `_run_targets_are_terminal`/`_non_terminal_run_targets`/`_merge_accepted_in_db_target_order`→`work_state` module fns |
| `test_prefetch_download_retries.py` | 3 | B-mod+C | `constants` re-aim (§3); `_download_batch_results_with_retries`→`BatchResultProcessor.download_batch_results_with_retries` (construct the processor with fakes) |
| `test_prefetch_batch_evaluation_isolation.py` | 3 | C | imports `BatchTargetDispatchItem`/`BatchTargetExecutorSeed` survive; `_drive_batch_targets_to_evaluated`→`_batch_rounds.drive_batch_targets_to_evaluated` |
| `test_prefetch_active_topic_sync.py` | 1 | C | `_sync_selected_topic_modes_once`→`_topup.sync_selected_topic_modes_once` |
| `test_timeout_inventory_contract.py` | 2 | PATH | reads `prefetch.RECOVERY_READY_WAIT_TIMEOUT_SEC` (survives via re-export) and scans `prefetch.__file__` — re-aim the scan (§5) |
| `test_shutdown_behavior.py` | 2 | C | `_tasks`→`service._lifecycle.tasks` |
| `test_prefetch_architecture_guards.py` | 23 | C+PATH | AST-parses `src/yki/core/prefetch.py` — re-aim (§5) |
| `test_prefetch_batch_executor.py` | 9 | C+PATH | AST-parses `src/yki/core/prefetch.py`; references `_PreparedBatchTargetExecutor`, `_batch_top_up_phase_body`, `_resume_finalizing_top_up_round` by string — re-aim (§5) with new names/owners |
| `test_dead_code_guards.py` | 2 of 5 | PATH | scans `src/yki/core/prefetch.py` for literal substrings — re-aim (§5) |

### 4.3 Live tests (`live_api`, DO NOT RUN — edit only)

| File | ~tests | Class | Fix |
|---|---|---|---|
| `test_prefetch_pipeline_live.py` | 6 | C | imports (`STAGE_TOP_UP_RUN_KIND`, `TOPIC_SEED_EXPAND_RUN_KIND`, `PrefetchBufferService`) survive; `_top_up_round`→`_topup.top_up_round`. Verify by inspection + `pytest --collect-only tests/live` (collection is free) |
| `test_llm_responses_live.py` | 2 | A | no edit; `TOPIC_SEEDS_TARGET_COUNT`/`TOPIC_SEEDS_MIN_ACCEPTED_COUNT` stay re-exported |

### 4.4 Shared helpers

| File | Class | Fix |
|---|---|---|
| `tests/integration/_prefetch_batch_tracking_support.py` | A | no edit — imports `PrefetchBufferService`, `PrefetchTarget` (both re-exported), builds the service via public constructor, patches nothing private |
| `tests/integration/_prefetch_buffer_support.py`, `tests/integration/_prefetch_recovery_support.py`, `tests/live_support/prefetch_helpers.py`, `tests/lemma_type_resolution_helper.py`, `tests/conftest.py`, `tests/live/conftest.py` | — | not affected, verify only |

## 5. PATH tests — concrete rework

These four files hard-depend on `prefetch.py` being a single file. Rework
once at stage 1 so later stages don't keep breaking them:

1. `tests/unit/test_prefetch_architecture_guards.py` — replace
   `PREFETCH_PY = Path("src/yki/core/prefetch.py")` with iteration over
   `sorted(Path("src/yki/core/prefetch").glob("*.py"))`, parsing each file
   and merging the found class/function nodes into one lookup keyed by name.
   Guards keyed on class/method names then work regardless of which module a
   symbol lives in. Update the guarded names when their stage renames them
   (`_SequentialTargetExecutor`→`SequentialTargetExecutor` at stage 2;
   underscore-dropping per stage).
2. `tests/unit/test_prefetch_batch_executor.py` — same glob-and-merge
   approach; update `_PreparedBatchTargetExecutor`→`PreparedBatchTargetExecutor`
   (stage 2), `_batch_top_up_phase_body`→`batch_top_up_phase_body` (stage 7),
   `_resume_finalizing_top_up_round`→`resume_finalizing_top_up_round` (stage 8).
3. `tests/unit/test_dead_code_guards.py` — `_source("src/yki/core/prefetch.py")`
   scans for literal substrings (`"available += 0"`, `"effective_buffer_size
   + len("`, `"_driver_managed"`). Replace the single path with the package
   glob and assert over the concatenated sources; semantics (substring
   presence/absence) unchanged.
4. `tests/unit/test_timeout_inventory_contract.py` — replace the
   `prefetch.__file__` read with `inspect.getsource()` of the specific
   functions under test (the `_top_up` wait using
   `RECOVERY_READY_WAIT_TIMEOUT_SEC`, later `TopUpCoordinator.top_up`; the
   `close()` wait using `CLOSE_CANCEL_WAIT_TIMEOUT_SEC` on the service).
   `inspect.getsource` keeps working across later moves, so this file is
   touched only once. Note: after the tunable rule, the substring asserted
   becomes `timeout=constants.RECOVERY_READY_WAIT_TIMEOUT_SEC` — update the
   expected literals accordingly.

## 6. Logger / caplog notes

- 9 integration files use `caplog.at_level(..., logger="yki.core.prefetch")`:
  active_pair, batch_finalizing, batch_orphan_recovery, buffer, deleted_card,
  form_plan, recovery_download, shared_batch, topic_seeds. With the single
  shared LOGGER in `constants.py` (01 §4.1) these need **no edit** —
  `record.name` stays exactly `"yki.core.prefetch"`.
- `tests/unit/test_live_parallel_support.py:1243` uses
  `logging.getLogger("yki.core.prefetch")` — unaffected for the same reason.
- Do not "improve" submodule logging to `getLogger(__name__)` during the
  split; that changes `record.name` and breaks the above plus the live
  token-limit marker capture (`LIVE_TEST_CONTRACT.md:292`).

## 7. Explicitly NOT affected (do not touch)

`test_prefetch_lemma_work_integration.py`,
`test_prefetch_target_work_integration.py`,
`test_prefetch_target_driver_boundaries.py`, `test_prefetch_work_cas.py`,
`test_prefetch_execution_context.py` (all `prefetch_work`),
`test_prefetch_observability.py` (`prefetch_observability`; its caplog logger
is `"yki.core.prefetch_observability"`), `test_korp_client_live.py`,
`test_tts_openai_live.py`.
