# ADR-0001: Codex Instruction and Thread Lifecycle

Status: **Accepted / Phases 3–7 implemented; optional human-gold promotion pending**  
Date: **2026-08-25**  
Owners: LLM provider boundary and prompt system

## Context

Before this decision, the Codex adapter gave only a generic envelope developer
authority and embedded each task's nominal system prompt beside untrusted task
data in one user turn. One durable shared-content thread could also carry
metadata generation, form generation, card generation, and validation. That
made task authority weaker than intended, correlated generator and validator
decisions, and let a rejected draft influence later work. Provider status,
retry, tool use, and history semantics were also hidden behind
provider-neutral booleans.

## Decision

### Prompt identity and authority

Every LLM task is represented by an immutable `PromptSpec` containing:

- task family and role (`generator`, `validator`, `classifier`, or `feedback`);
- semantic version and canonical prompt-content hash;
- output schema name/hash;
- model and reasoning policy identifiers;
- catalog/content-policy identifiers where applicable.

Stable task identity, policy, semantic rubric, trust boundary, and no-tool rule
are passed with real Codex developer authority when the SDK thread is created.
The turn input contains only one typed, canonically serialized data object. A
text delimiter is not treated as an authority boundary.

### Thread policy

The default production policy is one fresh logical Codex thread per attempt.

| Task | History policy |
|---|---|
| Topic candidates | Fresh attempt |
| Lemma sense/type | Fresh attempt |
| Lemma forms | Fresh generation attempt |
| Lemma-form validation | Fresh blind validation attempt |
| Learning-unit generation | Fresh generation attempt |
| Unit validation | Fresh blind validation attempt |
| Learner feedback | Fresh answer-specific attempt |

Generator and validator thread IDs must differ. Retry attempts use a new thread;
invalid or rejected output never becomes input history for another attempt.
Continuity can be introduced later only by an eval-backed ADR amendment with an
explicit task/domain scope, PromptSpec version, turn limit, and input-token
rotation limit. Validators and learner feedback remain isolated.

The durable service attempt registry records provider-attempt ID, task family,
role, PromptSpec fingerprint, model policy, domain scope, thread ID, lifecycle,
outcome, cleanup result, and timestamps. After thread creation, the adapter
attempts to insert one row with a unique attempt/thread ID in `started` state,
then updates it with terminal lifecycle and archival evidence; the row is never
a lookup key for resuming history. A failure before thread creation has no
thread-backed service row. A lifecycle-row insertion failure after thread
creation also has no durable row, but the created thread is still archived
before failure is returned and configured tracing attempts to retain the
provider-attempt evidence.

### Provider capabilities and outcomes

The provider interface exposes a capability value object rather than ambiguous
booleans. It records at least:

- native developer-instruction authority;
- strict structured-output support;
- hard versus advisory output limits;
- explicit response chaining versus implicit durable history;
- cache-key behavior;
- typed status/refusal/incomplete/error information;
- tool-disable and turn-item attestation support;
- thread archive support.

Each attempt ends in one typed outcome: `completed`, `refused`, `incomplete`,
`timed_out`, `cancelled`, `schema_invalid`, `provider_error`, or
`policy_violation`. JSON parsing is allowed only for `completed`. Retry policy is
explicit per outcome and bounded globally; refusal and policy violation are not
blindly retried.

### Tools, traces, and reset

Codex task threads run with no approved tools. `deny_all`, a read-only sandbox,
and explicit `web_search="disabled"` thread configuration are defense in depth;
they are not represented as hard removal of every read-only SDK affordance.
Acceptance additionally attests from returned turn items that no tool call
occurred. Empty or unknown/unattestable turn-item evidence fails closed for
publication tasks.

The trace sink attempts to give every attempt its own trace with
PromptSpec/schema/model/SDK/runtime hashes, thread ID/role, status, retry
decision, usage, and tool attestation. Production trace storage remains
best-effort; live acceptance requires complete one-to-one evidence. Private
reasoning content is not requested or persisted; the configured reasoning
effort is still applied and usage may record aggregate reasoning-token counts.
Thread archival is attempted as cleanup, but it is a success precondition: if
archival fails, otherwise valid output is withheld, the attempt ends as a
non-retryable `provider_error`, and its cleanup error remains durable. No fresh
retry is started while that thread may still be leaked.

`/reset` removes every successfully archived feedback-attempt row for that
learner and, while Codex is active, best-effort archives any unfinished thread.
After a switch to another provider, unfinished Codex rows remain visible as
partial cleanup until a later reset with Codex active can retry archival. A row
whose archive still fails is likewise retained as the observable retry handle;
shared-content and other-user rows are untouched. The
append-only trace index and raw trace files remain under the observability
retention boundary and are not erased by learner reset. The
production DB wipe in ADR-0004 discards all attempt rows; new calls never
rediscover residual thread files because the adapter does not resume them.

## Consequences

- More SDK threads are created, trading some cached history for isolation and
  reproducibility.
- Task policies gain the intended authority and untrusted learner/model data no
  longer shares that authority level.
- Generator/validator agreement becomes meaningful evidence rather than
  self-confirmation from shared history.
- Provider-specific semantics become explicit at the application boundary.

## Rejected alternatives

- Keep one topic/level/mode thread and tell the model to ignore history: an
  instruction cannot erase context.
- Put XML tags around user data but retain one user-level policy blob: tags do
  not create instruction hierarchy.
- Reuse the same thread for a corrective schema retry: the invalid answer can
  bias the retry and conceal repeated failure.
- Treat `deny_all` as sufficient tool evidence: configuration does not attest
  the actual returned turn.

## Contract and verification map

- [LLM/content contract](../../contracts/llm-content.md): provider authority, capability/outcome, PromptSpec,
  retry, and isolation clauses.
- [learner flow contract](../../contracts/learner-flow.md): feedback isolation and `/reset` lifecycle.
- [shared supply contract](../../contracts/shared-supply.md): distinct generator/validator attempts and checkpoint
  fingerprints.
- [observability contract](../../contracts/observability.md): per-attempt identity/status/tool evidence.
- [live testing contract](../../contracts/live-testing.md): Codex-only scope and thread/tool attestation.
- Required tests: authority serialization, task/role/fingerprint keying, blind
  validation, rejected-draft non-reuse, typed outcome matrix, fresh retry,
  retryable reset cleanup, same-scope fresh-attempt concurrency, unique attempt
  identity, production archival, and tool canaries.
- Recorded current Codex evidence: complete text-LLM run
  `20260826_163841_27243`, using `gpt-5.6-sol` with fixed `xhigh` effort. It
  produced 36 independently audited, distinct, production-archived attempts
  across both supply rows, four two-note grammar rows, and both hard-policy
  canaries, with no tool-policy breach, retry, or batch job. The six content
  service/shared stores use schema 10/11 and pass `PRAGMA integrity_check`.
  The optional human-gold linguistic review, failure-only archive/shutdown
  branches, and legacy-provider compatibility remain separate and are not
  claimed by this run.

## References

- https://developers.openai.com/api/docs/guides/prompt-engineering
- https://developers.openai.com/api/docs/guides/structured-outputs
- https://learn.chatgpt.com/docs/codex-sdk
