# ADR-0004: Consolidated Fresh Schema and Production Cutover

Status: **Accepted / bootstraps and operator runbook implemented; production cutover not executed**  
Date: **2026-08-25**  
Amended: **2026-08-26** for the grammar-note schema epoch
Owners: SQLite bootstraps, deployment role, and operational runbook

## Context

The prompt-system changes require new PromptSpec/thread/attempt identity,
lexical evidence, variants, applicability, and prompt provenance. The operator has
explicitly chosen to wipe production databases rather than preserve existing
users, SRS, shared cards, service work, or trace rows. Maintaining upgrade and
downgrade paths would add cost and ambiguity without preserving required data.

## Decision

### One target bootstrap per database

Each database module contains exactly one canonical SQL definition for its
final target schema:

- per-user databases (v6);
- `service.sqlite` (v10);
- shared inventory (v11);
- LLM trace index (v2).

Obsolete incremental SQL and vCurrent-to-vNext branches are removed. The schema
version constant identifies the release target, not the number of migration
files. Startup behavior is:

1. an empty database receives the complete target schema and exact version in
   one transaction;
2. a database already at the exact target version is accepted idempotently;
3. any other version or unversioned non-empty schema fails with an explicit
   wipe-required error;
4. no row import, compatibility view, upgrade, or downgrade is attempted.

### Cutover boundary

The Phase 8 production cutover is deliberately destructive and must be bounded:

1. stop the bot and verify no live worker/controller is using the stores;
2. resolve configured paths without `$HOME`, `~`, broad roots, unresolved
   variables, or globs;
3. validate each exact target against the expected deployment data directory
   and expected filename/pattern;
4. if the active service DB contains the current Codex lifecycle registry,
   require durable archive evidence for every recorded thread before discarding
   its cleanup handles;
5. display/record the resolved per-user directory, service/shared/trace DB
   files, and raw trace directory;
6. move only those exact active-epoch targets and SQLite `-wal`/`-shm`
   companions into a separately validated root-only forensic directory;
7. leave credentials, Codex auth/runtime home, TTS cache, source checkout, and
   unrelated files untouched;
8. deploy/start once, verify schema versions/integrity and empty domain state,
   then accept traffic.

No production deletion occurs merely by running unit tests or the deployment
role in check mode. The wipe is an explicit cutover action, not an implicit
side effect of ordinary idempotent deploys.

### Thread and rollback semantics

Removing `service.sqlite` from the active epoch removes provider-attempt audit
rows and cleanup handles. The adapter unconditionally starts a fresh thread for
every attempt and never discovers or resumes residual SDK thread files,
regardless of PromptSpec identity. The writable Codex home and credential cache
are not databases and are not moved or deleted by this ADR.

Operational rollback means stop, repeat the same narrowly validated
active-epoch move, deploy the previous code release and its own consolidated
target bootstrap, and start empty. It is never an in-place database downgrade
and does not restore post-cutover learner progress.

## Consequences

- Existing learner progress, restricted-trigger events, shared cards, service
  work, and trace index rows are intentionally lost at cutover.
- Bootstrap and schema-integrity tests become simpler and authoritative.
- Deployment documentation must make the destructive boundary unmistakable.
- Raw trace files outside SQLite are handled only by an explicit trace-retention
  decision; they must not be accidentally re-indexed as current evidence.

## Rejected alternatives

- Additive migration of existing production stores.
- Best-effort import of user/SRS or shared inventory rows.
- Automatic deletion whenever a schema version differs.
- Recursive deletion of the whole deployment data or Codex home.
- In-place downgrade during rollback.

## Contract and verification map

- [storage contract](../../contracts/storage.md): fresh-only schema epoch and rejection semantics.
- [learner flow contract](../../contracts/learner-flow.md): no preservation promise across cutover.
- [shared supply contract](../../contracts/shared-supply.md): no old work/checkpoint recovery across the epoch.
- [observability contract](../../contracts/observability.md): trace epoch and empty-index expectations.
- [prompt-system rollout runbook](../../runbooks/prompt-system-rollout.md):
  exact stop/resolve/fresh-bootstrap/rollback procedure and change checklist.
- Required tests for every database: empty bootstrap, exact schema snapshot,
  version idempotence, foreign-key check, integrity check, expected indexes and
  triggers, rejection of old/unversioned schemas, and absence of incremental
  migration artifacts.
