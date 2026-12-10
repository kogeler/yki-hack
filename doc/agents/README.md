# Agent documentation

This section routes agents to the smallest authoritative context needed for a
task. The root [`AGENTS.md`](../../AGENTS.md) contains repository-wide mandatory
rules; a nested `AGENTS.md` may add rules for its subtree.

## Task routing

| Task | Read first | Then use |
|---|---|---|
| Telegram/session/SRS/reset/TTS | [Learner-flow contract](../contracts/learner-flow.md) | [Agent handbook](handbook.md) |
| Prompts/schemas/providers/Finnish content | [LLM-content contract](../contracts/llm-content.md) | [Prompt-evaluation contract](../contracts/prompt-evaluation.md) and relevant ADR |
| SQLite/shared inventory/schema bootstrap | [Storage contract](../contracts/storage.md) | [Diagnostics runbook](../runbooks/diagnostics.md) |
| Background supply/batch/recovery | [Shared-supply contract](../contracts/shared-supply.md) | [Agent handbook](handbook.md) |
| Traces/evidence/auditing | [Observability contract](../contracts/observability.md) | [Diagnostics runbook](../runbooks/diagnostics.md) |
| Live tests/provider acceptance | [Live-testing contract](../contracts/live-testing.md) | [Live-testing runbook](../runbooks/live-testing.md) |
| Deployment/Ansible | [Deployment runbook](../runbooks/deployment.md) | [Ansible role reference](../reference/ansible-role.md) and scoped role instructions |

## Detailed handbook

The [agent handbook](handbook.md) contains the repository map, environment and
test setup, exact management commands, operational notes, deployment details,
and the checked timeout inventory. Contracts remain authoritative for behavior;
the handbook is the operational source of truth.
