# 01 — Target Architecture

> Historical completed refactor record. See the [history index](../../README.md); current code and
> root contracts are authoritative.

All line references (`L…`) point to `src/yki/core/prefetch.py` at commit
`385d3db` (the tree this plan was written against). If the file has moved on,
re-derive line numbers from symbol names — names are the stable key.

## 1. Current state (why this shape)

`prefetch.py` contains four kinds of code that today share one namespace:

1. **Value objects** (10 small classes: `PrefetchTarget`, `ResolvedFormPlan`,
   `BatchJobHandle`, `BatchGenerationOutcome`, `BatchTargetExecutorSeed`,
   `BatchTargetDispatchItem`, `BatchTargetEvaluationResult`,
   `_FinalizeStageLink`, `PreparedBatchTargetRuntimeState`, plus the
   `FrozenStringSetSnapshot` alias).
2. **Three target executors** implementing the `TargetStageExecutor` protocol
   consumed by `TargetWorkDriver` (from `yki.core.prefetch_work`):
   `_SequentialTargetExecutor` (L334-985),
   `_DeletedCardRegenerationTargetExecutor` (L988-1183),
   `_PreparedBatchTargetExecutor` (L1203-1892). All three hold a back-pointer
   to the service and call ~10 of its methods.
3. **`PrefetchBufferService`** (L1895-11654) — a god class that analysis
   decomposes into 13 cohesive subsystems (lifecycle, live-run tracking,
   recovery, batch generation/finalization, stage-checkpoint engine,
   observability, lemma-form pipeline, topic seeds, target selection,
   deleted-card regeneration, top-up orchestration, sequential unit
   generation, pure helpers).
4. **Module constants and free helpers** (L130-331).

The design below turns each subsystem into a collaborator class in its own
module, wired together by a slim `PrefetchBufferService` facade. This follows
standard Python guidance: composition over inheritance (no mixins), explicit
constructor dependency injection, pure functions in dependency-free modules,
one class ≈ one responsibility, and an acyclic import graph.

## 2. Target package layout

```text
src/yki/core/prefetch/
├── __init__.py            # compatibility facade: re-exports, ~50 lines
├── constants.py           # tunables, run kinds, loop keys, shared LOGGER      (~170)
├── models.py              # value objects + PrefetchTuning config dataclass    (~260)
├── support.py             # pure helpers: codecs, snapshots, stage keys,
│                          # transport normalization, card matching             (~350)
├── prompting.py           # regeneration prompts + failure summarization       (~220)
├── context_hints.py       # ContextHintBuilder: Korp hints, corpora, subskill  (~250)
├── observability.py       # StageObservability: obs runs/stage calls,
│                          # stage-log formatting, provider/transport labels    (~500)
├── checkpoints.py         # StageCheckpointEngine + TokenBudgetRegistry        (~1,500)
├── work_state.py          # RunWorkState: durable run/target/lemma row ops,
│                          # lease minting + heartbeats                         (~500)
├── lemma_forms.py         # LemmaFormPipeline (LemmaStageExecutor protocol)    (~1,600)
├── topic_seeds.py         # TopicSeedExpander: ranked-pool expansion           (~650)
├── targets.py             # TargetPlanner: select/build targets, commit forms  (~350)
├── units.py               # ValidatedUnitGenerator: live generate/validate
│                          # retry loop + phrase-conflict collector             (~500)
├── sequential_executor.py # SequentialTargetExecutor +
│                          # DeletedCardRegenerationTargetExecutor              (~900)
├── batch_executor.py      # PreparedBatchTargetExecutor                        (~750)
├── batch_results.py       # BatchResultProcessor: download/poll/reconstruct/
│                          # replay/token-limit markers                         (~1,000)
├── batch_rounds.py        # BatchTopUpRunner: batch phase, evaluate, finalize  (~1,700)
├── live_runs.py           # LiveRunTracker: process-local live-run registry    (~130)
├── stage_rounds.py        # LiveStageRoundRunner: _run_stage_recoverable_attempt (~280)
├── batch_recovery.py      # BatchJobRecovery: single-job recovery + resume
│                          # of finalizing top-up rounds                        (~850)
├── recovery.py            # RecoveryService: scans, reconcile, stale work,
│                          # orphan runs, stage-run recovery                    (~1,600)
├── deleted_cards.py       # DeletedCardRegenerator                             (~400)
├── topup.py               # TopUpCoordinator + PairRegistry                    (~550)
└── service.py             # PrefetchBufferService: wiring + lifecycle + facade (~650)
```

24 files, estimated average ~600 lines, hard ceiling 1,800 lines per module.
Sizes are estimates from current line ranges; small deviations are fine, the
ceiling is not.

## 3. Shared state and configuration objects

Defined in `models.py` / `service.py`:

- **`PrefetchTuning`** (frozen dataclass, `models.py`): `effort`,
  `unit_max_tokens`, `topic_seeds_effort`, `topic_seeds_max_tokens`,
  `lemma_type_max_tokens`, `lemma_forms_max_tokens`, `buffer_size`,
  `batch_min_requests`, `yki_corpora`, `real_life_corpora`. Built by the
  service `__init__` from its (unchanged) kwargs. In the completed split it is
  injected into the target executors; several non-executor collaborators still
  keep scalar kwargs to avoid widening the stage-9 blast radius.
- **`PrefetchLifecycle`** (plain class, `service.py`): owns `closing: bool`,
  the `recovery_ready: asyncio.Event` (L1967), and `spawn(key, coro)` /
  `cancel(key)` delegating to the background-task registry
  (`_ensure_background_task` L2191 / `_cancel_background_task` L2247 /
  `_tasks` / `_on_task_done` L11649). Injected wherever code currently reads
  `self._closing` or `self._recovery_ready`.
- **`PairRegistry`** (small class, `topup.py`): owns `_pair_locks` (L1949)
  and `_pair_wake_events` (L1950). Used by topup, deleted-card regeneration,
  and orphan recovery (pair-reuse deferral).
- **`TokenBudgetRegistry`** (small class, `checkpoints.py`): owns
  `_stage_token_budget_bumps` (L1960), `_register_stage_token_budget_bump`
  (L5241), `_clear_stage_token_budget_bumps` (L5261), and the
  `_STAGE_TOKEN_BUDGET_BUMP` contextvar (L175). Shared by the checkpoint
  engine (set/consume) and observability (`_finish_observability_run` clears
  bumps on run finish).

Raw dependencies (`store`, `db_manager`, `shared_pool`, `llm`, `catalog`,
`lemma_form_catalog`, `korp`, `batch_collector`, `_lemma_driver`,
`_target_driver`, `_work_lease_owner`) are injected individually into each
collaborator's constructor — only what that collaborator actually uses (the
per-subsystem attribute lists from the analysis define "actually uses").

## 4. Collaborator classes and the full symbol map

Rules applied throughout:

- A method moved off the service **keeps its name minus the leading
  underscore** when it becomes cross-module API of its new class
  (`_top_up_round` → `TopUpCoordinator.top_up_round`). Helpers used only
  inside their new module keep the underscore. No other renames.
- Nested closures (`_produce_unit`, `_on_batch_submitted`, `_log_*`, ...) move
  verbatim with their parent.
- `staticmethod`s with no `self` usage become **module-level functions** in
  their new module where noted.
- Service facade attribute names for collaborators (used by tests after
  re-aiming, see `02-test-impact.md`): `_live_runs`, `_observability`,
  `_hints`, `_checkpoints`, `_work_state`, `_lemma_forms`, `_topic_seeds`,
  `_targets`, `_units`, `_stage_rounds`, `_batch_rounds`, `_batch_results`,
  `_batch_recovery`, `_recovery`, `_regen`, `_topup`, plus `_pairs`
  (PairRegistry) and `_lifecycle`.

### 4.1 `constants.py`

All module constants L130-181 except the contextvar and `TStageOutput`:
`PREFETCH_GENERATION_RETRIES`, `ACTIVE_TOPIC_SYNC_INTERVAL_SEC`,
`SHARED_TOP_UP_INTERVAL_SEC`, `PREFETCH_POLL_INTERVAL_SEC`,
`DELETED_CARD_REGEN_INTERVAL_SEC`, `MIN_FORMS_PER_LEMMA`,
`MAX_FORM_PLAN_ITEMS`, `MAX_CONTEXT_HINTS`, `STAGE_RUN_WAITING_ON_CHILDREN`,
`MAX_CONCORDANCE_HINTS`, `MAX_CONCORDANCE_CHARS`,
`LEMMA_FORMS_GENERATION_RETRIES`, `TOPIC_SEEDS_GENERATION_RETRIES`,
`TOPIC_SEEDS_TARGET_COUNT`, `TOPIC_SEEDS_MIN_ACCEPTED_COUNT`,
`TOPIC_SEEDS_REPLENISH_THRESHOLD`, `YKI_SUBSKILLS`, `SYNC_LOOP_KEY`,
`DELETED_CARD_REGEN_LOOP_KEY`, `RECOVERY_LOOP_KEY`, `PAIR_TOP_UP_TASK_KEY`,
`RECOVERY_POLL_INTERVAL_SEC`, `RECOVERY_READY_WAIT_TIMEOUT_SEC`,
`CLOSE_CANCEL_WAIT_TIMEOUT_SEC`, `BATCH_DOWNLOAD_RETRY_ATTEMPTS`,
`BATCH_DOWNLOAD_RETRY_BACKOFF_SEC`, `BATCH_DOWNLOAD_MISSING_OUTPUT_FAIL_AFTER`,
`STAGE_TOP_UP_RUN_KIND`, `TOPIC_SEED_EXPAND_RUN_KIND`,
`DELETED_CARD_REGEN_RUN_KIND`, `STAGE_TRANSPORT_LIVE`,
`TERMINAL_STAGE_CALL_STATUSES`.

Plus: `LOGGER = logging.getLogger("yki.core.prefetch")` — the **only** logger
of the package; every submodule does `from yki.core.prefetch.constants import
LOGGER` (see PLAN.md constraint 2).

**Patchable-tunable rule.** For the tunables that tests monkeypatch or that
control loop timing/retries — `ACTIVE_TOPIC_SYNC_INTERVAL_SEC`,
`SHARED_TOP_UP_INTERVAL_SEC`, `PREFETCH_POLL_INTERVAL_SEC`,
`DELETED_CARD_REGEN_INTERVAL_SEC`, `RECOVERY_POLL_INTERVAL_SEC`,
`RECOVERY_READY_WAIT_TIMEOUT_SEC`, `CLOSE_CANCEL_WAIT_TIMEOUT_SEC`,
`BATCH_DOWNLOAD_RETRY_ATTEMPTS`, `BATCH_DOWNLOAD_RETRY_BACKOFF_SEC`,
`BATCH_DOWNLOAD_MISSING_OUTPUT_FAIL_AFTER` — consuming modules must do
`import yki.core.prefetch.constants as constants` and reference `constants.NAME`
**at call time**. All other constants may be imported by name.

### 4.2 `models.py`

| Symbol | Origin | Note |
|---|---|---|
| `PrefetchTarget` | L212-220 | unchanged |
| `ResolvedFormPlan` | L223-251 | unchanged |
| `BatchJobHandle` | L254-261 | unchanged |
| `BatchGenerationOutcome` | L263-269 | `prepared_executor` field type becomes a `TYPE_CHECKING` forward ref to `batch_executor.PreparedBatchTargetExecutor` |
| `FrozenStringSetSnapshot` | L272 | type alias |
| `BatchTargetExecutorSeed` | L275-285 | unchanged |
| `BatchTargetDispatchItem` | L288-297 | unchanged |
| `BatchTargetEvaluationResult` | L300-310 | unchanged |
| `FinalizeStageLink` | L1186-1191 | renamed from `_FinalizeStageLink` (crosses modules now) |
| `PreparedBatchTargetRuntimeState` | L1194-1200 | unchanged |
| `PrefetchTuning` | new | see §3 |

### 4.3 `support.py` (module-level functions, no class)

| Symbol (new name) | Origin |
|---|---|
| `llm_supports_transport_kwarg` | `_llm_supports_transport_kwarg` L184-197 |
| `normalize_prefetch_llm_transport` | `_normalize_prefetch_llm_transport` L200-209 |
| `normalized_card_key` | `_normalized_card_key` L313-314 |
| `matches_target_generated_output` | `_matches_target_generated_output` L317-331 |
| `decode_string_list` | `PrefetchBufferService._decode_string_list` L3875-3887 |
| `decode_int_list` | `._decode_int_list` L3889-3912 |
| `freeze_string_set_snapshot` | `._freeze_string_set_snapshot` L4071-4081 |
| `thaw_string_set_snapshot` | `._thaw_string_set_snapshot` L4083-4090 |
| `usage_totals_json` | `._usage_totals_json` L4063-4069 |
| `accepted_target_key` | `._accepted_target_key` L3994-3996 |
| `db_target_key` | `._db_target_key` L3998-4000 |
| `json_dumps` | `._json_dumps` L5104-5106 |
| `stage_key_for_lemma_type` … `stage_key_for_topic_seeds_validate` (10 fns) | `._stage_key_for_*` L4447-4496 |

### 4.4 `prompting.py` (module-level functions)

`build_regeneration_prompt` (L11523-11567), `build_failed_draft_context`
(L11569-11588), `issue_field_names` (L11590-11616), `render_failure_snippet`
(L11618-11626), `summarize_quality_issues` (L11628-11647). All are current
`staticmethod`s with no `self` — become plain functions.

### 4.5 `context_hints.py` — `class ContextHintBuilder`

Constructor deps: `korp`, `shared_pool`, `yki_corpora`, `real_life_corpora`
(via `PrefetchTuning`).

| Method | Origin |
|---|---|
| `required_subskill` (module fn) | `._required_subskill` L11401-11406 |
| `corpus_profiles_for_mode` | `._corpus_profiles_for_mode` L11408-11412 |
| `corpora_for_mode` | `._corpora_for_mode` L11414-11416 |
| `build_context_hints` | `._build_context_hints` L11418-11480 |
| `get_frequency_hint` | `._get_frequency_hint` L11482-11515 |
| `lemma_cqp_query` (module fn) | `._lemma_cqp_query` L11517-11520 |

### 4.6 `observability.py` — `class StageObservability`

Constructor deps: `store`, `llm`, `token_budgets: TokenBudgetRegistry`.

| Method | Origin |
|---|---|
| `upsert_observation_stage_call` | L6241-6314 |
| `create_observability_run` | L6316-6352 |
| `finish_observability_run` | L6354-6374 (clears token-budget bumps via the registry) |
| `build_stage_run_context` | L6376-6401 |
| `log_field_value` (module fn) | `._log_field_value` L4960-4965 |
| `stage_name_for_log` (module fn) | `._stage_name_for_log` L4967-4969 |
| `stage_log_defaults` (module fn) | `._stage_log_defaults` L4971-5001 |
| `format_stage_log_message` (module fn) | `._format_stage_log_message` L5003-5050 |
| `llm_provider_label` | `._llm_provider_label` L5052-5076 |
| `resolve_transport_label` | `._resolve_transport_label` L5078-5092 |
| `requested_transport_label` | `._requested_transport_label` L5094-5102 |
| `resolved_form_plan_json` (module fn) | `._resolved_form_plan_json` L5214-5232 |

### 4.7 `checkpoints.py` — `class StageCheckpointEngine` + `class TokenBudgetRegistry`

Constructor deps: `store`, `llm`, `observability: StageObservability`,
`token_budgets: TokenBudgetRegistry`, `stage_checkpoint_hook`,
`build_unit_generate_stage_call_index`, and `select_replay_unit_stage_call`.

| Method | Origin |
|---|---|
| `execute_stage_checkpoint` | `._execute_stage_checkpoint` L5313-6239 (incl. nested `_stage_call_work_ids_mismatch`, `_on_batch_submitted`) |
| `llm_generate` | `._llm_generate` L5268-5311 |
| `ensure_checkpoint_batch_job_id` | L5129-5212 |
| `decode_stage_request_keys` | L5108-5127 |
| `maybe_run_stage_checkpoint_hook` | L5234-5239 |
| `recover_generated_unit_checkpoint_from_checkpoints` | L4512-4539 |
| `recover_generated_unit_from_checkpoints` | L4541-4557 |
| `TokenBudgetRegistry.register` / `.clear_for_run` | `._register_stage_token_budget_bump` L5241-5259, `._clear_stage_token_budget_bumps` L5261-5266 |
| `_STAGE_TOKEN_BUDGET_BUMP` contextvar | module L175-178 |
| `_CHECKPOINT_SCHEMA_MAP` | class attr L2496-2502 |
| `TStageOutput` TypeVar | L181 |

Note: `accumulated_retry_stats` / `clear_accumulated_retry_stats` (imported
from `yki.llm.client`) are consumed here — this fixes the patch target for
`test_prefetch_recovery_checkpoint_events_integration.py` (see 02 §3).

### 4.8 `work_state.py` — `class RunWorkState`

Constructor deps: `store`, `work_lease_owner`, `clear_budget_bumps`,
`compute_form_plan_signature`, and `complete_batch_job_after_finalization`.

| Symbol | Origin |
|---|---|
| `NON_TERMINAL_TARGET_STATUSES` (module const) | `_NON_TERMINAL_TARGET_STATUSES` L1898-1905 |
| `run_targets_are_terminal` (module fn) | L3977-3982 |
| `non_terminal_run_targets` (module fn) | L3984-3992 |
| `merge_accepted_in_db_target_order` (module fn) | L4036-4061 |
| `load_run_context` | L3867-3873 |
| `store_target_work_generated_payload` | L4809-4832 |
| `fail_active_target_work_rows` | L4834-4851 |
| `advance_target_work_to_duplicate` | L4853-4915 |
| `complete_lemma_work_ready` | L4917-4958 |
| `complete_run_if_targets_terminal` | L4591-4628 |
| `update_run_from_target_result` | L6637-6676 |
| `finish_stage_run_from_result` | L6622-6635 |
| `mint_run_lease_owner` | `._mint_run_lease_owner` L2182-2189 |
| `heartbeat_batch_leases` | L4114-4128 |
| `lease_heartbeat` (async ctxmgr) | L4130-4170 |

### 4.9 `lemma_forms.py` — `class LemmaFormPipeline`

Constructor deps: `store`, `shared_pool`, `lemma_form_catalog`,
`lemma_driver`, `checkpoints`, `effort`, `lemma_type_max_tokens`,
`lemma_forms_max_tokens`, and `work_lease_owner`.
Owns caches `_resolved_lemma_type_cache` (L1956) and
`_validated_form_plan_signatures` (L1953).

Implements the **`LemmaStageExecutor` protocol**: `execute_resolve_type`
(L4639-4652) and `execute_validate_or_generate` (L4654-4669) move here; every
`self._lemma_driver.ensure_ready/drive/recover_stale(..., executor=self)`
call site passes the pipeline instead of the service.

| Method | Origin |
|---|---|
| `execute_resolve_type`, `execute_validate_or_generate` | L4639-4669 |
| `lemma_execute_resolve_type` | L4671-4729 |
| `lemma_execute_validate_or_generate` | L4731-4797 |
| `compute_form_plan_content_signature` | L4799-4807 |
| `ensure_lemma_form_plan` | L10162-10201 |
| `build_resolved_form_plan_from_ready` | L10203-10248 |
| `run_lemma_form_pipeline` | L10250-10771 (nested fns move along) |
| `resolve_lemma_type` | L10773-10974 |
| `validate_lemma_forms` | L10976-11083 |
| `build_lemma_form_generation_prompt` | L11085-11107 |
| `coerce_runtime_form_plan` | L11109-11206 |
| `normalize_structured_lemma_form_output` | L11208-11282 |
| `normalize_surface_form` / `surface_form_dedupe_key` / `is_acceptable_form_plan` (module fns) | L11284-11300 |
| `build_fallback_form_plan` | L11302-11344 |
| `with_form_plan_source` (module fn) | L11346-11355 |
| `store_runtime_form_plan` | L11357-11379 |
| `lemma_form_plan_signature` (module fn) | L11381-11399 |

### 4.10 `topic_seeds.py` — `class TopicSeedExpander`

Constructor deps: `store`, `shared_pool`, `korp`, `checkpoints`,
`observability`, `hints: ContextHintBuilder`, `topic_seeds_effort`,
`topic_seeds_max_tokens`, and `track_created_live_run`.

| Method | Origin |
|---|---|
| `ensure_ranked_pool_capacity` | L9387-9427 |
| `expand_ranked_pool_batch` | L9429-9510 |
| `expand_ranked_pool_batch_body` | L9512-9831 |
| `normalize_topic_seed_lemmas` (module fn) | L9833-9862 |
| `enrich_topic_seed_candidates` | L9864-9945 |

### 4.11 `targets.py` — `class TargetPlanner`

Constructor deps: `shared_pool`, `lemma_forms: LemmaFormPipeline`.

| Method | Origin |
|---|---|
| `select_target` | L9947-9998 |
| `select_ranked_target` | L10000-10033 |
| `build_target_from_lemma` | L10035-10113 |
| `commit_generated_form` | L10115-10160 |

### 4.12 `units.py` — `class ValidatedUnitGenerator`

Constructor deps: `store`, `shared_pool`, `llm`, `checkpoints`, `hints`,
`effort`, and `unit_max_tokens`.

| Method | Origin |
|---|---|
| `generate_validated_unit_for_target` | L8171-8564 (nested `_produce_unit`, `_produce_validation` move along) |
| `collect_phrase_conflict_issues` | L9364-9385 |

### 4.13 `sequential_executor.py` — `SequentialTargetExecutor`, `DeletedCardRegenerationTargetExecutor`

Origin: L334-985 and L988-1183, renamed public (leading underscore dropped).
During stages 2-8 they keep the `svc` back-pointer and its call sites are
mechanically re-pointed as subsystems move (e.g.
`self._svc._execute_stage_checkpoint` → `self._svc._checkpoints.execute_stage_checkpoint`).
At stage 9 the constructors are narrowed to explicit deps: `checkpoints`,
`targets`, `units`, `hints`, `shared_pool`, `store`, `llm`, and `tuning` — the
`svc` parameter disappears.

### 4.14 `batch_executor.py` — `PreparedBatchTargetExecutor`

Origin: L1203-1892, renamed public. Same two-phase treatment as 4.13; final
constructor deps are `checkpoints`, `shared_pool`, `store`, `observability`,
`units`, `targets`, `tuning`, plus per-execution context/candidate state.

### 4.15 `batch_results.py` — `class BatchResultProcessor`

Constructor deps: `store`, `checkpoints`, `work_state`, and
`unit_max_tokens`. Owns `_batch_output_missing_counts` (L1981).

| Method | Origin |
|---|---|
| `download_batch_results_with_retries` | L4172-4217 |
| `poll_batch_job_until_terminal` | L4235-4279 |
| `merge_collector_usage` | L4219-4233 |
| `persisted_fingerprints_by_custom_id` (module fn) | L4281-4294 |
| `build_recovery_request_lookup` | L4296-4311 |
| `select_replay_unit_stage_call` (module fn) | L4313-4342 |
| `batch_result_from_stage_checkpoint` (module fn) | L4344-4367 |
| `reconstruct_batch_results_from_stage_checkpoints` | L4369-4402 |
| `reconstruct_ready_to_finalize_targets` | L4404-4444 |
| `build_unit_generate_stage_call_index` (module fn) | L4502-4510 |
| `build_checkpoint_prepared_candidates` | L4559-4589 |
| `format_ready_target_reconstruction_error` (module fn) | L4002-4022 |
| `split_pending_targets_for_recovery` | L4024-4034 |
| `build_batch_target_meta` (module fn) | L3914-3934 |
| `build_target_work_row_lookup` (module fn) | L3936-3947 |
| `resolve_batch_db_target` (module fn) | L3949-3964 |
| `build_batch_attempt_number_lookup` (module fn) | L3966-3975 |
| `batch_result_hit_token_limit` (module fn) | L2205-2209 |
| `log_batch_token_limit_hit` / `log_batch_token_limit_recovered` (module fns) | L2211-2245 |
| `complete_batch_job_after_finalization` | L9336-9362 |

### 4.16 `batch_rounds.py` — `class BatchTopUpRunner`

Constructor deps: `store`, `shared_pool`, `batch_collector`, `target_driver`,
`targets: TargetPlanner`, `work_state`, `batch_results`, `units`,
`checkpoints`, `hints`, `lemma_form_catalog`, `effort`, `unit_max_tokens`,
`buffer_size`, `batch_min_requests`, `is_closing` callable,
`track_created_live_run` callable, and the `PreparedBatchTargetExecutor`
factory.

| Method | Origin |
|---|---|
| `batch_top_up_phase` | L7789-7860 (nested `_create_batch_run` moves along) |
| `batch_top_up_phase_body` | L7862-8169 |
| `batch_generate_units` | L8566-8979 |
| `drive_batch_targets_to_evaluated` | L8981-9109 |
| `evaluate_batch_results_with_executor` | L9111-9297 |
| `evaluate_batch_results` | L9299-9334 |
| `finalize_ready_batch_targets` | L3797-3838 |
| `finalize_ready_targets_with_executor` | L3840-3865 |
| `build_isolated_evaluated_batch_executor` | L4092-4112 |

### 4.17 `live_runs.py` — `class LiveRunTracker`

Owns `_live_run_ids` (L1974) + `_live_run_lock` (L1975).

| Method | Origin |
|---|---|
| `mark_run_live_locked` / `mark_run_not_live_locked` | L1993-2001 |
| `mark_run_live` / `mark_run_not_live` | L2003-2009 |
| `is_run_live_locally` | L2011-2013 |
| `track_live_run` (ctxmgr) | L2015-2030 |
| `track_created_live_run` (ctxmgr) | L2032-2051 |

### 4.18 `stage_rounds.py` — `class LiveStageRoundRunner`

Constructor deps: `store`, `shared_pool`, `target_driver`,
`lemma_form_catalog`, `targets`, `work_state`, `work_lease_owner`, and the
`SequentialTargetExecutor` factory.

| Method | Origin |
|---|---|
| `run_stage_recoverable_attempt` | L6403-6620 |

### 4.19 `batch_recovery.py` — `class BatchJobRecovery`

Constructor deps: `store`, `batch_collector`, `unit_max_tokens`,
`checkpoints`, `batch_results`, `batch_rounds`, `work_state`, `units`, and
`lifecycle`.

| Method | Origin |
|---|---|
| `recover_single_batch_job` | L3017-3412 (nested log/fail helpers move along) |
| `resume_finalizing_top_up_round` | L3414-3795 (nested helpers move along) |

### 4.20 `recovery.py` — `class RecoveryService`

Constructor deps: `store`, `llm`, `shared_pool`, `catalog`,
`batch_collector`, `buffer_size`, `lemma_driver`, `target_driver`,
`work_lease_owner`, `checkpoints`, `lemma_forms`, `work_state`, `topic_seeds`,
`batch_rounds`, `stage_rounds`, `batch_recovery`, `live_runs`, `lifecycle`,
`pairs: PairRegistry`, `regen`, and the `SequentialTargetExecutor` factory.

| Symbol | Origin |
|---|---|
| `recover_inflight_runs_once` | L2374-2404 |
| `reconcile_checkpoint_batch_jobs_once` | L2406-2493 |
| `reconcile_stage_call_for_completed_batch` | L2504-2576 |
| `recover_batch_jobs_once` | L2578-2625 |
| `recover_stale_work_items_once` | L2627-2693 |
| `orphan_recovery_waits_for_pair_reuse` (module fn) + `PAIR_REUSE_ORPHAN_RECOVERY_RUN_KINDS` | L2695-2697, L1906 |
| `pair_is_active` | L2699-2711 |
| `recover_orphan_runs_once` | L2713-3015 (nested dispatch/defer/resume closures move along) |
| `recover_single_stage_run` | L6678-6819 |
| `recover_run_dependent_target_children` | L6821-6886 |
| `recover_run_without_target_work` | L6888-6969 |
| `decode_recovery_run_inputs` | L6971-6999 |
| `seed_virtual_target_state` | L7001-7017 |
| `resume_stage_run_without_targets` | L7019-7054 |
| `resume_top_up_round_without_targets` | L7056-7173 |

### 4.21 `deleted_cards.py` — `class DeletedCardRegenerator`

Constructor deps: `store`, `shared_pool`, `catalog`, `target_driver`,
`observability`, `live_runs`, `pairs`, `lifecycle`, `work_lease_owner`, and the
`DeletedCardRegenerationTargetExecutor` factory.

| Method | Origin |
|---|---|
| `regenerate_deleted_cards_once` | L7477-7487 |
| `regenerate_deleted_cards_for_pair` | L7489-7512 |
| `regenerate_deleted_card` | L7514-7756 (nested `_run_locked`, `_create_regen_run` move along) |
| `build_target_from_deleted_card` | L7758-7787 |

### 4.22 `topup.py` — `class TopUpCoordinator` + `class PairRegistry`

Constructor deps: `store`, `shared_pool`, `catalog`, `db_manager`,
`batch_collector`, `batch_min_requests`, `buffer_size`, `target_driver`,
`batch_rounds`, `stage_rounds`, `topic_seeds`, `regen`, `live_runs`,
`observability`, `pairs`, and `lifecycle`.

| Method | Origin |
|---|---|
| `pair_task_key` (module fn) | L2253-2255 |
| `sync_pair_top_up_tasks` | L2257-2280 |
| `request_pair_top_up` | L2282-2286 (service facade keeps a delegating public method) |
| `top_up` | L2288-2330 |
| `top_up_round` | L7212-7475 (nested `_log_top_up_progress`, `_create_stage_run` move along) |
| `sync_selected_topic_modes_once` | L7175-7210 |

### 4.23 `service.py` — `class PrefetchBufferService` (facade + composition root)

Keeps, verbatim in behavior:

| Method | Origin |
|---|---|
| `__init__` | L1908-1987 — same 17 kwargs; body becomes construction of `PrefetchTuning`, `PrefetchLifecycle`, `PairRegistry` and all collaborators in DAG order |
| `start` | L2053-2079 |
| `refresh_active_topic_modes` | L2081-2085 |
| `clear_user` | L2087-2092 |
| `close` | L2094-2146 |
| `_release_all_work_leases` / `_release_all_run_job_leases` | L2148-2180 |
| `_sync_selected_topic_modes_loop` | L2332-2342 (body delegates to `_topup.sync_selected_topic_modes_once`) |
| `_regenerate_deleted_cards_loop` | L2344-2354 (delegates to `_regen`) |
| `_recovery_loop` | L2356-2372 (delegates to `_recovery`) |
| `request_pair_top_up` | delegating one-liner to `_topup` (public name frozen) |
| task registry internals | `_ensure_background_task` L2191, `_cancel_background_task` L2247, `_on_task_done` L11649 — wrapped as `PrefetchLifecycle` |

### 4.24 `__init__.py` — compatibility surface

```python
"""Background prefetch for shared lesson cards (package facade)."""
from yki.core.prefetch.batch_executor import PreparedBatchTargetExecutor
from yki.core.prefetch.constants import (
    BATCH_DOWNLOAD_MISSING_OUTPUT_FAIL_AFTER,
    RECOVERY_READY_WAIT_TIMEOUT_SEC,
    STAGE_RUN_WAITING_ON_CHILDREN,
    STAGE_TOP_UP_RUN_KIND,
    TOPIC_SEED_EXPAND_RUN_KIND,
    TOPIC_SEEDS_MIN_ACCEPTED_COUNT,
    TOPIC_SEEDS_TARGET_COUNT,
)
from yki.core.prefetch.models import (
    BatchTargetDispatchItem,
    BatchTargetExecutorSeed,
    PrefetchTarget,
)
from yki.core.prefetch.sequential_executor import SequentialTargetExecutor
from yki.core.prefetch.service import PrefetchBufferService

__all__ = [...]
```

Re-exported constants are **read-only snapshots**; every `setattr`-style test
patch must target `yki.core.prefetch.constants` (02 §3). Do not re-export
more than this list — new code should import from the defining submodule.

## 5. Import DAG (must stay acyclic)

```text
layer 0: constants, models, prompting
layer 1: support, live_runs, context_hints
layer 2: observability, work_state
layer 3: checkpoints
layer 4: units, lemma_forms, topic_seeds
layer 5: targets (→ lemma_forms), sequential_executor, batch_executor
layer 6: batch_results, stage_rounds
layer 7: batch_rounds, deleted_cards
layer 8: batch_recovery
layer 9: recovery, topup
layer 10: service
layer 11: __init__
```

Rules:

- A module may import only from lower layers. Back-references (an executor
  annotating the engine type, `BatchGenerationOutcome` referencing the batch
  executor) go under `if TYPE_CHECKING:`.
- External imports (`yki.db.*`, `yki.llm.*`, `yki.korp.*`, sibling
  `yki.core.*` modules) are unrestricted — keep the exact names currently
  imported, including the private `_utcnow` from `yki.db.service_repo` and
  the lazy in-function imports (they stay lazy, in whichever module their
  enclosing function lands).
- `__init__.py` imports only what §4.24 lists. Nothing inside the package
  imports from `yki.core.prefetch` (the package root) — always from the
  concrete submodule.

## 6. Compatibility contract (summary)

- `from yki.core.prefetch import PrefetchBufferService` keeps working
  (production requirement — `app.py`, `handlers.py`).
- `__init__.py` re-export list: exactly §4.24.
- Logger: single shared `yki.core.prefetch` logger from `constants.py`.
- `PrefetchBufferService.__init__` signature: unchanged.
- Public method names: unchanged (`request_pair_top_up` is string-frozen).
- Constants' patch point: `yki.core.prefetch.constants`.
- Everything else (underscored methods, executor class names, module-level
  helper names) is intentionally **not** compatible — tests are updated per
  `02-test-impact.md`.
