# `yki_hack` role agent runbook

This is the canonical role-specific agent guidance. The scoped pointer at
`ansible/roles/yki_hack/AGENTS.md` exists so agent tooling discovers it.

## Molecule

- Use `molecule/Makefile`; it injects the shared base configuration and the
  standalone-role Git shim.
- Run the scenario through the root `make molecule-test` target, or the role's
  `molecule/Makefile`; `MOLECULE` may be an absolute executable path.
- The default scenario is Debian trixie with rootful Podman nested inside the
  Molecule-managed Podman container.
- Debug with separate `converge`, `idempotence`, and `verify` actions. Run
  `destroy` explicitly after collecting service journals and Podman logs.

## Test contract

The scenario synchronizes the real project, installs its real dependencies,
parses the project-root `.env` with `no_log`, mounts the real project-root
Google service-account key, stages the controller's file-based Codex login on
the managed test host, lets the role copy it into its private writable Codex
home, and starts the actual `python -m yki` Telegram polling process. The
scenario therefore uses real external credentials and must not
run in parallel with another long-polling process using the same Telegram token.

Converge first applies the role with the default `yki_hack_sync_data: false`,
asserts the fixture data was not copied, then explicitly enables data sync. The
verifier checks real Telegram initialization logs, systemd, Podman mounts,
source exclusions, the copied mode-`0600` credential, writable Codex home, the
SDK-bundled runtime, and the Debian/Python runtime.
