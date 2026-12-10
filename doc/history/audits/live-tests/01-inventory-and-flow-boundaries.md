# Stage 1. Inventory and Boundaries of the Live Flow

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-29.

Tests were not run. The review was performed only by reading the code and contracts.

## Findings

### High importance. Env-scrub does not protect session-scoped `live_settings`

`LIVE_TEST_CONTRACT.md` requires live tests to ignore `.env` and
clean external `YKI_*` variables except explicitly allowed provider variables and
credentials (`LT8`, `LT13`, `LT14`). The common `tests/conftest.py` already contains
`LIVE_ENV_ALLOWLIST` and an autouse fixture `isolate_settings_sources`, which for
live-path tests removes ambient `YKI_*` outside the allowlist.

The residual problem is in scope ordering: `isolate_settings_sources` is a
function-scoped fixture, while `live_settings()` in `tests/live/conftest.py:632-640`
is a session-scoped fixture and builds `Settings(_env_file=None)`. Pytest
creates higher-scope fixtures before function-scoped scrubs, so the session-level
`Settings` may cache external non-allowlist `YKI_*` before the scrub.

Assertions cover only `llm_provider`, `text_model`, `google_text_model`, and
`google_vertex_location`. Values such as `YKI_PREFETCH_BUFFER_SIZE`,
`YKI_REASONING_EFFORT`, `YKI_KORP_BASE_URL`, token limits, storage paths, and
batch settings can quietly affect the live run.

Risk: live acceptance may pass or fail due to local environment rather than
runtime defaults. This directly contradicts the contract idea
of a deterministic live run.

### High importance. Token-limit protection misses some live token-limit signals

`tests/live/conftest.py:45` fixes `LLM_LOGGER_NAME = "yki.llm.client"`, and
`_fail_on_token_limit_hits()` attaches a handler only to this logger
(`tests/live/conftest.py:143-150`). Meanwhile, the prefetch batch fallback itself logs
`LLM_TOKEN_LIMIT_HIT` and `LLM_TOKEN_LIMIT_RECOVERED` via the logger of the
`yki.core.prefetch` module (`src/yki/core/prefetch.py:2192-2226`).

Contract `LT35` states that batch-driven prefetch fallback with
`LLM_TOKEN_LIMIT_HIT` / `LLM_TOKEN_LIMIT_RECOVERED` is also a failure signal
for defaults/config. The current protection, judging by the code, will not
see these messages.

Risk: live prefetch may silently pass through token-limit recovery in the batch path,
and the test will not fail, although the contract requires this to be considered a configuration problem.

### High importance. Canonical smoke prefetch does not replicate production start

`test_live_prefetch_top_up_generates_cards_and_session_activates`
(`tests/live/test_prefetch_pipeline_live.py:371`) manually constructs
`PrefetchBufferService`, manually injects a ranked pool, forcibly sets
`buffer_size = 1` and `batch_min_requests = 1` on Google
(`tests/live/test_prefetch_pipeline_live.py:387-414`), then calls the private
`service._top_up_round(...)` directly
(`tests/live/test_prefetch_pipeline_live.py:422`).

The production setup creates the service in `create_application()`
(`src/yki/bot/app.py:265-283`) with settings from `Settings`, starts background
loops via `_post_init()` and `prefetch.start()` (`src/yki/bot/app.py:66-76`,
`src/yki/core/prefetch.py:2052-2077`). The real top-up goes through active pair synchronization,
a per-pair task, and `_top_up()` with waiting for recovery readiness
(`src/yki/core/prefetch.py:2269-2312`, `src/yki/core/prefetch.py:7104-7139`).

Risk: the test may pass despite breakage in `start()`, active topic sync, per-pair wake,
`P1`-`P6`/`LF22` waiter path, or production default `batch_min_requests = 3`.
Separately: forced `batch_min_requests = 1` tests an important Google batch
path but not the contract runtime behavior `P6a`, where a gap below min should go
to a sequential generator with staged recovery.

### Medium importance. Batch recovery test overpromises crash window coverage

The docstring and comment of `test_live_prefetch_batch_recovery_full_flow` state
that crash cases cover 5 batch LLM stages:
`lemma_type_resolve`, `lemma_forms_generate`, `lemma_forms_validate`,
`unit_generate`, `unit_validate`
(`tests/live/test_prefetch_pipeline_live.py:728-740`). In fact, only one
case is included: `{"name": "lemma_type", "crash_on_call": 3}`
(`tests/live/test_prefetch_pipeline_live.py:772-774`), while others are deferred due to
latency (`tests/live/test_prefetch_pipeline_live.py:769-771`).

Risk: the test usefully checks resumption of Path B for the first crash at a stage but
does not prove recovery of crash windows after lemma forms and unit stages.
The name `full_flow` and comments currently overstate actual coverage.

### Medium importance. `test_live_prefetch_invariant_lemma_hei_uses_fallback` does not prove `hei`

The test claims a boundary case: interjection `hei` has `<3` forms and uses fallback
(`tests/live/test_prefetch_pipeline_live.py:663-669`). But assertions check
only the presence of any card, non-empty `card.lemma`, and `len(plan) >= 1`
(`tests/live/test_prefetch_pipeline_live.py:690-702`). There is no check for:

- `card.lemma.casefold() == "hei"`;
- `lemma_form_plan_meta.lemma_type == "invariant"`;
- `lemma_form_plan_meta.source == "fallback"`;
- omitted slots / fallback-specific shape.

The theme `greetings.basic_hello` indeed contains `hei` as the first seed lemma
(`content/themes.toml:14-20`), but runtime may use ranked pool,
topic-seed expansion, or fallback index and select another lemma.

Risk: the test will pass on any valid card for the greetings theme and will not catch
a regression specifically in the invariant/fallback branch.

### Medium importance. Coverage of modes/Korp is partially detached from production corpus flow

`test_live_prefetch_mode_variants_generate_valid_cards` manually places
hardcoded lemmas in the ranked pool and explicitly states in comments that it does not
check topic seed generation (`tests/live/test_prefetch_pipeline_live.py:547-562`).
Live recovery tests additionally restrict `yki_corpora=["KLK_FI_V2_2021"]`
(`tests/live/test_prefetch_pipeline_live.py:812-813`, `tests/live/test_prefetch_pipeline_live.py:902-903`).

The production YKI profile uses both `KLK_FI_V2_2021` and `YLENEWS_FI_2024_S`
(`src/yki/core/corpus_profiles.py:31-43`), and the runtime setup passes both lists
from `default_corpus_profiles_for_mode()` (`src/yki/bot/app.py:233-246`,
`src/yki/bot/app.py:278-280`).

Risk: the live suite may not notice drift/errors in `YLENEWS_FI_2024_S` and part of
the production topic-seed/Korp enrichment path.

### Low/medium importance. TTS callback warmup test does not warm that cache key

`test_live_session_tts_callback_sends_voice` first does a warmup:
`content_fi=phrase` (`tests/live/test_tts_openai_live.py:153-159`). Then
`session_tts_callback()` builds content via `_tts_content_from_unit()`, where
if the target phrase is missing in the dialogue, the final text becomes
`dialogue + "\n\n" + target_phrase`
(`src/yki/bot/conversation.py:902-909`). In the test unit, dialogue is:
`"A: Hei\nB: Hei"`, and the target phrase is `"Mita kuuluu?"`
(`tests/live/test_tts_openai_live.py:172-183`).

Risk: the comment "Warm up cache" is misleading: the callback likely
makes a second live TTS call instead of a cache hit. This increases test cost and does not
verify callback reuse.

### Low/medium importance. Smoke allows incorrect `units_correct`

In the canonical prefetch smoke after the exact correct answer,
`complete_unit(state, correct_feedback.is_correct)` is called, where `is_correct` should be
`True` (`tests/live/test_prefetch_pipeline_live.py:502-512`). Production
`complete_unit()` on successful lesson completion increments both
`units_completed` and `units_correct`
(`src/yki/core/session.py:318-328`). But the test allows `stats["units_correct"]`
to be `0` or `1` (`tests/live/test_prefetch_pipeline_live.py:512-514`).

Risk: regression in correct-count accounting may pass live smoke.

### Low importance. Session live LLM client is not closed by fixture

`live_llm` returns the client directly (`tests/live/conftest.py:665-676`) and does not
have a `yield/finalizer` that would call `await client.close()`. The wrapper
has a `close()` method (`tests/live/conftest.py:74-77`). At process shutdown this
usually does not break acceptance but may leave HTTP resources open until shutdown and
add noise to long live runs.

## What is actually covered at stage 1

Live inventory by code:

- `test_korp_client_live.py`: 3 tests, real HTTP calls to Korp.
- `test_llm_responses_live.py`: 2 tests, raw structured-output schema and
  extreme catalog cases.
- `test_prefetch_pipeline_live.py`: 4 tests, positive prefetch path,
  mode variants, fallback boundary case, batch recovery.
- `test_tts_openai_live.py`: 3 tests, OpenAI TTS cache/mode isolation and successful
  callback path.

Total: 12 live tests, matching the live inventory in `AGENTS.md` /
`LIVE_TEST_CONTRACT.md`.

## Coverage boundaries important not to confuse with bugs

- TTS tests currently resemble more a provider/service smoke plus one successful
  handler path, not a full Telegram runtime.
- `test_llm_responses_live.py` deliberately checks raw schema boundary, not
  production observability path for prefetch.
- Prefetch live tests deliberately reduce cost via
  `buffer_size=1`, hardcoded ranked pools, and direct `_top_up_round()`. This may
  be acceptable for focused provider smoke but should not be called full
  proof of production flow without additional runtime-default tests.

## Next stage

The next step should be stage 2: `tests/live/conftest.py` and live infrastructure.
Reason: two contract risks affecting all live tests were found already on the first pass:

- ambient `YKI_*` is not scrubbed;
- token-limit protection does not see `yki.core.prefetch`.
