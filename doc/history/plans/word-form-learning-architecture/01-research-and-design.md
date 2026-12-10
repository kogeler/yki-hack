# Progressive Word-Form Learning: Research and Architecture

> Historical-snapshot planning record for the repository revision below.
>
> Status: approved research/design basis; implementation not started.
>
> Repository snapshot: `main` at
> `e98ac8a011714d290cfd78be75b7b4939f16e656` on 2026-08-23.
>
> Deployment assumption: the production user, shared-pool, and service
> databases will be wiped together. No legacy schema, data migration, or
> backward-compatible read path is required.

## 1. Executive decision

The current shared-card queue should not be patched with another cursor or a
per-card skip flag. It should be replaced by three explicitly separate clocks:

| Clock | Durable owner | Question answered |
|-------|---------------|-------------------|
| Shared content supply | `shared_pool.sqlite` and operational work in `service.sqlite` | Does a reusable learning item and usable card content exist? |
| Per-user disclosure | The user's SQLite database | Which lemma and form is pedagogically eligible for this learner? |
| Per-user repetition | The user's SQLite database | Which already introduced form is due under SRS? |

The shared pool becomes reusable inventory. It no longer defines the order in
which every learner must consume cards. A deterministic per-user scheduler
chooses between:

1. a due review;
2. the anchor form of a completely new lemma;
3. the next eligible form of a familiar lemma.

This is the central architectural change. Everything else in this document
supports that separation.

## 2. Problem statement

The current producer generates nearly every catalog form of one lemma before
advancing the global lemma rank. Because shared cards are inserted in that same
order and each learner consumes increasing shared-card IDs, one learner can see
many forms and examples of the same lexical base before encountering another
lemma.

This causes:

- low lexical breadth in early sessions;
- monotonous consecutive examples;
- excessive time spent on low-value or rare forms;
- no way to defer a form and revisit it later;
- an accidental coupling between content-production order and curriculum order.

The desired experience is progressive disclosure:

~~~text
lemma anchor
  -> a small core
  -> common forms
  -> secondary forms
  -> rare/complex forms
~~~

Forms must remain available for future study without occupying the new-lemma
path or blocking global pool expansion.

## 3. Scope and non-goals

### In scope

- Finnish dictionary lemma/form identity;
- CEFR catalog semantics and form stages;
- form-level corpus evidence and deterministic ranking;
- shared lemma/card supply advancement;
- per-user lemma and form progress;
- gradual form disclosure;
- review/new-lemma/known-lemma-form scheduling;
- crash-safe presentation and idempotent cross-database demand;
- interactions with current SM-2, review commands, reset, repair, and stats.

### Out of scope for the first implementation

- an ML scheduler or learned recall model;
- replacing SM-2 with FSRS;
- cross-topic or cross-mode mastery transfer;
- unsolicited lessons or notifications;
- generating lesson content synchronously in a Telegram handler;
- multiple active examples per form in the first release;
- preserving any production data during rollout.

The schema deliberately allows future example variants and cross-pair lexical
identity, but the first implementation does not schedule those features.

## 4. Research method and evidence

The research followed the current contracts and the full runtime path:

- `LEARNER_FLOW_CONTRACT.md`;
- `LLM_CONTENT_CONTRACT.md`;
- `STORAGE_CONTRACT.md`;
- `PREFETCH_CONTRACT.md`;
- shared/user/service schema bootstraps and repositories;
- form catalog loading and form-plan generation;
- topic-seed/Korp enrichment;
- sequential and batch target finalization;
- shared-card top-up and recovery;
- Telegram session orchestration, waiter behavior, review mixing, and SM-2;
- the corresponding unit, integration, and live-test anchors.

A read-only Korp probe was also performed against the configured Kielipankki
endpoint. A lemma query grouped by `word` returned a usable surface-form
distribution, confirming that the source can support a v1 form-ranking signal.

External evidence was used only for boundaries that the repository cannot
establish:

- Korp's public API and attribute semantics;
- Finnish form-frequency representation in LASTU;
- the state of evidence around expanding versus equally spaced L2 retrieval.

## 5. Current architecture findings

### 5.1 Shared schema

`src/yki/db/shared_pool_migrations.py` currently defines:

- `lemma_pool(topic_id, mode, rank, lemma, frequency)`;
- `lemma_form_plan(..., step_index, form_fi, slot_id, surface_shape)`;
- `lemma_form_plan_meta`;
- lemma-only `korp_cache(lemma, corpus, frequency)`;
- content-heavy `shared_cards` with `is_presented` and `is_deleted`;
- `topic_generation_progress.next_rank`;
- derived `active_topic_modes`.

The form plan has no form frequency, confidence, pedagogical stage, or rank
other than catalog order. Its active uniqueness constraint includes normalized
surface text, which cannot represent two grammatical slots with the same
surface independently.

The form-plan normalization path also deliberately drops a generated form when
its normalized surface has already been seen
(`src/yki/core/prefetch/lemma_forms.py`). That means syncretic grammatical
slots are currently collapsed before persistence. Removing this normalization,
changing schema identity from surface to slot, and changing card uniqueness
must be one atomic cutover; changing only one layer would either lose slots or
produce collisions later in the pipeline.

### 5.2 Global generation order

`src/yki/core/form_selection.py::next_required_form_focus()` returns the first
catalog slot not covered by a shared card.

`src/yki/core/prefetch/targets.py::TargetPlanner` advances
`topic_generation_progress.next_rank` only after all stored slots of the
current lemma have cards. This behavior is explicitly asserted by
`tests/integration/test_prefetch_form_plan_integration.py`.

`src/yki/core/prefetch/topup.py` fills a fixed global count of
`shared_cards.is_presented = 0`. The count is per topic/mode pair; the stored
`active_topic_modes.user_count` does not scale or personalize it.

Consequences:

- form-plan order is generation priority;
- one large paradigm occupies consecutive generation slots;
- deferred rare cards would still fill the old unpresented buffer;
- global generation cannot distinguish an anchor shortage from a rare-form
  shortage.

### 5.3 Learner delivery and progress

The user schema stores:

- `card_progress`, keyed by `shared_card_id`;
- `topic_card_pointer.last_seen_shared_id`;
- sessions;
- a JSON active-session snapshot.

`SessionOrchestrator.activate_next_unpresented_card()` is misnamed: it asks
`SharedPoolRepo.get_next_card_after()` for the minimum active shared ID above
the user's cursor. That query does not filter `is_presented`.

Successful completion:

1. creates or updates `card_progress`;
2. applies SM-2;
3. advances the user cursor;
4. best-effort flips the global `is_presented` flag.

An incorrect ordinary lesson answer performs none of these transitions and
repeats the same task.

The slowest learner does not directly block faster learners today: user cursors
are separate, and globally presented cards remain selectable by another user.
The actual defect is that shared-card ID is simultaneously production order and
each user's curriculum order. A monotonic cursor cannot skip form B, deliver
later card C, and then return to B.

### 5.4 Review behavior

The current SM-2 implementation is a reasonable initial repetition engine:

- failure resets repetitions and interval and makes the card due today;
- first success schedules one day;
- second success schedules six days;
- later intervals multiply by easiness.

Ordinary lesson sessions mix due reviews using current backlog thresholds:

- fewer than 6 due: two new units, one review;
- 6-11 due: one new unit, one review;
- 12 or more due: one new unit, two reviews.

Review-only commands select a creation-time window, prioritize due/overdue
items, and still allow not-yet-due items inside that window.

The new architecture should retain SM-2 and the understandable review ratios in
the first release. It should change the identity of the SRS item from a card
content row to a stable pair/form learning item.

### 5.5 Catalog semantics

`content/lemma_form_catalog.yml` declares that levels are cumulative.
Runtime loads only the exact requested CEFR block, and unit tests snapshot exact
block sizes.

The data itself mixes incremental and repeated blocks:

- several lemma types use distinct slots at A1, A2, B1, and B2;
- other types repeat identical A1 forms at A2;
- repeated slot definitions are structurally identical.

A read-only catalog audit counted 306 level-block entries, 259 unique slots,
and 47 repeated entries. All 47 repeats have identical structural payloads, so
the mechanical canonicalization is unambiguous; assigning stage and anchor
metadata is still a pedagogical curation task.

Therefore neither “every block is cumulative” nor “every block is purely
incremental” is a safe runtime rule. A canonical catalog must define every slot
once with an explicit minimum CEFR and teaching stage.

The durable form-work fingerprint currently uses `catalog_id` rather than a
hash of selection-relevant catalog content. Consequently a change to stage,
order, register, or slot metadata can fail to invalidate ready work. The new
catalog must expose separate full-content and projection signatures.

### 5.6 Frequency

The current Korp protocol accepts a `groupby` parameter, but its value object is
lemma-shaped and stores only one integer. The parser discards relative
frequencies even when Korp returns them.

Production usage requests lemma frequency:

- context hints cache `(lemma, corpus) -> count`;
- topic-seed enrichment calculates a batch-relative weighted score for LLM
  validation;
- the persistent `lemma_pool.frequency` is a raw sum across corpora with
  different sizes.

There is no current frequency or rank for a concrete form.

Korp supports the required first step. Its documentation defines `word` as
surface form, `lemma` as base form, and `msd` as morphosyntactic
description. The count API groups results by attributes and returns absolute
and relative values:

- https://www.kielipankki.fi/support/korpapi/
- https://www.kielipankki.fi/support/korp-advanced/
- https://www.kielipankki.fi/support/korp/

LASTU provides a useful target representation for Finnish: form identity uses
lemma, POS, surface, and a morphological feature string, while both raw and
per-million lemma/form frequencies are retained:

- https://link.springer.com/article/10.3758/s13428-024-02347-x

### 5.7 Learning-science boundary

The external evidence supports spaced retrieval as a useful family of methods,
but it does not justify claiming one universal expanding schedule for this
product. Results depend on load, delay, and outcome: vocabulary-pair experiments
have found equally spaced retrieval better at a delayed test, while an L2 study
with a larger target-word load found an advantage for expanding spacing:

- https://pubmed.ncbi.nlm.nih.gov/17576148/
- https://doi.org/10.20581/arele.31.0_1

Those studies address retrieval of learned items, not the exact problem of when
to disclose a new grammatical form of a familiar lemma. Therefore this design
retains the existing SM-2 engine for repetition, uses conservative configurable
time-and-activity gates for disclosure, and labels the proposed 3:1 diversity
ratio and stage intervals as product defaults to evaluate rather than
scientifically optimal constants.

## 6. Design principles

1. **Shared inventory is not user progress.**
2. **A grammatical slot, not surface spelling, is the stable form identity.**
3. **SRS follows a learning item, not a replaceable example.**
4. **Pedagogical stages constrain corpus ranking.**
5. **Only user demand advances supply; ready supply does not create more demand.**
6. **Every selection and tie break is deterministic and auditable.**
7. **Locked, eligible, ready, presented, and due are distinct predicates.**
8. **A form starvation guarantee starts only after pedagogical eligibility.**
9. **Cross-SQLite effects use an outbox and idempotent reconciliation.**
10. **Published identities and curriculum order do not silently change after
    evidence refreshes.**

## 7. Target data model

The names below are logical canonical names. Exact DDL belongs to the
implementation session that rewrites each bootstrap.

### 7.1 Shared dictionary and pair inventory

#### `lexemes`

Stable lexical identity:

- `id`;
- language;
- display and normalized lemma;
- POS;
- resolved lemma type;
- optional sense/paradigm discriminator;
- source and creation metadata.

Uniqueness is based on lexical identity, not spelling alone.

#### `lexeme_forms`

Stable realized form identity:

- `id`;
- `lexeme_id`;
- stable catalog `slot_id`;
- surface and normalized surface;
- morphological feature payload;
- surface shape;
- register/variant;
- minimum CEFR;
- catalog signature.

The unique logical key is `lexeme + slot + variant/register`. Two slots may
have identical normalized surfaces.

#### `learning_pairs`

One row per `topic_id + mode`, including topic CEFR and activation metadata.

#### `pair_lemmas`

- pair;
- one-based immutable `learning_rank`;
- lexeme;
- `reserved | published` lifecycle;
- fixed anchor form;
- catalog and ranking-policy versions;
- publication timestamps.

A published pair has one lemma at each rank and exactly one anchor. Candidate
rejection before publication is recorded as service work/events, not as another
`pair_lemmas` row. The single reserved row for an ordinal may replace its
candidate transactionally; unpublished pair-form/item drafts are removed in
that same replacement transaction, while reusable global lexeme/evidence rows
remain. Reserved ranks are never learner-visible. Publication freezes lexical
and form identities.

#### `pair_form_items`

The frozen curriculum projection of a lexical form into one pair:

- `pair_lemma_id`;
- `lexeme_form_id`;
- `stage`;
- rank within stage;
- priority score and evidence status/confidence;
- `is_anchor`;
- ranking-policy and evidence fingerprints.

Topic/mode-dependent priority belongs here, not on the globally reusable
lexeme-form row.

### 7.2 Stable learning items and replaceable content

#### `learning_items`

One logical item per pair/form, with a stable ID and availability state.

#### `card_versions`

The current LearningUnitOutput-compatible content plus:

- learning item;
- monotonically increasing content version;
- `candidate | active | superseded | quarantined` state;
- quality/provenance metadata;
- timestamps.

The first release keeps one active version. Later releases may select among
multiple examples without changing SRS identity.

Repair creates and validates a replacement before atomically switching the
learning item's active version. It must not delete the logical item or learner
progress first.

This v1 repair path replaces example content, not the published target form.
Form surfaces may be corrected while a pair lemma is still reserved. Once any
published pair projection references a form, its slot/surface identity is
immutable; a linguistic correction requires an explicit versioned correction
design rather than a silent UPSERT that would invalidate existing examples.

### 7.3 Shared supply state

#### `pair_supply_state`

- `pair_id`;
- `requested_lemma_high_watermark` (H);
- `ready_anchor_frontier` (F);
- activation/user-count metadata;
- dispatcher/fairness cursors;
- policy version and timestamps.

H and F are supply facts, never completion facts.

### 7.4 Frequency evidence

#### `korp_lexeme_snapshots`

- lexical query identity: lemma, POS, corpus;
- corpus revision/size;
- query fingerprint and method version;
- `observed | unavailable | error`;
- absolute lemma total;
- lemma per million;
- fetched timestamp and compact error code.

#### `korp_surface_observations`

- snapshot;
- normalized surface;
- absolute count;
- per-million count;
- within-lemma share.

#### `lemma_form_priorities`

- form;
- projection signature covering CEFR, mode/register filtering, the complete
  eligible form set, stage membership, and catalog signature;
- corpus-profile version;
- ranking-policy version;
- evidence fingerprint/status;
- weighted share;
- confidence;
- final priority score;
- materialized effective rank.

Raw observations remain surface-level. This derived table is the explicit
surface-to-slot mapping layer. Its logical key is
the tuple of form, projection signature, corpus-profile version,
ranking-policy version, and evidence fingerprint—not merely form, profile, and
policy. Smoothing (`K`), ambiguity, stage size, and catalog ordinal all depend
on the full CEFR/mode projection. Priority rows are immutable derivation
history; a computation reads the exact evidence fingerprint it requested
rather than “the latest row” by timestamp. The published `pair_form_items` row
is the authoritative frozen result, so this table is a versioned cache rather
than an independent curriculum source.

### 7.5 Per-user state

#### `user_clock`

A singleton monotonically increasing `activity_seq`. A successful completed
learning/review unit increments it.

#### `user_pair_state`

- pair;
- `next_new_lemma_rank`, initially 1;
- pair-local novel sequence;
- `new_lane_phase` for the 3:1 pattern;
- bounded known-form debt;
- last decision counters and policy version.

#### `user_lemma_state`

- pair lemma;
- first presentation time/activity sequence;
- highest unlocked stage;
- stage-unlock time/activity sequence;
- last form presentation time/activity/novel sequence;
- optional next `pending_form_item_id`;
- pending eligibility time and novel sequence;
- optimistic state version.

Only the next logical target is materialized. The user database does not need a
row for every locked form.

#### `user_form_state`

A row appears only after confirmed presentation:

- stable learning item;
- topic/mode, lemma and slot snapshots for audit;
- catalog/ranking signatures;
- first/last presentation and counts;
- idempotent last presentation decision;
- last answer/quality;
- attempts, failures, lapses, correct streak;
- SM-2 easiness, repetitions, interval, and next review;
- optional suspension metadata.

An unanswered new row starts with `repetitions = 0`, `last_quality = null`, and
`next_review_at = presentation time`, so stopping after exposure cannot make the
item disappear from future review.

Derived predicates:

~~~text
INTRODUCED     row exists
UNANSWERED     last_quality is null
ACQUIRED       last_quality >= 3 and repetitions >= 1
STABLE         last_quality >= 3 and repetitions >= 2 and interval >= 6
CONSOLIDATED   last_quality >= 3 and repetitions >= 3 and interval >= 14
DUE            next_review_at <= now
~~~

There is no terminal `mastered` flag.

#### `active_session_state`

The restored state pins:

- scheduler decision ID and reason;
- learning item/card version;
- decision kind;
- current five-phase position;
- whether presentation was confirmed;
- retry-cycle SRS penalty state.

#### `scheduler_outbox`

User-DB rows describing desired central effects:

- anchor demand/high-watermark request;
- additional-form supply demand;
- demand cancellation/deactivation. A destructive user reset forwards central
  withdrawal before deleting this outbox; service-side source TTL is the
  recovery net if reset crashes between databases.

Outbox keys are deterministic and replayable.

A periodic desired-state reconciliation scans every managed on-disk user
database, not only recently active users. It renews the lease for still-pending
form demand and withdraws demand no longer represented by user state. Therefore
an offline learner's valid pending form cannot disappear merely because an
event row was already delivered.

### 7.6 Service operational state

The current durable run, work-item, batch, stage-call, event, lease, and
checkpoint machinery remains conceptually valid.

It is re-keyed around stable IDs:

- lemma metadata work uses pair/rank or pair-lemma identity;
- unit target work uses `learning_item_id`, not free-form
  `topic + mode + lemma + target_surface`;
- saved output points to the logical learning item and content version.

A new `form_supply_demands` table stores minimal desired supply state. It may
contain an opaque user key for idempotency and reset cleanup, but it is not a
per-user lesson queue and is not authoritative curriculum progress.
Per-requester demand leases expire only after repeated reconciliation can no
longer find the originating desired state (for example, because its user DB was
deleted); age alone is not evidence that a still-present pending form is stale.

## 8. Catalog and form-ranking policy

### 8.1 Canonical catalog

Every slot is defined exactly once with:

~~~text
id
morph
surface_shape
register
min_cefr
stage = core | common | secondary | rare
catalog_order
anchor_candidate
~~~

The catalog loader selects all forms whose `min_cefr` is at or below the
topic's CEFR and whose register is compatible with the mode.

The catalog must guarantee:

- stable slot IDs;
- at least one teachable core form per lemma type;
- a deterministic anchor candidate;
- no duplicate slot definition;
- no empty stage requirement;
- a signature covering every selection-relevant field.

### 8.2 Anchor selection

The anchor is selected before pair-lemma publication:

1. mode-compatible explicit anchor candidates;
2. teachability/quality eligibility;
3. lower pedagogical stage;
4. higher form priority;
5. catalog order;
6. stable form ID.

The anchor is immutable after publication. New corpus evidence cannot silently
replace it.

### 8.3 Frequency formula

For eligible single-token surface `f` in corpus `c`:

~~~text
n_fc = absolute count of surface f inside the lemma query
N_lc = total lemma hits in corpus c
K    = count of unique, single-token, unambiguous eligible surfaces

smoothed_share_fc =
    (n_fc + alpha / K) / (N_lc + alpha)
~~~

Use an initial versioned `alpha = 25`.

If `K = 0` because every projected form is analytic or surface-ambiguous, do
not evaluate the smoothing formula: set frequency confidence to zero and rank
the complete projection by catalog prior within its stages.

Likewise, if a stage has no positive exact surface observation in any available
corpus, do not normalize identical smoothed values. For that stage set the
effective frequency confidence to zero and use `priority_score = catalog_prior`.

For the mode's configured corpus weights:

~~~text
available_weight_c =
    configured_weight_c / sum(configured weights for observed corpora)

weighted_share_f =
    sum(available_weight_c * smoothed_share_fc)

evidence_confidence_f =
    sum(configured_weight_c * N_lc / (N_lc + alpha))
~~~

Renormalizing available weights keeps the score comparable; confidence still
falls when a configured corpus is missing.

Within each pedagogical stage:

~~~text
catalog_prior_f =
    1 - ordinal_in_stage / max(stage_size - 1, 1)

frequency_component_f =
    weighted_share_f / max(weighted_share in the stage)

priority_score_f =
    confidence_f * frequency_component_f
    + (1 - confidence_f) * catalog_prior_f
~~~

Every value above is evaluated inside one signed eligible projection. In
particular, `K`, duplicate-surface ambiguity, `stage_size`, and
`ordinal_in_stage` can differ for A1 versus B2 or `yki` versus `real_life`.
Priority rows therefore cannot be reused across projections unless their
projection signatures match exactly.

Final ordering:

~~~text
stage ascending
priority score descending
catalog order ascending
slot ID ascending
~~~

### 8.4 Evidence guardrails

`groupby=word` is acceptable in v1 only as a weak within-stage prior:

- constrain the CQP query by lemma and POS when the corpus supports a reliable
  POS mapping;
- map only normalized single-token surfaces;
- mark a surface shared by multiple slots as `ambiguous_surface`;
- mark analytic/multi-token forms as `unsupported_analytic`, not zero;
- distinguish a successful absent surface (`observed_zero`) from
  unavailable/error;
- if a stage has no positive exact observation, retain catalog-prior ordering
  instead of letting identical smoothing values masquerade as strong evidence;
- fall back to catalog order with confidence zero;
- never move a slot between stages from this signal in v1.

The method must be named `surface_only`, not `slot_frequency`. A later
`word + msd` method can be introduced under a new method and mapping version.

## 9. Progressive disclosure algorithm

### 9.1 Maturity gates

Initial policy:

| Stage opened | Normal gate | Minimum spacing before/within stage |
|--------------|-------------|-------------------------------------|
| Core continuation | Previous presented form is acquired | 3 completed activities; no day minimum |
| Common | All core forms are stable | 8 activities and 2 days |
| Secondary | Common introduced and at least 80% of prior forms consolidated | 24 activities and 14 days |
| Rare | Secondary introduced and at least 80% of prior forms consolidated | 60 activities and 45 days |

Within an already opened stage, successive forms use approximate activity/day
gaps of:

| Stage | Activity gap | Day gap |
|-------|--------------|---------|
| Core | 3 | 0 |
| Common | 8 | 2 |
| Secondary | 24 | 7 |
| Rare | 60 | 30 |

These are deterministic product defaults, not claims of experimentally optimal
intervals.

Both activity and wall-clock conditions are required. A long inactive period
cannot unlock the entire paradigm on the first returning session.

At most one non-empty stage is unlocked in one refresh pass.

### 9.2 Optional slow escape gate

To avoid permanent lock for an active but imperfect learner, a stage may use a
much slower escape gate only when every prerequisite form is at least acquired:

| Stage | Activity minimum | Age minimum |
|-------|------------------|-------------|
| Common | 24 | 14 days |
| Secondary | 80 | 60 days |
| Rare | 200 | 180 days |

This does not force rare forms on a learner who has not acquired prior forms.

### 9.3 Eligibility refresh

For each introduced lemma:

1. If a pending form already exists, keep it.
2. Find the first unintroduced form in the current stage.
3. If its previous-form and spacing gates pass, persist it as pending.
4. Otherwise, if the stage is exhausted, evaluate the next non-empty stage.
5. Unlock at most one stage and persist its first form as pending.

Persisting one pending target makes eligibility age auditable and avoids
creating form-SRS rows before presentation.

### 9.4 Starvation boundary

Once a pending form is eligible and shared content is ready, it must be served
no later than:

- eight further novel-learning decisions in that pair; or
- seven elapsed days since persisted eligibility, evaluated at the next
  scheduling opportunity.

If content is missing, the scheduler preserves eligibility, creates supply
demand, and accrues bounded debt. It cannot claim a delivery guarantee until a
card is ready.

## 10. Shared-pool advancement

### 10.1 State meanings

For one learning pair:

~~~text
H = requested_lemma_high_watermark
F = ready_anchor_frontier
~~~

- H is the highest one-based ordinal legitimately requested by any persisted
  user scheduler.
- F means every rank from 1 through F is published and has a logically usable
  anchor card.
- Neither value includes user success, mastery, or presentation state.

### 10.2 Bounded target

Initial defaults:

~~~text
INITIAL_BOOTSTRAP_SIZE = 6
PREFETCH_AHEAD = 3

anchor_target = max(INITIAL_BOOTSTRAP_SIZE, H + PREFETCH_AHEAD)
~~~

The target must never be calculated from `F + PREFETCH_AHEAD`; that creates an
infinite self-feeding prefetch loop.

### 10.3 Demand and publication flow

1. Pair activation requests an initial six anchor slots.
2. When a user scheduler legitimately asks for its next rank `r`, an
   idempotent outbox event atomically applies `H = max(H, r)`.
3. The producer finds the minimum missing rank at or below
   `anchor_target`.
4. The rank is reserved.
5. Topic seed/lexeme identity, form plan, priority, and anchor content are
   produced.
6. Only a quality-approved ready anchor atomically publishes the rank.
7. The producer recomputes the contiguous frontier from stored published
   anchors.
8. Readiness wake-ups are optimizations; periodic reconciliation is mandatory.

Before publication, a repeatedly failing poison candidate may be recorded as
rejected in service events and replaced in the single reserved row at the same
ordinal. After publication, lemma, rank, anchor, and logical learning-item IDs
are immutable.

### 10.4 Additional forms

All planned forms exist as metadata when a pair lemma is published. Their
content is generated lazily:

- a user disclosure refresh makes a form pending;
- the user outbox upserts desired supply;
- all users share the same generated logical item/card;
- satisfied/stale user demand can be closed without deleting inventory.

This lets rare forms remain available without occupying the anchor buffer.

### 10.5 Producer fairness

Use a persistent weighted dispatcher such as:

~~~text
DEMAND, DEMAND, DEMAND, ANCHOR, ANCHOR, METADATA
~~~

- DEMAND: eligible additional-form or missing exact-item demand;
- ANCHOR: the minimum blocking anchor hole up to target;
- METADATA: topic-seed, lexeme, plan, or frequency prerequisites.

Within each lane:

- round-robin between pairs;
- lane-specific urgency/age ordering;
- a cap per pair in each batch;
- retry backoff and next-attempt time;
- eventually account fairness in estimated cost units, not only task count.

On an empty lane, advance the persistent dispatcher cursor and select the next
non-empty lane.

### 10.6 Multi-user behavior

If users are at ranks 20, 3, and 1:

- H is driven to 20 by the fastest valid scheduler;
- anchors are prepared only to approximately rank 23;
- each user reads its own next rank;
- the rank-3 learner does not hold the rank-20 learner;
- the rank-20 learner does not consume or unlock forms for the others;
- old inventory remains available for a new learner.

One fast user can create shared cost, so its request must advance by one real
learner transition and remain subject to pair/global admission caps.

## 11. Unified learning scheduler

### 11.1 Outer decision

~~~text
1. Restore a pinned unfinished decision.
2. Retry the same item after an incorrect answer.
3. Recover an introduced but unanswered form, prioritizing the anchor that
   blocks `next_new_lemma_rank`, then the oldest unanswered form.
4. Serve a hard-overdue review if configured.
5. Choose REVIEW or NOVEL from the due-backlog pattern.
6. If NOVEL, choose NEW_LEMMA or KNOWN_FORM.
7. Persist a reservation before presentation.
8. Confirm presentation idempotently after Telegram send succeeds.
9. Advance learner completion/SRS only from the answer transition.
~~~

`UNANSWERED` is a recovery priority over the normal review/novel pattern, not a
fourth shared-content lane. Re-presenting it uses a new decision/retry cycle but
does not advance the novel 3:1 phase again. Because its `user_lemma_state`
already exists, the same anchor can never also qualify as `NEW_LEMMA`.

### 11.2 Review versus novel

Retain the current understandable starting policy:

| Due backlog snapshot | Pattern |
|-----------------------|---------|
| 0 | N |
| 1-5 | N, N, R |
| 6-11 | N, R |
| 12+ | N, R, R |

Take the due queue snapshot at lesson start so a newly presented form cannot
destabilize the current session pattern.

Recommended guardrail: a review at least seven days overdue overrides the next
pattern position, except for an already pinned retry.

Review ordering:

1. most overdue;
2. lower maturity/repetitions;
3. lower easiness;
4. next-review timestamp;
5. stable item ID.

Review-only commands remain review-only and retain their creation-window
semantics, with `first_presented_at` replacing old card creation time.

### 11.3 New lemma versus familiar-lemma form

Initial novel pattern:

~~~text
NEW_LEMMA, NEW_LEMMA, NEW_LEMMA, KNOWN_FORM
~~~

New-lemma ordering:

1. the user's exact `next_new_lemma_rank`;
2. ready published anchor;
3. stable item ID.

Known-form ordering:

1. hard anti-starvation deadline;
2. oldest eligibility novel sequence;
3. oldest eligibility timestamp;
4. least recently extended lemma;
5. lower stage;
6. pair lemma rank;
7. within-stage rank;
8. stable item ID.

Serve a known form when:

- its 3:1 phase arrives;
- known-form debt is due;
- it has crossed the starvation boundary;
- no new lemma is available.

Do not serve two known forms consecutively unless there is no new lemma or a
hard deadline requires it.

No debt is created when no form is pedagogically eligible. Debt is created only
when an eligible logical target exists but its shared content is missing or its
scheduled slot was displaced.

### 11.4 Availability fallback

When the preferred item is not ready:

1. persist/replay supply demand;
2. choose another ready candidate in the same logical class;
3. fall back to the other novel class;
4. fall back to an available due review;
5. otherwise enter the existing asynchronous waiter flow.

Foreground Telegram code never performs an LLM generation call.

## 12. Presentation, answer, and crash semantics

Telegram delivery and SQLite commit cannot be one transaction. Prefer
at-least-once display over phantom learner progress:

1. persist `decision_id`, item, content version, kind, and
   `presentation_confirmed = false`;
2. send the complete presentation for that decision: INPUT, NOTICING, and
   RETRIEVAL for a new item, or every message in the review presentation;
3. in one user-DB transaction, insert the form state if absent, update lemma
   state when this is novel, clear a matching pending target, apply the 3:1
   phase only for novel presentation, establish the answer retry cycle, and
   mark the decision confirmed;
4. if the process crashes after send but before commit, repeat the card after
   restore.

A single `user_form_state exists` check is insufficient: replay must also be
idempotent for counters via decision ID.

Answer transitions:

- incorrect first learning attempt records one failure for the presentation
  cycle and keeps the same unit active;
- repeated immediate attempts do not repeatedly drive easiness to 1.3;
- a first correct answer creates the normal one-day SM-2 interval;
- an incorrect scheduled review applies one lapse/reset per retry cycle and
  retains the task;
- a correct retry completes the unit and increments activity;
- user next-lemma rank advances only after successful completion of the anchor.

User-DB progress and its outbox write are atomic. Delivery to service/shared
databases is at least once and idempotent. Periodic reconciliation covers lost
wake events or an interrupted outbox forwarder.

## 13. Concurrency and recovery invariants

1. Stable lexeme, form, pair-lemma, learning-item, and logical-card IDs never
   change after publication.
2. Published pair ranks form a continuous sequence.
3. Every published pair lemma has exactly one immutable anchor.
4. H changes only with atomic `MAX` from a validated user transition.
5. F is recomputed from persistent ready state, not incremented from an event.
6. H never advances from F.
7. One active work item exists per
   `pair + learning_item + content_policy_version`.
8. One active desired demand exists per user/item demand generation.
9. Concurrent inserts resolve through unique key plus rollback/re-read.
10. Work claims and state changes retain CAS, lease, heartbeat, and idempotent
    terminal semantics.
11. A committed card with a lost wake-up is found by reconciliation.
12. Repair swaps content version atomically under the same logical item.
13. User reset cancels outstanding demand best-effort; TTL cleanup handles a
    lost cancellation.
14. Frequency/catalog refresh creates a new evidence/policy version. It does
    not reorder an already published learning flow in place.
15. A form surface referenced by a published pair cannot be updated in place.
16. Reconciliation renews desired demand from all managed user DBs before
    expiring requester leases; inactivity alone never cancels a pending form.

## 14. Edge cases

### One-form, defective, and omitted paradigms

Publish the one available anchor and mark the lemma exhausted. Empty stages are
skipped. A plan with no teachable anchor is rejected before publication.

### Same surface, different slots

Keep distinct slot and learning-item IDs when the grammar/context differs.
Surface-only corpus evidence becomes ambiguous and falls back to catalog
priority.

### Analytic forms

Mark multi-token forms unsupported by the surface-only method. Later sequence
CQP/MSD queries may enrich them under a new method version.

### Corpus unavailable or weak evidence

Store unavailable/error separately from observed zero. Renormalize available
corpus weights, reduce confidence, and fall back toward catalog order.

### Long inactivity

Activity gates prevent stage cascades. An already pending form may be overdue on
return, which is intentional because it was pedagogically eligible before the
absence.

### Poor mastery

Lapses increase review pressure and pause future disclosure. Rare forms are not
forced before prerequisite acquisition.

### Review overload

Backlog ratios throttle novelty, and a hard-overdue guard prevents review
starvation. An unfinished unit always remains first.

### Missing or quarantined content

The learner state remains intact. The scheduler emits demand and chooses a
review/novel fallback. A published anchor normally remains usable during
atomic repair; an emergency quarantine becomes priority repair and may
temporarily block that exact next rank.

### Pair deactivation

No new proactive work is dispatched after bounded outstanding target work is
settled. Shared inventory stays. User demand is cancelled or expires.

### Reset

Withdraw the user's opaque central demand sources, then delete the user DB and
TTS cache while retaining shared inventory. Since this cannot be atomic across
SQLite files, source TTL cleanup handles a crash after user deletion but before
central withdrawal. A new user DB begins at rank 1.

### Multiple topics and modes

V1 progress is scoped to topic/mode pair. This avoids assuming transfer between
standard and spoken registers. Stable lexeme IDs permit a future explicit
cross-topic familiarity policy.

## 15. Example learning flow

Assume one shopping pair ranks these lemmas:

~~~text
1 mennä
2 kauppa
3 ostaa
4 maito
5 maksaa
~~~

Illustrative decisions:

| Time | Decision | Reason |
|------|----------|--------|
| Day 0, step 1 | New lemma: anchor for `mennä` | User rank 1 |
| Step 2 | New lemma: anchor for `kauppa` | User rank 2 |
| Step 3 | New lemma: anchor for `ostaa` | User rank 3 |
| Step 4 | Familiar lemma: core form `menen` | Fourth novel position and prior form acquired |
| Step 5 | New lemma: anchor for `maito` | Return to lexical breadth |
| Day 1 | Due reviews mixed with a new anchor for `maksaa` | SM-2 and backlog pattern |
| After stable core | Common `kauppaan` or `kaupassa` | Corpus rank within the common stage |
| Weeks later | Secondary `menin`, `kaupasta` | Activity and time gates |
| Much later | Rare/complex forms | Rare stage and post-eligibility fairness |

The exact Finnish surface ordering is corpus/profile/catalog dependent; the
example demonstrates scheduling structure, not a fixed linguistic ranking.

## 16. Observability and evaluation

Before considering an ML scheduler, record explainable decision telemetry:

- decision kind and reason;
- chosen/candidate learning-item IDs;
- due backlog and oldest overdue age;
- new-lemma versus known-form phase/debt;
- pending-form age and deferral count;
- form stage and within-stage priority;
- H, F, target, and frontier gap;
- supply-demand-to-ready latency;
- Korp evidence status/confidence/profile version;
- fallback/wait reason;
- presentation replay/idempotency result;
- lapse, acquisition, stability, and consolidation transitions.

Product metrics:

- distinct lemmas per first 10/20 novel items;
- maximum consecutive items from one lemma;
- time and novel slots from eligibility to delivery;
- review backlog and overdue distribution;
- retention/lapse by form stage;
- generated-but-never-demanded content;
- anchor and additional-form supply latency;
- share of forms using observed, ambiguous, unsupported, or unavailable
  evidence.

The first parameter changes should be configuration/policy revisions evaluated
against these metrics, not hidden heuristics.

## 17. Alternatives considered

### Keep the shared ID cursor and add a skip list

Rejected. It turns every skipped ID into permanent per-user exception state and
still makes production order the curriculum backbone.

### Generate all cards eagerly but schedule them per user

Better learner behavior, but excessive LLM cost and rare cards still dominate
capacity accounting. Lazy non-anchor generation is preferable.

### Create a per-user service queue

Rejected for v1. It duplicates curriculum state outside the user DB and makes
reset/recovery ownership harder. Store only idempotent desired supply centrally.

### Let corpus frequency define stages

Rejected for v1. Surface ambiguity, parser noise, register skew, and analytic
forms make frequency too weak for stage promotion/demotion. Frequency orders
within curated stages.

### Use wall-clock gates only

Rejected. A learner returning after months would unlock several advanced stages
without intervening practice.

### Use activity gates only

Rejected. A long intensive session could expose too many related forms without
meaningful spacing.

## 18. Trade-offs

Benefits:

- early lexical breadth;
- bounded diversity and form return;
- no slow-user global lock;
- explainable deterministic decisions;
- shared reuse without shared progress;
- honest form-frequency confidence;
- stable SRS across content repair/versioning;
- clear future path to better ranking or SRS.

Costs:

- more durable entities and queries;
- cross-database outbox/reconciliation;
- catalog curation becomes an explicit product responsibility;
- frequency enrichment adds external requests and versioning;
- correct restart/idempotency tests become essential;
- clean rollout destroys all current user progress and shared inventory.

The clean production wipe removes migration complexity, but not the need for a
single canonical schema, schema-version rejection, contracts, concurrency
invariants, and recovery tests.

## 19. Recommended initial constants

These values are policy defaults to validate, not immutable truths:

| Parameter | Initial value |
|-----------|---------------|
| Initial anchor bootstrap | 6 |
| Lemma lookahead | 3 |
| Novel subtype pattern | 3 new lemmas : 1 familiar-lemma form |
| Known-form max deferral | 8 pair novel decisions or 7 elapsed days after eligibility |
| Max consecutive familiar-lemma forms | 1 |
| Review mix thresholds | current 6 / 12 backlog thresholds |
| Hard-overdue review guard | 7 days |
| Surface-frequency smoothing alpha | 25 |
| Form stages | core, common, secondary, rare |

Pedagogical timing and maturity defaults are specified in section 9.

## 20. Final recommendation

Implement a clean-slate shared inventory plus per-user disclosure/SRS
scheduler. Preserve the current durable provider/recovery machinery and
five-phase Telegram lesson model, but replace every assumption that shared-card
insertion order or global presentation is curriculum progress.

The companion implementation plan,
`02-implementation-plan.md`, turns this architecture into ordered,
independently verifiable codebase sessions.
