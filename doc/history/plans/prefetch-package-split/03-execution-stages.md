# 03 — Execution Stages

> Historical completed refactor record. See the [history index](../../README.md); current code and
> root contracts are authoritative.

Stages must run strictly in order; each ends with the full offline
verification block and one commit. References: symbol map = `01` §4,
test fixes = `02` §4.

**Verification block (run after every stage):**

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/ruff check src/ tests/
.venv/bin/python -m pytest tests/live --collect-only -q   # collection only, never execute
```

Foreground, explicit timeouts, never `-q` for the real runs, never run
`tests/live` beyond `--collect-only`.

Formatting caveat from the stage-0 baseline: with the installed `ruff 0.15.11`,
repo-wide `ruff format --check src/ tests/` was not clean on the untouched tree
(29 pre-existing files would reformat, including the original monolith). The
split therefore uses `ruff check src/ tests/` as the per-stage lint gate and
does not run broad formatting as part of this structural refactor.

**Mechanics of a "move":** cut the code verbatim, paste into the target
module, then apply only these substitutions: (a) `self.` state that moved to
a collaborator becomes that collaborator's `self.` or an injected handle;
(b) calls to symbols that already moved get the new module/attr path;
(c) imports are recomputed per file. Log strings, comments, SQL, and control
flow must not change. When a stage moves a method off the service, delete it
from the service in the same stage and re-point **all** callers (production
and tests) — no long-lived delegation shims. The only permanent delegation is
the public facade API listed in 01 §4.23.

---

## Stage 0 — Baseline

1. `git status` must be clean on `main` (or a dedicated branch — create
   `refactor/prefetch-package-split` from `main`).
2. Run the verification block on the untouched tree. Record collected/passed
   counts for unit and integration in this file's integrated execution record.
3. No code changes. Commit only the execution-record update:
   `refactor(prefetch): stage 0 — record split baseline`.

## Stage 1 — Package conversion + leaf modules

Goal: `yki.core.prefetch` becomes a package; dependency-free leaves extracted;
constant-patching and source-scanning tests re-aimed once.

Steps:

1. `git mv src/yki/core/prefetch.py src/yki/core/prefetch/service.py`
   (creates the package dir; preserves history). Add
   `src/yki/core/prefetch/__init__.py` re-exporting, at this stage, the full
   compatibility list of 01 §4.24 **plus** temporarily
   `_SequentialTargetExecutor` and `_PreparedBatchTargetExecutor` (renamed at
   stage 2) — all from `.service` for now, moving to their real submodules as
   later stages relocate them.
2. Create `constants.py` (01 §4.1): move all listed constants + define the
   shared `LOGGER`. In `service.py`, replace `LOGGER = logging.getLogger(__name__)`
   with `from yki.core.prefetch.constants import LOGGER` and apply the
   patchable-tunable rule: every read of the 10 tunables listed in 01 §4.1
   becomes `constants.NAME` (import the module). Non-tunable constants may be
   imported by name.
3. Create `models.py` (01 §4.2): move the 10 value objects + add
   `PrefetchTuning` (defined but not yet used — wiring happens at stage 9;
   using it earlier is allowed if convenient but not required). Rename
   `_FinalizeStageLink` → `FinalizeStageLink` at both definition and use
   sites (internal only — no test references it).
4. Create `support.py` (01 §4.3) and `prompting.py` (01 §4.4): move the
   listed module-level helpers and statics; drop leading underscores per the
   map; re-point all call sites inside `service.py` (statics called as
   `PrefetchBufferService._x(...)` or `self._x(...)` become module-function
   calls).
5. Test edits (02):
   - §3 mapping for the 8 B/B-mod files (constants targets).
   - §5 rework of the 4 PATH files (glob/`inspect.getsource` approach) — at
     this stage all symbols still live in `service.py`, so the merged-lookup
     approach must already pass.
   - `test_llm_schemas.py`: `_build_regeneration_prompt` →
     `prompting.build_regeneration_prompt`.
   - `test_prefetch_target_status.py` stays untouched until stage 4 (its
     statics move with `work_state.py`) — statics not yet moved must remain
     on the service; §4.3 of 01 moves only what it lists.
6. Sanity: `rg -n "getLogger\(__name__\)" src/yki/core/prefetch/` → empty;
   `rg -n '"yki\.core\.prefetch\.[A-Z_]+"' tests/` → empty (all constant
   string targets re-aimed).
7. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 1 — package skeleton, constants/models/support/prompting`.

## Stage 2 — Executor extraction

1. Create `sequential_executor.py`: move `_SequentialTargetExecutor` +
   `_DeletedCardRegenerationTargetExecutor`, renamed
   `SequentialTargetExecutor` / `DeletedCardRegenerationTargetExecutor`.
   Create `batch_executor.py`: move `_PreparedBatchTargetExecutor` →
   `PreparedBatchTargetExecutor`. Both keep the `svc` constructor parameter
   for now (typed via `TYPE_CHECKING` import of the service).
2. Re-point construction sites in `service.py`
   (`_run_stage_recoverable_attempt`, `_regenerate_deleted_card`,
   `_batch_top_up_phase_body`, `_evaluate_batch_results_with_executor`,
   `_build_isolated_evaluated_batch_executor`, recovery paths).
3. `__init__.py`: replace the temporary underscored re-exports with
   `SequentialTargetExecutor`, `PreparedBatchTargetExecutor` (public names
   only, per 01 §4.24).
4. Test edits: `test_prefetch_quality_events.py` (imports + constructor
   calls, public names); `test_prefetch_architecture_guards.py` and
   `test_prefetch_batch_executor.py` guarded-name strings
   (`_SequentialTargetExecutor`→`SequentialTargetExecutor`,
   `_PreparedBatchTargetExecutor`→`PreparedBatchTargetExecutor`).
5. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 2 — executors into own modules, public names`.

## Stage 3 — Observability + context hints

1. Create `observability.py` (01 §4.6): `StageObservability` class + module
   fns. The token-budget clearing inside `finish_observability_run` calls a
   registry handle — until stage 4 the registry does not exist yet, so pass
   a small callable (`clear_budget_bumps: Callable[[int], None]`) bound to
   the service's existing dict logic; stage 4 swaps it for
   `TokenBudgetRegistry`. Wire on the facade as `self._observability`.
2. Create `context_hints.py` (01 §4.5): `ContextHintBuilder`, wired as
   `self._hints`.
3. Re-point every internal caller (`service.py` and both executor modules,
   e.g. `svc._format_stage_log_message` → `observability.format_stage_log_message`,
   `svc._build_context_hints` → `svc._hints.build_context_hints`).
4. Test edits (02 §4): `test_prefetch_logging.py`,
   `test_prefetch_provider_detection.py`, `test_batch_job_tracking.py`
   (only the `_finish_observability_run` reference — the token-budget refs
   move at stage 4), `test_prefetch_observability_guard.py` (guard strings
   for `_create_observability_run` → `_observability.create_observability_run`).
5. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 3 — observability and context hints collaborators`.

## Stage 4 — Stage checkpoint engine + work state

The riskiest stage; the engine is the funnel for every LLM call.

1. Create `checkpoints.py` (01 §4.7): `TokenBudgetRegistry` (owns the dict,
   the contextvar, register/clear) + `StageCheckpointEngine`
   (`execute_stage_checkpoint`, `llm_generate`,
   `ensure_checkpoint_batch_job_id`, `decode_stage_request_keys`,
   `maybe_run_stage_checkpoint_hook`, both `recover_generated_unit*`
   helpers, `_CHECKPOINT_SCHEMA_MAP`, `TStageOutput`). Facade attr:
   `self._checkpoints`; the hook kwarg `stage_checkpoint_hook` from the
   service constructor is passed through.
2. Create `work_state.py` (01 §4.8): `RunWorkState` + module fns/consts.
   Facade attr: `self._work_state`.
3. Re-point all callers: remaining service subsystems, both executors
   (`self._svc._execute_stage_checkpoint` →
   `self._svc._checkpoints.execute_stage_checkpoint`, etc.), observability's
   budget-clear callable → `TokenBudgetRegistry`.
4. Test edits (02 §4): `test_batch_job_tracking.py` (token-budget registry),
   `test_prefetch_recovery_checkpoint_events_integration.py`
   (`accumulated_retry_stats` new patch target
   `yki.core.prefetch.checkpoints.accumulated_retry_stats`; engine method
   re-aims), `test_prefetch_target_status.py` (work_state module fns),
   `test_prefetch_recovery_target_work_integration.py` (partial:
   `_execute_stage_checkpoint`, `_load_run_context`,
   `_update_run_from_target_result`), `test_prefetch_buffer_integration.py`,
   `test_prefetch_batch_tracking_integration.py`, `test_llm_trace_capture.py`
   (checkpoint/llm_generate refs), `test_prefetch_lemma_defer_contract.py`
   (checkpoint refs only; lemma refs at stage 5),
   `test_prefetch_lease_lifecycle_integration.py`
   (`mint_run_lease_owner` → `_work_state`).
5. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 4 — stage checkpoint engine and run/work state`.

## Stage 5 — Content pipelines: lemma forms, targets, topic seeds

1. Create `lemma_forms.py` (01 §4.9): `LemmaFormPipeline` incl. the
   `LemmaStageExecutor` protocol methods and the two caches. Every
   `executor=self` passed to `self._lemma_driver.*` becomes
   `executor=self._lemma_forms`. Facade attr: `self._lemma_forms`.
   Remove `execute_resolve_type` / `execute_validate_or_generate` from the
   service (no production caller remains; no test imports them directly).
2. Create `targets.py` (01 §4.11): `TargetPlanner`, facade `self._targets`.
3. Create `topic_seeds.py` (01 §4.10): `TopicSeedExpander`, facade
   `self._topic_seeds`. Note `normalize_topic_seed_lemmas` becomes a module
   fn here.
4. Re-point callers (top-up round, recovery, executors, batch phase).
5. Test edits (02 §4): `test_prefetch_form_plan_integration.py`,
   `test_prefetch_form_plan_normalization.py`,
   `test_prefetch_lemma_defer_contract.py` (lemma refs),
   `test_prefetch_topic_seeds_integration.py`,
   `test_prefetch_observability_guard.py` (`_expand_ranked_pool_batch*`
   strings), `test_llm_trace_capture.py` (lemma/topic refs),
   `test_prefetch_recovery_target_work_integration.py` (`select_target`),
   `test_prefetch_shared_batch_integration.py` (`select_target`),
   `test_prefetch_batch_tracking_integration.py` (`resolve_lemma_type`).
6. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 5 — lemma-form, target-planning, topic-seed collaborators`.

## Stage 6 — Validated-unit generator

1. Create `units.py` (01 §4.12): `ValidatedUnitGenerator`
   (`generate_validated_unit_for_target`, `collect_phrase_conflict_issues`).
   Facade attr: `self._units`.
2. Re-point callers: sequential executor (`_run_llm_validation` etc. use the
   phrase-conflict collector), batch executor live-fallback
   (`svc._generate_validated_unit_for_target` →
   `svc._units.generate_validated_unit_for_target`).
3. Test edits: `test_prefetch_quality_events.py` (unit-generator refs +
   instance patch), `test_llm_trace_capture.py` (same).
4. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 6 — sequential validated-unit generator`.

## Stage 7 — Batch processing

1. Create `batch_results.py` (01 §4.15): `BatchResultProcessor` + module fns;
   owns `_batch_output_missing_counts`. Facade attr: `self._batch_results`.
2. Create `batch_rounds.py` (01 §4.16): `BatchTopUpRunner`. Facade attr:
   `self._batch_rounds`.
3. Re-point callers: service top-up phase, recovery paths (still in
   `service.py` until stage 8 — they call `self._batch_results.*` /
   `self._batch_rounds.*` now), executors.
4. Test edits (02 §4): `test_prefetch_shared_batch_integration.py`
   (batch phase refs), `test_prefetch_batch_parallel_driver_integration.py`,
   `test_prefetch_batch_evaluation_isolation.py`,
   `test_prefetch_download_retries.py`, `test_prefetch_quality_events.py`
   (`build_checkpoint_prepared_candidates`, `evaluate_batch_results*`),
   `test_prefetch_active_pair_integration.py` (`evaluate_batch_results`),
   `test_prefetch_batch_executor.py` guard string
   (`_batch_top_up_phase_body`→`batch_top_up_phase_body`).
5. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 7 — batch result processing and batch rounds`.

## Stage 8 — Recovery family

1. Create `live_runs.py` (01 §4.17): `LiveRunTracker`; facade
   `self._live_runs`. Re-point every `_mark_run_*`/`_track_*`/
   `_is_run_live_locally` caller.
2. Create `stage_rounds.py` (01 §4.18): `LiveStageRoundRunner`
   (`run_stage_recoverable_attempt`); facade `self._stage_rounds`.
3. Create `batch_recovery.py` (01 §4.19): `BatchJobRecovery`
   (`recover_single_batch_job`, `resume_finalizing_top_up_round`); facade
   `self._batch_recovery`.
4. Create `recovery.py` (01 §4.20): `RecoveryService` (all scans/reconcile/
   orphan/stage-run recovery); facade `self._recovery`. The `_recovery_loop`
   in `service.py` now only schedules `self._recovery.recover_inflight_runs_once`.
5. Test edits (02 §4): `test_prefetch_batch_locally_live_integration.py`,
   `test_prefetch_batch_orphan_recovery_integration.py`,
   `test_prefetch_batch_recovery_integration.py`,
   `test_prefetch_batch_finalizing_integration.py`,
   `test_prefetch_recovery_integration.py`,
   `test_prefetch_recovery_download_integration.py`,
   `test_prefetch_recovery_target_work_integration.py`
   (`run_stage_recoverable_attempt`, `recover_*`),
   `test_prefetch_lease_lifecycle_integration.py` (parametrized
   (collab, method) pairs), `test_prefetch_active_pair_integration.py`
   (recovery refs), `test_prefetch_batch_tracking_integration.py`
   (`reconcile_checkpoint_batch_jobs_once`), `test_prefetch_batch_executor.py`
   guard string (`_resume_finalizing_top_up_round`→`resume_finalizing_top_up_round`),
   `test_prefetch_topic_seeds_integration.py` (`recover_orphan_runs_once`).
6. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 8 — recovery, batch recovery, live-run tracking, stage rounds`.

## Stage 9 — Orchestration + facade slim-down

1. Create `topup.py` (01 §4.22): `PairRegistry` + `TopUpCoordinator`; facade
   attrs `self._pairs`, `self._topup`. Create `deleted_cards.py` (01 §4.21):
   `DeletedCardRegenerator`; facade `self._regen`.
2. Introduce `PrefetchLifecycle` in `service.py` (01 §3): move `_tasks`,
   `_closing`, `_recovery_ready`, `_ensure_background_task`,
   `_cancel_background_task`, `_on_task_done` into it; inject into every
   collaborator that reads them. Introduce `PrefetchTuning` wiring if not
   done at stage 1.
3. Narrow the executor constructors (01 §4.13/4.14): replace the `svc`
   parameter with the explicit collaborator handles; update the executor
   factory call sites (`stage_rounds`, `deleted_cards`, `batch_rounds`,
   `recovery`).
4. `service.py` after this stage contains only 01 §4.23. Assert no leftover
   business methods: `rg -n "async def _" src/yki/core/prefetch/service.py`
   should list only the loop bodies and lease-release helpers named in 01
   §4.23.
5. Test edits (02 §4): `test_prefetch_active_pair_integration.py`,
   `test_db_shared_pool_integration.py`, `test_prefetch_deleted_card_integration.py`,
   `test_prefetch_active_topic_sync.py`, `test_shutdown_behavior.py`
   (`_lifecycle.tasks`), `test_prefetch_batch_orphan_recovery_integration.py`
   (`_lifecycle.closing/recovery_ready`, `_topup.*`), all remaining
   `_top_up_round`→`_topup.top_up_round` references (grep-driven:
   `rg -n "_top_up_round|_top_up\b" tests/`), `test_prefetch_quality_events.py`
   + `test_prefetch_pipeline_live.py` (edit only; `_topup` re-aim),
   executor-construction kwargs in `test_prefetch_quality_events.py` per the
   narrowed constructors.
6. Verification block; update the integrated execution record; commit:
   `refactor(prefetch): stage 9 — top-up coordinator, deleted-card regenerator, slim facade`.

## Stage 10 — Documentation, guards, final verification

1. `AGENTS.md`:
   - §4 project-structure tree: reflect `src/yki/core/prefetch/` as a package
     (one line, keep the tree style).
   - §19 "Prefetch Pipeline" timeout table: update every
     `src/yki/core/prefetch.py:<line>` location to the new
     `src/yki/core/prefetch/<module>.py:<line>` (constants live in
     `constants.py`; the `asyncio.wait_for` sites live in `topup.py` /
     `service.py`). Re-derive exact line numbers from the final tree.
2. Guard tests final pass: re-run the 4 PATH files' logic against the final
   layout; confirm every guarded symbol name matches its final (renamed)
   form.
3. Full verification block + coverage sanity:
   `.venv/bin/python -m pytest tests/unit tests/integration -n 16 --dist=load --cov=yki --cov-branch --cov-report=term-missing`
   — compare `yki.core.prefetch.*` aggregate coverage against the stage-0
   baseline (allow small drift from line moves; investigate drops > 1 pp).
4. Repo-wide sweeps:
   - `rg -n "core/prefetch\.py" src tests Makefile pyproject.toml AGENTS.md` →
     hits only in historical `plans/` docs;
   - `rg -n "from yki.core.prefetch import" src/` → only
     `PrefetchBufferService` in `app.py`/`handlers.py`;
   - `git diff main --stat -- src/yki/bot/` → empty;
   - `wc -l src/yki/core/prefetch/*.py` → every module ≤ 1,800 lines.
5. Update this file's execution record to "all stages complete"; commit:
   `refactor(prefetch): stage 10 — docs, guards, final verification`.
6. **Optional, operator-gated:** propose (do not run) a single cheap live
   smoke nodeid (e.g. one Korp-free prefetch nodeid from
   `tests/live/test_prefetch_pipeline_live.py`) and wait for explicit
   operator approval per `LIVE_TEST_CONTRACT.md` before any live execution.

## Stage 11 — Post-Split Review Fixes

Review finding: production modules inside `src/yki/core/prefetch/` still used
package-root submodule imports such as `from yki.core.prefetch import support`.
Those imports work in Python, but they violate the import-DAG rule in
`01-target-architecture.md` and make package initialization depend on the root
facade being partially initialized.

Execution steps:

1. Replace internal package-root submodule imports with concrete submodule
   imports, e.g. `import yki.core.prefetch.support as support` and
   `import yki.core.prefetch.constants as constants`.
2. Verify `rg -n "from yki\.core\.prefetch import" src/yki/core/prefetch`
   returns no hits.
3. Verify `from yki.core.prefetch import PrefetchBufferService` and direct
   collaborator imports still resolve.
4. Re-run focused architecture/import checks and the standard offline gates.

Status: done in post-split review. No behavior changes.

## Integrated Execution Record

Branch: `refactor/prefetch-package-split` from `main` at `385d3db`.

Stage-0 baseline on 2026-07-09:

| Suite | Command | Result |
|-------|---------|--------|
| Unit | `pytest tests/unit -x -v` | 810 passed |
| Integration | `pytest tests/integration -x -v -n 16 --dist=load` | 446 passed |
| Live collect only | `pytest tests/live --collect-only -q` | 19 collected, not executed |
| Lint | `ruff check src/ tests/` | clean |

Stage results:

| Stage | Result | Verification |
|-------|--------|--------------|
| 1 | Package conversion plus `constants`, `models`, `support`, `prompting`; guards re-aimed to package sources. Extra fixes: `test_prefetch_form_plan_integration.py` and live-infra path scan. | 810 unit, 446 integration, lint clean, 19 live collected |
| 2 | Extracted public executors into `sequential_executor.py` and `batch_executor.py`; service call sites and test imports re-aimed. | 810 unit, 446 integration, lint clean, 19 live collected |
| 3 | Extracted `StageObservability` and `ContextHintBuilder`. Extra fixes: transport-label and observability guard re-aims. | 810 unit, 446 integration, lint clean, 19 live collected |
| 4 | Extracted `TokenBudgetRegistry`, `StageCheckpointEngine`, and `RunWorkState`; injected deferred batch-result hooks to avoid upward imports. Extra fixes: string monkeypatch targets and completion-barrier guards. | 810 unit, 446 integration, lint clean, 19 live collected |
| 5 | Extracted `LemmaFormPipeline`, `TopicSeedExpander`, and `TargetPlanner`. Extra fixes: protocol methods without leading underscores and topic-seed normalization guards. | 810 unit, 446 integration, lint clean, 19 live collected |
| 6 | Extracted `ValidatedUnitGenerator`; re-pointed phrase-conflict collectors and live fallback calls. | 810 unit, 446 integration, lint clean, 19 live collected |
| 7 | Extracted `BatchResultProcessor` and `BatchTopUpRunner`. Found/fixed during execution: executor construction needed the service dependency set, and import-copy overrun had introduced spurious partial class blocks. | 810 unit, 446 integration, lint clean, 19 live collected |
| 8 | Extracted live-run tracking, stage-round runner, batch recovery, and recovery service. Plan gap fixed: `RecoveryService` needed `checkpoints` for checkpoint reconciliation. | 810 unit, 446 integration, lint clean, 19 live collected |
| 9 | Extracted lifecycle, pair/top-up orchestration, deleted-card regeneration, and narrowed executor constructors. Result: no `self._svc` back-pointer remains; `service.py` became the composition-root facade. | 810 unit, 446 integration, lint clean, 19 live collected |
| 10 | Updated docs/guards, ran final sweeps, and confirmed package layout. Final offline run: 1256 passed; package coverage sanity over offline suite was 84%; live tests were collect-only. | 810 unit, 446 integration, 1256 full offline, lint clean, 19 live collected |
| 11 | Post-split review removed internal package-root submodule imports and documented the completed execution record in the plan. | 810 unit, 446 integration, focused guards 39 passed, ruff clean, 19 live collected, no runtime import cycles |

Final structural snapshot after stage 10: `src/yki/core/prefetch.py` no longer
exists; `src/yki/core/prefetch/` is a 24-file package; every module is under
1,800 lines; `PrefetchBufferService` is 557 lines and contains only wiring,
lifecycle, public facade methods, loop bodies, and lease-release helpers.

## Risk notes

- **Stage 4 is the highest-risk stage** (`execute_stage_checkpoint` funnels
  every durable LLM attempt and owns the single-submit invariant, the
  `BATCH_JOB_SUBMITTED_HOOK` closure, and the token-budget contextvar). Move
  it in one piece; do not restructure its body.
- The near-duplicate pair `recover_single_batch_job` /
  `resume_finalizing_top_up_round` must stay in lockstep — moving them into
  one module (`batch_recovery.py`) is deliberate. Do not deduplicate them in
  this plan; that is a possible follow-up refactoring with its own tests.
- The frozen-snapshot isolation contract
  (`freeze/thaw_string_set_snapshot` + `BatchTargetExecutorSeed`) crosses
  `support.py` / `models.py` / `batch_rounds.py`; verify
  `test_prefetch_batch_evaluation_isolation.py` after stages 1, 2, and 7.
- If any stage uncovers an import cycle not anticipated by the DAG (01 §5),
  resolve it with a `TYPE_CHECKING` import or by passing an already-built
  instance through a constructor — never with a runtime import inside the
  package pointing "upward".
