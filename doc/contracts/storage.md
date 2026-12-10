# Storage Contract

This document defines the durable storage boundary for the YKI bot. It is a
contract because multiple runtime layers depend on the same data-ownership,
schema-bootstrap, compatibility, concurrency, and recovery semantics.

If the points below hold and the listed test families are green, storage
behavior is considered stable enough for normal runtime work. Schema details
should not be reopened from `AGENTS.md`; update this document and the schema
tests when the durable boundary changes.

---

## Key Concepts

**Separate ownership domains**: each Telegram user has a private SQLite DB for
settings, local learning/SRS progress, and active-session recovery. Stable
lexical identity, frozen pair curricula, logical learning items, replaceable
card content, and corpus evidence live in `shared_pool.sqlite`. Operational
supply state lives in `service.sqlite`. Raw LLM traces live in
`llm_trace.sqlite` plus date-partitioned JSON files, as defined by
[observability contract](observability.md).

**No card-content duplication in user DBs**: user databases store local progress
and stable learning-item references only. Active card content is loaded from
`shared_pool.sqlite`; shared row order and content-version IDs are never learner
progress.

**Explicit schema boundaries**: current schemas are bootstrapped canonically.
All four database domains are fresh-only target schemas. Incompatible persisted
databases fail fast instead of being silently guessed or partially mutated.

---

## 1. Database Ownership

- `S1`: Per-user DB files are stored under `YKI_DB_DIR` or `YKI_LOCAL_DB_DIR`
  as `{user_id}.sqlite`. A user DB contains only user-specific state:
  `settings`, `sessions`, `user_clock`, `user_pair_state`, `user_lemma_state`,
  `user_form_state`, `active_session_state`, `scheduler_outbox`,
  `generation_trigger_events`, and `schema_version`. It contains no shared
  content body or curriculum cursor.

- `S2`: `shared_pool.sqlite` owns shared inventory only: `lexemes`,
  `lexeme_forms`, `lexeme_slot_assessments`, `learning_pairs`, `pair_lemmas`,
  `pair_form_items`,
  `learning_items`, `card_versions`, `pair_supply_state`,
  `active_learning_pairs`, `pair_expansion_leases`,
  `korp_lexeme_snapshots`, `korp_surface_observations`, and
  `lemma_form_priorities`. It stores no learner presentation, SRS, cursor, or
  all-forms queue state.

- `S3`: `service.sqlite` owns operational state only: aggregate form-supply
  demands and opaque requester sources, dispatcher fairness state, stable-ID
  supply runs/prerequisite/card work, batch jobs, stage checkpoints, flow
  events, and isolated provider-attempt audit rows in
  `llm_provider_thread_attempts`.
  It stores neither authoritative learner curriculum state nor raw LLM
  request/response payloads.

- `S4`: `llm_trace.sqlite` owns the append-only `llm_trace_entries` raw trace
  index and points to JSON files under `YKI_LLM_TRACE_DIR` (default
  `data/llm_traces/`). Trace linkage and raw-payload placement are governed by
  [observability contract](observability.md).

## 2. Schema Bootstrap and Compatibility Guarantees

- `S5`: Per-user DB bootstrap creates canonical `schema_version = 6` from an
  empty database. Version 6 is the only supported runtime schema. Populated
  unversioned DBs and every other version fail fast with wipe-required guidance
  and are not altered. The v6 schema contains no legacy card-progress or
  topic-cursor table or view.

- `S6`: Shared-inventory bootstrap creates only canonical
  `schema_version = 11`. Populated unversioned DBs and every other version fail
  with wipe-required guidance and are not altered or backfilled. The v11 SQL
  contains no legacy lemma pool, form plan, Korp cache, card queue, or
  generation-progress tables or compatibility views. New shared schema changes
  belong in `src/yki/db/shared_inventory_migrations.py`,
  not ad hoc repository startup mutations.

- `S7`: Service DB schema is managed by `src/yki/db/service_migrations.py`
  (`schema_version = 10`). Version 10 is the only supported runtime schema and
  is a single canonical bootstrap with no upgrade SQL. Every earlier or future
  version and every populated unversioned database fails fast with wipe-required
  guidance.
  Fresh bootstrap is atomic under `BEGIN IMMEDIATE`, so concurrent first-start
  processes cannot observe a half-created unversioned schema.

- `S8`: LLM trace DB schema is managed by
  `src/yki/db/llm_trace_migrations.py` (`schema_version = 2`). Version 2 is the
  only supported runtime schema: populated unversioned databases and every
  other version fail with wipe-required guidance. Fresh bootstrap is atomic
  under `BEGIN IMMEDIATE`, and trace records remain append-only.

- `S9`: All SQLite connections use WAL mode and a busy timeout. Readers must
  tolerate concurrent writers without observing half-applied logical updates.
  Fresh-open connections install the busy handler before WAL negotiation and
  use bounded retries for transient WAL lock contention, so concurrent first
  bootstrap converges.

## 3. Per-User State

- `S10`: `settings.mode` is absent on a fresh/reset DB until the learner chooses
  a mode explicitly. `/topics`, `/lesson`, and review entrypoints redirect to
  `/mode` instead of assuming a default.

- `S11`: `settings.topics` stores the learner's selected topic ids as a JSON
  array. Mode changes persist the new mode and its compatible topic list in one
  transaction. `settings.tts_speed` is one of `slow`, `normal`, or `fast`.
  `settings.grammar_note_level` is one of `off`, `standard`, or `advanced` and
  is seeded to `standard` in a fresh/reset database; repository reads fail safe
  to `standard` if persisted text is missing or invalid.
  `settings.telegram_access_allowed`, `settings.generation_quota_enabled`, and
  `settings.telegram_username` atomically store the latest Telegram access
  decision, trusted/restricted generation class, and normalized observed handle.
  An empty handle is an explicit no-username observation, while an absent key
  means no update has established one. Missing access fails closed as denied;
  missing quota class fails closed as restricted. Startup may establish a
  trusted numeric class without a prior handle observation only when no
  unresolved untrusted-handle selector could win. Denied state always retains
  the restrictive quota flag, so the impossible denied/trusted combination is
  rejected at the repository boundary.

- `S12`: `user_form_state.learning_item_id` is learner SRS identity. A row is
  created only after full presentation confirmation; absence means never
  confirmed. Audit snapshots include pair/topic/mode/lemma/slot and immutable
  catalog/ranking identifiers, while replaceable card-version ID is only the
  most recently presented content. An unanswered row has null quality, zero
  repetitions, and `next_review_at` equal to presentation time.

- `S12a`: Introduced, unanswered, acquired, stable, consolidated, and due are
  derived from form presentation/quality/repetition/interval fields; storage has
  no terminal mastered flag. Review windows use offset-aware
  `first_presented_at` and the process-local calendar day, bounded above by
  today so future presentations are excluded. Due selection uses the full
  `next_review_at` timestamp.

- `S13`: `user_clock`, `user_pair_state`, and `user_lemma_state` keep separate
  completed-activity, pair novel-presentation/phase, and form-eligibility clocks.
  Confirming a novel presentation advances only the pair novel clock/phase;
  successful completion advances activity; review presentation and waiter reads
  do not advance novel progress. One lemma retains at most one pending form and
  uses optimistic `state_version` updates with at most one stage unlock per
  refresh.

- `S14`: `active_session_state` reserves one monotonic decision before external
  delivery and pins its stable item/content IDs, reason, kind, phase payload,
  presentation confirmation, and separate failure/success application IDs.
  `BEGIN IMMEDIATE` transitions make reservation, presentation replay, first
  incorrect, and eventual correct independently idempotent. Anchor rank advances
  only in the successful completion transaction. Exact active or superseded
  content versions may hydrate a pinned decision; quarantined/missing versions
  do not get silently rebound, and dropping a structurally invalid decision does
  not delete lemma/form SRS progress.

- `S15`: `scheduler_outbox` records deterministic, replayable central-effect
  events in the same transaction as the owning user transition. Delivery is
  at-least-once and is never a cross-database SQLite transaction. The forwarder
  writes central state before marking the user event delivered, so replay
  converges after a crash on either side of that boundary. Full reconciliation
  scans every managed on-disk user DB, not only open or recently active users,
  and repeats periodically after startup rather than depending on wake delivery.
  It derives active pairs and renewable pending-form sources only from the
  user's current persisted mode and selected topics; retained progress for a
  deselected pair does not keep background supply active. For a user whose
  persisted classification enables the generation quota, a selected pair does
  not contribute active supply until that pair has admitted trigger evidence,
  and a pending form is renewable only after matching admitted trigger evidence
  under `S15a`. Before a generation-creating outbox event crosses the database
  boundary, its current durable access/classification is checked again. Denied
  or unclassified generation intent is discarded; restricted intent is
  forwarded only for matching admitted stable evidence or validated owned-item
  repair. Thus generation intent written before a trusted-to-restricted change
  cannot bypass admission. Reconciliation immediately withdraws that
  requester's now-unadmitted ordinary scheduler sources instead of leaving them
  active for normal lease grace; item-scoped repair sources retain their
  bounded grace. This prevents a stale source from piggybacking on the same pair
  being active for another learner. Cleanup/cancellation events remain
  forwardable.
  A denied managed user contributes no active pair or renewable demand, and full
  reconciliation immediately withdraws all of its opaque requester sources.
  `DBManager` retains exact per-user DB/WAL/SHM deletion; later reset forwarding
  atomically deactivates all of that user's opaque requester sources before file
  deletion, without waiting for their ordinary absence lease and without
  mutating shared learning inventory. The supply facade serializes withdrawal
  plus file deletion against full managed-user reconciliation, preventing a
  scan that began before reset from restoring the withdrawn sources. Crash
  recovery still converges through the same managed-user scan.

- `S15a`: `generation_trigger_events` is private per-user evidence for
  quota-controlled requests caused by an unavailable novel anchor or disclosed
  form. One row is unique per session and stable demand, records its UTC trigger
  timestamp plus pair/topic/mode and rank/item identity, and is inserted in the
  same transaction that admits the corresponding outbox event. A new row's
  topic/mode must match a referenced still-open durable session, and the
  repository requires a matching local `user_pair_state` identity in the same
  admission transaction.
  Admission counts all retained rows strictly inside
  the preceding 24 hours across topics and modes. A replay of the same
  session/demand is idempotent and may requeue its exact outbox after the session
  closes because it creates no new evidence or quota spend. Its generation
  outbox delivery key is scoped to that admitting session, so historical
  evidence for the same pair/rank or pair/item cannot authorize new intent from
  a different session or a captured pre-classification orchestrator. Blocked
  attempts are not stored because they do not push supply. Restricted foreground repair
  admission bypasses this quota only in the canonical
  `form-demand:*:repair` shape and only when the same transaction verifies the
  calling session is open and finds the item in local form state or the saved
  active decision. Later forwarding/replay revalidates ownership but may occur
  after the session closes; an event whose item is no longer owned is discarded
  instead of entering an unbounded failed-outbox retry. A canonical repair event
  queued while trusted and forwarded after a class change follows the same
  owned-item rule. Repair remains durable and carries an item-scoped source;
  that source may dispatch without making its pair active for proactive lanes.
  A blocked admission computes its retry boundary from the event whose expiry
  makes the active count lower than the current limit, rather than always using
  the oldest row; lowering the configured limit therefore cannot produce an
  early promise. `/reset` clears the evidence together with the rest of the
  learner state.

## 4. Shared Inventory

- `S16`: Corpus evidence is typed history. `korp_lexeme_snapshots` identifies a
  lexeme/POS/corpus query, method and query fingerprint, corpus metadata,
  observed/unavailable/error status, lemma total, per-million value, fetch time,
  and compact error code. `korp_surface_observations` stores the complete grouped
  surface result for an observed snapshot. `lemma_form_priorities` is immutable
  derivation history keyed by form, projection signature, corpus-profile and
  ranking-policy versions, and evidence fingerprint.

- `S17`: `lexemes` is stable lexical identity and is unique by normalized
  language/lemma, POS, sense key, and paradigm key. The resolved pedagogical
  lemma type is explicit immutable metadata after durable pair reservation, not
  part of the lexical identity key. The definitive lexical register selected by
  sense/type resolution is explicit metadata and becomes immutable at the same
  reservation boundary; the earlier topic-seed register remains only a proposal.
  Number behavior and full-paradigm consonant-gradation
  status/evidence are also explicit. The catalog signs whether the lemma type
  requires a full-paradigm assessment or is structurally `not_applicable`, and
  storage is reached only after that agreement is validated; retryable
  generation errors never enter this shared linguistic inventory.
  `learning_pairs` is unique by topic/mode. `pair_lemmas` reserves exactly one
  one-based rank and one lexeme per pair and checkpoints the exact strict
  `LemmaTypeOutput` used for that reservation, including required
  `sense_gloss_ru`, definitive `lexical_register`, and `register_evidence`.
  The canonical schema and repository boundary permit no empty `{}` checkpoint;
  every non-empty object is parsed as the complete strict output before the
  reservation transaction can commit.
  Supply-target hydration obtains the required sense gloss from this checkpoint
  and the canonical lexical register from `lexemes`. The production preparation
  path rejects a missing/malformed or identity/register-disagreeing checkpoint,
  as well as final `unknown` or `regional` registers and
  `general_spoken`/`informal` in a `yki` pair, before stable lexical writes. Once
  a lexeme is referenced by a durable pair reservation, later same-identity
  metadata, number-behavior evidence, or any complete type-resolution field
  converges on the first stored value and the exact checkpoint held by the
  lowest immutable pair-lemma row ID, without issuing a protected update. Retry
  timestamps never redefine that winner. Incompatible stable lexical metadata
  fails before rank reservation. The repository repeats strict parsing,
  checkpoint/lexeme identity comparison, and first-checkpoint substitution under
  the rank reservation's `BEGIN IMMEDIATE`, closing the cross-process gap after
  lexical UPSERT. Direct database mutation remains trigger-rejected.

- `S18`: `lexeme_forms` uses
  `(lexeme_id, slot_id, variant_key, language_register)` as stable identity and
  stores the realized surface, normalized surface, morphology, synthetic or
  analytic shape, ordered components, variant evidence, minimum CEFR, and
  catalog content signature.
  `lexeme_slot_assessments` stores one signed terminal linguistic applicability
  result (`applicable`, `not_applicable`, `defective`, or `rare_but_valid`) per
  requested slot; retryable `generation_error` remains attempt evidence only.
  Surface text alone is
  never identity: two distinct slots may have the same normalized Finnish
  surface.
  A form or slot-assessment UPSERT may correct its realized fields/evidence only
  before any published pair references the lexeme/form. After publication, the
  stored form and assessment are canonical convergence winners for later LLM
  results, so repository UPSERT returns/accepts those rows without issuing an
  update; database triggers still reject direct or unexpected later mutation.

- `S19`: `pair_form_items` freezes one signed cumulative mode projection at
  pair-lemma publication, including stage/rank, priority, evidence status and
  confidence, anchor flag, projection signature, ranking-policy version, and
  evidence fingerprint. Priority-cache identity is
  `(lexeme_form_id, projection_signature, corpus_profile_version,
  ranking_policy_version, evidence_fingerprint)`.
  A new evidence snapshot may create another priority-cache row, but it never
  updates the published projection, stage ranks, evidence fingerprint, or anchor.

- `S20`: `learning_items` provides one stable logical SRS identity per frozen
  pair/form. `card_versions` stores replaceable content in
  candidate/active/superseded/quarantined states and enforces at most one active
  version per item. Each version stores bilingual target phrases and dialogue,
  separate required non-blank `grammar_note_standard` and
  `grammar_note_advanced` values, one established exercise type/prompt/answer,
  bounded hints, and both generation/validation PromptSpec fingerprints.
  Repository validation applies the strict flat learning-unit contract before
  write and after read. Inventory content is separate from per-user form
  progress.

- `S21`: Shared inventory has no presentation flag or global consumption order.
  Set-oriented hydration resolves requested item or pair IDs to their active
  ready content without N+1 queries. Shared numeric IDs are identity only.

- `S22`: Quarantine changes content availability without deleting its logical
  learning item. Quarantined content is absent from ready hydration and an
  anchor quarantine immediately makes the recomputed frontier truthful.

- `S23`: Replacement content is inserted under a new monotonically increasing
  `card_versions.content_version`; activation atomically supersedes the former
  active version while retaining `learning_items.id`. Published pair rank,
  lexeme, anchor, logical-item IDs, and realized form identities are immutable.

- `S24`: `SharedInventoryRepo` performs stable lexeme/form UPSERT, reserved-rank
  replacement, atomic pair publication, card activation, quarantine, HWM, and
  frontier transitions under `_op_lock` and SQLite transactions. An unpublished
  failed candidate records bounded failure/backoff evidence and may be replaced
  in its single reserved row after the retry limit; its rank and row ID remain
  stable, pair-local form/item drafts are removed, and reusable lexical evidence
  remains.

- `S25`: `pair_supply_state.requested_lemma_high_watermark` (H) uses `MAX` and
  never decreases. `ready_anchor_frontier` (F) is recomputed as the largest
  contiguous one-based sequence of published ranks with ready active anchor
  content; it stops at the first hole and may decrease after quarantine. Neither
  field represents presentation or learner success. The finite proactive anchor
  target is
  `max(INITIAL_ANCHOR_BOOTSTRAP_SIZE, H + ANCHOR_PREFETCH_AHEAD)` and never
  derives from F; the configured defaults are `6` and `3`.

- `S26`: `active_learning_pairs` and the fenced `pair_expansion_leases` row are
  shared supply coordination state only. User-count aggregation and desired
  demand arrive through the service/outbox boundary; they do not create learner
  curriculum state in shared storage. Replacing active counts suppresses future
  proactive dispatch for deactivated pairs without deleting their inventory or
  already-created service work.

## 5. Service DB Boundary

- `S27`: The removed per-user `prefetched_units` queue and textual
  `topic + mode + lemma + target surface` work identity are not part of V10.
  Stable numeric shared-inventory IDs identify supply work; demand source rows
  are aggregation/cancellation facts, never a lesson queue.

- `S28`: `prefetch_runs` stores stable `pair_id + lane` orchestration state.
  The resume point is determined from child work rows, not from
  `prefetch_runs.stage` alone.

- `S29`: `supply_prerequisite_work` is keyed by stable lexeme/form identity and
  content/projection/policy signatures. `supply_card_work` is keyed by stable
  pair/item identity and content-policy version and enforces one active row per
  `(pair_id, learning_item_id, content_policy_version)`. Their transitions,
  CAS, leases, terminal idempotency, and recovery semantics are governed by
  [shared supply contract](shared-supply.md).
  Candidate `card_versions` record `source_work_id` with a unique partial key
  per logical item/work, allowing a crash after content save to recover and
  activate exactly the same version.

- `S30`: `prefetch_batch_jobs` is the durable Vertex batch-job registry. It is
  the source for crash-window protection and duplicate-submit prevention.

- `S31`: `prefetch_stage_calls` stores structured recovery checkpoints,
  `trace_id` links, and the exact prompt task/version/fingerprint/schema hash
  that produced a reusable checkpoint. It must not store raw LLM payloads, and
  a checkpoint whose schema name or task/version/fingerprint/schema-hash tuple
  differs from the active PromptSpec must fail closed instead of being silently
  reused. Repository and schema validation require either no prompt identity for
  a non-prompt stage or the complete tuple with canonical lowercase SHA-256
  digests. Provider/transport fields are durable execution provenance: a
  succeeded structured checkpoint may replay under another active provider,
  but a non-succeeded row cannot issue new I/O after provider or requested-
  transport drift and must fail closed rather than relabel the same row.

- `S32`: `prefetch_flow_events` stores compact operational events. Stable-work
  transition and quality-event writes are part of the diagnosable work path;
  their persistence and low-level repository validation of event kinds remain
  strict rather than being downgraded to best-effort telemetry.

- `S32a`: `llm_provider_thread_attempts` is a durable lifecycle registry, not an
  append-only log. After successfully creating a Codex thread, the adapter
  attempts to insert a row with unique `(provider, provider_attempt_id)` and
  `(provider, thread_id)`, plus its semantic scope, task/role, prompt
  fingerprint, and model. Ordinary repository operation then updates that same
  `started` row with its terminal outcome, cleanup result, archival timestamp,
  and update timestamp. A failure to insert the initial row does not leave a
  partial registry entry; the adapter must still archive the already-created
  thread before returning failure, as required by `LC9a`. Production generation
  never resumes these threads: retries,
  generator calls, validators, and later calls in the same semantic scope each
  start a fresh thread. Shared-content rows require `user_id=0`; learner-feedback
  rows require a positive user ID. That learner's `/reset` deletes rows with
  durable successful archive evidence and, while Codex is active, retries
  unfinished archival. Under another active provider (or after an archive
  failure), unfinished Codex rows remain as observable retry handles; a later
  Codex-backed `/reset` can complete them without rediscovering a thread from
  runtime files. Version 10
  is a fresh-only schema; no older provider-thread state is migrated. The audit
  boundary accepts prompt fingerprints only as canonical lowercase 64-character
  SHA-256 hex digests in both repository validation and the target schema. The
  audit rows alone are not the rollout: when
  `YKI_CODEX_HOME_DIR` is configured, Codex's persisted runtime SQLite files
  must live in that durable writable directory.
  With optional Codex mounts enabled, deployment maps
  `/opt/yki-hack/data/codex` to `/var/lib/yki-codex`; controller data sync
  excludes the server-provisioned `auth.json` stored in that home.

## 6. Concurrency and Repair

- `S33`: `SharedInventoryRepo` serializes multi-statement shared-inventory
  operations with `_op_lock`; cross-process correctness additionally comes from
  constraints and `BEGIN IMMEDIATE`. Readers of logical datasets observe either
  the previous committed version or the fully committed replacement. Every
  connection enables foreign keys, WAL, and a busy timeout; first-open WAL and
  conflict-safe UPSERT paths converge under concurrent repository instances.

- `S34`: Content quarantine or version replacement never reuses or deletes the
  stable learning-item ID. Per-user progress remains referentially meaningful;
  hydration simply withholds inventory that currently has no active ready
  version.

- `S35`: SQLite is the durable source of truth after restart. Process-local
  caches may speed up decisions, but they must not change durable outcomes.

- `S36`: `form_supply_demands` contains one boolean aggregate desired state per
  pair/item. `form_supply_demand_sources` uses opaque requester, generation,
  and source keys; a non-identity repair type prefix authorizes only that
  aggregate item in the demand lane. Repeated polling renews urgency/timestamps
  and never increments an unbounded request counter; withdrawing one source
  cannot cancel another source's need.

- `S37`: Requester leases are renewable. Age or learner inactivity alone never
  expires a source: managed-user reconciliation must first mark the source
  absent, after which its lease may expire. Explicit reset/cancellation may
  withdraw that exact source immediately. Blocked/backoff status is operational
  supply state, not learner progress.

- `S38`: `supply_dispatch_state` owns one atomic global cycle/CAS sequence and
  `supply_pair_lane_state` owns persistent pair/lane fairness clocks. Neither
  table stores user progress. Provider custom IDs and request fingerprints are
  opaque derivations of durable numeric IDs, signed policy identities, and the
  attempt number, never raw lemma or surface text. The global lane sequence and
  the served pair/lane clock commit atomically; empty lanes still advance.

## 7. Test Coverage Status

This contract is not a per-point test matrix. Current direct test anchors are:

- per-user v6 fresh bootstrap and incompatible-version rejection:
  `tests/unit/test_db_migrations.py`;
- per-user isolation, settings/access classification, atomic
  decisions/presentations/outcomes, separated clocks, pending-form CAS, outbox,
  rolling generation-trigger admission, SRS, local-day review windows, stats,
  reset, integrity, and stable audit identity:
  `tests/integration/test_db_user_repo_integration.py`;
- shared-inventory v11 bootstrap, stable identities, atomic publication,
  version activation, H/F, quarantine, hydration, constraints, and integrity:
  `tests/unit/test_db_shared_inventory.py`;
- cross-instance stable UPSERT/reservation/activation and restart durability:
  `tests/integration/test_db_shared_inventory_integration.py` and
  `tests/integration/test_supply_frontier_concurrency.py`;
- projection-aware priority persistence, syncretic publication, prior-only
  publication, and immutable refresh behavior:
  `tests/integration/test_form_frequency_integration.py`;
- service schema and repo behavior:
  `tests/unit/test_service_migrations.py`,
  `tests/unit/test_service_repo_llm_provider_state.py`,
  `tests/unit/test_service_repo_recovery.py`,
  `tests/unit/test_service_repo_work_items.py`,
  `tests/unit/test_service_repo_stage_events.py`;
- stable content finalization, restart reuse, and cross-process lease/CAS:
  `tests/integration/test_supply_card_work_integration.py`,
  `tests/integration/test_supply_card_recovery_integration.py`,
  `tests/integration/test_prefetch_batch_finalizing_integration.py`, and
  `tests/integration/test_prefetch_lease_lifecycle_integration.py`;
- cross-database outbox replay, full managed-user reconciliation, active-pair
  derivation, and source withdrawal:
  `tests/integration/test_supply_outbox_integration.py`;
- trace DB storage:
  `tests/unit/test_llm_trace_migrations.py`,
  `tests/unit/test_llm_trace_repo.py`.

Known coverage gaps / indirect coverage:

- Some ownership statements (`S1`-`S4`) are architectural boundaries enforced by
  repository/module design and many integration tests, not a single direct
  assertion per table.
- WAL/busy-timeout behavior in `S9` is configured in migration/repository code;
  concurrent first bootstrap is sampled for user, shared-inventory, and service
  DBs rather than exhaustively model-checked across processes.
- `S35` is a recovery design rule. Direct proof lives in prefetch recovery tests
  linked from the [shared supply contract](shared-supply.md).

## 8. Stop Condition

Storage behavior is considered closed by contract if:

- the relevant migration and repository tests are green:
  `tests/unit/test_db_*`, `tests/unit/test_service_*`,
  `tests/unit/test_llm_trace_*`, `tests/integration/test_db_*`;
- prefetch work-item, batch, and recovery tests listed in
  [shared supply contract](shared-supply.md) remain green;
- observability/raw-trace placement tests listed in
  [observability contract](observability.md) remain green;
- a new review finding is treated as a valid reopen only if it violates one of
  `S1`-`S38` or the explicit contract points in the linked documents.
