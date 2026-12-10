# Prompt System Review and Implementation Plan

> Historical completed audit and implementation record. See the
> [history index](../../README.md); current behavior is defined by the contracts,
> code, and tests.

Status: **Completed through S18 — external Google/Vertex compatibility remains unclaimed**  
Review date: **2026-08-26**  
Primary target: **OpenAI Codex Python SDK with `gpt-5.6-sol`**  
Executed live scope: **Codex SDK and, where a test required it, Korp only**

## 1. Objective and constraints

This plan follows a read-only review of every production prompt surface, its
structured schema, runtime caller, provider adapter, then-current durable thread scope,
quality gate, storage identity, and the contracts that describe those flows.
The review also covers the Finnish-language curriculum assumptions behind the
prompts and current OpenAI guidance for GPT-5.6.

Implementation must preserve these boundaries:

- Do not call Google, Vertex, or the direct OpenAI text API during this plan.
- Do not run TTS live tests: TTS is a direct OpenAI Audio API surface and is only
  reviewed statically here.
- On 2026-08-25 the operator authorized uninterrupted execution of every
  in-scope session in this plan without another between-session confirmation.
  Before any future Codex/Korp live launch, the active session row must still
  record the exact nodeids, repetitions, expected cost, and stop conditions;
  that recorded scope is pre-authorized by this instruction and needs no
  additional approval. It never authorizes a forbidden provider.
- Existing production database contents are not a preservation boundary for
  this plan. Deployment will stop the service and explicitly wipe the configured
  per-user, service, shared-inventory, and LLM-trace databases.
- Database changes are expressed directly as one consolidated target schema for
  a fresh installation. No upgrade path, additive compatibility migration, or
  database downgrade is required; obsolete migration steps are squashed into
  the fresh-schema initializer.
- Published lexical identities remain immutable inside the new target schema.
  Legacy identities and cards are discarded by the production wipe rather than
  migrated, quarantined, or rewritten.
- Existing unrelated working-tree changes are outside this plan and must be
  preserved.
- This implementation does not deploy to a remote host and does not wipe any
  production data. It may prepare and test the narrowly scoped rollout/rollback
  runbook; the operator owns the later production stop, wipe, and deployment.
- Prompt wording is not changed until the evaluation specification and the
  identity/thread decisions below are complete.

## Execution tracking by session

Update this table at the start and end of every implementation session. Keep one
row per session; do not rewrite completed rows. Status values are `in_progress`,
`completed`, `blocked`, or `superseded`. The validation column records commands
and durable evidence, not an unevidenced “done”.

The plan is a living implementation artifact. If an agent deliberately departs
from it, or discovers an omission, error, contradiction, unsafe instruction, or
stale assumption while working, the agent must update this plan immediately in
the same session and in parallel with the affected code, tests, contracts, or
documentation. The current session row must record what changed, why the prior
plan was insufficient, and how the correction affects later phases or gates.
Silent divergence is forbidden. A plan edit documents an in-scope correction;
it does not authorize a material scope expansion, destructive operation, live
provider call, or other action that still requires explicit operator approval.

| Session | Date | Phase(s) | Scope | Status | Changes / deliverables | Validation / evidence | Next |
|---|---|---|---|---|---|---|---|
| S01 | 2026-08-25 | Phase 0; Phase 1 foundation | Establish execution tracking, freeze a reproducible prompt/runtime baseline, and implement the provider-free evaluation foundation before changing production prompts | completed | Recreated the Python 3.14 environment; added an 11-surface prompt inventory and checked-in fingerprint; added the strict eval specification, typed offline harness, CLI/Make targets, and a 30-case pilot split into 15 immutable grader canaries and 15 replaceable quality seeds with evaluator-only context separated from model-visible input | `ruff check`, `ruff format --check`, and `git diff --check` pass; 837 unit and 267 integration tests pass; both new Make targets pass; deterministic pilot is 30/30 and covers all nine YKI areas, A1-B2, four modalities, and both modes; no provider/Korp calls; strict semantic gate remains intentionally closed on 13 `pending_human_review` cases | Obtain independent qualified Finnish/Russian review of the 13 semantic seeds, expand the gold set, and close the Phase 1 gate before starting Phase 2 |
| S02 | 2026-08-25 | Cross-cutting deployment constraint | Replace the preservation/migration assumption with an operator-approved destructive fresh-schema rollout | completed | Plan now requires an explicit production DB wipe and one consolidated target schema; upgrade/downgrade migrations, legacy-row retention, and user-progress preservation are removed from the implementation scope | Plan-wide consistency review of schema, verification, rollout, rollback, acceptance, and critical-path sections; documentation-only change with no database or provider operation | Keep the fresh-schema decision in every later ADR, implementation, test, and runbook change |
| S03 | 2026-08-25 | Plan governance | Make concurrent plan correction mandatory whenever implementation reveals or requires a deviation | completed | Added a living-plan invariant: deliberate deviations and discovered omissions/errors/contradictions/unsafe or stale assumptions must be corrected in the plan during the same session, with rationale and downstream impact recorded; clarified that plan maintenance cannot grant new authority | Reviewed the rule against the existing session-tracking, destructive-action, and live-provider approval boundaries; documentation-only change | Apply this invariant in every subsequent implementation session |
| S04 | 2026-08-25 | Phase 1 specification completion | Record continuous operator authorization and make the eval/gold gates truthful without calling a provider | completed | Continuous in-scope execution is pre-authorized; fixed stale approval wording; added registered independent human-reviewer records, two retained reviews per axis, source evidence, adjudication, non-passing semantic outcomes, pairwise agreement and Cohen's kappa; added HTTPS source-backed pre-review for all 13 pending seeds; added an explicit required/observed/missing gold-boundary report; corrected the plan/spec inconsistency by separating the completed Phase 1 specification gate from the still-failing human gold-promotion gate | 17 focused eval-harness tests pass; Ruff passes; deterministic pilot remains 30/30; strict gold gate truthfully reports 13 pending cases, zero registered human reviewers, and 20 missing boundary strata; no provider/Korp calls | Proceed to Phase 2 architecture; keep Phase 6 blocked until human gold promotion |
| S05 | 2026-08-25 | Phase 2 | Write the four accepted architecture decisions, align affected contracts, and define the consolidated fresh-schema cutover | completed | Added accepted ADR-0001 through ADR-0004 for Codex authority/thread lifecycle, lexical sense/paradigm/variant identity, four-modality YKI curriculum, and consolidated fresh-schema cutover; added an exact clause/phase/evidence transition matrix; indexed ADRs in `AGENTS.md`; expanded documentation guards to include the eval spec and ADR tree without making current behavioral contracts claim unimplemented behavior | 40 focused documentation/eval tests pass; Ruff passes; all ADR links and referenced contract clause IDs resolve | Implement ADR-0001 and the Phase 3 portions of ADR-0004, updating behavioral contracts with code/tests |
| S06 | 2026-08-25 | Phase 3 | Implement PromptSpec identity, Codex developer authority, isolated attempt lifecycle, provider capabilities/outcomes, traces, reset cleanup, and fresh service/trace schemas | completed | While mapping and reviewing the code, corrected four plan/implementation defects in parallel. First, Phase 3 introduces a strict versioned transport envelope around the existing rendered request, while Phase 4 owns typed domain inputs and Phase 6 owns semantic prompt rewriting; this avoids silently pulling unreviewed Finnish-policy changes ahead of the human-gold gate. Second, the S01 Phase 0 fingerprint remains immutable historical evidence; current completeness/drift uses the dynamic inventory and PromptSpec hashes. Third, `/reset` had promised retryable partial Codex cleanup while deleting the only retry handle; it now deletes only rows with durable archive evidence and retains failed feedback cleanup rows. Fourth, integration exposed that the optional batch generation checkpoint lacked the new PromptSpec identity and therefore could not finalize provenance; the shared checkpoint contract now applies identically to sequential and batch paths without any provider call. Implemented task PromptSpecs, real task-level Codex developer authority, one fresh archived thread per attempt/retry, typed capabilities/outcomes, fail-closed tool/item attestation, per-attempt service/trace evidence, checkpoint/card prompt provenance, retryable feedback cleanup, exact SDK/runtime pinning, fresh-only service v10/trace v2, current live canaries, and strict external trace audit | Official Codex SDK documentation and installed 0.147.0 types confirm retained context on resume, developer instructions on thread start/resume, status/error/items/usage surfaces, and bundled pinned runtime. `ruff check` and `ruff format --check` pass; `git diff --check` passes; 866 unit and 269 integration tests pass; focused documentation/live-infrastructure suite is 81/81; reset lifecycle suite is 29/29; trace-audit suite is 5/5; both current live nodeids collect; provider-free pilot remains 30/30. No live provider or Korp call was made | Implement strict bounded schemas and truthful typed task inputs in Phase 4 |
| S07 | 2026-08-25 | Phase 4 | Make task inputs/outputs strict, bounded, truthful, and field-consistent; remove silent normalization/dead prompt surfaces; implement the modality and feedback structural boundaries without semantic rubric rewriting | completed | Phase 4 first inventoried every schema/builder/caller field. That inventory exposed an ordering omission in the original plan: a typed data-only user turn is impossible while stable task rules remain embedded in the rendered user request. S07 therefore also performs a mechanical authority relocation of the existing rule text into each PromptSpec developer policy while preserving its semantic wording; Phase 6 still owns linguistic/rubric rewriting after the human-gold gate. Typed task-family inputs replace fake frequency `0`, `none`, empty-context, duplicated learner-level, and universal `speaking` fields. A deterministic versioned activity schedule selects and persists a concrete task shape; it does not claim that an unavailable audio/UI capability exists. Provider-produced topic candidates cross a strict local lexical boundary with explicit metadata; trusted catalog seeds remain separately attributed local inputs rather than fabricated corpus/model evidence. Early schema generation exposed that Pydantic's model metaclass already owns `register`; using that field name silently produced a method-valued schema default. The target vocabulary therefore uses `language_register` for activity context and `lexical_register` for candidate evidence, and regression tests attest the exact schemas. Full unit adaptation exposed a second omitted storage-boundary requirement: nested Pydantic objects can be copied without validation, while repository validation had only checked for a `model_dump` attribute. S07 now requires trimmed non-blank strings and full strict revalidation of serialized activity/retrieval values before persistence. The next full-unit failure exposed a third plan omission: the Phase 1 eval fixture was coupled directly to mutable production Pydantic models, so a schema revision could reinterpret historical evidence. S07 preserves `v1` byte-for-byte, introduces a schema-aligned `v2`, rejects version mismatch explicitly, and keeps every semantic label pending rather than laundering it through the structural projection. Integration collection exposed a fourth consumer-side defect: runtime discarded typed severity and rejected advisory-only QA while effectively ignoring `is_valid`. S07 now requires hard-only rejection, advisory pass-through, and fail-closed handling of impossible contradictory or evidence-free negative verdicts. The closing audit expanded the planned consumer set again: it updated the obsolete flat TTS live fixture; strengthened external trace attestation to require the typed input contract, canonical object envelope, schema identity/hash, and fresh-attempt lifecycle; replaced subtoken form matches such as `tee` inside `teen` with lexical boundaries; made one Finnish lexeme pattern authoritative for production and eval; repaired a Codex live canary whose PromptSpec lacked an input schema; removed the dead `form_focus_refresh` parameter; and replaced a dialogue-only publication guard with strict canonical validation of every supported activity/retrieval shape. These corrections were recorded here in parallel because the original Phase 4 file list did not include those consumers. | The dynamic inventory prints deterministically with nine active surfaces, no unused builder arguments, and typed PromptSpec schema hashes; the immutable v1 fingerprint remains pinned. The focused Phase 4 suite passes 103/103. `tests/live` collects 16 nodeids without executing them or making network calls. `ruff format`, `ruff check`, and `git diff --check` pass. Full unit is 862/862 and full integration is 271/271. No provider or Korp call was made. | Implement the source-backed morphology and curriculum catalog v3 in Phase 5; keep Phase 6 blocked until the independent human-gold gate closes. |
| S08 | 2026-08-25 | Phase 5 | Build the source-backed Finnish morphology/curriculum catalog v3 and align runtime, target storage schema, tests, contracts, and eval fixtures without provider calls | completed | Started immediately under continuous authorization. Review every active lemma type and slot against authoritative Finnish/YKI sources; make applicability, analytic token roles, sense/paradigm/register/variant identity, and task-shape compatibility explicit; consolidate directly to the fresh target schema with no legacy projection migration. Initial inspection and integration adaptation exposed eight additional active defects outside the original Phase 5 file list, so this row and the implementation scope are corrected in parallel: the shared-schema `protect_card_version_content` trigger still names deleted flat-card columns instead of `activity_json`/`retrieval_json`; `scripts/deduplicate_catalog_forms.py` serializes an obsolete `levels` representation while dropping current `source_basis`, `korp_pos`, and other v2 data; the corrected B2 verb projection contains 101 slots while the current strict prompt input/output schemas cap projections/forms at 64, making the target curriculum structurally unrepresentable; rare-form modality restrictions were inferred by a hidden `stage == rare` branch rather than represented as an explicit signed per-slot catalog field; retryable `generation_error` outcomes were being written to the shared lexical inventory as if they were stable linguistic properties; the per-user v5 initializer still carried a v4→v5 upgrade path even though S02 and ADR-0004 require every database to be fresh-only; `FormCurriculumPublisher` exposed empty defaults for `sense_key`/`paradigm_key` even though the repository rejects blank identity keys, making its advertised default call invalid; and published lexeme/form/slot UPSERTs contradicted the documented convergence rule by raising on later evidence or realization drift, including a trigger-level `IntegrityError` for slot assessments. S08 repaired the canonical fresh initializer, replaced the unsafe catalog utility, raised the bounded form contract coherently, made effective task compatibility explicit and fingerprinted, rejected operational errors before any durable lexical/slot write while retaining per-slot terminal linguistic applicability, squashed the remaining per-user migration/test/documentation path into the v5 target initializer, required complete sense/paradigm identity at the publisher boundary, and made published lexical/form/assessment records converge without attempting a protected mutation. | Catalog v3 loads with 13 lemma types, 287 active slots, and one complete source/task audit row per slot; fresh shared-schema v9, per-user v5, service v10, and trace v2 focused bootstrap/repository suites pass. Runtime/storage/schema/eval/contract closure moved to S09. The independent Finnish-speaking reviewer exit gate remains fail-closed and cannot be self-certified by the implementation agent. | Continue Phase 5 closure and provider-free acceptance in S09; do not begin Phase 6 before independent review. |
| S09 | 2026-08-25 | Phase 5 closure; Phase 7 offline preflight | Continue the operator-authorized next session: close indirect integration consumers, re-review publication convergence and terminal applicability, synchronize documentation, and run provider-free acceptance | completed | Full integration adaptation exposed a ninth Phase-5 defect: lexeme-specific terminal non-applicability could remove the only anchor before `pair_lemma` reservation, leaving no failure counter/backoff and allowing the dispatcher to retry one candidate indefinitely. Rank reservation now occurs immediately after stable lexeme identity, and metadata preparation failures after reservation receive durable bounded failure/backoff so frontier policy can replace a poison candidate; operational `generation_error` still creates no lexical row. A tenth defect emerged during the closure review: the catalog and form schema offered `not_applicable` consonant gradation, but the signed lemma-type policy did not say when it was required, so invariant/non-inflecting lexemes were emitted and persisted as `absent`. Catalog v3 now signs `assess_full_paradigm` versus `not_applicable`, exposes it in typed form input, validates it both after provider output and before lexical persistence, and makes fakes follow the same rule. Full-suite validation then exposed an eleventh, test-side form of the same contradiction: storage/session helpers modelled inflecting `kauppa` as lemma type `invariant` solely to exercise a positive gradation flag. Those fixtures now declare the real `noun_countable` type, so tests no longer certify an impossible lexical combination. Final PromptSpec review exposed a twelfth lifecycle defect: the three morphology task specs still advertised `2.0.0` after their signed input/policy contract changed. Their semantic versions are now `2.1.0`, in addition to changed schema/content hashes, so traces/checkpoints visibly rotate instead of relying on an opaque fingerprint change alone. Combined-suite teardown exposed a thirteenth resource-lifecycle defect: synchronous SQLite callers used `Connection` as a context manager, which commits or rolls back but does not close the connection. Pytest then reported roughly two dozen unclosed databases at a later garbage-collection point. S09 therefore audits every such caller and gives transaction scope and connection ownership separate explicit context managers instead of suppressing the warnings. This session also makes published lexeme/form/slot UPSERTs converge on the first published record while DB triggers continue rejecting direct mutation. | Focused convergence/publication suites pass 38 unit and 21 integration tests; the gradation-policy catalog/schema/publication checks pass 24 unit, 29 schema, and 16 integration tests. Full unit passes 858/858 under explicit `ResourceWarning` reporting with no warning; full integration passes 273/273 with only 16 upstream `google-genai` Python 3.14 deprecations; combined branch coverage passes 1131/1131 at 81% with no resource warning. `make check` and `git diff --check` pass. Catalog v3 validates at 13 types/287 slots/signature `1771f821a7beeb24384976fbe3eec353537c6c4964a2a60eb3f8c06b7ea09878`; the dynamic inventory has nine active prompt surfaces; all 16 live nodeids collect without execution; structural eval is 30/30. No provider or Korp call was made. | Enter S10 and stop at the independent human-review gate before Phase 6. |
| S10 | 2026-08-25 | Phase 5 human exit gate; Phase 6 admission | Attempt the next continuously authorized session by evaluating whether the independently reviewed Finnish/Russian gold set is sufficient to begin semantic prompt rewrites | superseded | The implementation agent cannot manufacture independent Finnish/Russian judgments. S10 incorrectly promoted optional human-gold status into a blocker for source-backed prompt corrections and then attempted to recruit the operator to re-approve existing product behavior. S12 supersedes that invented gate: pending human labels remain truthful optional gold status, while official sources, strict structural evidence, paired provider evals, and existing compatibility tests govern in-scope work. | The strict provider-free `--require-reviewed` report remains useful evidence that no human-gold claim may be made; it is no longer an admission gate for correcting demonstrated prompt defects. | Continue under the S12 compatibility boundary and ask only about a genuinely unresolved product choice that sources and existing contracts cannot settle. |
| S11 | 2026-08-25 | Phase 5 human review elicitation | Collect concise, code-free linguistic judgments from the operator as a potential first reviewer, starting with reviewer qualification and one concrete learner-facing case at a time | superseded | The operator explicitly offered to answer concrete questions and rejected manual code review as an input method. The first proposed review prompt nevertheless asked them to reassess an already established product dialogue, revealing that the gate itself mixed unchanged business behavior with genuinely unresolved linguistic policy. No fixture label was changed. | Superseded by the operator's explicit compatibility boundary in S12 before any review answer was recorded. | Ask only about a concrete unresolved linguistic or policy choice after the scope-restoration audit proves it cannot be resolved from the existing contract and authoritative sources. |
| S12 | 2026-08-25 | Scope correction before Phase 6 | Apply the operator's clarification that the established learner-facing dialogue, Telegram UI, session semantics, and business flow are fixed compatibility boundaries; prompt work may repair defects but must not redesign them | completed | S11 is superseded: the proposed question asked the operator to re-approve an already established dialogue format instead of isolating a genuinely disputed prompt/linguistic decision. Restored the flat bilingual mini-dialogue, the three existing exercise kinds, binary feedback, formatter labels/order, session behavior, and flat card storage; removed the unapproved activity/modality scheduler and task-compatibility axis; superseded ADR-0003 with ADR-0005 and aligned the affected contracts, docs, fixtures, and tests. Prompt authority, isolated QA, provenance, storage safety, and source-backed Finnish morphology remain in scope. Human review is no longer requested for unchanged product behavior. | Focused documentation/schema/catalog/eval acceptance passes 94/94; the v4 fixture represents the established flow; no provider call, deployment, or production-data operation occurred. The full offline suite is intentionally deferred to S13 so it validates the final prompt rewrite once rather than an intermediate tree. | Execute only the in-scope prompt/validation corrections in S13, then run full offline acceptance. |
| S13 | 2026-08-25 | Phase 6; Phase 7 offline | Rewrite the seven structured prompt families without changing product flow, close strict-boundary and deterministic-gate defects, and validate the resulting offline system | completed | Rewrote all seven task policies as lean developer-authority contracts over strict typed data while preserving the established mini-dialogue/exercise/feedback flow. Split blind form generation/validation policy; made JSON-derived provider/checkpoint/batch/eval paths strictly non-coercive; removed unused rank/hint pseudo-evidence; required target-form practice independently in the target phrase and complete answer; made feedback correction match the existing UI; enforced exact topic cardinality and known register; revisioned unit/feedback cache keys; and versioned TTS instructions in audio identity. Optional human-gold promotion remains truthful but non-blocking, and Phase 8 remains preparation only. Documentation synchronization corrected stale coercion, gate, hash, and rollout wording. Pre-live review also found that the injection/tool-use canary ran once although the sampling rule requires five repetitions, so it now runs five independent fresh generator/validator pairs. | Focused prompt/provider/runtime suites pass 239 unit + 13 integration; documentation guards pass 23/23; full unit passes 858/858; full integration passes 275/275; combined branch coverage passes 1133/1133 at 81%; live infrastructure guards pass 50/50. Deterministic eval is 30/30 with 13 optional pending-human cases; inventory has exactly nine active surfaces. Typed data turns fell from 17,135 to 3,834 representative characters (-77.6%) while stable policy moved to developer authority. Catalog signature is `12adf47a2b61acad93720daea66c452bb814954e88c6c6d797838a9681d12815`; v4 fixture hash is `54473223712549e77931ca4e499588511c93a1039025b693cb0cb9059888d8d9`. Ruff, format, and diff checks pass. No provider or Korp call was made. | Execute the exact recorded Codex/Korp live acceptance in S14; stop on the first failed scope before any rerun. |
| S14 | 2026-08-25 | Phase 7 live acceptance | Run the pre-authorized current production-flow and fresh-attempt acceptance through Codex SDK/Korp only | completed | Ran the exact two-stage scope with provider/model/transport/effort fixed to `codex` / `gpt-5.6-sol` / `online` / `xhigh`, serial workers, and mandatory independent trace audit. First run `20260825_201923_3347` stopped correctly after 8 green Korp nodeids and two pre-provider failures: `PromptSpec` stored a stripped canonical policy while its guard compared a trailing newline byte-for-byte. The same-session plan/code/test correction canonicalizes only boundary whitespace for that assertion; Codex still receives the canonical PromptSpec developer instructions. Focused regression passed before the unchanged canonical manifest was rerun as accepted run `20260825_202227_29283`. Only after that acceptance, the six-attempt lifecycle canary and five-repetition generator/validator injection canary ran as `20260825_202700_10309`. | Guard/provider regression passed 33/33, production runtime integration passed 13/13, and Ruff/format/diff checks passed. Canonical live acceptance passed 10/10 nodeids in 225.27 s: 8 Korp plus 2 production Codex flows; the scoped manifest passed 2/2 in 18.08 s. Independent audits accepted 28/28 traces, 28 distinct threads, production archival, scope/attempt/role/fingerprint evidence, no tool-use policy breach, and exact actual transport `online`. Usage was 28 online requests, 430,889 input + 7,798 output = 438,687 total tokens, of which 25,088 input tokens were cached and 2,691 output tokens were reasoning. All four Codex nodeids had zero token-limit, JSON, API, or missing-parse retries and zero batch jobs. No Google/Vertex, direct OpenAI API, or TTS call was made. These are production/infrastructure and hard-policy results; the 13 optional human-gold cases remain honestly unpromoted. | Proceed directly to Phase 8 documentation/readiness with the accepted `xhigh` baseline. |
| S15 | 2026-08-25 | Phase 7 scope correction | Keep Codex reasoning effort fixed at `xhigh` and remove the planned lower-effort comparison | completed | The operator explicitly prohibited comparing or changing `xhigh`. The previously proposed `xhigh`/`high` task-quality run was cancelled before implementation or launch. Phase 7 now treats `xhigh` as a fixed product constraint rather than an optimization variable; `high` and `medium` are outside this plan. | No effort setting, code, fixture, or runtime default was changed. No provider, Korp, TTS, deployment, or database operation occurred in S15. The already accepted S14 evidence remains exactly `xhigh` for all 28 attempts. | Enter S16 for Phase 8 documentation consistency, accepted-baseline refresh, and rollout/rollback readiness only. |
| S16 | 2026-08-25 | Phase 8 | Synchronize contracts/runbooks with the implemented prompt system and accepted `xhigh` Codex/Korp evidence; prepare operator-only fresh-schema rollout/rollback instructions | completed | Added the operator-only prompt/catalog and narrowly targeted fresh-schema rollout/rollback runbook; refreshed the accepted live baseline and code-backed schema/catalog/eval/SDK identities across current contracts, ADRs, `AGENTS.md`, and `README.md`. The consistency audit found ADR-0001 still claiming that the Phase 6 rewrite was pending, so its status and verification map now reflect implemented Phases 3–7 and the two accepted fixed-`xhigh` run IDs. The final audit confirms consolidated schemas `5/10/9/2`, catalog/eval identities, nine active prompt surfaces, fresh-thread policy, and fixed `gpt-5.6-sol` / `xhigh` runtime identity. | Focused documentation/inventory/eval suite passes 49/49; full unit passes 861/861; full integration passes 275/275; combined branch coverage passes 1136/1136 at 81%. Prompt inventory v4 reports nine surfaces, no unused builder arguments, SDK/runtime `0.147.0`, and fixed `xhigh`; deterministic eval v4 passes 30/30 while truthfully retaining 13 optional pending-human cases. All runbook Bash fences parse with `bash -n`; `make check`, Ruff format, and `git diff --check` pass. No provider, Korp, deployment, or database operation occurred in S16. | Implementation plan complete. The separately scheduled operator cutover may use `docs/operations/prompt-system-rollout.md`; this plan does not execute it. |

| S17 | 2026-08-25–26 | Post-implementation review | Re-review every uncommitted code, test, prompt, schema, catalog, storage, provider, live-infrastructure, and documentation change as an external reviewer; immediately fix confirmed defects without changing the established learner flow or fixed `xhigh` setting | completed | Four independent passes plus a final cross-boundary re-read fixed every confirmed defect: Codex close/reset/archive/finalization races and fail-open audit gaps; false no-tool evidence; topic/feedback/register prompt-policy and offline-grader drift; shared-schema-v10 exact lemma-type checkpoints, canonical lexeme convergence, large used-lemma prompt bounds, metadata completion timestamps, and shutdown ownership; provider-switch and fail-closed `/reset`, Telegram chunking, and TTS cache identity; and stale or contradictory schema, lifecycle, continuity, trust, rollout, and historical-live documentation. The final cross-check also found that an unfinished durable stage could execute under a different provider or requested transport while retaining the old provenance; all metadata, prerequisite, sequential, and batch entry points now reject that mismatch before I/O, while a succeeded structured checkpoint remains provider-neutral and reusable. Prompt versions were rotated where policy changed. | Final offline acceptance: 914/914 unit and 292/292 integration tests pass; combined branch run passes 1206/1206 at 82%. `make check`, `git diff --check`, `pip check`, the nine-surface prompt inventory, deterministic prompt eval 30/30, catalog check with 13 types and 287 slots at signature `12adf47a2b61acad93720daea66c452bb814954e88c6c6d797838a9681d12815`, and collection of all 16 live nodeids pass. All 20 Ansible YAML files parse; `ansible-playbook --syntax-check` could not run because Ansible is not installed in this workspace. No live/provider, Korp, TTS, deployment, or production-database operation ran; `xhigh` was not compared or changed. | Treat the S14 shared-schema-v9 live runs as historical provider/cost evidence only. Current schema-v10 Codex/Korp live reacceptance and the operator-owned rollout are separate future operations; the 13 optional human-gold cases remain explicitly unpromoted. |
| S18 | 2026-08-26 | Legacy-provider compatibility hardening and current Codex/Korp reacceptance | Correct every confirmed direct OpenAI and Google/Gemini defect found while answering the post-review compatibility question; preserve the established learner flow and fixed effort settings | completed | The plan was insufficient because S17 covered mocked happy paths but did not independently exercise SDK pre-coercion, provider-specific schema serialization, SDK parse exceptions, or terminal Google Batch recovery. Direct OpenAI and Google now require and attest the active PromptSpec policy, strict schema, and canonical typed input before I/O, and trust only strictly validated raw provider JSON. Direct OpenAI truthfully supports provider-default/online only and maps Responses status, refusal, incomplete, and token-budget exhaustion to typed outcomes. Google remains stateless with online metadata/QA/feedback and exact-strict-schema one-card Batch generation; its Vertex OpenAI-compatible parser maps `ContentFilterFinishReasonError` and exhausted `LengthFinishReasonError` to typed terminal outcomes. Batch recovery terminalizes confirmed terminal state, missing output, full request-echo mismatch, corrupted immutable input, per-item provider failure, token limit, and unusable immutable output; transient lookup/poll/download failures preserve the recorded job without occupying its stable final-result trace. Resume re-attests the reconstructed request against the active PromptSpec, and the one final logical trace carries the same identity. Validation errors and exhausted length are classified before schema retries, Google 401 refresh tracing retains the original provider evidence, duplicate collector/client item traces were removed, all owned provider clients close idempotently even after an earlier cleanup error, and configured OpenAI/Google model IDs reject blank values. Contracts and runbooks distinguish staged-supply checkpoint identity from direct feedback trace identity. Codex effort remains exactly `xhigh`; learner UI/business flow is unchanged. | Final offline acceptance passes 980/980 unit tests and 296/296 integration tests; only the known `google-genai` Python 3.14 deprecation warning appears (one unit and 16 integration warnings). `make prompt-eval-offline` passes 30/30 with the optional human-review gate truthfully false and not required; `make prompt-inventory` succeeds at inventory v5. Ruff passes across the repository, format-check passes all 180 files, and `git diff --check` is clean. No Google/Vertex, direct OpenAI, or TTS live call was made, so external legacy-provider compatibility remains unclaimed. The authoritative final-tree Codex/Korp acceptance passed canonical run `20260826_073806_24136` (10/10 in 231.61 s; 12 traces; audit exit 0) and scoped run `20260826_074222_24160` (2/2 in 18.41 s; 16 traces; audit exit 0), all `gpt-5.6-sol` / online / `xhigh`. Together: 28 distinct archived attempts, 360,265 input + 7,262 output = 367,527 total tokens, 47,872 cached input, 2,373 reasoning, zero token/API/JSON/parse retries, and zero batch jobs. The service and shared-inventory DB artifacts for both canonical stable-supply cases are schema v10 with `PRAGMA integrity_check=ok`; this final-tree rerun supersedes the earlier same-day post-hardening baseline. | S18 and current schema-v10 Codex/Korp success-path acceptance are complete. Operator-owned rollout remains separate; later live work requires new `LT16` approval, Google/Vertex live remains prohibited for this session, and the 13 optional human-gold cases remain unpromoted. |

### Authoritative scope correction from S12

The established product flow is an input to this review, not a design surface.
The learner receives the existing bilingual 2–3-turn mini-dialogue, Russian
translation and grammar note, one of the existing exercise kinds
(`fill_blank`, `rewrite`, or `answer`), and the existing binary feedback shape.
Telegram message order, labels, callbacks, session transitions, persistence
semantics, and review behavior must remain compatible unless a concrete defect
in that behavior is independently demonstrated and the operator explicitly
widens scope.

Accordingly, the four-modality scheduler, discriminated activity/retrieval
union, task-shape persistence, changed learner-facing labels, and split feedback
result are rejected scope expansion. Historical completed rows remain unchanged
as execution evidence, but S12 supersedes those portions of S05, S07, and S08.
Prompt authority, typed data-only turns, strict bounds, independent validation,
provenance, provider lifecycle, lexical identity, and source-backed Finnish
morphology remain in scope because they improve the prompt system without
changing the established product flow.

## 2. Reviewed baseline surface

This table records the pre-implementation Phase 0 state that motivated the
plan. It is intentionally historical after S06; current behavior is tracked by
the session table, PromptSpec inventory, code, and updated contracts.

| Family | Production output | Runtime use | Current Codex history scope | Review status |
|---|---|---|---|---|
| Topic expansion | `TopicSeedsOutput` | Selects the first normalized unused candidate directly | Shared topic/CEFR/mode thread | Active; no production second-pass QA |
| Lemma classification | `LemmaTypeOutput` | Chooses the catalog projection | Same shared thread | Active |
| Lemma-form generation | `LemmaFormsOutput` | Produces the candidate projected paradigm | Same shared thread | Active |
| Lemma-form validation | `LemmaFormsOutput` | Cleans forms before exact local coverage checks | Same thread as generator | Active; validator receives an incomplete candidate payload |
| Learning-unit generation | `LearningUnitOutput` | Produces a candidate shared card | Same shared thread | Active |
| Learning-unit QA | `UnitValidationOutput` | Decides whether a card may be activated | Same thread as generator | Active; not blind or independent |
| Learner feedback | `FeedbackOutput` | Grades one learner answer | Durable per-user/topic/CEFR/mode thread | Active; survives `/reset` |
| Codex envelope | Strict output schema plus one text turn | Wraps task “system” text and task data | One generic developer instruction per thread | Active |
| TTS instructions | Audio bytes | Direct OpenAI Audio API | No Codex thread | Active, static review only |
| Topic-seed validator | `TopicSeedsOutput` | No production caller | None | Diagnostic/test-only |
| Lemma-form regeneration suffix | `LemmaFormsOutput` | No stable-production caller | None | Diagnostic/test-only |

Dynamic prompt policy also comes from `content/lemma_form_catalog.yml`,
`content/themes.toml`, the corpus-profile configuration, Pydantic field
descriptions, and local quality checks. These are part of the prompt system even
when they are not string constants in `src/yki/llm/prompts.py`.

## 3. Source baseline

The implementation should retain this source hierarchy and record the review
date beside any policy derived from it:

1. Product behavior: repository contracts and accepted tests.
2. Provider behavior: current official OpenAI and Codex SDK documentation.
3. YKI behavior: Opetushallitus and YKI test specifications.
4. Finnish language facts: Kotus/Kielitoimisto and source-backed Finnish
   morphology references.
5. Pedagogical design: CEFR/Companion Volume and evidence-backed learning design;
   local curriculum choices must be labelled as choices rather than facts.

Primary references reviewed for this plan:

- [OpenAI GPT-5.6 model guidance](https://developers.openai.com/api/docs/guides/latest-model?model=gpt-5.6)
- [OpenAI prompt engineering](https://developers.openai.com/api/docs/guides/prompt-engineering)
- [OpenAI reasoning-model prompting](https://developers.openai.com/api/docs/guides/reasoning-best-practices)
- [OpenAI evaluation best practices](https://developers.openai.com/api/docs/guides/evaluation-best-practices)
- [OpenAI `gpt-5.6-sol` model page](https://developers.openai.com/api/docs/models/gpt-5.6-sol)
- [Codex Python SDK getting started](https://github.com/openai/codex/blob/main/sdk/python/docs/getting-started.md)
- [Codex Python SDK API reference](https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md)
- [Opetushallitus: YKI](https://www.oph.fi/fi/koulutus-ja-tutkinnot/kieli-ja-kaantajatutkinnot/yleiset-kielitutkinnot-yki)
- [University of Jyväskylä/SOLKI: YKI research and test structure](https://www.jyu.fi/fi/hytk/solki/tutkimus/yleiset-kielitutkinnot-yki)
- [Official YKI intermediate-level task examples](https://ykitesti.solki.jyu.fi/tutustu-testiin/testifin/)
- [Kotus: yleiskieli and other varieties](https://kotus.fi/kielenhuolto/yleiskieli-ja-sen-kehitys/yleiskieli-ja-muut-kielimuodot/)
- [Kielitoimiston ohjepankki: Finnish consonant gradation](https://kielitoimistonohjepankki.fi/ohje/taivutustyyppeja-vierassanat-gallupeja-bloggaan-astevaihtelu/)
- [Kielitoimiston ohjepankki: standard and spoken passive/first-person-plural use](https://kielitoimistonohjepankki.fi/ohje/passiivi-me-mennaan-nyt-lahdetaan/)
- [University of Helsinki: Finnish for Foreigners objectives](https://www.helsinki.fi/en/language-centre/teaching-and-research/finnish-foreigners/course-materials-objectives-and-contents)
- [Omorfi Finnish morphological analyser/generator](https://github.com/flammie/omorfi)
- [ACL 2024 study of language-model analysis of Finnish FST-generated forms](https://aclanthology.org/2024.cmcl-1.21/)
- [Council of Europe: CEFR is non-prescriptive](https://www.coe.int/en/web/common-european-framework-reference-languages/introduction-and-context)
- [Council of Europe: language-specific reference-level descriptions](https://www.coe.int/en/web/language-policy/cefr-reference-level-descriptions)
- [Council of Europe: action-oriented language education](https://rm.coe.int/a-guide-to-action-oriented-plurilingual-and-intercultural-education-en/1680b52354)

## 4. Findings and required decisions

### 4.1 Critical architecture findings

#### C1. Codex task policy does not have task-level developer authority

`CODEX_THREAD_DEVELOPER_INSTRUCTIONS` is the only real developer instruction.
`_build_turn_prompt()` concatenates the task-specific “system prompt” and the
untrusted task payload into one normal Codex turn. XML headings do not create an
instruction-priority boundary. This is inconsistent with the intent of
`LC24`/`LC25` and leaves learner answers and model-generated drafts on the same
authority level as the rubric that must judge them.

Required decision: create versioned, task-specific developer instructions when
the SDK thread is created; make the turn input typed data only. Do not use
`base_instructions` until a local SDK capability canary proves its exact
semantics and does not remove required Codex safety/runtime behavior.

#### C2. One durable history mixes generation, validation, and unrelated tasks

Topic seeds, lemma type, lemma forms, unit generation, and both validators share
one `(topic_id, cefr_level, mode)` history. A validator therefore sees the
generator's prior reasoning/output, retries see rejected drafts, and later tasks
inherit unrelated metadata. This contradicts the practical effect promised by
`LC6` and `LC40`, increases correlated self-approval, grows context without a
bound, and serializes unrelated work.

Required decision: default every structured task to an isolated logical call.
The SDK may still create a physical thread, but generation and validation must
never share it. Validator and learner-feedback calls are one-shot by default.
A bounded, reusable generator-only thread may be introduced later only if a
controlled eval demonstrates a quality/cost benefit and it includes task family,
prompt revision, and a rotation budget in its identity.

#### C3. Mode-specific surface generation conflicts with global form identity

The form prompts permit spoken realizations in `real_life`, while neutral
catalog slots are stored globally by `(lexeme, slot, variant, register)` and the
runtime currently supplies empty variant plus the catalog register. The first
published realization can therefore become the convergence winner for both
modes. `sense_key` and `paradigm_key` exist but are normally empty, so polysemous
lemmas can also collapse across topics.

Required decision: separate three layers before rewriting prompts:

1. stable lemma and lexical sense/paradigm identity;
2. canonical standard Finnish morphology for that identity;
3. explicit spoken/register variants and mode-specific card realization.

Recommended default: canonical forms are mode-independent standard forms;
spoken forms exist only as explicit non-empty `variant`/`register` identities.
Topic is evidence for selecting a sense, not part of morphology itself.

#### C4. The prompt describes runtime evidence that does not exist

Unit generation currently labels pair rank as frequency rank, sends corpus
frequency `0`, sends covered/used forms as `none`, sends no context hints, and
makes learner and target level identical. “Observed zero” is not equivalent to
unavailable evidence.

Required decision: remove every synthetic/sentinel field or implement and
persist its real semantics. Do not add modality/task-shape fields that the
established product flow does not consume.

#### C5. There is no outcome-oriented prompt evaluation gate

Existing tests mainly assert prompt substrings, schemas, transport mechanics,
thread isolation, and whether a card is saved. They do not measure Finnish
morphology, register, pragmatic naturalness, translation, feedback accuracy,
prompt injection, validator recall/precision, or long-context drift. The current
validator is not ground truth because it is the same model in the same history.

Required decision: no prompt rewrite is accepted without a repository-local,
versioned eval set and human-calibrated criteria. “Looks better” is not an
acceptance criterion.

### 4.2 High linguistic and product findings

#### L1. `yki` is incorrectly reduced to “standard written Finnish”

Official YKI evaluates general-language ability in practical situations through
listening comprehension, speaking, reading comprehension, and writing. A YKI
speaking task may use natural general-language discourse; it is not a written
prose task. The current hard requirements for fully finite clauses and an overt
copula can reject natural Finnish short answers and fragments.

Target policy: `yki` means YKI-oriented `yleiskieli` with modality- and
situation-appropriate register, standard orthography where writing is produced,
and no blanket “written Finnish” rule for speech/listening content.

#### L2. `real_life` is presented as one deterministic spoken register

Kotus explicitly describes spoken Finnish as variable by region and situation,
with blurred variety boundaries. The current prompt's universal classification
of personal, negative, passive, participial, and infinitival forms as
register-neutral or register-marked is too categorical. Some choices are
lexeme-, construction-, speaker-, and situation-dependent.

The current wording also calls `Oletteko`/`Tapasitteko` “interrogative
inversions”; Finnish polar questions are marked by `-ko/-kö`, so that label is
misleading. The catalog marks some 1pl/3pl forms as written while leaving
parallel 2pl forms neutral, despite the prompt categorizing 1pl/2pl together.

Target policy: store a concrete variety/register label and situation for every
spoken realization; prefer broadly intelligible contemporary colloquial Finnish
unless a narrower regional variety is explicitly requested. Keep “one coherent
register per card” as a pedagogical product constraint, not as a claim that
natural Finnish never code-switches or varies.

Evaluate an explicit variant ontology such as `neutral_standard`,
`general_spoken`, `informal`, `formal`, and `regional`, qualified by channel,
genre, audience, and situation. The same neutral lemma may serve both modes;
mode changes priorities and contextual realization rather than forcing an
artificially different lemma inventory.

#### L3. CEFR/YKI levels are treated as intrinsic lemma and slot properties

CEFR is a non-prescriptive framework of communicative proficiency. It does not
itself assign Finnish lemmas or inflectional slots to A1–B2. The current prompt
asks the model to apply “strict YKI descriptors” without supplying them, while
the catalog presents local form-level allocations as canonical facts.

Target policy: level controls task complexity, communicative functions,
scaffolding, and curriculum exposure. Lexeme/form difficulty remains a
source-backed, versioned curriculum estimate with uncertainty and empirical
validation, not a CEFR fact.

#### L4. The morphology catalog needs a source-backed curriculum review

The catalog is internally deterministic, which is valuable, but its stated
source is the repository's previous inventory. It has no spoken slots even
though `real_life` filters toward spoken material, has incomplete written
register annotation, contains passive perfect/pluperfect while active
perfect/pluperfect and conditional perfect are absent, and includes rare slots
whose forced appearance in a 2–3-turn dialogue is likely to generate unnatural
content. Some slots also fail to identify one realizable target: comitative and
the long first infinitive do not identify the required possessive person, while
`inf4_minen` crosses the boundary into `-minen` derivation. Its A1–B2 slot
allocation has not been validated as a Finnish curriculum.

Target policy: publish catalog v3 only after a slot-by-slot linguistic and
pedagogical review. Every slot must record source, canonical realization policy,
analytic/synthetic shape, register/variant behavior, productivity/defectiveness,
fully specified morphosyntactic features, curriculum rationale, and eval
coverage. Analytic forms must identify the lexical head, auxiliary/negative
verb, and any possessive suffix roles; derivations must not masquerade as
inflectional forms.

#### L5. Count/mass and gradation are resolved at the wrong level

Finnish nominal countability can be sense- and construction-dependent; a global
“tie goes to countable” rule is a pedagogical heuristic, not a reliable lexical
fact. Consonant gradation is a lexeme/paradigm property, yet the current prompt
asks the model to infer it only from the current CEFR/mode projection and then
persists it globally. The validator does not receive the complete generated
object it is told to validate.

Target policy: resolve sense first, represent nominal behavior with explicit
evidence/uncertainty, and establish gradation from a complete paradigm-level
analysis or authoritative morphological evidence. A projected teaching subset
must not define a global lexical fact.

For standard single-word morphology, evaluate a deterministic Finnish
analyser/generator such as Omorfi/HFST as the first validator. Codex should
primarily decide sense, pragmatics, register, exceptions, and pedagogical
context. This is a hypothesis to validate against gold data, not permission to
add a dependency without an ADR.

#### L6. The mini-dialogue is a product scaffold, not a full YKI simulation

Context → noticing → retrieval → feedback → spacing is the established
teaching sequence. The 2–3-turn dialogue is intentionally a vocabulary/form
learning scaffold; it must not be described as a complete simulation of all
YKI subtests. Rare forms, infinitives, and participles still need natural
contexts, but that is a prompt-quality requirement inside the existing shape.

Target policy: preserve the exact learner-facing scaffold and make only its
linguistic claims truthful. Broader YKI modality coverage would be a separate
product project and is outside this plan.

#### L7. Feedback needs an explicit task-aware rubric without a UI redesign

Strict lemma/form accuracy is valid for an exact morphology exercise, but it is
not the same as YKI scoring of communicative performance. “Minimal correction”
also conflicts with returning the complete expected phrase.

Target policy: keep the existing binary feedback payload and learner-facing
flow. The developer policy may apply task-aware acceptance criteria for the
three existing exercise kinds and return the complete corrected answer plus a
concise Russian explanation. Do not claim that this decision is a YKI
proficiency score.

### 4.3 High schema, runtime, and lifecycle findings

- The form validator receives only the form list, although it is instructed to
  validate `lemma_type`, omissions, and consonant gradation.
- Generator, validator, schema, and local gates disagree over whether projected
  slots may be omitted. Runtime accepts only exact coverage.
- `LearningUnitOutput` silently removes forbidden headings before QA, contrary
  to `LC39`'s no-auto-fix rule.
- Pydantic models accept extra keys by default; Codex wire-level strict schema
  does not make replay/direct local validation strict.
- Required identity fields have empty defaults; `hints` is 0–1 in the prompt,
  1–2 in the schema description, and only the first hint is rendered.
- `UnitValidationOutput` does not enforce `is_valid=true` with an empty issue
  list and has no typed field/severity/code taxonomy.
- Topic seeds have no bounds, uniqueness, lexical shape, sense, POS, rationale,
  or confidence constraints. A malformed model value can become untrusted input
  to later prompts.
- Seed normalization forces lowercase and rejects punctuation-bearing tokens,
  which can corrupt proper names such as `Kela` and valid hyphenated Finnish
  compounds such as `työsuhde-etu`. Canonical spelling must be determined before
  normalized identity is derived.
- `_mode_rules_block()` fails open: every unknown mode becomes `real_life`.
- Several builder parameters are unused; the seed validator and regeneration
  prompts are diagnostic-only but look like production policy.
- Codex retries malformed JSON in the same contaminated thread without a repair
  delta. `TurnResult.status`/error/refusal is not classified before parsing, and
  individual attempts are not independently traceable.
- `max_tokens` is a natural-language hint in the Codex adapter rather than a
  hard provider cap. Provider capabilities are hidden behind misleading shared
  booleans.
- Prompt/schema/model/SDK revisions are absent from thread identity,
  checkpoints, indexed traces, and card content policy.
- `/reset` deletes the user DB and TTS data but leaves the durable learner
  feedback thread mapping and remote history in place.
- TTS instructions are not part of the TTS cache identity.

### 4.4 Prompt-writing findings for GPT-5.6

OpenAI's current GPT-5.6 guidance favors lean prompts, states each instruction
once, recommends explicit boundaries and success criteria, and requires local
evals before accepting a simplification. Reasoning-model guidance recommends
simple direct instructions, clear delimiters, zero-shot first, and no
chain-of-thought request.

The current prompts repeat JSON requirements, equality rules, register policy,
count/mass policy, and form coverage across common system text, task system
text, user rules, reminders, catalog rules, and the Codex wrapper. Dynamic data
usually precedes long stable rules despite the source comment claiming that
variable content is last. Storage/runtime implementation details are also sent
to the model even when they do not help it decide the output.

Target policy:

- one authoritative semantic rule in one task-specific developer contract;
- schema owns shape, deterministic code owns machine-checkable invariants, and
  the model owns only linguistic/pragmatic judgments that cannot be reliably
  deterministic;
- stable developer policy first, canonical typed JSON data last;
- examples only for a measured boundary failure;
- no “think step by step” or request for hidden reasoning;
- no storage, retry, or scheduler internals unless they change the required
  semantic answer;
- every prompt has explicit success criteria and an output schema, but does not
  restate the entire JSON schema in prose.

## 5. Recommended target architecture

```text
typed domain input
    -> versioned PromptSpec + task developer policy
    -> isolated Codex thread/turn (`gpt-5.6-sol`, tools disabled)
    -> strict structured output + typed provider outcome
    -> deterministic structural/domain gate
    -> fresh blind linguistic/pedagogical validator when needed
    -> immutable versioned publish or durable typed rejection
```

### 5.1 `PromptSpec` registry

Each active prompt family must declare:

- `task_id` and semantic revision;
- developer-policy text and content hash;
- input model and trust classification for every field;
- output model and JSON-schema hash;
- model and allowed reasoning-effort policy;
- isolation/continuity policy and rotation limit;
- deterministic preconditions and postconditions;
- whether independent model QA is required;
- retry behavior by provider-outcome class;
- trace redaction policy;
- associated content-policy/catalog versions.

The rendered fingerprint must be persisted in trace index rows, every metadata
and card stage checkpoint, content versions, and any reusable thread mapping.

### 5.2 Thread policy by task

| Task | Default policy | Rationale |
|---|---|---|
| Topic candidate generation | Isolated call | All context is explicit; no cross-batch benefit is established |
| Topic candidate QA, if retained | Fresh blind call | Must not see generator history |
| Lemma sense/type analysis | Isolated call | Result is intrinsic to explicit sense evidence |
| Lemma-form generation | Isolated run-scoped call | Candidate is complete in typed input/output |
| Lemma-form validation | Fresh blind call | Prevent correlated self-validation |
| Unit generation | Isolated per card | Rejected drafts must not enter the next cycle |
| Unit QA | Fresh blind call | Independent authority over one complete candidate |
| Learner feedback | Isolated per answer | Prior answers are unnecessary and create drift/privacy coupling |
| TTS | Separate non-Codex path | Static review and cache versioning only in this plan |

If a future eval proves that limited continuity improves a generator, scope it
by task, prompt revision, model policy, and domain key; rotate by turn count and
input-token budget. Validators and feedback remain isolated.

### 5.3 Unified invariant ownership

Create a field-by-field matrix with exactly one primary owner:

- JSON shape, enum membership, bounds, non-empty fields: schema;
- target IDs/equality, projection coverage/order, known mode, language tag,
  trace/version linkage: deterministic code;
- Finnish grammaticality, sense fit, pragmatics, translation, register
  coherence, pedagogical appropriateness: isolated model QA/human eval;
- curriculum ordering and register/variant availability: versioned catalog;
- provider status/refusal/timeout/retry: provider adapter.

Prompts may remind the model of semantic consequences, but they must not become
a second contradictory implementation of a deterministic rule.

## 6. Ordered implementation phases

### Phase 0 — Baseline and safe preflight

Goal: freeze a reproducible review baseline without changing behavior.

Work:

1. Preserve the current dirty worktree; identify the exact base commit and
   record unrelated changes as operator-owned.
2. Recreate `.venv` before running tests. It currently resolves to Python 3.14
   while its installed site-packages directory is Python 3.13.
3. Generate a machine-readable inventory of every active/diagnostic/TTS prompt,
   builder, caller, schema, runtime field, thread scope, budget, effort, and
   contract clause.
4. Render representative prompts from deterministic fixtures and record hashes,
   lengths, duplicate-rule groups, unused arguments, and sentinel inputs.
5. Derive redacted fixture cases from existing accepted/rejected traces; never
   check credentials or personal learner text into the repository.
6. Record exact Python, Codex SDK/runtime, model string, catalog signature,
   content-policy version, and current offline test result.

Exit gate:

- 100% of the surfaces in section 2 are represented in the inventory.
- No provider call has been made.
- The environment and baseline artifacts are reproducible from a clean checkout.

### Phase 1 — Evaluation specification before prompt changes

Goal: define how correctness will be measured before editing prompt text.

Work:

1. Add a repository-local eval harness rather than depending on a hosted eval
   product. It must run deterministic graders offline and optionally execute an
   explicitly approved Codex candidate/baseline matrix.
2. Build versioned Finnish/Russian fixtures covering:
   - all nine official YKI subject areas, A1–B2, both product modes, and the
     three established exercise kinds;
   - YKI and real-life register boundaries, including situational variation;
   - nouns with sense-dependent count/mass behavior, proper nouns, invariant and
     defective items, productive and non-productive gradation, syncretism,
     analytic forms, and explicit spoken variants;
   - polysemy and canonical spelling (`voi`, `kuusi`, `laki`, `Kela`), plus
     valid hyphenated compounds and malformed punctuation-bearing candidates;
   - common and rare catalog slots, including cases where a generated
     mini-dialogue makes the selected form pragmatically unnatural;
   - translations, pragmatic turn pairs, orthographic capitalization, and
     standard/spoken alternatives;
   - feedback near-misses: vowel/consonant length, `ä/ö`, case, number, person,
     tense, negation, word boundaries, acceptable variants, and communicatively
     acceptable non-identical answers;
   - malformed JSON, extra fields, refusal/incomplete outcomes, delimiter
     injection, learner-answer instruction injection, model-output-to-next-prompt
     injection, and long-history contamination.
3. Keep deterministic invariants separate from expert judgments. If a model
   judge or human-gold tier is used, calibrate it against blinded
   Finnish/Russian labels and report agreement, false accepts, and false rejects
   per rubric axis; do not represent source pre-review as human gold.
4. Define baseline-versus-candidate comparison: repeated runs, paired cases,
   hard-defect counts, task success, validator precision/recall, schema/retry
   rate, input/output/cached/reasoning tokens, latency, and cost proxy.
5. Set numerical semantic thresholds only after the labelled pilot is reviewed.
   Hard structural, identity, injection, and “wrong Finnish form published”
   fixtures require 100% compliance.

Exit gate:

- The dataset, rubric, graders, sampling/repetition rule, and acceptance report
  format are reviewed before any prompt rewrite.
- A change cannot pass only because it is shorter or cheaper.
- The Phase 1 specification gate may close while cases remain explicitly
  `pending_human_review`. Source-backed deterministic and provider evals may
  proceed; optional qualified human review can promote cases to human gold but
  is not a substitute for, or blocker on, correcting demonstrable prompt defects.

### Phase 2 — Domain and lifecycle decisions

Goal: settle the architecture that prompts must describe.

Write and approve four ADRs:

1. **Codex instruction and history ADR** — task-level developer authority,
   isolated default calls, independent validators, version/rotation policy,
   tool-disable evidence, and retry semantics.
2. **Lexical identity ADR** — stable lemma/sense/paradigm identity, canonical
   standard form, explicit spoken variant/register identity, polysemy, and
   gradation evidence.
3. **Established learner-flow compatibility ADR** — preserve the 2–3-turn
   bilingual mini-dialogue, current exercise kinds, binary feedback, Telegram
   presentation, session semantics, and storage shape while prompt internals are
   improved.
4. **Fresh-schema cutover ADR** — consolidated target schemas, prompt/catalog
   versioning, explicit destructive wipe boundaries, clean thread identity, and
   fresh bootstrap/rollback procedure.

Contract changes designed in this phase:

- `LLM_CONTENT_CONTRACT.md`: revise LC6, LC9a, LC24–LC35, LC39–LC40,
  LC46, and LC48a.
- `LEARNER_FLOW_CONTRACT.md`: preserve LF2 and LF5–LF9 learner behavior and add
  only the full feedback-thread reset behavior.
- `STORAGE_CONTRACT.md`: clarify S17/S18 sense, paradigm, canonical form,
  register/variant, prompt revision, consolidated target-schema initialization,
  and destructive rollout semantics.
- `PREFETCH_CONTRACT.md`: align P13–P15 and P21/P23 with seed QA, independent
  validation, checkpoint fingerprints, and typed rejection.
- `OBSERVABILITY_CONTRACT.md`: require prompt/schema/model/SDK fingerprints,
  per-attempt provider outcomes, thread role, and tool-use evidence.
- `LIVE_TEST_CONTRACT.md`: define the Codex-only content-eval tier and hard
  prohibition on Google/Vertex/direct OpenAI traffic for that tier.

Fresh-schema design:

- squash each database's obsolete migration chain into one baseline initializer
  that creates only the final approved schema and records its target version;
- provide no vCurrent-to-vNext upgrade, legacy-row import, compatibility shim,
  or database downgrade path;
- make the deployment cutover stop the service, resolve and validate the exact
  configured database targets, wipe only those targets, and bootstrap empty
  user/service/shared-inventory/trace stores on the next start;
- old broad-scope thread mappings disappear with the service DB. New PromptSpec
  scopes must not discover or resume legacy SDK threads from residual runtime
  files;
- use `sense_key`, `paradigm_key`, `variant`, and `register` in the final schema
  where they express the approved model; redesign the baseline directly where
  they do not;
- enforce published-form immutability for content created after the fresh
  bootstrap. Historical cards and SRS state are intentionally not imported.

Exit gate:

- All four ADRs and fresh-bootstrap/destructive-cutover tests are specified and
  consistent with every affected contract.

### Phase 3 — Codex execution, versioning, and observability

Goal: make provider behavior safe and reproducible before rewriting content.

Work:

1. Implement the `PromptSpec` registry and propagate its fingerprint through
   calls, traces, checkpoints, thread lifecycle, and content policy.
2. Replace embedded “CURRENT SYSTEM INSTRUCTIONS” with task-specific developer
   policy at thread creation. Phase 3 sends one canonical, versioned JSON
   transport envelope whose payload is the existing rendered task request; it
   must never concatenate task policy and payload in the Codex turn wrapper.
   Phase 4 replaces that temporary rendered payload with strict task-family
   input models, and Phase 6 may then rewrite the semantic rubric against
   source-backed fixtures and compatibility gates. The envelope is a staged
   authority boundary, not a claim
   that the legacy request body is already a fully typed domain object.
3. Implement the task policies in section 5.2. Generation and validator thread
   IDs must be provably distinct; rejected drafts must not be available to the
   next generation call.
4. Replace provider booleans with a capability object describing native
   instruction authority, structured output, hard output cap, explicit response
   chaining, implicit thread history, cache key behavior, refusal/status data,
   tool disablement, and archive support.
5. Inspect `TurnResult.status` and error/refusal/incomplete fields before JSON
   parsing. Define typed terminal outcomes and retry only the classes designated
   retryable.
6. Trace every attempt independently, including invalid structured output,
   usage, status, thread role, and cleanup result. Do not store private reasoning.
7. Retry schema failures in a fresh thread by default. A corrective turn is
   allowed only when its exact diagnostic payload is bounded, non-sensitive, and
   eval-proven.
8. Make `/reset` remove durable feedback mappings, evict in-memory state, and
   archive all corresponding SDK threads best-effort with observable partial
   failure. With isolated feedback calls, no new long-lived feedback history is
   created.
9. Add dependency constraints/lock evidence for the accepted Codex SDK/runtime
   while retaining the project's chosen dependency-management policy. Re-run
   evals whenever SDK/runtime/model behavior changes because `gpt-5.6-sol` has no
   dated immutable snapshot in the current public model catalog.
10. Attest that a text-generation turn made no tool call. `deny_all` plus
    read-only sandbox remains defense in depth, not the sole assertion.
11. Preserve the checked-in S01 Phase 0 fingerprint as an immutable historical
    comparison artifact. Do not update it merely to make implementation changes
    pass. Current drift/completeness is instead enforced by the versioned live
    inventory, PromptSpec registry/schema hashes, and explicit candidate reports.

Exit gate:

- Injection fixtures cannot override task policy.
- Generator and validator never share history.
- Legacy prompt threads cannot be resumed accidentally.
- `/reset` has complete lifecycle tests.
- Every provider attempt is attributable to an exact PromptSpec and runtime.

### Phase 4 — Strict schemas and truthful runtime inputs

Goal: make the typed boundary the single source of structural truth.

Work:

1. Introduce a strict base model (`extra="forbid"`) and explicit string/list
   bounds; remove empty defaults from required identity fields.
2. Enforce cross-field invariants, including valid/issue consistency, feedback
   correction requirements, topic seed bounds/uniqueness, slot uniqueness, and
   full candidate metadata.
3. Replace free-text unit issues with typed field, code, severity, and concise
   evidence. Separate hard rejection from advisory quality notes.
4. Remove the silent heading-stripping validator. Surface it as typed rejection
   evidence in the deterministic gate.
5. Decide one hint contract and enforce it across schema, prompt, UI, and tests.
6. Make the existing mode and exercise-type enums fail closed.
7. Keep `LearningUnitOutput` compatible with the established flat bilingual
   mini-dialogue/exercise payload while making it strict, bounded, and internally
   consistent.
8. Pass the complete lemma-form candidate to independent validation, including
   lemma type, omissions, and gradation evidence.
9. Distinguish successful full coverage from an honest diagnostic omission.
   Production publication still requires the approved exact-coverage policy.
10. Remove fake `0`/`none`/empty evidence. Use typed `null`/unavailable or populate
   real persisted values. Rename pair rank so it is not presented as frequency.
11. Preserve the existing exercise-selection behavior; do not introduce a new
    modality/task-shape scheduler in this prompt-focused plan.
12. Preserve the binary feedback output contract while making its acceptance
    rubric explicit for `fill_blank`, `rewrite`, and `answer`.
13. Split metadata equality from contextual orthography: canonical target
    identity is exact, while sentence-initial capitalization and approved
    contextual realization follow a deterministic documented rule.
14. Add a local lexical safety boundary for topic candidates before any model
    output is interpolated into a later request. Decide through eval whether an
    independent seed QA stage adds value beyond strict schema plus local checks.
    Preserve canonical case/hyphenation and carry at least lemma, POS, sense
    proposal/gloss, proper-name status, and register evidence until stable lexical
    identity is resolved.
15. Remove dead builders/parameters or move them into an explicitly named,
    versioned diagnostic module with no production-contract implication.

Exit gate:

- Generator prompt, output schema, deterministic gate, validator input, and
  publication rule agree field by field.
- No active builder argument is unused and no active prompt claims unavailable
  evidence.

### Phase 5 — Finnish morphology and curriculum catalog v3

Goal: make model requests linguistically defensible and storage-safe.

Work:

1. Review every lemma type and slot against Finnish-language sources. Record
   source, productivity, defectiveness, analytic shape, register, variation,
   curriculum rationale, and fixture status. Qualified independent review may
   later promote the applicable fixtures to human gold.
2. Correct the verb progression, explicitly evaluating active perfect and
   pluperfect and conditional perfect before retaining later passive/rare forms.
3. Audit all register labels consistently, especially plural finite forms.
   Add explicit spoken variants only where the lexical/storage ADR can represent
   them safely; do not call a slot spoken merely because its surrounding card
   may be colloquial.
4. Replace categorical count/mass tie-breaking with sense-level behavior and
   evidence. Consider a common-noun type plus explicit number/productivity flags
   if it evaluates better than the current binary taxonomy.
5. Resolve consonant gradation at full lexeme/paradigm level. Evaluate an
   authoritative/deterministic Finnish morphology source or independent
   analysis; do not infer the global flag solely from the projected learning
   subset or brittle suffix lists.
6. Require each catalog slot to resolve to one fully specified target or an
   explicit finite variant set. Add person/possessor features where required,
   represent auxiliary/negative-verb token roles for analytic constructions,
   and move `-minen` derivation out of the ordinary inflectional paradigm unless
   a narrowly defined construction is approved.
7. Add an applicability result before signing a lexeme-specific projection:
   `applicable`, `not_applicable`, `defective`, `rare_but_valid`, or
   `generation_error`. Honest non-applicability must not enter an endless retry
   path, and a generation error must not be disguised as a linguistic omission.
8. Review slot-level A1–B2 exposure as versioned curriculum policy. Use CEFR/YKI
   communicative objectives and production evidence; do not label the allocation
   as an official CEFR fact.
9. Require natural contexts for every selected slot inside the established
   mini-dialogue scaffold; do not persist a new task-shape compatibility axis.
10. Consolidate the catalog/content definitions into the target version used by
    the fresh schema. No v2 projection compatibility or active-card migration is
    required; the wiped installation generates only the new signed projection.

Exit gate:

- Every active slot and lemma-type decision has source/rationale/eval coverage.
- Canonical and spoken forms cannot collide in storage.
- Human-gold status remains explicitly pending unless qualified independent
  review is actually recorded; this does not block source-backed structural or
  prompt corrections.

### Phase 6 — Lean task-family prompt rewrite

Goal: rewrite prompts only after architecture and linguistic policy are stable.

Apply the same template to each family:

1. concise task identity and success criterion in developer instructions;
2. one ordered semantic rubric, without duplicated schema/code rules;
3. explicit trust boundary and no-tool boundary;
4. canonical typed JSON data as the final dynamic section;
5. structured output schema supplied by the SDK, not restated in prose;
6. no chain-of-thought request;
7. zero-shot baseline; add only eval-proven boundary examples;
8. version/hash bump and paired regression report.

Family-specific work:

- **Topic planning:** output a typed lexical candidate with lemma, POS/type hint,
  sense gloss/key proposal, topic fit, register evidence, and uncertainty where
  those fields are actually consumed. Require exactly the lexical shape the
  runtime supports; do not say “one token where possible” if multiword items are
  always discarded. Remove scheduler/storage narration.
- **Lemma sense/type:** resolve lexical sense before paradigm type. Present
  count/mass and defectiveness as evidence-based properties, not hard universal
  shortcuts. Do not use CEFR/mode as a substitute for lexical analysis.
- **Lemma forms:** generate canonical forms for the approved sense/paradigm and
  explicit variant identities. Generation sees the signed slot projection;
  validation receives the complete candidate in a fresh context.
- **Unit generation:** preserve the established 2–3-turn bilingual mini-dialogue,
  Russian grammar note, and one existing exercise kind; use real evidence and
  one source of register policy.
- **Unit QA:** use typed rubric axes for Finnish grammar, sense, pragmatics,
  register, translation, exercise answerability, level/task fit, and all
  field-language rules. Remain blind to generator history.
- **Feedback:** keep the existing binary result shape, apply explicit
  exercise-aware acceptance criteria, keep correction and explanation semantics
  consistent, and remain isolated per answer.
- **TTS:** keep separate from Codex; version/hash the instruction in the audio
  cache key and test normalization offline. No direct OpenAI live call in this
  plan.

Exit gate:

- Each rewrite beats or matches the approved baseline on its own task-family
  eval before it may be combined with the next family.
- Repetition and rendered-input size decrease without a semantic-quality
  regression. Token reduction is a measured benefit, not the sole target.

### Phase 7 — Offline verification and approved Codex-only evaluation

Goal: prove correctness, provider isolation, and production-flow equivalence.

Offline work first:

1. Run unit, integration, lint, fresh-schema bootstrap, prompt snapshot, catalog,
   storage identity, reset, retry, trace, and adversarial suites.
2. Run the repository-local eval graders against committed fixtures.
3. Test every database from an empty configured data directory: assert the exact
   final schema/version, foreign keys, triggers, indexes, startup idempotence,
   and absence of legacy tables or migration-only compatibility artifacts.
4. Test that a clean bootstrap cannot select old PromptSpec/thread/checkpoint
   identities. Test code rollback as another explicit stop, wipe, and fresh
   initialization of the prior release, never as a database downgrade.

Live work only after recording the exact pre-authorized scope in the active
session row:

1. Use only `LIVE_PROVIDER=codex`, exact model `gpt-5.6-sol`, online Codex SDK
   transport, and the exact Codex/Korp nodeids, repetitions, expected cost, and
   stop conditions recorded before launch. The operator's 2026-08-25 continuous
   authorization removes the need for another between-session confirmation.
2. Add a hard preflight/trace assertion that no Google/Vertex adapter, batch row,
   direct OpenAI text client, Audio/TTS client, or provider credential path was
   used.
3. Run task-family quality cases, generator/validator isolation, rejected-draft
   non-reuse, prompt-revision rotation, reset cleanup, refusal/schema retry,
   injection, long-session drift, and the real stable-supply production flow.
4. Keep Codex reasoning effort fixed at `xhigh`. The operator explicitly
   excluded `high`, `medium`, and all lower-effort comparisons from this plan;
   neither evaluation nor rollout may override the accepted `xhigh` setting.
5. Record per-task quality, retries, failures, input/output/reasoning/cached
   tokens, latency, thread count/rotation, and exact prompt/schema/runtime hashes.
6. Repeat nondeterministic cases according to the Phase 1 sampling rule. Do not
   declare acceptance from one favorable run.

Exit gate:

- All hard fixtures pass and semantic thresholds hold.
- Trace evidence proves exact model/provider/thread isolation and zero forbidden
  provider traffic.
- No Google Batch rows exist and no direct OpenAI request was made.
- Candidate quality is non-inferior or better; cost/latency changes are reported,
  not hidden.

### Phase 8 — Documentation and rollout/rollback readiness

Goal: leave a versioned prompt system and a verified runbook ready for an
operator-executed, bounded production database wipe and deterministic fresh
bootstrap. This phase performs no remote deployment or production wipe.

Work:

1. Update all contracts listed in Phase 2 plus `AGENTS.md`, `README.md`, catalog
   documentation, live runbook, and debug commands so they describe actual code.
2. Add a prompt/catalog change checklist: source review, eval change, version
   bump, target-schema impact, wipe confirmation, thread rotation, trace audit,
   and rollback.
3. Document rollout by explicit PromptSpec/content-policy version. New versions
   never reuse old histories or stale checkpoints.
4. Provide operator commands and safeguards to stop the production service,
   validate the exact configured DB paths, wipe only the configured
   per-user/service/shared-inventory/trace databases, deploy the target schema,
   and verify a clean startup. Do not execute those production actions in this
   plan.
5. Record the bounded Codex acceptance evidence that the operator can use when
   deciding whether to canary and expand the new version.
6. Preserve the prior code, PromptSpec, content policy, and its consolidated
   fresh-schema initializer for operational rollback. Rollback requires another
   explicit stop and DB wipe; it does not downgrade or reuse the new database.
7. Generate all cards and learner state anew through the normal durable flow;
   no audit, quarantine, or import of pre-wipe active cards is required.
8. Refresh accepted Codex live baselines and document exact SDK/runtime/model
   metadata.

Exit gate:

- Code, prompts, consolidated target schemas, catalog, traces, tests, contracts,
  and runbooks describe the same production flow.
- Destructive rollout and code rollback both use validated, narrowly targeted
  wipes plus fresh initialization, with no cross-version thread reuse.

## 7. Global acceptance criteria

The plan is complete only when all of the following are true:

- Every production prompt is registered, versioned, traced, and covered by a
  task-specific eval.
- Every dynamic field is typed, trust-classified, consumed, and semantically
  truthful; there are no fake evidence values or unused active arguments.
- Task policy has actual developer authority in Codex; untrusted data remains
  data even when it contains instruction-like text.
- Generators and validators never share history; rejected drafts do not enter a
  later generation context.
- `/reset` also clears/archives learner-feedback provider state with observable
  outcome.
- Schemas reject extra keys and enforce all structural/cross-field invariants;
  the application performs no silent semantic auto-fix.
- Lexical sense, paradigm, canonical form, and spoken variant identities are
  unambiguous and cannot collide across mode/topic workflows.
- YKI-oriented content uses practical general language inside the established
  product scaffold; it does not claim to simulate every YKI subtest, and CEFR
  claims are curricular rather than false word-level facts.
- Human-gold labels are claimed only where qualified independent review is
  actually recorded. Source-backed deterministic fixtures and all hard
  publication cases pass regardless of optional gold promotion status.
- Prompt changes are accepted through repeated task-specific evals, not wording
  assertions or self-judgment alone.
- The accepted live evidence uses only Codex SDK (`gpt-5.6-sol`) and approved
  Korp calls, with zero Google/Vertex/direct OpenAI traffic.
- Every database boots directly into the consolidated target schema from an
  empty data directory; production rollout intentionally discards existing DB
  contents and never attempts an in-place upgrade or downgrade.
- Published identities created after the fresh bootstrap are never silently
  rewritten.

## 8. Critical path and review gates

The mandatory order is:

1. Phase 0 inventory/preflight.
2. Phase 1 eval specification.
3. Phase 2 ADRs and consolidated target-schema design.
4. Phase 3 Codex authority/history/versioning.
5. Phase 4 strict schema/truthful runtime inputs.
6. Phase 5 Finnish catalog/identity policy.
7. Phase 6 prompt rewrite by family with source-backed fixtures and optional
   independent human-gold promotion.
8. Phase 7 offline tests, then the recorded pre-authorized Codex/Korp live
   evaluation.
9. Phase 8 documentation and rollout/rollback readiness; no deployment or
   production wipe is executed by this plan.

Do not run a dependent rewrite ahead of its ADR or source-backed fixtures.
Optional human-gold promotion is not an implementation blocker. Within a phase,
independent prompt families, fixture authoring, fresh-schema tests, and
documentation checks may run in parallel after their shared contract is fixed.

The operator approved implementation of these four defaults on 2026-08-25:

1. isolated logical Codex calls by default, with fresh blind validators and
   isolated feedback;
2. mode-independent canonical standard morphology plus explicit spoken
   variant/register identities;
3. the established mini-dialogue/exercise/feedback/UI/session flow as a fixed
   compatibility boundary for this prompt-focused project;
4. explicit production DB wipe followed by one consolidated target schema, with
   no legacy data migration or database downgrade path.
