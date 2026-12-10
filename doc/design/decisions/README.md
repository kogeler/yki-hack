# Prompt-System Architecture Decisions

[Design index](../README.md) · [Contract index](../../contracts/README.md)

These ADRs define the accepted target architecture for the prompt-system review
program. Each status line distinguishes implemented portions from later phases;
the decision is binding for new work, while behavioral contracts change only
with matching code and tests in the named implementation phase.

| ADR | Decision | Implementation phase |
|---|---|---|
| [ADR-0001](0001-codex-instruction-and-thread-lifecycle.md) | Codex instruction authority, isolated calls, typed outcomes, and tool attestation | Phase 3 |
| [ADR-0002](0002-lexical-sense-paradigm-and-variant-identity.md) | Lexical sense/paradigm identity and explicit register variants | Phase 3–5 |
| [ADR-0003](0003-yki-modality-and-curriculum-policy.md) | Superseded four-modality/task-shape proposal | Superseded by ADR-0005 |
| [ADR-0004](0004-fresh-schema-cutover.md) | Consolidated fresh schemas and destructive production cutover | Phase 3–5 and Phase 8 |
| [ADR-0005](0005-established-learner-flow-compatibility.md) | Preserve the established mini-dialogue/exercise/feedback/UI flow | Scope correction and all later phases |

Exact clause sequencing is recorded in
[contract transition matrix](contract-transition-matrix.md).

## Contract transition rule

An ADR is not evidence that runtime behavior already changed. Each ADR includes
a contract/test implementation map. A behavioral contract is updated only in
the same change that implements and verifies that behavior. Until then, the ADR
is a target constraint and the existing contract describes production.

## Accepted authority

The operator accepted the active defaults on 2026-08-25 and subsequently
clarified that established product behavior is a fixed compatibility boundary.
ADR-0005 therefore supersedes ADR-0003. The operator's uninterrupted-execution
authorization applied to the now-completed implementation-plan sessions; it is
not reusable approval for another live run, provider call, deployment, or
production cutover. Those actions retain their current contract/operator
approval boundaries.
