# Stage 2. Live Test Infrastructure / conftest / runbook

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-29.

Tests were not run. Review was performed by reading:

- `LIVE_TEST_CONTRACT.md`;
- live runbook in `AGENTS.md`;
- `tests/live/conftest.py`;
- offline guards:
  `tests/unit/test_live_parallel_support.py`,
  `tests/unit/test_live_test_infrastructure.py`,
- related production boundaries:
  `src/yki/config.py`,
  `src/yki/llm/client.py`,
  `src/yki/llm/trace_sink.py`,
  `src/yki/db/llm_trace_repo.py`.

## Findings

### High importance. Function-scoped env scrub does not protect session-scoped live settings

Contract requires:

- `LT8`: live tests ignore `.env` for regular settings;
- `LT13`: live tests clear external `YKI_*` except explicitly allowed provider and credential variables;
- `LT14`: settings unrelated to tokens come from `src/yki/defaults.py`.

Actual behavior:

- common `tests/conftest.py` contains `LIVE_ENV_ALLOWLIST` and
  `isolate_settings_sources`, which for live-path tests removes ambient
  `YKI_*` outside the allowlist;
- this scrubber is a function-scoped autouse fixture;
- `live_settings()` is a session-scoped fixture and does
  `Settings(_env_file=None)`
  (`tests/live/conftest.py:632-640`);
- `Settings` still reads the process environment with prefix `YKI_`
  (`src/yki/config.py:53-59`);
- due to scope ordering, session-scoped `live_settings()` may be created before
  the function-scoped scrubber and cache non-allowlist `YKI_*`;
- asserts only fix provider, `text_model`, `google_text_model`,
  `google_vertex_location`.

Unprotected remain: `YKI_REASONING_EFFORT`,
`YKI_TOPIC_SEEDS_REASONING_EFFORT`, token limits, retry ceiling,
`YKI_PREFETCH_BUFFER_SIZE`, `YKI_GOOGLE_BATCH_*`, `YKI_KORP_BASE_URL`,
`YKI_KORP_FREQUENCY_STRATEGY`, storage/trace paths, TTS model and cache path.

Risk: live acceptance may depend on local shell state. Especially dangerous are token limits and batch settings: they directly affect cost,
latency, transport path, and retry behavior on token-limit.

Coverage by offline guards: no guard test found that verifies session-scoped live settings are built after session-level scrub or via a separate sanitized env builder.

### High importance. Token-limit failure protection does not see `yki.core.prefetch`

Contract:

- `LT34`: `LLM_TOKEN_LIMIT_HIT` is a defaults/config bug;
- `LT35`: batch-driven prefetch fallback with
  `LLM_TOKEN_LIMIT_HIT` / `LLM_TOKEN_LIMIT_RECOVERED` are also failure signals.

Actual behavior:

- `LLM_LOGGER_NAME = "yki.llm.client"` (`tests/live/conftest.py:45`);
- `_fail_on_token_limit_hits()` attaches handler only to this logger
  (`tests/live/conftest.py:143-150`);
- prefetch batch fallback writes the same marker strings via logger
  `yki.core.prefetch` (`src/yki/core/prefetch.py:2192-2226`);
- terminal summary shows retry counters but does not convert
  `token_limit_retries > 0` into failure (`tests/live/conftest.py:679-780`).

Risk: expensive live prefetch may pass through batch-prefetch token-limit
recovery and finish green, although the contract requires counting this as a defaults/config failure.

Coverage by offline guards: there is a test for marker from `yki.llm.client`
(`tests/unit/test_live_parallel_support.py:151-168`), but no test that guard
catches marker from `yki.core.prefetch` or any descendant/root logger.

### High importance. Full provider/TTS acceptance may become green-with-skips

Contract:

- `LT3`: full provider/TTS acceptance includes
  `tests/live/test_tts_openai_live.py`;
- `LT11`: Google live runs must export `YKI_OPENAI_API_KEY`,
  because TTS live tests only work via OpenAI.

Actual behavior:

- runbook exports
  `YKI_OPENAI_API_KEY="$(grep '^YKI_OPENAI_API_KEY=' .env | cut -d= -f2-)"`
  (`AGENTS.md:306-315`, `AGENTS.md:329-340`), but does not check that the value
  is found and non-empty;
- `live_openai_api_key()` does `pytest.skip` if the key is empty
  (`tests/live/conftest.py:788-792`);
- all TTS live tests depend on this fixture
  (`tests/live/test_tts_openai_live.py:48-200`).

Risk: full live command may exit with code 0 and skipped TTS tests if
the key is missing or `.env` was not read as expected. Formally this is not full
acceptance per `LT3`/`LT11`, but the infrastructure does not turn this into a hard failure.

### Medium/high importance. Runbook does not enforce non-standard service account rule from `LT12`

Contract `LT12`: if `.env` contains a non-standard
`YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH`, this value must be exported for
each live run command.

Actual runbook in `AGENTS.md` exports only `YKI_LLM_PROVIDER` and
`YKI_OPENAI_API_KEY` (`AGENTS.md:306-315`, `AGENTS.md:329-340`). No export
of `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH` in snippets.

Risk: local configuration with service-account key not in
`google-service-account.json` will run live tests against default path.
If default file accidentally exists, tests may pass on wrong
credentials/project; if it does not exist, failure will look like a provider problem, although this is runbook drift.

### Medium importance. Session LLM client and trace sink are not closed

Actual behavior:

- `live_trace_sink()` returns `LLMTraceSink(repo)` without `yield/finalizer`
  (`tests/live/conftest.py:650-656`);
- `live_llm()` creates client and returns it without finalizer
  (`tests/live/conftest.py:665-676`);
- production clients have `close()`:
  `OpenAILLMClient.close()` (`src/yki/llm/client.py:322-329`),
  `GoogleLLMClient.close()` (`src/yki/llm/client.py:955-962`);
- `LLMTraceSink.close()` closes underlying SQLite repo
  (`src/yki/llm/trace_sink.py:430-431`);
- wrapper `_LiveGoogleOnlineDefaultLLM.close()` also delegates close
  (`tests/live/conftest.py:74-77`).

Risk: after a long xdist live run, HTTP/SQLite resources may remain unclosed until process exit. Usually this does not break pass/fail, but can clutter shutdown, hide real warnings, and degrade diagnostic repeatability.

Coverage by offline guards: integration guard manually closes a separate test sink
(`tests/integration/test_live_test_infrastructure.py:68`), but no guard that
live fixtures close real session resources.

### Medium importance. Env/defaults checks in `live_settings()` are too narrow

`live_settings()` checks only:

- `settings.llm_provider == provider`;
- `settings.text_model == DEFAULT_TEXT_MODEL`;
- `settings.google_text_model == DEFAULT_GOOGLE_TEXT_MODEL`;
- `settings.google_vertex_location == DEFAULT_GOOGLE_VERTEX_LOCATION`.

This is useful but does not cover most settings live tests use
via `live_settings`: batch GCS bucket, batch poll interval, batch min requests,
retry ceiling, TTS model, token limits, Korp base/frequency strategy,
reasoning efforts.

Risk: even if ambient env scrub is deferred, current asserts create a false
sense of defaults protection. In practice `YKI_GOOGLE_BATCH_POLL_INTERVAL_SEC=1` or
`YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING=99999` will go unnoticed.

### Low/medium importance. Token deltas per test do not cover LLM calls in fixture setup

`pytest_runtest_setup()` takes token snapshot (`tests/live/conftest.py:588-596`),
and delta is written on `report.when == "call"` (`tests/live/conftest.py:613-624`).
Current live tests, judging by code, do not make LLM calls in function fixture setup,
so this is currently fine.

Future risk: if a live fixture makes an LLM call before test call phase, per-test token usage will go into session summary but not into specific nodeid. This is not a contract failure now, more a guardrail for future changes.

### Low importance. Fallback branch in `_emit_per_test_token_usage_summary()` is not fully fallback

Helper has fallback `write = ... else print`
(`tests/live/conftest.py:714-715`), but immediately after calls
`terminal_reporter.write_sep(...)` without `None` check
(`tests/live/conftest.py:717`).

In real `pytest_terminal_summary` terminal reporter exists, so practical risk is low. But code looks like supporting no-terminal fallback, although this fallback is incomplete.

## What works well

- All 12 live test functions are under module-level `pytest.mark.live_api`;
  `live_api` marker registered in `pyproject.toml`.
- `YKI_LLM_PROVIDER` is mandatory even for Korp-only live tests
  (`tests/live/conftest.py:177-185`, `tests/live/conftest.py:627-629`), supporting explicit opt-in.
- xdist run id is done correctly: controller generates one id, workers get
  it via `workerinput` (`tests/live/conftest.py:200-210`), artifacts written
  to `.pytest_cache/yki_live/<run_id>/...`.
- Progress JSONL writes `started` and `report` events for each worker
  (`tests/live/conftest.py:588-611`), with lock/fsync for append
  (`tests/live/conftest.py:273-280`).
- Telemetry token usage covers session and per-test summaries, batch/online
  counters, retry-only payloads and filename collision resistance; well
  covered in `tests/unit/test_live_parallel_support.py`.
- Prefetch live tests are protected from direct `.generate()` in test functions
  via AST guard (`tests/unit/test_live_test_infrastructure.py:72-98`).
- Trace sink bundle has separate integration guard
  (`tests/integration/test_live_test_infrastructure.py`).

## Not considered a new bug

- Contract itself acknowledges that pre-launch cleanup, duplicate-controller handling,
  artifact collection and rerun policy partially remain operator/agent discipline,
  not fully executable tests
  (`LIVE_TEST_CONTRACT.md:218-225`).
- `YKI_LLM_PROVIDER=openai` inside pytest is not blocked. This is primarily
  a policy for agent runs (`LT10`), not a conftest obligation to guess
  if there was an explicit human request.

## Recommendations for future change plan

Not fixes now, but preparation for stage 8:

1. Add live env builder/fixture that leaves only allowed
   `YKI_*` and builds `Settings` from defaults + explicit credentials/provider.
2. Extend token-limit guard to root logger or to list
   `("yki.llm.client", "yki.core.prefetch")`; additionally fail suite/test
   on `token_limit_retries > 0` in persisted telemetry.
3. In runbook compute and export non-standard
   `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH` from `.env`; if full suite includes
   TTS, hard-fail before run on empty `YKI_OPENAI_API_KEY`.
4. Make `live_llm` and `live_trace_sink` yield fixtures with resource closing.
5. Add offline guards on env scrub, prefetch logger token-limit capture,
   TTS full-acceptance no-skip policy and cleanup session fixtures.

## Next stage

Stage 3: Korp live tests. There it is necessary to verify hardcoded corpus names and
Korp expectations with production `default_corpus_profiles_for_mode()`,
Korp fallback strategy and real seed expansion in prefetch.
