# Agent handbook

> This document is the detailed operational handbook for AI agents (Codex,
> Claude, etc.) and the human operator. Repository-wide mandatory instructions
> remain in the root [`AGENTS.md`](../../AGENTS.md).
> Agent <-> human operator communication language: **Russian**.
> Code comments language: **English**.
> Project documentation language: **English**.

---

## Table of Contents

1. [Contract Map](#1-contract-map)
2. [Project Summary](#2-project-summary)
3. [Technology Stack](#3-technology-stack)
4. [Project Structure](#4-project-structure)
5. [Configuration](#5-configuration)
6. [Environment Setup](#6-environment-setup)
7. [Offline Tests and Linting](#7-offline-tests-and-linting)
8. [Live Test Runbook](#8-live-test-runbook)
9. [Run the Bot](#9-run-the-bot)
10. [Telegram Commands](#10-telegram-commands)
11. [Debug and Management Commands](#11-debug-and-management-commands)
12. [Test Structure and Naming](#12-test-structure-and-naming)
13. [Operational Notes](#13-operational-notes)
14. [Language Requirements](#14-language-requirements)
15. [Ansible Deployment](#15-ansible-deployment)
16. [Timeout Inventory](#16-timeout-inventory)

---

## 1. Contract Map

The root `AGENTS.md` is the minimal agent entrypoint; this handbook is the
detailed operational reference. Stable behavioral, storage, provider, and
acceptance boundaries live in dedicated contract files.
When changing behavior covered by a contract, update the relevant contract and
tests in the same change.

Coverage note: the contracts do not claim a one-test-per-clause matrix. Each
has a "Test Coverage Status" section that separates direct test anchors from
indirect coverage and known gaps; `doc/contracts/observability.md` additionally
lists direct tests beside each evidence family.

| Contract | Scope |
|----------|-------|
| [Learner-flow contract](../contracts/learner-flow.md) | Telegram/session behavior, learning-unit phases, lesson/review flow, SRS, reset, TTS. |
| [LLM-content contract](../contracts/llm-content.md) | LLM provider boundary, structured schemas, prompts, content quality gates, topic seeds, lemma forms. |
| [Storage contract](../contracts/storage.md) | SQLite ownership, fresh-schema bootstrap, shared-inventory lifecycle, per-user/shared/service DB invariants. |
| [Shared-supply contract](../contracts/shared-supply.md) | Background shared supply, durable work state, Google Batch, quality/finalization, recovery. |
| [Observability contract](../contracts/observability.md) | `llm_trace` + `service.sqlite` trace/event linkage and observability stop condition. |
| [Live-testing contract](../contracts/live-testing.md) | Live-test acceptance tiers, provider environment rules, duplicate-process safety, rerun policy. |
| [Prompt-evaluation contract](../contracts/prompt-evaluation.md) | Prompt inventory, offline graders, Finnish/Russian review axes, sampling, and prompt-change acceptance evidence. |
| [Decision index](../design/decisions/README.md) | Architecture decisions for Codex lifecycle, lexical identity, established learner-flow compatibility, and fresh-schema cutover. |
| [Prompt-system rollout](../runbooks/prompt-system-rollout.md) | Prompt/catalog change checklist and operator-only fresh-schema rollout/rollback safeguards. |

Agent routing guide:

- working on Telegram commands, lesson/review state, SRS, reset, or TTS: start
  with `doc/contracts/learner-flow.md`;
- working on prompts, schemas, provider clients, token limits, morphology, topic
  seeds, or quality gates: start with `doc/contracts/llm-content.md`,
  `doc/contracts/prompt-evaluation.md`, and the applicable prompt-system ADR;
- working on DB files, schema bootstrap, shared inventory, quarantine/repair, Korp evidence,
  or user isolation: start with `doc/contracts/storage.md`;
- working on background generation, work-item state machines, batch jobs,
  request fingerprints, leases, recovery, or duplicate-submit prevention: start
  with `doc/contracts/shared-supply.md`;
- working on trace files, `trace_id` linkage, flow events, raw payload storage,
  or observability review closure: start with `doc/contracts/observability.md`;
- working on `tests/live`, real provider runs, Vertex cleanup, artifact
  collection, or live rerun decisions: start with `doc/contracts/live-testing.md`.

Not extracted as contracts: repository map, dependency list, environment
variables, local command snippets, debug SQL, and timeout inventory. These are
operational references. This file keeps the high-signal runbook entries and the
checked timeout inventory; runtime values still remain authoritative in
code/default modules.

---

## 2. Project Summary

A Telegram bot for teaching Finnish to a Russian-speaking learner from A0 toward
functional everyday Finnish and/or preparation for the YKI exam.

Core product requirements:

- target audience: one Russian-speaking learner or a small allowlisted group;
- modes: `yki` for practical standard Finnish and `real_life` for
  context-appropriate everyday Finnish;
- LLM backend: official Codex Python SDK with the local Codex login by default;
  direct OpenAI Responses and Google Gemini through Vertex remain optional;
- no Assistants API;
- isolated per-user SQLite storage;
- no unsolicited lessons;
- context-first teaching through the established bilingual 2-3-turn
  mini-dialogue, a learner-selected standard/advanced Russian grammar note (or
  no note), and one retrieval exercise;
- corpus-aware form ordering through Kielipankki Korp.

The learner-facing flow and pedagogical model are contractual in
[learner-flow contract](../contracts/learner-flow.md).

---

## 3. Technology Stack

| Component | Technology | Version |
|-----------|------------|---------|
| Language | Python | >= 3.11 |
| Telegram SDK | python-telegram-bot[ext] | >= 22.8 |
| OpenAI API | openai | >= 3.3.1 |
| Codex SDK | openai-codex | == 0.147.0 |
| Google Batch API | google-genai | >= 2.19.0 |
| Google Cloud Storage | google-cloud-storage | >= 3.13.1 |
| Google auth | google-auth | >= 2.56.3 |
| OAuth transport | requests | >= 2.34.2 |
| Async DB | aiosqlite | >= 0.22.1 |
| HTTP client | httpx | >= 0.28.1 |
| Validation | pydantic | >= 2.13.4 |
| Configuration | pydantic-settings | >= 2.15.0 |
| YAML parsing | PyYAML | >= 6.0.3 |
| Testing | pytest + pytest-asyncio + pytest-xdist + pytest-cov | >= 9.1.1 / >= 1.4.0 / >= 3.8.0 / >= 7.1.0 |
| HTTP mocking | respx | >= 0.23.1 |
| Linter | ruff | >= 0.16.4 |

---

## 4. Project Structure

```text
yki-hack/
|-- AGENTS.md
|-- README.md
|-- doc/
|   |-- README.md
|   |-- agents/
|   |-- contracts/
|   |-- design/
|   |-- development/
|   |-- history/
|   |-- reference/
|   |-- runbooks/
|   `-- user/
|-- pyproject.toml
|-- Makefile
|-- ansible/
|   |-- inventory/
|   |-- roles/yki_hack/
|   |-- ansible.cfg
|   `-- deploy.yml
|-- content/
|   |-- lemma_form_catalog.yml
|   `-- themes.toml
|-- scripts/
|   |-- audit_live_traces.py
|   |-- run_live.sh
|   |-- vertex_batch_jobs.py
|   |-- vertex_list_models.py
|   `-- vertex_quota_stats.py
|-- src/yki/
|   |-- audio/
|   |-- bot/
|   |-- core/
|   |-- db/
|   |-- llm/
|   |-- korp/
|   |-- tools/
|   |-- adapters/
|   |-- config.py
|   |-- defaults.py
|   |-- prefetch_state.py
|   `-- __main__.py
`-- tests/
    |-- unit/
    |-- integration/
    `-- live/
```

High-signal module map:

- `src/yki/bot/`: Telegram application, handlers, conversation flow, keyboards, allowlist middleware.
- `src/yki/core/`: domain logic, session orchestration, learning policy and
  scheduling, staged form disclosure/ranking, unit quality, and the `prefetch/`
  package. Its
  `SharedSupplyService` facade owns one durable dispatcher and a bounded global
  worker pool; focused collaborators own demand, frontier planning, stable
  work, batch transport, recovery, and content generation.
- `src/yki/llm/`: Codex/OpenAI/Google provider clients, batch collector,
  schemas, prompts, trace sink, prompt inventory, and provider-free offline eval
  harness.
- `src/yki/db/`: per-user, shared-inventory, service, and trace repositories/migrations.
- `src/yki/adapters/fake.py`: deterministic test fakes.
- `content/themes.toml`: topic catalog.
- `content/lemma_form_catalog.yml`: source-backed v3 CEFR/lemma-type form-slot
  catalog; its implementation audit and optional human-gold promotion status
  are recorded in
  [lemma-form catalog review](../design/linguistics/lemma-form-catalog-v3-review.md).
- `ansible/`: one-host inventory, deployment playbook, `yki_hack` role, and its
  Podman-in-Podman Molecule scenario.

---

## 5. Configuration

All settings are loaded from `YKI_*` environment variables or `.env`. Runtime
defaults and shared constants are centralized in `src/yki/defaults.py`.

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `YKI_TELEGRAM_TOKEN` | str | `""` | Telegram bot token |
| `YKI_LLM_PROVIDER` | str | `"codex"` | Text LLM backend: `codex`, `google`, or `openai` |
| `YKI_OPENAI_API_KEY` | str | `""` | Full-bot TTS and direct OpenAI text key; unused by Codex text |
| `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH` | Path | `google-service-account.json` | Vertex service-account JSON key |
| `YKI_GOOGLE_VERTEX_LOCATION` | str | `"global"` | Vertex location for the OpenAI-compatible endpoint |
| `YKI_GOOGLE_TEXT_MODEL` | str | `"google/gemini-3.1-pro-preview"` | Vertex Gemini model id |
| `YKI_ALLOWED_USER_IDS` | list[Union[int, str]] | `[]` | Trusted positive Telegram user IDs and/or quoted `@username` handles |
| `YKI_UNTRUSTED_USER_IDS` | list[Union[int, str]] | `[]` | Independent access list whose matches receive the rolling generation quota |
| `YKI_UNTRUSTED_GENERATION_LIMIT_24H` | int | `5` | Admitted novel shared-supply triggers per restricted user in a rolling 24-hour window |
| `YKI_TEXT_MODEL` | str | `"gpt-5.6-sol"` | Codex/direct OpenAI text model id |
| `YKI_CODEX_HOME_DIR` | Path | `null` | Optional writable Codex runtime home for persisted threads/state |
| `YKI_STT_MODEL` | str | `"gpt-transcribe"` | Reserved model setting; no STT flow is currently implemented |
| `YKI_TTS_MODEL` | str | `"gpt-4o-mini-tts"` | Configured OpenAI Audio Speech model |
| `YKI_TTS_CACHE_DIR` | Path | `<project_root>/data/tts_cache` | TTS cache directory |
| `YKI_CODEX_REASONING_EFFORT` | str | `"xhigh"` | Codex effort: `none`, `minimal`, `low`, `medium`, `high`, or `xhigh` |
| `YKI_OPENAI_REASONING_EFFORT` | str | `"xhigh"` | Direct OpenAI `gpt-5.6-sol` effort: `none`, `low`, `medium`, `high`, `xhigh`, or `max` |
| `YKI_GOOGLE_REASONING_EFFORT` | str | `"high"` | Google Gemini effort: `low`, `medium`, or `high` |
| `YKI_FEEDBACK_MAX_OUTPUT_TOKENS` | int | `1024` | Feedback schema token limit |
| `YKI_TOPIC_SEEDS_MAX_OUTPUT_TOKENS` | int | `6144` | Topic-seeds token limit |
| `YKI_LEMMA_TYPE_MAX_OUTPUT_TOKENS` | int | `2048` | Lemma-type token limit |
| `YKI_LEMMA_FORMS_MAX_OUTPUT_TOKENS` | int | `8192` | Lemma-forms token limit |
| `YKI_PREFETCH_UNIT_MAX_OUTPUT_TOKENS` | int | `12288` | Unit-generation token limit |
| `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING` | int | `15360` | Token retry ceiling |
| `YKI_GOOGLE_BATCH_GCS_BUCKET` | str | `""` | Optional batch GCS bucket override |
| `YKI_GOOGLE_BATCH_POLL_INTERVAL_SEC` | float | `30.0` | Vertex batch poll interval |
| `YKI_INITIAL_ANCHOR_BOOTSTRAP_SIZE` | int | `6` | Finite initial anchor target per active pair |
| `YKI_ANCHOR_PREFETCH_AHEAD` | int | `3` | Anchor supply ahead of learner-requested H |
| `YKI_SUPPLY_WORKER_COUNT` | int | `2` | Global bounded supply worker count |
| `YKI_DB_DIR` | Path | `<project_root>/data/users` | Per-user DB directory |
| `YKI_LOCAL_DB_DIR` | Path | `null` | Optional local DB override |
| `YKI_SERVICE_DB_PATH` | Path | `<project_root>/data/service.sqlite` | Service DB path |
| `YKI_SHARED_INVENTORY_DB_PATH` | Path | `<project_root>/data/shared_pool.sqlite` | Shared-inventory DB path |
| `YKI_LLM_TRACE_DB_PATH` | Path | `<project_root>/data/llm_trace.sqlite` | Trace index DB path |
| `YKI_LLM_TRACE_DIR` | Path | `<project_root>/data/llm_traces` | Raw trace directory |
| `YKI_KORP_BASE_URL` | str | `"https://www.kielipankki.fi/korp/cgi-bin/korp/korp.cgi"` | Korp API URL |
| `YKI_KORP_FREQUENCY_STRATEGY` | str | `"count_with_fallback"` | Korp frequency strategy |
| `YKI_LOG_LEVEL` | str | `"INFO"` | Root logging level |
| `YKI_APP_LOG_LEVEL` | str | `"INFO"` | Internal `yki.*` logging level |

---

## 6. Environment Setup

From the checkout root:

```bash
make bootstrap
```

Use `make venv-recreate` to replace an incompatible `.venv`, and
`make deps-upgrade` to eagerly refresh direct and resolvable transitive
dependencies.

Create local env file when real tokens are needed:

```bash
cp .env.example .env
```

Fill at least:

```bash
YKI_TELEGRAM_TOKEN=...
YKI_ALLOWED_USER_IDS=[123456789,"@example_user"]
# Alternatively/additionally grant restricted access here; membership in the
# trusted list is not required.
YKI_UNTRUSTED_USER_IDS=["@example_guest"]
YKI_OPENAI_API_KEY=...
```

Codex text generation needs no API-key variable when this machine is already
logged in through Codex. Normal local runs leave `YKI_CODEX_HOME_DIR` unset and
reuse the ambient Codex home. When `yki_hack_codex_credentials_dir` is
non-empty, container deployment copies its `auth.json` into a private writable
home and injects that home's container path. The full bot always constructs its OpenAI
TTS service and therefore fails fast without
`YKI_OPENAI_API_KEY`. Add the Google service-account path only when selecting
the Google text provider.

Every direct OpenAI/Google structured call verifies its PromptSpec policy,
strict output schema, and canonical typed JSON input before provider I/O; both
configured text-model IDs must be non-blank. Direct OpenAI accepts only online
or provider-default transport and classifies Responses status/refusal/
incomplete outcomes. Google is stateless: metadata, QA, and feedback are
online, with SDK content-filter and exhausted-length parse exceptions mapped to
typed terminal outcomes, while card generation uses a durable one-card Batch
request with the exact strict schema. Confirmed terminal state, missing output,
or full request-echo mismatch terminalizes that durable attempt; transient
lookup/poll/download failure preserves it for recovery. Raw provider JSON, not
an SDK-coerced Pydantic object by itself, is the publication trust boundary.
Each direct prompt result trace owns the active PromptSpec identity; Google
resume writes only one completed or typed-terminal logical result trace.

Telegram usernames are matched case-insensitively against their current value.
Prefer numeric IDs for durable access control because usernames can be changed
or reassigned. The trusted and restricted lists are independent and their union
grants access; any restricted match wins. The last observed handle/class is
persisted for startup reconciliation; an existing DB without handle evidence
fails closed when an untrusted handle could overlap its trusted ID. Restricted
learners may use all ready shared cards and review, but after five admitted novel
generation triggers in a rolling 24-hour window (or the configured limit) later
triggers are deferred until enough events expire to put the active count below
the current limit. Saving topics for a trusted learner immediately activates the
finite proactive anchor bootstrap; topic selection alone does not activate
generation for a restricted learner. A formerly known user that no longer
matches either list is persisted as denied; its generation outbox is discarded
and its central demand is withdrawn without creating databases for unknown
denied traffic.

---

## 7. Offline Tests and Linting

Always run pytest with `-v`; do not use `-q` for agent work. Do not run offline
pytest in background. Use a foreground command with an explicit timeout in the
tool call.

Full integration and integration-file scopes use xdist with
`-n 16 --dist=load`. Unit-only scopes run without xdist; the combined coverage
targets intentionally distribute both directories. A single failing nodeid may
be rerun serially for diagnosis.

| Scenario | Command |
|----------|---------|
| Unit only | `.venv/bin/python -m pytest tests/unit -x -v` |
| Integration only | `.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` |
| Default offline run | `.venv/bin/python -m pytest tests/unit -x -v && .venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load` |
| Specific integration file | `.venv/bin/python -m pytest tests/integration/test_session_orchestrator_integration.py -x -v -n 16 --dist=load` |
| Coverage | `.venv/bin/python -m pytest tests/unit tests/integration -v -n 16 --dist=load --cov=yki --cov-branch --cov-report=term-missing` |
| Re-run one failure | `.venv/bin/python -m pytest tests/integration/test_session_orchestrator_integration.py::test_shared_item_id_order_does_not_control_curriculum -x -v --tb=short` |

Makefile shortcuts:

```bash
make test-unit
make test-integration
make test
make test-codex
make prompt-inventory
make prompt-eval-offline
make live LIVE_PROVIDER=codex LIVE_NODEIDS_FILE=tests/live/provider_agnostic_non_tts_nodeids.txt
make live LIVE_PROVIDER=codex LIVE_NODEIDS_FILE=tests/live/codex_all_llm_nodeids.txt
make coverage
make lint
make lint-fix
make format
make format-check
make check
make ansible-syntax
make ansible-check
make molecule-test
```

Useful direct lint commands:

```bash
.venv/bin/ruff check src/ tests/
.venv/bin/ruff format src/ tests/
```

Tests are autonomous: fake LLM/Korp adapters and `respx` mocks are used for
offline suites. Tests must import defaults from `src/yki/defaults.py`, not
hardcode runtime defaults.

---

## 8. Live Test Runbook

The live-test invariants are contractual in
[live-testing contract](../contracts/live-testing.md). This section keeps the local
command snippets referenced by that contract.

Pre-launch checklist:

1. Choose exact scope. If the user names files/functions/nodeids, run exactly those.
2. Use **D2** to terminate stale live-test controllers.
3. For Google live scopes only, use **D3** to cancel non-terminal Vertex Batch jobs.
4. Launch one background pytest controller and read `temp/live_latest.info`;
   its `RUN_ID` and `CACHE` fields identify the matching cache artifacts.
5. During monitoring, use **D4** with every log check.
6. After failure, collect artifacts with **D1** and inspect service DB events with **D6/D7** before reruns.

Canonical provider-neutral non-TTS acceptance through Codex (no OpenAI/Google
credentials or traffic):

```bash
make live \
  LIVE_PROVIDER=codex \
  LIVE_NODEIDS_FILE=tests/live/provider_agnostic_non_tts_nodeids.txt \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1 \
  LIVE_EXPECTED_MODEL=gpt-5.6-sol \
  LIVE_EXPECTED_TRANSPORT=online \
  LIVE_EXPECTED_REASONING_EFFORT=xhigh
```

Complete Codex text-LLM acceptance, including the deterministic grammar-note
matrix and the Codex-only lifecycle/injection canaries:

```bash
make live \
  LIVE_PROVIDER=codex \
  LIVE_NODEIDS_FILE=tests/live/codex_all_llm_nodeids.txt \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1 \
  LIVE_EXPECTED_MODEL=gpt-5.6-sol \
  LIVE_EXPECTED_TRANSPORT=online \
  LIVE_EXPECTED_REASONING_EFFORT=xhigh
```

This manifest collects the full supply rows, signed grammar-note matrix, and
Codex thread canaries. It deliberately omits standalone Korp-only, Google-only,
and OpenAI/TTS rows. The supply rows still use Korp through their production
pipeline.

The 2026-08-26 legacy-provider hardening session explicitly prohibits
Google/Vertex live execution. Its Google compatibility evidence is offline
only; external Gemini compatibility remains unclaimed until a later explicitly
approved Google live scope passes. Codex/Korp authorization is not transferable
to Google/Vertex or direct OpenAI.

`make live` is provider- and scope-neutral: it requires exactly one explicit
scope. `LIVE_NODEIDS` accepts a space-separated subset and `LIVE_NODEIDS_FILE`
accepts one selector per line. The provider-neutral command composes the Korp
checks, stable-supply LLM checks, and grammar-note card matrix. It runs them
serially, writes
`temp/live_latest.info`, and waits for
the background pytest controller's real exit status. Each LLM-backed Codex
nodeid gets a fresh isolated service store. Every provider attempt gets a fresh
thread, which production code must archive before returning; teardown performs
emergency cleanup only and still fails if production archival was missing.
The shared live infrastructure and external runner independently attest provider
identity, PromptSpec/schema/SDK/runtime identity, no-tool evidence, and
per-attempt thread isolation/cleanup from trace artifacts; the
runner can additionally attest the configured effort from every raw request by
setting `LIVE_EXPECTED_REASONING_EFFORT`. Test bodies do not inspect these
provider-specific details.

Codex-only fresh-attempt acceptance (content/feedback attribution, same-scope
concurrency, generator/validator isolation, injection data, and production
archival):

```bash
make live \
  LIVE_PROVIDER=codex \
  LIVE_NODEIDS_FILE=tests/live/codex_thread_scope_nodeids.txt \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1 \
  LIVE_EXPECTED_MODEL=gpt-5.6-sol \
  LIVE_EXPECTED_TRANSPORT=online \
  LIVE_EXPECTED_REASONING_EFFORT=xhigh
```

Explicit Google-text + OpenAI-TTS matrix run (not the default Codex scope):

```bash
# Parse secrets from .env WITHOUT sourcing it, and strip a trailing CR — a stray
# \r in the Telegram token silently breaks Bot API auth. Live tests read ONLY
# exported YKI_* (LT12/LT13), so every secret a nodeid needs must be exported here.
OPENAI_KEY="$(grep '^YKI_OPENAI_API_KEY=' .env | cut -d= -f2- | tr -d '\r')"
TG_TOKEN="$(grep '^YKI_TELEGRAM_TOKEN=' .env | cut -d= -f2- | tr -d '\r')"
TG_ALLOWED="$(sed -n 's/^YKI_ALLOWED_USER_IDS=//p' .env | tail -n 1 | tr -d '\r')"
TG_UNTRUSTED="$(sed -n 's/^YKI_UNTRUSTED_USER_IDS=//p' .env | tail -n 1 | tr -d '\r')"
TG_ALLOWED="${TG_ALLOWED:-[]}"
TG_UNTRUSTED="${TG_UNTRUSTED:-[]}"
test -n "$OPENAI_KEY" || { echo "missing YKI_OPENAI_API_KEY in .env"; exit 2; }
test -n "$TG_TOKEN"   || { echo "missing YKI_TELEGRAM_TOKEN in .env"; exit 2; }
TG_CHAT_ID="$(
  TG_ALLOWED="$TG_ALLOWED" TG_UNTRUSTED="$TG_UNTRUSTED" \
  .venv/bin/python -c \
    'import json, os; values = json.loads(os.environ["TG_ALLOWED"]) + json.loads(os.environ["TG_UNTRUSTED"]); print(next((v for v in values if type(v) is int and v > 0), ""))'
)"
test -n "$TG_CHAT_ID" || {
    echo "one Telegram access list must contain a numeric test chat id"
    exit 2
  }
YKI_OPENAI_API_KEY="$OPENAI_KEY" \
YKI_TELEGRAM_TOKEN="$TG_TOKEN" \
YKI_ALLOWED_USER_IDS="$TG_ALLOWED" \
YKI_UNTRUSTED_USER_IDS="$TG_UNTRUSTED" \
make live \
  LIVE_PROVIDER=google \
  LIVE_NODEIDS="tests/live/test_korp_client_live.py tests/live/test_prefetch_pipeline_live.py::test_live_supply_demand_generates_inventory_and_advances_frontier tests/live/test_prefetch_pipeline_live.py::test_live_supply_sequential_restart_reuses_saved_inventory tests/live/test_grammar_notes_live.py::test_live_grammar_note_advanced_templates_are_generated_and_persisted tests/live/test_prefetch_pipeline_live.py::test_live_supply_vertex_restart_collects_recorded_job_without_resubmit tests/live/test_tts_openai_live.py" \
  LIVE_WORKERS=auto \
  LIVE_REQUIRE_LLM_TRACES=1
```

This matrix deliberately excludes
`tests/live/test_codex_thread_scopes_live.py`: those two canaries fail closed
unless `LIVE_PROVIDER=codex` and belong to the separate Codex-only scope above.

The universal runner owns timestamped paths, duplicate-controller refusal,
background launch, `wait`, pytest exit propagation, and the independent trace
audit. Do not duplicate this launch machinery in ad hoc shell snippets.

Which secrets, and why (all read only from exported `YKI_*`):

- `LIVE_PROVIDER` — required by `make live` and exported to pytest as the explicit
  `YKI_LLM_PROVIDER`; provider-specific credentials remain caller-owned.
- `YKI_OPENAI_API_KEY` — required by the TTS nodeids in this particular matrix
  run. A missing key hard-fails those nodeids in setup (not a skip, LT13).
- `YKI_TELEGRAM_TOKEN` plus a numeric selector in either
  `YKI_ALLOWED_USER_IDS` or `YKI_UNTRUSTED_USER_IDS` — required by the real Telegram
  voice-delivery canary (`test_live_session_tts_delivers_voice_to_telegram`). Its
  fixtures **fail-setup, not skip**, when absent, so a full run without them
  reports a spurious failure. Either access list may supply the numeric ID;
  `@username` selectors authorize normal bot updates but cannot address a
  private test chat. This canary sends a real voice message to the first numeric
  ID (trusted-list order first) and deletes it — expect a real Telegram
  notification.
- `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH` — if absent in `.env`, keep the default
  `google-service-account.json` (LT12/LT15); do **not** export it empty.
- Non-`YKI_` env flags survive the live scrub (only `YKI_*` outside the allowlist
  are stripped), so any test-only toggle should be named without a `YKI_` prefix.

User-requested subset example through the same universal Make target:

```bash
make live \
  LIVE_PROVIDER=codex \
  LIVE_NODEIDS="tests/live/test_korp_client_live.py::test_live_query_hits_single_lemma_returns_positive tests/live/test_prefetch_pipeline_live.py::test_live_supply_demand_generates_inventory_and_advances_frontier" \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1 \
  LIVE_EXPECTED_MODEL=gpt-5.6-sol \
  LIVE_EXPECTED_TRANSPORT=online \
  LIVE_EXPECTED_REASONING_EFFORT=xhigh
```

### Monitoring a live run

Two background watchers plus the controller's own completion signal (based on the
2026-07-02 full-suite run):

1. **Hang / runaway / duplicate-controller watcher** — silent when healthy,
   alerts once on an anomaly, exits when the controller is gone. Key rules:
   - Count controllers excluding the bash wrapper:
     `pgrep -af '[p]ython -m pytest.*tests/live' | grep -v '/bin/bash' | grep -c .`.
     A naive `pkill -f 'pytest .*tests/live'` matches and kills its own
     `/bin/bash -c` wrapper (exit 144) — always use the `[p]ython … | grep -v
     /bin/bash` form.
   - For Google scopes only, tell a long test from a hang by **active Vertex
     jobs, not log silence**.
     Under `-n auto` worker DEBUG never reaches the controller log, so a healthy
     batch wait is silent for 20-40+ min. Silence + an active Vertex job
     (PENDING/QUEUED/RUNNING/CANCELLING) = normal (LT23); wait for hours.
   - For a Google scope, STUCK (LT24) = log stale >30 min AND 0 active Vertex jobs while the
     controller is alive. **Debounce it**: re-check after ~2 min. A brief
     inter-stage gap (non-batch korp/quality work between two batch submits)
     momentarily shows 0 active jobs and will false-trigger a single-sample check
     (observed this session).
   - A Codex/Korp scope must not inspect Vertex. Log silence alone is not a
     verified-stuck signal there; inspect the controller and preserved
     faulthandler/process evidence manually instead of applying the Google
     criterion.
   - RUNAWAY threshold scales with scope: full suite ~6-8 concurrent jobs is
     normal → alert on `>12`; a single serial nodeid has ≤1 active → alert on `>3`.
   - A watcher alert is a signal to **verify manually** (pgrep, `vertex_batch_jobs.py
     list`, per-window service DB), never to kill blindly.
2. **Failure alerter** — `tail -f "$LOG" | grep --line-buffered -E '\] FAILED|\]
   ERROR|LLM_TOKEN_LIMIT_HIT|LLM_TOKEN_LIMIT_RECOVERED|INTERNALERROR|echo format has likely changed'` —
   instant notification the moment a nodeid fails, a token-limit marker appears,
   or a full batch request-echo mismatch is diagnosed. A full-count mismatch is
   typed terminal evidence: it fails that durable attempt and must not re-poll
   or resubmit the same immutable output. Caveat: under
   `-n auto` worker-level records may not reach the controller log — treat the
   alerter as best-effort and rely on D1 artifacts for the authoritative signal.

### Acceptance criteria for a live run

- Chosen matrix scope green under its explicitly selected provider. TTS scopes
  need `YKI_OPENAI_API_KEY` (and Telegram credentials for delivery); default
  Codex text/Korp acceptance needs the existing local Codex login and no
  provider API key.
- No nodeid skipped for missing credentials in a scope that requires them.
- `temp/live_latest.info`, the live log, per-test token-usage
  (`.pytest_cache/yki_live/<run_id>/token_usage_per_test/`), and raw LLM traces
  present and interpretable.
- No `LLM_TOKEN_LIMIT_HIT` / `LLM_TOKEN_LIMIT_RECOVERED` marker and
  `token_limit_retries == 0` (LT29); no duplicate controller; no duplicate
  Vertex submit for one stage/attempt in a Google scope; no non-terminal Vertex
  jobs left after a Google scope. A Codex/Korp scope must not inspect or cancel
  Vertex and instead requires zero locally persisted batch rows (LT14/LT31).
- The per-nodeid usage artifacts are compared with the recorded observed
  baseline in `doc/contracts/live-testing.md`; refresh that baseline after an
  authoritative accepted rerun or a coverage change.
- On any failed/interrupted nodeid, check
  `.pytest_cache/yki_live/<run_id>/orphaned_vertex_jobs/` — it lists the Vertex
  jobs the failed case left behind (evidence for D3 cleanup, LT26).
- After the run ends and evidence is collected, clean up the accumulated GCS
  batch blobs per `LT19a` (`.venv/bin/python -m yki --cleanup-gcs`, only with
  the bot stopped and no non-terminal jobs — it deletes ALL blobs in the shared
  bucket). A partial deletion returns non-zero; preserve the output and re-list
  the bucket before declaring cleanup complete.

### Cost and duration planning

Current fixed-`xhigh` run `20260826_163841_27243` passed the complete eight-row
Codex text-LLM manifest in 434.37 s with 36 online requests and 493,640 total
tokens (480,346 input and 13,294 output), 80,128 cached input tokens, and 6,954
reasoning tokens. It attests 36 distinct production-archived threads, current
two-note PromptSpecs, six healthy shared-schema-v11 content databases, zero
batch jobs, and zero token/API/JSON/parse retries; its independent trace audit
exited zero. The four grammar rows account for 117,028 tokens and about 127.78 s
of calls. Exact per-nodeid figures, the preserved superseded 4/8 diagnostic run,
and preceding v10 baselines live in `doc/contracts/live-testing.md`.

A later live execution still requires new `LT16` approval; accepted run IDs are
evidence, not reusable authorization. The Google restart nodeid remains a separate boundary
with a hard persisted budget of one Vertex batch row and no duplicate submit; a
Codex baseline is not evidence for it. Korp nodeids use no LLM, and TTS usage is
accounted separately from text tokens.
Because live nodeids own independent domain data (LT30), a bug
confined to one nodeid can be re-validated by rerunning that nodeid alone instead
of paying for a full-suite rerun only when that narrower scope is explicitly
approved; otherwise rerun the unchanged approved scope (LT28).

### Diagnosing a failed nodeid

- Inspect the persisted `service.sqlite` first (LT27), before raw logs. An **empty
  per-case service DB** (schema present, 0 rows in `prefetch_runs`) means the test
  died BEFORE the pipeline persisted anything — a setup/parametrisation bug, not a
  batch/pipeline bug (this is exactly how the 2026-07-02 recovery `TypeError` was
  localised). A populated DB with a `submitted` stage_call points at the real
  crash/recovery stage.
- Under `-n auto`, xdist prints a failing nodeid's full traceback only in the
  session-end summary, not mid-run. The `--durations=0` block at session end lists
  every nodeid's wall-clock. For a still-running suite, read the service DB and
  `vertex_batch_jobs.py` rather than waiting for the traceback.

---

## 9. Run the Bot

```bash
.venv/bin/python -m yki
```

The bot starts in polling mode. Webhook mode requires further development.

---

## 10. Telegram Commands

Detailed behavior is contractual in
[learner-flow contract](../contracts/learner-flow.md).

| Command | Description | Implementation |
|---------|-------------|----------------|
| `/start` | Onboarding and allowlist check | `handlers.py:start_handler` |
| `/mode` | Choose YKI or real-life mode | `handlers.py:mode_handler` |
| `/topics` | Select topic categories/subtopics | `handlers.py:topics_handler` |
| `/lesson` | Start lesson session | `conversation.py:session_start` |
| `/session` | Backward-compatible `/lesson` alias | `conversation.py:session_start` |
| `/learn` | Backward-compatible `/lesson` alias | `conversation.py:session_start` |
| `/review` | Review cards created today (`/review_day` alias) | `conversation.py:review_start` |
| `/review_day` | Review cards created today | `conversation.py:review_start` |
| `/review_week` | Review cards created in last 7 days | `conversation.py:review_start` |
| `/review_month` | Review cards created in last 30 days | `conversation.py:review_start` |
| `/review_all` | Review all cards | `conversation.py:review_start` |
| `/tts_speed` | Choose TTS speed | `handlers.py:tts_speed_handler` |
| `/grammar_notes` | Choose off, standard, or advanced grammar notes | `handlers.py:grammar_notes_handler` |
| `/stats` | Learning statistics | `handlers.py:stats_handler` |
| `/help` | Russian help guide | `handlers.py:help_handler` |
| `/reset` | Confirmed per-user DB/TTS-cache deletion and Codex feedback-attempt cleanup; raw traces remain | `handlers.py:reset_handler` |
| `/stop_lesson` | Finish current lesson/session | `conversation.py:stop_lesson_handler` |
| `/cancel` | Backward-compatible `/stop_lesson` alias | `conversation.py:stop_lesson_handler` |

Visible Telegram commands are published on startup via `bot.set_my_commands`.
Compatibility aliases are accepted but not shown in the visible menu.

Callback data patterns:

- `mode:yki` / `mode:real_life`
- `cat:{category_id}` / `cat_page:{n}`
- `topic:{topic_id}`
- `back_to_cats` / `topics_done`
- `tts_speed:slow|normal|fast`
- `grammar_notes:off|standard|advanced`
- `session:tts`
- `session:stop`
- `confirm:reset` / `cancel:reset`

---

## 11. Debug and Management Commands

All reusable console commands for debugging and management are collected here.
SQLite paths below use placeholders; replace them with paths from **D1** or
`temp/live_latest.info`.

### Prompt Baseline and Offline Evaluation

Print the machine-readable inventory and its current prompt/schema/policy
fingerprints. This imports local runtime modules but makes no provider call:

```bash
make prompt-inventory
```

Run the deterministic pilot suite. The command has no provider client and
cannot call Codex, Google/Vertex, direct OpenAI, TTS, or Korp:

```bash
make prompt-eval-offline
```

The optional human-gold promotion audit remains non-zero while any linguistic
case is explicitly marked `pending_human_review`; this status does not block
source-backed prompt fixes or normal offline acceptance:

```bash
.venv/bin/python -m yki.tools.prompt_eval --require-reviewed
```

### Live-Test Process and Batch Jobs

**D1. Collect local artifacts after a failed live run.**

```bash
pgrep -af '[p]ython -m pytest' | grep -F 'tests/live' | grep -v '/bin/bash' || true
cat temp/live_latest.info
LIVE_CACHE="$(sed -n 's/.* CACHE=\([^ ]*\).*/\1/p' temp/live_latest.info)"
test -n "$LIVE_CACHE" && test -d "$LIVE_CACHE"
find temp -maxdepth 9 -type f \( -name '*.sqlite' -o -name '*.json' -o -name '*.log' \) | sort | tail -n 200
find "$LIVE_CACHE" -maxdepth 3 -type f | sort
cat .pytest_cache/v/cache/lastfailed || true
```

**D2. Terminate stale live-test controllers before a new run.**

```bash
pgrep -af '[p]ython -m pytest' | grep -F 'tests/live' | grep -v '/bin/bash' || true
mapfile -t LIVE_PIDS < <(
  pgrep -af '[p]ython -m pytest' |
    grep -F 'tests/live' |
    grep -v '/bin/bash' |
    awk '{print $1}'
)
if ((${#LIVE_PIDS[@]})); then
  kill "${LIVE_PIDS[@]}"
fi
pgrep -af '[p]ython -m pytest' | grep -F 'tests/live' | grep -v '/bin/bash' || true
```

**D3. Cancel all non-terminal Google Batch jobs and verify.**

Live tests share the production GCP project and GCS bucket with the bot
(`LT18`): the production bot must be STOPPED for the whole live run —
`cancel-active` cannot distinguish test jobs from the bot's jobs.

```bash
.venv/bin/python scripts/vertex_batch_jobs.py cancel-active --search-limit 1000

.venv/bin/python scripts/vertex_batch_jobs.py list \
  --state JOB_STATE_PENDING \
  --state JOB_STATE_QUEUED \
  --state JOB_STATE_RUNNING \
  --state JOB_STATE_CANCELLING \
  --search-limit 1000 \
  --limit 100
```

**D4. Runtime duplicate-process check.**

```bash
pgrep -af '[p]ython -m pytest' | grep -F 'tests/live' | grep -v '/bin/bash' || true
# If duplicates are detected, resolve their exact PIDs with the D2 filter and
# terminate those PIDs. Run D3 afterward only for a Google live scope.
```

**D5. Sparse Google hang inspection.**

Use only for an approved Google scope after the log is silent for more than 30
minutes, and at most once per 5 minutes. Never run D5 for Codex/Korp.

```bash
.venv/bin/python scripts/vertex_batch_jobs.py list \
  --state JOB_STATE_PENDING \
  --state JOB_STATE_QUEUED \
  --state JOB_STATE_RUNNING \
  --state JOB_STATE_CANCELLING \
  --limit 20
```

### Supply and Quality Gate Debugging

**D6. Inspect persisted supply run/batch/card and shared frontier state.**

```bash
SERVICE_DB=/absolute/BASETEMP/case/service.sqlite
SHARED_DB=/absolute/BASETEMP/case/shared_inventory.sqlite

sqlite3 "$SERVICE_DB" \
  "select id, pair_id, lane, stage, status, error_text from prefetch_runs order by id;"

sqlite3 "$SERVICE_DB" \
  "select id, run_id, card_work_id, stage_key, status, vertex_job_name from prefetch_batch_jobs order by id;"

sqlite3 -header -column "$SERVICE_DB" \
  "select provider, provider_attempt_id, scope_kind, user_id, topic_id,
          cefr_level, mode, task_id, task_role, prompt_fingerprint, model,
          thread_id, lifecycle_state, outcome, archived_at, cleanup_error
   from llm_provider_thread_attempts
   order by provider, created_at, provider_attempt_id;"

sqlite3 "$SHARED_DB" \
  "select lp.id, lp.topic_id, lp.mode, ps.requested_lemma_high_watermark as h, ps.ready_anchor_frontier as f from learning_pairs lp join pair_supply_state ps on ps.pair_id = lp.id order by lp.id;"
```

**D7. Inspect quality-gate events and client retry evidence.**

`prefetch_flow_events` is the primary investigation tool for prefetch
quality-related failures. Client-internal token/API/JSON/missing-parse retries
are not emitted as `prefetch_flow_events`; they are process telemetry.

```bash
DB=/absolute/BASETEMP/case/service.sqlite

# Summary: event kind counts per run.
sqlite3 "$DB" \
  "SELECT run_id, event_kind, COUNT(*) AS cnt
   FROM prefetch_flow_events
   GROUP BY run_id, event_kind
   ORDER BY run_id, cnt DESC;"

# Full event log for one run.
RUN_ID=123
sqlite3 -header -column "$DB" \
  "SELECT e.id, e.stage_key, e.generation_attempt, e.event_kind,
          e.issues_json, e.trace_id, e.extra_json, e.created_at
   FROM prefetch_flow_events e
   WHERE e.run_id = $RUN_ID
   ORDER BY e.id;"

# Quality rejects with linked stage_call metadata.
sqlite3 -header -column "$DB" \
  "SELECT e.id, e.stage_key, e.generation_attempt, e.event_kind,
          e.issues_json, e.trace_id,
          sc.schema_name, sc.requested_transport, sc.actual_transport
   FROM prefetch_flow_events e
   LEFT JOIN prefetch_stage_calls sc ON sc.id = e.stage_call_id
   WHERE e.run_id = $RUN_ID
     AND e.event_kind IN ('quality_llm_reject', 'quality_structural_reject')
   ORDER BY e.id;"

```

For a live run, inspect the authoritative per-nodeid retry counters and log
markers instead of querying the service DB for events that are never written:

```bash
LIVE_INFO=temp/live_latest.info
LIVE_CACHE=$(sed -n 's/.* CACHE=\([^ ]*\).*/\1/p' "$LIVE_INFO")
LOG=$(sed -n 's/.* LOG=\([^ ]*\).*/\1/p' "$LIVE_INFO")
test -n "$LIVE_CACHE" && test -d "$LIVE_CACHE/token_usage_per_test"
test -n "$LOG" && test -f "$LOG"
rg -n '"(token_limit_retries|transient_api_retries|transient_json_retries|missing_parsed_retries)": [1-9]' \
  "$LIVE_CACHE/token_usage_per_test" || true
rg -n 'LLM_TOKEN_LIMIT_HIT|LLM_TOKEN_LIMIT_RECOVERED' "$LOG" || true
```

No output from either `rg` command is the healthy result. Any positive counter
or token-limit marker requires the investigation and acceptance treatment in
`LT29`.

Resolve raw LLM trace from service rows:

```bash
TRACE_DB=/absolute/path/from-case-or-settings/llm_trace.sqlite
TRACE_DIR=/absolute/path/from-case-or-settings/llm_traces
TRACE_ID=replace-with-trace-id

sqlite3 -header -column "$TRACE_DB" \
  "SELECT trace_id, created_at, workflow, call_kind, provider, model,
          transport_requested, transport_actual, schema_name,
          run_kind, run_id, stage_key, attempt_no, custom_id,
          batch_job_name, trace_group_id, file_relpath, error_text
   FROM llm_trace_entries
   WHERE trace_id = '$TRACE_ID';"

REL_PATH=$(sqlite3 "$TRACE_DB" \
  "SELECT file_relpath FROM llm_trace_entries WHERE trace_id = '$TRACE_ID' LIMIT 1;")
printf 'raw trace file: %s\n' "$TRACE_DIR/$REL_PATH"
.venv/bin/python -m json.tool "$TRACE_DIR/$REL_PATH"
sed -n '1,160p' "$TRACE_DIR/$REL_PATH"
```

### Shared Inventory Management

**D8. Shared inventory admin CLI.**

```bash
.venv/bin/python -m yki --dump-inventory-yaml > /tmp/inventory.yaml
rg -n -C 4 'Kaunis ilta tänään|Niin on\.' /tmp/inventory.yaml
yq -r '.inventory[] | select(.surface_fi == "kaunis") | {learning_item_id, topic_id, mode, lemma_display, slot_id, availability_state, card_version_state}' /tmp/inventory.yaml
.venv/bin/python -m yki --quarantine-learning-item 7
.venv/bin/python -m yki --dump-inventory-yaml > /tmp/inventory.yaml
yq -r '.inventory[] | select(.learning_item_id == 7) | {learning_item_id, availability_state, card_version_state, ready_frontier}' /tmp/inventory.yaml
```

Quarantine preserves logical item identity and learner SRS. Anchor quarantine
recomputes the ready frontier immediately; validated repair activates a new
content version for the same item.

### Korp Corpus Utilities

**D9. Korp corpus search, probing, and recommendation.**

```bash
.venv/bin/python -m yki.tools.korp_catalog search --query YLENEWS_FI --limit 20
.venv/bin/python -m yki.tools.korp_catalog probe --corpora KLK_FI_V2_2021 YLENEWS_FI_2024_S OPENSUB_FI_2017 --lemma olla
.venv/bin/python -m yki.tools.korp_catalog recommend --probe-limit 60
```

### Vertex Debug Scripts

**D10. Vertex model/quota/batch-job inspection.**

- `scripts/vertex_list_models.py`: inspect raw Vertex publisher-model catalog
  and probe exact `google/...` OpenAI-compatible ids.
- `scripts/vertex_quota_stats.py`: inspect Cloud Monitoring request/quota data.
- `scripts/vertex_batch_jobs.py`: list, watch, show, cancel, cancel-active, and dump
  batch request/output JSONL. During live-test execution and debugging, this is
  the primary and exclusive tool for Vertex batch-job inspection/cancellation.

---

## 12. Test Structure and Naming

Current structure:

- `tests/unit/`: deterministic unit tests, no network.
- `tests/integration/`: offline integration tests across internal modules.
- `tests/live/`: real external API tests, marked `live_api`.

Test counts are discovery output, not a contract. Query the current checkout
instead of copying a dated count:

```bash
.venv/bin/python -m pytest tests/unit --collect-only -v
.venv/bin/python -m pytest tests/integration --collect-only -v
YKI_LLM_PROVIDER=codex .venv/bin/python -m pytest tests/live --collect-only -v
```

Naming rules:

- file pattern: `test_<domain>_<feature>.py`;
- prefer names that expose the ownership boundary, such as `test_db_shared_inventory.py`;
- live-only files suffix `_live.py`;
- integration-only files suffix `_integration.py` unless already under `tests/integration/`.

---

## 13. Operational Notes

Two-level logging:

- `YKI_LOG_LEVEL` controls root logging.
- `YKI_APP_LOG_LEVEL` controls internal `yki.*` loggers.

Google/Vertex notes:

- Raw `publishers/google/models` catalog output is not the authoritative
  availability check for `YKI_GOOGLE_TEXT_MODEL`; direct probing of the exact
  `google/...` id through the OpenAI-compatible endpoint is the practical check.
- GCS batch blobs are not auto-cleaned; use `python -m yki --cleanup-gcs` only
  under `LT19a`. A partial deletion returns non-zero and requires another bucket
  listing before cleanup can be considered complete.
- Google batch transport is the provider default only when generic callers
  leave `transport="provider_default"`. Production stable supply uses durable
  one-card Batch only for Google card generation; metadata, QA, and feedback
  use explicit online transport.
- Vertex batch import requires `generationConfig.responseJsonSchema` without
  local `$ref` / `$defs`; `BatchLLMCollector` starts from the exact strict
  PromptSpec schema and only inlines its refs before upload.
- Batch output parsing must stay tolerant of extra live Vertex fields and must
  preserve `finishReason`. For a durable recorded job, `MAX_TOKENS` is a typed
  terminal output error: fail the owning batch/stage/work instead of polling or
  submitting again inside that attempt. Only non-checkpointed direct calls use
  their separately bounded token-budget retry path.

Telegram/runtime notes:

- The application registers a global PTB error handler and uses explicit timeout
  profiles for polling and bot HTTP clients.
- Waiting when no ready shared inventory candidate exists is handled by a
  per-session background waiter task, not by blocking the Telegram handler.
- Startup publishes Telegram's visible command list and forces the built-in
  commands menu button; compatibility aliases are accepted but hidden.

Theme and Korp notes:

- `content/themes.toml` currently contains 14 categories and 271 A1-B2 topics.
  Nine primary categories declare one `yki_area_fi` each and collectively cover
  the complete official YKI area list; every primary area has YKI-mode topics at
  A1, A2, B1, and B2. Each topic has `id`, `name_ru`, `cefr`, `modes`,
  `seed_lemmas`, and optional `seed_vector`.
- `seed_vector` may intentionally diverge from `seed_lemmas`: it can carry
  formulaic greetings, service names, or prompt anchors that should not become
  raw fallback lemmas.
- Korp uses `command=count` for lemma frequencies and `command=query` for KWIC
  concordances. `YKI_KORP_FREQUENCY_STRATEGY` supports `count_with_fallback`
  and `query_hits`.
- If Korp `count` returns server-side decode errors, the client falls back to
  `query` and uses `hits` for single-term frequency lookup.
- Korp corpus names drift over time. Corpus names, purposes, and weights live in
  `src/yki/core/corpus_profiles.py`.

Primary runtime contracts:

- storage behavior: [storage contract](../contracts/storage.md);
- LLM/content behavior: [LLM-content contract](../contracts/llm-content.md);
- prompt-change evaluation: [prompt-evaluation contract](../contracts/prompt-evaluation.md);
- prefetch/batch/recovery behavior: [shared-supply contract](../contracts/shared-supply.md);
- observability behavior: [observability contract](../contracts/observability.md);
- learner/session behavior: [learner-flow contract](../contracts/learner-flow.md).

---

## 14. Language Requirements

- Agent <-> human operator communication: Russian.
- Bot UI messages to the learner: Russian.
- Code comments: English.
- Documentation: English.
- LLM prompts: English instructions; generated learner-facing text is Russian.
- Finnish text appears only in learning stimuli, examples, exchanges, target
  phrases, form labels, answers, and exercises.

---

## 15. Ansible Deployment

`ansible/` deploys the current checkout to one Debian-family server as a
systemd-managed, rootful Podman container. The deployment root is
`/opt/yki-hack`.

Deployment layout and inputs:

- `ansible/inventory/hosts.yml` contains the single `yki_servers` target.
- `ansible/inventory/group_vars/yki_servers.yml` contains deployment-specific
  role overrides. Both the role and checked-in inventory keep
  `yki_hack_sync_data: false`, so a normal deployment starts with server-side
  runtime state instead of restoring the controller's `data/` tree.
- `ansible/deploy.yml` reads every active `YKI_*` entry from the project-root
  `.env`, splits values only at the first `=`, and passes the resulting mapping
  to `yki_hack_environment`. Dotenv parsing tasks use `no_log: true`.
- When `yki_hack_google_service_account_key_src` is configured for the Google
  provider, its service-account JSON is copied from the controller and mounted
  read-only at `/run/secrets/google-service-account.json`. The checked-in Codex
  inventory leaves this source empty.
- For the default Codex provider, `yki_hack_codex_credentials_dir` points to an
  optional existing Codex home on the managed host. The role default is empty;
  the checked-in server inventory sets `/home/debian/.codex`. When non-empty,
  the role runs as root, copies `auth.json` to
  `/opt/yki-hack/data/codex/auth.json` with root ownership and mode `0600`,
  mounts `/opt/yki-hack/data/codex` read-write at `/var/lib/yki-codex`, and
  injects that path as the runtime home. The source user's home is never mounted
  in the container. Ansible's copy module updates the managed file only when its
  content or metadata differs. Empty disables the copy, mount, and environment
  injection. The container continues to drop all capabilities in either case.
  See the [official authentication guide](https://developers.openai.com/codex/auth).
- `ansible/roles/yki_hack/` owns package installation, source/data
  synchronization, image construction, runtime configuration, systemd, and
  Molecule coverage. Its full variable reference is in the
  [Ansible role reference](../reference/ansible-role.md).

Runtime behavior:

- Application source is transferred directly from this checkout with
  `ansible.posix.synchronize` into `/opt/yki-hack/app`; `.env`, `.git`, tests,
  runtime data, virtual environments, coverage output, caches, and temporary
  plans are excluded by the role's explicit rsync list.
- Optional data synchronization copies the controller's `data/` directory into
  `/opt/yki-hack/data`, which is mounted at `/app/data`. It excludes the Codex
  `auth.json` managed from the server-side credential source.
- A content-addressed local image is built from the official
  `python:3.13-slim-bookworm` image. Debian/manylinux compatibility is required
  by the SDK's bundled Codex runtime wheel; no separately installed system
  `codex` executable is required. Application code remains a read-only bind
  mount; runtime data and the private Codex home are writable.
- `podman-yki-hack.service` runs the container in the foreground with
  `--log-driver=passthrough`, so application output reaches journald once through
  systemd.
- `ansible/ansible.cfg` configures one shared SSH `ControlPath`.
  `ansible.posix.synchronize` enables SSH multiplexing and reuses the
  authenticated Ansible connection, including hardware-backed key PIN/touch
  authentication.

With Ansible on `PATH`, install collections and deploy through the universal
root Make targets:

```bash
make ansible-collections
make ansible-deploy
```

Ordinary deploys never wipe incompatible databases. The separately scheduled,
operator-executed prompt-system cutover and rollback procedure is
[prompt-system rollout runbook](../runbooks/prompt-system-rollout.md).
It preserves the Codex home/credential, validates only exact database targets,
and uses a fresh schema epoch rather than an in-place upgrade or downgrade.

A clean target can be inspected with check mode:

```bash
make ansible-check
```

On a clean host, check mode validates inputs and reports directory/package
planning where the target has the necessary Python APT bindings. Synchronization,
image build, configuration writes, and service operations are skipped until
their prerequisites have been applied.

The role has a real Podman-in-Podman Molecule scenario on Debian trixie. Run it
through the universal root target (override `MOLECULE` when needed):

```bash
make molecule-test
```

The test sequence runs syntax, a first-install check-mode pass, converge,
idempotence, verification, and destroy. It parses the real project `.env`, uses
the real Google credential file and file-based Codex login, installs production
dependencies, and normally starts the real Telegram polling process. Stop any
other bot process using the same Telegram token before the test. For failure diagnosis, use the wrapper's
`default-podman-converge`, `default-podman-verify`, and
`default-podman-idempotence` targets, inspect the nested host, then run
`default-podman-destroy`.

---

## 16. Timeout Inventory

Named application-level timeouts, polling intervals, lease durations, and
bounded retry delays in production code, maintenance scripts, and live-test
support. Zero-second scheduler yields and timeouts internal to third-party SDKs
are outside this inventory. Pedagogical disclosure/review clocks are product
policy rather than operational timeouts and are recorded in `LF48`-`LF50`.

### Google Batch API

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `DEFAULT_GOOGLE_BATCH_POLL_INTERVAL_SEC` | `30.0` | `src/yki/defaults.py` | Runtime setting default for Vertex status polling. |
| `poll_interval_sec` (`BatchLLMCollector`) | `30.0` | `src/yki/llm/batch_collector.py` | Collector default; runtime construction forwards the setting above. |
| `batch_poll_interval_sec` (`GoogleLLMClient`) | `30.0` | `src/yki/llm/client.py` | Client default forwarded to the collector and durable resume polling. |

`BatchLLMCollector._poll_until_done()` and durable resume polling wait until the
job reaches a terminal state. There is no application-level per-job deadline.
Live card waits have their own guard; production shutdown cancels the owning
background task but is not a deadline on a provider call.

### Shared Supply

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `DEFAULT_SUPPLY_POLL_INTERVAL_SEC` | `5.0` | `src/yki/core/prefetch/service.py` | Periodic global dispatcher correctness tick. |
| `DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC` | `5.0` | `src/yki/defaults.py` | Periodic managed-user/outbox reconciliation interval while supply is running. |
| `DEFAULT_DEMAND_SOURCE_LEASE_DAYS` | `14` days | `src/yki/defaults.py` | Renewable requester-source lease; absence must first be proven by managed-user reconciliation. |
| `DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC` | `10.0` | `src/yki/core/prefetch/service.py` | Grace interval for bounded workers, then cancellation wait; leases remain TTL-fenced if a worker still cannot stop. |
| `DEFAULT_SUPPLY_FAILURE_BACKOFF_SEC` | `60.0` | `src/yki/defaults.py` | Process retry throttle and durable retry delay after failed anchor or demanded-form generation. |

### LLM Client Retries

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `TRANSIENT_JSON_RETRY_BASE_DELAY_SEC` | `0.35` | `src/yki/llm/client.py` | Linear base delay for JSON parsing retry. |
| `TRANSIENT_API_RETRY_BASE_DELAY_SEC` | `0.6` | `src/yki/llm/client.py` | Linear base delay for transient API retry. |
| `CODEX_TRANSIENT_RETRY_BASE_DELAY_SEC` | `0.6` | `src/yki/llm/codex_client.py` | Linear base delay for transient Codex SDK/app-server retries. |

Codex SDK turn execution has no application-level wall-clock timeout. Calls use
fresh independent threads per attempt and may execute concurrently while
sharing one persistent `AsyncCodex`/app-server transport. They are bounded only
by the SDK/runtime connection behavior and process shutdown.

### Database

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| SQLite `PRAGMA busy_timeout` | `5000` ms | `src/yki/db/migrations.py`, `src/yki/db/shared_inventory_repo.py`, `src/yki/db/llm_trace_repo.py` | Lock wait for per-user, shared-inventory, and trace DBs. |
| Service SQLite connect / busy timeout | `30.0` s / `30000` ms | `src/yki/db/service_repo.py` | Longer lock wait for the cross-process service DB. |
| Per-user WAL negotiation retry | `5` attempts, `0.05 * 2^attempt` s | `src/yki/db/migrations.py` | Bounded exponential retry when initial WAL negotiation is locked. |
| Shared-inventory WAL negotiation retry | `20` attempts, `0.05` s | `src/yki/db/shared_inventory_repo.py` | Bounded fixed-delay retry when initial WAL negotiation is locked. |
| Service WAL negotiation retry | `5` attempts, `0.05 * 2^attempt` s | `src/yki/db/service_repo.py` | Bounded exponential retry when initial WAL negotiation is locked. |
| LLM-trace WAL negotiation retry | `5` attempts, `0.05 * 2^attempt` s | `src/yki/db/llm_trace_repo.py` | Bounded exponential retry when initial WAL negotiation is locked. |
| `LEASE_DURATION_SEC` | `300` (5 min) | `src/yki/db/service_repo.py` | Supply run/job ownership lease. |
| `WORK_LEASE_TTL_SEC` | `120` (2 min) | `src/yki/prefetch_state.py` | Durable prerequisite/card work lease. |
| Supply-run lease heartbeat | `100` s (`LEASE_DURATION_SEC / 3`) | `src/yki/core/prefetch/supply_work.py` | Heartbeat interval while metadata/card children are registered under an owned parent run. |
| `WORK_LEASE_HEARTBEAT_SEC` | `40` | `src/yki/prefetch_state.py` | Prerequisite/card-work lease heartbeat. |

### Telegram Bot

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `POLLING_TIMEOUT_SECONDS` | `30` | `src/yki/__main__.py` | Telegram long-poll timeout. |
| `GET_UPDATES_CONNECT_TIMEOUT_SEC` | `10.0` | `src/yki/bot/app.py` | HTTP connect timeout for `getUpdates`. |
| `GET_UPDATES_READ_TIMEOUT_SEC` | `35.0` | `src/yki/bot/app.py` | HTTP read timeout for `getUpdates`. |
| `GET_UPDATES_WRITE_TIMEOUT_SEC` | `10.0` | `src/yki/bot/app.py` | HTTP write timeout for `getUpdates`. |
| `GET_UPDATES_POOL_TIMEOUT_SEC` | `5.0` | `src/yki/bot/app.py` | Connection-pool timeout for `getUpdates`. |
| `BOT_REQUEST_CONNECT_TIMEOUT_SEC` | `10.0` | `src/yki/bot/app.py` | HTTP connect timeout for other Bot API requests. |
| `BOT_REQUEST_READ_TIMEOUT_SEC` | `35.0` | `src/yki/bot/app.py` | HTTP read timeout for other Bot API requests. |
| `BOT_REQUEST_WRITE_TIMEOUT_SEC` | `10.0` | `src/yki/bot/app.py` | HTTP write timeout for other Bot API requests. |
| `BOT_REQUEST_POOL_TIMEOUT_SEC` | `5.0` | `src/yki/bot/app.py` | Connection-pool timeout for other Bot API requests. |

### Conversation Handler

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `GENERATION_PROGRESS_INTERVAL_SEC` | `0.7` | `src/yki/bot/conversation.py` | “Generating…” animation interval. |
| `PREFETCH_WAIT_LOG_INTERVAL_SEC` | `10.0` | `src/yki/bot/conversation.py` | Log interval while waiting for prefetched cards. |
| `SESSION_ACTIVITY_CHECK_INTERVAL_SEC` | `1.0` | `src/yki/bot/conversation.py` | Session-liveness check interval. |
| `LESSON_WAIT_POLL_INTERVAL_SEC` | `0.35` | `src/yki/bot/conversation.py` | Per-session lesson-card waiter interval. |

### Korp API

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `HttpKorpClient.timeout` | `30.0` | `src/yki/korp/client.py` | HTTP request timeout for Korp corpus API. |
| `korp_catalog.timeout` | `30.0` | `src/yki/tools/korp_catalog.py` | HTTP timeout for the Korp catalog tool. |

### Scripts

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| HTTP request timeout | `60` | `scripts/vertex_list_models.py:142,156` | Model catalog HTTP timeout. |
| HTTP request timeout | `60` | `scripts/vertex_quota_stats.py:120,247` | Quota stats HTTP timeout. |
| `vertex_batch_jobs.py watch --interval` | `15.0` | `scripts/vertex_batch_jobs.py` | Default delay between watch iterations; `--iterations=0` is unbounded. |

### Live Tests

| Timeout | Value | Location | Description |
|---------|-------|----------|-------------|
| `LIVE_WAIT_FOR_INVENTORY_TIMEOUT_SEC` | `21600.0` (6 h) | `tests/live_support/prefetch_helpers.py` | Max wait per `_wait_for_ready_inventory` call for stable ready inventory to appear. |
| `TERMINAL_NO_CARD_GRACE_SEC` | `60.0` | `tests/live_support/prefetch_helpers.py` | With a `store` argument, the card wait fails fast once every prefetch run has stayed terminal with no card for this long — a finished-without-card pipeline no longer burns the full timeout. |
| Inventory-wait poll interval | `0.5` | `tests/live_support/prefetch_helpers.py` | `await asyncio.sleep(0.5)` between shared-inventory readiness checks. |
| Recovered-run completion timeout | `120.0` | `tests/live_support/prefetch_helpers.py` | Maximum bookkeeping wait after a recovered card is saved. |
| Shared live Korp client timeout | `30.0` | `src/yki/korp/client.py`, `tests/live/test_korp_client_live.py` | Korp live tests intentionally use the production default. |
| `faulthandler_timeout` (pytest CLI) | `41400` (11 h 30 min) | Canonical launch commands in section 8 | Dumps a thread traceback if pytest hangs. Does not kill the process. |
