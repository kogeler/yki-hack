# Project Documentation

This directory is the canonical home for project documentation. The repository
root keeps only the short human and agent entry points in `README.md` and
`AGENTS.md`.

## Start here

- [User guide](user/README.md) — learner flow, modes, and Telegram commands.
- [Agent guide](agents/README.md) — task routing, working rules, and the boundary
  between current authority and historical evidence.
- [Development](development/README.md) — repository setup, testing workflow, and
  maintainer guidance.
- [Contracts](contracts/README.md) — normative runtime, storage, content, and
  acceptance behavior.
- [Design](design/README.md) — system overview, architecture decisions, and
  linguistic design evidence.
- [Runbooks](runbooks/README.md) — testing, diagnostics, deployment, and rollout
  procedures.
- [Reference](reference/README.md) — configuration, commands, dependencies,
  repository layout, timeouts, and Ansible role details.
- [History](history/README.md) — completed plans and audits that are retained as
  evidence but are not current specifications.

## Authority

Executable code and configuration remain authoritative for mechanics and
defaults. The contracts define stable behavioral boundaries. Design decisions
explain why those boundaries exist, and runbooks describe how to operate or
verify them. Historical records must not be used as current instructions.
