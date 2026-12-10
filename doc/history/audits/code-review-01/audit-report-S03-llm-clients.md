# Audit S03: LLM clients, retries, transport, trace sink - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-10. Scope status: complete.
Files: `src/yki/llm/client.py` (2,020 - line by line), `src/yki/llm/trace_sink.py` (544),
`src/yki/llm/schemas.py` (201), `src/yki/config.py` (236), `src/yki/defaults.py` (65).
Baseline: 104/104 area-specific tests pass (google client, schemas, trace sink, settings).

## Summary for later sessions

- **Layer is solid overall.** Main invariants are satisfied: single-submit boundary C22
  is implemented carefully (every `_generate_batch` retry branch checks
  `tracked_stage_submit` and refuses internal resubmit through `_raise_after_tracked_submit`);
  all retry loops are finite; MAX_TOKENS from batch response triggers the same token
  expansion as the online path (section 16 satisfied).
- Main finding: **reasoning effort is completely ignored by GoogleLLMClient** on both
  transports - the documented split-effort behavior (section 16) does not work on the
  default provider.
- Token expansion is effectively capped at `3 x 256 = +768` tokens; ceiling
  `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING=15360` is unreachable from any default start
  limit - the ceiling is decorative.
- Trace sink: payload is built fresh per call -> **handoff F-01-9 from S01 closed:
  no active bug** (mutation in record_trace affects a one-shot dict). All 4 `record_*`
  methods are genuinely best-effort (try/except + warning), and client `_trace_*`
  wrappers are also protected - double layer.
- `AsyncOpenAI(..., max_retries=0)` in both clients - SDK retries disabled; only the
  client loop retries. No retry multiplication.
- Stable trace id (`sha256(call_kind, provider, job, custom_id)`) deduplicates repeated
  batch-trace writes on resume - original trace is preserved (supports C23).
- For S04: `BatchRequest(..., record_collector_traces=False)` in single path;
  `collector.fork()` must share usage state with parent (otherwise
  `token_usage_totals` accounting breaks); `submit_detached`/`poll_and_download`/
  `resume_job` are key points. Untracked batch path creates a NEW Vertex job on every
  retry (see F-03-6).

## Findings

### F-03-1: Reasoning effort is silently ignored by GoogleLLMClient - split-effort from section 16 does not work on the default provider [MEDIUM] [confidence: high]
- Where: `src/yki/llm/client.py:1051-1059` (`_generate_online`: kwargs = model,
  messages, response_format, max_tokens - `effort` from signature is passed nowhere),
  `:1287` (`_generate_batch`: `del effort`); `batch_collector.py` also has no
  thinking/reasoning configuration in payload.
- What happens: `YKI_REASONING_EFFORT` (default low) and
  `YKI_TOPIC_SEEDS_REASONING_EFFORT` (default high) are validated, documented
  (AGENTS section 4, section 16 "Split reasoning effort": "Topic lemma generation ...
  uses high ... This keeps normal lesson generation cheaper while allowing deeper
  reasoning for topic pool curation") and passed by call sites - but with
  `YKI_LLM_PROVIDER=google` (default!) they affect nothing. Gemini receives its default
  thinking budget for all tasks equally. Documented config behavior is implemented only
  for OpenAI.
- Impact: not a crash, but a mismatch between intended business logic and reality:
  topic-seed curation does not get the promised stronger reasoning, normal generation
  does not get the promised cost reduction; operator attempts to tune these knobs on
  Google provider are useless and misleading.
- Fix plan: either (a) pass effort into the OpenAI-compatible endpoint
  (`reasoning_effort` supported for Gemini thinking models) and into batch payload
  (`generationConfig.thinkingConfig.thinkingBudget` with low/medium/high mapping), or
  (b) explicitly document in client docstring and AGENTS section 16 that effort is
  OpenAI-only. Option (a) is preferred - config already promises this behavior.
  Test: online-call kwargs and batch payload contain reasoning config.
- Fixed: 540d39b (FS11)

### F-03-2: Token expansion is capped at +768 tokens from start limit - configured ceiling 15360 is effectively unused (retry policy/documentation, not a defect) [LOW] [confidence: high]
- Where: `src/yki/llm/client.py:49-50` (`MAX_OUTPUT_TOKENS_RETRY_LIMIT = 3`,
  `MAX_OUTPUT_TOKENS_RETRY_STEP = 256`), `_expand_max_output_tokens` (`:597-603`,
  `:1738-1744`).
- What happens: max 3 retries by +256 tokens = +768 from starting limit. With defaults:
  prefetch-unit 12288 -> max 13056; topic-seeds 6144 -> 6912; feedback 1024 -> 1792.
  Contract ceiling is an upper boundary (clamp), not a promise to reach it from every
  default (tests check it exactly as clamp), so there is no contract violation. The
  mismatch is in expectations: knob `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING=15360`
  suggests a large expansion reserve, while actual reserve is at most +768; if the model
  systematically exceeds the limit more deeply, generation fails permanently, and on the
  batch path each of 3 retries is a separate Vertex job with minutes of waiting.
- Impact: retry-policy and documentation issue, not confirmed defect. Practical result:
  unrecoverable failures when start budget is more than 768 tokens too low; false sense
  of margin from the ceiling setting.
- Fix plan: make expansion proportional (for example x1.5 from current, clamped to
  ceiling) or make the last retry jump directly to ceiling; or explicitly document actual
  maximum expansion. Update `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING` description in
  AGENTS section 4. Test: 12288 -> ceiling reachable in <=3 retries (if changing step).
- Fixed: 540d39b (FS11)

### F-03-3: `resume_batch_job` does not recognize MAX_TOKENS - token-limit signal is lost on recovery path [LOW] [confidence: high]
- Where: `src/yki/llm/client.py:1915-2020` - loop over custom_ids checks only
  `parsed`/`_coerce_batch_parsed_output`; `_is_incomplete_batch_result` is not called;
  truncated MAX_TOKENS result gives generic
  `RuntimeError("Resumed batch job ... did not contain parseable output")`.
- What happens: section 16 requires "Batch result parsing must preserve candidate
  finishReason values so MAX_TOKENS ... still triggers the same token-budget retry
  loop". In resume path, resubmit is forbidden (C22) - that is correct, but the signal
  (`LLM_TOKEN_LIMIT_HIT` log / distinguishable error for `token_limit_expanded` event and
  expanded budget of next durable attempt) is not generated: next attempt uses the same
  limit and will likely hit it again.
- Fix plan: in `resume_batch_job`, after parse failure, check
  `_is_incomplete_batch_result(batch_result)` and raise a distinguishable exception
  (for example `LLMTokenLimitError` with metadata) or include a marker in error text that
  `_execute_stage_checkpoint` maps to `token_limit_expanded` event and increased
  `max_tokens` for the next attempt. Passed to S05 to verify error mapping.
- Fixed: 602e0fd (FS04) - typed `LLMTokenLimitError` (with budget metadata) /
  `LLMBatchOutputUnparseableError` on resume and tracked-submit paths; checkpoint layer
  emits `token_limit_expanded` and expands budget for the next durable attempt.

### F-03-4: Vertex access token refreshed only before first online-call attempt [LOW] [confidence: medium]
- Where: `src/yki/llm/client.py:1050` (`await self._ensure_access_token()` - once before
  retry loop); 401 is not part of `_is_transient_api_error` ({408, 429, 499, 5xx}).
- What happens: if token expires between ensure and Nth retry (retry chain with sleeps +
  long generation), request fails with 401 -> non-transient -> entire call fails. Window
  is narrow (token lifetime ~1 h), but possible in long feedback sessions.
- Fix plan: call `_ensure_access_token()` at the beginning of every loop iteration (cheap
  with valid token) and/or treat 401 as transient once with forced refresh.
- Fixed: 540d39b (FS11)

### F-03-5: Usage accounting does not cover non-shared collectors [LOW] [confidence: high]
- Where: `src/yki/llm/client.py:870-883` (`token_usage_totals` sums only
  `self._shared_batch_collector`), `:926-984` (`create_batch_collector` with explicit
  `gcs_bucket_name`/`poll_interval_sec` different from config returns collector NOT
  stored as shared).
- What happens: batch usage through such collector does not enter client totals - live
  test cost reporting is understated. Runtime currently always calls without overrides
  (-> shared + fork), so impact is dormant.
- Fix plan: keep a list of all created collectors (or aggregate usage through shared
  counter object), or forbid overrides outside tests.
- Fixed: 540d39b (FS11)

### F-03-6: Untracked batch path can create up to ~13 Vertex jobs for one logical call [LOW] [confidence: high]
- Where: `src/yki/llm/client.py:1346-1615` - retry counters are independent
  (api=3, json=4, missing=2, token=3), every retry = new `submit_detached` +
  `poll_and_download` (30-second poll, minutes per job).
- What happens: in the worst case, one `generate(transport=batch)` without stage hook
  creates 1+3+4+2+3 = 13 sequential Vertex jobs and hours of waiting. This is by design
  (without durable tracking, retry = new job), but worst-case completeness is not
  documented, and calling code (for example lemma-type voting) can multiply it by its
  own attempts.
- Fix plan: document in AGENTS section 16; consider a total attempt budget per call
  (for example max 6 jobs) instead of independent counters.
- Fixed: 540d39b (FS11)

## Checked - no issues found

- **C22 single-submit boundary**: after `tracked_stage_submit=True`, ALL branches
  (exception, missing result, MAX_TOKENS, parse-fail, missing-parsed) go through
  `_raise_after_tracked_submit` -> RuntimeError without second submit; trace is written
  before raise. Checked branch by branch (`client.py:1373-1614`).
- **Retry termination**: all 4 counters are finite, on exhaustion -> `break` ->
  RuntimeError with clear message and trace. Token expansion is monotonic and capped by
  ceiling (see F-03-2 about practical unreachability).
- **Error classification**: transient API = {APIConnection, APITimeout, InternalServer,
  RateLimit} + statuses {408, 429, 499, 5xx}; JSON-parse heuristics; batch variant is
  broader (strings "timeout/tempor/connection/429"). 429 logged as ERROR on exhaustion.
- **Transport**: `live -> provider_default`, provider_default -> batch on Google;
  `requested_transport` stored separately from resolved for traces (supports C20);
  unknown transport -> loud ValueError.
- **MAX_TOKENS from batch** (`_is_incomplete_batch_result`) - tolerant recognition
  (MAX_TOKENS / FINISH_REASON_MAX_TOKENS / LENGTH / substrings) in main batch path
  triggers the same expansion (section 16 OK; exception is resume path, F-03-3).
- **Trace sink**: payload is fresh per call (**handoff F-01-9 closed - no active bug**);
  all record_* in try/except; `_LAST_TRACE_ID`/`bind_trace_context`/retry-stats are
  contextvars, isolated between tasks, reset in finally; stable trace id deduplicates
  resume writes (original preserved - C23).
- **Trace sanitization**: `_trace_json_value` removes `parsed`/`output_parsed`/
  `parsed_arguments` at every nesting level (section 16 "Trace payload normalization"),
  robust to Pydantic models of all versions (`_trace_model_dump` with fallbacks).
- **`max_retries=0`** on AsyncOpenAI in both clients - no hidden SDK retry multiplication
  by client retries.
- **custom_id collisions**: id unique inside job (one request per job in single path) -
  cross-call collisions safe.
- **`_ensure_access_token`** - double-checked under `_refresh_lock`, refresh in
  `to_thread` (event loop not blocked); `_load_project_id` - loud ValueError.
- **Bucket name**: deterministic derivation <=63 chars, sanitization, sha1 suffix.
- **schemas.py**: `exercise_type` regex strict (section 16); optional fields with
  defaults - ValidationError on legal response unlikely; string-form coercion for test
  payloads; `_strip_phase_heading` - narrow heuristic, false positives in
  Finnish/Russian dialogues unlikely.
- **config.py/defaults.py**: all values match AGENTS section 4 table; validators
  normalize and reject garbage; paths resolved from PROJECT_ROOT; `local_db_dir`
  correctly overrides `db_dir`.
- 104/104 area-specific tests pass.

## Passed to other sessions

- **S04**: `collector.fork()` must share usage state with parent (otherwise
  Google-client `token_usage_totals` loses batch usage - check); `record_collector_traces=False`
  in single path - whether item traces are lost; phase idempotency of
  `submit_detached`/`poll_and_download`/`resume_job`.
- **S05**: F-03-3 - how `_execute_stage_checkpoint` maps resume-path error
  ("did not contain parseable output") and whether it emits `token_limit_expanded`;
  handling empty `last_trace_id()` (sink failed -> trace_id="").
- **S11**: F-03-1 - if decision is "document, not implement", update AGENTS sections 4/16.

## Not covered

- Full `batch_collector.py` - S04 scope (only call boundaries checked here).
- Live behavior of Vertex OpenAI-compatible endpoint with `reasoning_effort` was not
  checked (no live access during audit) - F-03-1 fix plan requires live validation.
