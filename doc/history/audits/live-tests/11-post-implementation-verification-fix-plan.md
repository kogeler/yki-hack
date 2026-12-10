# Plan 11. Verification of the completed implementation pass and fixing new findings

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Verification date: 2026-07-08. Live tests were not run (code reading only,
git diffs, `pytest --collect-only`, selective offline runs, ruff).

What was checked:

1. Correctness of fixes from stages 1-10 of the `10-live-tests-fix-implementation-plan.md`
   (commits `248ecc5`..`e054bc4`, `98c2cd9`) against their acceptance criteria.
2. Completeness of the original review (reports `01`-`09`): classes of issues not covered by the review,
   and findings from matrix `08` that did not make it into plan 10.
3. Drift after production fixes `7b84af9` (FF01-FF04 from `plans/review-01/`),
   applied on 2026-07-07 — AFTER the last full green live run
   (2026-07-02, recorded in `LIVE_TEST_CONTRACT.md`). Current production code
   is not confirmed by a live run.

## Verification summary (brief)

Confirmed completed: session-safe env scrub, token-limit guard on scope
`yki`, per-nodeid accounting under xdist (`trylast`), fail-not-skip for
`YKI_OPENAI_API_KEY`, yield-fixtures with closing, split conftest →
`tests/live_support/`, production fix for Korp parser (`_parse_count_entries` +
timeout fallback, 22 offline tests), B2 `ostaa`/catalog, renamings
`hei`/recovery, positive-path assertions (`units_correct == 1`, cursor,
`is_presented`, validation stage spy+persisted), deterministic
`arm_on_stage` interceptor, sanitation of side effects from Telegram canary,
offline tests restore-after-restart/PTB, contract budget consistency
(19 nodeid, 111 batch jobs, ~2.5 h) with `AGENTS.md`. Changes in `7b84af9`
do not invalidate live test allowances (token-guard aligned with production markers,
AGENTS §19 matched with code constants).

Found: 9 major findings (summary) and ~20 medium/minor. All verified in code with exact file:line.
None require immediate live run for confirmation.

## Rules

- Stages 1-5 — offline only: fixes + offline tests + ruff. Do not run live.
- Stage 6 (final) — one full live run of all `tests/live`, then triage,
  fixes and rerun ONLY the fixed nodeids (operator decision; this
  is a conscious deviation from `LT33`, recorded by this plan).
- Offline pytest always with `-v`, not `-q`. Python — only `.venv/bin/python`,
  do not install anything into `.venv`.
- If a fix changes behavior described in `LIVE_TEST_CONTRACT.md` /
  `AGENTS.md` / runtime contracts — update the contract in the same stage.
- Production code fixes in this plan are limited to `src/yki/llm/client.py`
  (handling token-limit retries) and, if applicable, GCS prefix for live runs.
  Everything else is tests/infrastructure/docs.

## Findings Catalog

Format: ID — severity — file:line. Essence → Fix → Coverage → Acceptance criterion
IDs retain domain verification marking (INF/KRL/PRF/TTS/DRF — patch verification; NEW/ORC — original review omissions).

### Group A. Trust in green result (major)

**A1 (INF-2 + NEW-3) — major — `tests/live_support/llm_wrappers.py:109-115,129-133`, `tests/live_support/env.py:38-45`.**
Green-with-skips eliminated only for `YKI_OPENAI_API_KEY`. Skip paths remain:
(a) `pytest.skip` when `google_service_account_key_path is None` — with `YKI_LLM_PROVIDER=google` without key all prefetch/raw-LLM nodeids skip, Korp+TTS pass, full run (`LT3`) exits 0;
(b) `_require_explicit_live_provider` skips entire suite on empty/invalid `YKI_LLM_PROVIDER`;
(c) symmetric skip for empty `openai_api_key` in openai branch `_create_live_llm_client`.
→ Fix: convert all three paths to `pytest.fail(..., pytrace=False)` following `_require_live_openai_api_key` pattern (`env.py:101-114`).
→ Coverage: offline unit in `tests/unit/test_live_parallel_support.py` following `test_require_live_openai_api_key_fails_without_key`.
→ Criterion: any live-scope run with empty credential/provider ends non-zero; no `pytest.skip` remains in `tests/live/` for credentials. Update `LT11`/`LT12` in `LIVE_TEST_CONTRACT.md` (no-skip now for all credentials, not only OpenAI).

**A2 (INF-1) — major — `src/yki/llm/client.py:2135-2172` (resume_batch_job), `src/yki/llm/batch_collector.py` (0 occurrences of `token_limit_retries`).**
Persisted-backstop `LT35` ("token_limit_retries > 0 fails session regardless of logger-marker") blind exactly for batch-driven token-limit hits — the case it was written for: in MAX_TOKENS branch `resume_batch_job` logs marker but does not increment counter; batch_collector has no counter; merge totals (`client.py:941-962`) do not transfer retry counters of collectors. Increments exist only on online paths (`client.py:534,1188,1327,1681`).
→ Fix: increment `token_limit_retries` in token-limit branch of `resume_batch_job`; transfer retry counters in merge totals.
→ Coverage: offline unit — simulated batch-resume MAX_TOKENS yields `token_usage_totals().token_limit_retries > 0` and triggers `_fail_session_on_persisted_token_limit_retries` (`tests/live_support/telemetry.py:567-594`).
→ Criterion: batch-only token-limit hit fails live session even without caught logger-marker.

**A3 (PRF-1) — major — `tests/live/test_prefetch_pipeline_live.py:864-870` (also :274-278, :1021-1026), `src/yki/db/service_migrations.py:134`.**
Key anti-duplicate budget-assert is fictitious: uniqueness of `(stage_key, attempt_no)` within one run is guaranteed by schema `UNIQUE(run_id, stage_key, attempt_no)` — assert is unachievable false and does not catch real re-submit (second `prefetch_batch_jobs` row for same stage or bump `attempt_no` without terminal previous attempt).
→ Fix: count budget by `prefetch_batch_jobs`: no more than one row per `(run_id, stage_key)` outside explicitly resumed case; upper bound batch jobs on nodeid from recorded budget contract.
→ Coverage: live-asserts (without cost increase) + offline-guard falsifiability: on synthetic service DB with artificial duplicate assert must fail.
→ Criterion: extra Vertex submit for one stage makes nodeid red, reproducible offline.

**A4 (PRF-2) — major — `tests/live/test_prefetch_pipeline_live.py:1010-1026`.**
`test_live_prefetch_runtime_default_shared_batch_generates_cards` does not prove headline: single substantive assert is `count >= 1`. Production quietly degrades to sequential when `len(targets_with_meta) < batch_min_requests` (`src/yki/core/prefetch.py:7968-7973, 8072-8076`), and on Google sequential stage also has `actual_transport == "batch"` — test green without ever passing `_batch_top_up_phase`.
→ Fix: assert presence of completed run with `run_kind == "top_up_round"` and batch row with `request_count >= live_settings.google_batch_min_requests` (`PrefetchBatchJobRow.request_count`); optionally `count_unpresented_cards >= 3`.
→ Coverage: live (this nodeid) + offline-guard degradation path (asserts fail on degradation to sequential).
→ Criterion: nodeid red if shared multi-card batch was skipped or degraded to sequential.

**A5 (KRL-1) — major — `tests/live/test_llm_responses_live.py:389,438-441`, `tests/live_support/llm_wrappers.py:134-140`.**
Chaining-assert guaranteed to fail on OpenAI: openai branch `_create_live_llm_client` returns bare `OpenAILLMClient` without wrapper, client lacks `provider_label` attribute → `getattr(live_llm, "provider_label", "")` yields `""` → `chaining_supported == ("" == "openai")` → `True == False`. For google check passes only because chaining is absent there. Breaks opt-in OpenAI comparison run (`LT10`).
→ Fix: expectation to take from `live_settings.llm_provider`, or add `provider_label` property to both clients (then wrap/delegate in openai branch).
→ Coverage: offline unit on provider detector for both branches.
→ Criterion: assert correct for google AND openai; on openai checks `chaining_supported is True`.

**A6 (KRL-2) — medium — `tests/live/test_llm_responses_live.py:174-176,434-437`.**
Assert "validate chains on generate id" — tautology: both sides assigned from one local variable. Stage 7 criterion "chaining checked by trace/spy" not met; fixture `live_trace_db_path` exists but unused by this test.
→ Fix: for openai read recorded request payload from live trace DB (`LLMTraceRepo`) and assert `previous_response_id == generate_response_id` in validate request; for google — assert synthetic prefix id.
→ Coverage: cheap offline spy-test on wiring `previous_response_id` + live-assert without cost increase.
→ Criterion: mutation "stop passing previous_response_id" breaks test offline.

**A7 (INF-7) — minor — `tests/live/conftest.py:107-117`.**
Offline guards check helpers but not wiring: rollback of `live_settings` from `build_live_settings()` to bare `Settings(_env_file=None)` or removal of autouse `fail_live_test_on_token_limit_hit` does not break any guard, while acceptance stage 1 stops running.
→ Fix: glue-guards (pytester or `inspect.getsource`): `live_settings` calls `build_live_settings`; conftest declares autouse fixture with `_fail_on_token_limit_hits`.
→ Coverage: offline.
→ Criterion: removing scrub/guard wiring from conftest breaks offline-suite.

### Group B. Protection of live run money and time (major)

**B1 (NEW-7 + PRF-8) — major — `tests/live_support/prefetch_helpers.py:245-261`, calls `tests/live/test_prefetch_pipeline_live.py:719-723,937`.**
`_wait_for_unpresented_card` only polls `count_unpresented_cards` with 12h timeout: if run ended terminally WITHOUT card (quality-gate exhaustion, terminal stage failure), nodeid burns 12h instead of failing. Recovery-nodeid calls it in each of 5 windows → worst case ~60h, beyond `faulthandler_timeout=41400` (which only dumps traceback).
→ Fix: in loop additionally check target run status (`ServiceRepo`) and raise AssertionError on terminal status without card; per-window deadline with margin (e.g. 6h) instead of overall 12h cap.
→ Coverage: offline unit helper (fake repo: terminal run without card).
→ Criterion: helper fails within one poll interval on "run ended, 0 cards"; Timeout Inventory line (`AGENTS.md` §19) updated.

**B2 (NEW-1 + PRF-6) — major — `tests/live/test_prefetch_pipeline_live.py` (all `finally` only `service.close()`), `src/yki/core/prefetch.py:2094-2146`.**
On assert or controller kill failure in any batch-nodeid submitted Vertex job remains without consumer (kept running on Google side, consuming quota), and its GCS output is forever. `close()` intentionally does not cancel remote jobs (needed for resume); tests have no cancel or orphaned jobs enumeration. Contract closes this only before NEXT run (`LT18`).
→ Fix: try/finally helper (or fixture) per batch-driven nodeid: on non-success outcome collect all `vertex_job_name` of case via `ServiceRepo` and write to artifacts (file in `.pytest_cache/yki_live/<run_id>/`); do NOT auto-cancel (respect `LT30` evidence-before-cleanup) — cancellation remains for D3.
→ Coverage: offline unit helper on fake collector/repo.
→ Criterion: simulated failure leaves full list of orphaned `vertex_job_name` in artifacts; runbook D1 references this file.

**B3 (NEW-2) — major — `tests/live_support/env.py:76-98` + `src/yki/defaults.py:41` + `src/yki/llm/client.py:860,988-990`.**
Live tests run in production GCS bucket: default `google_batch_gcs_bucket=""` → `_derive_batch_bucket_name(project_id)` — same bucket as bot (`src/yki/bot/app.py:255-258`). Blobs never deleted (full run ≈ 111 pairs input/output blob sets); only cleanup is manual `python -m yki --cleanup-gcs`. Additionally pre-launch `vertex_batch_jobs.py cancel-active` (LT18, plan 10 template) without filter cancels production jobs of running bot in same project.
→ Fix (minimally invasive): (a) in runbook/launch template fix requirement "bot stopped" before `cancel-active` OR add `--contains` filter by display_name; (b) add post-run GCS cleanup (`--cleanup-gcs` or documented manual accumulation and cleanup) to final checklist; (c) optionally — test-only blob path prefix via allowlisted variable.
→ Coverage: offline guard: live settings do not silently override bucket (fix current solution in contract), plus docs.
→ Criterion: `LIVE_TEST_CONTRACT.md`/`AGENTS.md` explicitly record whose bucket is used, how blobs are cleaned after run, and how cancel-active separates test jobs from prod jobs.

**B4 (PRF-4) — minor — `tests/live/test_prefetch_pipeline_live.py:537-544,673`.**
Window `lemma_type` remains fragile poll-count-armed (`crash_on_call=3`), although `98c2cd9` converted other 4 windows to stage-armed. Extra confirmation-poll in topic_seed_expand shifts crash into another run: fail-fast triggers but after burned full Phase-1 (~30 min + jobs).
→ Fix: `arm_on_stage("lemma_type_resolve:", store)`, remove poll-math and special case `expected_min`.
→ Coverage: offline unit interceptor already exists (stage-armed branch).
→ Criterion: no `crash_on_call` constants remain in test; all 5 windows stage-armed.

**B5 (PRF-3) — minor — `tests/live/test_prefetch_pipeline_live.py:717-726`, `tests/live_support/prefetch_helpers.py:203-207`.**
Delegation of `check_batch_job_state` added, but `spy_llm.check_log` nowhere asserted — regression disabling startup reconciliation remains green.
→ Fix: after Phase 2 `assert len(spy_llm.check_log) >= 1` and that among checked is `crashed_vertex_job_name`.
→ Coverage: live recovery nodeid (free assert).
→ Criterion: nodeid red if Vertex state of crashed job not queried.

**B6 (PRF-5) — minor — `tests/live/test_prefetch_pipeline_live.py:624/695,760/884,560/885`.**
`store_check`, `store3`, `shared_pool` close only on success path: assert-fail leaks aiosqlite connections and triggers warnings under `PYTHONASYNCIODEBUG=1`, complicating real failure analysis.
→ Fix: per-case `try/finally` / `AsyncExitStack`.
→ Coverage: ruff + existing offline guards.
→ Criterion: every opened repo in test closes on all paths.

**B7 (TTS-1) — minor — `tests/live/test_tts_openai_live.py:163-172`.**
Cache file check by second call to `get_or_create_card_audio`: on normalization drift "hit" becomes second paid OpenAI call, failure detected only indirectly.
→ Fix: before hit call deterministic `assert cache_files[0] == service._cache_path(...)` for expected_content.
→ Coverage: live (assert only).
→ Criterion: on normalization drift test fails before extra OpenAI calls; happy path still ≤1 real TTS call per check.

### Group C. Offline coverage gaps (no live)

**C1 (DRF-1) — major — `src/yki/core/prefetch.py:3696-3709`.**
New branch `BatchEchoMismatchError` in finalization-resume (`_resume_finalizing_top_up_round`, introduced `7b84af9`/FF03) — runtime path without any coverage; only mirrored recovery branch covered (`tests/integration/test_prefetch_recovery_download_integration.py:339`).
→ Fix: offline integration mirror test: run `finalizing` + main job `succeeded` + collector throwing `BatchEchoMismatchError`.
→ Coverage: offline (`tests/integration/test_prefetch_batch_finalizing_integration.py`).
→ Criterion: exactly 1 download attempt per tick; log `stage_key=finalization_resume` + `status=echo_mismatch`; run remains `finalizing`, job `succeeded`, no terminal record. Live NOT needed (provider drift nondeterministic).

**C2 (ORC-1) — major — `src/yki/core/prefetch.py:7252,7361`.**
Contract branch `P6a` (gap < `batch_min_requests` → shared batch skipped, gap achieved sequential) not covered by any offline test: integration tests use `batch_min_requests=1` (always batch) or `=2` for other post-dedup branch (`:7968/:8072`). Matrix report 08 recommended coverage; plan 10 (Stage 6) did not include — statement "no finding out of scope" here not met.
→ Fix: offline integration: `batch_min_requests=3` (default), gap=1..2 → batch phase does not start, sequential creates cards, batch rows absent.
→ Coverage: offline (`tests/integration/test_prefetch_shared_batch_integration.py`).
→ Criterion: test fails if below-min gap goes into shared batch or not achieved by sequential.

**C3 (ORC-2) — medium — `src/yki/core/prefetch.py:11498-11507`, `src/yki/adapters/fake.py:485-539`.**
Production Korp degradation path (`_get_frequency_hint`: `except Exception` → hint `None`, prefetch continues without frequencies) not tested: `FakeKorpClient` cannot simulate errors. Matrix 08 recommended offline Korp failure degradation — no test.
→ Fix: add `FakeKorpClient.set_failure(...)` (or failing stub) + offline integration: Korp raises → prompt without frequency hints, run completes, cards created, `korp_cache` not written.
→ Coverage: offline (`tests/integration/test_prefetch_topic_seeds_integration.py`).
→ Criterion: Korp failure does not fail top-up and correctly bypasses hints.

**C4 (DRF-2 + NEW-4) — medium — `tests/live_support/llm_wrappers.py:22-93`, `tests/live_support/prefetch_helpers.py:31-86,175-242`.**
Live wrappers expose subset of feature-detected API of production client: none forward `max_output_tokens_retry_ceiling` (clamp branch FF03.4 in live dead — `getattr(..., 0)` in `prefetch.py:5253`); `_SpyLLM` (top_up, mode_variants, runtime_default) lacks `cancel_batch_job`/`check_batch_job_state` → orphan Vertex job cancellation (`prefetch.py:6051-6053`) in these nodeids silently skipped. In production llm is bare client, branches live.
→ Fix: property/`__getattr__` delegation of missing attributes in all three wrappers (spy only needed methods).
→ Coverage: offline guard "wrapper surface ⊇ names prefetch feature-detects" (list of hasattr/getattr names fixed in guard) + extend `test_spy_llm_forwards_observability_attributes`.
→ Criterion: removing delegate breaks offline guard; live code passes same branches as production.

**C5 (TTS-3) — minor — `tests/integration/test_bot_conversation_integration.py:1510-1516`.**
Restore-after-restart test does not assert identity of restored unit — any unit passes.
→ Fix: `assert restored.current_unit.target_phrase_fi == "Mitä kuuluu?"` and/or check `tts.calls[0]["content_fi"]`.
→ Coverage: offline.
→ Criterion: test fails if restored unit does not match persisted.

**C6 (PRF-7) — minor — `tests/unit/test_batch_poll_crash_interceptor.py:46-118`.**
Count-armed branch of interceptor tested with copied predicate with manual `_call_count` increment, not real patched `poll_and_download` — regression inside closure `patched()` passes offline. (If B4 count branch removed — reorient/remove test with it.)
→ Fix: mirror test via `install()` + real call to `BatchLLMCollector.poll_and_download` with sentinel.
→ Coverage: offline.
→ Criterion: breakage of branch in `patched()` breaks unit guard.

**C7 (INF-3) — minor — `tests/live/conftest.py:53-63`.**
Side effect of trylast fix: progress event `started` written after fixture setup and not written at all on setup failure — watcher loses nodeid start moment.
→ Fix: write `started` in tryfirst hook (or hookwrapper), keep baseline snapshot trylast.
→ Coverage: offline unit: setup failure → `started` present in JSONL.
→ Criterion: `started` emitted even on setup-fail; baseline still taken after fixtures.

**C8 (INF-5) — minor — `tests/live_support/telemetry.py:81-83`.**
Token-guard compares raw `logger.level`, not `getEffectiveLevel()`: with `yki`=NOTSET and effective level > ERROR (run outside runbook) markers silently lost.
→ Fix: use `getEffectiveLevel()`; set ERROR on NOTSET/above-ERROR.
→ Coverage: offline unit with root on CRITICAL.
→ Criterion: guard catches marker at any ambient logging level.

**C9 (INF-4) — minor — `tests/live_support/telemetry.py:500-503`.**
Dead fallback: `write = ... if terminal_reporter is not None else print`, but then unconditional `terminal_reporter.write_sep(...)` → `AttributeError` on `-p no:terminal`. (Flagged in review 02, plan 10 not fixed.)
→ Fix: guard on None around `write_sep` (or remove dummy fallback).
→ Coverage: offline unit with `get_plugin -> None`.
→ Criterion: summary does not fail without terminal reporter.

### Group D. Flaky risks before full run (strictness vs runtime)

**D1 (KRL-3 + NEW-6) — medium — `tests/live/test_llm_responses_live.py:187-210,261,330`.**
`_assert_topic_seed_quality` stricter than prompt and runtime: fails on any verbose lemma / duplicate / exclude leak in RAW output, which runtime silently filters (`_normalize_topic_seed_lemmas`, `src/yki/core/prefetch.py:9841-9862`); empty validated list is legal runtime retry outcome, test fails. One nondeterministic token from ~20 colors nodeid → paid reruns.
→ Fix: assert normalized list (mirror runtime normalization, extracted helper) — uniqueness/exclude/one-wordness after normalization + threshold of surviving lemmas (≥ min_accepted); raw output only soft diagnostics. Empty validated list — separate diagnosable outcome with clear message.
→ Coverage: offline unit on parity of test normalization with `_normalize_topic_seed_lemmas`; live without cost increase.
→ Criterion: test cannot fail on output runtime would accept after normalization; divergence of test and runtime normalization caught offline.

**D2 (KRL-5) — low — `tests/live/test_llm_responses_live.py:229-232`.**
Again hardcoded runtime constants: `target_count=20` while runtime `TOPIC_SEEDS_TARGET_COUNT=24` (`prefetch.py:145`), `min_accepted=8` literal. Same drift pattern that caused review 03 to find missing corpus.
→ Fix: import `TOPIC_SEEDS_TARGET_COUNT` / `TOPIC_SEEDS_MIN_ACCEPTED_COUNT` from `yki.core.prefetch`.
→ Coverage: ruff + collect.
→ Criterion: no local literals for counts in test.

**D3 (TTS-2) — minor — `tests/live/test_tts_openai_live.py:217-221`.**
Telegram canary weaker than plan (stage 8 required `duration`/`mime_type`): only `voice is not None` and `file_id` checked — Telegram mp3 parsing not proven.
→ Fix: `assert message.voice.duration >= 1`, optionally `mime_type`.
→ Coverage: live.
→ Criterion: canary fails if Telegram does not parse mp3.

### Group E. Contracts, docs, hygiene

**E1 (KRL-4) — medium (process) — `src/yki/defaults.py:15`, commit `ba6217a`.**
Undocumented production change in test commit stage 7: `DEFAULT_TEXT_MODEL "gpt-5.4" → "gpt-5.5"` (OpenAI prod model change). Nowhere recorded. Does not affect google run but requires explicit operator decision.
→ Fix: ratify by recording in this plan/contract OR revert.
→ Criterion: model change explicitly recorded as intentional (or reverted).

**E2 (INF-6 + DRF-4) — minor — `LIVE_TEST_CONTRACT.md:44,98,100`.**
Inventory drift: "both nodeids in test_tts_openai_live.py" with three collected; tier/purpose columns do not mention expensive nodeid (startup, runtime batch, Telegram delivery). Tier bullets `LT2` full.
→ Fix: refresh wording and table; optionally offline guard "contract nodeid list == `--collect-only`".
→ Criterion: each collected nodeid appears in one tier bullet; table reflects all 19 nodeids.

**E3 (DRF-3) — minor — `AGENTS.md` §8 (failure-alerter), `LIVE_TEST_CONTRACT.md` §4-5.**
Live monitoring does not catch new `echo_mismatch` outcome (FF03): on real echo format drift job forever recoverable, nodeid burns time until card-wait timeout instead of fail-fast (B1 reduces damage but signal still needed).
→ Fix: docs-only — add `echo mismatch|status=echo_mismatch` to alerter grep pattern; mention outcome in evidence checklist `LT30`-`LT33`.
→ Criterion: alerter pattern matches echo-mismatch log line.

**E4 (PRF-9) — minor — `tests/live/test_prefetch_pipeline_live.py:500`.**
Docstring of recovery test "sweeping ALL recoverable crash windows" omits that shared-batch path (`top_up_round`, dominant in prod with gap≥min) has NO live crash windows (contract `LT5` honest, docstring not).
→ Fix: one sentence in docstring naming excluded batch-path windows as explicitly as topic_seeds.
→ Criterion: docstring lists both exceptions.

**E5 (NEW-5) — minor — `tests/live/test_prefetch_pipeline_live.py:208-223`.**
Dead branch `if spy.supports_response_chaining:` in default-acceptance test (google-only, `LT3`): creates false sense of live coverage of OpenAI chaining. Plan 10 solution #2 (google-only) deliberate — but branch must be marked.
→ Fix: comment "runs only in opt-in OpenAI comparison run (LT10)".
→ Criterion: branch explicitly marked opt-in-only.

**E6 (NEW-8 + INF-8) — minor — `tests/live_support/prefetch_helpers.py:351-355`, `tests/live/test_prefetch_pipeline_live.py:582`, `tests/live_support/llm_wrappers.py:22`.**
Hygiene: branch `_assert_observability_populated(expect_recovery=True)` not called by any call-site (all 7 — `False`); `spy_llm.call_log.clear()` — result not read further; name `_LiveGoogleOnlineDefaultLLM` promises forced online transport, code is passthrough.
→ Fix: remove/use dead branch and clear(); rename class to `_LiveGooglePassthroughLLM` (fix in 3 files, guards import).
→ Coverage: existing offline guards after rename.
→ Criterion: ruff/vulture clean zone, name matches semantics.

**E7 (KRL-6) — low — `tests/live/test_korp_client_live.py:47,54` vs `src/yki/bot/app.py:229-232`.**
Live-Korp uses `timeout=60.0`, prod default 30.0. Divergence documented by comment, but canary does not prove count finishes on prod timeout (prod may always live on fallback with green canary).
→ Fix: record decision in contract (canary tests parser, not prod latency) OR add log/assert on result path.
→ Criterion: decision explicitly recorded.

## Fix Sequence

Order: first address what makes the green result unreliable (Stage 1), then
money/time protection (Stage 2), offline gaps (Stage 3), deflaking (Stage 4),
docs/hygiene (Stage 5), final live run (Stage 6). Stages 1-5 are strictly without
live runs.

### Stage 1. Trust in green: A1, A2, A3, A4, A5, A6, A7

> Status: COMPLETED (2026-07-08). Live was not run.
> - A1: `_require_explicit_live_provider`, google key path and openai key in
>   `_create_live_llm_client` (parameter renamed to
>   `fail_on_missing_credentials`) switched to `pytest.fail(..., pytrace=False)`;
>   6 new unit-guards (fail-not-skip for provider and both credentials);
>   `LT9`/`LT11`/`LT12` updated.
> - A2: `token_limit_retries` incremented in tracked-submit branch
>   `_generate_batch` and in `resume_batch_job` (+`_accumulate_retry_stats`);
>   merge `token_usage_totals()` transfers all 4 retry counters of collectors;
>   3 extended + 1 new unit test (`test_llm_google_client.py`).
> - A3: dummy asserts of uniqueness of succeeded `(stage_key, attempt_no)`
>   replaced with `_assert_no_duplicate_batch_submits` (batch rows vs persisted
>   attempts + `max_batch_jobs` from recorded budget) in all 6 batch-driven
>   nodeids (top_up 12, mode_variants 10/branch, hei 10, startup 10,
>   runtime_default 32, recovery 13/window); falsifiability proven by 4
>   offline-guards (duplicate without bump → fail, bounded retry with bump → pass,
>   budget exceeded → fail); `LT5` supplemented.
> - A4: runtime-default canary now proves shared batch: persisted
>   completed run `run_kind="top_up_round"` + batch row with
>   `request_count >= google_batch_min_requests`; degradation in sequential
>   no longer passes green.
> - A5+A6: provider taken from `live_settings.llm_provider` (no longer breaks on missing `provider_label` for openai); tautological
>   assert replaced: google — both ids with `GOOGLE_DUMMY_RESPONSE_ID_PREFIX` +
>   `chaining_supported is False`; openai — wire-proof via trace DB
>   (`_trace_has_chained_request`: `request.provider_payload.previous_response_id
>   == generate_response_id`); field `validate_previous_response_id` removed;
>   new `tests/unit/test_llm_openai_client.py` (propagation
>   of `previous_response_id` in Responses API kwargs, mirror of google test).
> - A7: 4 AST-guards on wiring conftest (`live_settings` →
>   `build_live_settings`, autouse token-limit guard, autouse session provider
>   check, `fail_on_missing_credentials=True` in `live_llm`) in
>   `tests/unit/test_live_test_infrastructure.py`.
> - Offline gate: unit 795 passed, integration 443 passed (`-n 16`), ruff
>   `src/ tests/` clean, `tests/live` collect = 19 nodeid.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_live_parallel_support.py tests/unit/test_live_test_infrastructure.py tests/unit/test_llm_google_client.py -x -v
.venv/bin/python -m pytest tests/integration/test_live_test_infrastructure.py -x -v
.venv/bin/python -m pytest tests/live --collect-only -q
.venv/bin/ruff check src/yki/llm/ tests/
```

Acceptance criteria of the stage: criteria of findings A1-A7 fulfilled offline; no
`pytest.skip` due to credentials in `tests/live*`; budget-assert falsifiability
proven by offline guard; `LIVE_TEST_CONTRACT.md` updated (`LT11`/`LT12`,
budget-assert wording in `LT5`).

### Stage 2. Money and time: B1, B2, B3, B4, B5, B6, B7

> Status: COMPLETED (2026-07-08). Live was not run.
> - B1: `_wait_for_unpresented_card` accepts `store` and fails when all
>   prefetch runs are terminal without a card longer than `TERMINAL_NO_CARD_GRACE_SEC`
>   (60 s — buffer for pause between rounds); timeout reduced 43200→21600 s
>   (`LIVE_WAIT_FOR_CARD_TIMEOUT_SEC`, 6 h per call); `store=` passed to
>   recovery (store2) and startup; 3 offline unit tests (fail-fast on terminal,
>   return on card, only timeout on active run); AGENTS §19 updated.
> - B2: `_VertexJobEvidenceRegistrar` (prefetch_helpers) + fixture
>   `vertex_job_evidence` (conftest, triggers on non-passed outcome via
>   stash `_LIVE_TEST_OUTCOME_KEY` from makereport) +
>   `telemetry.write_orphaned_vertex_jobs_evidence` →
>   `.pytest_cache/yki_live/<run_id>/orphaned_vertex_jobs/<label>.json`
>   (name/status/run_id/stage_key of each persisted job). Connected to all 6
>   batch-driven nodeids. Auto-cancel NOT done (LT30). 2 offline unit tests
>   (collection from real ServiceRepo + artifact writing); reference in acceptance
>   criteria runbook AGENTS.
> - B3: `build_live_settings` asserts `google_batch_gcs_bucket == default`
>   (ambient cannot redirect batch traffic) + unit guard; `LT18` supplemented
>   (common prod project/bucket ⇒ bot STOPPED for entire run), new `LT19a`
>   (post-run blob cleanup via `--cleanup-gcs` only when bot stopped and zero non-terminal jobs — command deletes ALL blobs); D3 in AGENTS
>   received warning, acceptance checklist — GCS cleanup step.
> - B4: window `lemma_type` switched to `arm_on_stage` — all 5 windows stage-armed;
>   `crash_on_call`/`expected_min` removed; check `checkpoint_reused` (Path A)
>   now live: expected exactly when `had_precrash_checkpoints` (previously condition
>   was dead for all cases); LT5 updated.
> - B5: after Phase 2 asserts that `spy_llm.check_log` contains
>   `crashed_vertex_job_name` (startup reconciliation P52/C30 actually requested);
>   `check_log.clear()` added in Phase 1 of each window.
> - B6: fixture `track_async_repo` (async teardown in test loop) closes
>   `store`/`store_check`/`store2`/`store3`/`shared_pool` of recovery test on all
>   outcomes; in other 5 nodeids `store.close()` added in existing
>   `finally` (previously store was never closed).
> - B7: in callback smoke before hit-call added deterministic assert
>   `cache_files[0] == service._cache_path(expected_content)` — normalization drift
>   falls before second paid OpenAI call.
> - Offline gate: unit 801 passed, integration 443 passed (`-n 16`), ruff
>   `src/ tests/ scripts/` clean (2 preexisting F541 fixed in
>   `scripts/deduplicate_catalog_forms.py`), `tests/live` collect = 19 nodeid.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_batch_poll_crash_interceptor.py tests/unit/test_live_parallel_support.py -x -v
.venv/bin/ruff check tests/live/ tests/live_support/ scripts/
```

Acceptance criteria: B1 fail-fast proven offline; B2 orphaned jobs listing in artifacts proven offline; B3 fixed in contract/AGENTS
(bucket, blob cleanup, cancel-active filtering); all 5 windows stage-armed (B4);
`check_log` assert added (B5); ruff clean.

### Stage 3. Offline gaps: C1-C9

> Status: COMPLETED (2026-07-08). Live was not run.
> - C1: `test_finalization_resume_echo_mismatch_downloads_once_and_keeps_run_finalizing`
>   (`test_prefetch_batch_finalizing_integration.py`) — mirror of recovery test:
>   2 ticks × exactly 1 download attempt, run remains `finalizing`, main job —
>   `completed`, targets — `reserved`, log `stage=finalization_resume` +
>   `status=echo_mismatch` (note: actual log marker `stage=`, not
>   `stage_key=`). Collector `_EchoMismatchDownloadCollector` added in
>   `_prefetch_recovery_support.py`.
> - C2: `test_batch_top_up_below_min_requests_skips_batch_and_fills_sequentially`
>   (`test_prefetch_shared_batch_integration.py`) — `batch_min_requests=3`,
>   gap=2 → 0 submissions in collector, no `top_up_round` run, no batch rows,
>   sequential creates both cards. Branch `P6a`
>   (`prefetch.py: needed >= _batch_min_requests`) covered for first time.
> - C3: `FakeKorpClient.set_failure()` (data configured + failure — hints
>   missing exactly due to outage) +
>   `test_top_up_survives_korp_outage_without_hints_or_cache`
>   (`test_prefetch_topic_seeds_integration.py`): Korp queried and failed,
>   prompt without frequency/example hints, card created, `korp_cache` empty.
> - C4: all three wrappers expose `max_output_tokens_retry_ceiling`
>   (clamp branch FF03.4 now live); `_SpyLLM` got
>   `check_batch_job_state`/`cancel_batch_job` (+logs) — orphaned job cancellation
>   no longer skipped in positive nodeid. AST-guard
>   `test_live_llm_wrappers_cover_feature_detected_surface` extracts
>   hasattr/getattr names from `prefetch.py`/`session.py` and requires their presence in
>   wrappers + value-forwarding test ceiling.
> - C5: restore test fixes `restored.current_unit.target_phrase_fi ==
>   "Mitä kuuluu?"` and content `tts.calls[0]`.
> - C6: count-armed branch of interceptor removed entirely (`arm()`/`crash_on_call`
>   no longer exist — B4 made it dead); unit tests rewritten to stage-armed
>   via real patched `poll_and_download` (one-shot, disarm, counter,
>   delegation if no batch row) — weakness of "predicate copy" eliminated
>   along with branch.
> - C7: `pytest_runtest_setup` switched to hookwrapper: `started` written BEFORE
>   builtin fixture setup (not lost on setup-fail), baseline snapshot —
>   after yield (trylast semantics preserved); guard
>   `test_runtest_setup_hook_is_a_wrapper` + test "started on setup failure".
> - C8: token-guard compares `getEffectiveLevel()` instead of raw `.level` —
>   ambient root-level above ERROR no longer mutes markers; unit with root on
>   CRITICAL.
> - C9: summary no longer crashes with `AttributeError` without terminalreporter
>   (`-p no:terminal`) — print fallback; unit with `get_plugin -> None`.
> - Offline gate: unit 802 passed, integration 446 passed (`-n 16`), ruff
>   `src/ tests/` clean, `tests/live` collect = 19 nodeid.

Offline testing:

```bash
.venv/bin/python -m pytest tests/integration/test_prefetch_batch_finalizing_integration.py tests/integration/test_prefetch_shared_batch_integration.py tests/integration/test_prefetch_topic_seeds_integration.py tests/integration/test_bot_conversation_integration.py::TestSessionTTS -x -v -n 8 --dist=load
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/ruff check tests/ src/
```

Acceptance criteria: criteria C1-C9; in particular — echo_mismatch
finalization test (C1), `P6a` below-min sequential test (C2), Korp degradation
test (C3), surface guard of wrappers (C4) green.

### Stage 4. Deflaking: D1, D2, D3

> Status: COMPLETED (2026-07-09). Live was not run.
> - D1: `_assert_topic_seed_quality` (local mirror with its own strictness)
>   removed; live canary judges raw output through THE runtime function
>   `PrefetchBufferService._normalize_topic_seed_lemmas` with the same parameters
>   as prod calls (generation: `exclude`, `max_count=target*2`;
>   validation: `allowed`, `exclude`, `max_count=target`) and runtime threshold
>   `>= TOPIC_SEEDS_MIN_ACCEPTED_COUNT`. Duplicate/verbose phrase, which
>   prod silently discards, no longer breaks canary; empty validated list
>   (batch reject) — separate `pytest.fail` with clear message (runtime would
>   retry — for one-shot canary this signals drift). Structural parity
>   (reuse, not mirror); 3 unit tests on normalization semantics
>   (`test_prefetch_form_plan_normalization.py`) + guard against reappearance
>   of local mirror (`test_topic_seed_live_canary_reuses_runtime_normalization`).
> - D2: literals `target_count=20`/`min_accepted=8` replaced by imports
>   `TOPIC_SEEDS_TARGET_COUNT` (24!) / `TOPIC_SEEDS_MIN_ACCEPTED_COUNT` from
>   `yki.core.prefetch` — test now requests runtime count from provider.
> - D3: Telegram canary asserts `voice.duration >= 1` (robust to PTB int→timedelta migration; PTB 22.7 checked) and `audio` in `mime_type` — proven
>   that Telegram decoded mp3, not just saved payload.
> - Offline gate: unit 806 passed, ruff clean, `tests/live` collect = 19 nodeid.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_lemma_type_resolution.py -x -v
.venv/bin/ruff check tests/live/
.venv/bin/python -m pytest tests/live --collect-only -q
```

Acceptance criteria: test normalization of topic seeds mirrors
`_normalize_topic_seed_lemmas` and is fixed by offline test; literals
counts replaced by imports; TTS canary checks `duration`.

### Stage 5. Contracts and hygiene: E1-E7

> Status: COMPLETED (2026-07-09). Live was not run.
> - E1: bump `DEFAULT_TEXT_MODEL "gpt-5.4" → "gpt-5.5"` from commit `ba6217a`
>   RATIFIED by operator as intentional (confirmed in this session);
>   desynchronized docs brought to code: `AGENTS.md` (§5 table),
>   `README.md`, `.env.example` now declare `gpt-5.5`. Mentions
>   of `gpt-5.4` in unit test traces — arbitrary labels, not defaults.
> - E2: contract: wording "both nodeids" replaced by explicit enumeration
>   (third TTS-nodeid — in expensive tier); tier columns of inventory table
>   supplemented with expensive-nodeid (startup, runtime batch, Telegram delivery);
>   raw-LLM file description brought to D1 semantics. New offline guard
>   `test_docs_reference_only_existing_live_nodeids` (LIVE_TEST_CONTRACT.md +
>   AGENTS.md): each mentioned `test_live_*` link must exist
>   (considering guard files and truncated basetemp examples).
> - E3: failure-alerter in AGENTS §8 supplemented with `status=echo_mismatch|echo mismatch`
>   + note about best-effort under `-n auto` (worker logs may not reach
>   controller log).
> - E4: docstring of recovery test explicitly names BOTH exceptions: topic_seeds
>   (not Path B) and shared-batch path `top_up_round` (zero live crash windows,
>   covered offline).
> - E5: dead google-only acceptance branch `if spy.supports_response_chaining:`
>   in top_up test marked with comment "only opt-in OpenAI comparison run
>   (LT10)" — no false coverage impression.
> - E6: `_LiveGoogleOnlineDefaultLLM` renamed to `_LiveGooglePassthroughLLM`
>   (3 files); dead branch `expect_recovery=True` removed from
>   `_assert_observability_populated` (parameter removed, 7 call-sites
>   simplified; recovery events asserted inline in recovery test);
>   unused `spy_llm.call_log.clear()` removed.
> - E7: divergence Korp `timeout=60.0` (live) vs `30.0` (prod) fixed
>   in contract (inventory line Korp): canary proves parser against
>   real format, not prod latency; prod path timeout→query.hits — offline.
> - Offline gate: unit 808 passed, integration 446 passed (`-n 16`), ruff
>   `src/ tests/` clean, `tests/live` collect = 19 nodeid.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/ruff check src/ tests/
```

Acceptance criteria: decision on E1 (gpt-5.5) explicitly fixed; inventory
contract matches `--collect-only`; alerter pattern includes
echo_mismatch; dead code removed; renaming done in all 3 files.

### Stage 6 (final). Full live run, triage, targeted rerun

> Run #1 (2026-07-09): COMPLETED. `tests/live` fully, 19 nodeid,
> `YKI_LLM_PROVIDER=google`, log `temp/live_20260709_090314_8584.log`,
> run_id `0764087527414387943fc4a263ce98de`. Result: **17 passed, 2 failed in
> 59 min**; 78 batch jobs + 1 online, 215,133 tokens, **0 token-limit
> markers/retries**, 0 residual Vertex jobs, no duplicate submits
> (new A3-asserts passed), single warning — PTB deprecation
> `voice.duration`. B2-evidence worked in battle (full list of Vertex jobs
> of failed recovery-nodeid in artifacts). Pre-checks: bot stopped, D3 clean.
>
> Triage of two failures (both — my new asserts, not prod bugs):
> - `test_live_session_tts_delivers_voice_to_telegram`:
>   `voice.duration=0` — Telegram extracts duration only from OGG/Opus;
>   for mp3 duration always 0. Assumption D3 incorrect. Fix: duration converted
>   to diagnostic comment, boundary — acceptance (voice+file_id) +
>   audio mime_type.
> - `test_live_prefetch_batch_recovery_resumes_lemma_type_stage`
>   (window `lemma_forms_generate`): `checkpoint_reused == 0` — by flow_events
>   (D6) stage-run recovery resumes state machine with failed stage and does not
>   re-execute early stages, so Path-A reuse (only emitter —
>   `_execute_stage_checkpoint`) does not trigger. Expectation B4 incorrect; block
>   replaced with precise comment, checkpoint reuse remains offline
>   (`test_prefetch_recovery_checkpoint_events_integration.py`).
> - Incidental infrastructure fix: `_summarize_report_longrepr` stored only
>   head of longrepr (locals) and lost `E`-lines — mid-run triage was blind;
>   now head + tail of errors (+2 unit tests).
>
> Offline gate of fixes: 118 guard tests passed, ruff clean, collect 19.
>
> Run #2 (rerun ONLY two fixed nodeids, operator decision):
> log `temp/live_20260709_100911_25493.log` — **2 passed in 2:27:05**. Recovery
> passed all 5 crash windows (40 batch jobs, 121,642 tokens, 0 retries);
> Telegram canary green. 0 token-limit markers, 0 residual Vertex jobs.
>
> **STAGE 6 COMPLETED (2026-07-09). Acceptance fully met:**
> - All 19 nodeids `tests/live` green (17 in run #1 + 2 fixed in
>   run #2 after fixes).
> - No skip due to credentials; 0 `LLM_TOKEN_LIMIT_*`, 0 persisted
>   `token_limit_retries` (including batch path after A2); no duplicate
>   controller/submit; artifacts (`live_latest.info`, logs, per-nodeid
>   token-usage, trace, orphan-evidence) present and interpretable.
> - Actual green-composite budget fixed in `LIVE_TEST_CONTRACT.md`
>   (table 2026-07-09): 102 batch jobs + 1 online, 288,128 tokens, ~2.5 h
>   wall-clock; caps `_assert_no_duplicate_batch_submits` hold ≥25% margin.
> - Post-run GCS blob cleanup per `LT19a` done (bot stopped,
>   non-terminal jobs — zero).
> - Final offline gate: 810 unit passed, ruff clean.
>
> Plan 11 closed: stages 1-6 completed, all verification findings fixed and
> confirmed by full live run.

Run only after green stages 1-5 and full offline gate:

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/ruff check src/ tests/
```

Order:

1. Pre-check: ensure bot stopped (B3); cleanup D2/D3 per `AGENTS.md`;
   `LIVE_NODEIDS=(tests/live)`.
2. Run per general template of plan 10 ("Live run: template for all stages") +
   hang-watcher from "Automatic watcher" section of plan 10. Provider
   `YKI_LLM_PROVIDER=google`, exported `YKI_OPENAI_API_KEY`,
   `YKI_TELEGRAM_TOKEN`/`YKI_ALLOWED_USER_IDS` (Telegram canary sends and
   deletes real message to operator). Expected budget: ~19 nodeids,
   ~111 Vertex batch jobs, ~2.5 h wall-clock (bottleneck — serial
   recovery-nodeid); on significant excess — rules of "Batch monitoring"
   plan 10.
3. One full run. After completion collect: exit code, list of failed nodeids,
   per-nodeid token-usage artifacts, progress JSONL, `prefetch_flow_events`
   for prefetch failures (D6/D7), list of orphaned Vertex jobs from B2 artifact.
4. Triage each failed nodeid per plan 10 rule: real prod bug → fix
   prod (and offline mocks), outdated/overpromising test → fix test. All
   fixes — with offline confirmation before rerun.
5. Rerun ONLY fixed nodeids in one run (operator decision,
   recorded deviation from `LT33` by this plan; blind rerun without fixes
   still forbidden — `LT32`). If fix touched common live infrastructure code
   (conftest/live_support), add one cheap smoke
   (`test_live_topic_seeds_schema[real_life]`) as infrastructure canary in rerun.
6. Repeat steps 4-5 until green status of all nodeids failed in full run.
7. Post-run: GCS blobs cleanup per B3 decision; `vertex_batch_jobs.py list` —
   no active jobs; fix actual call-budget from per-nodeid
   artifacts in `LIVE_TEST_CONTRACT.md` (if changed).

Acceptance criteria of final:

- Offline unit + integration green, ruff clean (before and after live fixes).
- All 19+ nodeids `tests/live` green under `YKI_LLM_PROVIDER=google`: each
  nodeid green either in full run or rerun after fix.
- No skip due to credentials (after A1 skip impossible — check exit path).
- 0 `LLM_TOKEN_LIMIT_HIT`/`LLM_TOKEN_LIMIT_RECOVERED`, 0 persisted
  `token_limit_retries` (including batch path — after A2 backstop really catches).
- No duplicate controller, duplicate Vertex submit (per new A3 asserts),
  unexpected active jobs and unaccounted GCS blobs after run.
- `temp/live_latest.info`, live log, token-usage and trace artifacts present
  and interpretable; B2 artifact empty (no orphaned jobs) on green run.
- Updated call-budget fixed in contract if coverage changed.

## Non-goals

- Do not add live crash windows of shared-batch path (`top_up_round`) — consciously
  offline (E4 fixes this in docstring).
- Do not add OpenAI live run in default acceptance (`LT10` unchanged);
  A5/A6 only fix correctness for future opt-in comparison run.
- Do not do auto-cancel of Vertex jobs in teardown (B2 — only evidence),
  cancellation remains manual via D3.
