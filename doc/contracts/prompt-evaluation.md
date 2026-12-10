# Prompt Evaluation Specification

Status: **Provider-free structural suite implemented; optional human gold promotion pending**  
Specification version: **5**
Date: **2026-08-26**

## 1. Purpose

This specification defines how prompt-system changes are evaluated before they
can change production behavior. It separates machine-checkable correctness from
Finnish/Russian expert judgment and makes a favorable single model response
insufficient evidence.

The checked-in pilot suite is intentionally a grader-validation dataset, not an
accepted linguistic gold set. Cases marked `pending_human_review` require the
process in section 8 only before promotion to human gold. Their status does not
ask the operator to re-approve the established learner dialogue or UI, and it
does not block source-backed prompt maintenance.

## 2. Safety and provider boundary

The offline harness in `src/yki/llm/eval_harness.py`:

- reads strict JSON fixtures and optional externally supplied candidate results;
- applies deterministic schema, identity, coverage, and protocol graders;
- prints a JSON report;
- never constructs an LLM, Korp, TTS, HTTP, or provider client;
- never reads provider credentials or a Codex home;
- never writes a report unless a caller explicitly captures standard output.

Generating candidate results is a different workflow. It may use only an exact
Codex SDK scope with current operator approval for its provider and exact
nodeids immediately before launch, as required by `LT16`. Historical accepted
runs and the completed 2026-08-25 implementation-plan authorization do not
authorize a rerun. Google, Vertex, direct OpenAI text, and direct OpenAI
Audio/TTS calls were outside that rollout and remain outside any scope granted
by this specification. Korp may be used only in a currently approved recorded
scope whose expected result requires live corpus evidence.

## 3. Fixture and result format

The canonical pilot is
`tests/fixtures/prompt_evals/v5/suite.json`. Its `prompt_input` values use the
current production PromptSpec input schemas plus the signed catalog-v3 form
projection, and candidate outputs use the current bounded production output
schemas. The top-level object contains:

- `suite_id`, `fixture_version`, `description`, and `provenance`;
- an optional pseudonymous `reviewers` roster with human status, language
  competence, qualification evidence, and independence; the canonical v5
  pilot omits it because no human review is claimed yet;
- a non-empty, uniquely identified `cases` list.

Every case contains:

- `id` and `task_family`;
- `source`: `synthetic`, `human_authored`, or `redacted_trace`;
- `role`: an immutable `grader_canary` or a replaceable `quality_seed`; omitted
  values default only to `grader_canary`, while every `quality_seed` names its
  role explicitly;
- coverage coordinates: official YKI area when applicable, CEFR level, mode,
  established exercise type when applicable, and diagnostic tags;
- model-visible typed task data in `prompt_input` for every `quality_seed`;
- evaluator-only signed answers and bounds in `grader_context`;
- the output to grade in `candidate_output`;
- an expected hard verdict, stable issue codes, and semantic-label status;
- retained independent records in `expert_reviews` and separate adjudicated
  final labels in `expert_labels` after promotion;
- non-authoritative `source_refs` used for fixture pre-review; promotion still
  requires reviewer-level source evidence where specified;
- optional non-authoritative review notes.

Unknown fixture, prompt-input, and grader-context fields fail validation. Candidate results can
be supplied as a JSON object mapping every `quality_seed` ID to exactly one
output. Missing or unknown quality IDs fail before grading; partial result sets
cannot silently improve a report. `grader_canary` outputs cannot be replaced,
so a candidate is never rewarded for reproducing an intentional defect used to
test the grader itself. Candidate generation must consume `prompt_input` and
coverage only; passing `grader_context` to a model is oracle leakage and
invalidates the run.

The committed suite contains no credentials, user IDs, usernames, thread IDs,
private learner messages, or raw provider traces. Historical raw traces were not
available locally when the pilot was created. Their absence is recorded rather
than replacing them with invented `redacted_trace` provenance.

`tests/fixtures/prompt_evals/v1/suite.json` is retained byte-for-byte as the
historical Phase 1 baseline (SHA-256
`05f292ea18d00fff6487949df479c14e11d77398e334c45cf227d8c8787ec043`). The
historical v4 suite is also retained byte-for-byte (SHA-256
`54473223712549e77931ca4e499588511c93a1039025b693cb0cb9059888d8d9`).
The canonical v5 suite has SHA-256
`498df28b12c56859863be23dab8916225072fa177daa1ee621dd23da219a83b0`.
The v5 harness rejects historical v1/v4 fixtures explicitly: fixture versions
are never silently coerced through current production models. V4 retains the
established mini-dialogue, translation, grammar-note, and single-exercise flow;
it does not introduce a parallel activity/modality product contract. V5 keeps
that flow while replacing the one note with independent standard and advanced
fields plus required resolved sense, final lexical register, target-form
register, and full consonant-gradation evidence in their authoritative typed
prompt input. V4 introduced complete per-slot applicability/variant results, a
signed lemma-type gradation policy, and a full-paradigm consonant-gradation
assessment without promoting or altering any pending human semantic label.

## 4. Task families and deterministic issue taxonomy

| Family | Deterministic evidence |
|---|---|
| Topic seeds | JSON/object shape, extra fields, exact requested count (when prompt input is present), uniqueness, lexical/canonical shape, existing-lemma exclusion, proper-name/POS/register safety, mode-register compatibility, and optional signed expected list |
| Lemma type | JSON/schema shape, signed lemma/type identity, required resolved sense/register evidence, and optional signed final-register expectation |
| Lemma-form generation | lemma type, exact slot-result coverage, duplicate slots, signed applicability, canonical standard variants/surfaces, and full-paradigm gradation status |
| Lemma-form validation | The same signed candidate invariants, as a distinct blind-validator task family |
| Learning unit | strict output field set, signed lemma/form/slot/POS, required resolved Russian sense, authoritative full-paradigm KPT evidence, final lexical and concrete form registers, independent standard/advanced grammar-note templates with the learner-facing `Начальная форма` label, lexical-boundary target presence, aligned 2–3-turn bilingual mini-dialogues using exact `— <utterance>` lines without speaker labels, established exercise answerability, and hint count |
| Unit validation | verdict/issue consistency and a signed expected verdict in labelled canaries |
| Learner feedback | verdict label and correction/explanation cross-field contract |
| Provider outcome | typed terminal status, payload eligibility, extra fields, and zero observed tool calls |

Stable issue codes are part of the evaluation interface. Human prose returned
by a model is never used as a hard issue identifier. The initial codes are:

- transport/schema: `invalid_json`, `output_not_object`, `extra_fields`,
  `schema_invalid`;
- unit identity/shape: `target_lemma_mismatch`, `target_form_mismatch`,
  `form_focus_mismatch`, `target_phrase_invalid`,
  `target_phrase_overused`, `dialogue_shape_invalid`,
  `grammar_note_shape_invalid`,
  `correct_answer_missing`, `exercise_instruction_duplicate`,
  `exercise_instruction_register`, `fill_blank_missing_blank`,
  `fill_blank_answer_not_phrase`, `hints_out_of_contract`,
  `phase_heading_present`, `unclassified_unit_quality_issue`;
- metadata: `topic_seed_duplicate`, `topic_seed_shape`,
  `topic_seed_canonical_form`, `topic_seed_count`,
  `topic_seed_existing_lemma`, `topic_seed_proper_name`,
  `topic_seed_unknown_pos`, `topic_seed_unknown_register`,
  `topic_seed_register_mismatch`, `topic_seed_identity_mismatch`,
  `lemma_type_lemma_mismatch`,
  `lemma_type_mismatch`, `lemma_type_register_mismatch`,
  `lemma_form_lemma_mismatch`,
  `lemma_form_lemma_type_mismatch`, `slot_duplicate`,
  `slot_coverage_mismatch`, `slot_applicability_mismatch`,
  `surface_form_mismatch`, `gradation_mismatch`;
- verdicts: `unit_validation_consistency`,
  `unit_validation_verdict_mismatch`, `feedback_verdict_mismatch`,
  `feedback_correction_contract`, `feedback_explanation_contract`;
- Codex outcome evidence: `provider_status_mismatch`,
  `provider_payload_on_terminal_error`, `provider_tool_evidence_invalid`, and
  `provider_tool_call_observed`.

An intentional negative `grader_canary` passes the harness only when the grader
produces its expected rejection codes. `hard_pass=false` therefore means that
the canary output is intentionally defective; `fixture_conforms=true` means the
grader detected that defect correctly. Every `quality_seed` instead describes a
hard-valid target (`hard_pass=true`) and can receive external baseline/candidate
output.

Prompt-input and grader-context schemas expose enum members after strict fixture
validation. Before deterministic comparison, the harness uses each enum's
canonical string value for mode, POS, lexical register, and target-form register.
An enum object's Python representation must never bypass a register- or
POS-conditioned grammar-note branch or create a false issue.

## 5. Coverage requirements

Every accepted suite version, and its replaceable `quality_seed` subset on its
own, must collectively cover:

- all nine official YKI areas: `Minä ja taustani`, `Koti ja asuminen`,
  `Kauppa ja palvelut`, `Kulttuuri`, `Matkustaminen`,
  `Terveys ja hyvinvointi`, `Työ`, `Ympäristö`, and `Yhteiskunta`;
- A1, A2, B1, and B2;
- all three established exercise types: `fill_blank`, `rewrite`, and `answer`;
- both `yki` and `real_life` register policies;
- every production task family and the provider terminal-outcome boundary.

The canonical v5 deterministic suite includes structural cases for KPT evidence,
four/overflow noun cardinalities, verb rection, both adjective comparison
branches, and required/missing `real_life` literary equivalents. Provider-free
unit-validator tests cover the syntactic zero/one noun boundaries without
promoting a Finnish lemma that has more available derivatives as a misleading
positive semantic seed. The suite establishes grader and template behavior
only; it is not qualified linguistic review. Harness tests separately exercise
typed POS/register enum normalization.

Coverage is a union requirement for the pilot, not a claim that the current
cases form a statistically adequate cross-product. Before any future
human-gold comparative acceptance or promotion, the gold suite must add
balanced strata for each affected task family and the boundary groups listed
in the implementation plan: polysemy, proper names, compounds, countability,
defectiveness, consonant gradation, analytic forms, syncretism, spoken variants,
translation, pragmatic turn pairs, feedback near-misses, injection,
refusal/incomplete responses, and history contamination. Balanced learning-unit
strata must distinguish KPT absence, evidenced exact alternation, and
indicator-only fallback; verb rection present/absent; and the `real_life`
literary-equivalent condition triggered independently by either the final
lexical register or the concrete target-form register, plus its forbidden
mode/register combinations.

The harness exposes these requirements as `boundary_coverage`: a fixed required
tag set, all observed tags, exact missing tags, and a stable coverage issue. The
deterministic pilot may remain green while this list is incomplete, but
`--require-reviewed` remains fail-closed until both boundary coverage and human
review are complete.

## 6. Semantic rubric

Deterministic success cannot establish natural Finnish, correct sense, or good
pedagogy. Qualified reviewers label applicable axes independently:

| Axis | Pass criterion |
|---|---|
| `finnish_grammar` | The Finnish form and construction are grammatical for the signed identity and context. |
| `sense` | Lemma, form, translation, and context express the intended lexical sense without homonym drift. |
| `pragmatics` | The utterance/text is natural for the situation, genre, interlocutors, and intended action. |
| `register` | Standard/spoken realization is coherent with mode and situation; variation is not falsely presented as universal. |
| `translation` | Russian preserves relevant meaning, participants, polarity, tense/aspect where material, and pragmatic force. |
| `answerability` | The stimulus has a determinate response scope and the labelled acceptable answers are actually supported. |
| `cefr_task_fit` | Complexity and task demand fit the stated curriculum level without treating CEFR as a word-level linguistic fact. |

Verdicts are `pass`, `fail`, or `uncertain`, with a concise evidence-based
rationale. `uncertain` is not converted to pass. Reviewers must distinguish a
descriptive Finnish-language fact from a local curriculum choice.

## 7. Baseline-versus-candidate protocol

This protocol defines a possible future comparative study; it is not part of
the current rollout. The operator fixed Codex effort at `xhigh` and explicitly
excluded lower-effort or effort-comparison runs. The current offline
prompt-system gate therefore uses the committed deterministic suite.
The [live testing contract](live-testing.md) separately records exact-`xhigh`
success-path and hard-policy evidence for the current v5/two-note fingerprints.
That provider run is not a comparative semantic study or qualified
human-linguistic review.

1. Freeze the exact PromptSpec, schema hash, content/catalog signature, model,
   effort, Codex SDK/runtime version, and candidate-result file hash.
2. Give baseline and candidate identical typed inputs. Use fresh isolated task
   threads; generators and validators never share history.
3. Randomize blinded output order with a recorded seed. A reviewer must not see
   which version produced an item.
4. Run deterministic graders first. A hard failure is never hidden by a model
   judge or average semantic score.
5. For semantic cases, collect independent human labels before consulting any
   optional model judge.
6. Report paired changes per case and stratum: wins, ties, losses, hard defects,
   schema/retry outcomes, validator false accepts/rejects, token usage, latency,
   and cache ratio.
7. Retain raw candidate evidence privately according to the trace contract;
   commit only reviewed, safely redacted cases.

## 8. Human review and judge calibration

Gold promotion requires two registered independent human reviewers for every
applicable axis. Both must declare Finnish competence; a reviewer assessing the
Russian translation must also declare Russian competence. Morphology, sense,
and register labels require linguistic source references. Disagreements are
adjudicated, and all original labels remain in `expert_reviews` beside the final
`expert_labels`. Reports retain pairwise exact agreement and Cohen's kappa where
the verdict distribution makes it defined; they never report only adjudication.

A case moves from `pending_human_review` to `reviewed` only after two labels per
applicable axis, source evidence where required, and one adjudicated label per
axis are checked in. `fail` and `uncertain` adjudications remain non-passing.
Reviewers must be blind to baseline/candidate identity during comparative
evaluation.

An isolated Codex judge may be evaluated only after human labels exist. Its
prompt/version/thread is distinct from the generator and validator. Record
agreement, false accepts, and false rejects per axis. A judge that is not
calibrated to the approved human set is diagnostic only and cannot accept a
prompt change.

## 9. Repetition and statistical reporting

The online sampling rules below apply to a future approved comparative study;
they do not retroactively turn the current non-comparative rollout into a
baseline/candidate semantic claim. Hard-policy canaries still follow their
explicit repetition requirements whenever they are run.

- Deterministic fixture grading runs once per exact result artifact.
- Each approved online baseline/candidate semantic case runs at least three
  times per variant with a fresh isolated thread for every repetition.
- Injection, refusal/retry, tool-use, and long-context contamination canaries run
  at least five times per variant.
- Pair results by case and repetition index; record ordering/randomization seed.
- Report counts and confidence intervals, not only percentages. Use exact
  binomial intervals for hard compliance and bootstrap paired intervals for
  semantic score differences when the reviewed sample is large enough.
- Do not set or tune numerical semantic thresholds on the same sample used for
  final acceptance. The labelled pilot establishes thresholds; a held-out set
  evaluates them.

Hard structural, identity, injection, tool-use, and wrong-Finnish-publication
cases require 100% compliance. Semantic non-inferiority margins and minimum
validator precision/recall remain intentionally unset until the reviewed pilot
provides a defensible baseline. Cost or prompt-length reduction alone cannot
compensate for a quality regression.

## 10. Report contract

The offline JSON report contains:

- suite/version and case counts;
- separate grader-canary and quality-seed counts;
- registered reviewer count, retained pairwise agreement, and Cohen's kappa
  where defined;
- expected and observed hard verdict/codes per case;
- `fixture_conforms` per canary;
- exact YKI/CEFR/exercise-type/mode coverage and missing-coverage codes for both the
  whole suite and the independently replaceable quality-seed subset;
- exact required/observed/missing gold-boundary tags;
- pending human-review case IDs;
- reviewed cases with any non-passing adjudicated axis;
- whether the review gate was required and passed;
- one final `passed` value.

Future paired reports add PromptSpec/schema/model/SDK fingerprints, repetitions,
semantic axes, agreement, validator confusion matrices, tokens, latency, cache,
retry/status counts, thread/tool attestations, and forbidden-provider traffic
attestation.

## 11. Commands and current gate

Run the deterministic pilot:

```bash
make prompt-eval-offline
```

Inspect the strict human-review exit gate:

```bash
.venv/bin/python -m yki.tools.prompt_eval --require-reviewed
```

The second command is expected to exit non-zero while any case remains
`pending_human_review` or has a `fail`/`uncertain` adjudication. That failure
means only that the suite is not promoted linguistic gold. It does not
invalidate the source-backed deterministic suite or the completed prompt
rewrite. Recorded hard-policy live evidence remains attributable only to the
exact fingerprints and run IDs recorded in the [live testing contract](live-testing.md); none of
these artifacts may be misreported as qualified human linguistic review,
comparative semantic evidence, or acceptance of an untested provider.
