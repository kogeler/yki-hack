# Sequential Plan for Fixing Live Tests

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Goal: to turn the review results of `tests/live/` into an executable queue of fixes.
The plan itself was not executed. Live tests were not run.

This document does not duplicate reports. Before each stage, read the specified reports and
use them as a source of details:

- infrastructure: `01-inventory-and-flow-boundaries.md`,
  `02-live-infrastructure-conftest.md`, `09-structure-redundancy-optimization.md`;
- Korp: `03-korp-live-tests.md`;
- raw LLM / morphology / topic seeds: `04-raw-llm-schema-morphology.md`;
- positive prefetch: `05-prefetch-positive-path-live-tests.md`;
- recovery / Vertex Batch: `06-prefetch-recovery-vertex-batch.md`;
- TTS / Telegram callback: `07-tts-telegram-callback-live-tests.md`;
- final matrix: `08-coverage-matrix-and-change-plan.md`.

## Decisions Adopted for the First Implementation Pass

1. The default live provider for agent runs remains `google`.
2. Do not add `YKI_LLM_PROVIDER=openai` to mandatory acceptance without
   a separate operator request.
3. Do not add a real Telegram Bot API delivery test.
4. Do not add live startup canary via `PrefetchBufferService.start()` in
   the first pass; honestly narrow the actual boundary `LT4`.
5. Do not add live crash-window matrix for all batch stages; leave one
   Google Vertex resume canary, keep other crash windows offline.
6. Remove `test_live_tts_cache_isolated_by_mode` from mandatory live
   acceptance: mode/speed/user cache isolation is already covered offline, keep live for OpenAI TTS miss/hit and mocked Telegram callback smoke.
7. The `hei` live-case should no longer promise fallback. Expected normal path:
   lemma `hei`, catalog `A1/invariant`, slot `base`, meta `source="llm"`.
   Forced fallback remains offline.
8. In the first pass, do not do move-only extraction of live support helpers and split
   large integration files. This is a separate structural task after a green
   full live run, otherwise the same live files will have to be touched again.

> Scope update (2026-07-01): decisions #3, #4, #5, #8 were postponements
> **only for the first pass**. At the operator's request, no finding from reports
> `01`-`09` remains out of scope: postponed items are now planned as explicit
> stages — offline gaps (Stage 6), raw-LLM strictness (Stage 7), expensive opt-in
> live canaries including startup, runtime-default batch, additional crash windows and
> real Telegram delivery (Stage 8), extraction of live support helpers (Stage 9), splitting
> large integration files (Stage 10, mandatory before the finale). The final full
> live run is strictly last (Stage 11). The "Postponed" section is abolished.

- If a live test reveals a real production issue (not just an outdated
  test), it is a production bug and must be fixed in production code, not bypassed
  or weakened in the test. This is the purpose of live tests. Corresponding offline
  mocks/fixtures should also be aligned with the real external API behavior.
- Execute stages strictly in order. Start the next stage only after
  meeting the acceptance criteria of the current stage.
- If a stage changes behavior covered by `LIVE_TEST_CONTRACT.md`, update
  the contract in the same stage.
- Always run offline pytest with `-v`, not `-q`.
- Before each live run, perform cleanup from `AGENTS.md`: D2 for stale
  pytest controllers and D3 for non-terminal Vertex Batch jobs.
- During live run, comply with `LIVE_TEST_CONTRACT.md` `LT16`-`LT33`: one
  background pytest controller, `temp/live_latest.info`, D4 on each log check, D1/D6/D7 after failures.
- If the live run fails, do not do a blind rerun. First collect artifacts and understand
  the cause.
- Batch-driven live tests can take a very long time: a Vertex Batch job can
  remain in `PENDING`/`QUEUED` for several hours before processing. This is not a hang,
  if the job is visible in Vertex and the number of jobs does not grow unexpectedly.
- Check long batch waiting only via `scripts/vertex_batch_jobs.py`.
  Do not start new live tests while the previous pytest controller or its
  Vertex jobs are not finished/canceled.

## Live Run: Template for All Stages

In each stage below, the list `LIVE_NODEIDS` should be replaced with the nodeid of that
stage.

```bash
pgrep -af 'pytest .*tests/live' || true
pkill -f 'pytest .*tests/live' || true
pgrep -af 'pytest .*tests/live' || true
.venv/bin/python scripts/vertex_batch_jobs.py cancel-active --search-limit 1000
.venv/bin/python scripts/vertex_batch_jobs.py list \
  --state JOB_STATE_PENDING \
  --state JOB_STATE_QUEUED \
  --state JOB_STATE_RUNNING \
  --state JOB_STATE_CANCELLING \
  --search-limit 1000 \
  --limit 100

OPENAI_KEY="$(grep '^YKI_OPENAI_API_KEY=' .env | cut -d= -f2-)"
test -n "$OPENAI_KEY" || { echo "missing YKI_OPENAI_API_KEY in .env"; exit 2; }

mkdir -p temp
_TS=$(date +%Y%m%d_%H%M%S) _RND=$RANDOM
LOGFILE="temp/live_${_TS}_${_RND}.log"
BASETEMP="$(pwd)/temp/live_${_TS}_${_RND}_pytest"
touch "$LOGFILE"
YKI_LLM_PROVIDER=google \
  YKI_OPENAI_API_KEY="$OPENAI_KEY" \
  PYTHONASYNCIODEBUG=1 \
  PYTHONFAULTHANDLER=1 \
  .venv/bin/python -m pytest "${LIVE_NODEIDS[@]}" \
  -n auto --dist=load \
  --basetemp="$BASETEMP" \
  -vv -s -rA --tb=long --showlocals --durations=0 \
  --log-cli-level=DEBUG \
  -o faulthandler_timeout=41400 \
  >> "$LOGFILE" 2>&1 &
_PID=$!
echo "PID=$_PID LOG=$LOGFILE BASETEMP=$BASETEMP" | tee temp/live_latest.info
```

## Batch Monitoring and Protection Against Runaway Costs

Use this block for any live nodeid that may run through Google
Batch: prefetch positive path on Google, recovery test, any future
batch-backed provider checks.

Normal long waiting:

- one pytest controller;
- live log contains submitted/polling stage or Vertex job name;
- `vertex_batch_jobs.py` shows the same job in `PENDING`, `QUEUED` or
  `RUNNING`;
- the number of active jobs does not grow on repeated checks;
- no new jobs for the same stage/attempt after an already saved
  `vertex_job_name`;
- no `LLM_TOKEN_LIMIT_HIT`, `LLM_TOKEN_LIMIT_RECOVERED`, transient retry storm
  or repeated stage submission in log/service DB.

In this state, do not kill the test just because of silence in the pytest log.
Continue monitoring, because the Vertex queue can wait for hours.

Mandatory checks during waiting:

```bash
pgrep -af 'pytest .*tests/live' || true
.venv/bin/python scripts/vertex_batch_jobs.py list \
  --state JOB_STATE_PENDING \
  --state JOB_STATE_QUEUED \
  --state JOB_STATE_RUNNING \
  --state JOB_STATE_CANCELLING \
  --search-limit 1000 \
  --limit 20 \
  --verbose
```

For short bounded watch, use only a limited number of iterations,
so the agent does not leave an unfinished foreground process:

```bash
.venv/bin/python scripts/vertex_batch_jobs.py watch \
  --state JOB_STATE_PENDING \
  --state JOB_STATE_QUEUED \
  --state JOB_STATE_RUNNING \
  --state JOB_STATE_CANCELLING \
  --search-limit 1000 \
  --limit 20 \
  --interval 60 \
  --iterations 5 \
  --verbose
```

If a specific `vertex_job_name` is known from log/service DB:

```bash
.venv/bin/python scripts/vertex_batch_jobs.py show --job "$VERTEX_JOB_NAME" --check-gcs
.venv/bin/python scripts/vertex_batch_jobs.py watch \
  --job "$VERTEX_JOB_NAME" \
  --interval 60 \
  --iterations 10 \
  --stop-on-terminal \
  --verbose
```

### Automatic Watcher: Distinguishing Long Test from Hang

The harness background task completion is caught only on process exit (pass/fail).
A real hang (deadlock, infinite waiting for a batch that never arrives) does not
terminate the process, so it cannot be detected only by exit notification, and
`faulthandler_timeout` (~11.5 h) is too late.
Therefore, during each batch-driven live run, raise a background watcher that
is silent when normal and notifies only on anomaly.

Key principle: **a long test and a hang differ not by silence in
pytest log, but by the presence of an active Vertex job.** Under `-n auto` (xdist) worker-DEBUG
does not go to the log file, so the log is silent even during fully healthy waiting
in the Vertex queue (observed: 20+ minutes of silence with a running job). Thus:

- silence in log + active Vertex job (`PENDING`/`QUEUED`/`RUNNING`) = normal,
  waiting can last hours;
- silence in log (> ~30 min) + **no** active Vertex jobs, although the job should be running,
  with a live pytest controller = **hang** (this is stop condition `LT29`): collect
  D1 artifacts, stop controller, do not do blind rerun.

The watcher also catches runaway (growth of active jobs / duplicate submits) and duplicate
controllers. Important: when counting controllers via `pgrep -f`, exclude
the bash wrapper of background launch (`/bin/bash -c ...`), otherwise there will be a false DUPLICATE —
the wrapper argv contains the entire pytest command. Count like this:
`pgrep -af '[p]ython -m pytest.*tests/live' | grep -v '/bin/bash' | grep -c .`.

Watcher template (run once for the entire live run; silent when normal,
notifies once on anomaly and exits; exits itself when the controller
finishes):

```bash
LOG=$(grep -o 'LOG=[^ ]*' temp/live_latest.info | cut -d= -f2)
PATTERN='[p]ython -m pytest.*tests/live'
STALE=1800  # >30 min without log update => check Vertex
count_ctl() { pgrep -af "$PATTERN" 2>/dev/null | grep -v '/bin/bash' | grep -c . || true; }
while true; do
  ctl=$(count_ctl); ctl=${ctl:-0}
  [ "$ctl" -eq 0 ] && exit 0                     # test finished (harness will notify)
  [ "$ctl" -gt 1 ] && { echo "DUPLICATE: $ctl controllers"; exit 0; }
  now=$(date +%s); mtime=$(stat -c %Y "$LOG" 2>/dev/null || echo "$now")
  if [ $(( now - mtime )) -gt "$STALE" ]; then
    active=$(.venv/bin/python scripts/vertex_batch_jobs.py list \
      --state JOB_STATE_PENDING --state JOB_STATE_QUEUED \
      --state JOB_STATE_RUNNING --state JOB_STATE_CANCELLING \
      --search-limit 1000 --limit 50 2>/dev/null | grep -c 'JOB_STATE_' || true)
    [ "${active:-0}" -eq 0 ] && { echo "STUCK: stale log AND 0 active jobs (LT29)"; exit 0; }
    [ "${active:-0}" -gt 3 ] && { echo "RUNAWAY: ${active} active jobs"; exit 0; }
  fi
  sleep 300
done
```

Use the `Monitor` tool (stdout lines become notifications), not
foreground `sleep`. Always manually verify false DUPLICATE or STUCK first
(`pgrep -af`, PPID tree, `vertex_batch_jobs.py list`) before any kills: watcher is
a signal to check, not to blindly terminate the run.

Consider the test broken or runaway-cost risk and stop the pytest controller,
then cancel active jobs via D3, if any condition is met:

- two or more independent pytest controllers appear;
- active Vertex jobs for one live run/stage grow on each check;
- more than one new `vertex_job_name` created for one stage/attempt, except
  explicitly checked recovery resume case;
- service DB shows repeated `prefetch_stage_calls` for one
  `stage_key`/`generation_attempt` without state transition to terminal status;
- live log shows a cycle submit -> fail/retry -> submit without backoff limit;
- `vertex_batch_jobs.py show` shows terminal failed/canceled job, but pytest
  continues waiting for it as active;
- no active Vertex jobs, no new log events, but pytest waits for batch result;
- persisted token counters or log markers show token-limit retry;
- number of LLM/API calls or batch jobs exceeds the expected budget of the current
  nodeid, recorded in the test/report.

After stopping a runaway case:

1. Do not rerun.
2. Collect D1 artifacts.
3. For prefetch failure, perform D6/D7.
4. For each suspicious Vertex job, run `show --check-gcs`; for
   terminal jobs if needed `dump-batch --allow-missing --max-chars 4000`.
5. Fix the test/guard so that resubmission of the same stage is
   impossible or explicitly fails earlier.

## Stage 1. Make Live Infrastructure Interpretable

> Status: DONE (2026-07-01). Offline: 66 passed, ruff clean. Live subset
> (`test_live_topic_seeds_schema`, `test_live_tts_cache_miss_then_hit_uses_cached_file`)
> green: 2 passed, 0 skips, 0 token-limit markers, per-nodeid token accounting
> is written, exactly one Vertex job without duplicates, no resource-leak warnings, no
> residual active jobs. Additionally: `pytest_runtest_setup` switched to
> `trylast`, otherwise the baseline snapshot of the first test on the worker was None and per-nodeid
> accounting did not work.

Basis: reports `01`, `02`, `08`, `09`.

Fixes:

- Move live env scrub/build into a session-safe helper and use it directly in
  `live_settings()`. Allow only provider/credential `YKI_*`; other
  non-token settings take from `src/yki/defaults.py`.
- Keep function-scoped `isolate_settings_sources` for offline/live test
  functions, but do not consider it protection for session-scoped `live_settings`.
- Extend token-limit guard to the general logger scope `yki`, so it catches
  markers from `yki.llm.client`, `yki.core.prefetch` and future descendant
  loggers.
- Fail live session on persisted `token_limit_retries > 0`, even if
  logger marker was not caught.
- Add per-test accounting in terminal summary or offline-verifiable helper:
  number of LLM calls, batch submits/resumes and token deltas should be
  visible per nodeid. For live tests with spy/service DB add assertions on
  the upper limit of batch submits per stage.
- `live_openai_api_key` for TTS nodeid should fail setup, not do
  `pytest.skip`.
- Make `live_llm` and `live_trace_sink` yield fixtures with explicit closing.
- Update runbook/contract only in the part actually changed by the stage:
  session-safe env scrub, no green-with-skips for TTS, token-limit capture.
- Add offline guards for env scrub, logger scope, no-skip TTS policy,
  fixture cleanup.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_live_parallel_support.py tests/unit/test_live_test_infrastructure.py -x -v
.venv/bin/python -m pytest tests/integration/test_live_test_infrastructure.py -x -v
.venv/bin/ruff check tests/conftest.py tests/live/conftest.py tests/unit/test_live_parallel_support.py tests/unit/test_live_test_infrastructure.py tests/integration/test_live_test_infrastructure.py
```

Live testing:

```bash
LIVE_NODEIDS=(
  tests/live/test_llm_responses_live.py::test_live_topic_seeds_schema
  tests/live/test_tts_openai_live.py::test_live_tts_cache_miss_then_hit_uses_cached_file
)
# then run the general live template above
```

Acceptance criteria:

- Ambient non-allowlist `YKI_*` cannot change `live_settings`.
- TTS nodeid cannot become green by skipping with an empty OpenAI key.
- Token-limit marker from `yki.core.prefetch` and persisted retry counter count
  as failure.
- Live subset passes without skips and without `LLM_TOKEN_LIMIT_HIT` /
  `LLM_TOKEN_LIMIT_RECOVERED`.
- Live artifacts allow seeing per-nodeid LLM calls, batch submits/resumes
  and token deltas; runaway duplicate submit cannot pass green.
- After teardown, no resource-leak warnings from `live_llm` / `live_trace_sink`.

## Stage 2. Synchronize raw LLM and Korp canaries

> Status: COMPLETED (2026-07-01). Offline: lemma 25 + korp integration 22 passed,
> ruff clean. Live: `test_live_topic_seeds_schema` (generation+validation) and
> `test_live_known_lemma_forms_cover_catalog_extremes` (B2 `ostaa` = `verb_full`,
> desired_count=11, slots `ostava`/`ostaessa`/`ostamaton`) green, 0 token-limit
> markers; `test_korp_client_live.py` 7/7 green (freq across all 3 runtime corpora,
> query_hits, concordance both modes, raw-error canary).
> Live canary revealed a real production bug: `HttpKorpClient._count_word_frequencies`
> parsed a non-existent list format instead of the real Korp `corpora[c].absolute =
> {lemma: freq}` (→ AttributeError, silent loss of frequencies in production) + `count`
> timed out on super-frequent lemmas. Production fixed (real format parser + fallback
> to query.hits on timeout), offline mocks aligned to real format.

Basis: reports `03`, `04`, `08`, `09`.

Fixes:

- In `test_live_known_lemma_forms_cover_catalog_extremes` replace outdated B2
  `ostaa` expectation: current `B2/verb_full` is taken from
  `content/lemma_form_catalog.yml`, not from the old cumulative catalog.
- Enhance morphology failure messages: show resolved type, desired count, returned slots,
  and attempted type metadata.
- Convert `test_live_topic_seeds_schema` from hardcoded corpus literals to
  `default_corpus_profiles_for_mode()`.
- Add topic-seed validation smoke via
  `build_topic_seeds_validate_user_prompt()`: uniqueness, single-word Finnish lemmas,
  exclude-list, schema shape.
- In `test_korp_client_live.py` take corpora from runtime profiles, including
  `YLENEWS_FI_2024_S`.
- Add cheap `query_hits` single-lemma live probe.
- Rename `test_live_invalid_corpus_raises` to
  `test_live_invalid_corpus_raw_client_error_canary` and separate it by docstring
  from runtime-profile health check.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_lemma_form_catalog.py tests/unit/test_lemma_type_resolution.py tests/integration/test_korp_client_integration.py -x -v
.venv/bin/ruff check tests/live/test_llm_responses_live.py tests/live/test_korp_client_live.py
```

Live testing:

```bash
LIVE_NODEIDS=(
  tests/live/test_korp_client_live.py
  tests/live/test_llm_responses_live.py::test_live_topic_seeds_schema
  tests/live/test_llm_responses_live.py::test_live_known_lemma_forms_cover_catalog_extremes
)
# then run the general live template above
```

Acceptance criteria:

- Korp live checks all corpora from default runtime profiles:
  `KLK_FI_V2_2021`, `YLENEWS_FI_2024_S`, `OPENSUB_FI_2017`.
- `query_hits` path actually performs live lookup and returns positive hits for
  the selected single lemma.
- Raw topic seeds pass generation and validation calls, without duplicates and without
  returning excluded lemmas.
- B2 `verb_full` is checked against the current catalog block and no longer fails due
  to `expected_catalog_size=67`.

## Stage 3. Narrow and fix TTS live coverage

> Status: COMPLETED (2026-07-01). Offline: tts unit + TestSessionTTS 11 passed,
> ruff clean. Live `test_tts_openai_live.py` 2/2 green, 0 skips, 0 warnings:
> provider canary (miss→hit, cache file not overwritten) and callback smoke.
> `test_live_tts_cache_isolated_by_mode` removed from live (isolation remains offline).
> Callback smoke no longer warms a wrong key: it performs one real TTS miss on exact
> `_tts_content_from_unit(unit)` (`"Hei\nHei\n\nMita kuuluu?"`) and checks `query.answer`,
> absence of warning `send_message`, `send_voice` with bytes, and presence of cache file
> of normalized block. Header brought to canonical `YKI_LLM_PROVIDER=google` +
> `YKI_OPENAI_API_KEY`.

Basis: report `07`, matrix in `08`, solution from this plan about offline mode-isolation.

Fixes:

- Remove `test_live_tts_cache_isolated_by_mode` from live suite. Its purpose remains in
  existing offline tests; do not keep a second real OpenAI call just for path partitioning.
- Header/run command in `test_tts_openai_live.py` brought to canonical
  `YKI_LLM_PROVIDER=google` + `YKI_OPENAI_API_KEY`.
- In `test_live_session_tts_callback_sends_voice` remove misleading warm-up.
  Callback test must itself perform one real TTS miss for exact
  `_tts_content_from_unit(unit)` content; miss/hit already covered by separate live
  provider canary.
- Check `query.answer`, absence of warning `send_message`, presence of `send_voice`,
  bytes length, and cache file for normalized card block.
- Update `LIVE_TEST_CONTRACT.md` for TTS: live = real OpenAI TTS miss/hit + mocked
  Telegram callback; mode/speed/user isolation = offline.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_tts_service.py tests/integration/test_bot_conversation_integration.py::TestSessionTTS -x -v
.venv/bin/ruff check tests/live/test_tts_openai_live.py tests/unit/test_tts_service.py tests/integration/test_bot_conversation_integration.py
```

Live testing:

```bash
LIVE_NODEIDS=(
  tests/live/test_tts_openai_live.py
)
# then run the general live template above
```

Acceptance criteria:

- TTS live file contains only provider canary and callback smoke.
- No skips with the selected TTS live scope.
- The first TTS test proves miss then hit: the second call does not overwrite the cache
  file.
- Callback test proves that the handler passes exactly normalized session content, calls
  `query.answer`, sends voice, and does not send warning.

## Stage 4. Strengthen existing prefetch live nodeid

> Status: COMPLETED (2026-07-01). Offline: 190 integration + 25 unit guards passed,
> ruff clean. Live positive subset 3/3 green (~50 min): top_up with `units_correct==1`,
> cursor advancement, shared `is_presented=True`, buffer drained, validation stage
> (spy `UnitValidationOutput` + persisted `unit_validate:*`), no re-submit; mode variants —
> validation stage in both modes; `hei` = lemma `hei`/A1/invariant/base/ source=llm.
> Live recovery subset 1/1 green (~29 min): one crash window `lemma_type_resolve`,
> the same Vertex job resumed once, batch row → `checkpoint_completed`, no duplicate-submit,
> recovery_resumed event, batch transport, linked trace id. 0 token-limit markers, no residual jobs.
> Removed no-op `_simulate_process_crash_db_state`; wrappers delegate
> `check_batch_job_state`/`cancel_batch_job`. Recovery test renamed to
> `test_live_prefetch_batch_recovery_resumes_lemma_type_stage`, `hei` test — to
> `test_live_prefetch_invariant_lemma_hei_generates_base_slot`.

Basis: reports `05`, `06`, `08`, `09`.

Fixes in `test_prefetch_pipeline_live.py`:

- `test_live_prefetch_top_up_generates_cards_and_session_activates`:
  `units_correct == 1`, cursor advancement, shared card becomes
  `is_presented=True`, validation stage present as persisted `unit_validate:*`
  stage call and as spy call with schema `UnitValidationOutput`.
- `test_live_prefetch_mode_variants_generate_valid_cards`: add low-cost
  validation stage check for both mode branches.
- Rename `test_live_prefetch_invariant_lemma_hei_uses_fallback` to
  `test_live_prefetch_invariant_lemma_hei_generates_base_slot`. Assert: lemma
  `hei`, `A1/invariant`, slot `base`, meta `source="llm"`.
- Rename `test_live_prefetch_batch_recovery_full_flow` to
  `test_live_prefetch_batch_recovery_resumes_lemma_type_stage`, narrow
  docstring to one `lemma_type` crash window, fix crashed
  `stage_key`, `batch_job_id`, `vertex_job_name`, `trace_id`.
- In recovery add single-submit assertions: one submitted/resumed Vertex
  job for crashed stage, no duplicate Vertex job after recovery.
- For positive and recovery prefetch tests explicitly fix batch/API budget in
  assertions: one stage/attempt cannot send multiple Vertex jobs, and unexpected extra
  stage calls count as failure.
- If wrappers hide startup reconciliation, delegate
  `check_batch_job_state()` and `cancel_batch_job()` through wrappers so live test does
  not overpromise this path.
- Remove `_simulate_process_crash_db_state()` and its call as current no-op.
  After crash check actual persisted state without artificial SQL reset.
- Update `LIVE_TEST_CONTRACT.md`: `LT4` = provider + core-session smoke, not full
  Telegram/startup/waiter; `LT5` = one Google Vertex resume canary.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_live_test_infrastructure.py tests/unit/test_batch_poll_crash_interceptor.py -x -v
.venv/bin/python -m pytest tests/integration/test_prefetch_buffer_integration.py tests/integration/test_prefetch_batch_tracking_integration.py tests/integration/test_prefetch_recovery_integration.py tests/integration/test_prefetch_quality_events.py -x -v -n 16 --dist=load
.venv/bin/ruff check tests/live/test_prefetch_pipeline_live.py tests/unit/test_batch_poll_crash_interceptor.py tests/unit/test_live_test_infrastructure.py
```

Live testing, positive subset first:

```bash
LIVE_NODEIDS=(
  tests/live/test_prefetch_pipeline_live.py::test_live_prefetch_top_up_generates_cards_and_session_activates
  tests/live/test_prefetch_pipeline_live.py::test_live_prefetch_mode_variants_generate_valid_cards
  tests/live/test_prefetch_pipeline_live.py::test_live_prefetch_invariant_lemma_hei_generates_base_slot
)
# then run the general live template above
```

Live testing, recovery subset after positive subset is green:

```bash
LIVE_NODEIDS=(
  tests/live/test_prefetch_pipeline_live.py::test_live_prefetch_batch_recovery_resumes_lemma_type_stage
)
# then run the general live template above
```

Acceptance criteria:

- Positive prefetch subset creates valid cards, passes validation stage, activates one card
  via `SessionOrchestrator`, marks shared card as presented, and finishes session with
  `units_correct == 1`.
- `hei` test no longer passes on any greeting card: it proves exactly lemma `hei` and
  invariant base slot.
- Recovery live proves exactly one crash window and does not promise others.
- For crashed stage there is durable submitted job, recovery resume event, linked trace id,
  batch transport, and no duplicate-submit.
- Batch wait during live run differs by rules of section
  `Batch monitoring and runaway cost protection`: queued/running Vertex job can be waited
  long, repeated submit or job growth requires stop and fix.
- No token-limit events in service DB; live log contains no token-limit markers.

## Stage 5. Contract/runbook consolidation

> Status: COMPLETED (2026-07-01). Full live acceptance POSTPONED to Stage 10 (final).
> `LIVE_TEST_CONTRACT.md` reduced to nodeid-level tiers (minimum external / Google
> recovery / full provider-TTS / expensive opt-in), LT3 = all `tests/live`, nothing out of scope;
> inventory table and call-budget note updated (budget taken from per-nodeid token-usage artifacts).
> AGENTS.md is up to date. Offline gate green: unit 761 + integration 427 passed, ruff `src/ tests/` clean.

Basis: `08`, `09`, `LIVE_TEST_CONTRACT.md`, `AGENTS.md`.

Fixes:

- Reduce `LIVE_TEST_CONTRACT.md` to actual nodeid-level tiers:
  minimum external, Google recovery, full provider/TTS, expensive opt-in.
- In `AGENTS.md` update live runbook snippets if mandatory check of
  `YKI_OPENAI_API_KEY`, service-account path, or recommended nodeid list changed.
- Update expected live inventory and call-budget notes after removing/adding live nodeid.
- Do not introduce new pytest markers in this pass if explicit nodeid tiers in
  contract/runbook are sufficient.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/ruff check src/ tests/
```

Acceptance criteria:

- Offline unit + integration suites green.
- Contract describes actual nodeid-level tiers; inventory/budget are up to date.
- Full live acceptance is NOT performed here — it is in Stage 10.

## Stage 6. Close offline coverage gaps (without live)

> Status: COMPLETED (2026-07-01). Added offline tests in `TestSessionTTS`:
> `test_session_tts_callback_restores_session_after_restart` (recovery-handler path:
> empty `user_data` → restore persisted `active_session_state` → voice, `query.answer`,
> no warning) and `test_session_tts_callback_voice_payload_is_ptb_uploadable` (callback
> returns raw mp3-bytes in `send_voice`, PTB `InputFile` wraps without network). Run:
> `TestSessionTTS` 7 passed, ruff clean. Live not run (not required).

Basis: reports `07`, `04`. Cheap, offline only.

Fixes:

- Add offline integration test for `session_tts_callback` restore-after-restart:
  empty `context.user_data`, persisted `active_session_state` in per-user DB →
  `_hydrate_active_session()` restores orchestrator/state → fake TTS → `send_voice`;
  assert `query.answer`, voice sent, no warning `send_message` (report 07: recovery-handler
  path after restart not covered by live or offline).
- Add offline guard for Telegram upload boundary: fix contract of passing to `send_voice`
  (`voice=bytes`; PTB `InputFile` filename/MIME if needed), without real Telegram API
  (report 07, cheap alternative to real delivery).

Offline testing:

```bash
.venv/bin/python -m pytest tests/integration/test_bot_conversation_integration.py::TestSessionTTS -x -v
.venv/bin/ruff check tests/integration/test_bot_conversation_integration.py
```

Acceptance criteria:

- `session_tts_callback` restores session after restart from persisted state and sends voice
  (offline).
- Telegram upload boundary fixed by offline test (`send_voice` bytes contract).
- Live not run.

## Stage 7. Close raw-LLM strictness

> Status: FIXES COMPLETED, live pending (2026-07-01). In catalog-extremes added
> assert `used_fallback is False` for gold cases + verification of response chaining
> (generate/validate response_id non-empty, validate chains on generate id,
> `supports_response_chaining` matches provider). `test_live_topic_seeds_schema`
> parameterized by modes `[real_life, yki]` — closes YKI corpus-profile gap
> (`YLENEWS_FI_2024_S`). Offline: ruff clean, collect ok, lemma unit 10 passed.
> Real-life lemma-form register gap NOT added as separate expensive live case:
> register-filtering covered offline (`test_lemma_form_catalog::test_filter_for_mode_real_life_removes_written`),
> real-life provider forms — live in Stage 4 (`mode_variants`). Live confirmation of Stage 7 —
> in final run (Stage 11).

Basis: report `04`.

Fixes in `test_llm_responses_live.py`:

- In `test_live_known_lemma_forms_cover_catalog_extremes` add assertion
  `used_fallback is False` (and optionally `had_nondeterminism is False`) for gold cases,
  using already captured resolution metadata.
- Verify response chaining on generate→validate lemma-forms via trace/spy: OpenAI gets
  `previous_response_id`, Google returns synthetic id and ignores it.
- (Optional, if live budget allows) add YKI topic-seed prompt case with YKI corpus profile
  and one real-life lemma-form register case.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_lemma_type_resolution.py -x -v
.venv/bin/ruff check tests/live/test_llm_responses_live.py
```

Live testing:

```bash
LIVE_NODEIDS=(
  tests/live/test_llm_responses_live.py::test_live_known_lemma_forms_cover_catalog_extremes
  tests/live/test_llm_responses_live.py::test_live_topic_seeds_schema
)
# then run the general live template above
```

Acceptance criteria:

- Gold morphology cases prove no-fallback (and no-nondeterminism if enabled).
- Response chaining verified by trace/spy for semantics of both providers.

## Stage 8. Expensive opt-in live canaries

> Status: FIXES COMPLETED, live pending (2026-07-01). Added:
> `test_live_prefetch_startup_pair_sync_generates_card` (production `start()` +
> active-pair sync → card, closes LT4 startup gap);
> `test_live_prefetch_runtime_default_shared_batch_generates_cards` (buffer/min from
> defaults, ≥3 A1 target → shared multi-card batch); recovery test generalized for
> parameterized crash windows (per-case `expected_stage_prefix`/`expected_schema`,
> fail-fast if crash hits wrong stage), additional windows moved to
> `_OPTIONAL_CRASH_WINDOWS` (expensive opt-in, enable one at a time in crash_cases);
> `test_live_session_tts_delivers_voice_to_telegram` (real `Bot.send_voice` mp3
> → `Message.voice`, then `delete_message`; token+chat from `.env` via allowlist
> `YKI_TELEGRAM_TOKEN`/`YKI_ALLOWED_USER_IDS`, fixtures fail-setup, chat = first
> allowed id). Offline: ruff clean, `tests/live` collect = 19 nodeid, unit guards
> 88 passed (incl. Telegram fixture guards). Live confirmation — in Stage 10.

Basis: reports `05`, `06`, `07`, `08`. Clearly expensive: each sub-test is a separate
live run under batch monitoring rules; mark these nodeids in the contract as
tier "expensive opt-in", include in default acceptance only by operator decision.

Fixes:

- Live startup/pair-sync canary: `PrefetchBufferService.start()` +
  `refresh_active_topic_modes()` with preseeded ranked pool, wait for one card
  (report 05 rec #4; closes startup gap `LT4`, solution #4 revised).
- Google runtime-default multi-target shared-batch canary: `buffer_size>=3`,
  `batch_min_requests=3` (default), ≥3 cheap A1 targets (report 05 rec #5).
- Additional live crash windows: parameterize recovery on `lemma_forms_generate`,
  `lemma_forms_validate`, `unit_generate`, `unit_validate` with the same single-submit
  assertions as Stage 4 (report 06, solution #5 revised).
- Real Telegram Bot API voice delivery canary (report 07, solution #3 revised):
  add `YKI_TELEGRAM_TOKEN` and `YKI_ALLOWED_USER_IDS` to `LIVE_ENV_ALLOWLIST`;
  fixtures `live_telegram_token` (fail-setup if empty) and
  `live_telegram_test_chat_id` = first from `live_settings.allowed_user_ids`.
  Test: real OpenAI TTS → `telegram.Bot(token).send_voice(chat_id, voice=mp3)`
  → assert returned `Message` with populated `.voice` (duration/mime_type),
  then `delete_message`. Side effect: real message in operator chat —
  run only on explicit operator go.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit/test_live_test_infrastructure.py tests/unit/test_batch_poll_crash_interceptor.py -x -v
.venv/bin/ruff check tests/live/ tests/conftest.py
```

Live testing: each sub-test as a separate `LIVE_NODEIDS` run (one expensive
nodeid at a time), using the common live template + hang-watcher.

Acceptance criteria:

- startup canary creates a card via production `start()`/pair-sync path.
- runtime-default batch canary proves shared multi-card batch with
  `batch_min_requests=3`.
- additional crash windows resume pass single-submit checks (as in Stage 4).
- real Telegram delivery: Telegram accepts mp3 as voice (`Message.voice`),
  message deleted after; if token/chat missing — fail-setup, not skip.

## Stage 9. Structural optimization: moving out live support helpers (Part A)

> Status: COMPLETED (2026-07-01). All live support code moved out of `tests/live/` into
> a non-collectable package `tests/live_support/`:
> `prefetch_helpers.py` (spies/interceptor/assert helpers from
> `test_prefetch_pipeline_live.py`, dead `_first_relevant_call` removed),
> `env.py` (env-scrub, `build_live_settings`, provider/credential requires,
> `_close_live_resource`), `llm_wrappers.py` (`_LiveGoogleOnlineDefaultLLM`,
> `_create_live_llm_client`), `telemetry.py` (token/progress artifacts, token-limit
> guard, summary-state + snapshot/persist/emit + session-backstop).
> `tests/live/conftest.py` now only pytest glue (hooks + fixtures + THEMES_PATH).
> All offline guards (`test_live_parallel_support`, `test_live_test_infrastructure`,
> `test_batch_poll_crash_interceptor`) import support API from `live_support`, not
> private test module/conftest symbols. Offline: ruff `tests/` clean, unit 765
> passed, tests/live collect = 19. Split of large integration files deferred to
> separate Stage 10 (mandatory before final).

Basis: report `09`. Do after behavior fixes (6–8) to avoid touching live files again.

Fixes (done):

- Move prefetch live support helpers from `tests/live/test_prefetch_pipeline_live.py`
  to `tests/live_support/prefetch_helpers.py`.
- Move conftest helpers to `tests/live_support/` (`env`, `llm_wrappers`,
  `telemetry`); leave `tests/live/conftest.py` only pytest glue.
- Offline guards import support API from `live_support`, not private test
  module/conftest symbols.
- Markers: acceptance tiers done via nodeid-level in contract (Stage 5);
  pytest markers `live_minimum`/`live_full`/`live_expensive` only optional.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/ruff check tests/live_support/ tests/live/ tests/unit/
```

Acceptance criteria:

- `tests/live/conftest.py` contains only hooks/fixtures glue; helpers in
  `tests/live_support/`.
- offline guards import support API from `tests/live_support/`, not from test
  module/conftest.
- offline suites green; test count preserved (coverage unchanged).

## Stage 10. Split large prefetch integration files (Part B)

> Status: COMPLETED (2026-07-01). Pure mechanical move-only split of three large
> offline prefetch integration files by contract domains. Invariant maintained:
> collect-count `tests/integration` = 429 before and after; test identity set
> (`Class::method` / function name without file path) verified with HEAD and identical —
> zero added/removed/renamed tests. Common helpers/stubs moved to non-collectable
> support modules (`_prefetch_buffer_support.py`,
> `_prefetch_batch_tracking_support.py`, `_prefetch_recovery_support.py`); test bodies
> moved verbatim (slice by `ast` end_lineno), imports fixed with `ruff --fix`.
> Result: `test_prefetch_buffer_integration.py` 5385→513 (+5 domain files:
> shared_batch / topic_seeds / form_plan / deleted_card /
> active_pair; `TestPrefetchBufferService` distributed across files preserving class name);
> `test_prefetch_batch_tracking_integration.py` 4508→1216 (+4:
> batch_orphan_recovery / batch_finalizing / batch_locally_live /
> batch_parallel_driver); `test_prefetch_recovery_integration.py` 4181→1093 (+3:
> recovery_target_work / recovery_download / recovery_checkpoint_events). Total 12
> new domain files + 3 support modules. `test_prefetch_quality_events.py`
> left as is (optional). Offline: integration 429 passed
> (`-n 16 --dist=load`), unit 765 passed, `ruff check tests/` clean, `src/` untouched.
> Live not run (offline stage).

Basis: report `09`. Pure mechanical move-only refactor of offline tests
(~16k lines in 4 files). Zero coverage/behavior changes — only rearranging
test classes/functions by domain files.

Target split (by contract domains):

- `test_prefetch_buffer_integration.py` (5385) → topic seeds/Korp enrichment, form
  plan/morphology quality, shared batch top-up, active-pair loop/startup,
  deleted-card repair.
- `test_prefetch_batch_tracking_integration.py` (4508) → checkpoint reconciliation,
  orphan recovery, finalizing recovery, locally-live run tracking, parallel batch
  driver.
- `test_prefetch_recovery_integration.py` (4181) → stage recovery, target-work
  recovery, download retries, checkpoint reuse/events.
- `test_prefetch_quality_events.py` (2070) → optionally keep as is or split quality/finalization/events.

Invariant: sum of collected tests before and after split identical; all green.

### How to run this stage (agent prompt in separate session)

Copy to agent in full:

```text
Task: pure mechanical move-only split of large offline prefetch integration
files by contract domains. NO changes in test logic, asserts, fixtures,
test names, or src/. Only move test classes/functions to new files plus
move necessary imports/helpers. This is an offline stage — DO NOT run any live tests.

Environment: Python project, run everything via .venv/bin/python
(and .venv/bin/ruff). Do not install anything in .venv.

Source files:
- tests/integration/test_prefetch_buffer_integration.py
- tests/integration/test_prefetch_batch_tracking_integration.py
- tests/integration/test_prefetch_recovery_integration.py
(test_prefetch_quality_events.py — optional)

Steps:
1. Baseline: N = `.venv/bin/python -m pytest tests/integration -q --collect-only | grep -c '::'`. Remember N.
2. For each file, split test classes/functions into domain groups (see "Target
   split" in plans/review-online-tests/10-live-tests-fix-implementation-plan.md).
   Common helpers/fixtures used by multiple groups move to NON-test
   module (e.g. tests/integration/_prefetch_support.py) and import;
   conftest-scoped fixtures remain in conftest.
3. Create new files tests/integration/test_prefetch_<domain>_integration.py and
   MOVE classes/functions there VERBATIM (do not rewrite logic), with their imports.
4. Remove moved code from original files (delete empty original file).
5. After EACH file: `.venv/bin/ruff check tests/integration/` and
   `.venv/bin/python -m pytest <new and affected files> -q`.
6. Final: collect-count again == N; `.venv/bin/python -m pytest tests/integration
   -q -n 16 --dist=load` green; `.venv/bin/ruff check tests/` clean.
7. Update Stage 10 status in plan to COMPLETED (number of new files/tests).

Guard:
- Invariant mandatory: number of collected tests does not change (move-only).
- If domain group unclear — group by existing class boundaries, do not invent new logic.
  Do not touch src/ or live tests.
```

Offline testing (after stage completion):

```bash
.venv/bin/python -m pytest tests/integration -q -n 16 --dist=load
.venv/bin/ruff check tests/
```

Acceptance criteria:

- Number of collected integration tests unchanged (move-only).
- All offline suites green; ruff clean.
- Domains separated into distinct files; large files reduced.

## Stage 11 (final). Full live acceptance of all tests/live

Basis: all reports + `LIVE_TEST_CONTRACT.md` + `AGENTS.md`. Run **last**, after stages 6–10
(including mandatory split in Stage 10).

Run completeness: runs **all** `tests/live` entirely (including additions in
stages 7–8 — nothing left out of scope). All runs under
`YKI_LLM_PROVIDER=google` with exported `YKI_OPENAI_API_KEY` and (for Telegram
canary) `YKI_TELEGRAM_TOKEN`/`YKI_ALLOWED_USER_IDS`. Expensive opt-in nodeids from Stage 8
included by operator decision.

If anything fails — fix it, do not fudge green result:
- real production bug revealed by live test, fix in production code (and
  align offline mocks to real behavior), see general rule above;
- outdated/overpromising test — fix the test;
- then rerun the same full scope (`tests/live`), do not narrow it, until the
  entire suite is green per acceptance criteria below.

Offline testing:

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/ruff check src/ tests/
```

Live testing, full suite:

```bash
LIVE_NODEIDS=(
  tests/live
)
# then run the common live template above + start hang-watcher
```

Acceptance criteria:

- Offline unit + integration suites green.
- Full `tests/live` green under `YKI_LLM_PROVIDER=google` with `YKI_OPENAI_API_KEY`
  present (and Telegram creds for delivery canary).
- No live test skipped due to missing credentials in a scope that requires them.
- `temp/live_latest.info`, live log, token usage artifacts and trace artifacts are
  present and interpretable.
- No `LLM_TOKEN_LIMIT_HIT`, `LLM_TOKEN_LIMIT_RECOVERED`, duplicate pytest
  controller, duplicate Vertex submit, or unexpected active Vertex Batch jobs
  remain after the run.
- Record actual call-budget from per-nodeid token-usage artifacts in
  `LIVE_TEST_CONTRACT.md`.
