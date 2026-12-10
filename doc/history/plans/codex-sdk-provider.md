# Codex SDK Text Provider Implementation Plan

> Historical completed implementation record. See the [history index](../README.md); current
> behavior and commands are defined by the root contracts and runbooks.

## Goal

Add the official OpenAI Codex Python SDK as a third text-generation provider,
make it the runtime default with `gpt-5.6-sol`, reuse the machine's existing
Codex/ChatGPT login, and keep exactly one durable Codex thread identity for the
service across process restarts. Preserve the existing OpenAI Responses, Google
Vertex, structured-output, prefetch, tracing, and TTS paths.

## Confirmed SDK baseline

- Use the stable `openai-codex` package and its async API (`AsyncCodex`).
- Use the SDK-bundled pinned Codex runtime by default; do not point the adapter
  at the current OpenAI API key or require a new key.
- Reuse the existing local Codex authentication automatically.
- Start/resume a non-ephemeral thread with model `gpt-5.6-sol`.
- Run turns with `output_schema=<Pydantic JSON schema>`, read
  `TurnResult.final_response`, and validate it through the requested Pydantic
  model before returning through `LLMClient`.
- Run the thread in read-only/deny-all mode because this provider is used only
  for text generation, not repository mutation or tool-driven work.

## Architecture and implementation steps

1. **Refresh the development environment and dependency floor versions.**
   - Delete the incompatible existing `.venv` as explicitly authorized.
   - Recreate `.venv` with the current system Python and install the project in
     editable development mode.
   - Update every direct runtime/dev dependency lower bound in `pyproject.toml`
     to the latest stable version visible on the package index, including
     `openai-codex`; allow the fresh install to resolve current transitive
     dependencies.
   - Record the new versions in `AGENTS.md` where the technology table is the
     project runbook source.

2. **Extend provider configuration and defaults.**
   - Add `codex` to the allowed provider set.
   - Change `DEFAULT_LLM_PROVIDER` to `codex`.
   - Change the default text model to `gpt-5.6-sol`; continue using
     `YKI_TEXT_MODEL` for both Codex and direct OpenAI text providers so the
     model remains operator-overridable without duplicating settings.
   - Update `.env.example`, README, startup logs, and runbook configuration
     tables to state that Codex needs an existing local login, while direct
     OpenAI/TTS still use `YKI_OPENAI_API_KEY`.

3. **Add durable singleton thread storage.**
   - Add a canonical `llm_provider_state` table to `service.sqlite`, keyed by
     provider and holding the durable thread ID plus timestamps.
   - Advance the service schema version and keep the repository's current
     wipe-required migration policy explicit.
   - Add typed `ServiceRepo` read and compare-and-set/upsert operations for the
     Codex thread ID so concurrent initializers converge on one stored winner.
   - Test fresh schema creation, incompatible-version rejection, persistence,
     replacement, and compare-and-set behavior.

4. **Implement the Codex `LLMClient` adapter.**
   - Put the adapter in a focused module rather than further expanding the
     existing OpenAI/Google client file.
   - Lazily initialize one long-lived `AsyncCodex` app-server connection and
     serialize all turns with an async lock because one service thread cannot
     execute unrelated turns concurrently.
   - On first use, read the stored thread ID. Resume it when present; when the
     SDK reports that it no longer exists, create a new non-ephemeral thread
     and atomically replace the stale ID in `service.sqlite`. When no ID is
     stored, create and persist one.
   - If a compare-and-set loses to another initializer, resume the winning
     stored thread and use it instead of creating a second active service
     identity.
   - Combine each call's system and user prompts into an explicit isolated turn
     envelope, constrain the final response with the schema, parse/validate
     JSON, and return the Codex turn ID as the protocol response identifier.
   - Preserve bounded transient retries, token-usage aggregation, trace capture,
     provider label `codex`, online transport labeling, response-chaining
     semantics through the shared persistent thread, and clean shutdown.
   - Treat the protocol's `max_tokens` as an application budget/trace value;
     the current Codex SDK turn API exposes JSON Schema and reasoning effort but
     no per-turn output-token cap. Do not pretend that an unsupported wire
     parameter is enforced.

5. **Wire the provider through the application and prefetch layers.**
   - Construct one shared `ServiceRepo` before building the LLM adapter and pass
     it to both the Codex client and `PrefetchBufferService`.
   - Keep Google-only batch collector creation unchanged; Codex uses the
     sequential provider-default/online path.
   - Map Codex provider-default and legacy `live` aliases to actual `online`
     transport in observability/checkpoint code.
   - Ensure shutdown ordering cannot use the service repository after it closes.

6. **Add focused offline coverage.**
   - Unit-test new defaults/validation and application factory wiring without
     launching the real SDK.
   - Unit-test the adapter with fake SDK/thread/store objects: new thread,
     persisted resume after simulated restart, missing-thread replacement,
     CAS race convergence, serialization, schema validation, tracing, usage,
     retries, and close.
   - Extend service migration/repository, provider-detection, transport, live
     infrastructure, and telemetry tests for `codex`.
   - Keep direct OpenAI and Google regression tests green after their dependency
     upgrades.

7. **Automate repeated operator/agent workflows in `Makefile`.**
   - Add an idempotent environment bootstrap target and a destructive
     `venv-recreate` target whose scope is exactly `.venv`.
   - Add a dependency-upgrade/bootstrap target that performs the editable dev
     install with upgraded dependencies.
   - Add focused Codex unit/integration targets and a Codex live acceptance
     target, with live setup centralized in a script/Make recipe rather than
     repeatedly hand-assembling long pytest commands.
   - Preserve the mandated verbose pytest flags and existing 16-worker
     integration behavior; document the targets in README/AGENTS.

8. **Update behavioral contracts and documentation.**
   - Update `LLM_CONTENT_CONTRACT.md` for the third provider, SDK auth,
     structured-output parsing, serialized persistent-thread semantics,
     unsupported per-turn hard token cap, and online transport.
   - Update `STORAGE_CONTRACT.md` for singleton provider state and the new
     service schema version.
   - Update `OBSERVABILITY_CONTRACT.md` where provider/transport identity is
     enumerated.
   - Update `LIVE_TEST_CONTRACT.md` so Codex can be selected explicitly and the
     canonical provider/core-session smoke is its acceptance nodeid; leave
     Google-only recovery requirements Google-only.

9. **Validate to completion.**
   - Run focused Codex, config, storage, app-wiring, observability, and live
     infrastructure tests first.
   - Run Ruff lint and format checks.
   - Run the complete offline unit suite, then the complete offline integration
     suite using the commands required by `AGENTS.md`.
   - Verify local Codex login through the SDK/runtime without exposing secrets.
   - Do not run any live test against the existing `google` or `openai`
     providers; their compatibility is validated offline only.
   - Ensure no duplicate live-test controller exists, then run the seven
     provider-agnostic nodeids collected from
     `tests/live/provider_agnostic_llm_nodeids.txt` through the universal
     `make live` runner with `LIVE_PROVIDER=codex` and one worker. Do not run the
     Google-only Vertex recovery/shared-batch or OpenAI-only TTS nodeids.
   - Keep provider identity out of the seven test bodies. Attest the selected
     provider from `llm_trace.sqlite` in shared pytest infrastructure and repeat
     the audit independently in the universal runner.
   - Inspect the live trace and persisted service rows after any failure before
     rerunning; report the final nodeid result and remaining provider-specific
   caveats.

10. **Deep-audit the complete live-test inventory.**
    - Collect all 19 nodeids and classify them as Korp-only, general text-provider,
      Google/Vertex-only, or OpenAI-audio/TTS-only.
    - Compare every fixture, factory, timeout, corpus profile, token setting,
      persistence assertion, and entrypoint with the application bootstrap and
      behavioral/storage/observability/live contracts.
    - Audit Google- and TTS-specific cases statically and offline, but do not
      send live traffic to those providers in this task.

11. **Remove test-only mirrors of production behavior.**
    - Delegate live LLM construction to the application provider factory.
    - Give live prefetch cases one shared builder backed by the application
      prefetch factory, with only an explicit buffer-size cost reduction allowed.
    - Move topic seeds through real production checkpoint/quality/Korp enrichment
      and move morphology gold cases through the real durable top-up pipeline.
    - Remove synthetic Korp frequencies and the test-only lemma-type retry/cache
      path from live acceptance.

12. **Make evidence collection complete and falsifiable.**
    - Replace bounded sequential run-ID probing with a repository list operation
      so gaps and IDs above 199 cannot hide failed runs or orphaned jobs.
    - Scope terminal waiter decisions to the requested topic/mode.
    - Keep production singleton-thread semantics unchanged, but give each Codex
      live nodeid its own isolated temporary thread/store and archive that thread
      in fixture teardown.
    - Extend the independent audit to require exactly one distinct archived
      thread per Codex live nodeid, with no reuse between nodeids.

13. **Correct the provider acceptance matrix and executable guards.**
    - Define the 14-node default Codex non-TTS scope as seven Korp plus seven
      general text-provider nodeids; keep two Google-only and three TTS nodeids
      outside this run.
    - Add AST/unit guards preventing direct LLM calls, concrete-provider checks,
      duplicated provider construction, synthetic enrichment, and direct
      `PrefetchBufferService` construction in live tests.
    - Keep `make live` provider/subset neutral; thread lifecycle stays entirely
      in shared live infrastructure, outside provider-agnostic test bodies.

14. **Revalidate offline and then live through Codex only.**
    - Run Ruff and the complete unit/integration suites after audit fixes.
    - Launch exactly one universal `make live` invocation selecting all 14
      applicable non-TTS nodeids with `LIVE_PROVIDER=codex` and one worker.
    - Inspect pytest status, per-node token artifacts, service DB flow events,
      raw traces, provider/model/transport attestation, and per-nodeid thread
      isolation/cleanup evidence.
    - If a genuine code/test defect is fixed, rerun the same 14-node scope; do
      not narrow it and do not run Google, direct OpenAI text, or TTS live calls.

15. **Split and attest provider-specific reasoning effort.**
    - Replace the ambiguous generic and topic-seed environment variables with
      one strictly validated setting per text provider.
    - Default Codex and direct OpenAI `gpt-5.6-sol` to `xhigh`; use Google's
      closest supported Gemini 2.5 Pro value, `high`.
    - Enforce the documented/local-SDK value sets both at settings load and at
      concrete provider call boundaries, including Vertex Batch payloads.
    - Extend the universal trace audit with optional raw-payload effort
      attestation and rerun the same seven provider-agnostic LLM nodeids through
      Codex only.

## Acceptance criteria

- A clean install requires no text-generation API key when the default Codex
  provider is used and the machine is already logged into Codex.
- The service persists one Codex thread ID, resumes it after adapter/process
  restart, and replaces it only when the SDK confirms that it is missing.
- Every Codex generation returns the requested Pydantic type through the
  existing `LLMClient` protocol and records a normal `provider=codex`,
  `transport_actual=online` trace.
- Existing direct OpenAI, Google Vertex/Batch, TTS, storage, and recovery
  behavior remains covered and green offline.
- The full offline suites, formatting/lint checks, and the selected maximal
  Codex live flow are green.

## Completion record (2026-08-23)

- Recreated `.venv` with Python 3.14.4, upgraded direct dependency floors, ran
  eager transitive resolution, and confirmed `pip check` is clean.
- Added the Codex adapter, strict structured-output schemas, V7 durable provider
  state, runtime wiring, tests, contracts, and reusable Make/script workflows.
- Initial offline acceptance: Ruff green, 828 unit tests passed, and 446
  integration tests passed. The final counts after the live-infrastructure
  follow-up are recorded below.
- The first Codex-only live attempt exposed the provider's strict JSON Schema
  requirement and was used to add strict schema normalization. No Google or
  direct OpenAI live test was run.
- Initial single-node Codex acceptance passed:
  `test_live_prefetch_top_up_generates_cards_and_session_activates` completed in
  53.31 seconds with 8 online requests, 0 batch jobs, 0 API/JSON/token-limit
  retries, one persisted Codex thread ID, 8 error-free raw traces, and a lesson
  card generated, activated, answered, and marked presented.
- Follow-up acceptance made the seven general text-provider nodeids fully
  provider-agnostic and moved provider identity checks into shared
  infrastructure. Their Codex run passed all seven in 295.90 seconds with 48
  online requests, 0 batch jobs, 2,896,678 total tokens, zero retry counters,
  and one persisted Codex thread ID. Both the fixture teardown attestation and
  the independent runner audit verified from `llm_trace.sqlite` that all 48
  traces used `codex` / `gpt-5.6-sol` / `online`, with no errors or missing raw
  traces. The three OpenAI TTS nodeids were inspected, confirmed audio-only,
  and deliberately not run.
- The deep live audit removed plain-string, missing-slot, positional, and
  target-less lemma-form plan compatibility. Every accepted LLM plan now has a
  real generated form for every catalog target; `omitted_slot_ids` remains
  diagnostic and never satisfies the gate. The production database is expected
  to start fresh at schema V7.
- Final offline acceptance: Ruff lint/format green, 834 unit tests passed, 446
  integration tests passed, `pip check` clean, shell runner syntax valid, and
  `git diff --check` clean.
- Final Codex-only non-TTS acceptance used one universal `make live` invocation
  for all 14 applicable nodeids (seven Korp plus seven general text-provider
  nodeids): 14 passed in 750.25 seconds. Its independent DB audit verified 66
  error-free raw traces, provider/model/actual transport
  `codex`/`gpt-5.6-sol`/`online`, zero retry counters, seven distinct LLM-test
  thread IDs, and successful archival of all seven. No Google, direct OpenAI,
  TTS, or Telegram live test was run.
- Provider-specific effort follow-up replaced the generic configuration with
  Codex/OpenAI/Google settings and strict adapter validation. The first
  seven-node `xhigh` run passed pytest but the new raw-trace audit exposed two
  feedback calls still using a test-hardcoded generic `high`; that live wiring
  was replaced by the production session constructor. The complete seven-node
  rerun then passed in 983.49 seconds. Its independent audit verified 66
  error-free `codex` / `gpt-5.6-sol` / `online` traces, every request at
  `xhigh`, seven distinct thread IDs, and seven successful archives. No Google,
  direct OpenAI, or TTS live traffic was sent.
