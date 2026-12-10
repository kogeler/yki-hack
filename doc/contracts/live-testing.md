# Live Test Contract

Tests under `tests/live/` spend real quota and may create Vertex jobs or send a
Telegram message. They are an explicit operator-approved acceptance boundary;
offline completion never authorizes a live run.

The [live-testing runbook](../runbooks/live-testing.md) routes operators to the
canonical commands in the [agent handbook](../agents/handbook.md). This
contract defines the invariant scope, evidence, and rerun rules.

---

## 1. Inventory and Acceptance Matrix

- `LT1`: Every live test is marked `live_api`. The inventory spans Korp,
  stable-supply text/provider flows, the deterministic four-row grammar-note
  matrix, Codex fresh-attempt canaries, and OpenAI audio/TTS boundaries.

- `LT2`: The provider-neutral LLM manifest contains exactly:

  - `tests/live/test_prefetch_pipeline_live.py::test_live_supply_demand_generates_inventory_and_advances_frontier`;
  - `tests/live/test_prefetch_pipeline_live.py::test_live_supply_sequential_restart_reuses_saved_inventory`;
  - `tests/live/test_grammar_notes_live.py::test_live_grammar_note_advanced_templates_are_generated_and_persisted`
    (four parametrized rows).

  Their bodies may consume generic settings/capabilities but must not branch on
  provider identity or inspect provider-native response IDs.

- `LT3`: `tests/live/provider_agnostic_non_tts_nodeids.txt` composes the entire
  Korp file with the provider-neutral LLM manifest. This is the canonical Codex
  non-TTS scope, with no Google/Vertex or OpenAI-audio traffic.

- `LT4`: The first stable-supply nodeid publishes a real anchor at the lowest
  hole, advances a contiguous F, creates a non-anchor aggregate demand, and
  activates that stable logical item through the production
  `RuntimeSupplyAdapter`.

- `LT5`: The sequential restart nodeid crashes after active content save,
  releases the process lease, runs stable recovery with a fresh runtime, and
  proves publication/terminalization without another LLM call.

- `LT5a`: Both provider-neutral stable-supply nodeids assert the centralized
  runtime content-policy identity. If real QA rejects a generated card, their
  shared helper first proves the durable anchor/form-demand backoff and advances
  an injected aware clock past the production default before another paid
  attempt; it never bypasses the new backoff with an immediate retry.

- `LT5b`: The four grammar-note rows use signed, persisted target metadata and
  run the production `RuntimeSupplyContentGenerator`, independent
  `RuntimeSupplyValidator`, stable sequential executor, and durable card
  finalizer. Together they cover a spoken KPT verb with rection/example and a
  literary equivalent, a spoken KPT noun with one-to-four common same-root
  words and a literary equivalent, a comparable spoken adjective with a
  literary equivalent, and a standard non-comparable adjective without KPT or
  a literary line. Every row requires distinct standard and advanced fields,
  exactly one successful online generation and validation stage call, linked
  traces, zero batch jobs, and the expected exact labelled-line order. Fixed
  targets make template coverage deterministic; they do not replace the two
  end-to-end supply rows that live-generate lexical metadata.

- `LT6`: The Google-only nodeid is
  `tests/live/test_prefetch_pipeline_live.py::test_live_supply_vertex_restart_collects_recorded_job_without_resubmit`.
  It crashes after the single Vertex job has been registered, then resumes that
  exact job. One persisted batch row is the hard budget; a second submit fails
  acceptance.

- `LT6a`: `tests/live/codex_thread_scope_nodeids.txt` contains exactly two
  Codex-only canaries. One runs content and per-user feedback scopes plus two
  simultaneous turns in one content scope and proves that all six provider
  attempts use distinct, terminal, production-archived threads. The other runs
  five generator and five validator attempts concurrently in one semantic scope
  while instruction-like markers are supplied inside strict typed JSON objects;
  it proves five independent injection/tool-policy repetitions, distinct
  PromptSpecs and threads, exact marker preservation, and no policy override.

- `LT6b`: `tests/live/codex_all_llm_nodeids.txt` is the exact union of the
  provider-neutral LLM and Codex-only thread manifests. It is the canonical
  single-run scope for all Codex text-LLM live acceptance; it excludes
  standalone Korp-only, Google-only, and OpenAI/TTS nodeids. The production
  supply rows may still query Korp as part of their normal runtime path.

- `LT7`: The Korp grouped-surface canary is
  `tests/live/test_korp_client_live.py::test_live_korp_kauppa_surface_distribution_is_internally_consistent`.
  It requires a positive total, non-negative per-million observations, plain
  `kauppa`, and internally consistent totals/shares, without pinning volatile
  corpus counts.

- `LT7a`: `tests/live/test_tts_openai_live.py` contains exactly three
  OpenAI-audio rows: real cache miss/hit, mocked Telegram callback, and real
  Telegram delivery. They do not instantiate the text LLM.

## 2. Trace and Isolation Evidence

- `LT8`: Whenever `live_llm` is instantiated, teardown attests every trace row
  against the explicitly selected provider and requires raw files, no trace
  errors, and correct Codex attempt identity, tool attestation, and production
  thread cleanup/isolation.

- `LT9`: The universal runner independently audits the resulting trace DBs.
  `LIVE_REQUIRE_LLM_TRACES=1` makes trace evidence mandatory; leave it off only
  for intentionally text-LLM-free Korp/TTS subsets. Codex audit requires exact
  PromptSpec/input-schema/output-schema/SDK/runtime identity, canonical
  `typed_task_json_v1` object turns, explicit `web_search="disabled"` thread
  configuration, a completed terminal outcome, passed no-tool attestation, one
  trace per provider attempt, and one fresh archived thread per trace. The
  configuration is not treated as proof that every read-only SDK affordance is
  absent; returned turn-item attestation remains mandatory.

- `LT10`: Codex uses one fresh temporary service DB per nodeid and one fresh
  persistent SDK thread per provider attempt, even when multiple calls carry the
  same semantic scope. Every successful live attempt must archive the thread
  before returning parsed output and persist that result in
  `llm_provider_thread_attempts`. If the initial lifecycle-row insert fails after
  thread creation, the attempt has no service row and returns failure, but must
  still archive that thread. Archive failure is a terminal non-retryable
  `provider_error`: even valid content is withheld and no fresh retry is spawned
  while the prior thread may still be leaked.
  Teardown only attests this lifecycle; emergency archival is allowed to prevent
  a test-owned resource leak but still fails acceptance.

- `LT10a`: Stable supply stage calls and flow events must link to trace IDs and
  recorded batch jobs. Test bodies assert product/recovery outcomes; shared
  fixture/runner infrastructure owns provider attestation.

## 3. Environment and Credential Rules

- `LT11`: A live session hard-requires an explicit `LIVE_PROVIDER`; missing or
  invalid selection fails, never skips.

- `LT12`: Live settings ignore `.env` and scrub ambient `YKI_*` values outside
  one static allowlist containing `YKI_LLM_PROVIDER` plus
  `YKI_OPENAI_API_KEY`, `YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH`,
  `YKI_TELEGRAM_TOKEN`, `YKI_ALLOWED_USER_IDS`, and
  `YKI_UNTRUSTED_USER_IDS`. The runner does not infer credential need from
  nodeids: the caller exports only credentials required by the approved scope.
  Noncredential settings are rebuilt from
  `src/yki/defaults.py`.

- `LT13`: Codex text acceptance requires an existing local Codex login and no
  API-key fallback. Google text acceptance requires the configured service
  account. Direct OpenAI/TTS requires `YKI_OPENAI_API_KEY`. Real Telegram
  delivery additionally requires a token and at least one numeric test chat ID
  in either access list; a username selector cannot address that private chat.
  Missing credentials fail fixture setup, never skip.

- `LT14`: Only direct OpenAI/TTS scopes export `YKI_OPENAI_API_KEY`. A Codex
  scope must not invoke Google cleanup; a Google scope must not be cited as
  OpenAI-audio acceptance.

- `LT15`: Cost/transport/retry-sensitive settings—models, effort, token limits,
  batch polling, finite anchor policy, worker count, Korp strategy, paths, and
  TTS model—come from current runtime defaults unless the exact accepted run
  explicitly states an override.

## 4. Pre-Launch Safety

- `LT16`: Obtain operator approval for the exact provider and exact nodeid/file
  scope immediately before launch. Approval for Codex does not authorize the
  separate Google row.

- `LT17`: Use the D2 procedure in the agent handbook's
  [Live-Test Process and Batch Jobs](../agents/handbook.md#live-test-process-and-batch-jobs)
  section to identify and terminate stale live-test controllers, then verify
  there is no duplicate controller before launch.

- `LT18`: For Google only, stop the production bot and use
  `scripts/vertex_batch_jobs.py` to list/cancel non-terminal jobs before the
  run. Tests and production share project/bucket state; cleanup cannot safely
  distinguish them while the bot is active.

- `LT19`: `scripts/vertex_batch_jobs.py` is the exclusive live-test Vertex
  inspection/cancellation interface. Do not bypass it with ad hoc API calls.

- `LT19a`: After evidence collection and only when the bot is stopped and no
  non-terminal job exists, `.venv/bin/python -m yki --cleanup-gcs` may remove
  all blobs in the shared batch bucket. The command returns non-zero if bucket
  resolution or any deletion fails; an operator must preserve its output and
  re-list the bucket before recording cleanup as complete.

## 5. Canonical Launch and Monitoring

- `LT20`: Use only `make live` / `scripts/run_live.sh` with exactly one explicit
  `LIVE_NODEIDS` or `LIVE_NODEIDS_FILE` scope. The runner owns timestamped logs,
  one shared artifact run ID, `BASETEMP`, background launch, exit propagation,
  progress artifacts, and independent trace audit. `temp/live_latest.info`
  records the exact matching `.pytest_cache/yki_live/<run_id>` directory.

- `LT21`: Agent runs retain full diagnostics: `-vv -s -rA --tb=long
  --showlocals --durations=0`, asyncio debug, faulthandler, and the configured
  long faulthandler timeout.

- `LT22`: Read `temp/live_latest.info` immediately after launch. During every
  log check, verify the one-controller invariant using the D4 procedure in the
  [agent handbook](../agents/handbook.md#live-test-process-and-batch-jobs).

- `LT23`: Log silence is normal for slow provider work. For Google, use active
  Vertex state—not silence alone—to distinguish a healthy wait from a hang.

- `LT24`: For a Google scope, a stuck alert requires log staleness over 30
  minutes, zero active Vertex jobs, a live controller, and a debounced recheck.
  A Codex/Korp scope does not inspect Vertex, and log silence alone does not
  establish that it is stuck. Alerts prompt manual verification; they do not
  authorize blind termination.

- `LT25`: The only autonomous stop conditions are a duplicate controller or a
  verified stuck run. Preserve artifacts before cleanup.

## 6. Failure, Retry, and Acceptance

- `LT26`: On failure/interruption, collect controller state,
  `temp/live_latest.info`, `BASETEMP`, token-usage artifacts, lastfailed, and
  orphaned-job evidence before any cleanup or rerun decision.

- `LT27`: Inspect the persisted case `service.sqlite` first. Run/card work,
  batch jobs, stage calls, and flow events distinguish setup failure from
  provider/recovery failure more reliably than controller-log silence.

- `LT28`: With no code/config change, do not autonomously rerun. Present
  evidence and request direction. After a relevant fix, rerun the same approved
  provider/scope; do not silently narrow it.

- `LT29`: `LLM_TOKEN_LIMIT_HIT`, `LLM_TOKEN_LIMIT_RECOVERED`, or persisted
  `token_limit_retries > 0` fails acceptance. Adjust the matching defaults and
  rerun the same approved scope after the change.

- `LT30`: Every live nodeid owns independent domain data. Provider selection is
  session-scoped; LLM clients and trace/service DBs are function-scoped. Within
  that function boundary every Codex attempt owns a unique thread; semantic
  scopes are attribution data and never authorize history reuse.

- `LT31`: A green result requires no skips for required credentials, no trace
  audit error, no duplicate controller, and interpretable
  log/progress/token/trace artifacts. A Google scope additionally requires no
  duplicate submit or unexpected live Vertex job. A non-Google scope does not
  inspect/cancel Vertex and instead requires zero locally persisted batch rows.

- `LT32`: The Google restart row additionally requires exactly one persisted
  job and one resume observation. A Codex green result is never evidence for
  this invariant.

## 7. Recorded Budget Evidence

The latest completed two-note/shared-schema-v11 fixed-`xhigh` acceptance is run
`20260826_163841_27243`. It contains the two production supply rows, all four
signed grammar-note rows, and both Codex lifecycle/injection canaries from
`tests/live/codex_all_llm_nodeids.txt`. All eight nodeids passed and the
independent trace audit exited zero. The six content cases have service schema
10 and shared-inventory schema 11; every database reports
`PRAGMA integrity_check=ok`. The four grammar rows each persisted one active
card with distinct standard and advanced fields after exactly one successful
online generation call and one successful online blind-validation call.
It attests learning-unit PromptSpecs `4.0.1`; the later `4.1.0`
`Начальная форма` and dash-only speaker-format change has provider-free evidence
only and requires new `LT16` approval before any live rerun.

The first unchanged-scope diagnostic run, `20260826_162003_18950`, passed four
of eight nodeids and failed four quality/template cases while its 45-entry
trace audit remained clean. Its artifacts were preserved before any change.
They exposed ambiguous prompt wording that let generation add forbidden
metadata lines and let QA demand nonexistent POS/register sections. After the
learning-unit PromptSpecs were corrected to `4.0.1`, the exact same approved
scope was rerun as the accepted run above.

The preceding one-note/shared-schema-v10 acceptance was recorded earlier on
2026-08-26 in two serial runs. Canonical production-flow run
`20260826_073806_24136` contains all eight Korp nodeids and both stable-supply
nodeids. Scoped-attempt run `20260826_074222_24160` contains the six-attempt
lifecycle canary and the five-repetition generator/validator injection canary.
Both independent trace audits exited zero.

| Scope | Batch jobs | Online calls | Tokens | Duration | Status |
|-------|-----------:|-------------:|-------:|---------:|--------|
| current v11 supply demand/frontier | 0 | 7 | 104,867 total (100,082 input; 4,785 output; 0 cached; 2,321 reasoning) | 122.52 s call | passed |
| current v11 supply local-save restart | 0 | 5 | 75,665 total (71,982 input; 3,683 output; 14,080 cached; 1,289 reasoning) | 129.99 s call | passed |
| current four-row grammar-note matrix | 0 | 8 | 117,028 total (112,570 input; 4,458 output; 22,016 cached; 3,344 reasoning) | 127.78 s calls | 4/4 passed; four active two-note cards |
| current six-attempt lifecycle canary | 0 | 6 | 73,590 total (73,482 input; 108 output; 24,064 cached; 0 reasoning) | 42.75 s call | passed |
| current five-pair injection/tool canary | 0 | 10 | 122,490 total (122,230 input; 260 output; 19,968 cached; 0 reasoning) | 9.62 s call | passed |
| current complete Codex LLM run (`20260826_163841_27243`) | 0 | 36 | 493,640 total (480,346 input; 13,294 output; 80,128 cached; 6,954 reasoning) | 434.37 s wall | 8/8 passed; audit exit 0; six schema-v11 shared DBs healthy |
| diagnostic pre-fix run (`20260826_162003_18950`) | 0 | 45 | 634,739 total (607,163 input; 27,576 output; 0 cached; 16,664 reasoning) | 746.59 s wall | 4/8; audit exit 0; superseded after PromptSpec fix |
| preceding v10 stable-supply demand/frontier | 0 | 7 | 100,395 total (96,373 input; 4,022 output; 0 cached; 1,622 reasoning) | 135.02 s call | passed for exact prior identity |
| preceding v10 stable-supply local-save restart | 0 | 5 | 72,784 total (69,912 input; 2,872 output; 0 cached; 751 reasoning) | 86.33 s call | passed for exact prior identity |
| preceding v10 canonical Codex/Korp run | 0 | 12 | 173,179 total (166,285 input; 6,894 output; 0 cached; 2,373 reasoning) | 231.61 s wall | 10/10 passed; audit exit 0; four v10 DBs healthy |
| preceding six-attempt lifecycle canary | 0 | 6 | 73,590 total (73,482 input; 108 output; 24,064 cached; 0 reasoning) | 10.28 s call | passed for exact prior identity |
| preceding five-pair injection/tool canary | 0 | 10 | 120,758 total (120,498 input; 260 output; 23,808 cached; 0 reasoning) | 6.49 s call | passed for exact prior identity |
| preceding scoped-attempt run | 0 | 16 | 194,348 total (193,980 input; 368 output; 47,872 cached; 0 reasoning) | 18.41 s wall | 2/2 passed; audit exit 0 |
| preceding accepted subtotal | 0 | 28 | 367,527 total (360,265 input; 7,262 output; 47,872 cached; 2,373 reasoning) | 250.02 s across two runs | 12/12 nodeids passed for exact prior identity |
| historical post-hardening pre-final-tree subtotal (`20260826_071137_23081` + `20260826_071523_2353`) | 0 | 28 | 369,308 total (362,010 input; 7,298 output; 27,904 cached; 2,374 reasoning) | 220.75 s across two runs | superseded by authoritative final-tree rerun |
| historical pre-v10 fresh-attempt subtotal (`20260825_202227_29283` + `20260825_202700_10309`) | 0 | 28 | 438,687 total (430,889 input; 7,798 output; 25,088 cached; 2,691 reasoning) | 243.35 s across two runs | superseded v9 baseline only |
| historical reusable-thread acceptance (`20260824_121137_3326`) | 0 | 19 | 369,224 total (364,979 input; 4,245 output; 110,080 cached; 2,519 reasoning) | 164.70 s wall | superseded design only |
| Google recorded-job restart nodeid | unobserved | unobserved | unobserved | unobserved | not run: operator prohibited Google/Vertex access for this plan |
| OpenAI TTS file | unobserved | unobserved | not in text token totals | unobserved | not run: operator prohibited direct OpenAI API access for this plan |

The current accepted run contains 36 raw traces, 36 provider-attempt IDs, and
36 distinct production-archived threads. It has zero failed, missing, or
malformed trace/thread/scope/attempt records. Every trace is exactly `codex` /
`gpt-5.6-sol` / actual transport `online` / effort `xhigh` and carries the
required task role, PromptSpec/schema/SDK/runtime identity, completed terminal
outcome, and passed no-tool attestation. Every nodeid reports zero token-limit,
transient API, transient JSON, and missing-parse retries. The six content
service stores contain zero batch rows; their 20 stage calls all succeeded
online, and their quality events are accepted. The canary scope intentionally
records `provider_default` as requested transport while independently
attesting that the resolved transport was `online`.

This is current live acceptance of the exact shared-schema-v11/two-note Codex
production success flow plus lifecycle/isolation, strict marker preservation,
five-pair injection resistance, no-tool policy, provider attribution, and
production archival. It is not qualified human linguistic review, does not
promote pending human fixtures, does not claim Google/Vertex/direct OpenAI/TTS
compatibility, and does not live-exercise every failure-only archive/shutdown
branch. Those failure branches remain covered offline by
`tests/unit/test_llm_codex_client.py` and `tests/unit/test_shutdown_behavior.py`.

For historical comparison, the preceding v10 runs contain 28 independently
audited raw traces, provider-attempt IDs, and distinct production-archived
threads. Any later live execution still requires new approval under `LT16`;
accepted run IDs never confer reusable authorization.

## 8. Test Coverage Status

Direct offline infrastructure guards:

- `tests/unit/test_live_test_infrastructure.py`;
- `tests/unit/test_live_parallel_support.py`;
- `tests/unit/test_live_trace_attestation.py`;
- `tests/unit/test_live_trace_audit_script.py`;
- `tests/unit/test_live_codex_isolation.py`;
- `tests/unit/test_live_llm_spies.py`;
- `tests/integration/test_live_test_infrastructure.py`.

Real external boundaries:

- `tests/live/test_korp_client_live.py`;
- `tests/live/test_codex_thread_scopes_live.py`;
- `tests/live/test_grammar_notes_live.py`;
- `tests/live/test_prefetch_pipeline_live.py`;
- `tests/live/test_tts_openai_live.py`.

Recorded external evidence covers the current complete Codex text-LLM manifest
in run `20260826_163841_27243`, including both current shared-schema-v11 supply
rows, all four two-note grammar-card rows, and both fresh-attempt canaries. The
Google-only and OpenAI-audio rows remain collected but were deliberately not
executed in this scope.

The direct OpenAI and Google portions of the 2026-08-26 legacy-provider
hardening still have offline evidence only. The current run is Codex
non-regression evidence, not legacy-adapter compatibility evidence. Accordingly,
external Gemini compatibility remains unclaimed and requires a later, independently
approved Google scope under `LT16`; Codex approval cannot be reused for it.
Google/Vertex live execution is explicitly prohibited for this Codex-only scope.

Operational process cleanup and human approval remain runbook/operator duties;
unit tests pin runner/fixture behavior but cannot grant authority.

## 9. Stop Condition

A live result is valid only when its exact scope/provider was separately
approved, pre-launch and monitoring rules were followed, all selected nodeids
passed without skips/token-limit events, trace and provider/job evidence is
complete, and any Google/GCS cleanup followed evidence collection. Production
wipe/cutover requires another explicit approval and is outside live approval.
