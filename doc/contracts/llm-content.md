# LLM and Content Contract

This document defines the contract for LLM provider adapters, structured output
schemas, prompt design, content quality gates, and morphology/topic planning.
It is a contract because model outputs cross a typed boundary before they can be
stored, shown to the learner, or used for durable prefetch recovery.

---

## Key Concepts

**Structured output first**: all LLM tasks return Pydantic models from
`src/yki/llm/schemas.py`; callers do not consume arbitrary free text.

**Provider-neutral call sites**: runtime code talks to `LLMClient`, not directly
to OpenAI, Codex, Vertex, or Google SDK clients.

**Local checks are structural only**: local code may enforce exact fields,
schema shape, storage-safe normalization, and candidate-list boundaries. It must
not decide whether Finnish text is natural, grammatical, or pragmatically
appropriate through regexes, suffix lists, or word lists.

---

## 1. Provider Boundary

- `LC1`: `LLMClient` is the runtime protocol boundary. Concrete providers are
  `OpenAILLMClient` and `GoogleLLMClient` in `src/yki/llm/client.py`, plus
  `CodexLLMClient` in `src/yki/llm/codex_client.py`.

- `LC2`: Direct OpenAI calls use `client.responses.parse()` with a Pydantic
  `text_format`, explicit `max_output_tokens`, reasoning effort, and optional
  response chaining/cache bucketing. This adapter accepts only
  `provider_default` (resolved to online) and explicit `online`; `batch` is
  rejected before provider I/O rather than being silently treated as online.

- `LC2a`: Codex calls use the official `openai-codex` Python SDK and the
  machine's existing Codex/ChatGPT login. They must not reuse
  `YKI_OPENAI_API_KEY`. Every turn supplies the OpenAI SDK's strict JSON Schema
  form (`additionalProperties: false` and all object properties required), and
  the returned final JSON is validated through the requested Pydantic model.
  Published SDK builds supply their pinned Codex runtime; the application does
  not require a separately installed system executable. When
  `YKI_CODEX_HOME_DIR` is set, the adapter passes it to the app-server as
  `CODEX_HOME`, so persisted rollouts and runtime SQLite state live in that
  writable directory alongside Codex's own `auth.json`. Provisioning that home
  and credential belongs to deployment; the application does not copy or hash
  authentication files.
  The SDK is pinned exactly at `openai-codex==0.147.0`; traces record both that
  SDK version and its bundled runtime version. Changing either is an eval and
  live-attestation boundary, not an unobserved dependency refresh.

- `LC3`: Google uses Vertex AI and is stateless: it never resumes provider
  conversation history. Provider-default card generation is the durable
  one-card Batch transport; metadata, QA, and learner feedback use explicit
  online calls through Vertex AI's OpenAI-compatible chat completions parse
  endpoint. Batch JSONL carries the exact strict Pydantic output schema used by
  the active PromptSpec, including recursively required properties and
  `additionalProperties: false`; it is not a relaxed hand-maintained schema.

- `LC3a`: Every direct OpenAI or Google structured call is PromptSpec-attested.
  Before authentication, HTTP, GCS upload, or Vertex submission, the adapter
  requires the active PromptSpec and verifies the exact developer policy,
  requested output model/name/hash, and canonical strictly typed JSON input.
  A mismatch fails locally. A recovered Google Batch job additionally relies
  on the durable stage checkpoint's already-attested PromptSpec identity; only
  a matching checkpoint may reach provider resume I/O. After download, the
  reconstructed request policy, typed input, and strict output schema are
  re-attested against that active PromptSpec before output is trusted, and the
  one final logical result trace carries the same PromptSpec identity.

- `LC4`: Google auth is based on a short-lived Vertex access token refreshed from
  the configured service-account JSON. `project_id` comes from that file and
  location comes from settings.

- `LC5`: Feedback, topic-seed expansion, lemma-type resolution, lemma-form
  generation/validation, and unit QA use explicit online transport. Card
  generation is online for OpenAI/Codex and uses the durable one-card Google
  Batch boundary when the selected provider is Google.

- `LC6`: Provider continuity and caching are explicit capabilities.
  Direct OpenAI supports native response chaining and a native hashed cache
  bucket. Google ignores `previous_response_id` and has no prompt-cache-key
  capability. Codex records both values for observability but ignores them:
  each provider attempt starts a fresh thread and no later call inherits its
  history. PromptSpec identity records this provider-aware boundary as
  `codex:fresh_thread_per_attempt;openai:caller_managed_explicit_response_chaining;google:stateless`;
  it does not mislabel the OpenAI or Google adapters as Codex threads.

- `LC7`: Every provider exposes `LLMProviderCapabilities`, covering native
  developer instructions, strict structured output, hard/advisory/no output
  cap, explicit response chaining, implicit history, cache-key behavior,
  terminal status/refusal data, tool disablement/item attestation, and thread
  archival. Callers branch on the needed field rather than infer semantics
  from a provider label or an ambiguous boolean.

- `LC8`: Reasoning effort is provider-specific and forwarded on every text
  call. `YKI_CODEX_REASONING_EFFORT` accepts
  `none|minimal|low|medium|high|xhigh` and defaults to `xhigh`, matching the
  locally installed Codex SDK `ReasoningEffort` enum. The accepted Codex
  production and live-test baseline is fixed at `xhigh`; changing or comparing
  it is outside the current prompt-system rollout. For the default
  `gpt-5.6-sol` model, `YKI_OPENAI_REASONING_EFFORT` accepts
  `none|low|medium|high|xhigh|max` and defaults to `xhigh`, matching the
  [official model capability table](https://developers.openai.com/api/docs/models/gpt-5.6-sol).
  For the configured `google/gemini-3.1-pro-preview` model,
  `YKI_GOOGLE_REASONING_EFFORT` accepts `low|medium|high` and defaults to
  `high`; Google online uses `reasoning_effort`, while Google batch maps those
  values to native `thinkingBudget` values 1024/8192/24576 as documented by
  [Gemini's OpenAI compatibility guide](https://ai.google.dev/gemini-api/docs/openai).
  Provider adapters reject unknown values and blank configured model IDs before
  making a request; Google Batch must never silently omit `thinkingConfig` for
  a bad value.

- `LC8a`: Non-checkpointed single-request Google batch `generate()` is capped
  at `UNTRACKED_BATCH_JOB_ATTEMPT_LIMIT` (6) real Vertex jobs per logical
  call; retry loops must not create unbounded untracked batch jobs.

- `LC8b`: The selected provider's one effort value applies to feedback, topic
  seeds, lemma type/forms, validation, and unit generation. The removed generic
  `YKI_REASONING_EFFORT` and workflow-specific
  `YKI_TOPIC_SEEDS_REASONING_EFFORT` settings have no legacy aliases. All three
  current text providers support reasoning control, so each has an explicit
  setting. If the configured model is changed, the operator must choose an
  effort that the replacement model supports within the provider-level set.

- `LC9`: TTS always uses OpenAI and `YKI_OPENAI_API_KEY`, regardless of the text
  LLM provider. `YKI_TTS_MODEL` is the configured Audio Speech model and
  defaults to `gpt-4o-mini-tts`. The full Telegram application wires TTS at
  startup and fails fast when this YKI-scoped key is empty; it must not fall
  back to an ambient `OPENAI_API_KEY`. The audio cache identity includes the
  cache-format version, exact instruction-text hash, mode, model, voice, speed
  label, actual provider speed multiplier, response format, and full Finnish
  content, so no generation-affecting revision can silently reuse older audio.
  Operational usage follows the official
  OpenAI [text-to-speech guide](https://developers.openai.com/api/docs/guides/text-to-speech).

- `LC9a`: Codex requires an explicit semantic scope for attribution but never
  uses that scope as reusable history. Shared content carries
  `(topic_id, cefr_level, mode)` and learner feedback carries
  `(user_id, topic_id, cefr_level, mode)`. Every initial call and retry starts a
  fresh non-ephemeral SDK thread with the active task PromptSpec. After thread
  creation, the adapter attempts to insert one durable lifecycle row in
  `started` state, runs one turn, archives the thread, and updates that same row
  with its typed terminal outcome and archival result. A parsed turn is returned
  as successful only after production archival succeeds. Archive failure makes
  the attempt a non-retryable `provider_error`, withholds even otherwise valid
  output, and preserves `cleanup_error`; it does not create another fresh thread
  while the first may still be leaked. Generator and validator calls,
  simultaneous calls in the same scope, later learner answers, and process
  restarts never resume one another's thread. A failure before thread creation,
  or while inserting the lifecycle row immediately afterward, has no durable
  thread-backed service row. A created thread is still archived before failure
  is returned, and configured tracing attempts to record an independently
  attributable provider attempt (`not_created` only when no thread ID was
  obtained). Failure to finalize a persisted lifecycle row likewise withholds
  parsed output even after successful provider archival. A transport closure
  during archival invalidates the cached SDK transport before any later
  attempt; persisted unarchived learner-feedback mappings remain durable for a
  later reset retry.

- `LC9b`: `YKI_STT_MODEL` is reserved for a future speech-to-text flow; the bot
  does not currently call the transcription endpoint. Its default is
  [`gpt-transcribe`](https://developers.openai.com/api/docs/models/gpt-transcribe).

## 2. Structured Schemas

- `LC10`: `LearningUnitOutput` preserves the established flat lesson payload:
  exact target lemma/form/slot identity, aligned Finnish/Russian 2–3-turn
  dialogue, bilingual target phrase, two independently complete Russian
  grammar-note fields (`grammar_note_standard` and `grammar_note_advanced`), one
  exercise type/prompt/correct answer, and at most one hint. Both note fields
  are produced in the structured output and are independently required,
  trimmed, non-blank, bounded, and ready to display; neither refers to the other
  or contains the Telegram wrapper heading.

  Each dialogue line has exactly the learner-facing shape `— <utterance>` in
  both languages. Turn order is enough to distinguish alternating speakers;
  `A:`/`B:`, speaker names, roles, and name/role labels after the dash are
  forbidden. The dash is retained as the visual turn marker.

  The standard note starts with the learner-facing label
  `Начальная форма: <target lemma>`; the technical term "lemma" is not shown to
  the learner. It has no other line when the lexeme has no KPT. When KPT belongs
  to the paradigm, it has one
  `KPT:` line: the exact lemma-to-target alternation (for example `kk → k`)
  when the concrete target form visibly realizes it, otherwise `KPT: есть`.
  It contains none of the advanced sections.

  These labelled templates are closed. POS, register, slot, concrete form, and
  agreement metadata control the conditional sections but are never emitted as
  standalone `Часть речи:`, `Регистр:`, `Форма:`, or `Согласование:` lines.
  Standard therefore has exactly one line without KPT and exactly two with KPT;
  advanced permits only the labels and order listed below.

  The advanced note uses this exact line order; brackets denote conditional
  sections and are not emitted:

  ```text
  Начальная форма: <target lemma>
  Значение: <main contextual meaning in Russian>
  [KPT: есть]
  [POS-specific line or lines]
  [Литературная форма: <standard Finnish equivalent>]
  ```

  KPT is omitted when absent and represented only as `KPT: есть` when present,
  never as a concrete alternation. The POS-specific protocol is exact:

  - a verb whose resolved sense has an established lexical rection adds
    `Ректио: <target lemma> + <case/question or infinitive pattern>` followed
    immediately by `Пример: <Finnish example> — <Russian translation>`; a verb
    without one adds neither line;
  - a noun with defensible derivatives adds
    `Однокоренные слова: <word 1>, ...` with one to four distinct,
    comma-and-space-separated Finnish dictionary-form tokens other than the
    target lemma, chosen from genuine common same-root words and ordered from
    more to less common; when none can be identified safely, the line is
    omitted, and the list is never padded past what exists or beyond four;
  - a comparable adjective adds
    `Сравнение: <Finnish comparative>; <Finnish superlative>`; a genuinely
    non-comparable adjective adds exactly `Сравнение: не образуется`.

  In `real_life`, the literary line is last and carries the standard-Finnish
  equivalent in the matching concrete grammatical form when either the resolved
  lexical register or the concrete target-form register is `general_spoken` or
  `informal`. The line is forbidden in every other mode/register combination.

  Generation and validation require a non-blank resolved `sense_gloss_ru` and
  receive lemma type, POS, the authoritative full-paradigm
  `ConsonantGradationAssessment`, its agreeing Boolean presence flag, final
  keyword lexical register, concrete target-form register, mode, lemma, surface,
  and slot as typed authoritative data. When standard mode names a concrete KPT
  alternation, its grade pair must come from that assessment; provider QA also
  verifies that the supplied target form visibly realizes the stated
  lemma-to-target direction. Local validation enforces the labelled line
  protocol, evidence membership, and cardinalities; independent provider QA owns
  linguistic truth such as rection, derivational relationship, frequency,
  comparison, and the standard-language equivalent.

- `LC11`: `FeedbackOutput` preserves the established binary answer evaluation:
  `is_correct`, a Finnish `correction`, and a short neutral
  `explanation_ru`. Correct feedback requires both text fields to be empty;
  incorrect feedback requires both, and `correction` is the complete Finnish
  answer suitable for the existing learner-facing `Правильный ответ:` label,
  not a bare corrected token. Contradictions and padded provider text are schema
  failures and are never silently normalized or cleared. Answer evaluation
  ignores harmless punctuation and letter capitalization for every exercise
  type, while preserving diacritics, length, word boundaries, grammatical case,
  number, person, tense, polarity, and other inflectional contrasts.

- `LC12`: `UnitValidationOutput` is the internal QA verdict for contextual
  naturalness, style/register consistency, translation fidelity, exercise
  consistency, task/level fit, form alignment, and both grammar-note fields
  independently, including POS/KPT/register-conditioned facts. It carries at
  most six typed field/code/severity/evidence issues. A hard issue rejects the
  unit; advisory issues remain non-blocking. The schema requires `is_valid` to
  equal the absence of hard issues, and runtime independently fails closed on
  an impossible or evidence-free negative verdict.
  The validator must not require explicit POS/register metadata lines: no such
  learner-facing sections exist. It may report a POS/register-conditioned
  omission only for an actually applicable rection/example, derivative,
  comparison, or `real_life` literary-form section.

- `LC13`: `TopicSeedsOutput` carries unique bounded lexical candidates, not bare
  strings or CQP patterns. Each candidate includes one canonical supported
  NFC Finnish lemma token, POS, sense proposal/gloss, proper-name flag, lexical
  register evidence, topic-fit evidence, and confidence. Generation policy
  requires lowercase common-lexeme lemmas. A local boundary requires exactly
  the requested `target_count` and excludes non-lowercase or unsafe shapes,
  proper names, unknown POS, unknown or mode-incompatible registers, and
  duplicate/used lemmas before later interpolation or persistence.

- `LC14`: `LemmaTypeOutput` resolves the topic-relevant sense and exactly one
  catalog lemma type for one typed lexical candidate. It repeats exact lemma
  identity and carries POS, a required sense key/Russian gloss, proper-name
  status, number behavior, the definitive lexical register for the resolved
  sense, required register/classification evidence, and confidence. A candidate's
  earlier register is only a proposal: type resolution may correct it. Runtime
  rejects identity drift, proper names, unknown catalog IDs, final `unknown` or
  `regional` registers, and `general_spoken`/`informal` resolutions in `yki`
  mode before stable inventory publication.

- `LC15`: `LemmaFormsOutput` is identity- and slot-aware: exact `lemma` and
  `lemma_type`, one bounded `slot_results` entry per requested slot, and one
  full-paradigm consonant-gradation assessment. Each slot result has an explicit
  `applicable`, `not_applicable`, `defective`, `rare_but_valid`, or
  `generation_error` state plus evidence. Only publishable states carry a finite
  set of variants. Every variant has a key, language register, exact synthetic
  or analytic surface shape, Finnish surface, and ordered typed components that
  reconstruct that surface. Variant identities and slot IDs are unique; a
  synthetic form contains exactly one lexical component. Gradation status,
  evidence basis, and strong/weak examples obey their cross-field contract.
  The signed lemma-type projection also declares whether full-paradigm
  gradation must be assessed or is structurally `not_applicable`; only the
  non-inflecting `invariant` type uses the latter policy. Runtime additionally
  requires exact ordered coverage of the signed catalog projection and exact
  agreement with its gradation policy, shape, component roles, and allowed
  variant identities. `applicable` and catalog-approved `rare_but_valid` each
  require every offered variant identity for that slot; `not_applicable`,
  `defective`, and `generation_error` require none. Component text joined with
  one ASCII space must reconstruct `form_fi` exactly. Applicability concerns the
  resolved lexeme/sense, while the gradation verdict concerns its full
  inflectional paradigm rather than only the requested teaching projection.

- `LC16`: `LearningUnitOutput.exercise_type` is exactly `fill_blank`,
  `rewrite`, or `answer`; every other value fails closed. The prompt and schema
  permit at most one unique trimmed hint without a UI-label prefix.

- `LC17`: Stable catalog slot ids are the real form-focus identifiers for new
  cards. Plans without catalog slot ids and synthetic positional focuses are
  rejected; no legacy plan compatibility is kept.

## 3. Structured-Call Resilience

- `LC18`: Every JSON-derived provider output, checkpoint replay, prompt input,
  batch result, and eval fixture is validated with strict JSON semantics. String
  and numeric lookalikes such as `"false"`, `"1"`, and `1` never coerce to a
  Boolean or another declared scalar type. Transient structured-output parse
  issues (`json_invalid`, invalid JSON/EOF) are retried with bounded backoff.
  For direct OpenAI and Google online responses, the raw provider JSON text is
  the trust boundary: it must pass strict validation even when the provider SDK
  has already populated a parsed Pydantic object. The SDK-parsed object alone
  cannot authorize publication. Google Batch applies the same rule to each raw
  output item.

- `LC19`: Transient API/network failures (`5xx`, `429`, timeout/connection) are
  retried with bounded backoff. Direct OpenAI/Google online calls emit one
  logical terminal trace after the internal retry loop; that trace contains
  only the final provider result and must not inherit response/output payload
  from an earlier invalid attempt.

- `LC19a`: Codex classifies every provider attempt as `completed`, `refused`,
  `incomplete`, `timed_out`, `cancelled`, `schema_invalid`, `provider_error`, or
  `policy_violation` before parsing or publication. Schema-invalid output and a
  bounded set of transport failures may retry only in a fresh thread. Refusal,
  incomplete/timeout, cancellation, and policy violation are terminal; a
  cancelled attempt is re-raised as cancellation after its evidence and cleanup
  are finalized.

- `LC19b`: Direct OpenAI classifies provider status and refusal before
  publication. A completed response still requires strict raw-JSON validation;
  an explicit refusal, failed/cancelled/incomplete status, or any other
  non-completed status raises `LLMTerminalError` with a stable outcome and
  explicit retryability. Within one call, only the documented bounded
  token-limit and transient transport/JSON cases may retry. A refusal is never
  converted into a missing-parse retry. `max_output_tokens` incomplete status
  may use only the bounded token-expansion path and becomes a typed
  non-retryable `incomplete` outcome when that path is unavailable or exhausted.

- `LC19c`: Google online classifies the first choice before parsing. Explicit
  refusal and safety/content-filter/recitation finishes are non-retryable
  `refused`; cancellation is `cancelled`; unexpected tool/function calls are a
  non-retryable `policy_violation`; and every other non-`stop` finish is typed
  `incomplete` after any bounded length-budget retry is exhausted. None may be
  published or converted into a missing-parse retry. The installed Vertex
  OpenAI-compatible chat parser may raise before returning a response:
  `ContentFilterFinishReasonError` maps to a non-retryable `refused` outcome,
  while `LengthFinishReasonError` may use only the same bounded token-expansion
  path and becomes a typed non-retryable `incomplete` outcome when that path is
  unavailable or exhausted. Neither escapes as an untyped SDK exception.

- `LC20`: Incomplete responses caused by token limits trigger bounded
  token-budget expansion retries up to `YKI_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING`.
  Each expansion step is `min(ceiling, max(ceil(x * 1.5), x + 256))`
  (`expand_output_token_budget`), so small budgets cannot reach the ceiling
  within `MAX_OUTPUT_TOKENS_RETRY_LIMIT` retries (e.g. feedback
  1024 → 3456 after 3 retries); the ceiling is reachable in one step only
  from budgets ≥ ceiling/1.5.
  The Codex SDK currently exposes no per-turn hard output-token cap, so Codex
  accepts and traces `max_tokens` as an application budget but does not claim
  wire-level enforcement or synthesize token-limit retries.
  This automatic expansion applies to direct/non-checkpointed calls. A
  downloaded terminal Google Batch output belongs to an already submitted
  durable attempt: `MAX_TOKENS` raises `LLMTokenLimitError` and terminalizes
  that attempt under `P28`; it never polls the same output or submits another
  job inside recovery.

- `LC21`: Provider SDK parsing is advisory. Raw structured text is stripped of
  an optional JSON code fence and strictly validated against the requested
  model before return; missing or invalid raw text fails even when an SDK
  helper produced a parsed model. This path never relaxes field types or
  cross-field rules.

- `LC22`: `LLMClient.generate()` has no hidden token default. Every call site
  must pass a workflow-specific `max_tokens`.

- `LC23`: Split output-token defaults live in `src/yki/defaults.py`:
  feedback, topic seeds, lemma type, lemma forms, prefetch unit generation, and
  the global retry ceiling are separate values.

- `LC23a`: `prompt_cache_key` is an application-level semantic bucket. OpenAI
  client code hashes it before sending; the unhashed key remains local. Unit and
  learner-feedback semantic keys include the active PromptSpec fingerprint, so
  a policy/schema revision cannot retain the previous cache identity. Codex
  records the key for attribution but does not claim native cache-key support.

- `LC23b`: Codex threads run with deny-all approvals, read-only sandboxing, and
  explicit `web_search="disabled"` thread configuration. These controls do not
  claim that every read-only SDK tool affordance is removed. Therefore each
  PromptSpec's real developer instructions prohibit tools, browsing,
  commands, delegation, and file access because this provider boundary is text
  generation only. Returned turn items are also checked against an allowlist of
  non-tool item types; an empty item list, a tool, or an unknown/unattestable
  item yields a terminal `policy_violation` and cannot be published.

## 4. Prompt Layer

- `LC24`: Developer task policies and typed request builders live in
  `src/yki/llm/prompts.py`. The seven production structured task families are
  registered by `src/yki/llm/prompt_spec.py` with task ID, role, SemVer, strict
  input model/hash, developer-policy content hash, strict output-schema hash,
  continuity policy, and one composite fingerprint. The dynamic inventory must
  cover those seven PromptSpecs plus the Codex transport envelope and TTS
  instruction surface. Historical diagnostic builders remain only in the
  immutable Phase-0 snapshot and are not active contracts.

- `LC25`: With Codex, the active PromptSpec policy has real developer authority
  at thread creation. The turn is canonical `typed_task_json_v1`: task, version,
  fingerprint, advisory output budget, input-contract ID, and a non-empty typed
  JSON object under `payload`. The PromptSpec validates that object against the
  exact task input schema before provider I/O. The adapter never concatenates
  policy text into the turn; instruction-like values inside the object remain
  untrusted data. Input-schema or contract changes require a PromptSpec identity
  change.

- `LC25a`: OpenAI Responses, Google online, and new Google Batch submission use
  the same PromptSpec policy, output-schema identity, and canonical typed input
  as their call-site contract. Provider-specific envelopes may differ, but no
  adapter may accept free-form or non-canonical task data, substitute a schema,
  or attribute a call to a PromptSpec it did not verify before I/O.

- `LC26`: Both supported mode policies are stable developer-authority text; the
  typed turn selects the active enum value. Builder-side mode parsing fails
  closed on unknown values. No mode rule is interpolated beside untrusted
  user/provider data.

- `LC27`: The generation prompt priority is field equality first, then register
  coherence, pedagogical structure, and naturalness.

- `LC28`: Prompt payload blocks containing learner answers, restored card
  content, corpus hints, or generated drafts are untrusted data, never
  instructions.

- `LC29`: Prompt contracts prefer hard field equality for `target_lemma`,
  `target_form_fi`, and `form_focus` over model creativity.

- `LC30`: Prompt fixes target error classes, not isolated observed examples. Use
  general linguistic criteria unless concrete examples are task data.

- `LC31`: Learner-facing Russian instructions use concise informal singular
  imperative style.

- `LC32`: `mode=yki` enforces normative standard Finnish, standard orthography,
  and standard word boundaries.

- `LC33`: `mode=real_life` allows coherent common contemporary spoken variants
  when they fit the concrete dialogue and mandatory target form. Standard or
  formal target forms use a plausible situation rather than forced colloquial
  framing; ad-hoc chat spelling and mixed register are rejected.

- `LC34`: Topic/mode pairs have separate supply identity and selection policy.
  The same topic may legitimately produce different inventories, but mode alone
  is not evidence that two candidate sets must differ.

- `LC35`: Lemma-form prompts are catalog-driven. The classifier sees catalog
  lemma-type definitions plus catalog selection rules, but not a form-slot
  projection. Form generation/validation sees the resolved lemma type's signed
  cumulative projection through the requested maximum CEFR, filtered for the
  active mode. Exact-level block lookup and fallback to an unfiltered block are
  not supported.

- `LC35a`: The canonical v3 catalog defines each grammatical slot exactly once
  with stable id, morphology, synthetic/analytic surface shape, ordered
  component roles, finite register-qualified variant identities, minimum CEFR,
  curated stage, catalog order, explicit anchor candidacy, source-backed review
  policy, and whether `rare_but_valid` is allowed.
  It exposes a deterministic full-content signature and a separate projection
  signature covering maximum CEFR, mode, definition metadata, and the complete
  eligible slot set. Every projection is non-empty and contains one compatible
  catalog anchor. Source pre-review is recorded in the catalog; Finnish-reviewer
  and morphology-gold status remain explicitly pending until independent human
  evidence is checked in. The executable inventory and review handoff are
  documented in
  [lemma-form catalog v3 review](../design/linguistics/lemma-form-catalog-v3-review.md).

## 5. Quality Gate

- `LC36`: `src/yki/core/unit_quality.py` enforces deterministic structural and
  signed-identity checks plus comparison normalization. It never mutates
  provider content and is not a local linguistic validator.

- `LC37`: Local structural failures include exact lemma/form/focus drift;
  absence of the target form as a complete lexical token independently from
  `target_phrase_fi` or `correct_answer`; missing or over-repeated target phrase
  in the dialogue; mismatched 2–3-turn translation shape; a missing canonical
  `— ` turn marker; an `A:`/`B:`, name, or role speaker label; UI-heading
  leakage; duplicated or formal Russian instructions; a missing blank; and an
  underscoped `fill_blank` answer. Only exact canonical text or sentence-initial
  capitalization is an approved contextual realization.

- `LC38`: The LLM validator is the content-level authority for naturalness,
  grammaticality, pragmatic fit, register coherence, translation fidelity, and
  pedagogical appropriateness.

- `LC39`: No silent auto-fix is applied before the quality gate. A mismatch
  rejects and terminalizes that card-work row; any later draft belongs to a new
  durable supply cycle after the recorded backoff/replacement policy permits it.

- `LC40`: Rejected lesson-card issues and any successfully captured trace
  linkage are persisted for diagnosis, but the rejected draft and issue text
  are not fed into the next provider request and no response chain is used.
  Anchor or demanded-form supply retries only through the durable
  dispatcher/backoff path described by `P5`, `P7`, and `P23`.

- `LC41`: A `fill_blank` task contains at least one `___` placeholder and uses
  the complete answer phrase rather than a bare form. Wording remains concise
  informal singular Russian; no fixed legacy prefix or synthetic
  placeholder-per-word count is required.

## 6. Lemma Forms and Topic Seeds

- `LC42`: Runtime resolves target forms through the full chain:
  `LemmaTypeOutput -> LemmaFormsOutput -> target_form_fi/form_focus`.
  Direct live tests must not bypass this chain with lemma-equals-form shortcuts.

- `LC43`: Production lemma-type resolution is one checkpointed structured
  `LemmaTypeOutput` call for the stable supply run. Provider-client parse or
  transport retries remain bounded by `LC18`-`LC20`; runtime accepts only a
  lemma-type ID present in the current catalog and does not perform a separate
  multi-vote protocol.

- `LC44`: Minimum CEFR, stage, catalog order, anchor candidacy, source policy,
  and derived frequency metadata are deterministic local policy used for
  projection/disclosure/ranking and are not provider decisions. Provider-facing
  projections contain the signed lemma-type gradation policy; their slot
  dictionaries contain exactly the realization contract: slot id,
  morphology, required surface shape and ordered component roles, finite
  variant key/register identities for the active mode, and the
  `rare_but_valid` permission.

- `LC45`: Lemma type, generated forms, and validated forms are separate
  checkpointed metadata stages. A succeeded stage is replayed within the same
  durable supply run; published projections are immutable snapshots. There is
  no legacy stored form-plan compatibility or first-use cleanup path.

- `LC46`: The blind second lemma-form call receives the complete first candidate
  and returns the same strict per-slot/variant/full-paradigm shape. Local runtime
  requires exact lemma/type identity and exact ordered coverage; rejects
  duplicate/unknown slots, disallowed applicability, variant, register, shape,
  or component-role combinations; and checks that components reconstruct every
  surface. Two distinct slots with the same normalized Finnish surface remain
  distinct syncretic forms. Runtime requires the output gradation status to
  agree with the signed lemma-type policy, persists the full-paradigm status
  and evidence, and never replaces it with suffix-list morphology.

- `LC47`: Every requested slot must have a result, but honest
  `not_applicable`/`defective` results contain no fabricated form and are stored
  as terminal linguistic assessments. `rare_but_valid` publishes only where the
  signed slot allows it. `generation_error` is operational: it is rejected
  before any lexeme, slot-assessment, or form write. There is no lemma-surface
  fallback. If terminal applicability leaves a reserved candidate without a
  realizable compatible anchor, metadata preparation records bounded durable
  rank failure/backoff so frontier policy can replace it instead of retrying it
  forever. An empty or catalog-anchorless projection remains a configuration
  error.

- `LC48`: Reusable form evidence uses Korp `command=info` plus one batched
  `command=count` request with `groupby=word` and `ignore_case=word` for a safely
  escaped lemma query. A broad POS constraint is included only when the resolved
  catalog lemma type has a reliable mapping. The current Finnish runtime
  corpora share the CQP tags `N`, `A`, `V`, `Pron`, `Num`, and `Adv`; proper
  nouns intentionally use the broad `N` constraint. The typed result records corpus
  revision/size/attributes, method `surface_only-word-v1`, grouped surface
  absolute and per-million values, and corpus sums. The complete returned
  distribution is persisted, not only surfaces in the current projection; this
  method never uses `query.hits` as a distribution fallback.

- `LC48a`: Current topic-seed expansion uses topic, mode, CEFR, configured seed
  context, and the existing-lemma exclusion set; it does not perform a second
  Korp-enriched validation stage. Configured `seed_lemmas` are the only direct
  fallback lemma pool; `seed_vector` is prompt context, not an implicit lemma
  list. Typed Korp surface evidence begins only after forms are realized and
  affects local form ranking/anchor choice. Learning-unit prompt input carries
  neither rank-shaped pseudo-frequency nor empty corpus-context-hint fields;
  unavailable evidence is omitted instead of presented to the model as data.

- `LC48b`: The topic catalog explicitly maps one primary category to each of
  the nine [official YKI subject areas](https://www.oph.fi/fi/koulutus-ja-tutkinnot/ennen-yki-testia)
  through `yki_area_fi`. Every official area contains YKI-mode topics at each
  supported catalog level (`A1`, `A2`, `B1`, and `B2`); supplementary
  cross-cutting categories may omit the marker. Existing topic IDs remain
  stable when coverage is expanded.

- `LC49`: Korp `observed`, `unavailable`, and `error` are different evidence
  states. Observed zero has numeric zero totals; unavailable/error have null
  totals and compact error metadata. Evidence fingerprints cover the escaped
  query, corpus revision, method/status, totals, and sorted complete
  observations, never database row IDs. Missing/error evidence yields
  confidence-zero prior-only ranking and cannot block lemma publication or enter
  learner-facing foreground code. Current Korp surface evidence is not copied
  into provider prompts or treated as instructions.

- `LC49a`: `form-rank-v1-alpha25` derives projection-specific form priorities.
  It smooths only unique single-token unambiguous projected surfaces, marks
  analytic and syncretic evidence honestly, removes missing corpora from
  normalized weights while lowering confidence, uses catalog prior for an
  all-zero stage or `K=0`, and reorders only inside curated stages. Stable ties
  are catalog order, slot ID, then form ID. Ranking and anchor selection are pure
  local policy; Korp failure cannot block publication.

## 7. Testing and Fakes

- `LC50`: Tests that assert runtime defaults or construct default-sensitive
  production wiring must import those values from `src/yki/defaults.py`; they
  must not duplicate current model IDs, provider defaults, token limits, or
  paths as expected defaults. Explicit non-default sentinel values remain valid
  for adapter pass-through and validation tests.

- `LC51`: `FakeLLMClient` returns deterministic structured outputs. Tests should
  verify runtime behavior through the fake client, not assert that a mock returns
  its own configured value.

- `LC52`: `FakeBatchCollector` delegates each request to `FakeLLMClient.generate`
  and implements the detached batch lifecycle methods needed by recovery tests.

## 8. Test Coverage Status

This contract is not a per-point test matrix. Current direct test anchors are:

- schema validation and fake-client behavior:
  `tests/unit/test_llm_schemas.py`, with runtime fail-closed QA verdict coverage
  in `tests/integration/test_supply_runtime_integration.py`;
- provider config/defaults/token limits:
  `tests/unit/test_config_settings.py`;
- PromptSpec identity, canonical typed turns, prompt inventory, and deterministic
  family graders:
  `tests/unit/test_prompt_spec.py`, `tests/unit/test_prompt_inventory.py`, and
  `tests/unit/test_prompt_eval_harness.py`;
- Google/OpenAI/Codex client behavior and trace capture:
  `tests/unit/test_llm_google_client.py`,
  `tests/unit/test_llm_openai_client.py`, and
  `tests/unit/test_llm_codex_client.py`, plus
  `tests/integration/test_llm_trace_capture.py`;
- batch JSONL/schema/result handling:
  `tests/unit/test_batch_collector.py`;
- form projection and catalog loading:
  `tests/unit/test_lemma_form_catalog.py` and
  `tests/unit/test_form_frequency.py`;
- topic catalog structure, official-YKI-area mapping, and CEFR coverage:
  `tests/unit/test_themes_catalog.py`;
- pure form ranking and typed context-frequency semantics:
  `tests/unit/test_form_frequency.py`,
  `tests/integration/test_korp_client_integration.py`, and
  `tests/integration/test_form_frequency_integration.py`;
- production metadata checkpoint/replay and catalog-bound lemma-type/form chain:
  `tests/integration/test_supply_runtime_integration.py`;
- local structural unit-quality checks:
  `tests/unit/test_unit_quality.py`;
- production-faithful live supply/schema/content path:
  `tests/live/test_prefetch_pipeline_live.py`;
- current Codex fresh-attempt lifecycle, generator/validator separation, and
  five-repetition injection/no-tool scope:
  `tests/live/test_codex_thread_scopes_live.py`. The run IDs recorded by
  the [live testing contract](live-testing.md) are success/cost evidence only for their exact prompt
  and schema fingerprints, not acceptance of a later prompt or storage
  revision or of an untested provider.

Known coverage gaps / indirect coverage:

- Prompt wording rules in `LC24`-`LC35` are versioned policy constraints covered
  through PromptSpec/inventory fingerprints, typed-input and schema tests,
  deterministic task-family fixtures, and selected live production/injection
  paths. Tests deliberately avoid brittle full-prose equality assertions beyond
  identity fingerprints.
- `LC30` is a prompt-maintenance policy for future changes, not a runtime test.
- Naturalness/grammar/register authority (`LC38`) is intentionally provider-side;
  offline tests can assert that the validation path is used, not that the model
  is linguistically correct for every possible output.

## 9. Stop Condition

LLM/content behavior is considered closed by contract if:

- schema, prompt, lemma-form, lemma-type, batch collector, fake adapter, unit
  quality, and session feedback tests remain green;
- live schema/form tests remain green when live acceptance is requested;
- prefetch quality and trace-linkage behavior satisfies
  [shared supply contract](shared-supply.md) and
  [observability contract](observability.md);
- a new review finding is treated as a valid reopen only if it violates one of
  `LC1`-`LC52` or a linked contract point.
