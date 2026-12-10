# AGENTS.md

> Scope: the whole repository unless a more specific nested `AGENTS.md`
> applies.

## Communication and source language

- Communicate with the human operator in **Russian**.
- Write code comments and project documentation in **English**.

## Required documentation route

1. Start with the [agent documentation index](doc/agents/README.md) and use its
   task-routing table.
2. Open the selected contract from
   [the contract index](doc/contracts/README.md).
3. For commands or operational work, follow the applicable
   [runbook](doc/runbooks/README.md).
4. Treat [historical plans and audits](doc/history/README.md) as evidence only,
   never as current authority.

The detailed repository map, configuration table, test conventions, live-test
rules, management commands, deployment procedure, and timeout inventory live in
the [agent handbook](doc/agents/handbook.md).

## Non-negotiable working rules

- Preserve unrelated and pre-existing worktree changes.
- Use `rg`/`rg --files` for discovery and `apply_patch` for text edits.
- Run offline pytest with `-v`, never `-q`; use the xdist settings prescribed by
  the handbook for integration scopes.
- Never run a live test, contact a provider, deploy, or mutate remote state
  unless the current user request explicitly authorizes that exact scope.
- When behavior covered by a contract changes, update its contract and tests in
  the same change.
- Runtime code and tests must not import defaults from documentation; use
  `src/yki/defaults.py` and typed settings.

## Fast offline checks

```bash
.venv/bin/python -m pytest tests/unit -x -v
.venv/bin/python -m pytest tests/integration -x -v -n 16 --dist=load
.venv/bin/ruff check src/ tests/
.venv/bin/ruff format --check src/ tests/
```

Live-test commands and acceptance rules are intentionally not duplicated here;
use [the live-testing runbook](doc/runbooks/live-testing.md) and
[live-testing contract](doc/contracts/live-testing.md).
