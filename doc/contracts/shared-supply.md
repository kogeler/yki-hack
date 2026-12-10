# Shared Supply Contract

This document defines background creation of reusable shared learning
inventory. The source package retains the historical name `yki.core.prefetch`,
but runtime behavior is stable-ID supply, not a globally consumed card queue.

Learner scheduling is governed by
[learner flow contract](learner-flow.md), durable ownership by the
[storage contract](storage.md), and provider payload separation by the
[observability contract](observability.md).

---

## 1. Supply Ownership and Lifecycle

- `P1`: `SharedSupplyService` is the only application-level supply facade. It
  initializes service/shared schemas, runs durable recovery, forwards and
  reconciles user outboxes, then starts exactly one dispatcher and a bounded
  global worker pool. While running, that same facade periodically repeats
  outbox forwarding and full managed-user reconciliation.

- `P2`: Startup is idempotent and recovery completes before new dispatch.
  Shutdown stops new claims, drains or cancels workers within a bounded grace
  interval, and releases only this process's lease-owner prefix after workers
  have stopped. It waits for any reset/reconciliation critical section already
  in flight before returning from the supply stop. Application shutdown calls
  `supply.stop()` without closing the shared `ServiceRepo`, then closes the LLM
  so Codex can still persist terminal/archive evidence, and only then closes the
  shared repository. It attempts every later independent resource close even if
  an earlier close fails. A standalone facade owner instead calls
  `SharedSupplyService.close()`, which performs the same stop and then closes
  its store idempotently.

- `P3`: Pair activation is derived from the current persisted mode, selected
  topics, and trusted/restricted/denied admission state in all managed on-disk user
  DBs, not from retained historical learner progress. A trusted selection is
  sufficient; a restricted selection contributes activation only after an
  admitted trigger for that pair; a denied or unclassified user contributes no
  activation or renewable demand. Pair deactivation stops renewing that pair's
  pending form-demand
  sources and suppresses new proactive candidates, but never deletes learner or
  shared inventory state or abandons already-recorded work/provider jobs. A
  settings callback creates every referenced stable pair identity before it
  persists the new selection, closing the crash window where reconciliation
  could otherwise see a selected topic without a pair to activate.

- `P4`: Wake signals reduce latency only. Periodic dispatch/reconciliation is
  the correctness path, so a lost wake or a user outbox event committed after
  startup cannot lose demand.

- `P5`: Production construction requires a real candidate executor. If the
  facade constructs its own recovery service it also requires the real card
  executor; there is no deferred compatibility executor or hot retry loop.
  Executor exceptions and retry-later results receive a bounded process-local
  delay, while failures with a durable anchor/demand identity also persist
  their retry `not_before`.

Direct tests:

- `tests/unit/test_shutdown_behavior.py`;
- `tests/unit/test_prefetch_active_topic_sync.py`;
- `tests/integration/test_prefetch_active_pair_integration.py`;
- `tests/integration/test_supply_outbox_integration.py::test_running_supply_periodically_forwards_lesson_outbox_without_manual_wake`;
- `tests/integration/test_prefetch_batch_locally_live_integration.py`;
- `tests/integration/test_prefetch_batch_parallel_driver_integration.py`.

## 2. Demand, Frontier, and Dispatch

- `P6`: Additional-form demand is one aggregate desired fact per stable
  pair/item. Opaque requester/generation/source rows make forwarding
  idempotent and allow one learner/reset path to withdraw without cancelling
  another learner's demand. An explicitly typed repair source may expose only
  that aggregate item to the demand lane when its pair is inactive; it cannot
  expose anchor or metadata work. Reset serializes immediate requester
  withdrawal and user-file deletion against full reconciliation, so an older
  scan cannot restore a source after the withdrawal.

- `P7`: Requester leases are renewable. Age alone does not erase learner need;
  managed-user reconciliation must first prove a source absent. A ready item
  satisfies stale aggregate demand without provider work. Failed generation for
  any demand-lane item, including published-anchor repair, durably blocks the
  still-desired aggregate until its retry `not_before`, so a terminal work result
  cannot create a provider hot loop. Access-policy invalidation is stricter than
  ordinary absence: denied sources and a restricted user's unadmitted ordinary
  scheduler sources are withdrawn immediately. Item-scoped repair keeps normal
  bounded lease grace.

- `P8`: `requested_lemma_high_watermark` (H) advances with `MAX` from validated
  learner progress. `ready_anchor_frontier` (F) is the exact contiguous prefix
  of published ranks with active ready anchors. H never derives from F.

- `P9`: The proactive anchor target is finite:
  `max(INITIAL_ANCHOR_BOOTSTRAP_SIZE, H + ANCHOR_PREFETCH_AHEAD)`. Supply
  selects the lowest missing/repairable rank at or below that target. A failed
  unpublished candidate receives a durable retry `not_before` and bounded
  same-rank replacement after the configured failure count;
  published identity is immutable.

- `P9a`: Trusted learner completion may advance H proactively. For a learner
  currently classified by Telegram as restricted, selecting a pair alone does
  not activate proactive bootstrap, and completion persists learner rank
  progress but does not emit H. An actual frontier/form miss makes that selected
  pair active and advances demand only after the per-user rolling-window
  admission in `LF22a`. Existing ready shared anchors remain reusable regardless
  of which learner caused their supply, and another trusted/admitted requester
  may independently keep the pair active.

- `P10`: The durable lane cycle is exactly `DEMAND, DEMAND, DEMAND, ANCHOR,
  ANCHOR, METADATA`. Empty lanes still advance. Within a lane, persistent
  pair-service clocks, urgency, age, and stable candidate key determine order;
  a per-pair cap and the bounded worker pool limit concurrency.

- `P11`: Candidates carry stable pair/item/rank identity. Queue membership is a
  process-local optimization only; durable work uniqueness, leases, and CAS are
  the duplicate-execution barrier.

Direct tests:

- `tests/unit/test_supply_demand.py`;
- `tests/unit/test_supply_frontier.py`;
- `tests/unit/test_supply_dispatcher.py`;
- `tests/integration/test_supply_outbox_integration.py`;
- `tests/integration/test_supply_frontier_concurrency.py`;
- `tests/integration/test_supply_coordinator_integration.py`.

## 3. Stable Target and Metadata Preparation

- `P12`: `SupplyTarget` is immutable execution context. Numeric pair,
  pair-lemma, lexeme, lexeme-form, and learning-item IDs plus lane/rank and
  signed content/projection policy versions are durable identity. Display lemma
  and surface, POS, required resolved Russian sense gloss, definitive lexical
  register, authoritative full-paradigm consonant-gradation assessment, and
  concrete target-form register are hydrated from shared inventory. The
  assessment's status must agree with its Boolean KPT projection. Production
  supply and repair entry points use the same centralized current content-policy
  version.

- `P13`: Anchor preparation deterministically chooses an unused configured
  single-word `seed_lemmas` entry, expanding through the structured topic-seed
  schema only when those configured candidates are exhausted. `seed_vector` is
  prompt context and never enters the raw fallback-lemma pool.

- `P14`: Lemma type, generated forms, and form validation are structured LLM
  outputs checkpointed on the stable pair/lane supply run. A succeeded
  checkpoint is replayed rather than called again within the same durable run.

- `P15`: Validated slot results must cover every projected slot exactly once,
  retain syncretic surfaces under distinct slot IDs, and keep the selected
  lemma/type identity. Publishable variants must exactly match the signed
  catalog's allowed key/register identity, surface shape, ordered component
  roles, and rare-form permission. The lexeme-level gradation result must match
  the signed lemma-type `assess_full_paradigm`/`not_applicable` policy before
  persistence. Terminal `not_applicable`/`defective`
  assessments persist without a fabricated surface; operational
  `generation_error` is rejected before lexical inventory writes. If an
  equivalent global lexeme already has a durable pair reservation, its first
  metadata and consonant-gradation evidence are reused; after a form/slot is
  published, its first realization/applicability is likewise reused without
  issuing a protected mutation. An anchor made
  unrealizable by terminal applicability receives durable rank failure/backoff
  and can be replaced by frontier policy rather than retried indefinitely.
  Before any lexical write, target preparation requires a strict exact
  `LemmaTypeOutput` checkpoint containing the required resolved Russian sense
  gloss and the final lexical register with evidence. The candidate register is
  not durable authority. Final `unknown` and `regional` registers, plus
  `general_spoken` or `informal` in `yki` mode, fail before stable publication.
  The checkpoint must agree with the proposed lexical identity and persisted
  register; the repository accepts no empty placeholder and strict-parses every
  complete checkpoint before reservation. Recovery reuses it rather than
  fabricating missing sense/register evidence. A later same-identity drift in
  any type-resolution field converges atomically on the checkpoint owned by the
  lowest immutable pair-lemma row ID; retry timestamps cannot change that
  winner. Incompatible canonical identity or register fails before a new pair
  rank is reserved.
  Korp evidence is acquired in one grouped lemma/surface request per corpus
  bundle. Outage/unavailable evidence falls back to catalog prior and does not
  block preparation.

- `P16`: Preparation freezes lexeme/form/pair-form/learning-item identities and
  priority evidence before card generation. The anchor pair rank is published
  only after its signed anchor item has validated active content.

- `P17`: The canonical runtime currently checkpoints first-publication metadata
  directly on the supply run and creates no prerequisite work rows. The V10
  prerequisite table/driver remains a stable reusable boundary for work that
  already has numeric lexical identity; any unexpected orphaned prerequisite
  kind is terminally diagnosed rather than deferred forever.

Direct tests:

- `tests/unit/test_lemma_form_catalog.py`;
- `tests/unit/test_form_frequency.py`;
- `tests/integration/test_form_frequency_integration.py`;
- `tests/integration/test_supply_runtime_integration.py`.

## 4. Card Work and Quality

- `P18`: `supply_card_work` is unique by stable pair/item/content-policy
  identity while active. Opaque custom IDs and request fingerprints derive
  only from numeric stable IDs, signed policy values, and attempt number.

- `P19`: Acquisition distinguishes newly owned, ready reuse, same-owner active,
  foreign-live, abandoned, and claimed-abandoned rows. Only a new or
  successfully claimed reservation grants execution authority.

- `P20`: Drivers transition work through CAS with `state_version`, maintain a
  heartbeat across provider awaits, check every CAS result, and make terminal
  completion/failure idempotent.

- `P21`: Generation and validation persist structured stage checkpoints. Local
  structural validation runs before the LLM quality decision. Every
  prompt-backed checkpoint carries the exact task/version/fingerprint/schema
  hash and is reusable only while that identity matches the active PromptSpec.
  A succeeded structured checkpoint is provider-neutral and remains replayable
  after a provider/transport configuration change. An unfinished or failed
  stage may perform new provider I/O only when its durable provider and
  requested transport still match the active executor; drift fails closed
  instead of overwriting the original attempt's provenance.
  Codex generation and validation are separate fresh provider attempts and
  never share thread history. Only accepted content may finalize.

- `P22`: Finalization revalidates signed lemma/form/slot identity, saves a
  work-owned candidate card version, activates it atomically, publishes an
  anchor/frontier if applicable, marks card work saved, and satisfies matching
  demand. Card provenance records both generation and validation PromptSpec
  fingerprints; a missing or stale identity fails before candidate persistence.

- `P23`: Quality rejection or target drift never activates content. An anchor
  preparation failure records bounded failure evidence only while its pair rank
  is still reserved. Subsequent dispatcher cycles resume that stable candidate;
  after the configured failure bound, planner action `replace` must bypass the
  prepared target and replace the unpublished lexeme at the same rank. Repair of
  an already-published item never mutates the published lexical identity.

- `P24`: Non-anchor form content is lazy. Only aggregate eligible form demand
  creates it; all frozen form items may exist in planned state without blocking
  the next anchor.

- `P24a`: Managed-user reconciliation cannot bypass restricted-user admission.
  The latest Telegram access classification and observed normalized username
  are persisted in the user settings. Startup recomputes the class from numeric
  selectors and that identity evidence before supply starts; unobserved handle
  state fails closed when an untrusted username selector could overlap. A denied
  known identity is durably distinct from an allowed restricted identity and
  prompts reconciliation that withdraws all of its requester sources. Generation
  outbox intent from a denied identity is discarded. For a restricted user,
  reconciliation renews a pending-form source only when that
  stable pair/item has a persisted admitted generation-trigger event, and
  contributes pair activation only after some trigger for that selected pair
  was admitted.
  Forwarding applies the same admission check, so ordinary generation intent
  queued before a trusted-to-restricted transition cannot advance the shared
  frontier or create a form-demand source. Admission-bound outbox identity is
  session-scoped; older evidence for the same stable target cannot authorize
  newly queued pre-classification intent. Cleanup/cancellation intent is still
  forwarded. Any ordinary scheduler source delivered before that transition is
  withdrawn immediately if it lacks current admission, even when another
  learner keeps the pair globally active; repair sources retain normal lease
  grace.
  Trusted users retain ordinary selected-pair and pending-form reconciliation.
  Repair of a presented or durably reserved item remains outside the
  novel-generation quota for either class and uses an item-scoped repair source,
  not pair-wide activation.

Direct tests:

- `tests/unit/test_prefetch_state_machine.py`;
- `tests/unit/test_prefetch_target_driver_boundaries.py`;
- `tests/unit/test_prefetch_work_cas.py`;
- `tests/integration/test_supply_card_work_integration.py`;
- `tests/integration/test_prefetch_quality_events.py`;
- `tests/integration/test_supply_runtime_integration.py`;
- `tests/integration/test_supply_outbox_integration.py::test_reconciliation_cannot_bypass_restricted_form_generation_admission`;
- `tests/integration/test_supply_outbox_integration.py::test_restricted_forwarding_discards_preclassification_generation_outbox`;
- `tests/integration/test_supply_outbox_integration.py::test_trusted_to_restricted_withdraws_stale_scheduler_source_without_pair_grace`;
- `tests/integration/test_supply_outbox_integration.py::test_denied_user_generation_is_discarded_and_existing_sources_are_withdrawn`;
- `tests/integration/test_supply_outbox_integration.py::test_restricted_repair_dispatches_without_enabling_proactive_pair_supply`.

## 5. Google Batch and Single Submit

- `P25`: Google card generation uses `BatchLLMCollector`; metadata and QA use
  explicit online calls. Every durable card-generation attempt contains exactly
  one request. Batch transport is a generation boundary, not a requirement that
  every stage use Vertex Batch.

- `P26`: Native Vertex JSONL uses the provider request envelope and an inlined
  exact strict response schema derived from the active PromptSpec output model.
  New submission verifies that PromptSpec's developer policy, canonical typed
  input, and output-schema hash before any GCS or Vertex I/O. GCS input/output
  URIs and the provider job name are durable in `prefetch_batch_jobs`; raw JSONL
  and provider bodies stay outside the service DB. Resume first verifies the
  durable stage's PromptSpec identity, then re-attests the reconstructed full
  request echo and exact strict output schema against the active PromptSpec
  before trusting output. Its final logical trace carries that same identity.

- `P27`: A batch row is created before submit. The submission callback records
  `vertex_job_name` and submitted state before any poll/resume work. Once a job
  name is recorded, that attempt resumes the exact job and cannot prepare or
  submit another.

- `P28`: Fingerprints, not line order, attribute results. A transient provider
  lookup, poll, or download failure and a live/unknown provider state preserve
  the paid job for recovery. A confirmed terminal provider failure, missing
  expected output (`BatchOutputMissingError`), or a full-line-count request-echo
  mismatch (`BatchEchoMismatchError`) is typed terminal evidence and
  terminalizes that attempt. A downloaded terminal output that cannot produce
  a strictly valid result raises
  `LLMBatchOutputUnparseableError`; its token-limit subtype is
  `LLMTokenLimitError`. These typed output errors terminalize the owning batch
  row and stage call instead of repeatedly polling the same immutable output or
  resubmitting within the same durable attempt. Any later generation is
  separate scheduler-owned work, not recovery of the terminal attempt.

- `P29`: Batch token usage is merged at most once per Vertex job across
  collector forks and re-downloads. GCS blobs remain until explicit operator
  cleanup after job/artifact checks.

Direct tests:

- `tests/unit/test_batch_collector.py`;
- `tests/unit/test_batch_job_tracking.py`;
- `tests/integration/test_prefetch_batch_recovery_integration.py`;
- `tests/integration/test_prefetch_recovery_download_integration.py`;
- `tests/integration/test_prefetch_batch_finalizing_integration.py`.

## 6. Recovery and Repair

- `P30`: Recovery is child-first: recorded provider jobs, stable prerequisite
  work, stable card work, then parent supply runs. A foreign live lease yields
  retry-later; an expired/released lease may be claimed through CAS. Default
  runtime, recovery, and repair owners include a process-instance namespace so
  a restarted process cannot impersonate a still-live predecessor lease.

- `P31`: `CancelledError` preserves domain/provider state. It is never rewritten
  as a quality failure, terminal job, or newly submitted attempt.

- `P32`: Recovery after candidate save or content activation finds the
  work-owned version, activates it if necessary, completes anchor publication,
  and terminalizes the same card work without another provider call.

- `P33`: A parent run completes only when all owned child work is terminal and
  successful; one failed child fails the parent. Runs with no durable child are
  failed as malformed recovery state rather than guessed from textual context.

- `P34`: Emergency quarantine preserves logical item identity, removes the
  current version from ready hydration, and recomputes an anchor frontier in the
  same shared transaction. Repair writes a validated new content version for
  the same item; learner SRS remains intact.

Direct tests:

- `tests/unit/test_service_repo_recovery.py`;
- `tests/integration/test_supply_card_recovery_integration.py`;
- `tests/integration/test_prefetch_lease_lifecycle_integration.py`;
- `tests/integration/test_prefetch_deleted_card_integration.py`;
- `tests/integration/test_session_orchestrator_integration.py`.

## 7. Observability and Architecture Guards

- `P35`: Stage calls and flow events carry numeric work linkage and copy a
  trace ID when trace persistence succeeds. Stage calls additionally carry
  prompt task/version/fingerprint/schema identity; raw provider payloads live
  only in the trace store. Live acceptance fails on missing required trace or
  PromptSpec evidence.

- `P36`: Scheduler/supply logs expose reason, stable identity, H/F, fairness,
  backlog/debt, stage/rank, availability, and actual domain outcome without
  learner content. At default `INFO`, failed/deferred work additionally exposes
  bounded quality/error diagnostics, generation/validation trace linkage, and
  the exact scheduled retry time; a normally returned domain failure must not
  be flattened to `completed`.

- `P37`: Production code contains no global shared presentation flag, shared-ID
  curriculum ordering, surface-only form identity, all-forms-before-next-lemma
  advancement, or globally sized unseen-card buffer.

Direct tests:

- `tests/unit/test_prefetch_observability.py`;
- `tests/integration/test_prefetch_observability_guard.py`;
- `tests/integration/test_llm_trace_capture.py`;
- `tests/unit/test_prefetch_architecture_guards.py`;
- `tests/unit/test_dead_code_guards.py`.

## 8. Live Acceptance

The provider-neutral live-acceptance scope covers anchor
publication/frontier advance, lazy form demand, and restart after local save
without another generation call. Current Codex run `20260826_163841_27243`
passed both rows together with the four deterministic grammar-card rows and the
two Codex hard-policy canaries. The six content service stores use schema 10,
the six shared-inventory stores use schema 11, every database reports
`PRAGMA integrity_check=ok`, all 20 content stage calls succeeded online, and
all six stores contain zero batch rows. This is success-path evidence for the
exact current Codex/two-note identity, not a different provider or failure-only
recovery branches.
Google has a separate explicitly approved nodeid proving resume of one recorded
Vertex job without duplicate submit; it was not run in the current session, so
external Google compatibility remains unclaimed. Korp has a grouped-surface
consistency canary. Exact approval, runner, artifacts, and budgets are governed
by the [live testing contract](live-testing.md).

## 9. Test Coverage Status

Direct coverage is listed beside each contract family in sections 1-7. The
complete offline supply surface is exercised by the unit and integration suites
named there, including production runtime wiring, durable Google batch
simulation, recovery, repair, observability, and architecture guards.

Known indirect or external coverage:

- Natural Finnish quality remains provider-side; offline tests prove structural
  and LLM validation ordering and persistence, not universal linguistic quality.
- Real Korp, Codex, and Vertex behavior is covered only by the explicitly
  approved live nodeids governed by the [live testing contract](live-testing.md).
- Multi-process SQLite behavior is sampled by cross-repository concurrency and
  lease tests; it is not an exhaustive scheduler/model-checking proof.

## 10. Stop Condition

Shared supply is closed when finite H/F-driven anchor work, aggregate lazy form
demand, stable-ID generation, quality/finalization, single-submit Google
recovery, quarantine/repair, and structured observability are green in the
direct suites above; production has no deferred compatibility executor; and
live acceptance is run only when explicitly requested.
