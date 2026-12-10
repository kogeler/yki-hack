# Progressive Word-Form Learning Cutover Ledger

> Historical execution record for the clean-slate cutover designed in
> [`01-research-and-design.md`](01-research-and-design.md) and sequenced in
> [`02-implementation-plan.md`](02-implementation-plan.md).
>
> This ledger is mutable only while that implementation plan is active. It is
> not a runtime contract. The six root contracts, executable code, and tests
> remain the current behavioral authority. Freeze this record when S00-S15 are
> terminal.
>
> Status: frozen after completed S00-S15 execution on 2026-08-23.

## 1. Ledger conventions

Target contract clauses remain `proposed` until their owning implementation,
normative contract update, and direct tests land together. Planned test anchors
may be renamed during implementation, but the owning session must record the
final nodeids here instead of silently dropping coverage.

Allowed contract/test states in this ledger are:

- `proposed`: approved design intent, not yet normative;
- `implemented`: code and normative contract clause have landed;
- `covered`: the planned direct test is present and green;
- `closed`: implementation, contract, and direct coverage are all complete.

An expected failing nodeid is temporary cutover debt, not a waiver. It must have
one cause, one introducing session, one closure session, and an explicit status.
Unlisted failures block a session handoff.

## 2. Target contract and acceptance map

| ID | Proposed target rule | Current contract clause(s) affected | Owning session | Planned normative contract | Planned direct test anchor | Contract status | Test status |
|----|----------------------|-------------------------------------|----------------|----------------------------|----------------------------|-----------------|-------------|
| WF01 | Shared content supply is reusable inventory and never stores per-user presentation progress. | `LF21`, `LF25`, `LF39`, `LF41`; `S2`, `S20`-`S25`; `P1`-`P6`, `P46` | S02 | `STORAGE_CONTRACT.md` shared inventory ownership and lifecycle | `tests/unit/test_db_shared_inventory.py`; `tests/integration/test_db_shared_inventory_integration.py` | implemented | covered |
| WF02 | Shared row IDs are identity only; a learner's curriculum position is owned by form/lemma state in the user DB. | `LF21`, `LF37`-`LF39`; `S1`, `S12`-`S14`, `S27`; `P6` | S11 | `LEARNER_FLOW_CONTRACT.md`, `STORAGE_CONTRACT.md` | `tests/integration/test_session_orchestrator_integration.py::test_shared_item_id_order_does_not_control_curriculum` | implemented | covered |
| WF03 | A stable grammatical slot is form identity, including two slots with the same normalized Finnish surface. | `LC15`, `LC17`, `LC46`; `S18`-`S20`; `P10`-`P14` | S04 | `LLM_CONTENT_CONTRACT.md`, `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/unit/test_form_frequency.py::test_syncretic_surface_marks_every_slot_ambiguous_and_keeps_both`; `tests/integration/test_form_frequency_integration.py::test_slot_safe_curriculum_publication_keeps_syncretic_forms` | implemented | covered |
| WF04 | A logical learning item is stable while card content is replaceable through versioned candidate/active/superseded/quarantined rows. | `S20`-`S24`, `S34`; `P46`-`P48` | S02 | `STORAGE_CONTRACT.md` item/content identity | `tests/unit/test_db_shared_inventory.py::test_active_card_version_swap_preserves_learning_item` | implemented | covered |
| WF05 | Pair rank, lexeme, anchor, learning-item IDs, and published form surfaces are immutable after publication. | `S17`-`S20`, `S23`-`S25`; `P8`-`P14`, `P47`-`P48` | S04 | `LLM_CONTENT_CONTRACT.md`, `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/integration/test_form_frequency_integration.py::test_refreshed_evidence_cannot_mutate_published_projection`; shared repository immutability tests | implemented | covered |
| WF06 | The catalog defines every slot once with `min_cefr`, stage, register, order, and anchor candidacy; lookup is cumulative and mode-filtered. | `LC35`, `LC44`, `LC46`-`LC47`; `S18`-`S19`; `P10` | S01 | `LLM_CONTENT_CONTRACT.md` catalog projection clauses | `tests/unit/test_lemma_form_catalog.py::test_required_cumulative_projection_counts` | implemented | covered |
| WF07 | Catalog content and each eligible projection have separate deterministic signatures covering every selection-relevant field. | `S19`; `P18`; indirectly `C33`-`C34` | S01 | `LLM_CONTENT_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/unit/test_lemma_form_catalog.py::test_projection_signature_covers_selection_dimensions` | implemented | covered |
| WF08 | Korp form evidence stores typed corpus metadata, lemma totals, complete grouped surface observations, and distinct observed/unavailable/error states. | `LC48`-`LC49`; `S16`; `P8`-`P9`; live Korp inventory in `LT2`/`LT3` | S03 | `LLM_CONTENT_CONTRACT.md`, `STORAGE_CONTRACT.md` | `tests/integration/test_form_frequency_integration.py`; official-shaped fixtures under `tests/fixtures/korp/` | implemented | covered |
| WF09 | Curated stages constrain ranking; `surface_only-word-v1` frequency reorders only within a signed projection and falls back honestly for zero, ambiguous, analytic, or unavailable evidence. | `LC35`, `LC42`-`LC49`; `P10`-`P14` | S04 | `LLM_CONTENT_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/unit/test_form_frequency.py`; `tests/integration/test_form_frequency_integration.py::test_priority_cache_is_partitioned_by_level_and_mode_projection` | implemented | covered |
| WF10 | Fresh shared storage is only canonical schema v7 and rejects every other version with wipe-required guidance. | `S2`, `S6`, `S16`-`S26`, `S33` | S02 | `STORAGE_CONTRACT.md` | `tests/unit/test_db_shared_inventory.py::test_shared_v7_bootstrap_and_old_version_rejection` | implemented | covered |
| WF11 | Fresh per-user storage is only canonical schema v4 with clocks, pair/lemma/form state, active decision state, and scheduler outbox; cursor/card progress tables do not exist. | `S1`, `S5`, `S10`-`S15`; `LF36`-`LF41` | S05 | `STORAGE_CONTRACT.md`, learner-state identity clauses in `LEARNER_FLOW_CONTRACT.md` | `tests/unit/test_db_migrations.py`; `tests/integration/test_db_user_repo_integration.py` | implemented | covered |
| WF12 | Fresh service storage is only canonical schema v8 and owns aggregate demand and stable supply work, never learner curriculum or raw provider payloads. | `S3`, `S7`, `S27`-`S32a`; `P15`-`P27`; `C1`, `C10`, `C18`-`C19` | S07 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md`, `OBSERVABILITY_CONTRACT.md` | `tests/unit/test_service_migrations.py`; `tests/unit/test_service_repo_work_items.py` | implemented | covered |
| WF13 | Per-user disclosure uses separate completed-activity, novel-presentation, phase, eligibility, and SRS clocks; polling and review interruptions do not advance novel phase. | `LF29`, `LF36`-`LF40`; `S12`-`S14` | S05 | `STORAGE_CONTRACT.md` user transaction semantics | `tests/integration/test_db_user_repo_integration.py::test_clocks_advance_only_on_their_owning_transitions` | implemented | covered |
| WF14 | One I/O-free deterministic scheduler chooses restore/retry, unanswered recovery, review, new-lemma anchor, known-lemma form, or no-ready content with a machine-readable reason. | `LF21`-`LF32`, `LF36`-`LF40`; `P6` | S06 | `LEARNER_FLOW_CONTRACT.md` scheduling policy | `tests/unit/test_learning_scheduler.py` | implemented | covered |
| WF15 | Form disclosure uses curated stage/maturity/activity/day gates, opens at most one stage per refresh, and persists at most one next pending form per lemma. | No direct current clause; current all-forms coverage is `P10`-`P14` | S06 | `LEARNER_FLOW_CONTRACT.md` disclosure policy | `tests/unit/test_form_disclosure.py` | implemented | covered |
| WF16 | Novel choice follows `NEW, NEW, NEW, FORM`, bounded debt, no avoidable consecutive known forms, and an eligibility/readiness-based starvation deadline; no-ready-new and hard-starvation cases are explicit guard exceptions. | `LF50`-`LF52`; no-ready demand in `P6` | S06 | `LEARNER_FLOW_CONTRACT.md` scheduling policy | `tests/unit/test_learning_scheduler.py::test_exact_three_new_lemmas_to_one_known_form_pattern`; anti-starvation/debt/guard-boundary cases in the same file | implemented | covered |
| WF17 | `H` is the maximum validated next-lemma demand; finite anchor target is `max(initial_bootstrap, H + ahead)` and never derives from `F`. | Replaces `S25`; `P4`-`P5`, `P14` | S08 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/unit/test_supply_frontier.py::test_anchor_target_never_uses_frontier`; `tests/integration/test_supply_frontier_concurrency.py::test_concurrent_hwm_max_and_out_of_order_frontier` | implemented | covered |
| WF18 | `F` is recomputed as contiguous published ranks with usable anchors and cannot jump a hole or remain falsely ready after quarantine. | Replaces `S25`; `P13`-`P14`, `P46`-`P49`; monotonicity portion of `C30` | S08 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/unit/test_supply_frontier.py::test_frontier_stops_at_first_hole`; `tests/integration/test_supply_frontier_concurrency.py::test_concurrent_hwm_max_and_out_of_order_frontier` | implemented | covered |
| WF19 | Non-anchor card content is lazy and generated only from aggregate eligible form demand; ready inventory satisfies demand without provider work. | `P4`-`P6`, `P13`-`P14`, `P46`; `S20`-`S25` | S08 | `PREFETCH_CONTRACT.md` supply policy | `tests/unit/test_supply_demand.py::test_demand_candidates_require_active_pair_and_respect_backoff`; `tests/integration/test_supply_outbox_integration.py::test_two_demand_sources_ready_short_circuit_and_one_source_cancel`; `tests/integration/test_supply_coordinator_integration.py::test_pair_deactivation_stops_new_dispatch_but_keeps_existing_work` | implemented | covered |
| WF20 | Demand is boolean/idempotent per opaque requester generation, supports withdrawal, and remains renewable while matching desired user state exists. | `S3`, `S27`-`S32`; no current demand contract | S07 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/unit/test_service_repo_work_items.py::test_two_requester_sources_and_single_aggregate_demand` | implemented | covered |
| WF21 | Cross-database learner effects use a transactional user outbox, at-least-once forwarding, and startup plus periodic full managed-user reconciliation; no distributed SQLite transaction or wake-dependent correctness is attempted. | `S15`, `S26`, `S35`; `P1`-`P4` | S08 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/integration/test_supply_outbox_integration.py`, including the no-manual-wake running-service case; `tests/unit/test_supply_demand.py::test_cross_database_coordinator_does_not_open_sql_transactions` | implemented | covered |
| WF22 | Durable provider work and fingerprints are keyed by numeric pair/lexeme/form/item IDs plus policy/signature versions, never raw lemma/surface target identity. | `P18`-`P19a`, `P25`-`P27`; `C13`, `C32`-`C35`; `S29`-`S31` | S09 | `PREFETCH_CONTRACT.md`, `OBSERVABILITY_CONTRACT.md`, `STORAGE_CONTRACT.md` | stable work/checkpoint/batch tests in the S09 verification record | implemented | covered |
| WF23 | Existing single-submit, recorded-job collection, CAS, lease, checkpoint, child-first recovery, and idempotent finalization guarantees survive the re-key. | `P15`-`P66`; `C3`, `C9`-`C17`, `C20`-`C37`; `S28`-`S35` | S09 | `PREFETCH_CONTRACT.md`, `OBSERVABILITY_CONTRACT.md` | 82 unit and 24 integration S09 tests, including every local-save crash window | implemented | covered |
| WF24 | One bounded `SharedSupplyService` owns startup/periodic reconciliation, outbox forwarding, durable dispatch, worker lifecycle, and shutdown; advancing `F` cannot self-feed work, and one resource-close failure cannot suppress the remaining cleanup. | `P1`-`P6c`, `P63`-`P64`; app lifecycle indirectly covered by `LF22`-`LF24` | S10 | `PREFETCH_CONTRACT.md`, operational configuration in `AGENTS.md` | `tests/unit/test_shutdown_behavior.py`; `tests/unit/test_prefetch_active_topic_sync.py`; S10 facade integration files | implemented | covered |
| WF25 | A decision is reserved before Telegram delivery and presentation is confirmed only after all messages send; restart replay is at-least-once display with exactly-once counters, and Telegram/network failures preserve the reserved decision instead of invoking structural emergency drop. | `LF19`, `LF23`-`LF28`, `LF37`-`LF42`; `S14` | S12 | `LEARNER_FLOW_CONTRACT.md`, `STORAGE_CONTRACT.md` | Telegram send fault-injection cases in `tests/integration/test_bot_conversation_integration.py` | implemented | covered |
| WF26 | Incorrect, duplicate-incorrect, and eventual-correct outcomes are independently idempotent per presentation cycle; anchor rank advances only after successful completion. | `LF9`, `LF27`-`LF28`, `LF32`, `LF39`-`LF40` | S11 | `LEARNER_FLOW_CONTRACT.md`, `STORAGE_CONTRACT.md` | `tests/integration/test_session_orchestrator_integration.py::test_wrong_duplicate_wrong_then_correct_is_exactly_once` | implemented | covered |
| WF27 | Foreground Telegram code performs no LLM/Korp/GCS/Vertex generation, and waiter polling changes no decision, phase, debt, or progress. | `LF22`-`LF24`; `P6` | S12 | `LEARNER_FLOW_CONTRACT.md`, `PREFETCH_CONTRACT.md` | waiter neutrality and no-legacy-top-up guards in `tests/integration/test_bot_conversation_integration.py` | implemented | covered |
| WF28 | Review commands use `first_presented_at` windows; ordinary lesson review ratios and SM-2 remain, while stats expose lemmas/forms/acquired/due counts. | `LF15`, `LF18a`, `LF29`-`LF35`, `LF40`; `S12a` | S12 | `LEARNER_FLOW_CONTRACT.md`, `STORAGE_CONTRACT.md` | review-window and stats cases in bot/user-repo integration tests | implemented | covered |
| WF29 | Reset withdraws the learner's central demand sources before deleting its DB/TTS cache; shared inventory and other users remain; reconciliation covers the crash window. | `LF18`; `S15`, `S26`; reset coverage under current bot tests | S12 | `LEARNER_FLOW_CONTRACT.md`, `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md` | `tests/integration/test_bot_commands_integration.py::TestResetCommand::test_reset_confirmed_deletes_personal_db_and_keeps_shared_inventory`; `tests/integration/test_supply_outbox_integration.py` | implemented | covered |
| WF30 | Repair validates replacement content then atomically swaps the active version under the same learning item; emergency quarantine keeps `F` truthful and learner SRS intact. | `S22`-`S24`, `S34`; `P47`-`P48`; `C15`, `C24` | S13 | `STORAGE_CONTRACT.md`, `PREFETCH_CONTRACT.md`, `OBSERVABILITY_CONTRACT.md` | `tests/integration/test_prefetch_deleted_card_integration.py` | implemented | covered |
| WF31 | Scheduler and supply decisions emit explainable telemetry without moving raw provider payloads into `service.sqlite`; trace linkage remains resolvable. | `S3`-`S4`, `S31`-`S32`; `C1`-`C14`, `C18`-`C28a` | S13 | `OBSERVABILITY_CONTRACT.md` | `tests/unit/test_prefetch_observability.py`; `tests/integration/test_prefetch_observability_guard.py`; scheduler telemetry tests | implemented | covered |
| WF32 | Executable legacy queue/cursor/global-presentation APIs and settings are absent and guarded against reintroduction. | `LF21`, `LF25`, `LF37`-`LF41`; `S12`-`S13`, `S20`-`S25`, `S27`; `P1`-`P6`, `P11`-`P14` | S13 | all affected root contracts | `tests/unit/test_prefetch_architecture_guards.py`; `tests/unit/test_dead_code_guards.py` | implemented | covered |
| WF33 | Fresh user/shared/service schemas pass integrity/foreign-key checks and the complete offline, lint, format, documentation, and contract-coverage gates with no open expected failures. | Stop conditions in all current non-live contracts | S14 | all affected root contracts and `AGENTS.md` | complete unit/integration suites, `make lint`, `make format-check` | implemented | covered |
| WF34 | The operator-approved paid/external acceptance covers grouped Korp surface evidence, stable supply demand/frontier, and local-save restart reuse through Codex before a separately approved production wipe. Google/Vertex and direct OpenAI remain explicitly prohibited and unclaimed for this plan. | `LT1`-`LT5a`, `LT7`-`LT31`; `LT6`/`LT32` retained as an unverified provider boundary | S15 | `LIVE_TEST_CONTRACT.md` plus final runtime contracts | post-review run `20260823_205010_30512`: canonical 10-nodeid Codex/Korp manifest and trace audit passed; section 6 records exact evidence | implemented | covered |

## 3. Provider recovery invariant handoff

The terminology and resource keys will change, but none of the current provider
recovery guarantees may disappear. This table assigns every current recovery
family to a cutover owner. The owning session must update clause names and test
nodeids only after equivalent stable-ID behavior exists.

| Recovery family | Current clauses | Owning session(s) | Required preservation / planned direct coverage | Status |
|-----------------|-----------------|-------------------|-----------------------------------------------|--------|
| Durable run/work states, active-resource uniqueness, CAS, terminal timestamps, and race convergence | `P15`-`P23a`; `C32`-`C36`; `S28`-`S29` | S07, S09 | service migration/repo state-machine tests and re-keyed supply work integration tests | implemented |
| Work/run/job leases, heartbeat, owner namespace, graceful release, TTL takeover | `P24`-`P24b`; `C30`, `C37` | S07, S09, S10 | service lease tests, supply work lease lifecycle tests, shutdown tests | implemented |
| Immutable execution context, provenance, and non-durable virtual selection state | `P25`-`P27`; `C31`, `C34`-`C35` | S09 | target-driver boundary, execution-context, checkpoint reconstruction, and restart tests | implemented |
| Vertex/GCS transport, schema inlining, fingerprint matching, echo mismatch, finish reason, pending ownership, usage dedupe | `P28`-`P36c`; `C3`, `C9`, `C13`, `C16` | S09 | batch collector, download retry, echo mismatch, trace replay, and usage-dedup tests | implemented |
| Durable submit registration, single-submit checkpoint boundary, terminal attempt handling, download retry, and echo-mismatch recovery | `P37`-`P43c`; `C17`, `C22`-`C23`, `C30` | S09 | batch tracking, checkpoint event, finalizing, download, and Google resume tests | implemented |
| Structural/LLM quality order, bounded validation attempts, accepted-content save ordering, typed duplicate semantics, and parent completion barrier | `P21`-`P23`, `P29`, `P32`-`P36`; `C8`-`C14` | S09, S13 | quality events, finalization, content activation, repair, and completion-barrier tests | implemented |
| Single-process dispatch isolation, startup recovery before reconciliation/dispatch, and cancellation preserving domain state | `P50`-`P53`; `C30` | S09, S10 | stable recovery, concurrent-start, queued-key, retry-later, cancellation, startup-order, and shutdown tests | implemented |
| Child-first recovery, foreign dependencies, retry-later propagation, pair deactivation, accepted-target fast track, bounded parallel evaluation, and cross-kind duplicate guards | `P54`-`P63`; `C15`, `C29`-`C31` | S09, S10 | recovery target/prerequisite work, bounded worker pool, finalizing, pair lifecycle, and dispatcher tests | implemented |
| Durable fenced metadata expansion and defer propagation through lemma type/forms/topic seeds/units | `P64`-`P66`; `C23`, `C25`-`C31` | S09, S10 | signed prerequisite work, stage-attempt, recorded-job collection, retry-later, and no-resubmit tests | implemented |
| Raw trace append-only storage, best-effort sink/helpers, provider call-kind emission, and service-to-trace linkage | `C1`-`C23`; `S4`, `S31`-`S32a` | S07, S09, S13 | trace migration/repo/sink, provider trace capture, event schema, linkage, and provider detection tests | implemented |

## 4. Baseline and cutover failure ledger

Baseline revision: `e98ac8a011714d290cfd78be75b7b4939f16e656` on branch
`main`, recorded 2026-08-23. The worktree contained only the operator's
uncommitted planning-record changes before S00; S00 made no runtime or root
contract change.

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | One third-party `google.genai` deprecation warning. |
| `.venv/bin/python -m pytest tests/unit -x -v` | 856 passed | 2026-08-23 | Two warnings: third-party `google.genai` deprecation and one pytest class-scoped-fixture deprecation. |
| `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` | 445 passed | 2026-08-23 | Sixteen repeated third-party `google.genai` deprecation warnings, one per worker. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 856 collected | 2026-08-23 | Collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 445 collected | 2026-08-23 | Collection succeeded. |

Pre-existing failures:

| Nodeid | Failure | Evidence | Status |
|--------|---------|----------|--------|
| — | None; the S00 unit and integration baseline is green. | Commands above | closed |

Expected cutover failures:

| Nodeid | Reason | Introduced by | Must close by | Status | Latest evidence |
|--------|--------|---------------|---------------|--------|-----------------|
| `tests/integration/test_prefetch_form_plan_integration.py` (historical 14 nodeids below) | Legacy buffer/form-plan behavior targeted storage and runtime removed by the stable inventory cutover. | S02; first fully enumerated in S04 | S13 | closed | Obsolete file removed; catalog projection, realization, frequency publication, prerequisite checkpoints, and stable card work are covered by current unit/integration suites. |
| `tests/integration/test_prefetch_topic_seeds_integration.py` (historical 13 nodeids below) | Legacy topic-seed/top-up behavior targeted queue/ranked-pool APIs removed by the stable supply cutover. | S02; first fully enumerated in S04 | S13 | closed | Obsolete file removed; production runtime anchor preparation, topic expansion checkpoints, Korp evidence, and frontier behavior are covered by current runtime/form-frequency/supply suites. |
| `tests/unit/test_batch_job_tracking.py` (historical 13 nodeids below) | Legacy checkpoint runtime used textual topic/mode and target identity. | S07 | S09 | closed | Replaced by 5 stable numeric echo/single-submit/resume/terminal/cancellation tests; the complete S09 closure scope is green. |
| `tests/unit/test_prefetch_work_cas.py` (historical 6 nodeids below) | Legacy work drivers used removed textual work APIs. | S07 | S09 | closed | Replaced by 4 stable prerequisite/card CAS, takeover, signature, and terminal-idempotency tests; green. |
| `tests/unit/test_prefetch_target_driver_boundaries.py` (historical 7 nodeids below) | Legacy driver fixtures created textual runs and targets. | S07 | S09 | closed | Replaced by 5 stable evaluated/terminal/finalization/quality/cancellation boundary tests; green. |
| `tests/unit/test_live_parallel_support.py::test_vertex_job_evidence_registrar_collects_persisted_jobs` | Live evidence helper seeded a textual service run. | S07 | S09 | closed | Registrar and fixture use canonical supply runs; exact nodeid and full 92-test closure scope are green. |

Historical exact nodeids introduced by the intentional clean-schema cutover.
All 54 historical entries below are closed or replaced. The exact list remains
only as an audit record of intentional intermediate clean-schema failures:

```text
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_avoids_current_lemma_form_duplicate
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_builds_forms_plan_before_learning_unit
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_persists_dynamic_form_plan_entries
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_uses_dedicated_lemma_type_and_forms_token_budgets
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_ensure_lemma_form_plan_persists_lemma_work_links_on_stage_calls
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_lemma_form_validation_logs_when_validator_changes_forms
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_lemma_form_quality_gate_rejects_pseudo_forms_before_db_write
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_lemma_form_quality_gate_rejects_topic_sense_misaligned_forms
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_existing_invalid_lemma_form_plan_is_revalidated_before_reuse
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_skips_lemma_when_form_api_fails
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_retries_on_quality_gate_failure
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_includes_full_failed_draft_for_non_chaining_llm
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_real_life_retry_prompt_resolves_register_conflict
tests/integration/test_prefetch_form_plan_integration.py::TestPrefetchBufferService::test_top_up_advances_rank_after_covering_all_form_slots
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_passes_korp_context_hints_to_prompt
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_survives_korp_outage_without_hints_or_cache
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_fallback_respects_next_rank_without_ranked_pool
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_uses_seed_vector_for_prompt_and_seed_lemmas_for_fallback
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_prefers_ranked_pool_and_form_plan
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_cycles_yki_subskills_by_rank
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_builds_ranked_pool_via_topic_seeds_and_caches_rejected_candidates
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_topic_seed_expansion_persists_transient_stage_calls
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_topic_seed_expansion_reuses_active_observability_run
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_topic_seed_generation_logs_debug_when_accepted_without_retry
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_topic_seed_generation_retries_when_validator_rejects_whole_batch
tests/integration/test_prefetch_topic_seeds_integration.py::TestPrefetchBufferService::test_top_up_uses_dedicated_topic_seeds_token_budget
tests/integration/test_prefetch_topic_seeds_integration.py::test_topic_seed_expansion_aborts_at_batch_boundary_on_ownership_loss
tests/unit/test_batch_job_tracking.py::test_execute_stage_checkpoint_persists_work_item_links_on_create_and_reuse
tests/unit/test_batch_job_tracking.py::test_resume_fail_with_alive_vertex_job_propagates_and_does_not_call_producer
tests/unit/test_batch_job_tracking.py::test_resume_fail_with_dead_vertex_job_allows_fresh_non_batch_retry
tests/unit/test_batch_job_tracking.py::test_resume_fail_with_unreachable_vertex_job_propagates
tests/unit/test_batch_job_tracking.py::test_resume_transient_fail_with_succeeded_vertex_job_defers
tests/unit/test_batch_job_tracking.py::test_missing_batch_job_row_is_backfilled_before_resume_success
tests/unit/test_batch_job_tracking.py::test_missing_batch_job_row_blocks_resume_when_backfill_fails
tests/unit/test_batch_job_tracking.py::test_resume_token_limit_terminalizes_attempt_and_expands_next_attempt_budget
tests/unit/test_batch_job_tracking.py::test_resume_unparseable_terminalizes_attempt_without_budget_bump
tests/unit/test_batch_job_tracking.py::test_succeeded_stage_call_with_corrupt_checkpoint_recovers_via_redownload
tests/unit/test_batch_job_tracking.py::test_pre_reconciled_resume_records_retry_metrics_with_clean_stats
tests/unit/test_batch_job_tracking.py::test_generic_resume_clears_stale_retry_stats
tests/unit/test_batch_job_tracking.py::test_terminal_run_clears_its_stage_token_budget_bumps
tests/unit/test_prefetch_work_cas.py::test_lemma_cas_loss_mid_plan_does_not_fail_row
tests/unit/test_prefetch_work_cas.py::test_lemma_cas_loss_after_resolve_yields_with_reread_state
tests/unit/test_prefetch_work_cas.py::test_lemma_drive_error_handler_survives_fail_storage_error
tests/unit/test_prefetch_work_cas.py::test_target_cas_loss_mid_generate_yields_without_failing_row
tests/unit/test_prefetch_work_cas.py::test_target_cas_loss_mid_validate_yields_without_failing_row
tests/unit/test_prefetch_work_cas.py::test_target_drive_error_handler_survives_fail_storage_error
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_evaluated_stops_at_accepted
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_evaluated_stops_at_terminal_reject
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_evaluated_stops_at_failure
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_evaluated_defers_on_retry_later
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_terminal_still_finalizes
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_terminal_is_default
tests/unit/test_prefetch_target_driver_boundaries.py::test_goal_evaluated_then_terminal_completes
tests/unit/test_live_parallel_support.py::test_vertex_job_evidence_registrar_collects_persisted_jobs
```

### S01 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_lemma_form_catalog.py tests/unit/test_corpus_profiles_weights.py tests/unit/test_prefetch_form_plan_normalization.py -x -v` | 42 passed | 2026-08-23 | Direct catalog, corpus-description, and projection coverage. |
| `.venv/bin/python -m pytest tests/integration/test_prefetch_form_plan_integration.py -x -v -n 16 --dist=load` | 14 passed | 2026-08-23 | Full impacted form-plan integration file after fixing one stale removed-API call. |
| `.venv/bin/python -m pytest tests/unit -x -v` | 870 passed | 2026-08-23 | One third-party `google.genai` deprecation warning. |
| `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` | 445 passed | 2026-08-23 | Sixteen repeated third-party warnings, one per worker. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Contract and documentation links resolve. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 870 collected | 2026-08-23 | Session handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 445 collected | 2026-08-23 | Session handoff collection succeeded. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S01 surface. |

### S02 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_db_migrations.py tests/unit/test_db_shared_pool.py -x -v` | 18 passed | 2026-08-23 | Canonical v7, identity, publication, content versions, H/F, quarantine, integrity, and unchanged v3 user bootstrap. |
| `.venv/bin/python -m pytest tests/integration/test_db_shared_pool_integration.py -x -v -n 16 --dist=load` | 5 passed | 2026-08-23 | Cross-instance UPSERT/reservation/activation and restart durability. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Root contract references and schema version agree. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 843 collected | 2026-08-23 | Handoff collection succeeded after replacing legacy shared-repository tests. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 442 collected | 2026-08-23 | Handoff collection succeeded after replacing the legacy shared integration file. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S02 surface. |

S02 intentionally leaves executable callers of the old `SharedPoolRepo` API for
their owning S04 and S08-S13 cutovers; S02 did not run those behavior files and
therefore introduced no observed failing nodeid to list as an accepted failure.
The full collections are green, and the final S14 gate remains responsible for
proving that no legacy caller or expected failure remains.

### S03 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/integration/test_korp_client_integration.py tests/integration/test_form_frequency_integration.py -x -v -n 16 --dist=load` | 33 passed | 2026-08-23 | Typed corpus info/count parsing, official-shaped fixtures, zero/unavailable/error, persistence, single-flight, cross-process convergence, and outage fallback. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | New LC48/LC49, S16, and P9a references are consistent. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 843 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 453 collected | 2026-08-23 | Handoff collection includes eleven new typed-evidence cases. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S03 surface. |

### S04 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_lemma_form_catalog.py tests/unit/test_prefetch_form_plan_normalization.py tests/unit/test_form_frequency.py tests/unit/test_prefetch_context_hints.py -x -v` | 54 passed | 2026-08-23 | Direct catalog artifact, syncretism, arithmetic, fallback, signature, typed hint, and non-additive corpus-score coverage. |
| `.venv/bin/python -m pytest tests/integration/test_form_frequency_integration.py -x -v -n 16 --dist=load` | 10 passed | 2026-08-23 | Typed evidence, stable slot publication, priority partitions, atomic ready anchor, prior-only outage, and immutable refresh coverage. |
| Plan-prescribed three-file integration command with `-x -v -n 16 --dist=load`, followed by the two legacy files without `-x` for complete enumeration | 10 passed, 27 expected legacy failures | 2026-08-23 | Every failing nodeid is listed in the open cutover ledger above. A sampled traceback reaches removed `SharedPoolRepo.shared_cards`; topic-seed failures reach removed `lemma_pool`/legacy storage. No new-path failure. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Activated LC46/LC48a/LC49a, S18-S19, and P10-P14 references are consistent. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 859 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 457 collected | 2026-08-23 | Handoff collection succeeded. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S04 surface. |

### S05 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_db_migrations.py tests/unit/test_db_manager_cleanup.py tests/unit/test_srs_sm2.py -x -v` | 34 passed | 2026-08-23 | Canonical v4 bootstrap/rejection, constraints/defaults, exact manager cleanup, and unchanged SM-2 arithmetic. |
| `.venv/bin/python -m pytest tests/integration/test_db_user_repo_integration.py tests/integration/test_db_shared_pool_integration.py::test_schedulable_candidates_are_hydrated_separately_from_user_state -x -v -n 16 --dist=load` | 13 passed | 2026-08-23 | Isolation, monotonic decision replay, confirmed-presentation insertion, wrong/correct replay, clock separation, anchor rank, pending-form CAS, outbox rollback, review windows, maturity/stats, reset/integrity, and separate shared hydration. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Canonical v4 and activated S1/S5/S12-S15 plus LF36-LF41 references are consistent. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 864 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 441 collected | 2026-08-23 | Handoff collection succeeded after replacing the legacy user-repository integration file. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S05 surface. |

S05 intentionally leaves executable session and Telegram callers of the removed
card/cursor `UserRepo` API for S11/S12. Their behavior scopes were not run in
this repository-only stage; the complete collections remain green and the
runtime cutover sessions own their replacement rather than a compatibility API.

### S06 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_form_disclosure.py tests/unit/test_learning_scheduler.py tests/unit/test_srs_sm2.py -x -v` | 46 passed | 2026-08-23 | Every normal/escape boundary, empty/one-form stages, restore/retry/unanswered precedence, review patterns, hard-overdue override, exact 3:1 sequence, debt, starvation, anti-consecutive-form rule, stable ties, and no-ready demand output. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Activated LF47-LF52 and the direct disclosure/scheduler test anchors. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 893 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 441 collected | 2026-08-23 | Handoff collection succeeded. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S06 surface. |

The pure policy modules import no repository or provider boundary. The same
snapshot, injected instant, and immutable policy produce the same typed decision
and tie evidence. S06 introduced no observed failing nodeid; the 27 open legacy
nodeids remain assigned to S13.

### S07 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_service_migrations.py tests/unit/test_service_repo_work_items.py tests/unit/test_service_repo_recovery.py tests/unit/test_service_repo_stage_events.py tests/unit/test_service_repo_llm_provider_state.py -x -v` | 53 passed | 2026-08-23 | Canonical V8, stable/no-raw schema, aggregate demand/source reconciliation, absence-before-expiry, dispatcher CAS, stable prerequisite/card work, cross-process uniqueness, ready short-circuit, leases, recovery rows, stage/trace linkage, and provider CAS. |
| Legacy impacted command over `test_batch_job_tracking.py`, `test_prefetch_work_cas.py`, `test_prefetch_target_driver_boundaries.py`, and `test_live_parallel_support.py` with `-v` and no fail-fast | 81 passed, 20 failed, 7 errors | 2026-08-23 | Every one of the 27 expected nodeids is listed in the open ledger. All stop at removed V7 textual run/work storage before exercising the S09 driver behavior; the V8 repository path is green. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Service V8, stable work, demand, dispatcher, and observability references are consistent. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 855 collected | 2026-08-23 | Handoff collection succeeded after replacing legacy service repository tests. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 441 collected | 2026-08-23 | Handoff collection succeeded. |
| Focused `ruff check` and `git diff --check` | passed | 2026-08-23 | No lint or whitespace errors in the S07 surface. |

S07 preserves the proven batch/stage/event/provider registry shapes while
changing their parent/work identity to numeric pair/lexeme/form/item keys. The
old driver-facing methods contain no compatibility schema and were intentionally
non-runnable until S09 converted all callers. At the S07 handoff there were 54
explicitly open cutover nodeids; S09 and S13 later closed every one.

### S08 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit/test_supply_demand.py tests/unit/test_supply_frontier.py tests/unit/test_supply_dispatcher.py -x -v` | 12 passed | 2026-08-23 | Opaque keys, active-pair demand filtering, no orchestration transaction, finite H-only target, exact contiguous F, lowest hole, backoff/replacement, exact lane weights, pair ordering/cap, empty-lane advancement, and lost-wake correctness. |
| `.venv/bin/python -m pytest tests/integration/test_supply_outbox_integration.py tests/integration/test_supply_frontier_concurrency.py tests/integration/test_supply_coordinator_integration.py -x -v -n 16 --dist=load` | 8 passed | 2026-08-23 | Crash before/after central apply, two requester sources, ready short-circuit, cancellation, all-disk reconciliation, concurrent HWM MAX, out-of-order F, poison replacement, persistent fairness, and deactivation/recovery boundaries. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Activated WF17-WF19/WF21 and S/P contract references resolve. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 867 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 449 collected | 2026-08-23 | Handoff collection succeeded. |
| Focused `ruff check`, `ruff format --check`, and `git diff --check` | passed | 2026-08-23 | No lint, format, or whitespace errors in the S08 surface. |

S08 added no compatibility path and did not touch the legacy runtime driver
families. At that handoff the same 54 exact cutover nodeids remained assigned
to S09/S13; both groups are now closed. No new unexplained failure,
live/provider call, or production mutation was accepted.

### S09 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| Prescribed six-file unit scope with `-x -v` | 82 passed | 2026-08-23 | Stable state machines, CAS/takeover, evaluated and terminal driver boundaries, opaque numeric batch echo, durable submit registration, resume/no-resubmit, provider terminal failure, and cancellation. |
| Prescribed six-file integration scope with `-x -v -n 16 --dist=load` | 24 passed | 2026-08-23 | Sequential/batch equivalence, cross-process convergence, checkpoint restart, every local finalization crash window, child-first parent barrier, transient/echo/terminal download outcomes, demand satisfaction, and lease fencing. |
| Former S07 impacted four-file unit scope with `-v` and no fail-fast | 92 passed | 2026-08-23 | All 27 S09-owned expected failures are closed by replacement stable-ID tests; the live evidence registrar now lists canonical supply runs. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Activated WF22-WF23 and refreshed stable work, batch, recovery, finalization, and observability anchors. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 851 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 409 collected | 2026-08-23 | Handoff collection succeeded. |
| Focused `ruff check`, `ruff format --check`, and `git diff --check` | passed | 2026-08-23 | No lint, format, or whitespace errors in the S09 surface. |

S09 introduced canonical `SupplyTarget`, stable prerequisite/card drivers,
structured sequential checkpoints, single-submit batch generation, child-first
recovery, and work-owned candidate content versions. No SQLite transaction spans
provider I/O. At the S09 handoff, the remaining 27 expected failures belonged
to the legacy shared-card/top-up suites; S13 later removed and replaced them.
S09 performed no live/provider or production action.

### S10 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| Prescribed four-file unit scope with `-x -v` | 46 passed | 2026-08-23 | Validated finite settings/env parsing, app construction/post-init, narrow HWM/form-demand methods, full-disk reconciliation, absence of pair tasks, and shutdown ordering/fencing. |
| Prescribed four-file integration scope with `-x -v -n 16 --dist=load` | 13 passed | 2026-08-23 | Strict startup order, concurrent-start convergence, one dispatcher plus bounded workers, pair deactivation, fairness, queued-key deduplication, retry throttling, sibling failure isolation, and cancellation without a second claim. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Activated WF24 and current `P1`-`P6c`/`P63`-`P64` plus `C30` lifecycle wording; environment names and contract anchors resolve. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 858 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 390 collected | 2026-08-23 | Handoff collection succeeded after replacing legacy lifecycle/parallel-driver cases with bounded-facade coverage. |
| Prescribed focused Ruff check, expanded touched-surface Ruff/format check, and `git diff --check` | passed | 2026-08-23 | No lint, format, or whitespace errors. |

S10 removed the runtime task-per-pair and global-buffer model. At that handoff,
a temporary legacy import/key and deferred content boundary remained assigned
to S12/S13; S13 later removed both and wired the production runtime adapter.
The 27 exact S13-owned legacy failures recorded then are now closed. No
live/provider or production action was performed in S10.

### S11 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| Prescribed scheduler/SM-2 unit scope with `-x -v` | 35 passed | 2026-08-23 | Restore/retry/unanswered precedence, review patterns, 3:1/debt/starvation, deterministic demands/ties, and unchanged SM-2 arithmetic. |
| Prescribed session integration scope with `-x -v -n 16 --dist=load` | 16 passed | 2026-08-23 | Reserve/confirm separation, first and recovered anchors, three anchors then form, mixed and review-only lapse semantics, fallback/debt, waiter demand, wrong replay/correct, restart on both sides of confirmation, stopped-session recovery, HWM, stable rank over row ID, syncretic slots, quarantine, and version repair without SRS loss. |
| User-repository, outbox, and shared-inventory adjacent scope with `-x -v -n 16 --dist=load` | 29 passed | 2026-08-23 | Repository transition invariants, cross-database demand replay, exact stable hydration, quarantine/frontier, and version swap remain green. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Stable-item learner/storage clauses and S11 direct test anchors resolve. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 858 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v -n 16 --dist=load` | 373 collected | 2026-08-23 | Handoff collection succeeded after replacing the legacy card-centric orchestrator suite. |
| Prescribed focused Ruff check, expanded touched-surface Ruff/format check, and `git diff --check` | passed | 2026-08-23 | No lint, format, or whitespace errors. |

S11 removes every cursor, global presentation flag, and shared-row-order read
from `SessionOrchestrator`. The bot handlers still call the old orchestration
surface and are intentionally owned by the immediately following S12 cutover;
the remaining 27 legacy supply-adapter failures stay assigned to S13. No
live/provider call or production action was performed.

### S12 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| Prescribed conversation/commands/session integration scope with `-x -v -n 16 --dist=load` | 64 passed | 2026-08-23 | Unified activation, three-send confirmation, partial-send/restart replay, outcome idempotency, review snapshots, waiter neutrality/cancellation, stop recovery, stats, allowlist/TTS aliases, and reset retention are green. |
| Prescribed bot-app/chunking/TTS unit scope with `-x -v` | 26 passed | 2026-08-23 | Runtime supply wiring, command menu, Telegram chunk/markup behavior, and per-user TTS caching remain green. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py -x -v` | 10 passed | 2026-08-23 | Updated learner/reset/stats clauses and direct test anchors resolve. |
| `.venv/bin/python -m pytest tests/unit --collect-only -v` | 858 collected | 2026-08-23 | Handoff collection succeeded. |
| `.venv/bin/python -m pytest tests/integration --collect-only -v` | 353 collected | 2026-08-23 | Handoff collection succeeded after replacing the legacy Telegram integration paths. |
| Prescribed focused Ruff check, expanded touched-surface Ruff/format check, and `git diff --check` | passed | 2026-08-23 | No lint, format, or whitespace errors. |

S12 removes Telegram's legacy shared-pool/top-up behavior. Full presentation is
confirmed only after the last configured send, stopped confirmed content is
recovered as a fresh unconfirmed reservation, and per-connection transaction
serialization prevents waiter/handler overlap on the reused learner SQLite
connection. Reset withdraws the learner requester before exact user-file/TTS
deletion and retains stable shared inventory. The remaining legacy adapter and
obsolete schema/API surface is owned by S13. No live/provider call or
production action was performed.

### S13 verification record

| Command | Result | Recorded UTC | Notes |
|---------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit -x -v` | 690 passed | 2026-08-23 | Full unit suite passed after the production runtime, repair/admin/telemetry, live infrastructure, and contract cutover; one third-party `google.genai` deprecation warning. |
| `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` | 174 passed | 2026-08-23 | Full integration suite passed; sixteen repeated third-party warnings, one per worker. |
| Expanded S13 unit scope (architecture/dead-code/observability/admin/docs plus service state and prompt guards) with `-x -v` | 128 passed | 2026-08-23 | Includes the final API/index naming cleanup and removal of the prompt compatibility alias. |
| Expanded S13 integration scope (repair/observability/quality/trace plus card work/recovery/batch download) with `-x -v -n 16 --dist=load` | 27 passed | 2026-08-23 | Identity-preserving repair, truthful frontier, trace linkage, local-save reuse, batch recovery, and renamed stable card-work paths are green. |
| Required S13 legacy `rg` command | 2 deliberate negative-guard hits | 2026-08-23 | `tests/unit/test_db_shared_inventory.py` names `topic_generation_progress` to prove that obsolete shared table is absent; `tests/unit/test_db_migrations.py` names `topic_card_pointer` to prove the obsolete user table is absent. No production/config/documentation hit. |

S13 closes WF30-WF32 and every remaining expected cutover failure. Production
uses `RuntimeSupplyAdapter`; there is no deferred executor, shared-pool/buffer
facade, old cursor/presentation API, prompt compatibility alias, or executable
legacy producer path. The historical failing nodeid block above is retained
only as an audit record. No live/provider or production action was performed.

### S14 verification record

| Command / audit | Result | Recorded UTC | Notes |
|-----------------|--------|--------------|-------|
| Fresh user/shared/service bootstrap plus `PRAGMA integrity_check`, `foreign_key_check`, and `foreign_keys` | v4/v7/v8; all `ok`; zero FK rows; FK enabled | 2026-08-23 | Temporary databases were removed automatically; no production database was opened or changed. |
| `.venv/bin/python -m pytest tests/unit -x -v` | 690 passed | 2026-08-23 | Final code after restoring the plan-required physical `shared_pool.sqlite` default; one third-party `google.genai` deprecation warning and no skips. |
| `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` | 174 passed | 2026-08-23 | Final code; sixteen repeated third-party warnings and no skips. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py tests/unit/test_timeout_inventory_contract.py -x -v` | 12 passed | 2026-08-23 | Settings/defaults, repository paths, contract anchors, commands, and timeout inventory agree with current code. |
| `make lint`; `make format-check`; `git diff --check` | passed; 163 files formatted; passed | 2026-08-23 | Final static and whitespace gates are clean. |
| `YKI_LLM_PROVIDER=codex .venv/bin/python -m pytest tests/live --collect-only -v` | 14 collected | 2026-08-23 | Eight Korp, three stable-supply, and three TTS nodeids collect without external calls. |
| Contract/behavior/cutover audit | passed | 2026-08-23 | All six contracts have `Test Coverage Status`; review, TTS, allowlist, and session behavior has direct unit/integration anchors; the unfinished-adapter/TODO scan is empty; all expected failures are closed. The only required S13 legacy-name hits remain two intentional table-absence guards. |

S14 corrected one documentation drift (`.env.example` now uses the runtime
Google model) and one implementation deviation found by rereading S02: the
physical default is again `shared_pool.sqlite`, while the setting and domain
API remain `YKI_SHARED_INVENTORY_DB_PATH` and `SharedInventoryRepo`. This keeps
the approved rollout path without reviving the deleted queue model.

The prepared rollout target resolution is:

- the current controller settings select Codex `gpt-5.6-sol`; the checked
  service-account metadata resolves Google project `<gcp-project-id>` and the
  auto-derived batch bucket `yki-batch-<gcp-project-id>-<hash>`;
- the deployment role mounts host `/opt/yki-hack/data` at container `/app/data`
  and the current `.env` has no storage-path override;
- the exact deployed user database directory is
  `/opt/yki-hack/data/users` (`/app/data/users` in the container). Immediately
  before wipe approval, a read-only host check must enumerate each `.sqlite`
  file and its exact `-wal`/`-shm` companions; no directory or glob is an
  approved deletion target;
- the shared-state deletion target is exactly
  `/opt/yki-hack/data/shared_pool.sqlite` plus only its exact `-wal` and `-shm`
  companions; the service-state target is exactly
  `/opt/yki-hack/data/service.sqlite` plus only its exact companions;
- `/opt/yki-hack/data/llm_trace.sqlite` and
  `/opt/yki-hack/data/llm_traces` are independent diagnostic history and are
  retained or archived by default. `/opt/yki-hack/data/tts_cache` is outside
  the architecture wipe unless separately approved;
- before deleting the service registry, the bot and all live controllers must
  be stopped and every non-terminal Vertex job must be enumerated and settled
  or individually approved for cancellation. Code rollback after the wipe
  requires another wipe or a schema-compatible forward fix; data rollback is
  unavailable unless the operator explicitly chooses an archive first.

The inventory host could not be queried from this environment: Ansible is not
installed and direct SSH stopped at host-key verification without changing the
known-hosts trust store. This caused no production access or mutation. The
mandatory pre-wipe read-only inventory remains recorded above and must succeed
before exact destructive targets can be presented for approval.

## 5. Cross-session acceptance ownership

| Acceptance area | Implementation owner | Contract activation owner | Closure evidence |
|-----------------|----------------------|---------------------------|------------------|
| Catalog projection, signatures, syncretic slots, and form evidence/ranking | S01-S04 | Same session as each behavior | catalog, form-normalization, Korp, form-frequency, and publication tests |
| Shared identity and canonical v7 schema | S02 | S02 | shared migration/repository unit and integration tests |
| User identity, disclosure clocks, pure scheduler, and canonical v4 schema | S05-S06 | Same session as each behavior | user repo transactions plus disclosure/scheduler unit tests |
| Service v8 demand/work identity and provider recovery | S07-S10 | Same session as each behavior | service schema/repo, outbox/frontier/dispatcher, recovery, lifecycle, and shutdown tests |
| Runtime presentation, answer, review, waiter, stats, and reset | S11-S12 | Same session as each behavior | session orchestrator and Telegram integration fault-injection tests |
| Repair, observability, admin surface, and legacy removal | S13 | S13 | repair/version swap, trace/event linkage, CLI, and architecture guard tests |
| Full internal consistency | S14 | S14 | complete offline suites, integrity checks, lint, format, docs, zero open ledger failures |
| Real provider evidence; remote deployment excluded by operator | S15 Codex/Korp approval | S15 | canonical live runner artifacts and observed budgets; no production mutation or smoke claimed |

## 6. Live acceptance record

S00 only reserved this scope. The operator later approved the exact canonical
Codex/Korp manifest and explicitly prohibited Google/Vertex and direct OpenAI
API access for the remainder of the plan. Historical S15 run
`20260823_161235_3891` first closed acceptance; after the independent review,
the same updated manifest was explicitly re-approved and revalidated as run
`20260823_205010_30512`, now the authoritative combined artifact.
Provider-neutral Codex coverage is not proof of the Google recorded-Vertex-job
invariant.

| Planned live acceptance | Provider | Current clauses affected | Planned nodeid / selector | Batch jobs | Online calls | Tokens | Duration | Approval/status |
|-------------------------|----------|--------------------------|---------------------------|-----------:|-------------:|-------:|---------:|-----------------|
| Korp lemma query grouped by `word`, with positive total, non-negative relative values, and a known surface | Korp HTTP | `LT2`, `LT3`, `LT7`, `LT15` | complete `tests/live/test_korp_client_live.py` (8 nodeids), including `test_live_korp_kauppa_surface_distribution_is_internally_consistent` | 0 | 0 LLM | 0 LLM | 8.46 s call time | passed in post-review canonical run; grouped canary 0.55 s |
| Eligible additional-form demand generates one stable logical item and active content version | Codex | `LT2`-`LT5a`, `LT8`-`LT10a`, `LT30` | `tests/live/test_prefetch_pipeline_live.py::test_live_supply_demand_generates_inventory_and_advances_frontier` | 0 | 7 | 157,793 total | 58.09 s | passed; zero retries/markers; `learning-unit-v1` identity |
| Anchor generation publishes the lowest hole and advances only a contiguous ready frontier | Codex | `LT2`-`LT5a`, `LT30` | combined in `test_live_supply_demand_generates_inventory_and_advances_frontier` | 0 | included above | included above | included above | passed in the same production-flow canary |
| Restart after local card save reuses active inventory without another text-generation request | Codex | `LT2`-`LT5a`, `LT8`-`LT10a`, `LT30` | `tests/live/test_prefetch_pipeline_live.py::test_live_supply_sequential_restart_reuses_saved_inventory` | 0 | 5; post-save regeneration delta 0 | 104,603 total | 41.96 s | passed; zero retries/markers; `learning-unit-v1` identity |
| Complete canonical Codex/Korp manifest | Codex + Korp HTTP | `LT1`-`LT5a`, `LT7`-`LT31` | `tests/live/provider_agnostic_non_tts_nodeids.txt` | 0 | 12 | 262,396 total | 110.12 s wall clock | 10 passed; 12 traces audited; `codex`/`gpt-5.6-sol`/`online`/`xhigh`; both isolated threads archived |
| Restart after recorded Vertex submission collects the same job without duplicate submit | Google only | `LT6`, `LT8`-`LT10a`, `LT16`-`LT32` | `tests/live/test_prefetch_pipeline_live.py::test_live_supply_vertex_restart_collects_recorded_job_without_resubmit` | unobserved | unobserved | unobserved | unobserved | not run: operator prohibited all Google/Vertex access; no acceptance claim |
| Prior-only publication during Korp outage | Provider-neutral offline boundary | linked content/storage/prefetch contracts | deterministic offline supply/runtime tests | N/A | N/A | N/A | N/A | live row dropped: induced outage adds no provider-faithful evidence |

## 7. S00 exit record

- Every approved architecture rule is assigned to an implementation session,
  future normative contract, and planned direct test family.
- All current provider recovery clauses are assigned across S07-S13.
- Root contracts remain unchanged and truthful for the current runtime.
- The baseline is green and has no pre-existing failures.
- The expected cutover failure ledger has zero open nodeids.
- No live test or production mutation was performed.

## 8. Independent post-completion review

The completed cutover was reread on 2026-08-23 as a zero-trust external review,
without relying on the session handoff claims above. The review followed stable
identity and transaction boundaries from Telegram through learner, shared, and
service storage; then followed supply ownership, recovery, Korp evidence,
structured LLM output, and shutdown/reset paths. Historical verification and
the approved S15 Codex/Korp artifacts remain unchanged rather than being
silently presented as new evidence.

Findings corrected during this review:

- made fresh SQLite bootstrap and shared publication/version operations atomic,
  serialized connection use, and compared persisted timestamps by instant;
- tightened stable inventory identity, Korp evidence fingerprints/corpus size,
  and cancellation-safe single-flight acquisition;
- fenced parent/card leases and recovery against stale owners, gave repair and
  runtime workers process-instance owner namespaces, and corrected a test that
  had attempted execution under a different owner from the reserved lease;
- made learner outcomes, counters, mode-plus-topic settings, review windows,
  suspension filtering, form debt, and active-pair deactivation transactional
  or fail-closed at their owning boundary;
- reconciled durable demand periodically, serialized reset withdrawal/deletion
  against reconciliation and shutdown, and added durable 60-second backoff for
  failed anchor/form supply so a rejected candidate cannot hot-loop provider
  work;
- preserved reserved lesson decisions across Telegram network failures,
  revalidated callback topic state, made reset reporting truthful under partial
  TTS cleanup, and made shutdown continue closing independent resources;
- centralized the content-policy version used by runtime generation and repair;
- made Codex missing-thread/publication failures produce clean terminal traces
  and archive every unpublished candidate thread best-effort;
- made structured unit QA fail closed: nonblank issues reject even beside
  `is_valid=true`, an unexplained `is_valid=false` receives a synthetic
  rejection issue, issue count is bounded to four, and correct learner feedback
  is normalized to empty auxiliary fields as its schema contract requires.

Final review verification:

| Command / audit | Result | Recorded UTC | Notes |
|-----------------|--------|--------------|-------|
| `.venv/bin/python -m pytest tests/unit -x -v` | 748 passed | 2026-08-23 | One third-party `google.genai` import deprecation warning; no failures or skips. Provider clients were exercised only through offline fakes/mocks. |
| `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` | 230 passed | 2026-08-23 | Sixteen repeated third-party import warnings; no failures or skips. Includes deterministic race, lease, reset, backoff, and contradictory-QA regressions. |
| `.venv/bin/python -m pytest tests/unit/test_documentation_consistency.py tests/unit/test_timeout_inventory_contract.py -x -v` | 12 passed | 2026-08-23 | Contract anchors, settings, paths, commands, and timeout inventory match the reviewed code. |
| `.venv/bin/ruff check src/ tests/`; `.venv/bin/ruff format --check src/ tests/`; `git diff --check` | passed; 165 files formatted; passed | 2026-08-23 | Final source/test lint, formatting, and patch whitespace gates are clean. |

This review performed no deployment, remote-host action, database wipe, or new
live test. It made no Google/Vertex or direct OpenAI API request. The historical
Codex/Korp live acceptance in section 6 was not rerun and is not claimed as
post-review execution evidence.

### Post-review Codex/Korp revalidation

After that offline review closed, the operator explicitly approved a fresh run
of every Korp nodeid and every provider-neutral LLM nodeid through Codex SDK,
while continuing to prohibit Google/Vertex and direct OpenAI. The live helper
was first updated for the reviewed durable failure backoff and centralized
content-policy identity. Its offline infrastructure guard passed 133 unit plus
one integration test.

Canonical run `20260823_205010_30512` then passed all 10 selected nodeids in
110.12 seconds: eight Korp rows and two stable-supply Codex rows. It made 12
Codex online calls using 262,396 total tokens, created zero batch jobs, recorded
zero token-limit/transient/missing-parsed retries, and produced 12 clean raw
traces attested as `codex` / `gpt-5.6-sol` / `online` / `xhigh`. Both isolated
Codex threads were archived. Persisted service evidence contained three
first-attempt QA acceptances, three saved `learning-unit-v1` card-work rows,
and no batch rows. No live controller remained afterward. No Google/Vertex,
direct OpenAI, TTS, Telegram, deployment, or production mutation was attempted.
