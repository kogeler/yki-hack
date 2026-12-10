# Developer guide

Telegram bot for learning Finnish (for Russian-speaking learners): from A0 to practical everyday communication and YKI preparation.

This guide is a curated onboarding path, not an exhaustive reference. Exact
dependency versions, settings defaults, command behavior, and timeout values
live in the [agent handbook](../agents/handbook.md) and executable project
metadata linked from the [reference index](../reference/README.md).

## What The Service Does

- 2 learning modes:
  - `YKI` (practical standard Finnish / yleiskieli)
  - `Real life` (context-appropriate contemporary everyday Finnish)
- Lessons follow a fixed phase order with learner-controlled NOTICING visibility:
  - INPUT -> [NOTICING] -> RETRIEVAL -> FEEDBACK -> SPACING (SRS)
- INPUT is a 2–3-turn Finnish mini-dialogue with a Russian translation. Each
  turn is an exact `— <utterance>` line without speaker names or roles. It is
  followed by the learner-selected standard or advanced Russian grammar note
  (or no note) and one `fill_blank`, `rewrite`, or `answer` exercise. Feedback
  keeps the established binary correct/incorrect flow.
- Spaced repetition using SM-2
- On a fresh or reset user DB, the learner must explicitly choose mode before `/topics`, `/lesson`, or `/review`
- Per-user SQLite stores only learner-owned settings, SRS/progression clocks,
  active decisions, and a deterministic cross-database outbox
- Shared `shared_pool.sqlite` stores stable lexical/form/pair/item identities,
  replaceable reusable card versions, finite anchor frontiers, and derived
  active learning pairs
- Shared `service.sqlite` stores aggregate supply demand, durable
  generation/recovery work, and durable Codex provider-attempt lifecycle
  evidence; semantic content/feedback scopes are attribution only
- On-demand card audio in Telegram (`🔊` button): reads the full Finnish card block and caches files locally
- Background supply maintains the finite anchor target
  `max(INITIAL_ANCHOR_BOOTSTRAP_SIZE, requested_high_watermark + ANCHOR_PREFETCH_AHEAD)`;
  advancing the ready frontier cannot create more demand
- Saving topics for a trusted learner activates that finite proactive anchor
  bootstrap before the first `/lesson`; restricted topic selection waits for
  an admitted actual unavailable-card encounter
- One persistent dispatcher and a bounded global worker pool serve all active
  learning pairs; wake signals reduce latency but periodic reconciliation is
  authoritative
- `/lesson` consumes only ready shared inventory and never triggers foreground
  LLM/Korp/Vertex generation
- Trusted and restricted Telegram access lists are independent. Restricted
  learners retain ready-card and review access, while novel shared-supply pushes
  are limited globally per learner in a rolling 24-hour window.
- `/lesson` announces the randomly selected topic and CEFR level on session start and restore
- The topic catalog explicitly covers all nine official YKI subject areas, with
  A1, A2, B1, and B2 practice in each primary area category
- Review `fill_blank` cards show the full Russian translation of the phrase as a hint to disambiguate the expected filler
- Responds only to incoming commands (no unsolicited messages)
- Form ordering informed by projection-aware, weighted Korp surface evidence;
  missing corpus evidence falls back to catalog order
- Source-backed lemma-form catalog v3 stores exact slot applicability,
  lemma-type gradation policy, analytic token roles, variant/register identity,
  and finite variant policy. Its
  [review record](../design/linguistics/lemma-form-catalog-v3-review.md) keeps the
  independent Finnish/gold gate explicitly pending.
- Three text LLM providers: official Codex Python SDK (default, reusing the
  local Codex login), OpenAI Responses API, or Google Gemini via Vertex AI
- Direct OpenAI accepts online/provider-default transport and classifies
  Responses status/refusal/incomplete outcomes before publishing strictly
  validated raw JSON
- Google is stateless. Card generation uses exact-strict-schema one-card
  durable Batch jobs when `provider=google`; metadata, QA, and feedback remain
  online, their SDK content-filter/exhausted-length parse exceptions become
  typed terminal outcomes, and the GCS staging bucket is auto-derived from the
  Vertex project when not configured explicitly
- Every OpenAI/Google structured call attests its PromptSpec policy, schema, and
  canonical typed input before provider I/O; resume re-attests the full request
  echo, and each direct result trace retains that PromptSpec identity
- TTS always via OpenAI regardless of LLM provider

## Tech Stack

- Python `>= 3.11`
- `python-telegram-bot[ext]`
- `openai`
- `openai-codex`
- `google-genai`
- `google-cloud-storage`
- `google-auth`, `requests`
- `aiosqlite`
- `httpx`
- `pydantic`, `pydantic-settings`
- `PyYAML`
- `pytest`, `pytest-asyncio`, `pytest-xdist`, `pytest-cov`, `respx`, `ruff`

## Quick Start

From the checkout root:

```bash
make bootstrap
```

Create `.env`:

```bash
cp .env.example .env
```

At minimum, fill:

- `YKI_TELEGRAM_TOKEN`
- At least one of `YKI_ALLOWED_USER_IDS` or `YKI_UNTRUSTED_USER_IDS`. Each is a
  JSON list of positive Telegram user IDs and/or quoted `@username` handles,
  for example `[123456789,"@example_user"]`.
- `YKI_OPENAI_API_KEY` (the full bot always wires its OpenAI TTS feature)

The default text provider is `codex` with `gpt-5.6-sol`; it reuses the machine's
existing Codex/ChatGPT login and does not consume the OpenAI API key. The full
bot still requires `YKI_OPENAI_API_KEY` at startup for TTS. Codex file-based
login state lives under `$CODEX_HOME` (normally `~/.codex`); see the
[official authentication guide](https://developers.openai.com/codex/auth).
Leave `YKI_CODEX_HOME_DIR` unset for this local workflow. When Codex management
is enabled for container deployment, the role copies the managed host's
`auth.json` into a private writable home with mode `0600`, mounts that home from
the application data tree, and sets `YKI_CODEX_HOME_DIR` to its container path.
The adapter uses that home directly for credentials, persisted threads, and
runtime state. Structured Codex calls do not resume those threads: every
provider attempt starts a fresh PromptSpec-specific thread, records its outcome
and no-tool evidence, and archives it before returning.
Username matching is case-insensitive, but numeric IDs are recommended for
durable access control because Telegram usernames can be changed or reassigned.
The two lists are independent and their union grants access; any untrusted-list
match wins. The last observed handle and resulting class are persisted so
startup supply reconciliation preserves that precedence. If an older database
has no handle observation and an untrusted handle could overlap a trusted ID,
background generation stays restricted until the user's next Telegram update.
If a formerly known user no longer matches either list, its durable state becomes
denied, its pending generation intent is discarded, and its central demand is
withdrawn; random denied traffic does not create a user database.
`YKI_UNTRUSTED_GENERATION_LIMIT_24H` defaults to 5 admitted novel
supply triggers per user across every topic and mode. Already-ready cards,
explicit review, and repair of previously presented or durably reserved content
do not consume or obey that generation quota. Repair authorizes only the
missing stable item and
does not activate proactive anchor/metadata generation for the whole pair;
selecting a new topic alone likewise does not start proactive supply for a
restricted learner.

Per-user SQLite schema v6 includes the trigger-event history and the default
grammar-note preference in its canonical
fresh bootstrap. Every other populated schema version fails with explicit
wipe-required guidance; this cutover intentionally has no in-place upgrade.
Ordinary startup and Ansible deployment never perform that wipe. The exact
operator-only prompt/catalog checklist and fresh-schema rollout/rollback
procedure is
[prompt-system rollout runbook](../runbooks/prompt-system-rollout.md).
To use another text provider, set one of:

- `YKI_LLM_PROVIDER=openai`
- `YKI_LLM_PROVIDER=google` and, if needed, override
  `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH`

If you select the Google provider, durable Batch is enabled automatically for
background card generation; metadata, QA, and feedback stay online. You can leave
`YKI_GOOGLE_BATCH_GCS_BUCKET` unset and let runtime derive a project-scoped
bucket name.

## Run The Bot

```bash
.venv/bin/python -m yki
```

## Testing

Offline tests: `make test` (or `make test-unit` / `make test-integration` separately).

All pytest unit, integration, and live tests ignore `.env`; the separate
Molecule deployment scenario intentionally parses the project file to exercise
role wiring. Offline pytest scrubs every ambient `YKI_*` variable. Live pytest
infrastructure preserves the explicitly selected provider plus a narrow
credential allowlist: `YKI_OPENAI_API_KEY`,
`YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH`, `YKI_TELEGRAM_TOKEN`, and
the two access lists, `YKI_ALLOWED_USER_IDS` and `YKI_UNTRUSTED_USER_IDS`. The
caller must export only the credentials required by the chosen scope. All other
runtime settings are scrubbed and rebuilt from
`src/yki/defaults.py`.

Live integrations call real external services and may consume quota. Codex text
uses the local Codex login, Korp needs no credential, and Google/OpenAI scopes
need their provider credentials. Obtain current operator approval for the exact
provider and nodeid/file scope immediately before launch; the examples below
are command templates, not reusable authorization:

The direct OpenAI and Google portions of the 2026-08-26 legacy-provider
hardening are supported by offline adapter, batch, recovery, configuration, and
documentation tests only. Google/Vertex live execution is explicitly
prohibited for that change session, and no external Gemini compatibility is
claimed until a later separately approved Google live scope passes. Current
Codex/Korp evidence does not authorize or attest Google or direct OpenAI
traffic.

```bash
# Any live subset through the selected provider (the runner also audits traces):
make live \
  LIVE_PROVIDER=codex \
  LIVE_NODEIDS_FILE=tests/live/provider_agnostic_non_tts_nodeids.txt \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1 \
  LIVE_EXPECTED_MODEL=gpt-5.6-sol \
  LIVE_EXPECTED_TRANSPORT=online \
  LIVE_EXPECTED_REASONING_EFFORT=xhigh

# Any other provider/scope uses the same target. Export only credentials needed
# by the selected nodeids; Google/Vertex and OpenAI-TTS nodeids are separate
# rows of the live acceptance matrix.
make live \
  LIVE_PROVIDER=google \
  LIVE_NODEIDS="tests/live/test_prefetch_pipeline_live.py::test_live_supply_vertex_restart_collects_recorded_job_without_resubmit" \
  LIVE_WORKERS=1 \
  LIVE_REQUIRE_LLM_TRACES=1

make live \
  LIVE_PROVIDER=openai \
  LIVE_NODEIDS=tests/live/test_tts_openai_live.py \
  LIVE_REQUIRE_LLM_TRACES=0
```

`make live` requires an explicit `LIVE_PROVIDER` and one explicit scope via
`LIVE_NODEIDS` or `LIVE_NODEIDS_FILE`; it exports `YKI_LLM_PROVIDER` for pytest.
Non-token runtime parameters for tests are never read from the shell.
Export `YKI_OPENAI_API_KEY` only for direct-OpenAI text or TTS scopes.
If `.env` does not define `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH`, do not export it as an empty string; keep the default `google-service-account.json`.

## Discover Newer Vertex Models

Use
[`scripts/vertex_list_models.py`](../../scripts/vertex_list_models.py) to inspect
two different things:

- the raw Vertex publisher-model catalog (`publishers/google/models`)
- direct OpenAI-compatible availability through the same `/endpoints/openapi` path used by the bot

These are not the same source of truth. Preview model ids may work through `/endpoints/openapi` even when they do not appear in the plain publisher-model list.

List visible Gemini-family publisher models from the raw catalog:

```bash
.venv/bin/python scripts/vertex_list_models.py --contains gemini
```

Filter that raw catalog for a newer family such as `3.1`:

```bash
.venv/bin/python scripts/vertex_list_models.py --contains 3.1
```

If you already know an exact publisher-model id, check its metadata directly:

```bash
.venv/bin/python scripts/vertex_list_models.py --describe gemini-3.1-pro-preview
```

To verify that one exact model id really works through the same OpenAI-compatible endpoint used by the bot, probe it directly against the `global` location:

```bash
.venv/bin/python scripts/vertex_list_models.py \
  --probe-openapi google/gemini-3.1-pro-preview \
  --location global
```

If `--probe-openapi` returns a normal chat completion payload, the model is usable by this project even if it was missing from the plain `--contains` listing.

For practical `YKI_GOOGLE_TEXT_MODEL` discovery, probe catalog matches through the OpenAI-compatible endpoint. Example: find GA Gemini Pro models that are actually available to this project:

```bash
.venv/bin/python scripts/vertex_list_models.py \
  --contains pro \
  --ga-only \
  --exclude image \
  --exclude tts \
  --probe-matches \
  --location global
```

That mode probes exact model ids discovered from the live `publishers/google/models` catalog through `/endpoints/openapi`. This is the practical source of truth before changing `YKI_GOOGLE_TEXT_MODEL`.

## Makefile

All common operations are available via `make`. Run `make help` to see the full list:

```
make help
```

### Linting and formatting

| Command | Description |
|---------|-------------|
| `make lint` | Run ruff linter (check only) |
| `make lint-fix` | Run ruff linter with auto-fix |
| `make format` | Run ruff formatter |
| `make format-check` | Check formatting without changing files |
| `make check` | Run lint + format-check together |

### Tests

| Command | Description |
|---------|-------------|
| `make test-unit` | Run unit tests |
| `make test-integration` | Run integration tests (16 parallel workers) |
| `make test` | Run unit + integration tests |
| `make test-codex` | Run focused offline Codex provider/wiring tests |
| `make prompt-inventory` | Print the current prompt/schema/policy inventory without provider calls |
| `make prompt-eval-offline` | Run the deterministic provider-free prompt evaluation suite |
| `make live LIVE_PROVIDER=… LIVE_NODEIDS='…'` | Run an explicit live-test subset and audit its trace provider |

### Environment

| Command | Description |
|---------|-------------|
| `make bootstrap` | Create/update `.venv` and install the editable dev project |
| `make venv-recreate` | Delete exactly `.venv` and recreate it |
| `make deps-upgrade` | Eagerly update direct and resolvable transitive dependencies |

### Code coverage

| Command | Description |
|---------|-------------|
| `make coverage` | Run tests with branch coverage, terminal report with missing lines |
| `make coverage-html` | Same + generate HTML report in `htmlcov/index.html` |
| `make coverage-xml` | Same + generate XML report in `coverage.xml` (for CI) |
| `make coverage-report` | Re-generate report from last run data (no re-run) |

The HTML report (`htmlcov/index.html`) shows per-file and per-line coverage with branch highlighting. Open it in a browser to find uncovered code paths.

### Housekeeping

| Command | Description |
|---------|-------------|
| `make all` | Run checks + tests |
| `make clean` | Remove coverage artifacts and `__pycache__` |

### Deployment

Install Ansible/Molecule in an environment of your choice and keep their
executables on `PATH` (or override `ANSIBLE_GALAXY`, `ANSIBLE_PLAYBOOK`, and
`MOLECULE`). Reusable commands are:

| Command | Description |
|---------|-------------|
| `make ansible-collections` | Install required Ansible collections |
| `make ansible-syntax` | Syntax-check the deployment playbook |
| `make ansible-check` | Run the deployment playbook in check mode |
| `make ansible-deploy` | Deploy with the checked-in inventory/config |
| `make molecule-test` | Run the Podman-in-Podman role scenario |

## Important Environment Variables

The complete settings table is in the
[agent handbook](../agents/handbook.md#5-configuration). The
high-signal settings are:

- `YKI_LLM_PROVIDER` (default: `codex`) - text backend: `codex`, `google`, or `openai`
- `YKI_TEXT_MODEL` (default: `gpt-5.6-sol`) - text model for Codex/direct OpenAI
- `YKI_CODEX_HOME_DIR` (default: `null`) - optional writable Codex runtime home;
  when its Codex mount switch is enabled, the deployment role sets
  `/var/lib/yki-codex` backed by `<install-dir>/data/codex`
- `YKI_ALLOWED_USER_IDS` (default: `[]`) - trusted access selectors as positive
  IDs and/or quoted `@username` handles
- `YKI_UNTRUSTED_USER_IDS` (default: `[]`) - independent restricted access
  selectors; membership in the trusted list is not required
- `YKI_UNTRUSTED_GENERATION_LIMIT_24H` (default: `5`) - admitted novel supply
  triggers per restricted learner in a rolling 24-hour window
- `YKI_OPENAI_API_KEY` (default: empty) - required when starting the full bot
  because TTS is always wired; also used by direct OpenAI text, never by the
  Codex text provider
- `YKI_STT_MODEL` (default: `gpt-transcribe`) - reserved model setting; the
  current bot has no STT flow
- `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH` (default: `google-service-account.json`) - path to the Google Vertex service-account JSON key file; the relative default is resolved from the project root
- `YKI_GOOGLE_TEXT_MODEL` (default: `google/gemini-3.1-pro-preview`) - Vertex Gemini model id when provider=google
- `YKI_GOOGLE_VERTEX_LOCATION` (default: `global`) - Vertex location used in the OpenAI-compatible endpoint URL
- `YKI_TTS_MODEL` (default: `gpt-4o-mini-tts`) - configured OpenAI Audio Speech
  model; TTS always uses OpenAI
- `YKI_CODEX_REASONING_EFFORT` (default and current accepted rollout setting:
  `xhigh`; the parser supports `none|minimal|low|medium|high|xhigh`)
- `YKI_OPENAI_REASONING_EFFORT` (default: `xhigh`; `none|low|medium|high|xhigh|max` for the default `gpt-5.6-sol` model)
- `YKI_GOOGLE_REASONING_EFFORT` (default: `high`; `low|medium|high` for the
  configured `google/gemini-3.1-pro-preview` model)
- `YKI_FEEDBACK_MAX_OUTPUT_TOKENS` (default: `1024`) - answer evaluation
- `YKI_TOPIC_SEEDS_MAX_OUTPUT_TOKENS` (default: `6144`) - topic lemma candidate expansion
- `YKI_LEMMA_TYPE_MAX_OUTPUT_TOKENS` (default: `2048`) - lemma-type resolution
- `YKI_LEMMA_FORMS_MAX_OUTPUT_TOKENS` (default: `8192`) - lemma form generation/validation
- `YKI_GOOGLE_BATCH_GCS_BUCKET` (default: empty) - optional explicit GCS bucket for batch staging; when empty, runtime derives a project-scoped `yki-batch-<project>-<hash>` bucket name
- `YKI_GOOGLE_BATCH_POLL_INTERVAL_SEC` (default: `30.0`) - batch status polling interval
- `YKI_INITIAL_ANCHOR_BOOTSTRAP_SIZE` (default: `6`) - finite initial anchor target per active learning pair
- `YKI_ANCHOR_PREFETCH_AHEAD` (default: `3`) - anchor supply kept ahead of the learner-requested high-water mark
- `YKI_SUPPLY_WORKER_COUNT` (default: `2`) - global bounded shared-supply worker count
- `YKI_PREFETCH_UNIT_MAX_OUTPUT_TOKENS` (default: `12288`) - background prefetch unit generation
- `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING` (default: `15360`) - upper bound for proportional automatic token-limit retry expansion
- `YKI_DB_DIR` (default: `<project_root>/data/users`)
- `YKI_LOCAL_DB_DIR` (optional override for local SQLite directory)
- `YKI_TTS_CACHE_DIR` (default: `<project_root>/data/tts_cache`)
- `YKI_SERVICE_DB_PATH` (default: `<project_root>/data/service.sqlite`)
- `YKI_SHARED_INVENTORY_DB_PATH` (default: `<project_root>/data/shared_pool.sqlite`)
- `YKI_LLM_TRACE_DB_PATH` (default: `<project_root>/data/llm_trace.sqlite`)
- `YKI_LLM_TRACE_DIR` (default: `<project_root>/data/llm_traces`)
- `YKI_KORP_BASE_URL`
- `YKI_KORP_FREQUENCY_STRATEGY` (default: `count_with_fallback`)
- `YKI_LOG_LEVEL` - root process log level
- `YKI_APP_LOG_LEVEL` - log level for internal `yki.*` loggers (`DEBUG` is useful for troubleshooting)

Exactly one provider-specific effort is selected by `YKI_LLM_PROVIDER` and is
used consistently for feedback, topic seeds, morphology, validation, and unit
generation. All three values are still validated during settings loading, so a
bad dormant provider configuration cannot survive until a later provider
switch. The removed generic `YKI_REASONING_EFFORT` and workflow-specific
`YKI_TOPIC_SEEDS_REASONING_EFFORT` names are not compatibility aliases.
Both direct OpenAI/Codex `YKI_TEXT_MODEL` and `YKI_GOOGLE_TEXT_MODEL` must be
non-blank after trimming; settings fail before provider construction when
either configured model ID is empty.

Korp corpus set/weights are fixed in code (`src/yki/core/corpus_profiles.py`) and not configured via `.env`.
Form ranking uses additive smoothing inside each observed corpus, renormalizes
weights across available corpora, blends evidence confidence with catalog
prior, and reorders forms only inside their curated stage.
For the Google provider, Vertex `project_id` is derived from the service-account JSON file; no separate project env var is required.
The batch collector waits for terminal job state through the Vertex Batch API
before reading GCS output. Input/output blobs are retained for recovery and
audit; clean them manually with `.venv/bin/python -m yki --cleanup-gcs` only
when the bot is stopped and no non-terminal batch jobs remain, because the
command deletes every blob in the shared bucket. A partial deletion exits
non-zero; re-list the bucket before considering cleanup complete.

## Shared Inventory Admin CLI

The main entry point also supports operator maintenance commands for shared
inventory and its related `service.sqlite` supply state. These commands do not
start the Telegram bot.

Dump stable inventory plus aggregate demand/work state as YAML:

```bash
.venv/bin/python -m yki --dump-inventory-yaml > /tmp/inventory.yaml
```

Find a logical item by its stable Finnish form:

```bash
yq -r '.inventory[] | select(.surface_fi == "kaunis") | {learning_item_id, topic_id, mode, lemma_display, slot_id, availability_state, card_version_state}' /tmp/inventory.yaml
```

Emergency-quarantine the active version while retaining the stable learning
item and learner SRS identity:

```bash
.venv/bin/python -m yki --quarantine-learning-item 7
```

Refresh the dump and verify that the logical item has no active ready version:

```bash
.venv/bin/python -m yki --dump-inventory-yaml > /tmp/inventory.yaml
yq -r '.inventory[] | select(.learning_item_id == 7) | {learning_item_id, availability_state, card_version_state, ready_frontier}' /tmp/inventory.yaml
```

## Korp Utility Tool

Discover, probe, and recommend corpus-profile changes:

```bash
.venv/bin/python -m yki.tools.korp_catalog search --query YLENEWS_FI --limit 20
.venv/bin/python -m yki.tools.korp_catalog probe --corpora KLK_FI_V2_2021 YLENEWS_FI_2024_S OPENSUB_FI_2017 --lemma olla
.venv/bin/python -m yki.tools.korp_catalog recommend --probe-limit 60
```

## Main Telegram Commands

Visible command menu:

- `/start`
- `/mode`
- `/topics`
- `/lesson`
- `/review`
- `/review_day`
- `/review_week`
- `/review_month`
- `/review_all`
- `/tts_speed`
- `/grammar_notes`
- `/stats`
- `/help`
- `/reset` - deletes the user's local SQLite DB and TTS cache and deletes
  feedback-attempt rows backed by successful Codex archival. With Codex active,
  it retries archival for unfinished feedback threads; under another provider,
  unfinished Codex rows remain and are reported as partial cleanup until a
  later Codex-backed retry. Shared inventory and append-only raw LLM traces
  remain untouched
- `/stop_lesson`

Compatibility aliases accepted by the bot but not shown in Telegram's visible command menu:

- `/session` and `/learn` -> alias of `/lesson`
- `/cancel` -> alias of `/stop_lesson`

The bot publishes the visible command list to Telegram on startup and enables the built-in commands menu button near the chat input field.
