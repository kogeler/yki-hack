# ADR-0003: YKI Modality and Curriculum Policy

Status: **Superseded by ADR-0005**  
Date: **2026-08-25**  
Owners: learner flow, curriculum policy, learning-unit schemas, and prompts

This decision is retained as historical evidence of an implementation branch
that exceeded the prompt-review scope. It is not an active architecture
constraint. ADR-0005 restores the existing learner flow as the binding
compatibility boundary.

## Context

The prior product shape labelled content `yki` or `real_life` but represented
nearly all learning through a short bilingual mini-dialogue and exact-form retrieval.
YKI measures practical language use across listening, speaking, reading, and
writing. A dialogue-only shape cannot truthfully represent notices, forms,
messages, extended responses, or receptive tasks, and CEFR is not a property of
an isolated word or inflection.

## Decision

### Modes and language policy

- `yki` means practical general-language tasks using situationally appropriate
  standard Finnish (`yleiskieli`) unless a source text legitimately contains
  another variety.
- `real_life` permits explicitly represented common spoken variants when the
  situation, audience, and variant evidence support them.
- Mode does not change canonical lemma/paradigm identity. It selects from signed
  realizations and task/register policy.
- Neither mode is “written only” or “always colloquial”. Register is determined
  by channel, genre, audience, relationship, and communicative purpose.

### Four modalities and task shapes

Every generated unit carries a discriminated activity shape with:

- modality and activity kind;
- channel/genre;
- situation, audience, and relationship;
- formality/register policy;
- stimulus and response scope;
- target lexical/form identity;
- answerability/acceptable-answer policy.

Supported families include:

| Modality | Representative shapes |
|---|---|
| Listening | Short exchange, announcement, instruction, voicemail |
| Speaking | Personal answer, service exchange, description, opinion/justification |
| Reading | Label/form, notice, message, practical informational text |
| Writing | Form field, short message, service request, connected opinion text |

A mini-dialogue remains a valid form-focused speaking/listening shape but is not
the universal container.

### Level progression

CEFR/YKI levels constrain communicative action and task complexity, not word
membership:

- A1: highly familiar information, short predictable stimuli, constrained
  responses, and immediate needs;
- A2: routine transactions and short connected descriptions/messages;
- B1: independently handle common situations, understand main points, and
  produce connected practical text/speech;
- B2: explain and justify viewpoints, process more detailed authentic practical
  material, and adapt register with greater control.

The versioned deterministic scheduler cycles all four modalities across stable
pair/form rank and records why each task shape was selected. Phase 5 still owns
source-backed slot/task compatibility review so rare morphology is not forced
into an unnatural activity.

### Scaffolding and feedback

Russian translation/explanation is learner scaffolding, not part of the Finnish
stimulus when it would invalidate a receptive YKI-like task. Scaffolding may be
reduced by level/task but remains available after response.

Feedback uses two explicit rubrics:

- exact-form mastery for tightly constrained form exercises;
- communicative acceptability for open YKI-style responses, with typed language
  issues that do not automatically make an understandable response wholly
  incorrect.

Both carry error category/severity and approved acceptable-answer scope.

## Consequences

- Schemas, storage, UI rendering, scheduling, prompts, and evals must support a
  discriminated task union.
- TTS stays a separate direct OpenAI Audio provider boundary. The current
  learner affordance can synthesize the Finnish activity block on request; it
  is not part of Codex text execution or its live-acceptance scope.
- Content generation becomes more complex but the stated YKI objective becomes
  truthful and testable.

## Rejected alternatives

- Treat YKI as literary/written Finnish only.
- Treat `real_life` as permission to contract every form.
- Use one mini-dialogue for all modalities.
- Assign a fixed CEFR fact to a lemma or form without task context.
- Grade exact form drills and open communicative answers with one binary rubric.

## Contract and verification map

- [learner flow contract](../../contracts/learner-flow.md): modality scheduling, rendering, answer flow, and
  feedback policy.
- [LLM/content contract](../../contracts/llm-content.md): discriminated schemas and task-specific rubrics.
- [shared supply contract](../../contracts/shared-supply.md): modality/task identity in durable work/checkpoints.
- [storage contract](../../contracts/storage.md): task shape and accepted content fields.
- Required evals: all nine YKI areas, four modalities, A1–B2, genre/audience
  register boundaries, receptive-task leakage, answerability, pragmatic pairs,
  Russian translation, exact near-misses, and communicative alternatives.

## References

- https://www.oph.fi/fi/koulutus-ja-tutkinnot/ennen-yki-testia
- https://www.oph.fi/fi/usein-kysyttya/mika-s2-oppimaaran-tehtava
