# Contracts

These documents define stable project behavior. A change to covered behavior
must update the applicable contract and tests in the same change.

| Contract | Clause prefix | Scope |
|---|---:|---|
| [Learner flow](learner-flow.md) | `LF` | Telegram and session behavior, learning phases, lesson/review flow, SRS, reset, and TTS. |
| [LLM and content](llm-content.md) | `LC` | Provider boundaries, structured schemas, prompts, content quality, topic seeds, and morphology. |
| [Storage](storage.md) | `S` | SQLite ownership, schema lifecycle, shared inventory, and user/service isolation. |
| [Shared supply](shared-supply.md) | `P` | Background generation, durable work, Batch transport, recovery, and finalization. |
| [Observability](observability.md) | `C` | Trace storage, event linkage, provider evidence, and observability acceptance. |
| [Live testing](live-testing.md) | `LT` | Live-test scopes, provider isolation, authorization, artifacts, and rerun policy. |
| [Prompt evaluation](prompt-evaluation.md) | — | Prompt inventory, offline graders, linguistic review axes, and prompt-change evidence. |

Architecture rationale lives under [design](../design/README.md). Operational
commands belong in [runbooks](../runbooks/README.md), not in the contracts.
