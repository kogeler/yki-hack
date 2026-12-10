# History

Everything below this directory is a completed implementation or audit record.
These records describe the checkout at the time the work was planned or
executed and may contain superseded paths, commands, schema versions, test
inventories, and provider assumptions. They are retained as evidence and must
not be used as a current runbook or behavioral specification.

Current authority lives in the [contracts](../contracts/README.md), current
[design decisions](../design/README.md), executable code, configuration, and
tests.

| Record | Status | Current authority |
|---|---|---|
| [Codex SDK provider](plans/codex-sdk-provider.md) | Completed implementation record (2026-08-23) | LLM, storage, observability, and live-test contracts |
| [Prefetch package split](plans/prefetch-package-split/PLAN.md) | Completed refactor design record | Current `src/yki/core/prefetch/` package and contracts |
| [Word-form learning architecture](plans/word-form-learning-architecture/02-implementation-plan.md) | Completed clean-slate execution record (2026-08-23) | Current contracts, code, and tests; its frozen ledger is execution evidence only |
| [Code review 01](audits/code-review-01/AUDIT_PLAN.md) | Completed code-audit record | Current contracts and test suite |
| [Live-test review](audits/live-tests/PLAN.md) | Completed live-test audit record | [Live testing contract](../contracts/live-testing.md), agent handbook, and `scripts/run_live.sh` |
| [Prompt-system review](audits/prompt-system-review/plan.md) | Completed through S18 (2026-08-26) | Current prompt/content contracts, ADRs, code, and tests |
| [Grammar-note levels](plans/grammar-note-levels.md) | Completed implementation record (2026-08-26) | Learner-flow, LLM/content, storage, and prompt-evaluation contracts |

Completed records are frozen except for mechanical moves and navigation fixes
required by documentation reorganization.
