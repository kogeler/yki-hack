# Stage 4. Live Tests of Raw LLM Schemas and Morphology

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-29.

Tests were not run. The review was performed by reading the code, contracts, and static verification of catalog data.

Reviewed:

- `LLM_CONTENT_CONTRACT.md`: `LC1`-`LC8`, `LC13`-`LC17`, `LC22`-`LC24`, `LC34`, `LC35`, `LC42`-`LC50`;
- `LIVE_TEST_CONTRACT.md`: `LT3`, `LT7`, live inventory;
- `tests/live/test_llm_responses_live.py`;
- `tests/lemma_type_resolution_helper.py`;
- `src/yki/llm/schemas.py`;
- `src/yki/llm/prompts.py`;
- `src/yki/llm/client.py`;
- `src/yki/core/lemma_form_catalog.py`;
- `src/yki/core/lemma_type_resolution.py`;
- `src/yki/core/prefetch.py`;
- `src/yki/core/corpus_profiles.py`;
- `content/lemma_form_catalog.yml`;
- offline coverage anchors:
  `tests/unit/test_lemma_type_resolution.py`,
  `tests/unit/test_lemma_form_catalog.py`,
  `tests/unit/test_prefetch_form_plan_normalization.py`,
  `tests/integration/test_prefetch_buffer_integration.py`,
  `tests/integration/test_prefetch_quality_events.py`.

## Findings

### High importance. Strict live case B2 `verb_full` is not synchronized with the current catalog

`test_live_known_lemma_forms_cover_catalog_extremes` expects that the B2 block of the catalog `verb_full` for `ostaa` has size `67` and includes earlier slots:
`inf1_basic`, `ind_pres_act_aff_3sg`, `ind_past_act_aff_3sg`
(`tests/live/test_llm_responses_live.py:208-223`).

Current runtime catalog data do not match this expectation:

- `content/lemma_form_catalog.yml` defines `B2/verb_full` as 11 B2-level slots,
  starting with `part_va_active`, `inf2_ine`, `pass_perf_aff`
  (`content/lemma_form_catalog.yml:1138-1236`);
- unit snapshot explicitly expects `("B2", "verb_full"): 11`
  (`tests/unit/test_lemma_form_catalog.py:62-81`);
- at runtime, `LemmaFormCatalog.get_level_type_block()` returns exactly one
  level block and does not merge lower levels (`src/yki/core/lemma_form_catalog.py:268-269`);
- production form planning uses exactly this block for topic CEFR level
  (`src/yki/core/prefetch.py:10193-10195`).

Therefore, the live test is outdated relative to the codebase even before any provider call. On the current catalog, a model following the contract should not return old A1/A2 slots for the B2 target block, because the prompt requires taking slot ids from the passed target catalog block (`src/yki/llm/prompts.py:500-511`, `src/yki/llm/prompts.py:540-555`).

Risk: full provider acceptance may fail due to local catalog and test desynchronization, not due to real provider drift. With the current `expected_catalog_size=67`, the test will fail at the `expected_forms` check, so the strict live case must be synchronized with the current catalog block before running full provider acceptance.

### Medium importance. Live test of topic seeds covers only generation schema, not runtime validation path

`test_live_topic_seeds_schema` calls only `build_topic_seeds_user_prompt()` and one call to `live_llm.generate(..., schema=TopicSeedsOutput)`
(`tests/live/test_llm_responses_live.py:157-184`).

The production topic seeds flow is two-stage:

1. generates candidates via `build_topic_seeds_user_prompt()`;
2. normalizes candidates;
3. enriches each candidate with Korp frequency data and corpus profiles;
4. validates and cleans via `build_topic_seeds_validate_user_prompt()`;
5. adds accepted lemmas to the `lemma_pool`
   (`src/yki/core/prefetch.py:9463-9552`, `src/yki/core/prefetch.py:9591-9609`).

This two-stage behavior is the real contract in `LC48`.
The live test checks only `isinstance(seeds, TopicSeedsOutput)` and
`len(seeds.lemmas) >= 5` (`tests/live/test_llm_responses_live.py:182-184`).
It does not check:

- absence of duplicates;
- absence of existing lemmas leaking back into the result;
- that only Finnish lemmas in dictionary form are returned;
- absence of CQP patterns or multi-word strings;
- validation schema behavior on enriched candidate profiles.

Offline/integration tests cover most of the pipeline on fakes, but this direct live nodeid is a raw generation canary, not a live canary for the final accepted-list boundary in `TopicSeedsOutput`.

### Medium importance. Topic-seed prompt uses hardcoded corpus profile and only `real_life`

The live test topic seeds hardcode:

- `mode="real_life"`;
- `OPENSUB_FI_2017` weight `0.75`;
- `KLK_FI_V2_2021` weight `0.25`
  (`tests/live/test_llm_responses_live.py:165-170`).

These values currently match `default_corpus_profiles_for_mode(Mode.REAL_LIFE)`
(`src/yki/core/corpus_profiles.py:44-55`), but they are not taken from the runtime map. The same test file lacks a YKI topic-seed prompt case, so it does not cover the YKI profile, which includes `YLENEWS_FI_2024_S`
(`src/yki/core/corpus_profiles.py:31-42`).

This overlaps with the Korp finding from stage 3: corpus/profile drift is easy to miss when live tests carry their own literals.

### Medium importance. Deterministic retry for lemma type is performed, but live assertions do not check stability metadata

The live morphology helper imports `resolve_lemma_type_with_retries()` from
`tests/lemma_type_resolution_helper.py`
(`tests/live/test_llm_responses_live.py:16-17`, `tests/live/test_llm_responses_live.py:78-93`).
This helper uses common production resolution primitives:
`advance_lemma_type_resolution()`, `choose_lemma_type_tie_break()`,
`heuristic_lemma_type()` and optional nondeterminism event recording
(`tests/lemma_type_resolution_helper.py:11-18`,
`src/yki/core/lemma_type_resolution.py:13-152`).

Thus, the direct live test indeed passes through deterministic
two-vote/tie-break logic. But live assertions keep only the final
`lemma_type` and discard
`attempted_types`, `had_nondeterminism` and `used_fallback`
(`tests/live/test_llm_responses_live.py:42-52`, `tests/live/test_llm_responses_live.py:95-96`).
All catalog-extreme cases set `deterministic_runs=1`
(`tests/live/test_llm_responses_live.py:193-238`), so they do not repeat
independent resolution after the cache helper.

Risk: live run may pass after nondeterministic resolution was fixed by retry/tie-break logic, but this will not be visible in the test result. For production robustness, this may be acceptable, but coverage is weaker than the stage 4 plan formulation about "deterministic lemma-type retries".

### Medium importance. Raw morphology test checks provider output, not production finalization of form plan

`_resolve_live_target()` performs:

1. lemma-type resolution;
2. `LemmaFormsOutput` generation;
3. `LemmaFormsOutput` validation with `previous_response_id=response_id`;
4. direct assertions on `validated_output.forms`
   (`tests/live/test_llm_responses_live.py:97-154`).

Production `_ensure_lemma_form_plan()` does more:

- validates existing stored plans before reuse;
- normalizes structured output into `ResolvedFormPlan`;
- handles duplicate surface forms and invalid/missing slot ids;
- runs bounded regeneration after quality rejection;
- saves source/meta/fallback data;
- records observability events
  (`src/yki/core/prefetch.py:10170-10670`,
  `src/yki/core/prefetch.py:11107-11181`).

Offline tests cover these mechanics well, e.g., duplicate-form
normalization (`tests/unit/test_prefetch_form_plan_normalization.py:14-74`),
quality-gate retry prompts (`tests/integration/test_prefetch_buffer_integration.py:3740-3893`)
and fallback metadata on validation failure
(`tests/integration/test_prefetch_quality_events.py:924-943`).

Therefore, the live test is a strict check of provider prompt/schema, not a
production-faithful form-plan test. This is a useful boundary, but it should not be considered coverage of storage/fallback/observability behavior.

### Low/medium importance. Response chaining is performed but not verified

The raw morphology helper passes `previous_response_id=response_id` from the generation call to the validation call (`tests/live/test_llm_responses_live.py:98-137`). This implements OpenAI response chaining syntax and, for Google, the ignored/synthetic response-id contract.

But the test does not inspect traces or spy calls to prove that:

- OpenAI actually received `previous_response_id`;
- Google ignored it but still returned a synthetic id;
- validation quality changed due to chaining.

Provider code implements the expected separation: OpenAI passes
`previous_response_id` (`src/yki/llm/client.py:331-371`), and Google documented
behavior: `previous_response_id`/`prompt_cache_key` are ignored, while
returning a synthetic id (`src/yki/llm/client.py:778-785`,
`src/yki/llm/client.py:1566-1597`).
So this is not a functional bug in the test, but a coverage boundary.

### Low importance. `LemmaFormsOutput` schema is backward compatible with bare strings despite slot-aware contract in `LC15`

`LemmaFormsOutput` still converts `forms=["olla"]` to `{"form_fi": "olla"}`
(`src/yki/llm/schemas.py:179-190`). This compatibility is actively used in fake-backed tests. The live catalog-extreme test later requires expected slot ids in
`validated_forms.forms`
(`tests/live/test_llm_responses_live.py:260-284`), so it should fail if the live provider returns bare strings for checked slots.

This is a reasonable direct-live strictness layer, but the schema alone is softer than
`LC15`. Strictness currently resides in the live test and runtime normalization, not only in Pydantic validation.

## What raw LLM live tests actually cover

- Provider can return parseable `TopicSeedsOutput` for direct generation prompt with real model transport (`tests/live/test_llm_responses_live.py:157-184`).
- Provider can resolve selected lemma types via deterministic helper and generate/validate `LemmaFormsOutput` for:
  - invariant/interjection `hei`;
  - large verb case `ostaa`;
  - consonant-gradation noun `kauppa`
    (`tests/live/test_llm_responses_live.py:187-284`).
- Lemma-form prompts are built from real `LemmaFormCatalog.load()` payload and target block filtering (`tests/live/test_llm_responses_live.py:73-110`).
- Google raw LLM tests use provider-default transport because the live wrapper passes transport unchanged (`tests/live/conftest.py:54-117`), and `GoogleLLMClient.generate()` maps provider-default to batch
  (`src/yki/llm/client.py:1059-1098`).
- Token-limit protection from live infrastructure applies to these tests with the logger-scope caveat already fixed in stage 2.

## Where it diverges from runtime flow

- Topic seeds: live test calls only generation; runtime follows generation with Korp enrichment and validation before storage.
- Topic corpus profile: live test hardcodes one real-life profile; runtime takes profiles from `default_corpus_profiles_for_mode()`.
- Lemma type: live test uses test helper mirroring production primitives but does not create durable stage calls or production observability events.
- Lemma forms: live test uses raw generate/validate calls and direct assertions; runtime runs `_ensure_lemma_form_plan()` with current-plan revalidation, normalization, retries, fallback, storage, and observability.
- Response chaining: live test passes `previous_response_id` but does not verify provider-specific forwarding/ignore semantics.

## Where tests overpromise

- `test_live_known_lemma_forms_cover_catalog_extremes` claims to cover
  "smallest and largest explicit catalog blocks" (`tests/live/test_llm_responses_live.py:187-188`),
  but the current expected B2 size `67` is not the current explicit
  `B2/verb_full` block. The intent of the name/contract remains useful; case data are outdated.
- The stage/inventory formulation "Raw provider schema validation for topic seeds"
  is accurate. It should not be read as coverage of the final `LC48` accepted topic-seed pipeline until validation/enrichment live nodeid is added.

## Weak or outdated checks

- `expected_catalog_size=67` and old `ostaa` expected slots are outdated for current
  `B2/verb_full`.
- Topic-seed live assertion `len(seeds.lemmas) >= 5` is weak for schema/content
  quality: it does not check normalized lemma shape, duplicates, or exclude-list compliance.
- No direct live call to `build_topic_seeds_validate_user_prompt()`.
- No YKI topic-seed prompt case with YKI corpus profile.
- No real-life lemma-form/register-filtering morphology case.
- No assertion that lemma-type resolution avoided fallback or
  nondeterministic tie-breaks in strict catalog-extreme cases.

## Questions before fixes

1. Should the strict `ostaa` case target current `B2/verb_full` slots
   (`part_va_active`, `inf2_ine`, `pass_perf_aff`, etc.) or move to A1/A2
   CEFR level if the intended gold forms are `inf1_basic`, present 3sg, and past 3sg? My conclusion: update the case to current catalog semantics; do not keep `67`.
2. Should the topic-seed live test remain a cheap generation-only smoke, or
   add a second validation call with small synthetic enriched candidates? My conclusion: add one validation call if full provider acceptance should cover `LC48`.
3. Should strict morphology live assertions fail on any
   nondeterminism/fallback in lemma-type resolution? My conclusion: at least check `used_fallback is False` and output `attempted_types` in failure messages.
4. Should raw LLM live tests take corpus profiles from
   `default_corpus_profiles_for_mode()`? My conclusion: yes, to avoid yet another drift due to hardcoded profile.

## Recommendations for future change plan

1. First fix the B2 `ostaa` catalog-extreme case. Either replace expected
   size with runtime block size and check B2 slots, or choose a lower
   CEFR if the old slots are the intended gold forms.
2. Strengthen `test_live_topic_seeds_schema` with local normalization assertions:
   lowercase-ish single-token lemma shape, uniqueness, and absence of existing lemmas.
3. Add direct live topic-seed validation smoke via
   `build_topic_seeds_validate_user_prompt()` and runtime corpus profile data.
4. Record and check lemma-type resolution metadata in strict morphology
   cases: final type, attempted types, no fallback, and optionally no
   nondeterminism for gold cases.
5. Leave production storage/fallback/observability coverage mainly
   offline and in prefetch live tests; raw LLM tests should remain
   provider/prompt/schema canaries.

## Next stage

Stage 5: live tests of positive prefetch path. There it is necessary to check canonical
smoke, mode variants, and `hei` fallback test against real
`PrefetchBufferService.start()`, active-pair sync, background waiter,
batch/sequential split, quality gate, storage, and learner-flow contracts.
