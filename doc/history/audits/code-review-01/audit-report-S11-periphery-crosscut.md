# Audit S11: Periphery and cross-cut pass - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-11. Scope status: **complete**. Consolidated artifact
(`audit-report-FINAL.md`) was removed after external review on 2026-06-11: its decisions
(severity escalations/downgrades, review outcomes) were moved into session reports -
the source of truth for findings is now `audit-report-S01..S11` themselves.
Zones (from `8ab4aec`): `korp/client.py` (whole), `tools/korp_catalog.py` (review +
update-env line by line), `core/themes.py` (whole), `core/corpus_profiles.py` (whole),
`adapters/fake.py` (review - signatures checked against runtime contracts);
cross-cut scans in src/: all `asyncio.create_task`/`ensure_future`/`gather`, all
`except BaseException`/bare `except`/explicit `except CancelledError`/`finally` with
DB-await, full Timeout Inventory reconciliation (AGENTS.md section 19, 32 rows),
`while True` without termination control, busy_timeout across three SQLite files.
Scans were performed by Explore subagents with targeted verification of outputs.

## Summary (final session)

- Periphery is clean: Korp client implements both frequency strategies with promised
  fallbacks (`query_hits` -> `count`; `count` -> `query.hits` on decode errors),
  per-request `AsyncClient` is closed, network errors propagate and are swallowed at
  prefetch call sites (`_get_frequency_hint`, concordance in try) - Korp failure does not
  drop the pipeline (checklist OK).
- Cross-cut invariants confirmed: no `CancelledError` swallowing (only
  `except BaseException` re-raises; all 9 explicit handlers re-raise); all 10
  `create_task` calls are owned (cancel/await/done-callback, exceptions handled); all
  `gather` calls either use `return_exceptions=True` with result processing or are under
  try with task cancellation; all `while True` loops have termination path (terminal
  statuses/cancellation/stop checks).
- Timeout Inventory section 19: **all 32 documented rows match code** (value + file).
  Reverse check found 4 undocumented constants - F-11-1.
- SQLite: WAL + busy_timeout=5000 uniform in all four layers
  (migrations/service/shared_pool/trace); `sqlite3.OperationalError` is not handled
  specially anywhere - busy-timeout expiry goes into generic error paths (prefetch ->
  fail+recovery; bot -> error handler). There is no retry layer for busy - residual risk
  recorded in FINAL.

## Findings

### F-11-1: Four timeout constants missing from Timeout Inventory (section 19) [LOW] [confidence: high]
- Where / what is undocumented:
  - `asyncio.wait_for(..., timeout=60)` - wait for `_recovery_ready`,
    `src/yki/core/prefetch.py:2053` (hard literal without constant);
  - `WORK_LEASE_HEARTBEAT_SEC = 40` - `src/yki/prefetch_state.py:246`
    (used in prefetch_work.py:480,868 and prefetch.py:8337);
  - `asyncio.sleep(0.35)` - polling period in lesson-wait loop,
    `src/yki/bot/conversation.py:976` (literal);
  - `STALE_LOCK_TIMEOUT_MINUTES = 10` - expansion-lock cleanup,
    `src/yki/db/shared_pool_repo.py:20` (appears in F-01-2).
- What should happen: section 19 claims to be complete timeout inventory.
- Impact: documentation only; `STALE_LOCK_TIMEOUT_MINUTES` is especially important
  because it participates in active finding F-01-2.
- Fix plan: add 4 rows to section 19 table; move literals 60 and 0.35 into named
  constants near neighbors.
- Fixed: 7792633 (FS14) - missing timeouts added to section 19, recovery-ready and
  lesson-wait literals moved into named constants, guard `test_timeout_inventory_contract.py`
  added.

### F-11-2: `finally: await release_expansion(...)` without suppress - release failure masks original exception [LOW] [confidence: high]
- Where: `src/yki/core/prefetch.py:8686-8687` (`_ensure_ranked_pool_capacity`).
- What happens: the only DB-await in finally across src/ that is not wrapped in
  `suppress(Exception)` (all lease-release in recovery is wrapped - :2368-2373, :2503,
  :2563, :2666). If `release_expansion` raises (for example busy), original exception
  from body (or `CancelledError` on cancellation) is replaced by release error: root
  cause is lost, and cancellation signal can be lost. Releasing the lock on cancellation
  itself is correct behavior (otherwise pair blocked until stale timeout, see
  F-01-1/F-01-2): coordination lock is not domain state, so no section 16 violation.
- Fix plan: wrap call in `with suppress(Exception):` following lease-release patterns
  (same wave as F-01-1 fix).
- Fixed: babe333 (FS05) - release moved into `finally` of context manager
  `SharedPoolRepo.expansion_lock` under `suppress(Exception)`; test: release failure does
  not mask body exception.

## Checked - no issues found

- **Korp client** (whole `korp/client.py`): `query_hits` strategy with fallback to
  `count` for non-single-term queries; `count_with_fallback` ->
  `_query_hits_word_frequencies` only on decode errors (otherwise loud RuntimeError);
  `_extract_single_term` strict (regex for single term); `resp.json()` after client close
  safe (httpx buffers); strategy validation in constructor fail-fast.
- **`themes.py`**: loader fail-fast on missing required fields (KeyError on startup);
  mode filtering correct (preserves order). Mine: topic id uniqueness not validated -
  duplicate in TOML silently overwrites `_topic_index` (current content clean: 234 ids,
  no duplicates).
- **`corpus_profiles.py`**: weight normalization correct (positive sum / equal weights
  when zero); `build_custom_profiles` deduplicates and drops empty values.
- **`tools/korp_catalog.py`** (review): offline CLI, not imported by runtime;
  `update-env` writes only `YKI_KORP_BASE_URL` by line upsert with `--dry-run`
  (corpora intentionally NOT written into .env - prints instruction about
  corpus_profiles.py); `gather` without `return_exceptions` in `_probe_many` (:203)
  gives traceback to operator on probe failure - acceptable for tool.
- **`adapters/fake.py`** (review): `FakeLLMClient.generate` signature matches runtime
  protocol (including `transport` kwarg); FakeKorpClient and FakeMessageSink match
  protocols. Note: `FakeBatchCollector` does not implement `resume_job` /
  `poll_and_download` / `build_request_lookup_from_gcs_input` /
  `record_prepared_batch_trace` - recovery paths cannot be run on this fake (recovery
  tests use specialized mocks - coverage exists, just not through common fake).
- **create_task/ensure_future scan (10 sites)**: both driver heartbeats (prefetch_work
  483/871), service background tasks (prefetch 1954 - `self._tasks` + done-callback +
  close with gather), recovery-resume tasks (2508/2568 -> gather(return_exceptions=True)
  with result processing), evaluation heartbeat (8346) and evaluation tasks (8354 -
  try/except with cancellation), progress animation and lesson-wait in bot (371/881/923)
  - all owned, cancellation and exceptions handled. No lost fire-and-forget tasks in src/.
- **gather scan (5 sites)**: covered above; only "bare" one is korp_catalog CLI
  (see periphery).
- **except/CancelledError scan**: no bare `except:`; only `except BaseException`
  (prefetch.py:8361) cancels child tasks and re-raises; all 9 explicit
  `except asyncio.CancelledError` immediately re-raise (2063, 2086, 2098, 2113, 3034,
  4789, 5382, 6041, 6703) without domain writes in handler. Section 16 invariant is
  satisfied everywhere in src/ (only nuance is F-11-2, and that is not domain write).
- **finally-with-DB-await scan (15 sites)**: lease/job release in recovery under
  suppress; live-run registry - process memory; hook-token reset - local; bot progress
  artifacts - UI cleanup under suppress. One without suppress - F-11-2.
- **Timeout Inventory section 19**: 32/32 rows match value and location (Google Batch
  30 s; prefetch loops 5 s; recovery 30 s; LLM retries 0.35/0.6 s; SQLite 5000 ms;
  lease 300 s; Telegram 30/10/35/5 s; conversation 0.7/10/1 s; Korp 30 s; scripts
  60 s; live tests 12 h).
- **`while True` (10 loops)**: all have exit - terminal statuses (batch/Vertex polling),
  break by retries (LLM client), external cancellation (heartbeats - ownership confirmed
  by task scan), application stop and session activity checks (lesson-wait). No
  uncontrolled infinite waits; intentionally infinite loops (`_poll_until_done`,
  lesson-wait) are cancellable and documented (section 19/AGENTS).
- **Interprocess SQLite**: WAL + busy_timeout=5000 uniform; transactions short
  (longest are multi-step replaces in shared_pool, without network await inside);
  no special handling of `OperationalError: database is locked` anywhere - failure flows
  into generic error path of the relevant layer. Cascading scenario "busy dropped run" is
  possible, but run recoverable by recovery - residual risk without finding.

## Passed on

- No new handoffs - this is the final session. Consolidation was done in
  `audit-report-FINAL.md`; after external review on 2026-06-11 the file was removed, and
  decisions not derivable from session reports were moved into reports themselves:
  escalation F-07-1 -> HIGH (S07), downgrade F-01-4 -> LOW (S01), withdrawal F-08-3
  (S08), narrowing F-01-8/F-03-2/F-04-1/F-04-2/F-05-1/F-05-4/F-06-1/F-06-2/
  F-08-2/F-08-4/F-09-4/F-10-2 in the corresponding session reports.

## Not covered

- Dynamic modeling of multi-process load (bot + CLI + scripts simultaneously) -
  busy_timeout conclusions are static (as in S01).
- Deep `scripts/` review (out of audit scope; `vertex_batch_jobs.py` had review pass in
  S04).
