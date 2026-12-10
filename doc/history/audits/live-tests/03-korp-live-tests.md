# Stage 3. Korp Live Tests

> Historical completed live-test audit record. See the [history index](../../README.md); use the
> current live-test contract and universal runner for operations.

Review date: 2026-06-29.

Tests were not run. The review was performed by reading code and contracts only.

Reviewed:

- `LIVE_TEST_CONTRACT.md`: `LT2`, live inventory, `LT37`;
- `LLM_CONTENT_CONTRACT.md`: `LC48`, `LC49`;
- `PREFETCH_CONTRACT.md`: `P7`-`P9`;
- `STORAGE_CONTRACT.md`: `S16`, `S17`;
- Korp notes/runbook in `AGENTS.md`;
- `tests/live/test_korp_client_live.py`;
- `tests/live/test_prefetch_pipeline_live.py`;
- `src/yki/korp/client.py`;
- `src/yki/core/corpus_profiles.py`;
- `src/yki/core/prefetch.py`;
- `src/yki/bot/app.py`;
- offline coverage anchors:
  `tests/integration/test_korp_client_integration.py`,
  `tests/integration/test_prefetch_buffer_integration.py`,
  `tests/unit/test_corpus_profiles_weights.py`.

## Findings

### High importance. `YLENEWS_FI_2024_S` is not covered by the current Korp smoke tests

The YKI production profile consists of two corpus profiles:
`KLK_FI_V2_2021` and `YLENEWS_FI_2024_S`
(`src/yki/core/corpus_profiles.py:31-42`). `create_application()` passes these
profiles to `PrefetchBufferService` via `korp_yki_corpora`
(`src/yki/bot/app.py:229-246`, `src/yki/bot/app.py:272-280`).

The runtime extension of topic seeds according to contracts `P8` and `LC48` enriches lemma candidates with Korp frequency data and corpus profiles. In the code,
`_enrich_topic_seed_candidates` iterates over all corpus profiles for the mode
(`src/yki/core/prefetch.py:9769-9784`), while `_build_context_hints()` takes
frequency hints for the first two corpora
(`src/yki/core/prefetch.py:11333-11345`).

The Korp live smoke tests check:

- `word_frequencies` only for `KLK_FI_V2_2021`
  (`tests/live/test_korp_client_live.py:19`, `tests/live/test_korp_client_live.py:32-42`);
- `concordance` only for `OPENSUB_FI_2017`
  (`tests/live/test_korp_client_live.py:20`, `tests/live/test_korp_client_live.py:45-53`);
- invalid corpus only via the old `KLK_FI`
  (`tests/live/test_korp_client_live.py:56-66`).

The prefetch live test set does not compensate for this: the recovery test creates a real
`HttpKorpClient`, but explicitly limits YKI corpora to `["KLK_FI_V2_2021"]`
(`tests/live/test_prefetch_pipeline_live.py:811-813`,
`tests/live/test_prefetch_pipeline_live.py:902-904`). Other positive-path prefetch tests either manually set the ranked pool or do not connect Korp at all
(`tests/live/test_prefetch_pipeline_live.py:387-414`,
`tests/live/test_prefetch_pipeline_live.py:547-600`,
`tests/live/test_prefetch_pipeline_live.py:675-684`).

Risk: `YLENEWS_FI_2024_S` may drift, disappear, or change behavior in the public Korp API, while the minimum live acceptance remains green. This directly impacts production enrichment of topic seeds for YKI and context hints, especially since
`AGENTS.md` separately warns about corpus name drift in Korp
(`AGENTS.md:656-662`).

### Medium importance. Runtime matrix of methods and corpora is only partially covered

Actual runtime matrix:

| Runtime usage                  | YKI Corpora                  | Real-life Corpora           |
|-------------------------------|------------------------------|----------------------------|
| Frequency for topic-seed enrichment | `KLK_FI_V2_2021`, `YLENEWS_FI_2024_S` | `OPENSUB_FI_2017`, `KLK_FI_V2_2021` |
| Frequency for context hints    | first two corpora: `KLK_FI_V2_2021`, `YLENEWS_FI_2024_S` | first two corpora: `OPENSUB_FI_2017`, `KLK_FI_V2_2021` |
| Concordance for context hints  | first corpus: `KLK_FI_V2_2021` | first corpus: `OPENSUB_FI_2017` |

Matrix of Korp live checks:

| Corpus             | `word_frequencies` | `concordance` |
|--------------------|--------------------|---------------|
| `KLK_FI_V2_2021`   | yes                | no            |
| `YLENEWS_FI_2024_S`| no                 | no            |
| `OPENSUB_FI_2017`  | no                 | yes           |

This means the Korp live test file does not check the YKI concordance path
(`KLK_FI_V2_2021`) and the real-life frequency path (`OPENSUB_FI_2017`), although both
are used by production context hints for prefetch.

The risk is lower than for the missing `YLENEWS`, because `_build_context_hints()` and
`_get_frequency_hint()` intentionally degrade to empty hints/frequency on exception
(`src/yki/core/prefetch.py:11347-11362`,
`src/yki/core/prefetch.py:11396-11405`). But the live suite currently will not show that
hint quality has silently degraded.

### Medium importance. Live tests do not diagnose the real fallback/query-hits strategy

`HttpKorpClient` supports two frequency strategies:

- default `count_with_fallback`: first `command=count`, then fallback to
  `command=query` + `hits` only for decode-related Korp errors
  (`src/yki/korp/client.py:75-105`, `src/yki/korp/client.py:205-217`);
- explicit `query_hits`, where single-term lookup goes immediately via query hits
  (`src/yki/korp/client.py:86-94`, `src/yki/korp/client.py:223-257`).

The live test `test_live_word_frequencies_single_lemma` checks only the final result
for the default client (`tests/live/test_korp_client_live.py:27-42`). If Korp
`count` succeeds, the fallback path is not executed. If `count` returns a decode error
and fallback triggers, the test passes but does not reveal that acceptance already depends
on the fallback path. The explicit `query_hits` strategy against the real Korp is not tested at all.

Offline integration tests cover control flow well: decode fallback,
`query_hits`, multi-term fallback to count, non-decode errors
(`tests/integration/test_korp_client_integration.py:104-194`,
`tests/integration/test_korp_client_integration.py:288-354`). But this is mock HTTP,
so it does not catch schema drift of `query`/`hits` in the real Korp.

Risk: the operational note in `AGENTS.md` states that Korp `count` may return
decode errors on the server side and then the client must use
`query.hits` (`AGENTS.md:656-660`). Currently, the live layer is not an explicit canary
for this real API path.

### Low/medium importance. Invalid-corpus live test is useful as a canary but does not resemble runtime failure

`test_live_invalid_corpus_raises` calls `concordance()` with corpus `KLK_FI` and
expects `RuntimeError("Korp API error")`
(`tests/live/test_korp_client_live.py:56-66`). This confirms that real Korp
errors in `command=query` pass through `_extract_error()`
(`src/yki/korp/client.py:158-183`, `src/yki/korp/client.py:259-268`).

In production, Korp errors usually do not propagate to the learner flow:

- frequency errors are logged and turned into `None`
  (`src/yki/core/prefetch.py:11396-11405`);
- concordance errors are logged and turned into empty examples
  (`src/yki/core/prefetch.py:11347-11362`);
- if ranked-pool expansion is unavailable or repeatedly fails, contract `P9`
  requires fallback to `seed_vector` / `seed_lemmas`.

Thus, the invalid-corpus test checks the raw client boundary but does not verify
production degradation behavior and does not cover invalid corpus for
`word_frequencies()`, which is more important for topic-seed enrichment. Offline tests
already check API errors for count and query
(`tests/integration/test_korp_client_integration.py:90-102`,
`tests/integration/test_korp_client_integration.py:250-262`).

Risk: if `KLK_FI` ever becomes a valid alias or Korp changes error
format to empty result, live failure will require manual interpretation:
this may be a useful drift signal but not necessarily a production regression.

### Low importance. Test-local corpus constants may drift separately from runtime map

`tests/live/test_korp_client_live.py` declares its own constants
`PUBLIC_YKI_CORPUS` and `PUBLIC_REAL_LIFE_CORPUS`
(`tests/live/test_korp_client_live.py:19-20`) instead of taking unique
corpora from `default_corpus_profiles_for_mode()`.

This has already manifested as the missing `YLENEWS_FI_2024_S`: the runtime source
of truth was updated, but the live Korp canary remained on two literals. The unit test
checks that profile weights normalize
(`tests/unit/test_corpus_profiles_weights.py:14-29`), but does not link live smoke
with the current set of profiles.

## What Korp live tests actually cover

- Real HTTP endpoint from `DEFAULT_KORP_BASE_URL`
  (`tests/live/test_korp_client_live.py:16`, `tests/live/test_korp_client_live.py:27-29`).
- Successful path of `word_frequencies()` for single lemma `[lemma="olla"]`,
  `groupby="lemma"`, corpus `KLK_FI_V2_2021`, `frequency > 0`
  (`tests/live/test_korp_client_live.py:32-42`).
- Successful path of `concordance()` for `[word="ja"]`, corpus `OPENSUB_FI_2017`,
  non-empty context lines (`tests/live/test_korp_client_live.py:45-53`).
- Propagation of real Korp query error for one stale invalid corpus
  (`tests/live/test_korp_client_live.py:56-66`).
- Explicit opt-in live provider enforced globally via autouse fixture in
  `tests/live/conftest.py:627-629`, even for Korp-only runs.

## Where it diverges from runtime flow

- Runtime corpus lists come from `default_corpus_profiles_for_mode()` and
  are connected in `create_application()`. Korp live tests use local hardcoded constants.
- Runtime topic-seed enrichment uses all profile corpora and stores
  frequencies in `korp_cache`; live Korp tests do not touch `SharedPoolRepo` cache.
- Runtime context hints call both frequency and concordance via
  `PrefetchBufferService`; live Korp tests call `HttpKorpClient` directly.
- Runtime Korp failures are best-effort hints and often degrade to empty data;
  live invalid-corpus test asserts raw client exception.
- In production, `YKI_KORP_FREQUENCY_STRATEGY` may select `query_hits`, but
  live Korp tests create the default client directly.

## Where tests overpromise

The names of the Korp tests themselves are fairly honest: single lemma frequency, concordance,
invalid corpus.

Overpromise is rather at the minimum live acceptance inventory level: the line
`Korp frequency, concordance, and invalid-corpus behavior` in
`LIVE_TEST_CONTRACT.md:58` may be read as coverage of the production corpus map,
but the current file covers only one frequency corpus and one concordance corpus.

## Weak or outdated checks

- `YLENEWS_FI_2024_S` is missing, although it is a production YKI corpus.
- No live check of the `query_hits` strategy.
- No live check of `KLK_FI_V2_2021` concordance, although YKI context hints take
  examples from the first YKI corpus.
- No live check of `OPENSUB_FI_2017` frequency, although real-life context hints and
  seed enrichment use OPENSUB frequency.
- Invalid-corpus literal `KLK_FI` is a useful stale-name canary, but its
  status is not linked to the current runtime profile map.

## Questions before fixes

1. Should the minimum Korp acceptance check all unique corpora from
   `default_corpus_profiles_for_mode(Mode.YKI/REAL_LIFE)`? My conclusion: yes,
   otherwise corpus-name drift remains the main blind spot.
2. Is a separate live nodeid needed for `frequency_strategy="query_hits"`? My
   conclusion: yes, one cheap single-lemma call will provide a real API canary for the fallback
   mechanism without LLM/Vertex cost.
3. Should the invalid-corpus live test be kept as a raw client canary or replaced
   with a production-profile probe? My conclusion: keep it, but do not consider it coverage
   of health for runtime corpus profiles.
4. Should production degradation on Korp failure be checked live? Probably
   no: it is cheaper and more reliable to keep it in offline integration with fakes/mocks.

## Recommendations for future change plan

1. Parameterize Korp live frequency smoke by unique corpora from
   `default_corpus_profiles_for_mode()` instead of local constants. Minimal
   probe: `[lemma="olla"]`, `frequency > 0` for `KLK_FI_V2_2021`,
   `YLENEWS_FI_2024_S`, `OPENSUB_FI_2017`.
2. Add a cheap live `query_hits` smoke test for one corpus/single lemma, so that
   the real Korp schema `command=query` + `hits` is under live canary.
3. Add or extend concordance smoke for the first corpus of each mode:
   `KLK_FI_V2_2021` for YKI and `OPENSUB_FI_2017` for real-life.
4. Leave deeper ranking/cache behavior offline: current fake-backed
   integration tests are already better suited for `korp_cache`, rejected candidates, and
   profile-weight ordering.

## Next stage

Stage 4: live tests of raw LLM schemas/morphology. There, `test_llm_responses_live.py` should be checked against `LLM_CONTENT_CONTRACT.md`, prompt builders,
catalog loading, deterministic lemma-type retries, response chaining,
mode-specific corpus profiles, and strict catalog-extreme cases.
