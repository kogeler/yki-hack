# ADR-0005: Established Learner-Flow Compatibility

Status: **Accepted / scope correction implemented**  
Date: **2026-08-25**  
Owners: learner flow, learning-unit schemas, prompts, storage, and Telegram UI

## Context

The prompt-system review briefly expanded into a four-modality scheduler,
discriminated activity payloads, new persistence fields, changed Telegram
presentation, and a split feedback result. Those changes redesigned established
product behavior even though the assigned scope was prompt quality and its
supporting correctness defects.

The existing production flow is already an intentional product contract: a
short bilingual Finnish/Russian mini-dialogue, a Russian grammar-note phase, one of the
existing exercise kinds (`fill_blank`, `rewrite`, or `answer`), and binary
feedback. Correct feedback carries neither correction nor explanation;
incorrect feedback requires both a complete Finnish correction and a Russian
explanation.

## Decision

- Preserve the existing Telegram message order, labels, session transitions,
  lesson/review behavior, and TTS affordance, except that the explicitly
  approved grammar-note preference may omit NOTICING or select its detail level.
- Preserve the flat learning-unit and card payload used by that flow. The
  approved grammar-note extension stores independent standard and advanced text
  fields and chooses one (or none) only at presentation time.
- Preserve the existing three exercise kinds and binary feedback result.
- Prompt work may strengthen developer authority, typed inputs, strict bounds,
  validation, provenance, retry isolation, and Finnish linguistic accuracy.
- Prompt policies may apply exercise-aware grading internally, but must return
  the established feedback shape and must not claim to produce an official YKI
  proficiency score.
- YKI-oriented prompts use practical general Finnish in the established
  learning scaffold. They do not claim that one mini-dialogue simulates every
  YKI subtest.
- Finnish morphology may represent sense, paradigm, applicability, analytic
  components, and explicit register variants internally. It must not acquire a
  task-shape or modality axis solely to support a product redesign.

Any future change to these learner-facing or business-flow boundaries requires
a separately scoped product decision. It cannot enter as an incidental prompt
refactor.

## Consequences

- The four-modality scheduler and discriminated activity/retrieval union are
  removed.
- Shared-card storage continues to use the established flat content fields.
- Eval coverage spans the nine YKI topic areas, A1–B2, both existing modes, and
  the three existing exercise kinds without inventing modality coverage.
- Prompt rewrites can proceed independently by task family while end-to-end
  compatibility tests protect the existing learner experience.

## Rejected alternatives

- Treat a prompt review as authorization to redesign Telegram UI or sessions.
- Replace the mini-dialogue with a four-modality activity union.
- Persist a new modality/task-shape schedule.
- Split the learner-visible feedback contract into new result types.

## Contract and verification map

- [learner flow contract](../../contracts/learner-flow.md): established presentation, answer, feedback, and
  session behavior.
- [LLM/content contract](../../contracts/llm-content.md): strict flat unit/feedback schemas and task-aware
  prompt policy.
- [storage contract](../../contracts/storage.md): flat shared-card payload and unchanged learner result
  semantics.
- [shared supply contract](../../contracts/shared-supply.md): generation and QA preserve the established card
  contract.
- Required evidence: formatter/session/conversation compatibility tests,
  shared-card round trips, schema tests, prompt evals, and full offline suites.
