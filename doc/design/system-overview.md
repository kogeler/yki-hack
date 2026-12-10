# System overview

YKI Hack is a Telegram application that separates learner state from shared
generated content. A learner selects a mode and themes, consumes ready shared
cards in curriculum order, and reviews personal cards through a per-user SRS.
For a trusted learner, topic selection activates a finite proactive anchor
bootstrap even before `/lesson` requests a card. A restricted learner's
selection remains inactive until an actual unavailable-card encounter passes
the rolling generation-quota admission. Later word-form supply remains lazy and
is generated only from durable item demand. Background workers execute all of
these supply paths; they never send an unsolicited lesson.

## Main components

| Component | Responsibility | Durable state |
|---|---|---|
| Telegram layer (`src/yki/bot/`) | Access control, commands, callbacks, message rendering, and application lifecycle | None of its own |
| Session core (`src/yki/core/session.py`) | Lesson/review orchestration, answer handling, personal progress, and demand admission | Per-user SQLite plus service outbox |
| Shared supply (`src/yki/core/prefetch/`) | Fair dispatch, staged generation, validation, publication, leases, retry, and recovery | Service and shared-inventory SQLite |
| LLM boundary (`src/yki/llm/`) | Typed prompt inputs, prompt identity, provider adapters, strict output validation, and traces | Trace store plus provider lifecycle state |
| Korp boundary (`src/yki/korp/`) | Corpus evidence for lexical and word-form ordering | Shared-inventory evidence/checkpoints |
| Audio (`src/yki/audio/`) | Finnish speech synthesis and cache identity | TTS cache |
| Repositories (`src/yki/db/`) | Ownership-specific SQLite schemas and transactional invariants | Per-user, service, shared, and trace databases |

## Data and control flow

```text
Topic selection
    -> trusted learner ------------------------> activate finite anchor bootstrap
    -> restricted learner ---------------------> wait for admitted actual miss

Lesson request
    -> ready shared card ----------------------> personal learning/SRS state
    -> shared frontier empty
         -> durable user outbox and admitted demand

Bootstrap or admitted demand
    -> bounded shared-supply worker
    -> topic/lemma/form/unit stages
    -> deterministic and LLM quality gates
    -> immutable shared publication
    -> learner can consume the ready card on request
```

Provider calls never own product state. Durable stage records, prompt/schema
identity, and immutable checkpoints make interrupted work recoverable and keep
provider output behind local validation boundaries. Generator and validator
attempts are independently attributable in traces.

## Storage ownership

- A per-user database owns settings, progress, SRS, and restricted-generation
  events for exactly one Telegram user.
- `service.sqlite` owns shared demand, work state machines, stage calls,
  provider lifecycle handles, and cross-process coordination.
- `shared_pool.sqlite` owns validated lexical inventory and published learning
  content shared by all eligible learners.
- The trace database indexes immutable raw trace files; traces are evidence,
  not resumable workflow state.

The exact invariants are normative in the
[storage](../contracts/storage.md),
[shared-supply](../contracts/shared-supply.md), and
[observability](../contracts/observability.md) contracts.

## Design records

Accepted decisions and supersession status are indexed under
[design decisions](decisions/README.md). Linguistic evidence for the form-slot
catalog lives under [linguistic design](linguistics/lemma-form-catalog-v3-review.md).
Completed implementation plans are archived under [history](../history/README.md)
and are not current design authority.
