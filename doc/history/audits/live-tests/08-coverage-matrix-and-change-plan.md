# Stage 8. Coverage Matrix and Proposed Change Plan

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-30.

Tests were not run. The review was performed by reading the already prepared reports of stages 1-7, spot-checking the current `tests/live/` inventory and contracts.

Reviewed:

- `plans/review-online-tests/PLAN.md`;
- `plans/review-online-tests/01-inventory-and-flow-boundaries.md`;
- `plans/review-online-tests/02-live-infrastructure-conftest.md`;
- `plans/review-online-tests/03-korp-live-tests.md`;
- `plans/review-online-tests/04-raw-llm-schema-morphology.md`;
- `plans/review-online-tests/05-prefetch-positive-path-live-tests.md`;
- `plans/review-online-tests/06-prefetch-recovery-vertex-batch.md`;
- `plans/review-online-tests/07-tts-telegram-callback-live-tests.md`;
- `LIVE_TEST_CONTRACT.md`: `LT1`-`LT14`, `LT30`-`LT37`;
- live-test runbook in `AGENTS.md`;
- current list of `tests/live/` nodeid via static search of test functions.

Contract areas consolidated from reports of stages 1-7:

- live acceptance/env/observability: `LT1`-`LT14`, `LT30`-`LT37`;
- learner/session/TTS: `LF11`, `LF16`, `LF18`, `LF21`-`LF25`, `LF36`-`LF42`, `LF46`;
- LLM/content/Korp: `LC1`-`LC8`, `LC9`, `LC12`-`LC17`, `LC22`-`LC24`, `LC26`-`LC38`, `LC42`-`LC50`;
- storage: `S11`, `S14`-`S17`, `S20`-`S32`, `S35`;
- prefetch/recovery: `P1`-`P9`, `P15`-`P27`, `P28`-`P43a`, `P44`-`P46`, `P49`-`P66`;
- observability: `C6`, `C23`, `C26`, `C30`, `C31`, `C35`-`C37`.

## Brief Conclusion

The live-suite is currently useful as a set of canary checks for real providers, but several tests are named broader than the actual coverage boundary. The main practical risk is not the absence of even more live tests, but that the current infrastructure can give a green result with incorrect environment, hidden token-limit recovery, or missed TTS tests.

Minimal safe strategy:

1. First fix the live-run infrastructure and offline guards around it.
2. Then fix outdated or overpromising existing nodeids without increasing the number of expensive calls.
3. After that, add only cheap live canaries for real external API gaps: `YLENEWS_FI_2024_S`, `query_hits`, topic-seed validation.
4. Leave expensive extensions for prefetch startup/default-batch/crash-window as a separate decision after evaluating the live budget.

## Matrix for Current Live Nodeids

| Nodeid | What It Actually Covers Now | Live Decision | What to Strengthen or Change |
|--------|-----------------------------|---------------|------------------------------|
| `test_live_word_frequencies_single_lemma` | Real Korp `word_frequencies()` for `KLK_FI_V2_2021` and `[lemma="olla"]`. | Keep live. | Parameterize by unique corpora from runtime profiles: `KLK_FI_V2_2021`, `YLENEWS_FI_2024_S`, `OPENSUB_FI_2017`. Remove local corpus literals as source of truth. |
| `test_live_concordance_returns_context` | Real Korp `concordance()` only for `OPENSUB_FI_2017`. | Keep live. | Check first corpus for each mode: `KLK_FI_V2_2021` for YKI and `OPENSUB_FI_2017` for real-life. |
| `test_live_invalid_corpus_raises` | Raw Korp error propagation for stale corpus name. | Keep as cheap canary, but do not count as runtime-profile health check. | Explicitly fix in name/comment that this is a raw client error canary. Production degradation on Korp failure should be offline. |
| `test_live_topic_seeds_schema` | One raw generation call for `TopicSeedsOutput`; only `real_life` profile literals. | Keep live as provider schema canary. | Take corpus profiles from `default_corpus_profiles_for_mode()`, add shape assertions: uniqueness, exclude-list, single-word Finnish lemmas. Add or embed one validation-call smoke for `build_topic_seeds_validate_user_prompt()`. |
| `test_live_known_lemma_forms_cover_catalog_extremes` | Strict raw provider morphology cases, but B2 `ostaa` expectations are outdated relative to current catalog. | Keep live; this is a justified expensive provider boundary. | First fix `ostaa` case to current `B2/verb_full` or explicitly move old slots to another CEFR. Check lemma-type metadata: no fallback, attempted types visible on failure, optionally no nondeterminism for gold cases. |
| `test_live_prefetch_top_up_generates_cards_and_session_activates` | Real provider creates one shared card for forced `ostaa`; core `SessionOrchestrator` activates/completes it. Production `start()`/waiter path is bypassed. | Keep live as canonical provider + core-session smoke, but do not call it proof of full runtime startup. | Without cost increase check `units_correct == 1`, cursor advancement, shared card `is_presented=True`, presence of succeeded `unit_validate:*` or `UnitValidationOutput`. |
| `test_live_prefetch_mode_variants_generate_valid_cards` | YKI/real-life prompt routing, basic card persistence, mode marker in prompt. | Keep live, because `LT6` explicitly requires both mode branches in one nodeid. | Add low-cost validation stage check. Storage partitioning, coexistence modes in one shared DB and register-quality details remain offline. |
| `test_live_prefetch_invariant_lemma_hei_uses_fallback` | Creates some card for greetings topic; does not prove `hei` nor fallback. | Do not keep as is. | Rename to invariant single-slot live smoke and assert: `lemma == "hei"`, `A1/invariant`, slot `base`, expected `source`. Forced fallback should be offline forced-failure test. |
| `test_live_prefetch_batch_recovery_full_flow` | Google-only real Vertex Batch resume for one actual crash window around `lemma_type`. Startup reconciliation is hidden by wrappers. | Keep live, but narrow declared coverage. | Delegate `check_batch_job_state()`/`cancel_batch_job()` through wrappers, fix crashed `stage_key`, `batch_job_id`, `vertex_job_name`, assert single-submit/no duplicate Vertex job. Rename or update docstring to one crash window. |
| `test_live_tts_cache_miss_then_hit_uses_cached_file` | Real OpenAI TTS miss/hit, `.mp3` cache file, second call reads cache. | Keep live as main TTS provider canary. | Keep focused; speed/user/content isolation remain offline. |
| `test_live_tts_cache_isolated_by_mode` | Two real OpenAI calls for one content in different mode cache dirs. | Candidate for offline after contract update. | If kept live, consider it full-acceptance cache-isolation canary. More pragmatically: keep one real TTS miss/hit live, mode isolation covered by unit/integration. |
| `test_live_session_tts_callback_sends_voice` | Real OpenAI TTS bytes pass through `session_tts_callback` to mocked `send_voice`. Real Telegram delivery not checked. | Keep live as handler + OpenAI TTS smoke, but narrow wording. | Fix warm-up to exact `_tts_content_from_unit()` key or remove misleading warm-up. Check cache file for normalized card block, absence of warning `send_message`, `query.answer`. Restore-after-restart and PTB upload boundary add offline. |

## What to Keep Live

Mandatory live canaries because they check real external boundaries that fake/mock cannot replace:

- Korp HTTP health for runtime corpus map: frequency and concordance at least for corpora actually used in `default_corpus_profiles_for_mode()`;
- raw LLM schema/prompt boundary for topic seeds and lemma forms;
- strict morphology gold cases after synchronization with current catalog;
- one canonical prefetch provider smoke with shared card saving and core session activation/completion;
- one mode-routing live nodeid for `Mode.YKI` and `Mode.REAL_LIFE`;
- one Google-only Vertex Batch resume canary;
- one OpenAI TTS miss/hit canary;
- one callback smoke if honestly limited to "real OpenAI TTS + mocked Telegram send".

## What Is Cheaper to Keep Offline

These checks are better done in unit/integration because they are more deterministic, cheaper, and diagnose regressions more precisely:

- clearing ambient `YKI_*`, whitelist env and defaults assertions;
- capturing `LLM_TOKEN_LIMIT_HIT` from `yki.llm.client` and `yki.core.prefetch`;
- Korp failure degradation in production flow: empty hints, fallback to `seed_vector` / `seed_lemmas`, `korp_cache` behavior;
- topic-seed normalization, duplicate removal, accepted-list storage and rejected candidate events;
- form-plan normalization, duplicate surfaces, invalid slot ids, bounded retries, fallback metadata and observability events;
- active-pair sync, pair wake events, Telegram `/lesson` waiter behavior and `PrefetchBufferService.start()` scheduling, except possibly one small live startup canary;
- `P6a` below-min sequential fallback with `batch_min_requests=3`;
- mode partitioning in shared DB and coexistence of modes for one topic;
- forced `hei` fallback via artificial validation failure;
- all additional recovery crash windows after `lemma_forms_generate`, `lemma_forms_validate`, `unit_generate`, `unit_validate`, while no budget for expensive opt-in live matrix;
- TTS speed/user/content-hash isolation, `/tts_speed` persisted setting, `/reset` TTS cache deletion;
- `session_tts_callback` restore path after restart;
- PTB upload metadata/filename/MIME boundary, if no decision to call real Telegram Bot API.

## What to Add, Rename or Narrow

Cheap live additions:

- Korp runtime-corpus frequency canary for `YLENEWS_FI_2024_S` and `OPENSUB_FI_2017`;
- Korp `query_hits` single-lemma canary;
- Korp concordance canary for first corpus of each mode;
- topic-seed validation schema smoke via `build_topic_seeds_validate_user_prompt()`.

Renaming or narrowing existing nodeids:

- `test_live_prefetch_invariant_lemma_hei_uses_fallback` -> `test_live_prefetch_invariant_lemma_hei_generates_base_slot` or similar name without fallback promise;
- `test_live_prefetch_batch_recovery_full_flow` -> name or docstring stating "one `lemma_type` crash window" if full crash-window matrix is not added;
- `test_live_session_tts_callback_sends_voice` -> name/docstring level "real OpenAI TTS + mocked Telegram callback" if real Telegram Bot API is not involved;
- file/header wording in `test_prefetch_pipeline_live.py` if it promises full runtime startup/pair-sync which tests do not directly perform;
- header command in `test_tts_openai_live.py` so it does not direct full-suite thinking to `YKI_LLM_PROVIDER=openai`.

Expensive additions not recommended as first step:

- startup/pair-sync live canary via `PrefetchBufferService.start()` with preseeded ranked pool;
- Google runtime-default multi-target shared batch canary with `batch_min_requests=3`;
- separate live nodeids for all recovery crash windows;
- real Telegram Bot API voice delivery test.

## Outdated or Overpromising Areas

High priority:

- `live_settings()` relies on function-scoped `isolate_settings_sources`/`LIVE_ENV_ALLOWLIST` from common `tests/conftest.py`, but itself is a session-scoped fixture. So scrub exists but does not protect session-level live settings from ambient non-allowlist `YKI_*`; `LT8`, `LT13`, `LT14` require session-safe sanitized settings path.
- token-limit guard does not see `yki.core.prefetch`, although `LT35` requires catching batch-driven prefetch fallback markers.
- full provider/TTS acceptance can become green-with-skips if `YKI_OPENAI_API_KEY` is empty.
- `test_live_known_lemma_forms_cover_catalog_extremes` expects old B2 `verb_full` size and old slots.

Medium priority:

- Korp live-smoke does not cover `YLENEWS_FI_2024_S`.
- canonical prefetch smoke bypasses production startup and forces `batch_min_requests=1` on Google.
- `hei` test does not prove either `hei` or fallback, and premise about mandatory fallback for invariant is outdated.
- recovery live test hides startup reconciliation due to wrapper without `check_batch_job_state()`.
- recovery docstring promises 5 crash windows, but live covers one.
- TTS callback warm-up warms up wrong cache key.

Low or clarifying priority:

- `units_correct in (0, 1)` in canonical smoke is weaker than expected `units_correct == 1`;
- live assertions do not check `UnitValidationOutput` / `unit_validate:*` for positive prefetch;
- raw topic-seeds test checks only `len >= 5`;
- response chaining is performed but trace/spy-level assertions are not proven;
- live fixture resources (`live_llm`, `live_trace_sink`) are not explicitly closed.

## Minimal Safe Set of Fixes as First Step

### Step 1. Live-suite Infrastructure

Goal: make current live results interpretable before coverage expansion.

- Introduce env builder/scrubber for live settings: keep only allowed provider/credential `YKI_*`, take the rest from `src/yki/defaults.py`.
- Extend token-limit guard to `yki.core.prefetch` or general `yki.*` logger scope; additionally fail on persisted `token_limit_retries > 0`.
- For full provider/TTS acceptance, strictly fail before run or in setup if `YKI_OPENAI_API_KEY` is missing.
- Update runbook for non-standard `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH` from `.env`.
- Make `live_llm` and `live_trace_sink` yield fixtures with resource cleanup.
- Add offline guards on env scrub, logger-scope token-limit capture, TTS no-skip policy, and fixture cleanup.

### Step 2. Synchronize Existing Live Nodeids Without Cost Increase

- Fix B2 `ostaa` catalog-extreme expected data to current `content/lemma_form_catalog.yml`.
- Strengthen canonical prefetch smoke: `units_correct == 1`, cursor advancement, shared `is_presented=True`, validation stage present.
- Rename/rewrite `hei` test as invariant single-slot smoke with explicit metadata assertions.
- Fix TTS callback warm-up to exact `_tts_content_from_unit()` content or remove as misleading.
- In recovery test, narrow docstring, fix crashed stage/job and add single-submit assertions.

### Step 3. Close Cheap External API Gaps

- Extend Korp live canary to runtime corpora including `YLENEWS_FI_2024_S`.
- Add `query_hits` single-lemma live probe.
- Add topic-seed validation live smoke.
- Replace hardcoded corpus profile literals in LLM/Korp live tests with `default_corpus_profiles_for_mode()`.

### Step 4. Update Contracts and Runbook to Actual Boundaries

- Clarify `LT4`: canonical smoke checks provider + core-session path, not full Telegram/startup/waiter runtime.
- Clarify `LT5`: minimum live covers one real Vertex resume crash window if full crash-window matrix remains offline/opt-in.
- Clarify TTS purpose: real OpenAI TTS and mocked Telegram callback if real Telegram delivery is not part of acceptance.
- Update expected live call budget after any Korp/LLM/TTS additions.

## Questions Before Fixes

1. Should `test_live_tts_cache_isolated_by_mode` be considered mandatory live test for full acceptance, or move mode isolation offline and keep only miss/hit TTS canary live?
2. Is it necessary to add a separate live startup canary via `PrefetchBufferService.start()`, or is strengthening offline coverage and honestly narrowing `LT4` enough?
3. Should `LT5` remain one expensive `lemma_type` crash window, or is an opt-in set of additional live nodeids for target-work crash windows needed?
4. What expected `source` should the `hei` invariant single-slot result have: `llm` as normal current-catalog path or `fallback` via separate forced-failure scenario?
5. Is a real Telegram Bot API TTS delivery test ever needed in default/full acceptance, or should Telegram upload boundary remain offline?

## Recommended Next Stage

Stage 9 should be done as a structural optimization on top of this matrix: review which current live checks duplicate offline suite, which can be merged or split without cost increase, and how the final `tests/live/` layout should look after contract clarifications.
