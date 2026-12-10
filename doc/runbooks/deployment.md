# Deployment runbook

The `ansible/` directory deploys the bot to one Debian-based server. The role synchronizes
the application directly from this repository, builds a small runtime image from
the official Debian slim Python image, and runs it as a systemd-managed Podman
container. Debian is required because the official Codex Python SDK depends on a
manylinux runtime wheel that is not installable on Alpine/musl. The published
Python package includes its pinned Codex runtime, so the managed host and image
do not need a separately installed `codex` executable.

## Configuration

1. Replace the checked-in `ansible_host` and `ansible_user` values in
   `inventory/hosts.yml` with the managed server's address and SSH account.
2. Populate the project-root `.env`. The playbook pre-tasks parse every active
   `YKI_*` entry and pass both secrets and runtime overrides to the role without
   logging their values. Commented and empty lines are ignored, and values are
   split only at the first `=`.
3. When deploying with `YKI_LLM_PROVIDER=google`, set
   `yki_hack_google_service_account_key_src` to the controller-side service
   account JSON. It is empty in the checked-in Codex inventory.
4. For the default Codex provider, use file-based credential storage on the
   managed host and set `yki_hack_codex_credentials_dir` to the directory that
   contains `auth.json`. The role default is empty; the checked-in server
   inventory uses `/home/debian/.codex`. With a non-empty value, the role runs
   as root, copies the managed-host file to
   `/opt/yki-hack/data/codex/auth.json`, and mounts that private writable home
   at `/var/lib/yki-codex`. The source directory itself is never mounted. See the
   [official Codex authentication guide](https://developers.openai.com/codex/auth).

An empty value is a valid mount-off configuration, not a usable credential
setup for the default read-only container by itself. To run Codex text in that
container, either set the role variable or explicitly provide an equivalent
writable home and credential mechanism through advanced role overrides.

Codex has one home for credentials, rollout JSONL, and runtime SQLite state; it
does not expose independent auth and thread paths. The copied file and its
directory are root-owned with modes `0600` and `0700`. Container root can read
and refresh that file through the read-write home mount without any added Linux
capability. On each deploy Ansible reconciles the destination content and
managed metadata against the managed-host source. No restart occurs only while
they already match; if the running SDK refreshed the private destination, the
next deploy copies the source again and notifies a restart even when the source
itself did not change. Treat
`/opt/yki-hack/data/codex/auth.json` as a secret. Optional controller data
synchronization explicitly excludes it.

The parsed `.env` also carries the provider-specific reasoning control. Keep
`YKI_CODEX_REASONING_EFFORT=xhigh` for the default deployment; direct OpenAI
uses `YKI_OPENAI_REASONING_EFFORT=xhigh`, while the configured
`google/gemini-3.1-pro-preview` path uses
`YKI_GOOGLE_REASONING_EFFORT=high`.
The old generic and topic-seed-specific names are not accepted.

To copy the local `data/` directory during a deployment, explicitly set:

```yaml
yki_hack_sync_data: true
```

The option is disabled by default. When enabled, the role previews the data
rsync, stops the service only if files differ, and mounts the synchronized
directory at `/app/data` in the container.

## Run

Run from the checkout root with Ansible on `PATH`; the Make targets keep the
working directory and configuration selection consistent:

```bash
make ansible-collections
make ansible-deploy
```

The playbook can be checked safely against a clean server:

```bash
make ansible-check
```

Check mode validates the inputs and reports file diffs, including the rendered
systemd unit. It derives the prospective image reference from controller-side
dependency inputs, so unit rendering also works on a clean host. Package
planning runs when the target already has the Python APT bindings. Rsync,
Podman, secret/environment updates, and systemd state checks are planned when
their managed-host executables, directories, or existing unit are available;
on a clean host only those operations with prerequisites that have not yet
been materialized are skipped.

The deployment configures a shared SSH `ControlPath` for Ansible and rsync.
With a hardware-backed SSH key, the initial Ansible connection performs the
YubiKey PIN/touch flow and the synchronization tasks reuse that authenticated
master connection. The root Make targets enter `ansible/` automatically. When
invoking `ansible-playbook` directly, run it from `ansible/` so Ansible loads
the included `ansible.cfg`.

`make ansible-syntax` performs the reusable syntax-only check. Override
`ANSIBLE_GALAXY` or `ANSIBLE_PLAYBOOK` with an absolute executable path when
Ansible is not on the default `PATH`.

The systemd-managed foreground container uses Podman's `passthrough` log driver.
Application stdout and stderr are therefore written to the service journal only
through systemd, without a second copy from Podman's default journald driver.

The default installation root is `/opt/yki-hack`. See the
[role reference](../reference/ansible-role.md) for its exact behavior and
variables, and [agent instructions](../agents/ansible-role.md) before changing
the role or Molecule scenario.
