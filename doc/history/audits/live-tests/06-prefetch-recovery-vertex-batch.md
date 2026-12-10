# Stage 6. Live Tests for Prefetch Recovery / Vertex Batch

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review Date: 2026-06-30.

Tests were not run. The review was conducted by reading contracts, the live test,
fixtures, and production code for the recovery/batch path.

Reviewed:

- `LIVE_TEST_CONTRACT.md`: `LT2`, `LT5`, `LT30`-`LT31`, `LT37`;
- `PREFETCH_CONTRACT.md`: `P15`-`P27`, `P28`-`P43a`, `P49`-`P66`;
- `STORAGE_CONTRACT.md`: `S28`-`S32`, `S35`;
- `OBSERVABILITY_CONTRACT.md`: `C6`, `C23`, `C26`, `C30`, `C31`,
  `C35`-`C37`;
- `tests/live/test_prefetch_pipeline_live.py`;
- `tests/live/conftest.py`;
- production paths:
  `src/yki/core/prefetch.py`,
  `src/yki/db/service_repo.py`,
  `src/yki/prefetch_state.py`,
  `src/yki/llm/client.py`,
  `src/yki/llm/batch_collector.py`,
  `src/yki/bot/app.py`;
- offline anchors:
  `tests/integration/test_prefetch_batch_recovery_integration.py`,
  `tests/integration/test_prefetch_batch_tracking_integration.py`,
  `tests/integration/test_prefetch_recovery_integration.py`,
  `tests/unit/test_batch_poll_crash_interceptor.py`.

## Findings

### High Importance. Live Recovery Wrapper Disables Startup Reconciliation

`LT5` requires Google-only recovery through real Vertex Batch resume, while `P52` and
`C30` require that startup reconciliation checks unresolved checkpoint
batch jobs in Vertex before orphan-run decisions.

In production, `PrefetchBufferService` receives a real `GoogleLLMClient`
(`src/yki/bot/app.py:224-282`). This client supports:

- `check_batch_job_state()` (`src/yki/llm/client.py:2007-2022`);
- `cancel_batch_job()` (`src/yki/llm/client.py:2024-2036`);
- `resume_batch_job()` (`src/yki/llm/client.py:2037-2049`).

The live fixture returns `_LiveGoogleOnlineDefaultLLM`, which delegates
`create_batch_collector()`, `resume_batch_job()`, and `generate()`, but does not
delegate `check_batch_job_state()` / `cancel_batch_job()`
(`tests/live/conftest.py:54-123`). The recovery test additionally wraps it
in `_BatchOnlySpyLLM`, which also logs/delegates only
`resume_batch_job()` and `generate()` (`tests/live/test_prefetch_pipeline_live.py:168-223`).

Because of this, `_reconcile_checkpoint_batch_jobs_once()` immediately exits on
`hasattr(self._llm, "check_batch_job_state")`
(`src/yki/core/prefetch.py:2385-2402`). In the live recovery test, the real Vertex job
is not checked by the reconciliation phase at all. The test still proceeds through
`_recover_orphan_runs_once()` and `_execute_stage_checkpoint()` using
`request_keys_json`, so the real `resume_batch_job()` is indeed called,
but the contract branch `P52`/`C30` remains unverified live.

What this means: the test usefully verifies Path B resume, but does not verify
the full production form of restart recovery. It will not catch live-only drift in
`check_batch_job_state()`, pre-reconciled `checkpoint_completed` handling,
alive-job deferral, and best-effort cancellation after DB tracking failure.

### Medium/High Importance. Five Crash Windows Claimed, Only One Covered Live

The docstring states that crash cases cover 5 batch stages:
`lemma_type_resolve`, `lemma_forms_generate`, `lemma_forms_validate`,
`unit_generate`, `unit_validate`
(`tests/live/test_prefetch_pipeline_live.py:736-742`).

The actual `crash_cases` contains only:

- `{"name": "lemma_type", "crash_on_call": 3}`
  (`tests/live/test_prefetch_pipeline_live.py:772-774`).

This is consciously explained by a comment about the cost of a full pipeline
(`tests/live/test_prefetch_pipeline_live.py:758-771`), but the name and docstring
overpromise. The current live case crashes on the first batch-poll inside
`top_up_live_stage`, before the `target_work` unit generation/validation finalization
layers. It mainly proves restart recovery for active `lemma_work`
(`resolving_type`) and subsequent pipeline completion.

Crash windows for `lemma_forms_generate`, `lemma_forms_validate`,
`unit_generate`, and `unit_validate` remain offline-covered but not live-covered.
This is especially important for target-work statuses from `P17` and `prefetch_state.py`
(`reserved`, `unit_generating`, `unit_generated`, `unit_validating`,
`accepted`, `finalizing`; `src/yki/prefetch_state.py:97-123`).

### Medium Importance. Single-Submit and Batch-Job Lifecycle Assertions Are Weak

The test verifies that after a crash there is a submitted `stage_call` with
`vertex_job_name` in `request_keys_json`
(`tests/live/test_prefetch_pipeline_live.py:834-862`), and after recovery:

- the run is completed (`tests/live/test_prefetch_pipeline_live.py:948-954`);
- succeeded stage calls have `actual_transport == "batch"` and `trace_id`
  (`tests/live/test_prefetch_pipeline_live.py:956-966`);
- there is at least one `recovery_resumed` event
  (`tests/live/test_prefetch_pipeline_live.py:968-979`);
- `resume_batch_job()` was called at least once
  (`tests/live/test_prefetch_pipeline_live.py:1005-1008`).

But it does not record the original `vertex_job_name` of the crashed stage and does not compare it with
`spy_llm.resume_log`. It also does not check:

- that exactly one `prefetch_batch_jobs` row exists for the crashed stage attempt;
- that the original row transitioned from `checkpoint_submitted` to `checkpoint_completed`;
- that no second Vertex job appeared for the same `stage_key + attempt_no`;
- that `stage_call.batch_job_id` points exactly to the original batch row;
- that `request_keys_json` was not cleared before the terminal Vertex state;
- that `prefetch_lemma_work` became `ready` and `prefetch_run_targets` completed
  as `saved` for the recovered run.

These boundaries protect `P37`-`P43`, `P54`-`P56`, `P65`-`P66`, and `S30`.
Offline tests cover many details, but the live test is currently weaker than its
claimed value as a real-provider acceptance for the single-submit boundary.

### Medium Importance. Crash Stage Selection Fragilely Depends on Global Poll Number

The crash trigger counts all calls to `BatchLLMCollector.poll_and_download()` and
crashes on the third call (`tests/live/test_prefetch_pipeline_live.py:124-165`,
`tests/live/test_prefetch_pipeline_live.py:758-774`). The comment suggests:

- poll #1: `topic_seeds_generate`;
- poll #2: `topic_seeds_validate`;
- poll #3: first `lemma_type_resolve`.

After the crash, the test checks `run_kind == top_up_live_stage`, but does not verify that
the submitted stage is indeed `lemma_type_resolve:*` with schema
`LemmaTypeOutput` (`tests/live/test_prefetch_pipeline_live.py:837-862`).

If the topic-seed flow, Korp enrichment, retry count, or prompt pipeline change
such that the third poll becomes a different stage inside `top_up_live_stage`, the test may
remain green as a general recovery smoke test but stop proving the `lemma_type` case.
If the third poll remains before the stage-run boundary, the test will fail
earlier, but the reason will appear as a recovery failure.

### Medium Importance. Comment/Helper for Crash DB State Is Outdated

`_simulate_process_crash_db_state()` is described as a safety helper to revert
batch jobs to the state of a real SIGKILL
(`tests/live/test_prefetch_pipeline_live.py:237-255`). In the current production code,
`_SimulatedStageCrash` inherits from `BaseException`, while
`_execute_stage_checkpoint()` catches only `asyncio.CancelledError` and
`Exception`; `BaseException` does not enter the branch that marks batch jobs as
`checkpoint_failed` (`src/yki/core/prefetch.py:5992-6111`). Therefore, in the
current live case, the helper is usually a no-op.

At the same time, the raw SQL helper resets only rows with `status = 'failed'`
(`tests/live/test_prefetch_pipeline_live.py:248-252`), although checkpoint-domain
statuses in `ServiceRepo` are distributed between recoverable/terminal sets
(`submitted`, `checkpoint_completed`, `checkpoint_failed`, `submit_failed` in
`src/yki/db/service_repo.py:32-37`) and a separate unresolved-checkpoint query
(`checkpoint_submitted` in `src/yki/db/service_repo.py:1007-1023`). If the safety
path ever needs to fix `checkpoint_failed` without `finished_at`,
the current SQL will not touch it.

This does not break the current single case, but the comment is misleading when
analyzing live failure artifacts.

### Low/Medium Importance. Observability Is Checked Broadly but Not Specifically for Recovered Stage

`_assert_observability_populated()` iterates over all completed runs and checks
for the presence of stage calls, trace ids, and state transitions
(`tests/live/test_prefetch_pipeline_live.py:299-369`). In the recovery test,
`expect_recovery=False` because the topic-seed observability run legitimately has no
recovery events (`tests/live/test_prefetch_pipeline_live.py:1010-1020`).
The specific recovered run is checked separately only for the presence of at least one
`recovery_resumed` event.

This is sufficient for smoke-level `C6` trace linkage, but weak for `C26`:

- the order of `recovery_resumed` before succeeding
  `state_transition` is not checked;
- the `stage_call_id` / `trace_id` of the event specifically for the crashed stage is not checked;
- `transport == "batch"` in `extra_json` is not checked;
- absence of extraneous `stage_call_error` / token-limit events after
  successful resume is not checked.

Offline coverage for `C26` exists, but the live test is not a strict acceptance
check of observability semantics recovery.

## What the Test Actually Covers

`test_live_prefetch_batch_recovery_full_flow` currently proves:

- Google-only live path, because OpenAI provider is skipped
  (`tests/live/test_prefetch_pipeline_live.py:744-745`);
- sequential/stage-resumable path without shared `batch_collector`
  (`tests/live/test_prefetch_pipeline_live.py:789-795`), which corresponds to
  `LT5`;
- topic seed generation + Korp enrichment + stage-run generation on a real
  provider up to the crash point;
- durable `stage_call` with `status="submitted"` and `vertex_job_name` in
  `request_keys_json` after simulated crash;
- restart-like recovery through a new `PrefetchBufferService` instance and
  `service2.start()` (`tests/live/test_prefetch_pipeline_live.py:890-916`);
- real `resume_batch_job()` called at least once;
- after recovery, a usable shared card is created, there is B2 form plan meta, the run
  is completed, succeeded stage calls have batch transport and trace ids;
- trace ids from `service.sqlite` resolve in live `llm_trace.sqlite`.

## Where It Diverges from Runtime Flow

- Production receives a real `GoogleLLMClient` with `check_batch_job_state()` and
  `cancel_batch_job()`, but live wrappers hide these methods. Therefore, startup
  reconciliation in the live recovery test does not match runtime.
- Phase 1 launches the private `_top_up_round()` directly, without
  `PrefetchBufferService.start()`, active-pair sync, and user settings. For
  controlled crash this is acceptable, but it is no longer the full background runtime path.
- Phase 2 uses `service2.start()`, but recovery happens through
  orphan recovery, not through active-pair top-up: the test lacks user settings
  that would make the pair active. This isolates recovery well but does not
  prove interaction of active-pair sync with prior-process orphan run.
- The test deliberately does not use the shared multi-card `top_up_round` batch path.
  It does not cover recovery/finalization for main shared batch jobs; this
  remains for offline tests.

## Questions Before Fixes

- Should the `LT5` live test necessarily verify startup reconciliation
  (`check_batch_job_state`) or only the real `resume_batch_job()` Path B? If
  the former, live wrappers should delegate and log `check_batch_job_state`.
- Should we keep one expensive `lemma_type` case as the minimal live acceptance, and
  narrow the docstring/name, or add separate opt-in nodeids for
  `unit_generate` / `unit_validate` crash windows?
- Is a live assertion needed to prevent duplicate Vertex jobs for crashed
  `stage_key + attempt_no`, or is the offline single-submit matrix sufficient?
- Should `_simulate_process_crash_db_state()` be kept as a raw SQL helper,
  if the current `BaseException` crash naturally leaves `checkpoint_submitted`?

## Preliminary Fix Plan

Without changing product behavior, the minimal safe set would look like:

- delegate `check_batch_job_state()` and `cancel_batch_job()` through live
  wrappers, and teach `_BatchOnlySpyLLM` to log `check_batch_job_state`;
- in the recovery live test, save the crashed `stage_key`, `batch_job_id`, and
  `vertex_job_name` immediately after Phase 1;
- assert that the crashed stage matches the expected `lemma_type_resolve:*` /
  `LemmaTypeOutput`;
- after recovery, assert that the original `vertex_job_name` is in `resume_log`,
  the batch row became `checkpoint_completed`, and no second real Vertex job was created
  for this `stage_key + attempt_no`;
- update the docstring: either honestly name one `lemma_type` crash window, or
  move additional expensive stages to separate explicit opt-in parameters.
