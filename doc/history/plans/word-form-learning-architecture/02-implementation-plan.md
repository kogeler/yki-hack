# Progressive Word-Form Learning: Implementation Plan

> Historical-snapshot planning record; the session tracker remains active only
> while this exact plan is being executed.
>
> Status: completed on 2026-08-23. The operator closed the implementation after
> the approved Codex/Korp acceptance and explicitly excluded remote production
> deployment from this plan execution.
>
> Design authority for this work:
> [`01-research-and-design.md`](01-research-and-design.md).
>
> Repository baseline: `main` at
> `e98ac8a011714d290cfd78be75b7b4939f16e656` on 2026-08-23.
>
> Rollout assumption: production user, shared-pool, and service databases are
> wiped together. This plan intentionally contains no backfill, dual-write,
> legacy reader, compatibility view, or in-place upgrade path.

## 1. Outcome

Replace the shared-card queue with reusable shared inventory, progressive
per-user form disclosure, and one deterministic scheduler that chooses among:

1. a due review;
2. the anchor of a new lemma;
3. an eligible new form of a familiar lemma.

The implementation is complete only when shared supply no longer depends on a
user consuming a card, shared IDs are no longer curriculum positions, concrete
form frequency is projection-aware, and presentation/restart behavior is
idempotent.

## 2. Execution rules

This is a clean cutover developed in one feature branch. Intermediate sessions
are not deployable. Targeted tests must pass at each session boundary. Because
fresh schema consumers are converted in dependency order, some legacy tests may
be intentionally red during the cutover, but that set is bounded by the
session ledger created in S00: test collection must always succeed, every
expected failing nodeid must have one reason and owning closure session, and no
unlisted failure may be handed to the next agent. No production process may run
an intermediate revision.

An implementation agent must:

1. read this plan, the design document, `AGENTS.md`, and every contract touched
   by the current session;
2. inspect the worktree before editing and preserve unrelated user changes;
3. set exactly one tracking row to `in_progress` before starting;
4. update the row with exact commands, results, deviations, and a commit/PR
   reference or `N/A` before marking it `completed`;
5. never skip a dependency without recording the reason and obtaining design
   approval for a behavior change;
6. update the relevant contract and its test-coverage status in the same
   session as the behavior it governs;
7. use only the canonical fresh schemas; do not add transitional SQL or data
   conversion “for safety”;
8. stop and request a design decision if an implementation discovery changes
   a stable identity, scheduler invariant, public learner behavior, or external
   cost boundary;
9. run full unit/integration collection at handoff and update the cutover
   failure ledger. When an impacted legacy scope is expected to fail, run that
   scope with `-v` (and integration xdist settings), record every nodeid, and
   refuse handoff on a new unexplained failure.

Allowed tracker statuses are `not_started`, `in_progress`, `blocked`, and
`completed`. The tracking table is intentionally mutable while implementation
is active; freeze this document when every row is terminal.

## 3. Session tracker

| ID | Session | Depends on | Status | Agent | Started UTC | Finished UTC | Commit / PR | Verification and notes |
|----|---------|------------|--------|-------|-------------|--------------|-------------|------------------------|
| S00 | Map contract deltas and acceptance | — | completed | Codex | 2026-08-23T10:54:14Z | 2026-08-23T10:59:58Z | N/A | Added `03-cutover-ledger.md`: 34 target mappings, provider-recovery handoff, live placeholders, and zero open failures. Verification: documentation consistency 10 passed (before and after); unit 856 passed / 856 collected; integration 445 passed / 445 collected with required xdist settings. No deviations; no root contract or runtime change. |
| S01 | Canonical catalog v2 and projections | S00 | completed | Codex | 2026-08-23T11:02:21Z | 2026-08-23T11:13:50Z | N/A | Canonicalized 306 historical entries into 259 v2 slots; added curated stages/anchors, broad Korp POS, strict cumulative mode projections, canonical catalog/projection signatures, prompt-safe serialization, and migrated every exact-block caller. Corrected corpus descriptions and activated LC35/LC35a/LC44/LC46/LC47, S19, and P10 with direct tests. Verification: targeted unit 42 passed; form-plan integration 14 passed; full unit 870 passed / 870 collected; full integration 445 passed / 445 collected; documentation 10 passed; focused Ruff and `git diff --check` passed. One missed removed-API reference caused an intermediate integration failure, was fixed immediately, and the node plus full file and suites passed; no open expected failure. Deviation: the canonical YAML rewrite was a bulk mechanical transform followed by explicit curation and tests; no live or production action. |
| S02 | Fresh shared inventory schema and repository | S01 | completed | Codex | 2026-08-23T11:13:50Z | 2026-08-23T11:28:50Z | N/A | Replaced v6 with canonical wipe-only v7 and added `SharedInventoryRepo`: stable lexical/form/pair/item IDs, slot-aware syncretism, reserved-rank replacement, atomic frozen publication, immutable published identities, replaceable card versions, quarantine, monotonic H, exact contiguous F, and set-oriented hydration. Activated shared clauses S2/S6/S16-S26/S33-S34 and direct tests. Verification: migration/repository unit 18 passed; cross-instance integration 5 passed; documentation 10 passed; unit 843 collected; integration 442 collected; focused Ruff and `git diff --check` passed. Intermediate concurrent-first-open WAL lock and form-UPSERT race were reproduced, fixed with bounded WAL acquisition and conflict-safe UPSERT, then the failed node and full file passed. Deviation: legacy `SharedPoolRepo` consumers are intentionally not adapted to v7 in this storage-only stage; their runtime cutover remains assigned to S04 and S08-S13, while both suites still collect cleanly. No live or production action. |
| S03 | Typed Korp evidence acquisition | S02 | completed | Codex | 2026-08-23T11:28:50Z | 2026-08-23T11:37:32Z | N/A | Added typed corpus info and `surface_only-word-v1` distributions, safely escaped lemma/POS count queries, explicit observed/unavailable/error states, complete raw surface persistence, deterministic evidence fingerprints, batch/single-flight acquisition, cross-process uniqueness, prior-only outage handling, and fake support. Added five official-shaped fixtures and activated LC48/LC48a/LC49, S16, and P9a. Verification: Korp/evidence integration 33 passed; documentation 10 passed; unit 843 collected; integration 453 collected; focused Ruff and `git diff --check` passed. Official upstream Korp OpenAPI was consulted read-only to verify corpus-info and count response fields; the Finnish CGI-compatible parameter names mandated by the plan remain authoritative. No deviations, live provider calls, or production actions. |
| S04 | Stable form realization, ranking, and publication | S03 | completed | Codex | 2026-08-23T11:37:32Z | 2026-08-23T11:57:25Z | N/A | Removed surface dedup while rejecting duplicate slots; added the canonical signed realization artifact, durable content/projection invalidation, typed context/topic evidence, pure `form-rank-v1-alpha25`, projection/profile/evidence-specific priority history, deterministic anchor selection, and atomic ready publication with immutable refresh behavior. Activated WF03/WF05/WF09. Verification: targeted unit 54 passed; new form-frequency integration 10 passed under required xdist; documentation 10 passed; unit 859 collected; integration 457 collected; focused Ruff and `git diff --check` passed. The plan-prescribed three-file integration scope produced 10 new-path passes and 27 expected legacy `SharedPoolRepo` failures (`shared_cards`/`lemma_pool` absent under canonical v7); every nodeid is recorded in `03-cutover-ledger.md` and assigned to S13 closure. No live or production action. |
| S05 | Fresh per-user learning-state schema and repository | S02 | completed | Codex | 2026-08-23T11:57:25Z | 2026-08-23T12:15:51Z | N/A | Replaced v3 with canonical wipe-only v4 and rewrote `UserRepo` around stable learning-item SRS identity, pair/lemma clocks, monotonic decision reservation, presentation confirmation, independent failure/success replay guards, SM-2 outcomes, optimistic one-pending-form disclosure, local-day review queries, derived stats, and transactional deterministic outbox. Added user/shared snapshot DTOs and set-oriented shared candidate hydration; preserved exact DB/WAL/SHM deletion. Activated WF11/WF13. Verification: migration/manager/SM-2 unit 34 passed; user/shared snapshot integration 13 passed with required xdist; documentation 10 passed; unit 864 collected; integration 441 collected; focused Ruff and `git diff --check` passed. Legacy orchestrator/bot callers intentionally remain non-runnable until their S11/S12 cutover; no such scope was run or accepted as a new S05 failure. No live or production action. |
| S06 | Pure disclosure and unified scheduling policy | S04, S05 | completed | Codex | 2026-08-23T12:15:51Z | 2026-08-23T12:25:38Z | N/A | Added immutable typed policy, four-stage disclosure refresh, maturity/spacing and slow-escape gates, pending retention/no-relock semantics, and one deterministic scheduler for restore, retry, unanswered recovery, hard-overdue review, snapshot review ratios, exact 3:1 novel subtype, bounded debt/repayment, ready-aware starvation, stable ties, and exact no-ready demand output. Activated LF47-LF52 and WF14-WF16. Verification: targeted unit 46 passed; documentation 10 passed; unit 893 collected; integration 441 collected; focused Ruff and `git diff --check` passed. An intermediate empty-stage boundary failure exposed an overly literal prior-stage gate; the implementation was corrected to use the preceding non-empty stage and the full target scope passed. No database/network dependency, live test, or production action. |
| S07 | Fresh service demand/work schema and repository | S02, S04, S05 | completed | Codex | 2026-08-23T12:25:38Z | 2026-08-23T12:45:54Z | N/A | Replaced V7 with a canonical wipe-only V8 bootstrap: boolean aggregate form demand plus opaque renewable sources, dispatcher/pair-lane clocks, stable signed prerequisite work, stable pair/item card work, numeric custom IDs/fingerprints, stable pair/lane runs, and retained batch/stage/event/provider recovery registries without raw payload columns. Added idempotent demand upsert/withdraw/reconcile, absence-before-expiry, blocked CAS, dispatcher CAS, ready-item short-circuit, cross-process work acquisition, leases, recoverable queries, terminal idempotency, and immutable DTOs. Activated WF12/WF20, S3/S7/S27-S32/S36-S38, P15-P22/P67-P70, and C29/C32-C33/C36. Verification: prescribed five-file unit scope 53 passed; documentation 10 passed; unit 855 collected; integration 441 collected; focused Ruff and `git diff --check` passed. The separately enumerated legacy runtime scope produced 81 passes plus 27 expected failures/errors at removed V7 textual run/work tables; every exact nodeid is recorded for S09 closure. Legacy driver-facing repository methods remain only until S09 re-keys their consumers; no compatibility SQL or live/production action was added. |
| S08 | Demand forwarding, HWM, frontier, and dispatcher | S04, S07 | completed | Codex | 2026-08-23T12:45:54Z | 2026-08-23T13:00:59Z | N/A | Added full on-disk managed-user reconciliation and at-least-once outbox forwarding with opaque keys, replay around both central crash windows, monotonic H, finite `max(6, H + 3)` anchor targets, exact contiguous F, lowest-hole planning, poison-candidate backoff/replacement, active-pair derivation, lazy aggregate form demand, and a persistent 3:2:1 lane dispatcher with pair round-robin, urgency/age ordering, cap, empty-lane advancement, periodic correctness, and deactivation filtering. Activated WF17-WF19/WF21 and P71-P75 while tightening S15/S24-S26/S38 and P2/P4-P5. Verification: prescribed unit scope 12 passed; prescribed integration scope 8 passed; documentation 10 passed; unit 867 collected; integration 449 collected; focused Ruff/format and `git diff --check` passed. The 54 previously enumerated cutover failures remain assigned to S09/S13; S08 introduced no new expected failure, provider call, live run, or production action. |
| S09 | Re-key durable generation and recovery | S04, S08 | completed | Codex | 2026-08-23T13:00:59Z | 2026-08-23T13:28:28Z | N/A | Added canonical stable-ID `SupplyTarget`, prerequisite/card drivers, structured checkpoints, work-owned candidate versions, idempotent content activation/frontier publication, batch single-submit registration and resume, child-first recovery, demand satisfaction, cancellation safety, and cross-process lease/CAS fencing. Activated WF22-WF23 and refreshed P15-P60, C15/C22-C23/C30-C37, and S29-S31. Verification: prescribed unit 82 passed; prescribed integration 24 passed; former S07 impacted scope 92 passed and closes all 27 S09-owned ledger failures; documentation 10 passed; unit 851 collected; integration 409 collected; focused Ruff/format and `git diff --check` passed. No live/provider or production action. |
| S10 | Shared supply facade, lifecycle, and configuration | S09 | completed | Codex | 2026-08-23T13:28:28Z | 2026-08-23T13:55:12Z | N/A | Replaced runtime wiring with `SharedSupplyService`: strict recovery/reconcile-before-dispatch startup, concurrent-start convergence, one persistent dispatcher, bounded global queue/workers, active-pair filtering, queued-key deduplication, retry throttling, and cancellation-safe lease release. Removed the global buffer setting and added validated finite bootstrap/ahead/worker settings across app, env, README, AGENTS, and contracts. Verification: prescribed unit 46 passed; prescribed integration 13 passed; documentation 10 passed; unit 858 collected; integration 390 collected; focused Ruff/format and `git diff --check` passed. Two intermediate anchor-loader defects (async comprehension and missing finite `through_rank`) were fixed before the clean rerun. The legacy content adapter remains intentionally isolated until S13; the default facade defers unavailable candidates at the periodic tick without provider calls or a hot loop. No live/provider or production action. |
| S11 | User transactions and session orchestration cutover | S06, S10 | completed | Codex | 2026-08-23T13:55:12Z | 2026-08-23T14:15:32Z | N/A | Replaced the cursor/shared-card loop with stable-item scheduling and exact-version hydration; added reserve-before-display, separate idempotent confirmation, unanswered recovery, review/new/form mixing, bounded debt, durable no-ready/repair demands, SM-2 retry/correct transitions, disclosure refresh, anchor HWM, and restart/quarantine/content-repair semantics. Verification: prescribed unit 35 passed; prescribed integration 16 passed; adjacent repo/outbox/shared scope 29 passed; documentation 10 passed; unit 858 collected; integration 373 collected; focused Ruff/format and `git diff --check` passed. No live/provider or production action. |
| S12 | Telegram, review, stats, reset, and waiter cutover | S11 | completed | Codex | 2026-08-23T14:15:32Z | 2026-08-23T14:31:52Z | N/A | Cut Telegram handlers to one stable-item activation path; full new-unit delivery confirms only after all three sends, partial sends/restart replay are safe, ordinary wrong answers use idempotent outcomes, waiter probes are read-only, reviews/stats use form state, and reset withdraws requester demand before deleting user DB/TTS while retaining shared inventory. Shared per-connection user transaction locking prevents waiter/handler overlap. Verification: prescribed integration 64 passed; prescribed unit 26 passed; documentation 10 passed; unit 858 collected; integration 353 collected; focused Ruff/format and `git diff --check` passed. No live/provider or production action. |
| S13 | Repair, observability, admin, and legacy removal | S12 | completed | Codex | 2026-08-23T14:31:52Z | 2026-08-23T15:36:22Z | N/A | Added identity-preserving versioned repair, emergency quarantine with truthful frontier recomputation, scheduler/supply structured telemetry, inventory/work admin dump and quarantine CLI, production `RuntimeSupplyAdapter` (Codex/OpenAI online; Google one-card durable batch), and current raw-trace linkage. Deleted the old producer/queue modules, shared-pool repository, buffer facade, compatibility prompt/retry paths, obsolete live helpers/tests, and stale API/index names; rewired Telegram topic/reset reconciliation to the stable supply API. Updated all six contracts, README, AGENTS, manifests, and live canaries. Verification: full unit 690 passed and full integration 174 passed before the final naming-only cleanup; expanded S13 unit scope 128 passed; expanded S13 integration scope 27 passed. The required legacy grep is empty except `tests/unit/test_db_shared_inventory.py` (`topic_generation_progress`) and `tests/unit/test_db_migrations.py` (`topic_card_pointer`), both deliberate schema-absence guards. All 27 S13-owned historical expected failures were removed with their obsolete test files and replaced by current direct coverage. No live/provider or production action. |
| S14 | Full offline gate and documentation closure | S13 | completed | Codex | 2026-08-23T15:38:20Z | 2026-08-23T15:48:53Z | N/A | Fresh user/shared/service schemas are v4/v7/v8 with `integrity_check=ok`, empty FK checks, and FK enforcement enabled. Final-code gates: unit 690 passed; integration 174 passed; docs/timeout 12 passed; lint, format (163 files), and `git diff --check` passed; 14 live nodeids collect without execution. All six contracts expose test-coverage status; review/TTS/allowlist/session retain direct tests; unfinished-adapter/TODO scan is empty; every expected-failure row is closed. Corrected the stale Google model in `.env.example` and restored the plan-required physical `shared_pool.sqlite` default while retaining shared-inventory domain/API names. Prepared exact deployment-derived storage/project/bucket targets without external or production mutation; remote file enumeration remains a mandatory pre-wipe read-only check. |
| S15 | Approved live acceptance and production cutover | S14 | completed | Codex | 2026-08-23T15:48:53Z | 2026-08-23T16:53:46Z | N/A | Operator approved only the canonical Codex/Korp scope and prohibited all Google/Vertex and direct OpenAI API access. Final run `20260823_161235_3891` passed all 10 nodeids in 137.01 s: 8 Korp + 2 production `RuntimeSupplyAdapter` flows, 12 Codex online calls, 264,850 total tokens, 0 batch jobs/retries/token-limit markers, and a clean 12-entry trace audit with both isolated threads archived. Earlier approved attempts exposed and fixed real Korp POS tags/current live harness APIs plus poison-anchor replacement bypass. Post-live final gate: unit 690 passed; integration 175 passed; lint passed; format check reports 163 files formatted; `git diff --check` passed; 14 live nodeids collect. Google/Vertex and OpenAI-audio remain deliberately unrun and unclaimed. Operator clarified that remote deployment is outside this plan execution, so no production inventory, wipe, deploy, or smoke was performed; the earlier SSH fingerprint request was unnecessary and no key was accepted. This is an explicit scope deviation from the illustrative production-cutover half of S15, not an unfinished implementation item. |

## 4. Dependency shape

~~~text
S00 contract/test map
  |
S01 catalog
  |
S02 shared schema/repo
  |-------------------|
S03 Korp              S05 user schema/repo
  |                    |
S04 form publication--+--> S06 scheduler
  |                    |
  +--> S07 service schema
          |
         S08 demand/frontier/dispatcher
          |
         S09 durable generation/recovery
          |
         S10 supply lifecycle
          |             |
          +----------> S11 session orchestration
                         |
                        S12 Telegram/user flows
                         |
                        S13 cleanup/hardening
                         |
                        S14 offline gate
                         |
                        S15 live/cutover
~~~

## 5. Canonical schema strategy

Keep the current bootstrap module filenames because the application imports
them, but replace their SQL bodies with one canonical schema each. There are no
historical migration steps.

Use new monotonically higher versions so an accidentally retained old database
cannot be mistaken for a valid fresh database:

| Database | Current | New canonical version | Required behavior |
|----------|---------|-----------------------|-------------------|
| Per-user | 3 | 4 | Create v4 from empty; every other version fails with wipe-required guidance. |
| Shared pool/inventory | 6 | 7 | Create v7 from empty; every other version fails with wipe-required guidance. |
| Service | 7 | 8 | Create v8 from empty; every other version fails with wipe-required guidance. |
| LLM trace | 1 | unchanged unless linkage requires DDL | Preserve independently; it is not learner/supply state. |

The user/shared/service databases have no cross-file SQLite foreign keys.
References across them are application-level stable IDs and must be validated
at boundaries. Within each database, enable `PRAGMA foreign_keys = ON` and use
real foreign keys, checks, and uniqueness constraints.

## 6. Codebase impact map

| Current area | Target responsibility | Primary files |
|--------------|-----------------------|---------------|
| Exact CEFR blocks | Canonical cumulative, mode-filtered projections | `content/lemma_form_catalog.yml`, `src/yki/core/lemma_form_catalog.py` |
| Surface-deduplicated form plan | Stable slot-identified lexical forms | `src/yki/core/prefetch/lemma_forms.py`, `src/yki/llm/prompts.py`, `src/yki/llm/schemas.py` |
| Lemma-only Korp count | Raw lemma/surface distributions and versioned evidence | `src/yki/korp/client.py`, `src/yki/core/prefetch/context_hints.py`, new `src/yki/core/form_frequency.py`, new `src/yki/core/prefetch/form_frequency.py` |
| `shared_cards` queue | Pair inventory, logical learning items, replaceable card versions | `src/yki/db/shared_pool_migrations.py`, new `src/yki/db/shared_inventory_repo.py`, `src/yki/db/types.py`, `src/yki/core/models.py` |
| `is_presented` buffer | HWM/frontier plus explicit form demand | new `demand.py`, `frontier.py`, `dispatcher.py`, `supply_planner.py` under `src/yki/core/prefetch/` |
| Textual target work | Stable pair/item/version work | `src/yki/db/service_migrations.py`, `src/yki/db/service_repo.py`, `src/yki/core/prefetch_work.py`, `src/yki/prefetch_state.py`, prefetch executors/recovery modules |
| Shared-ID user cursor | Per-user lemma/form disclosure state | `src/yki/db/migrations.py`, `src/yki/db/repo.py`, new `src/yki/core/learning_state.py` |
| Lesson/review split selector | One pure explainable scheduler | new `src/yki/core/learning_scheduler.py`, new `src/yki/core/learning_policy.py`, `src/yki/core/session.py` |
| Correct-answer top-up | Idempotent user outbox and supply reconciliation | `src/yki/core/session.py`, `src/yki/bot/conversation.py`, supply facade |
| Shared-card admin | Logical-item/card-version repair and quarantine | `src/yki/__main__.py`, `src/yki/core/prefetch/deleted_cards.py` |
| Old buffer config | Finite anchor and worker settings | `src/yki/defaults.py`, `src/yki/config.py`, `.env.example`, `README.md`, `AGENTS.md`, Ansible variables/templates, config tests |

## 7. Session specifications

### S00 — Map contract deltas and acceptance

**Objective:** map every approved target rule to its future normative contract,
test, and owning implementation session without making root contracts describe
behavior that does not exist yet.

**Files:**

- all six root contracts, read-only for current-clause inventory;
- new `plans/word-form-learning-architecture/03-cutover-ledger.md`;
- this tracker.

**Work:**

1. Create the ledger with `Historical` in its opening and tables for:

   - target rule;
   - current contract clause(s);
   - owning implementation session;
   - planned direct test anchor;
   - contract/test status;
   - expected failing nodeid, reason, introduced-by, and must-close-by session.

2. Map the three clocks, stable identities, fresh schemas, H/F, disclosure,
   scheduler, presentation, outbox, and recovery decisions. Mark every target
   clause `proposed`; do not edit normative root clauses in S00.
3. Assign every current provider recovery invariant to an owning S07-S13
   change so none disappears during terminology replacement.
4. Run the current full offline baseline before implementation. If it is not
   green, record pre-existing failures separately and do not classify them as
   architecture cutover failures.
5. Define planned live changes and budget placeholders without running live
   tests.
6. In later sessions, switch each root clause from current to target only when
   the governed implementation and direct tests land in that same session.

**Verification:**

```bash
.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/python -m pytest tests/unit --collect-only -v
.venv/bin/python -m pytest tests/integration --collect-only -v \
  -n 16 --dist=load
```

**Exit criteria:** every approved decision has one future contract owner and
test anchor; current root contracts remain truthful; baseline and any
pre-existing failures are recorded; the cutover failure ledger starts empty.

**Normative contract ownership after S00:**

| Sessions | Contracts updated with implementation/tests |
|----------|---------------------------------------------|
| S01-S04 | `LLM_CONTENT_CONTRACT.md`, relevant shared/evidence clauses in `STORAGE_CONTRACT.md` and `PREFETCH_CONTRACT.md` |
| S05-S06 | `STORAGE_CONTRACT.md` and `LEARNER_FLOW_CONTRACT.md` for user state and pure policy |
| S07-S10 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md`, and affected `OBSERVABILITY_CONTRACT.md` clauses |
| S11-S12 | `LEARNER_FLOW_CONTRACT.md` and storage/session clauses activated by the runtime cutover |
| S13 | repair/admin/observability clauses plus `LIVE_TEST_CONTRACT.md` planned nodeids |
| S14 | cross-contract consistency and final test-coverage status closure |
| S15 | observed live budgets/evidence in `LIVE_TEST_CONTRACT.md` |

### S01 — Canonical catalog v2 and projections

**Objective:** make the catalog the deterministic source of eligibility,
stage, register, order, and anchor candidacy.

**Files:**

- `content/lemma_form_catalog.yml`;
- `src/yki/core/lemma_form_catalog.py`;
- `src/yki/core/corpus_profiles.py` for corrected corpus descriptions;
- projection call sites in `src/yki/core/prefetch/lemma_forms.py` and current
  live/integration helpers;
- catalog/form-plan test helpers and unit tests.

**Work:**

1. Canonicalize 306 level entries into 259 unique slots. Preserve the 47
   structurally identical repeats as one slot with the earliest `min_cefr`.
2. Curate `stage = core | common | secondary | rare` and
   `anchor_candidate` for every slot. This is the main human-review checkpoint;
   do not infer all stages solely from CEFR or frequency.
3. Store one ordered form list per lemma type with `min_cefr`, `stage`, register,
   shape, morph payload, and anchor flag.
4. Add broad Korp POS metadata at lemma-type level where deterministic; use
   unknown/null for invariant types rather than asking the LLM to invent POS.
5. Replace exact-level lookup with
   `get_projection(lemma_type, max_cefr, mode)`.
6. Fail explicitly on an empty projection or a projection without a compatible
   anchor; remove fallback-to-unfiltered behavior.
7. Implement canonical serialization and two hashes:
   `catalog_content_signature` and projection-specific `projection_signature`.
8. Ensure signatures cover morph, shape, register, CEFR, stage, anchor flag,
   order, mode, and the complete eligible set.
9. Keep stage/anchor/frequency data out of the LLM output schema and expose a
   separate prompt representation.
10. Move every `get_level_type_block(...).filter_for_mode(...)` caller to the
    signed projection API in the same session; do not leave a compatibility
    alias with the old exact-block semantics.

**Required cumulative projection counts:**

| Lemma type | A1 | A2 | B1 | B2 |
|------------|---:|---:|---:|---:|
| `noun_countable` | 10 | 18 | 22 | 25 |
| `noun_mass` | 9 | 9 | 11 | 12 |
| `noun_plural_only` | 9 | 9 | 11 | 13 |
| `proper_noun` | 9 | 9 | 11 | 11 |
| `adjective_non_comparable` | 10 | 18 | 22 | 25 |
| `adjective_comparable` | 10 | 20 | 25 | 29 |
| `verb_full` | 15 | 40 | 56 | 67 |
| `pronoun_nominal` | 10 | 18 | 22 | 25 |
| `pronoun_personal` | 10 | 10 | 12 | 12 |
| `numeral_cardinal` | 3 | 9 | 11 | 11 |
| `numeral_ordinal` | 10 | 18 | 22 | 25 |
| `adverb_comparable` | 1 | 2 | 3 | 3 |
| `invariant` | 1 | 1 | 1 | 1 |

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_lemma_form_catalog.py \
  tests/unit/test_corpus_profiles_weights.py \
  tests/unit/test_prefetch_form_plan_normalization.py -x -v
.venv/bin/ruff check \
  src/yki/core/lemma_form_catalog.py \
  src/yki/core/corpus_profiles.py \
  tests/unit/test_lemma_form_catalog.py
```

**Exit criteria:** all projections are deterministic, cumulative, signed, and
have a compatible anchor; the 259-slot count is asserted; no runtime consumer
needs exact-block semantics.

### S02 — Fresh shared inventory schema and repository

**Objective:** establish stable lexical, pair, item, content, and evidence
identity without queue semantics.

**Files:**

- `src/yki/db/shared_pool_migrations.py`;
- new `src/yki/db/shared_inventory_repo.py`;
- `src/yki/db/shared_pool_repo.py` only while extracting reusable behavior;
- `src/yki/db/types.py`;
- `src/yki/core/models.py`;
- shared DB unit/integration tests and `tests/conftest.py` fixtures.

**Canonical shared tables:**

- `lexemes`;
- `lexeme_forms`, unique by lexeme/slot/variant/register, never surface alone;
- `learning_pairs`, unique by topic/mode;
- `pair_lemmas`, unique by pair/rank and pair/lexeme, with reserved/published
  state and immutable lexical/anchor identity after publication; rejected
  candidate attempts live in service events, not competing rank rows;
- `pair_form_items`, the frozen stage/rank/evidence projection;
- `learning_items`, one logical item per pair/form;
- `card_versions`, with candidate/active/superseded/quarantined state;
- `pair_supply_state`, including H and F;
- `active_learning_pairs` and a durable expansion lease/fence;
- `korp_lexeme_snapshots`, `korp_surface_observations`, and
  `lemma_form_priorities`;
- schema version metadata.

**Work:**

1. Replace the v6 SQL body with a single v7 bootstrap. Delete legacy tables
   from canonical SQL: `lemma_pool`, `lemma_form_plan`,
   `lemma_form_plan_meta`, lemma-only `korp_cache`, `shared_cards`, and
   `topic_generation_progress`.
2. Do not implement `ALTER`, copy, backfill, compatibility views, or legacy
   detection beyond a wipe-required version error.
3. Enable foreign keys on every shared connection and define cascade/restrict
   behavior deliberately.
4. Separate `InventoryCard` content from user `FormProgress` domain types.
5. Make logical item identity stable while active content versions can be
   atomically replaced.
6. Store priority identity with
   `(lexeme_form_id, projection_signature, corpus_profile_version,
   ranking_policy_version, evidence_fingerprint)`.
7. Implement repository transactions for stable slot UPSERT, rank reservation,
   pair publication, frozen form projection, card activation, quarantine, HWM
   `MAX`, and contiguous frontier recomputation.
   A reserved rank may replace an unpublished failed candidate in its one row;
   replacement atomically removes its learner-invisible pair-form/item drafts
   but retains reusable global evidence. Publication makes lemma, anchor, item
   IDs, and form surfaces immutable.
8. Never reuse a deprecated stable ID for another slot or lexical identity.
9. Add set-oriented scheduler inventory hydration by pair/item IDs; avoid N+1
   queries.
10. Keep the configured filename `shared_pool.sqlite`, even though its meaning
    is now shared inventory.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_db_migrations.py \
  tests/unit/test_db_shared_pool.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_db_shared_pool_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check src/yki/db src/yki/core/models.py \
  tests/unit/test_db_shared_pool.py \
  tests/integration/test_db_shared_pool_integration.py
```

Add assertions for duplicate normalized surfaces in different slots, stable ID
UPSERT, one active content version, foreign-key checks, old-version rejection,
atomic pair publication, HWM monotonicity, and frontier gaps.

**Exit criteria:** a fresh shared database represents the complete target
identity model and contains no presentation/cursor/all-forms queue state.

### S03 — Typed Korp evidence acquisition

**Objective:** acquire reusable form distributions with explicit corpus
metadata and honest zero/unavailable semantics.

**Files:**

- `src/yki/korp/client.py`;
- `src/yki/core/prefetch/context_hints.py`;
- new `src/yki/core/prefetch/form_frequency.py`;
- `src/yki/adapters/fake.py`;
- `tests/integration/test_korp_client_integration.py`;
- new official-shaped fixtures under `tests/fixtures/korp/`;
- new `tests/integration/test_form_frequency_integration.py`.

**Work:**

1. Keep the current lemma-frequency adapter only until topic-seed callers are
   moved, and add typed results for corpus info and count distributions:
   corpus revision/size/attributes, grouped value, absolute count, per-million
   count, sum, and method.
2. Implement `command=info` parsing and `command=count` with
   `groupby=word`, `ignore_case=word`, a safely escaped lemma query, and a broad
   POS constraint only where catalog mapping is reliable.
3. Parse `absolute`, `relative`, `sums.absolute`, and `sums.relative` for every
   requested corpus. A missing corpus block is unavailable, not an observed
   zero.
4. Do not use the current hit-query fallback for `[lemma=...] + groupby=word`;
   it cannot reconstruct a distribution.
5. Persist one raw lexeme/corpus snapshot and the full returned surface
   distribution, not only surfaces in the current projection.
6. Distinguish `observed`, `unavailable`, and `error`; permit an observed total
   of zero and require null totals for unavailable/error.
7. Version the method as `surface_only-word-v1`; fingerprint the escaped query,
   corpus revision, status, totals, and sorted observations rather than row IDs.
8. Batch missing corpora, memoize corpus info per process, and use in-process
   single-flight. Database uniqueness is the cross-process convergence barrier.
9. Make Korp failure return prior-only evidence. It must not fail lemma
   publication or enter learner-facing code.
10. Extend the fake with corpus info/distribution setup and a call log.

**Required fixtures:**

```text
tests/fixtures/korp/info_ylenews_2024.json
tests/fixtures/korp/count_kauppa_by_word.json
tests/fixtures/korp/count_zero_by_word.json
tests/fixtures/korp/count_missing_corpus.json
tests/fixtures/korp/count_error.json
```

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/integration/test_korp_client_integration.py \
  tests/integration/test_form_frequency_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check \
  src/yki/korp/client.py \
  src/yki/core/prefetch/form_frequency.py \
  src/yki/adapters/fake.py \
  tests/integration/test_korp_client_integration.py \
  tests/integration/test_form_frequency_integration.py
```

**Exit criteria:** one lemma distribution request can supply raw absolute,
per-million, and within-lemma evidence for all projected forms; outage and zero
are observably different; no request is made per individual form.

### S04 — Stable form realization, ranking, and publication

**Objective:** preserve every catalog slot, compute projection-aware priority,
choose one immutable anchor, and publish a frozen pair curriculum.

**Files:**

- `src/yki/core/prefetch/lemma_forms.py`;
- new `src/yki/core/form_frequency.py`;
- `src/yki/core/prefetch/form_frequency.py`;
- `src/yki/core/prefetch/topic_seeds.py`;
- `src/yki/core/prefetch/context_hints.py`;
- `src/yki/core/prefetch/batch_rounds.py`;
- `src/yki/core/prefetch/stage_rounds.py`;
- `src/yki/core/prefetch/work_state.py`;
- `src/yki/llm/prompts.py` and `src/yki/llm/schemas.py`;
- relevant unit, integration, and live fixture definitions.

**Work:**

1. Remove normalized-surface deduplication from both
   `coerce_runtime_form_plan()` and
   `normalize_structured_lemma_form_output()`. Retain two identical Finnish
   spellings when their slot IDs differ; still reject duplicate slot IDs.
2. Change the prompt from “remove duplicates” to “remove duplicate slot IDs;
   retain distinct syncretic slots.” Keep stage, anchor, and frequency fields
   provider-independent.
3. Canonicalize LLM output by catalog order and validate full slot coverage.
4. Replace delete/reinsert form plans with stable slot UPSERT. Surface changes
   may update the same form identity only while no published pair references
   it; afterward the repository rejects mutation. A different slot never
   inherits its ID, and published-surface correction is a separate versioned
   design rather than silent content invalidation.
5. Consolidate the two current form-plan codecs into one artifact containing
   projection signature and sorted slot/surface/shape data.
6. Replace `catalog_id` as durable invalidation input with the full content and
   projection signatures in lemma work, sequential work, and batch work.
7. Implement pure `form-rank-v1-alpha25` scoring from the design:

   - `K` counts unique, single-token, unambiguous projected surfaces;
   - analytic forms are `unsupported_analytic`;
   - every slot sharing a surface is `ambiguous_surface`;
   - observed absence differs from unavailable;
   - missing corpora are removed from normalized weights but reduce confidence;
   - an all-zero stage sets effective confidence to zero and uses catalog prior;
   - when `K = 0`, skip smoothing, set confidence to zero, and use catalog prior;
   - frequency reorders only inside a stage;
   - ties use catalog order, slot ID, then stable form ID.

8. Key derived priorities by form plus projection, corpus profile, policy, and
   evidence fingerprint. Assert that A1/B2 and `yki`/`real_life` projections
   cannot accidentally reuse ranks.
9. Publication order is:

   ```text
   resolve lexeme/type
   -> build signed projection
   -> realize and upsert every stable form
   -> ensure raw Korp snapshots
   -> compute projection priorities
   -> select anchor
   -> freeze pair_form_items and learning_items
   -> validate ready anchor content
   -> publish pair_lemma
   ```

10. Select the anchor by compatible explicit candidate, teachability, stage,
    priority, catalog order, and stable form ID. Freeze it at publication.
11. Move context hints and topic-seed frequency to the new snapshot API.
    Preserve `None` versus zero and stop treating a sum of incomparable raw
    corpus counts as scientific frequency.
12. A later evidence refresh may add a new derived cache entry, but must not
    mutate published `pair_form_items` or the anchor.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_lemma_form_catalog.py \
  tests/unit/test_prefetch_form_plan_normalization.py \
  tests/unit/test_form_frequency.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_prefetch_form_plan_integration.py \
  tests/integration/test_form_frequency_integration.py \
  tests/integration/test_prefetch_topic_seeds_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check \
  src/yki/core/form_frequency.py \
  src/yki/core/prefetch/lemma_forms.py \
  src/yki/core/prefetch/form_frequency.py \
  src/yki/core/prefetch/topic_seeds.py
```

Create `tests/unit/test_form_frequency.py`. Include arithmetic fixtures for
alpha 25, partial corpus coverage, all-zero stage, ambiguous surface, analytic
fallback, stage boundary, deterministic ties, and every signature dimension.

**Exit criteria:** form identity is slot-safe end to end; ranking is pure,
versioned, and projection-specific; Korp failure cannot block publication; a
published curriculum never silently reorders.

### S05 — Fresh per-user learning-state schema and repository

**Objective:** replace card cursor/progress with atomic lemma/form disclosure,
SRS, decision, and outbox state.

**Files:**

- `src/yki/db/migrations.py`;
- `src/yki/db/repo.py`;
- `src/yki/db/manager.py` where reset lifecycle needs adjustment;
- new `src/yki/core/learning_state.py`;
- `src/yki/core/models.py`;
- `tests/unit/test_db_migrations.py`;
- `tests/integration/test_db_user_repo_integration.py`;
- `tests/conftest.py`.

**Canonical user tables:**

- existing `settings`, `sessions`, and `active_session_state`, with the active
  JSON schema replaced rather than migrated;
- singleton `user_clock` with completed `activity_seq` and next global decision
  sequence;
- `user_pair_state` with next lemma rank, pair novel-presentation sequence,
  3:1 phase, bounded form debt, and policy version;
- `user_lemma_state` with first exposure, highest unlocked stage, one pending
  form item, eligibility clocks, and optimistic version;
- `user_form_state` with stable learning-item identity, audit snapshots,
  presentation idempotency, answer-cycle idempotency, and SM-2 fields;
- `scheduler_outbox` with deterministic event key, payload, status, attempts,
  timestamps, and next-attempt time.

**Work:**

1. Replace the v3 SQL body with a single v4 bootstrap. Remove
   `card_progress` and `topic_card_pointer`; add no legacy conversion.
2. Keep SRS identity on `learning_item_id`, not content version or shared row
   order. Store topic/mode/lemma/slot snapshots for audit and reset-safe stats.
3. Create a form row only after a confirmed full presentation; absence means
   never confirmed, not locked.
   Initialize an unanswered row with zero repetitions, null quality, and a due
   timestamp at presentation time.
4. Derive introduced/acquired/stable/consolidated/due predicates from stored
   fields; do not add a terminal mastered flag.
5. Add transactional APIs rather than exposing multi-step CRUD:

   - `UserRepo.load_scheduler_state()` reads only user-owned clocks, lemma/form
     state, reviews, and active decision;
   - `SharedInventoryRepo.hydrate_schedulable_candidates()` separately loads
     set-oriented shared candidates;
   - the session orchestrator composes the immutable scheduler snapshot after
     both reads, outside either database transaction;
   - reserve a monotonic decision and persist the active payload;
   - confirm presentation exactly once;
   - apply first incorrect and eventual correct outcomes exactly once per
     presentation cycle;
   - refresh/unlock one pending form;
   - advance the anchor rank only on successful anchor completion;
   - append central-effect outbox rows in the same user transaction;
   - query due/windowed review and learning stats.

6. Separate clocks:

   - full confirmed novel presentation advances pair phase and novel sequence;
   - successful unit completion advances global activity sequence;
   - review interruptions do not advance the novel phase;
   - waiter polling advances nothing.

7. Use `BEGIN IMMEDIATE` around decision/confirm/outcome transitions and
   decision IDs for replay. Do not hold a user transaction across Telegram,
   Korp, LLM, or other network calls.
8. Store failure and success application IDs separately so wrong-then-correct
   is legal while duplicate updates are no-ops.
9. Preserve the current `DBManager.delete_user()` exact DB/WAL/SHM behavior;
   a hard reset removes every new user table and emits/cancels central desired
   demand according to later outbox handling.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_db_migrations.py \
  tests/unit/test_db_manager_cleanup.py \
  tests/unit/test_srs_sm2.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_db_user_repo_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check \
  src/yki/db/migrations.py \
  src/yki/db/repo.py \
  src/yki/core/learning_state.py \
  tests/integration/test_db_user_repo_integration.py
```

Add transaction/replay tests for decision reservation, presentation replay,
wrong replay, wrong-then-correct, phase and clock separation, outbox atomicity,
one pending form, review windows based on `first_presented_at`, and old-version
wipe rejection.

**Exit criteria:** all authoritative learner progress is form/lemma based,
atomic, and independent of shared insertion order; no cursor API remains in the
new repository surface.

### S06 — Pure disclosure and unified scheduling policy

**Objective:** implement an I/O-free deterministic decision engine with
explainable reasons.

**Files:**

- new `src/yki/core/learning_policy.py`;
- new `src/yki/core/form_disclosure.py` if separation improves clarity;
- new `src/yki/core/learning_scheduler.py`;
- `src/yki/defaults.py` for immutable product defaults;
- new `tests/unit/test_form_disclosure.py`;
- new `tests/unit/test_learning_scheduler.py`.

**Work:**

1. Define typed stages, lanes, maturity predicates, candidate DTOs,
   `SchedulerSnapshot`, and `SchedulingDecision` with a machine-readable reason
   code and tie-break evidence.
2. Inject a `SchedulerPolicy`; do not initially expose every pedagogical value
   as an environment variable.
3. Implement stage and spacing gates exactly as approved, including the slow
   escape gates and at most one stage unlock per refresh.
4. Persist/retain one next pending form. A lapse pauses future unlock but never
   relocks an already opened stage.
5. Implement review selection:

   - restore/retry first;
   - then serve an introduced-but-unanswered item, with the anchor blocking the
     exact next lemma rank first and otherwise the oldest presentation;
   - optional seven-day hard-overdue override;
   - `N`, `N,N,R`, `N,R`, or `N,R,R` from the session-start due snapshot;
   - deterministic review ordering.

6. Implement the novel subtype pattern `NEW, NEW, NEW, FORM`, max one
   consecutive familiar-lemma form when a ready new lemma exists, and form
   ordering/deadline from the design.
7. Create debt only when a logically eligible target lacks content or its form
   phase is displaced. Cap debt and repay one unit after a form presentation.
8. Starvation applies after eligibility and readiness: eight further pair novel
   decisions or seven elapsed days from persisted eligibility, evaluated at the
   next scheduling opportunity. It does not promise supply latency.
9. Model `NO_READY_CONTENT` explicitly, including the exact missing item/rank
   demands the caller should persist.
10. Ensure candidate order never depends on unordered Python containers,
    current wall clock without injection, or database row arrival order.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_form_disclosure.py \
  tests/unit/test_learning_scheduler.py \
  tests/unit/test_srs_sm2.py -x -v
.venv/bin/ruff check \
  src/yki/core/learning_policy.py \
  src/yki/core/form_disclosure.py \
  src/yki/core/learning_scheduler.py \
  tests/unit/test_form_disclosure.py \
  tests/unit/test_learning_scheduler.py
```

Required cases include every normal/escape gate boundary, empty stages,
one-form lemmas, exact 3:1 sequence, review interruption, hard-overdue review,
missing-content debt, no debt from polling/locked forms, debt cap/repayment,
anti-starvation, no two forms in a row, deterministic ties, and no relock after
lapse.

**Exit criteria:** the same immutable snapshot always yields the same decision
and reason; all scheduling policy has fast unit coverage and no database or
network dependency.

### S07 — Fresh service demand/work schema and repository

**Objective:** replace textual queue targets with idempotent aggregate demand
and stable supply work while retaining durable provider recovery primitives.

**Files:**

- `src/yki/db/service_migrations.py`;
- `src/yki/db/service_repo.py`;
- `src/yki/db/types.py`;
- `src/yki/prefetch_state.py`;
- service migration/repository unit tests.

**Canonical service additions/changes:**

- `form_supply_demands`, one aggregate desired state per pair/item;
- `form_supply_demand_sources`, opaque requester/generation rows so reset and
  TTL can withdraw one learner without deleting another learner's need;
- `supply_dispatch_state` and per-pair/lane fairness state;
- global lexeme/form prerequisite work keyed by stable identity/signature;
- supply-card work keyed by pair/item/content-policy version;
- existing run, batch-job, stage-call, flow-event, provider-state, lease, and
  checkpoint concepts adapted to new stable keys.

**Work:**

1. Replace the v7 SQL body with a single v8 bootstrap. Add no upgrade SQL.
2. Make desired demand boolean/idempotent. Repeated polling must update urgency
   or timestamp, never increment an unbounded request counter.
3. Use source rows only for aggregation/cancellation; they are not a lesson
   queue and carry no authoritative learner curriculum state.
4. Add repository APIs for demand upsert/withdraw/reconcile, atomic dispatcher
   sequence, pair/lane service, work acquisition, recoverable work, and
   ready-item short-circuit.
5. Enforce one active work item per
   `(pair_id, learning_item_id, content_policy_version)` in SQL.
6. Re-key custom provider IDs and fingerprints using durable numeric IDs and
   attempt number, never raw surface text.
7. Preserve compare-and-swap transitions, leases, heartbeats, terminal
   idempotency, recorded Vertex job identity, stage calls, and flow events.
8. Keep raw LLM payloads out of service DB and linked by `trace_id` as before.
9. Define renewable requester leases and blocked/backoff status without
   treating them as learner progress. A source may expire only after the global
   managed-user reconciliation no longer finds matching desired state; simple
   age or learner inactivity is insufficient.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_service_migrations.py \
  tests/unit/test_service_repo_work_items.py \
  tests/unit/test_service_repo_recovery.py \
  tests/unit/test_service_repo_stage_events.py \
  tests/unit/test_service_repo_llm_provider_state.py -x -v
.venv/bin/ruff check \
  src/yki/db/service_migrations.py \
  src/yki/db/service_repo.py \
  src/yki/prefetch_state.py
```

Add tests for concurrent identical demand, two requester sources, cancellation
of one source, stale demand already satisfied, one active work constraint,
dispatcher CAS, old-version rejection, and no raw payload columns.

**Exit criteria:** service DB expresses desired supply and crash-safe work only;
it contains no per-user curriculum queue and no old textual form target key.

### S08 — Demand forwarding, HWM, frontier, and dispatcher

**Objective:** connect per-user desired state to bounded shared expansion and a
fair durable work selector.

**Files:**

- new `src/yki/core/prefetch/demand.py`;
- new `src/yki/core/prefetch/frontier.py`;
- new `src/yki/core/prefetch/dispatcher.py`;
- new `src/yki/core/prefetch/supply_planner.py`;
- `src/yki/db/manager.py` or a focused user-DB scanner;
- shared/service repositories;
- new demand/frontier/dispatcher unit and integration tests.

**Work:**

1. Implement an outbox forwarder that scans every managed on-disk user
   database, applies each event idempotently to shared/service state, and marks
   the user row delivered only after the central write succeeds. Pair
   activation may still depend on selected topics, but durable desired-state
   reconciliation cannot be limited to recently active users.
2. Use deterministic event keys and opaque requester keys. A crash at any point
   must converge through replay; no distributed transaction is attempted.
3. For a validated next-lemma request, atomically apply
   `H = max(H, requested_rank)`. H never falls and never advances from F.
4. For an additional form, upsert/withdraw the requester source and recompute
   aggregate desired state. A ready item satisfies demand without provider work.
   Reconciliation renews still-valid source leases from pending user state;
   only absent/cancelled state becomes expiry-eligible.
5. Implement finite anchor target:

   ```text
   target = max(INITIAL_ANCHOR_BOOTSTRAP_SIZE,
                requested_lemma_high_watermark + ANCHOR_PREFETCH_AHEAD)
   ```

   Initial values are 6 and 3. Never derive target from `F + ahead`.
6. Reserve the minimum missing anchor rank at or below target. Publish only
   after its anchor item has active, quality-approved content.
7. Recompute F from the longest contiguous sequence of published, usable
   anchors. Out-of-order completion must not jump a hole.
8. Handle repeatedly failing unpublished candidates with bounded retries and
   same-rank replacement. Published rank/lemma/anchor/item identities remain
   immutable.
9. Implement persistent dispatcher cycle:

   ```text
   DEMAND, DEMAND, DEMAND, ANCHOR, ANCHOR, METADATA
   ```

10. Within each lane, use persistent pair round-robin, urgency/age ordering,
    retry `not_before`, and a per-pair batch cap. Advance past empty lanes.
11. Use one global wake optimization plus periodic reconciliation; correctness
    must not depend on a wake event.
12. Validate pair deactivation: no new proactive dispatch, already submitted
    external work remains recoverable, inventory remains available.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_supply_demand.py \
  tests/unit/test_supply_frontier.py \
  tests/unit/test_supply_dispatcher.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_supply_outbox_integration.py \
  tests/integration/test_supply_frontier_concurrency.py \
  tests/integration/test_supply_coordinator_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check \
  src/yki/core/prefetch/demand.py \
  src/yki/core/prefetch/frontier.py \
  src/yki/core/prefetch/dispatcher.py \
  src/yki/core/prefetch/supply_planner.py
```

Required cases: lost wake, outbox crash before/after central apply, concurrent
HWM `MAX`, no `F + ahead` runaway, lowest hole first, exact lane cycle, pair
fairness, two demand sources, stale ready demand, poison unpublished lemma,
deactivation, and no network await inside a DB transaction.

**Exit criteria:** one fast user can advance bounded shared anchor supply while
slow users neither block nor have their individual state changed; additional
forms are supplied only from aggregate eligible demand.

### S09 — Re-key durable generation and recovery

**Objective:** adapt the proven sequential/batch/recovery machinery to stable
supply work without weakening crash guarantees.

**Files:**

- `src/yki/core/prefetch/models.py`;
- `src/yki/core/prefetch_work.py`;
- `src/yki/prefetch_state.py`;
- `src/yki/core/prefetch/support.py`;
- `src/yki/core/prefetch/checkpoints.py`;
- `src/yki/core/prefetch/batch_rounds.py`;
- `src/yki/core/prefetch/stage_rounds.py`;
- `src/yki/core/prefetch/batch_results.py`;
- `src/yki/core/prefetch/batch_executor.py`;
- `src/yki/core/prefetch/sequential_executor.py`;
- `src/yki/core/prefetch/work_state.py`;
- `src/yki/core/prefetch/recovery.py`;
- `src/yki/core/prefetch/batch_recovery.py`;
- `src/yki/core/prefetch/units.py` and `prompting.py`;
- all current work, batch, lease, checkpoint, and recovery tests.

**Work:**

1. Replace `PrefetchTarget`/target-text identity with `SupplyTarget` containing
   pair, stable lexeme/form/item, lane, pair rank, content policy version, and
   signed projection metadata.
2. Re-key work acquisition, checkpoints, custom IDs, batch payload echo,
   result matching, fingerprints, and observability context.
3. Preserve every currently contracted recovery guarantee:

   - recorded Vertex jobs are collected, never casually resubmitted;
   - CAS/lease/heartbeat and live-run isolation remain effective;
   - cancellation does not rewrite domain state;
   - parent completion waits for all owned work;
   - accepted/finalizing work has strict replay requirements;
   - provider identity and trace linkage survive recovery.

4. Use this finalization order:

   ```text
   validate LearningUnit
   -> save candidate card version
   -> atomically activate content on logical item
   -> publish/recompute frontier when this is an anchor
   -> mark service work saved
   -> reconcile demand as satisfied
   ```

5. On restart after content save but before service terminalization, detect the
   ready item and terminalize without another LLM/Vertex request.
6. Keep prerequisite form realization/frequency artifacts versioned and
   recoverable; a signature mismatch starts new work instead of accepting stale
   output.
7. Keep sequential and batch implementations semantically equivalent.
8. Never hold any SQLite transaction across LLM, Korp, GCS, Vertex, or TTS I/O.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_prefetch_state_machine.py \
  tests/unit/test_prefetch_work_cas.py \
  tests/unit/test_prefetch_target_driver_boundaries.py \
  tests/unit/test_prefetch_batch_executor.py \
  tests/unit/test_batch_job_tracking.py \
  tests/unit/test_batch_poll_crash_interceptor.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_prefetch_target_work_integration.py \
  tests/integration/test_prefetch_recovery_target_work_integration.py \
  tests/integration/test_prefetch_batch_recovery_integration.py \
  tests/integration/test_prefetch_recovery_download_integration.py \
  tests/integration/test_prefetch_batch_finalizing_integration.py \
  tests/integration/test_prefetch_lease_lifecycle_integration.py \
  -x -v -n 16 --dist=load
```

Rename test files/symbols to `supply_*` where that improves the final suite;
the commands above refer to current anchors and must be updated in the tracker
if files are renamed. Record the final nodeids rather than silently omitting
coverage.

**Exit criteria:** sequential and batch generation both produce the same stable
logical inventory; every current crash window remains covered; a recovered
work item cannot duplicate external submit or content identity.

### S10 — Shared supply facade, lifecycle, and configuration

**Objective:** replace the per-pair unpresented-card top-up loop with one
bounded supply service integrated into application startup/shutdown.

**Files:**

- `src/yki/core/prefetch/service.py`;
- `src/yki/core/prefetch/topup.py` (replace then delete/rename);
- `src/yki/core/prefetch/__init__.py`;
- `src/yki/bot/app.py`;
- `src/yki/config.py` and `src/yki/defaults.py`;
- `.env.example`, `README.md`, `AGENTS.md`;
- Ansible environment/default/template files found by `rg`;
- app/config/shutdown and supply integration tests.

**Work:**

1. Rename the facade to `SharedSupplyService` and expose narrow methods for
   lifecycle, wake/reconcile, lemma HWM request, and form demand.
2. Replace long-lived task-per-pair top-up with one durable dispatcher and a
   bounded worker pool. Preserve active user DB scanning for selected
   topic/mode pairs.
3. Startup order is: initialize all schemas, reconcile recorded external jobs,
   recover durable work, forward/reconcile outboxes, then enable dispatch.
4. Shutdown stops new claims, preserves domain state on cancellation, and
   allows normal worker cleanup without orphaning tracked external jobs.
5. Remove `YKI_PREFETCH_BUFFER_SIZE` and introduce:

   - `YKI_INITIAL_ANCHOR_BOOTSTRAP_SIZE=6`;
   - `YKI_ANCHOR_PREFETCH_AHEAD=3`;
   - `YKI_SUPPLY_WORKER_COUNT` with a conservative bounded default.

   Keep Google batch minimum separate from worker/anchor settings.
6. Validate settings centrally and update logging to report finite targets and
   worker count, not an unpresented buffer.
7. Update test factories in `tests/conftest.py` and prefetch support modules to
   build the new facade and fresh schemas.
8. Do not connect the learner session to the new scheduler yet; this session
   establishes a fully tested supply boundary for S11.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_config_settings.py \
  tests/unit/test_bot_app.py \
  tests/unit/test_shutdown_behavior.py \
  tests/unit/test_prefetch_active_topic_sync.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_prefetch_active_pair_integration.py \
  tests/integration/test_supply_coordinator_integration.py \
  tests/integration/test_prefetch_batch_parallel_driver_integration.py \
  tests/integration/test_prefetch_batch_locally_live_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check src/yki/config.py src/yki/defaults.py \
  src/yki/core/prefetch src/yki/bot/app.py
```

**Exit criteria:** startup/recovery/dispatch/shutdown is finite and bounded;
there is no global unpresented-card count and no producer task spawned merely
because F advanced.

### S11 — User transactions and session orchestration cutover

**Objective:** make `SessionOrchestrator` consume the pure scheduler and apply
the repository's idempotent presentation/answer transitions.

**Files:**

- `src/yki/core/session.py`;
- `src/yki/core/srs.py` only if an adapter is needed, not to change SM-2;
- `src/yki/core/models.py` and `learning_state.py`;
- `tests/integration/test_session_orchestrator_integration.py`;
- session fixtures in `tests/conftest.py`.

**Work:**

1. Replace `activate_next_unpresented_card()` and the separate new-unit path
   with `activate_next_scheduled_unit()`.
2. Restore a pinned decision/retry before invoking the scheduler. Hydrate shared
   inventory by stable item IDs, never by increasing shared-card ID.
   If no decision is pinned, recover a confirmed-but-unanswered blocking anchor
   (then the oldest unanswered form) before normal review/novel mixing; this
   recovery does not advance the novel phase again.
3. Reserve the decision and persist item ID, active card version, lane, reason,
   five-phase state, and `presentation_confirmed=false` before returning the
   unit to Telegram.
4. Expose a separate `confirm_current_presentation()` transaction for the bot
   layer to call only after all presentation messages succeed.
5. On confirmation, create/update lemma and form state, clear matching pending
   target, apply novel phase/debt once, and append any next supply demand.
6. Apply answer outcomes:

   - ordinary lesson incorrect: one SM-2 quality 1 per presentation cycle and
     keep the same unit for immediate retry;
   - correct retry: quality 4 once and complete;
   - review-only incorrect: one lapse and retain the item;
   - mixed-review incorrect: one lapse, preserve current contracted index
     semantics;
   - all correct paths: quality 4 once, advance the appropriate index/counter;
   - anchor rank advances only after successful anchor completion.

7. Keep the current SM-2 formula and current due-backlog mix unless a contract
   test proves an approved exception.
8. Reconcile a missing/quarantined active card by retaining user state,
   demanding repair/supply, and choosing only an allowed fallback.
9. Replace old active-session JSON outright; old payload compatibility is not
   required because user databases are wiped.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_learning_scheduler.py \
  tests/unit/test_srs_sm2.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_session_orchestrator_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/ruff check src/yki/core/session.py src/yki/core/learning_scheduler.py \
  tests/integration/test_session_orchestrator_integration.py
```

Required scenarios: first anchor, three anchors then form, reviews interrupting
without phase movement, unavailable preferred lane fallback, no-ready waiter
result, wrong/retry/correct idempotency, restart before/after confirmation,
stop after confirmed presentation followed by a new session selecting the same
unanswered item, anchor completion/HWM event, suppression of that introduced
anchor from `NEW_LEMMA`, same-surface different-slot progress, and content
version repair without SRS loss.

**Exit criteria:** session decisions and progress no longer read or mutate
`is_presented`, a shared-ID cursor, or all-form lemma completion.

### S12 — Telegram, review, stats, reset, and waiter cutover

**Objective:** move all learner-facing handlers to the unified session API and
make delivery confirmation crash-safe.

**Files:**

- `src/yki/bot/conversation.py`;
- `src/yki/bot/handlers.py`;
- `src/yki/bot/app.py` if bot-data keys change;
- `src/yki/core/message_formatter.py` only for new status text;
- bot/session integration tests.

**Work:**

1. Replace lesson branching between review/new activation with one call to
   `activate_next_scheduled_unit()`.
2. In `_show_unit_in_chat()`, send the complete decision presentation first:
   INPUT, NOTICING, and RETRIEVAL for a new item, or every configured review
   message. Confirm presentation only after its final send succeeds; review
   confirmation never advances the novel phase.
3. If any send fails, leave the reserved decision unconfirmed. Restart replays
   the full unit; successful replay confirms exactly once.
4. Route ordinary incorrect answers through the outcome transaction. The
   current branch that only re-renders feedback is insufficient.
5. Remove correct-answer `request_pair_top_up()`. Scheduler/outbox desired state
   is now the only learner-triggered supply signal.
6. Adapt the waiter to the new no-ready result. Polling/wake checks must not
   allocate decisions, move phase, increase debt, or mutate progress.
7. Query reviews from `user_form_state`; use `first_presented_at` for day/week/
   month/all windows and snapshot the queue at review/session start.
8. Update stats to distinguish lemmas started, forms introduced, forms
   acquired, due today, and existing session totals.
9. Update reset confirmation text and order. Resolve the opaque requester key,
   withdraw its central demand sources first, then delete user state/TTS cache;
   retain shared inventory and other users. This is not cross-DB atomic, so a
   service-side source-lease reconciliation must clean up the crash window
   after user deletion without expiring demand from an offline but still
   persisted learner.
10. Preserve all five learner phases, TTS controls, stop/cancel behavior,
    allowlist behavior, and command aliases unless explicitly changed by the
    contract.

**Fault-injection coverage:**

- fail Telegram send 1, 2, and 3 independently: no confirmed exposure;
- restart with the same reservation and replay the unit;
- successful final send confirms once;
- crash after send/confirm replays at least once but does not double counters;
- stopping after confirmed presentation retains an unanswered due form;
- repeated waiter polls are state-neutral.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/integration/test_bot_conversation_integration.py \
  tests/integration/test_bot_commands_integration.py \
  tests/integration/test_session_orchestrator_integration.py \
  -x -v -n 16 --dist=load
.venv/bin/python -m pytest \
  tests/unit/test_bot_app.py \
  tests/unit/test_telegram_chunking.py \
  tests/unit/test_tts_service.py -x -v
.venv/bin/ruff check src/yki/bot src/yki/core/session.py
```

**Exit criteria:** learner-visible behavior uses the unified scheduler; partial
delivery cannot create phantom progress; the old top-up signal and cursor path
are absent from Telegram code.

### S13 — Repair, observability, admin, and legacy removal

**Objective:** close operational edge cases, expose decision evidence, and
remove every obsolete queue implementation after the cutover is wired.

**Files:**

- `src/yki/core/prefetch/deleted_cards.py`;
- `src/yki/core/prefetch/observability.py`;
- `src/yki/core/prefetch_observability.py`;
- `src/yki/__main__.py`;
- `src/yki/llm/trace_sink.py` only if new linkage fields require it;
- `scripts/audit_live_traces.py` if its accepted linkage changes;
- root contracts, `README.md`, and `AGENTS.md` debug SQL;
- deleted-card, observability, CLI, and architecture-guard tests.

**Work:**

1. Change delete/repair from destructive shared-card semantics to logical-item
   quarantine and version replacement. Validate replacement content before the
   active-version swap.
2. A normal repair keeps the old active card available until swap. Emergency
   anchor quarantine must either recompute/lower F transactionally or put the
   pair in an explicit degraded state; F may never remain falsely ready.
3. Preserve user SRS and stable item ID through repair. Hydration skips a
   quarantined item and resumes automatically after repair.
   Content repair must not change the published target-form surface.
4. Update admin dump/delete commands to show pair, lemma rank, stable form/slot,
   stage/rank, evidence status/confidence/signatures, logical item, active
   version, quarantine, H, F, and demand/work state.
5. Add scheduler telemetry: decision/lane/reason, candidate/tie-break summary,
   backlog/overdue age, phase/debt, pending age, stage/rank, availability and
   fallback.
6. Add supply telemetry: demand reason/age, pair/rank/item IDs, H/F/target/gap,
   lane/fairness position, evidence status, work/content version, and
   demand-to-ready latency.
7. Retain raw payload separation and trace linkage. Update observability
   contracts and audit expectations if stage keys/custom IDs change.
8. Delete obsolete production APIs and modules after all callers are gone:

   - `get_next_card_after`, `get_next_unpresented_card`,
     `count_unpresented_cards`, `mark_card_presented`;
   - topic card cursor getters/setters;
   - `get_next_rank`/`set_next_rank` generation progress;
   - generated/used surface-form selectors;
   - `next_required_form_focus` and old producer target selection;
   - unpresented buffer coordinator/top-up semantics;
   - `SharedPoolRepo` if fully replaced by `SharedInventoryRepo`;
   - `PrefetchBufferService` alias after all wiring/tests use
     `SharedSupplyService`.

9. Remove old schema/column/setting names from executable code, fixtures,
   config, Ansible, README, AGENTS debug commands, and current contracts.
   Historical plans may retain them.
10. Add architecture guards that fail if new code reintroduces global
    presentation, shared-ID ordering, form-surface identity, or target-from-F.

**Verification:**

```bash
.venv/bin/python -m pytest \
  tests/unit/test_prefetch_architecture_guards.py \
  tests/unit/test_dead_code_guards.py \
  tests/unit/test_prefetch_observability.py \
  tests/unit/test_main_logging.py \
  tests/unit/test_documentation_consistency.py -x -v
.venv/bin/python -m pytest \
  tests/integration/test_prefetch_deleted_card_integration.py \
  tests/integration/test_prefetch_observability_guard.py \
  tests/integration/test_prefetch_quality_events.py \
  tests/integration/test_llm_trace_capture.py \
  -x -v -n 16 --dist=load
rg -n \
  'is_presented|topic_card_pointer|get_next_card_after|count_unpresented_cards|mark_card_presented|topic_generation_progress|next_required_form_focus|PREFETCH_BUFFER_SIZE|prefetch_buffer_size' \
  src tests content .env.example README.md AGENTS.md \
  LEARNER_FLOW_CONTRACT.md STORAGE_CONTRACT.md PREFETCH_CONTRACT.md
```

The final `rg` must be empty except for intentionally named negative guard-test
fixtures. Each exception must be listed in the tracker with its purpose.

**Exit criteria:** repair is identity-preserving and frontier-correct;
operators can explain scheduler/supply choices; no executable legacy queue path
or compatibility schema remains.

### S14 — Full offline gate and documentation closure

**Objective:** prove the entire fresh architecture is internally consistent
before any paid/external acceptance or destructive rollout.

**Work:**

1. Run schema creation and `PRAGMA integrity_check` / `foreign_key_check` for
   fresh user, shared, and service databases.
2. Run the complete unit and integration suites using the repository-mandated
   commands.
3. Run lint, format check, documentation consistency, timeout inventory, and
   contract/test-coverage audit.
4. Update `README.md`, `AGENTS.md`, every affected root contract, `.env.example`,
   Ansible configuration, debug SQL, and test counts/budgets only from actual
   final code.
5. Confirm current review/TTS/allowlist/session behavior still has direct tests.
6. Review the tracker for deviations, unresolved TODOs, skipped tests, temporary
   adapters, and renamed nodeids. None may be hidden in notes.
7. Close every row in `03-cutover-ledger.md`: the expected-failure table must
   contain zero open nodeids before the full gate can pass.
8. Prepare but do not execute the production wipe checklist and exact resolved
   paths.

**Canonical offline gate:**

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
make lint
make format-check
```

If failures are fixed, rerun the smallest failing nodeid first with `-x -v`,
then rerun its containing suite, and finally rerun the complete gate. Record
the final clean commands and results in the tracker.

**Exit criteria:** all offline tests, lint, and format checks pass; contracts
describe the code that exists; no temporary compatibility or unfinished
cutover path remains; the rollout checklist resolves explicit safe targets.

### S15 — Approved live acceptance and production cutover

**Objective:** validate real provider behavior, then perform the coordinated
clean production bootstrap without losing durable knowledge of external jobs.

This session requires explicit operator approval for the exact live scope and
again for the destructive production wipe targets. It is not authorized merely
by completing S14.

**Live work:**

1. Update/add a Korp live canary for a lemma such as `kauppa` grouped by
   `word`. Assert positive total, non-negative per-million values, a known plain
   form, and internal consistency; never pin exact corpus counts.
2. Add focused supply live coverage for:

   - provider-neutral eligible form demand generating one logical item;
   - provider-neutral anchor generation advancing a contiguous frontier;
   - provider-neutral restart after local card save, proving reuse of saved
     inventory without another text-generation call;
   - a separate Google-only crash/restart after recorded Vertex submission,
     proving collection without duplicate submit;
   - Korp outage/prior fallback only if it can be tested without corrupting
     provider acceptance semantics.

3. Update provider-neutral nodeid files and `LIVE_TEST_CONTRACT.md` with the
   observed call/token/duration budget.
4. Use only the canonical `make live` runner, one explicit scope, and all
   artifact/cleanup rules from current `AGENTS.md`. Do not improvise a parallel
   runner.

Illustrative provider-neutral Codex target after the final nodeids exist:

```bash
make live \
  LIVE_PROVIDER=codex \
  LIVE_NODEIDS="tests/live/test_prefetch_pipeline_live.py::test_live_supply_demand_generates_inventory_and_advances_frontier tests/live/test_prefetch_pipeline_live.py::test_live_supply_sequential_restart_reuses_saved_inventory" \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1 \
  LIVE_EXPECTED_MODEL=gpt-5.6-sol \
  LIVE_EXPECTED_TRANSPORT=online \
  LIVE_EXPECTED_REASONING_EFFORT=xhigh
```

The Vertex invariant requires a distinct explicitly approved Google scope, for
example after its real nodeid exists:

```bash
make live \
  LIVE_PROVIDER=google \
  LIVE_NODEIDS="tests/live/test_prefetch_pipeline_live.py::test_live_supply_vertex_restart_collects_recorded_job_without_resubmit" \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1
```

The implementation agent must replace all illustrative nodeids with actual
collected nodeids, prepare provider-specific credentials through the current
runbook, and obtain separate approval before each scope. A Codex result must
never be cited as proof of Vertex submit/resume behavior.

**Production cutover sequence:**

1. Resolve and record the exact deployed values for user DB directory, shared
   DB, service DB, trace DB/directory, and provider project/bucket.
2. Stop the bot and verify that no live-test controller or second bot process
   is active.
3. Before deleting `service.sqlite`, list every non-terminal Vertex Batch job
   using the current runbook. Let required work settle or cancel the exact
   approved jobs. Deleting the service registry first would orphan external
   work.
4. Archive databases/traces if the operator wants diagnostic history. The LLM
   trace database/tree may be retained when its schema is unchanged; it is not
   a dependency of fresh learner/supply state.
5. Reconfirm the exact user/shared/service targets. Remove only those files and
   their exact `-wal`/`-shm` companions; use no broad directory target, home
   path, unresolved variable, or recursive glob.
6. Deploy the single completed revision and start once. Fresh bootstrap creates
   only user v4, shared v7, and service v8.
7. Verify schema versions, `PRAGMA integrity_check`,
   `PRAGMA foreign_key_check`, one bot process, and zero unexpected active
   Vertex jobs.
8. Re-select mode/topics for a test user. Confirm finite six-anchor bootstrap,
   producer stop at target, one learner decision, presentation progress, and
   additional-form demand.
9. Observe H, F, target, dispatcher lanes, outbox lag, demand-to-ready latency,
   and errors through one bounded smoke window.
10. Freeze this tracker as the implementation record and link the deployed
    commit.

**Rollback boundary:** data rollback is intentionally unavailable because the
old databases were wiped. Code rollback requires another wipe or a schema-
compatible forward fix. The operator must understand this before step 5.

**Exit criteria:** approved live scope is green with interpretable artifacts;
no duplicate or orphaned external jobs remain; production starts from only the
canonical schemas; finite supply and learner scheduling smoke checks pass.

## 8. Cross-session invariants

Every implementation session must preserve or move toward these invariants:

1. Shared inventory is reusable and has no per-user presented flag.
2. Shared row ID is identity only, never curriculum order.
3. A stable grammatical slot can share spelling with another slot.
4. SRS identity survives card-content repair and version changes.
   Published target-form surfaces do not mutate through that repair path.
5. A pair rank publishes only with one usable immutable anchor.
6. F is contiguous ready anchor coverage; H is validated user demand; H never
   derives from F.
7. Anchor target is finite: `max(6, H + 3)` under the initial policy.
8. A slow user cannot block shared advancement; a fast user cannot change
   another user's disclosure/SRS.
9. Non-anchor content is lazy and driven by aggregate eligible demand.
10. Stage is curated; frequency only ranks within stage.
11. Derived frequency identity includes the complete projection signature.
12. Unavailable evidence, observed zero, analytic unsupported, and ambiguous
    surface are distinct.
13. Scheduler decisions and tie breaks are deterministic and explainable.
14. Presentation confirmation occurs only after full send and is replay-safe.
15. One outcome transition cannot be applied twice; wrong then correct remains
    valid.
16. No foreground Telegram path performs Korp, LLM, GCS, or Vertex generation.
17. Cross-database effects are outbox/reconciliation based and idempotent.
18. No SQLite transaction is open across a network await.
19. Submitted external jobs remain durably discoverable through crash/restart.
20. Fresh schemas reject every non-current version with explicit wipe guidance.

## 9. Required end-to-end acceptance scenarios

The final suite must directly prove at least these flows:

| Scenario | Expected result |
|----------|-----------------|
| Two users at ranks 3 and 20 | H follows 20, supply is bounded near 23, both retain independent next rank. |
| One lemma has many forms | Its anchor publishes rank; remaining forms do not block the next lemma. |
| Three new anchors then known form | Exact 3:1 novel pattern, subject to due-review interruptions. |
| Rare form becomes eligible | It is served within readiness-based deferral bound and cannot starve forever. |
| Eligible form content missing | Demand is idempotent, fallback is explainable, waiter polls are state-neutral. |
| Same spelling in two slots | Both stable forms/items exist and can accumulate separate learner state. |
| Korp corpus unavailable | Prior-only ordering publishes; status is unavailable, never observed zero. |
| Evidence refresh | New evidence is stored but published anchor/order and stable IDs do not change. |
| Anchor completes out of order | F stops at the first hole and advances only when the hole is ready. |
| Crash after Vertex submit | Recovery collects the recorded job and does not resubmit. |
| Crash after card save | Recovery terminalizes existing content without another provider call. |
| Telegram third send fails | No presentation state; restart repeats the pinned unit. |
| Crash after confirmation | Re-display may occur, but presentation/phase counters remain exactly once. |
| Wrong, duplicate wrong, correct | One lapse/failure and one success; the unit completes once. |
| Content quarantine/repair | Same learning-item SRS survives and active version swaps atomically. |
| Reset one user | That user state/demand sources disappear; shared inventory and other users remain. |

## 10. Deliberately deferred work

Do not expand the first implementation with:

- FSRS or a learned scheduler;
- multiple active examples per form;
- cross-topic/mode mastery transfer;
- MSD-based Korp slot disambiguation beyond storing a future method/version
  boundary;
- frequency-driven stage changes;
- per-user service queues;
- data backfill or compatibility readers;
- unsolicited lessons/notifications;
- live A/B optimization of policy constants.

Those are follow-up designs after telemetry demonstrates where the deterministic
v1 policy is weak.

## 11. Definition of done

This plan is complete when S00-S15 are completed, the final offline and approved
live gates are green, production contains only the canonical fresh schemas, and
the following legacy concepts are absent from executable behavior:

~~~text
shared_cards.is_presented
topic_card_pointer
shared-card-ID curriculum order
all-forms-before-next-lemma advancement
surface-only form identity
unpresented-card buffer sizing
correct-answer global top-up
textual lemma/surface durable work identity
~~~

The deployed result must make the central product question auditable at every
step: why this learner received a review, a new lemma, or this next form now.
