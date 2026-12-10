# Audit S01: Storage foundation - report

> Historical completed audit record. See the [history index](../../README.md); current contracts
> and code are authoritative.

Date: 2026-06-10. Scope status: complete.
Files: `src/yki/db/manager.py`, `migrations.py`, `repo.py`, `shared_pool_migrations.py`,
`shared_pool_repo.py`, `service_migrations.py`, `llm_trace_migrations.py`, `llm_trace_repo.py`,
`types.py` (+ targeted cross-reads of `prefetch.py`, `session.py`, `bot/app.py`, `handlers.py`).
Baseline: 88/88 area-specific DB-layer tests pass (`tests/unit/test_db_*`, `test_service_migrations`,
`test_llm_trace_*`, `tests/integration/test_db_*`).

## Summary for later sessions

- Main finding: **`SharedPoolRepo.try_acquire_expansion()` is not exception-safe** - a DB
  exception permanently blocks lemma-pool expansion for the pair in this process
  (F-01-1, HIGH).
- Architectural fact for all sessions: **all access to `shared_pool.sqlite` goes through
  one aiosqlite connection**. Multi-step rewrites (`replace_lemma_form_plan`,
  `replace_ranked_pool`, `append_ranked_pool`) keep an open transaction with `await`
  points between statements, while readers (`get_ranked_pool`, `get_lemma_form_plan`) do
  NOT take `_op_lock` -> a reader from another asyncio task can see intermediate state
  (empty/partial plan or pool). See F-01-4 (audit outcome: no reachable race was
  confirmed by any session S02-S10 - downgraded to LOW, latent risk).
- `DBManager.get_db()` has no lock: a race between handlers and the 5-second prefetch
  sync cycle leaks a connection/worker thread (F-01-3).
- Migration policy (shared v6 / service v6 / trace v1) is implemented correctly:
  fail-fast on foreign versions and on "populated but unversioned" DBs; these paths can
  be trusted.
- Test-locked behavior: corrupted `next_review`/`mode` in `card_progress` **raises
  ValueError** (fail loudly, `test_db_repo_corrupted.py`) - one bad row breaks /stats
  and /review for that user; this is specification, not a bug.
- At runtime `active_topic_modes` is only written (by the sync cycle); there are no
  readers in src/.

## Findings

### F-01-1: `try_acquire_expansion` / `release_expansion` are not exception-safe - permanent pair-pool expansion block [HIGH] [confidence: high]
- Where: `src/yki/db/shared_pool_repo.py:845-887` (`try_acquire_expansion`,
  `release_expansion`); consumer: `src/yki/core/prefetch.py:8672-8689`
  (`_ensure_ranked_pool_capacity`).
- What happens: after `await mem_lock.acquire()` (line 852), `await self._ensure_db()`
  and the DB work block (DELETE stale rows, INSERT OR IGNORE, commit) run **without
  try/finally**. The only path that releases `mem_lock` is the `rowcount == 0` branch
  (line 871). If any `db.execute`/`db.commit` raises (typical case:
  `sqlite3.OperationalError: database is locked` when `busy_timeout=5000` expires under
  concurrent write from another process: admin CLI shared-card management, scripts), the
  exception escapes and `mem_lock` remains acquired forever. All later
  `try_acquire_expansion` calls for this pair immediately return `False`
  (`mem_lock.locked()` check on line 849). Symmetrically in `release_expansion`: an error
  from `db.execute(DELETE)` (line 879) does not reach `mem_lock.release()` (line 887) -
  same outcome.
- What should happen: failed lock acquire/release must not leave the pair blocked; the
  in-memory lock must be released on every exit path.
- Reproduction scenario: during `try_acquire_expansion`, another process holds the
  shared_pool write lock for >5 s (long CLI transaction) -> OperationalError -> from
  then on `_ensure_ranked_pool_capacity` for the pair always takes the `not acquired`
  branch and returns the existing pool. When the pool is exhausted (`remaining <
  TOPIC_SEEDS_REPLENISH_THRESHOLD` and then down to zero), new targets are not selected,
  new cards are not created, and `/lesson` waits for generation forever once it reaches
  the queue tail (documented wait behavior + impossible replenishment = permanent wait).
  Only process restart fixes it.
- Impact: silent (one warning log line for the original exception) stop of card
  generation for a specific topic/mode pair until restart; user-visible `/lesson` hang.
- Fix plan:
  1. In `try_acquire_expansion`, wrap everything after `mem_lock.acquire()` in
     `try/except`: on exception, `mem_lock.release()` and re-raise; keep the
     `rowcount == 0` branch as is.
  2. In `release_expansion`, release `mem_lock` in `finally` around DB operations
     (the process-local lock release must not depend on successful DELETE in DB).
  3. Unit tests in `tests/unit/test_db_shared_pool.py`: (a) `db.execute` raises ->
     repeated `try_acquire_expansion` after the error returns `True`;
     (b) error in `release_expansion` -> mem-lock is free.
- Fixed: babe333 (FS05) - acquire is exception-safe (BaseException -> release mem-lock +
  re-raise), release frees mem-lock in finally; caller moved to context manager
  `SharedPoolRepo.expansion_lock` (release on all exit paths, including cancellation).

### F-01-2: Interprocess expansion lock: 10-minute stale timeout is shorter than real batch-expansion duration; release does not check owner [MEDIUM] [confidence: high]
- Where: `src/yki/db/shared_pool_repo.py:20` (`STALE_LOCK_TIMEOUT_MINUTES = 10`),
  `:856-861` (DELETE stale rows), `:874-883` (`release_expansion` deletes row
  unconditionally).
- What happens: durable lock `pool_expansion_lock` has a 10-minute TTL without renewal.
  Pool expansion (`_expand_ranked_pool_batch`) uses Google batch transport: a Vertex
  batch job can easily live longer than 10 minutes (poll every 30 s, unbounded wait for
  terminal status - AGENTS.md section 19). A second process sharing the same
  shared_pool.sqlite deletes the live process's "stale" row after 10 minutes and starts
  concurrent expansion for the same pair. Then two processes race in `append_ranked_pool`
  -> PK conflict (`topic_id, mode, rank`) -> IntegrityError in one of them; or duplicate
  LLM work. Additionally, `release_expansion` deletes the row without owner check - a
  process that lost the lock by TTL deletes the current owner's lock when it finishes.
- What should happen: durable lock should either be renewed during long operations (like
  leases in `service_repo` with heartbeat), or have an owner and be released only by
  that owner.
- Reproduction scenario: two processes with a shared data directory (bot + second bot/live
  run), batch expansion for a pair takes >10 minutes in the first process, expansion tick
  for the same pair fires in the second.
- Impact: does not show in the current single-process deploy (in-memory lock protects
  inside the process); appears with any second process - and the DB lock exists exactly
  for that case, so its only job is incorrect.
- Fix plan: add column `owner` (process uuid) + refresh `started_at` by heartbeat during
  `_expand_ranked_pool_batch` (following lease helpers in `service_repo.py`),
  `release_expansion` as `DELETE ... WHERE owner = ?`. Or deliberately replace the DB
  lock with a "single-process only" comment and remove the dead TTL machinery. Test:
  acquire in "process A" (different owner) is not released by process B's release.
- Fixed: babe333 (FS05) - owner without schema change (shared-pool policy forbids
  in-place upgrade: owner column would require wipe-required v7): fencing token with
  microseconds in existing TEXT column `started_at` (format remains compatible with
  `datetime('now')` stale-TTL comparison); `release`/`heartbeat_expansion` match by
  token - a process that lost the lock does not remove another owner's lock; heartbeat
  (`EXPANSION_HEARTBEAT_INTERVAL_SEC`=120s) in the context manager renews the row during
  long batch expansions.

### F-01-3: `DBManager.get_db()` race - connection and worker-thread leak [MEDIUM] [confidence: high]
- Where: `src/yki/db/manager.py:26-40`; triggering background path:
  `src/yki/core/prefetch.py:6452-6457` (`_sync_selected_topic_modes_once`, period 5 s,
  `ACTIVE_TOPIC_SYNC_INTERVAL_SEC`).
- What happens: `get_db` is check-then-create without a lock. Between checking
  `user_id in self._connections` and writing into the dict, there are
  `await aiosqlite.connect(...)` and `await apply_migrations(...)` (many switch points).
  The user handler and prefetch sync cycle run in different asyncio tasks: both can miss
  the cache simultaneously and open a connection; the second overwrites the first in
  `self._connections`, while the first remains open forever (aiosqlite keeps a live
  worker thread per connection). Additionally, if `apply_migrations` raises, the opened
  connection is not closed (no try/except) - another thread leak.
- What should happen: one connection per user; failed initialization closes the
  connection.
- Reproduction scenario: first user contact after bot start (or first access after
  `/reset`, which closed the connection) inside the same 5-second window as a sync-cycle
  tick.
- Impact: thread/file-descriptor leak (rare, cumulative across repeated scenarios);
  no functional data corruption (WAL allows two connections).
- Fix plan: per-user `asyncio.Lock` (lock dict) or one global init lock with double-check
  (following `SharedPoolRepo._ensure_db`); wrap connect+migrations in try/except with
  `await db.close()` on error. Test in `tests/unit/test_db_manager_cleanup.py`: two
  concurrent `get_db` calls for the same user_id -> one connection object, live worker
  thread count does not grow.
- Fixed: babe333 (FS05) - per-user `asyncio.Lock` + double-check; failed initialization
  closes the connection (BaseException -> close + re-raise). The leak was demonstrated
  clearly: on pre-fix code, the new test hangs pytest exit (non-daemon aiosqlite worker
  thread).

### F-01-4: `lemma_pool` / `lemma_form_plan` readers without `_op_lock` can see intermediate state of multi-step rewrites [LOW] [confidence: medium]
- Where: writers - `src/yki/db/shared_pool_repo.py:95-119` (`replace_ranked_pool`:
  DELETE -> N x INSERT -> commit), `:121-153` (`append_ranked_pool`), `:700-772`
  (`replace_lemma_form_plan`: DELETE plan -> N x INSERT -> meta UPSERT -> commit);
  readers without lock - `get_ranked_pool` (`:56-69`), `get_lemma_form_plan`
  (`:631-666`); reader call sites: `src/yki/core/prefetch.py:5740, 6395, 6612, 7029,
  8674, 8689, 8705, 9378, 9452, 9528, 9559`.
- What happens: all operations use one aiosqlite connection, so a SELECT from another
  task executed between statements in the writer's open transaction sees its
  uncommitted state (same transaction of same connection - WAL isolation does not help).
  Between `DELETE` and finishing inserts there are `await` points -> a reader can get an
  empty/truncated form plan or pool. However, no later session (S02-S10) confirmed this
  window is reachable on current paths: operations for one pair are serialized by
  orchestration (per-pair locks, expansion lock, cross-kind duplicate guard,
  downstream-blocks-upstream, ready gate in lemma-pipeline driver), and interprocess risk
  is limited by short writer transactions. This is a latent risk for a new call path
  outside per-pair serialization or a second writer process, not a reproducible current
  defect - hence MEDIUM -> LOW downgrade.
- What should happen: a reader sees either the old or the new whole plan/pool version.
- Reproduction scenario: none found on current paths; latent scenario - a new
  shared_pool reader/writer outside per-pair serialization (for example, a future
  background loop) or a second process.
- Impact: latent - rare nondeterministic form-selection failures, extra LLM work; does
  not corrupt DB data (writer transactions are atomic on disk).
- Fix plan: minimum - invariant comment near readers/writers; cheap and reliable -
  take `_op_lock` in `get_ranked_pool` and `get_lemma_form_plan` (readers are rare and
  cheap, contention is insignificant). Alternative: remove the window by preparing
  INSERT parameters ahead of time and executing DELETE+`executemany`+commit without
  `await` gaps is not guaranteed with aiosqlite (each call is `await`), so the lock is
  the practical option. Test: concurrent reader during `replace_lemma_form_plan`
  (pause writer through monkeypatch hook between DELETE and INSERT) sees old plan.
- S06/S07/S09 handoff outcome: window reachability not confirmed (regen vs top-up and
  recovery vs top-up are separated by pair serialization and leases). Re-audit condition:
  second shared_pool writer process or readers outside per-pair serialization.
- Fixed: 096c6bf (FS12)

### F-01-5: `/reset` (`delete_user`) vs 5-second sync cycle - resurrected empty user DB [LOW] [confidence: high]
- Where: `src/yki/db/manager.py:57-73` (`delete_user`), `src/yki/bot/handlers.py:722`;
  race with `src/yki/core/prefetch.py:6452-6457`.
- What happens: the sync cycle gets the list of user_ids from directory files, then calls
  `await get_db(user_id)` one by one. If `/reset` deletes files between `list_user_ids()`
  and `get_db`, `aiosqlite.connect` recreates the file and `apply_migrations` builds an
  empty schema with default settings - the deleted user returns to `list_user_ids()`
  forever (empty).
- Impact: garbage file and extra sync-cycle iteration; no user data loss (mode absent ->
  pair is not activated).
- Fix plan: in the sync cycle, before `get_db`, check `db_manager.db_exists(user_id)` and
  do not open missing DBs; add a "do not create" flag (`get_db(..., create=False)`) that
  returns None for a missing file. Test: deleting file between list and get does not
  create a new file.
- Fixed: 9923157 (FS10)

### F-01-6: Mixed local time and UTC in `card_progress.created_at` + double conversion in `get_review_cards` [LOW] [confidence: high]
- Where: write - `src/yki/db/repo.py:168-171` (`datetime.now()`, local naive);
  read - `:245` (`date(created_at, 'localtime') >= date(?)`).
- What happens: SQLite modifier `'localtime'` interprets the stored value as UTC and adds
  the zone offset. But the value is already local -> double shift. For UTC+3: a card
  created yesterday at 22:00 enters the "created today" window (`ReviewWindow.DAY`); for
  zones west of UTC, cards from the first hours of the day fall out of "today". Column
  default `datetime('now')` (UTC) gives a third semantic variant, but is not actually
  used (`save_card` always passes a value).
- Impact: /review window boundaries shift by the UTC offset; for the target zone
  (UTC+2/+3), yesterday-evening cards are slightly over-included.
- Fix plan: write `datetime.now(timezone.utc)` (or `datetime('now')`) and keep comparison
  with `'localtime'`; record the choice in AGENTS.md. Old-row migration is not needed
  (bot has no prod deploy). Test: card created at 23:30 local time belongs to the
  DAY window of its local day.
- Fixed: 096c6bf (FS12)

### F-01-7: Per-user `schema_version`: `INSERT OR REPLACE` accumulates rows and version is never checked [LOW] [confidence: high]
- Where: `src/yki/db/migrations.py:84-86`, table `schema_version (version INTEGER PRIMARY KEY)`.
- What happens: the PK is the version itself, so `INSERT OR REPLACE ... VALUES (3)` does
  not replace row `version=2`; it adds a second row. There are no readers of the table,
  and `apply_migrations` does not compare version at all: any old per-user DB silently
  passes bootstrap (`CREATE TABLE IF NOT EXISTS` preserves old table shapes), and
  incompatibility later appears as `OperationalError` on a missing column. Bootstrap
  style is documented (AGENTS.md section 16), but absence of even fail-fast validation
  diverges from the policy of the other three DBs.
- Impact: zero today; hazard on the first incompatible per-user schema upgrade.
- Fix plan: repeat shared-pool pattern: `_get_current_version` (ORDER BY DESC), fixed
  row write via DELETE+INSERT, RuntimeError on `version > SCHEMA_VERSION` or
  "populated but unversioned". Tests following `test_service_migrations.py`.
- Fixed: 096c6bf (FS12)

### F-01-8: UPDATE paths in `save_shared_card` / `save_card` do not check rowcount [LOW] [confidence: high]
- Where: `src/yki/db/shared_pool_repo.py:162-203` (UPDATE without `rowcount` check),
  `src/yki/db/repo.py:136-166` (same).
- What happens: (a) update of a nonexistent id silently "succeeds" - in recovery /
  idempotent-finalize this can hide a missing row instead of a loud error; (b) the UPDATE
  path itself does not check uniqueness conflict with active cards, but the only runtime
  caller with `card.id` - deleted-card regeneration - updates content while
  `is_deleted=1` (outside partial unique indexes for active cards, `prefetch.py:989-1012`)
  and restores the card as a separate `restore_shared_card` step where IntegrityError is
  caught (`:1026-1039`; confirmed by S06) - current flow does not violate indexes.
  Risk (b) remains latent for future direct UPDATE callers with `is_deleted=0`.
- Impact: (a) silent divergence on bad references; (b) latent, current regen flow is safe
  (S06).
- Fix plan: return `cursor.rowcount` from UPDATE branches and log/raise on 0; for (b), a
  comment invariant near the UPDATE branch is enough ("caller must not violate partial
  unique indexes for active cards").
- Fixed: 6acb432 (FS09)

### F-01-9: `LLMTraceRepo.record_trace` mutates the passed `trace_payload` [LOW] [confidence: high]
- Where: `src/yki/db/llm_trace_repo.py:104-122`.
- What happens: caller's dict gets `trace_id`, `created_at`, `context` added; if the
  calling code reuses the same payload object (write retry, shared context between
  traces), fields from the first call leak into the second. Also non-dict `context` is
  overwritten only when metadata is nonempty.
- Impact: not reproducible today (sink builds payload per call - check in S03).
- Fix plan: work on a copy (`payload = dict(trace_payload)`, nested context -
  `dict(...)`). Test: source dict is unchanged after record_trace.
- Passed to: S03 - verify that `trace_sink` does not reuse payload between calls.
- Fixed: 096c6bf (FS12)

## Checked - no issues found

- **Migration policies** for shared-pool/service/trace: correct fail-fast on
  `version > target`, `version < target` (service), "populated but unversioned";
  `_get_current_version` is robust to multiple rows (ORDER BY DESC);
  `_set_current_version` uses DELETE+INSERT; `_safe_alter_batch` swallows only
  duplicate-column/already-exists. Service V6 bootstrap schema matches documentation
  section 5 (canonical active-status lists in partial indexes `idx_prefetch_runs_active_pair`,
  `idx_prefetch_run_targets_active_resource`, `idx_prefetch_lemma_work_active_resource` -
  compare with `prefetch_state.py` in S02).
- **`SELECT DISTINCT ... ORDER BY id DESC`** in `get_used_target_forms` is valid in
  SQLite (verified empirically), returns distinct forms ordered by latest insertion.
- **Corrupted `card_progress` rows** (invalid `next_review`/`mode`): ValueError is locked
  specification (`test_db_repo_corrupted.py`), fail-loudly is intentional.
- **`session.py` (282->308)**: lookup-then-update by `shared_card_id` prevents
  `UNIQUE(shared_card_id)` violation under sequential PTB update processing
  (`concurrent_updates` is not enabled - `bot/app.py:198-212`).
- **Disk-level atomicity of multi-step rewrites**: implicit aiosqlite transaction +
  single commit; interprocess readers see only old/new state (in-process issue is
  F-01-4).
- **Monotonic upserts**: `set_topic_card_cursor` (MAX guard), `set_next_rank`
  (MAX guard), `cache_frequency` (OR REPLACE by PK) - correct.
- **`_row_to_shared_card`**: defensive hints_json parsing, `fromisoformat` accepts both
  time formats ('T' and space, Python >= 3.11).
- **`delete_user`**: deletes `-wal`/`-shm`, tolerates FileNotFoundError; orphaned wal is
  checkpointed by SQLite on new connection.
- **Double initialization `_ensure_db`** in SharedPoolRepo/LLMTraceRepo: correct
  double-checked locking through `_init_lock`.
- **Shutdown order** (`bot/app.py:120-135`): prefetch.close() before shared_pool.close()
  and db_manager.close_all() - correct (deep close-path check is S08).
- **WAL + busy_timeout=5000** set on all four DBs.
- Writing trace file before index INSERT: crash between them gives orphaned JSON file
  without index row - acceptable for append-only trace (does not lose data, does not
  break reads).

## Passed to other sessions

- **S02**: compare active-status lists in service-schema partial unique indexes
  (`service_migrations.py:58-60, 208-210, 231-234`) with `prefetch_state.py` matrices;
  `lease_expires_at` comparison semantics (string ISO comparison, time zone).
- **S03**: F-01-9 - make sure `trace_sink` builds a fresh payload per call and
  `record_trace` is called only through a best-effort wrapper.
- **S06**: F-01-8(b) - IntegrityError handler for regen-UPDATE of deleted card
  (outcome: closed - two-phase scheme UPDATE-while-deleted + restore with caught
  IntegrityError, indexes are not violated); plus mapping IntegrityError from
  check-then-insert race in `save_shared_card` (insert path without `_op_lock`) to
  duplicate/save_failed rather than run crash (outcome: opened as F-06-2).
- **S07**: confirm parallel target finalization does not call `save_shared_card`
  concurrently for potentially identical lemma/form pairs (otherwise dedupe race from
  F-01-8 is real).
- **S09**: `lemma_pool` case sensitivity (UNIQUE on exact-case `lemma`, dedupe in
  `append_ranked_pool` also exact-case) - does the pipeline normalize lemma case from
  LLM; reachability of F-01-4 window for `get_lemma_form_plan` in lemma pipeline
  (outcome: not confirmed).
- **S10**: full `/reset` flow (F-01-5), user semantics of /review windows (F-01-6).
- **S11**: if by the end F-01-4 is not confirmed by any reachable race, downgrade to LOW
  (done: downgraded, see F-01-4).

## Not covered

- Deep review of `service_repo.py` - this is S02 scope (only schema/indexes checked here).
- Behavior under real multi-process load (bot + CLI simultaneously) was not modeled
  dynamically - conclusions for F-01-2/F-01-4 are static analysis.
