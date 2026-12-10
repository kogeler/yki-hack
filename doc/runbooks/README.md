# Runbooks

Runbooks describe bounded operational procedures. Read the governing
[contracts](../contracts/README.md) before running commands that access external
providers, mutate persistent data, deploy the service, or perform a production
cutover.

- [Development and offline testing](development-and-testing.md) — environment
  setup, linting, offline suites, coverage, and test structure.
- [Live testing](live-testing.md) — provider-scoped launch, monitoring,
  acceptance evidence, and failure diagnosis.
- [Diagnostics](diagnostics.md) — prompt, supply, inventory, corpus, and provider
  inspection commands.
- [Deployment](deployment.md) — Ansible/Podman deployment and operational
  verification.
- [Prompt-system rollout](prompt-system-rollout.md) — prompt/catalog change
  checklist and operator-controlled schema rollout or rollback.

The broader [development guide](../development/guide.md) connects these
procedures to the repository workflow and command reference.

Live-test commands are not reusable authorization. The
[live testing contract](../contracts/live-testing.md) defines the current
approval and evidence requirements.
