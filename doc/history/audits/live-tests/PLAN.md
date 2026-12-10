# Live/Online Tests Review Plan

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Goal: to step-by-step review `tests/live/` without running live tests and without code changes, because these tests are expensive, long, and may consume real LLM/Vertex resources. All reports for the stages are saved in this directory.

## Working Rules

- Do not run tests unless the user explicitly requests it in a separate message.
- First read relevant contracts, then tests and production code.
- For each stage, record:
  - which files and contract points were reviewed;
  - what the test actually covers;
  - where the test diverges from the runtime flow;
  - where the test overpromises in the name/comments;
  - which checks look weak or outdated;
  - which questions need to be resolved before making changes.
- All reports in this directory should be written in Russian. English is reserved only for file names, tests, functions, variables, commands, contract identifiers, log markers, and short quotes from code/comments.
- Do not change production code or the tests themselves during review stages.

## Stages

1. **Inventory and Flow Boundaries** — completed in
   `01-inventory-and-flow-boundaries.md`.
   Check the list of live tests, contracts, fixtures, entry points, and the most obvious divergences from the runtime flow.

2. **Live Tests Infrastructure / conftest / runbook** — completed in
   `02-live-infrastructure-conftest.md`.
   Deeply review `tests/live/conftest.py`, xdist behavior, artifact collection,
   token usage, trace sink, handling of token-limit signals, explicit environment,
   compliance with `LIVE_TEST_CONTRACT.md` and `AGENTS.md`.

3. **Korp Live Tests**.
   Review `test_korp_client_live.py` against runtime corpus profiles,
   `HttpKorpClient`, fallback strategies, corpus name drift, coverage of
   `YLENEWS_FI_2024_S`, invalid-corpus behavior, and real Korp usage in prefetch.
   Completed in `03-korp-live-tests.md`.

4. **Raw LLM Schema and Morphology Live Tests**.
   Review `test_llm_responses_live.py` against `LLM_CONTENT_CONTRACT.md`,
   prompt builders, catalog loading, deterministic lemma-type retries,
   response chaining, corpus profiles by modes, and strict catalog-extreme cases.
   Completed in `04-raw-llm-schema-morphology.md`.

5. **Prefetch Positive Path Live Tests**.
   Review `test_live_prefetch_top_up_generates_cards_and_session_activates`,
   `test_live_prefetch_mode_variants_generate_valid_cards`, and
   `test_live_prefetch_invariant_lemma_hei_uses_fallback` against the real
   `PrefetchBufferService.start()`, active-pair synchronization, background wait task,
   batch/sequential paths, quality gate, storage, and learner-flow contracts.
   Completed in `05-prefetch-positive-path-live-tests.md`.

6. **Prefetch Recovery / Vertex Batch Live Tests**.
   Review `test_live_prefetch_batch_recovery_full_flow` against durable
   state machines for work-item, checkpoint single-submit, batch job lifecycle,
   recovery semantics, observability events, and claimed crash window coverage.
   Completed in `06-prefetch-recovery-vertex-batch.md`.

7. **TTS and Telegram Callback Live Tests**.
   Review `test_tts_openai_live.py` against `OpenAITTSService`,
   `session_tts_callback`, cache key boundaries, speed/mode/user isolation,
   active session recovery, allowlist, and Telegram message/voice behavior.
   Completed in `07-tts-telegram-callback-live-tests.md`.

8. **Coverage Matrix and Proposed Change Plan**.
   Summarize all findings into a matrix:
   - what to keep live;
   - what is cheaper to move to offline integration/unit;
   - which live nodeids to add/rename/narrow;
   - which tests are outdated or overpromising;
   - what minimal safe set of fixes to do first.
   Completed in `08-coverage-matrix-and-change-plan.md`.

9. **Review of Test Structure, Redundancy, and Optimization**.
   Review the current live/offline test structure, identify redundant,
   overlapping, or too expensive checks, and define steps to optimize test structure without losing contract coverage.
   Completed in `09-structure-redundancy-optimization.md`.

## Current Status

- Stage 1 completed.
- Stage 2 completed.
- Stage 3 completed.
- Stage 4 completed.
- Stage 5 completed.
- Stage 6 completed.
- Stage 7 completed.
- Stage 8 completed.
- Stage 9 completed.
- All review stages completed. The next logical step: select the first set of implementation fixes from the recommendations of stages 8-9.
