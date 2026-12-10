# Stage 9. Test Structure, Redundancy, and Optimization

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-30.

Tests were not run. The review was performed by statically reading tests, contracts, and reports from stages 1-8. The numbers below were obtained by searching test definitions, not pytest collection, so they do not count parameterization as separate collected cases.

Reviewed:

- `plans/review-online-tests/08-coverage-matrix-and-change-plan.md`;
- `LIVE_TEST_CONTRACT.md`: `LT1`-`LT14`, `LT30`-`LT37`;
- live runbook and offline runbook in `AGENTS.md`;
- pytest/Makefile layout: `pyproject.toml`, `Makefile`;
- shared fixtures: `tests/conftest.py`, `tests/live/conftest.py`;
- all `tests/live/*.py`;
- live infrastructure guards:
  `tests/unit/test_live_parallel_support.py`,
  `tests/unit/test_live_test_infrastructure.py`,
  `tests/unit/test_batch_poll_crash_interceptor.py`,
  `tests/integration/test_live_test_infrastructure.py`;
- Korp anchors:
  `tests/integration/test_korp_client_integration.py`,
  `tests/unit/test_corpus_profiles_weights.py`,
  `tests/unit/test_korp_catalog_tool.py`;
- LLM/morphology anchors:
  `tests/unit/test_lemma_form_catalog.py`,
  `tests/unit/test_lemma_type_resolution.py`,
  `tests/unit/test_prefetch_form_plan_normalization.py`,
  `tests/integration/test_prefetch_quality_events.py`;
- prefetch/session anchors:
  `tests/integration/test_prefetch_buffer_integration.py`,
  `tests/integration/test_prefetch_batch_tracking_integration.py`,
  `tests/integration/test_prefetch_recovery_integration.py`,
  `tests/integration/test_prefetch_batch_recovery_integration.py`,
  `tests/integration/test_session_orchestrator_integration.py`,
  `tests/integration/test_bot_conversation_integration.py`;
- TTS anchors:
  `tests/unit/test_tts_service.py`,
  `tests/integration/test_bot_conversation_integration.py`,
  `tests/integration/test_bot_commands_integration.py`,
  `tests/unit/test_middleware_allowlist.py`.

## Current Structure

Static inventory of test definitions:

| Scope             | Files | Test definitions | Comment                                                                                  |
|-------------------|-------|------------------|------------------------------------------------------------------------------------------|
| `tests/unit`      | 51    | 732              | Fast guards, state-machine units, schema/catalog tests, live infrastructure support.    |
| `tests/integration` | 19    | 417              | Offline fake/mock-backed flows, DB/recovery/prefetch/session behavior.                   |
| `tests/live`      | 6     | 12               | 4 test files, `conftest.py`, `__init__.py`; all external API acceptance.                 |

Largest files:

| File                                               | Lines | Test definitions | Observation                                                                                      |
|----------------------------------------------------|-------|------------------|------------------------------------------------------------------------------------------------|
| `tests/integration/test_prefetch_buffer_integration.py`       | 5385  | 63               | Catch-all for top-up, batch, Korp hints, topic seeds, form plans, active-pair loops, deleted-card repair, shutdown logs. |
| `tests/integration/test_prefetch_batch_tracking_integration.py` | 4508  | 60               | Reconciliation, orphan recovery, finalizing recovery, local live-run tracking, parallel batch driver. |
| `tests/integration/test_prefetch_recovery_integration.py`      | 4181  | 41               | Stage recovery, target-work recovery, download retries, checkpoint reuse/events.               |
| `tests/integration/test_prefetch_quality_events.py`            | 2070  | 24               | Quality/finalization/event coverage.                                                           |
| `tests/live/test_prefetch_pipeline_live.py`                     | 1029  | 4                | Positive prefetch, mode variants, `hei`, Google recovery and live helper classes in one file.  |
| `tests/live/conftest.py`                                        | 792   | 0                | Fixtures plus telemetry, progress, token accounting, provider wrappers and helpers.            |
| `tests/unit/test_live_parallel_support.py`                      | 1121  | 46               | Unit tests for private helpers from `tests/live/conftest.py`.                                  |

## Findings

### High Importance. Acceptance tiers are tied to files, not nodeid cost

`LIVE_TEST_CONTRACT.md` sets minimum acceptance as
`tests/live/test_korp_client_live.py` plus
`tests/live/test_prefetch_pipeline_live.py`. This is convenient for the runbook but scales poorly: any new test in `test_prefetch_pipeline_live.py` automatically becomes part of the minimum tier, even if it is expensive or opt-in by nature.

In fact, different cost levels are mixed in one file:

- canonical provider + core-session smoke;
- mode-routing smoke;
- `hei` invariant/fallback smoke;
- Google-only Vertex Batch recovery.

This has already led to a fuzzy boundary between `LT4`/`LT5`: `test_prefetch_pipeline_live.py`
looks like a "real prefetch/session pipeline," although some tests directly call `_top_up_round()`, and the recovery path has a separate Google-only nature.

Optimization: move live acceptance tiers to nodeid-level or marker-level after stage 8 fixes. For example:

- `live_minimum_external`: Korp runtime canary + canonical prefetch smoke;
- `live_google_recovery`: one Vertex Batch resume canary;
- `live_full_provider`: raw LLM schema/morphology + mode-routing + TTS;
- `live_expensive_opt_in`: runtime-default multi-target batch or additional crash windows if ever added.

Such a layout does not require immediate test behavior changes but prevents accidental growth of minimum acceptance.

### High Importance. General env-isolation fixture does not protect session-scoped live settings

`tests/conftest.py` contains `isolate_settings_sources` with `LIVE_ENV_ALLOWLIST`.
At first glance, this solves `LT8`/`LT13`, but the fixture is function-scoped (`@pytest.fixture(autouse=True)` without `scope`). `tests/live/conftest.py` creates `live_settings` as a session-scoped fixture and inside calls `Settings(_env_file=None)`.

Due to scope ordering, the session fixture may be created before the function-scoped env-isolation. Therefore, structurally, env-scrub is at the wrong level. This explains why stages 1/2/8 still detected the risk of ambient `YKI_*`.

Optimization: move live env builder/scrubber to a session-level support helper and use it directly in `live_settings()`. Keep function-scoped `isolate_settings_sources` for regular offline tests but do not consider it live acceptance protection.

### Medium/High Importance. Live support code lives inside test modules

Offline guards import private objects from live files:

- `tests/unit/test_live_parallel_support.py` imports helpers from
  `tests/live/conftest.py`;
- `tests/unit/test_live_test_infrastructure.py` imports `_SpyLLM` and
  `_assert_batch_transport_on_google` from
  `tests/live/test_prefetch_pipeline_live.py`;
- `tests/unit/test_batch_poll_crash_interceptor.py` imports
  `_BatchPollCrashInterceptor`, `_BatchOnlySpyLLM`, `_SimulatedStageCrash` from
  `tests/live/test_prefetch_pipeline_live.py`.

These are useful guards, but the structure is fragile: refactoring the live test body can break the offline suite not because of acceptance behavior changes but due to moving private helpers. Also, `test_prefetch_pipeline_live.py` grows not only with tests but also with test-support implementation.

Optimization: move reusable live test support to a non-collectable module,
for example `tests/live_support/` or `tests/support/live/`, and leave only test bodies in `tests/live/`. Then offline guards will test support API, not private test module symbols.

### Medium Importance. Prefetch offline coverage is too concentrated in large files

Current offline coverage of prefetch/recovery is strong, but file structure already hinders contract navigation:

- `test_prefetch_buffer_integration.py` combines baseline buffer behavior,
  shared batch, token-limit logging, deleted-card regeneration, Korp hints,
  topic-seed expansion, form-plan quality gates, active-pair loops, and shutdown.
- `test_prefetch_batch_tracking_integration.py` combines checkpoint
  reconciliation, orphan recovery, finalizing recovery, locally-live registry, and
  parallel batch driver.
- `test_prefetch_recovery_integration.py` partially overlaps with batch tracking
  on checkpoint/recovery semantics but more deeply tests stage/target recovery.

This does not mean tests are redundant. By names, they cover different crash windows and DB invariants that cannot be moved to live. The problem is structural mixing: when changing a contract, it is hard to quickly understand which offline anchors are canonical for points `P*`/`S*`/`C*`.

Optimization without losing coverage: after functional fixes, split large integration files by ownership:

- topic seeds / Korp enrichment;
- lemma form plan / morphology quality;
- shared batch top-up;
- active-pair loop / startup;
- deleted-card repair;
- checkpoint reconciliation;
- finalizing recovery;
- parallel batch driver;
- locally-live run tracking.

This can be done as a mechanical move-only step after stabilizing live review findings, to avoid mixing test structure refactor with behavior fixes.

### Medium Importance. `test_live_tts_cache_isolated_by_mode` duplicates unit matrix at real cost

Live:

- `test_live_tts_cache_miss_then_hit_uses_cached_file`;
- `test_live_tts_cache_isolated_by_mode`;
- `test_live_session_tts_callback_sends_voice`.

Offline:

- `tests/unit/test_tts_service.py::test_cache_miss_then_hit_reuses_file`;
- `tests/unit/test_tts_service.py::test_cache_isolated_by_mode`;
- `tests/unit/test_tts_service.py::test_cache_isolated_by_speed`;
- `tests/integration/test_bot_conversation_integration.py::test_session_tts_callback_sends_voice`;
- persisted speed / no active unit / speaker label stripping integration tests.

`test_live_tts_cache_miss_then_hit_uses_cached_file` is justified: it checks the real OpenAI TTS endpoint, bytes format, and `.mp3` writing. However, `test_live_tts_cache_isolated_by_mode` mostly repeats path partitioning already deterministically checked by the unit test but spends two real OpenAI calls.

Optimization: keep one live TTS provider canary plus callback smoke; keep mode isolation offline. If `LT3` retains "cache isolation" as a live purpose, clarify that it is a full-acceptance canary, not a mandatory detailed matrix.

### Medium Importance. `hei` live test is not needed as fallback coverage

Current `test_live_prefetch_invariant_lemma_hei_uses_fallback` overlaps with offline fallback/metadata coverage and does not check the declared fallback.

Offline already has:

- seed fallback ordering and seed vector behavior in
  `test_prefetch_buffer_integration.py`;
- fallback metadata and events in `test_prefetch_quality_events.py`;
- invariant catalog shape in `test_lemma_form_catalog.py`.

As a live test, it is useful only if it checks real provider behavior for
`A1/invariant` single-slot case. Forced fallback is better left offline, where failure paths can be deterministically triggered.

Optimization: turn this nodeid into a short invariant provider smoke or remove it from live after contract update if raw morphology live already sufficiently covers `hei`.

### Medium Importance. B2 `ostaa` appears in two expensive live boundaries

`test_live_prefetch_top_up_generates_cards_and_session_activates` is tied to
`shopping.financial_comparison` + `ostaa` by `LT4`. Raw morphology
`test_live_known_lemma_forms_cover_catalog_extremes` also includes B2
`ostaa` as a large verb case by `LT7`.

This is not a pure duplicate:

- raw morphology checks provider prompt/schema and expected form slots;
- prefetch smoke checks card saving, form-plan meta, session flow, and observability.

But it is the same expensive morphological branch in two live paths. After fixing the outdated B2 case, it is worth explicitly deciding whether the repetition is intentional. If live budget becomes a problem, keep strict expected forms in the raw LLM test and canonical prefetch smoke only checks metadata and stage presence; do not try to move strict form assertions into prefetch smoke.

### Medium Importance. Korp live file is structurally correct, but runtime map should be the parameter source

Korp offline coverage is well divided:

- mocked HTTP control flow in `test_korp_client_integration.py`;
- profile weights in `test_corpus_profiles_weights.py`;
- maintenance recommendations in `test_korp_catalog_tool.py`.

Live Korp should remain a direct real HTTP canary, not a production prefetch test. The problem is not the file structure but local corpus literals. When Korp live expands to `YLENEWS_FI_2024_S`, it is better to parameterize it from `default_corpus_profiles_for_mode()` and keep all runtime degradation/cache checks offline.

### Low/Medium Importance. Live headers encourage non-canonical provider runs

Live file docstrings contain examples with `YKI_LLM_PROVIDER=openai` for
`test_prefetch_pipeline_live.py`, `test_llm_responses_live.py`,
`test_tts_openai_live.py`. This is acceptable for human-requested comparison, but the agent/runbook default by `LT9` is Google.

Structurally, it is better to keep the canonical command only in `AGENTS.md` /
`LIVE_TEST_CONTRACT.md`, and narrow file headers to "requires explicit live env"
or a runbook link. Otherwise, a second, less authoritative runbook appears inside test files.

### Low Importance. `tests/live/conftest.py` mixes pytest hooks and business-level helpers

The file simultaneously contains:

- provider wrapper;
- token-limit guard;
- run id / xdist artifact paths;
- progress JSONL;
- token usage serialization and summaries;
- live settings and LLM/trace fixtures.

Unit coverage exists, but the form is heavy. If fixing live infrastructure per stage 8, it is better to immediately separate:

- `live_settings` / env scrub;
- provider wrappers;
- telemetry/artifacts;
- pytest hook glue.

This reduces the risk that a new fixture fix breaks token summary or vice versa.

## What does not look redundant

- Korp live vs Korp integration: live checks real API drift, integration checks control flow and fallback error formats. Both layers are needed.
- Raw LLM live vs prefetch live: raw schema tests check provider prompts directly; prefetch tests check orchestration/storage/observability around the real provider. They should not be merged.
- Recovery live vs recovery integration: integration already covers a large crash-window matrix but does not check real Vertex Batch resume. One live resume canary is needed.
- Mode variants live: despite overlap with prompt-routing integration, this is the only current live signal that the real provider accepts both mode prompt branches. It can be made cheaper but not removed without replacement.
- Session/TTS callback live: integration checks handler behavior with fake TTS; live callback adds real OpenAI bytes boundary. It should be narrowed, not necessarily removed.

## Proposed Target Structure

Minimal structure without radical split:

```text
tests/
  live/
    conftest.py                  # only pytest fixtures/hooks glue
    test_korp_client_live.py
    test_llm_responses_live.py
    test_prefetch_pipeline_live.py
    test_tts_openai_live.py
  live_support/
    env.py                       # scrub/build live settings
    telemetry.py                 # run id, progress, token usage summaries
    llm_wrappers.py              # provider wrappers/spies
    prefetch_helpers.py          # crash interceptor, transport/observability asserts
```

If making a deeper structure later:

```text
tests/live/
  test_korp_client_live.py
  test_llm_responses_live.py
  test_prefetch_positive_live.py
  test_prefetch_recovery_live.py
  test_tts_openai_live.py
```

And for integration split after behavior fixes:

```text
tests/integration/
  test_prefetch_topic_seed_integration.py
  test_prefetch_form_plan_integration.py
  test_prefetch_shared_batch_integration.py
  test_prefetch_pair_loop_integration.py
  test_prefetch_checkpoint_reconciliation_integration.py
  test_prefetch_finalizing_recovery_integration.py
  test_prefetch_parallel_batch_driver_integration.py
  test_prefetch_deleted_card_repair_integration.py
```

This is not mandatory to do first. The primary gain comes from nodeid/marker tier separation and extraction of live support helpers.

## Optimization Without Losing Contract Coverage

1. Introduce nodeid-level or marker-level live tiers before adding new live tests. Do not expand file-level minimum acceptance.
2. Fix live infrastructure gaps from stage 8: env scrub at session scope, token-limit logger scope, no green-with-skips for full TTS.
3. Move live helper classes/functions from `tests/live/test_prefetch_pipeline_live.py`
   and `tests/live/conftest.py` to support modules; update offline guards to support API.
4. Narrow TTS live coverage to provider canary + callback smoke; keep mode/speed/user cache matrix offline.
5. Turn `hei` live test into invariant single-slot provider smoke or remove it after replacing coverage in raw morphology/preflight matrix.
6. Keep recovery live as one real Vertex resume canary; keep other crash windows offline unless explicitly marked expensive opt-in.
7. Parameterize Korp live from runtime corpus profiles, but do not bring Korp degradation/cache behavior into live.
8. After functional fixes, do a move-only split of large prefetch integration files by contract domains.

## Recommended Work Order After Review

First, behavior-preserving safety, not structural split:

1. Live infrastructure: env scrub/session scope, token-limit capture,
   no-skip TTS full acceptance, fixture cleanup.
2. Existing live nodeid cleanup: B2 catalog sync, `hei` rename/assertions,
   TTS callback cache key, recovery docstring/single-submit assertions.
3. Contract/runbook update: nodeid-level tiers and corrected live purposes.
4. Cheap external canaries: Korp runtime corpora, `query_hits`, topic-seed
   validation.
5. Move-only test support extraction and optional integration file split.

This order reduces risk: first live run becomes trustworthy, then actual checks are clarified, and only then test structure changes mechanically.

## Questions Before Fixes

1. Do we want to introduce new markers like `live_minimum`, `live_full`,
   `live_expensive`, or is it enough to explicitly list nodeid in
   `LIVE_TEST_CONTRACT.md`?
2. Should `test_live_tts_cache_isolated_by_mode` remain in full live
   acceptance for external canary, or move its meaning fully offline?
3. Do we keep `test_prefetch_pipeline_live.py` as a single file until all behavior
   fixes, or immediately extract support helpers without changing test layout?
4. Should duplication of B2 `ostaa` in raw morphology and canonical prefetch be considered intentional insurance, or after catalog fix reduce one of the live checks?
5. Should `LIVE_TEST_CONTRACT.md` be updated before first test edits so that further fixes do not look like violations of `LT4`/`LT5`/`LT7`?

## Final Status of Review Plan

All nine review stages are completed. The next step is no longer review but choosing the first implementation batch from recommendations of stages 8-9.
