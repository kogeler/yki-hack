# `yki_hack` Ansible role reference

Deploy the YKI Telegram bot from the current checkout into a systemd-managed
Podman container on a Debian-family host.

## Behavior

- Installs Podman, Buildah, rsync, and nested-container runtime dependencies.
- Synchronizes application code with `ansible.posix.synchronize` into
  `/opt/yki-hack/app` by default.
- Builds a content-addressed runtime image from the official
  `python:3.13-slim-bookworm` image. Dependencies come from the synchronized
  `requirements.txt`; application code remains a read-only bind mount.
- Persists application state in `/opt/yki-hack/data`, mounted at `/app/data`.
- Optionally synchronizes the controller's `data/` directory when
  `yki_hack_sync_data: true`. This is disabled by default.
- Stores runtime environment values in a root-only file and can install and
  mount a Google service-account key.
- Copies the managed host's Codex `auth.json` as root into a private writable
  home and mounts that home read-write at `/var/lib/yki-codex` only when
  `yki_hack_codex_credentials_dir` is non-empty. The source directory is never
  mounted. Empty disables the copy, mount, and related environment injection.
  With the read-only container root, empty does not by itself provide a usable
  Codex home; callers that keep it empty must supply an equivalent advanced
  runtime configuration themselves.
- Uses Podman's `passthrough` log driver by default so systemd journals each
  application line once instead of recording both the attached output and a
  second Podman journald copy.
- Enables SSH multiplexing for rsync so synchronization can reuse the
  controller connection established by Ansible.
- Supports `--check --diff` on both clean and deployed hosts. Preflight,
  directory, image-reference, configuration, systemd-unit, and service-state
  planning remain active. Synchronization, image inspection, secret copying,
  and environment-file rendering are planned when their managed-host
  prerequisites already exist; a clean check skips only operations whose
  package or directory prerequisites have not been materialized yet.

## Important variables

| Variable | Default | Description |
|---|---|---|
| `yki_hack_install_dir` | `/opt/yki-hack` | Installation root on the server |
| `yki_hack_project_src` | project root derived from `role_path` | Controller-side source checkout |
| `yki_hack_sync_data` | `false` | Synchronize local runtime data |
| `yki_hack_data_sync_delete` | `true` | Delete remote-only data during opt-in sync |
| `yki_hack_data_src` | `<project>/data` | Controller-side data source |
| `yki_hack_data_rsync_opts` | stable directory modes/times | Extra data rsync options |
| `yki_hack_python_image_tag` | `3.13-slim-bookworm` | Official Python Debian slim image tag |
| `yki_hack_environment` | `{}` | Environment passed to the bot |
| `yki_hack_google_service_account_key_src` | `""` | Optional controller-side key file |
| `yki_hack_codex_credentials_dir` | `""` | Optional existing managed-host Codex home; non-empty copies `auth.json` and enables the private writable home mount |
| `yki_hack_log_driver` | `passthrough` | Podman container log driver |
| `yki_hack_extra_volumes` | `[]` | Additional Podman volume arguments |
| `yki_hack_extra_args` | `[]` | Additional Podman run arguments |

Required `yki_hack_environment` keys are `YKI_TELEGRAM_TOKEN` and
`YKI_OPENAI_API_KEY`; a normal bot deployment must additionally define at least
one of `YKI_ALLOWED_USER_IDS` or `YKI_UNTRUSTED_USER_IDS`. Override
`yki_hack_required_environment` only for controlled test deployments that use a
custom container command.
`YKI_ALLOWED_USER_IDS` is a JSON list containing positive numeric IDs and/or
quoted `@username` selectors, for example `[123456789,"@example_user"]`.
Numeric IDs are preferred because usernames can be changed or reassigned.
Either list may contain `[]` when the other grants access.
`YKI_UNTRUSTED_USER_IDS` is an independent list that also grants access and
whose members receive the rolling generation quota. Any restricted match wins
if the lists overlap.
`YKI_UNTRUSTED_GENERATION_LIMIT_24H` defaults to `5`. Both optional settings are
parsed automatically from active `.env` lines by the playbook; commented lines
remain unset and use application defaults.

`YKI_OPENAI_API_KEY` is retained as a deployment requirement because the full
bot exposes TTS even when Codex supplies text. Codex itself reads credentials
from `$CODEX_HOME/auth.json` and never consumes that API key. When its optional
Codex home is enabled, the role copies the managed-host source to
`<install-dir>/data/codex/auth.json` with root ownership and mode `0600`, mounts
that home read-write, and injects `YKI_CODEX_HOME_DIR=/var/lib/yki-codex`. This
reserved runtime value overrides a matching entry in `yki_hack_environment`.
Codex can therefore refresh its credential and write thread rollouts/runtime
databases under the same home. Treat both source and copied auth files as
secrets. See the
[official Codex authentication guide](https://developers.openai.com/codex/auth).

`yki_hack_sync_data: true` never transfers `codex/auth.json`. The installed
`openai-codex` package supplies
its pinned runtime executable; no system Codex package is required.

The role keeps `--cap-drop=ALL`: the root-owned private copy is directly
readable by container root, so no capability exception is required. Ansible's
copy module updates it whenever the destination content or managed metadata
differs from the source, including after an SDK refresh of the private
destination; such reconciliation notifies a service restart.

Provider reasoning overrides belong in `yki_hack_environment` as
`YKI_CODEX_REASONING_EFFORT`, `YKI_OPENAI_REASONING_EFFORT`, and
`YKI_GOOGLE_REASONING_EFFORT`; their runtime defaults are respectively `xhigh`,
`xhigh`, and `high`. The selected provider uses one value for every text
workflow, including topic seeds.

For deployment steps see the [deployment runbook](../runbooks/deployment.md).
