# Stage 5. Live Tests of the Positive Prefetch Path

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-29.

Tests were not run. The review was performed by reading the code, contracts, and already recorded reports from stages 1-4.

Reviewed:

- `PREFETCH_CONTRACT.md`: `P1`-`P6a`, `P44`-`P46`;
- `LEARNER_FLOW_CONTRACT.md`: `LF21`-`LF25`, `LF36`-`LF41`;
- `STORAGE_CONTRACT.md`: `S20`-`S27`;
- `LLM_CONTENT_CONTRACT.md`: `LC3`-`LC5`, `LC12`, `LC26`-`LC38`;
- `LIVE_TEST_CONTRACT.md`: `LT2`, `LT4`, `LT6`, `LT37`;
- `tests/live/test_prefetch_pipeline_live.py`;
- `tests/live/conftest.py`;
- production paths:
  `src/yki/core/prefetch.py`,
  `src/yki/core/session.py`,
  `src/yki/bot/app.py`,
  `src/yki/bot/conversation.py`,
  `src/yki/db/shared_pool_repo.py`,
  `src/yki/db/repo.py`;
- offline anchors:
  `tests/integration/test_prefetch_buffer_integration.py`,
  `tests/integration/test_prefetch_batch_tracking_integration.py`,
  `tests/integration/test_prefetch_quality_events.py`,
  `tests/integration/test_session_orchestrator_integration.py`,
  `tests/integration/test_bot_conversation_integration.py`,
  `tests/unit/test_live_test_infrastructure.py`.

## Findings

### High importance. Canonical live smoke bypasses production start and wait flow

`LIVE_TEST_CONTRACT.md` marks
`test_live_prefetch_top_up_generates_cards_and_session_activates` as the canonical
full end-to-end smoke (`LT4`). The test is useful, but its end-to-end boundary is narrower than production:

- manually creates `PrefetchBufferService`
  (`tests/live/test_prefetch_pipeline_live.py:404-416`);
- manually inserts ranked pool item `ostaa`
  (`tests/live/test_prefetch_pipeline_live.py:387-388`);
- writes user mode/topics, but then directly calls private
  `_top_up_round(...)` (`tests/live/test_prefetch_pipeline_live.py:417-422`);
- `_top_up_round()` ignores `user_id` and does not read user settings
  (`src/yki/core/prefetch.py:7141-7148`);
- does not call `PrefetchBufferService.start()` or `refresh_active_topic_modes()`;
- does not perform `active_topic_modes`, pair task creation, pair wake events,
  wait for recovery readiness, or initial deleted-card/recovery cycles;
- uses `SessionOrchestrator.start_session()` and
  `activate_next_unpresented_card()` directly, instead of Telegram `session_start()`
  or background waiter path.

The production flow differs: `create_application()` builds the service with runtime
settings, Korp, corpus lists, and optional Google `BatchLLMCollector`
(`src/yki/bot/app.py:214-282`); `_post_init()` calls `prefetch.start()`
(`src/yki/bot/app.py:66-76`); `start()` launches active-pair sync,
deleted-card repair, and recovery loops (`src/yki/core/prefetch.py:2052-2077`);
`_sync_selected_topic_modes_once()` rebuilds pairs from user DB settings
(`src/yki/core/prefetch.py:7104-7139`); pair tasks go through `_top_up()` with
recovery-ready wait and wake polling (`src/yki/core/prefetch.py:2269-2312`).

What the test actually proves: prefetch with a real provider can create one
shared card for a preselected target, and the core `SessionOrchestrator` can
activate and complete it. It does not prove `P1`-`P5` or Telegram waiter
contracts `LF22`-`LF24` in a live-provider run.

Offline tests cover parts of this flow well, especially active-pair sync,
parallel pair tasks, immediate wake, recovery-ready wait, and background waiter
behavior. The live gap is the combination of these production entrypoints with a real
provider.

### Medium/high importance. Google positive path does not match runtime batch policy

The canonical test intentionally forces a single-card shared batch path on Google:

- starts with `buffer_size = 1`;
- creates a `batch_collector`;
- overrides `batch_min_requests = 1`
  (`tests/live/test_prefetch_pipeline_live.py:390-414`).

Production defaults differ: `YKI_PREFETCH_BUFFER_SIZE = 6` and
`YKI_GOOGLE_BATCH_MIN_REQUESTS = 3` in the current config/runbook, and production
passes `settings.google_batch_min_requests` to the service
(`src/yki/bot/app.py:282`). Contract `P6a` explicitly states: when the current gap is below
`batch_min_requests`, the shared multi-card batch is skipped, and the gap is filled
by sequential generator with staged recovery.

Current positive live coverage therefore has two useful but artificial forms:

- canonical smoke: one-target shared batch, because `batch_min_requests`
  is forced to `1`;
- mode/`hei` tests: direct `_top_up_round()` without `batch_collector`, so they
  use stage-level provider-default calls, which on Google are
  batch per stage, but not shared multi-card `_batch_top_up_phase`.

It does not live-test the runtime default shape, where a fresh active pair has gap `6`,
collects multiple targets, and sends a shared batch with minimum `3`. It also does not
live-test `P6a` below-min sequential fallback with Google defaults.

### Medium importance. Quality gate coverage in positive live tests is superficial

Production unit generation validates candidates twice: first local
structural checks, then `UnitValidationOutput` LLM validation
(`src/yki/core/prefetch.py:8100-8325`). This is an important `P44`/`P46` and `LC12`
boundary before saving the card.

Positive live tests mostly infer this from the fact "card exists":

- `test_live_prefetch_mode_variants_generate_valid_cards` checks that
  `LemmaTypeOutput`, `LemmaFormsOutput`, and `LearningUnitOutput` appear in
  the spy log, but does not check `UnitValidationOutput`
  (`tests/live/test_prefetch_pipeline_live.py:609-616`);
- canonical smoke also does not check the call to `UnitValidationOutput`;
- `_assert_observability_populated()` checks that completed runs have at least
  one stage call with trace IDs and state-transition events, but does not require
  a succeeded `unit_validate:*` stage
  (`tests/live/test_prefetch_pipeline_live.py:299-367`);
- no positive live test checks for absence/acceptance of quality events
  for the happy path.

Offline integration tests cover quality reject/accept/exhaustion events
much more precisely. Therefore, live positive tests are smoke tests of the provider
pipeline, not strong live evidence that the LLM validation stage remains connected to the save path.

### Medium importance. `hei` fallback test does not prove fallback, and its premise is outdated

`test_live_prefetch_invariant_lemma_hei_uses_fallback` claims:
"interjection 'hei' has <3 morphological forms -> fallback plan is used"
(`tests/live/test_prefetch_pipeline_live.py:663-669`).

Current catalog semantics do not require fallback just because the invariant has
one form. `content/lemma_form_catalog.yml` defines `A1/invariant` as one
`base` slot (`content/lemma_form_catalog.yml:459-462`), and
`_is_acceptable_form_plan()` accepts the plan when all target slots are covered,
before falling back to generic minimum-form count
(`src/yki/core/prefetch.py:11192-11201`). For `hei` a one-item `llm` plan can
be a correct non-fallback result.

The test does not check:

- `card.lemma.casefold() == "hei"`;
- `meta.lemma_type == "invariant"`;
- `meta.catalog_level == "A1"`;
- `meta.source == "fallback"` or, if renamed, `meta.source == "llm"`;
- target slot `base`;
- omitted slots / fallback-specific metadata.

It only checks that some card and some form plan exist
(`tests/live/test_prefetch_pipeline_live.py:690-702`). Without Korp and ranked pool,
the current fallback seed order makes `hei` probable, but assertions would pass even
if selection switched to another greeting lemma.

This test should either become an invariant single-slot live smoke with explicit
`hei`/metadata assertions, or be replaced by an offline forced-failure fallback
test. In its current form, its name overpromises.

### Low/medium importance. Mode variants prove prompt routing more than mode behavior

`test_live_prefetch_mode_variants_generate_valid_cards` keeps YKI and REAL_LIFE
in one nodeid, as required by `LT6`, but each case uses its own
`service.sqlite` and `shared_pool.sqlite`
(`tests/live/test_prefetch_pipeline_live.py:563-599`). It does not check that both
modes can coexist in one shared pool for one topic, or that
mode-scoped uniqueness/storage separation works in a live run.

The strongest assertions:

- a card exists with `card.mode == case["mode"]`;
- generation prompt contains either `yki` or `real_life_dialogue`;
- target form/focus markers are present, and legacy `form_slot_1` is absent
  (`tests/live/test_prefetch_pipeline_live.py:621-645`).

This is useful prompt-routing coverage. It does not prove real-life
register quality beyond the production validator path and currently does not check that
`UnitValidationOutput` was run. Offline tests remain the main coverage for
storage partitioning and prompt-shape details.

### Low/medium importance. Completion session assertions are weaker than the contract

The canonical smoke test obtains the exact correct answer, checks
`correct_feedback.is_correct is True`, then calls `complete_unit()`
(`tests/live/test_prefetch_pipeline_live.py:500-511`). Production
`complete_unit()` should increment both `units_completed` and `units_correct`,
save the local card, advance the local topic cursor, and best-effort mark
the shared card as presented (`LF39`, `S21`; implementation at
`src/yki/core/session.py:232-328`).

The live test currently allows `stats["units_correct"] in (0, 1)`
(`tests/live/test_prefetch_pipeline_live.py:512-514`) and only checks that
one local card exists. It does not check:

- `units_correct == 1`;
- `topic_card_pointer` advanced to the shared card id;
- shared card switched to `is_presented=True`;
- unpresented buffer count decreased after completion.

Offline `SessionOrchestrator` tests cover these details, but the canonical live
smoke will not catch live-only regressions in final session accounting or
shared-presented marking.

## What the tests actually cover

`test_live_prefetch_top_up_generates_cards_and_session_activates`:

- prefetch with a real provider for fixed B2 topic
  `shopping.financial_comparison`;
- forced target lemma `ostaa` via manually seeded ranked pool;
- on Google — forced one-card shared batch path;
- persisted shared card shape and B2 `verb_full` metadata;
- direct core session start and shared-card activation;
- wrong-answer feedback via explicit online transport;
- response chaining when the provider supports it;
- exact correct-answer short-circuit without additional feedback LLM call;
- local card persistence and basic presence of trace/stage-call.

`test_live_prefetch_mode_variants_generate_valid_cards`:

- direct top-up for `Mode.YKI` and `Mode.REAL_LIFE`;
- hardcoded A1 grocery ranked pool;
- prompt branch marker for YKI vs real-life;
- stable catalog form-focus marker in prompt, not legacy `form_slot_1`;
- persisted card mode and minimal form-plan existence;
- basic observability presence and Google batch transport labels.

`test_live_prefetch_invariant_lemma_hei_uses_fallback`:

- direct top-up for `greetings.basic_hello` without ranked pool/Korp;
- fallback seed selection path, likely starting with `hei`;
- existence of one saved card and one form plan;
- basic presence of observability and Google batch transport labels.

## Discrepancies with runtime flow

- Live positive tests call `_top_up_round()` directly; production starts
  via `PrefetchBufferService.start()` plus active-pair sync and per-pair tasks.
- User settings are written in canonical smoke, but are not the source of
  generated active pair because `_top_up_round()` is called explicitly.
- Canonical smoke bypasses Korp/topic-seed expansion via manual seed `ostaa`;
  mode variants also manually seed a hardcoded ranked pool.
- `hei` does not use Korp and ranked pool, so it tests deterministic
  fallback seed selection, not topic-seed expansion.
- Telegram `/lesson` waiter behavior is not covered by these live tests; it
  is covered offline in conversation integration tests.
- Google shared batch is forced into a one-request shape, which production avoids
  with `batch_min_requests=3`.
- Mode variants run with separate shared DBs per mode, not one
  shared DB for both mode partitions.

## Where names and comments overpromise

- "Full prefetch pipeline" in the file header is too broad for these three positive
  tests: topic-seed/Korp expansion and production startup are mostly bypassed.
- `test_live_prefetch_top_up_generates_cards_and_session_activates` is a strong
  provider + core-session smoke, but not a Telegram/session-start/waiter activation
  test.
- `test_live_prefetch_invariant_lemma_hei_uses_fallback` overpromises fallback and
  currently does not prove `hei`.
- "Mode variants generate valid cards" is accurate at schema/prompt-routing level,
  but should not be read as proof of register quality for humans.

## Questions before changes

1. Should `LT4` remain a focused provider smoke, or is a second cheap live
   nodeid needed that runs `start()` + `refresh_active_topic_modes()` with one
   active pair? My conclusion: keep the focused smoke, and add a narrow live startup/pair-sync
   canary only if live budget allows.
2. Should Google positive live coverage include one runtime-default
   multi-target shared batch (`buffer_size >= 3`, `batch_min_requests=3`)?
   My conclusion: yes, but possibly not in the canonical B2 `ostaa` smoke, because
   cost and latency would increase.
3. Should `P6a` below-min sequential fallback be live-tested? My conclusion:
   probably better left offline integration, unless there was prior drift in
   real Google behavior around single-request batch avoidance.
4. Should `hei` be a fallback test or an invariant single-slot test? My conclusion:
   make it an invariant single-slot test and check `lemma_type/source/slot`.
   Forced fallback is already more deterministically tested offline.
5. Should positive live tests check `UnitValidationOutput` /
   `unit_validate:*` stage calls? My conclusion: yes. This is a low-cost check that
   directly strengthens the quality-gate boundary without local Finnish quality evaluation.

## Recommendations for future change plan

1. Strengthen canonical smoke without increasing LLM cost: check
   `units_correct == 1`, cursor advancement, and shared card `is_presented=True`
   after successful completion.
2. Add live assertions that for generated cards there is at least one
   succeeded `unit_validate:*` stage call, or check `UnitValidationOutput`
   via spy where available.
3. Rename and tighten the `hei` test: check that the generated card is exactly
   for `hei`, metadata is `A1/invariant`, slot is `base`, and explicitly decide whether
   the source should be `llm` or `fallback`.
4. Consider a separate small live canary check of startup via `service.start()`
   or `refresh_active_topic_modes()` and preseeded ranked pool, then wait for one
   card. Keep it separate from the expensive B2 canonical smoke.
5. If live budget allows, add one Google-only runtime-default
   shared-batch canary with `batch_min_requests` at default and at least three cheap A1
   targets.

## Next stage

Stage 6: live tests of recovery / Vertex batch. There it is necessary to separately verify that
`test_live_prefetch_batch_recovery_full_flow` does not overpromise crash-window
coverage and truly corresponds to durable work-item state machines,
checkpoint single-submit, recovery semantics, and observability events.
