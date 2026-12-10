# Prompt-System Change and Fresh-Schema Rollout Runbook

Status: **Ready for an operator-scheduled cutover; not executed**  
Date: **2026-08-26**

This runbook joins the prompt/catalog review checklist to the consolidated
fresh-schema cutover accepted in
[ADR-0004](../design/decisions/0004-fresh-schema-cutover.md). It does not authorize an agent,
test, ordinary Ansible deploy, or application startup to delete production
data. The operator schedules and executes the cutover separately.

The established Telegram dialogue, message order, exercise types, binary
feedback, session transitions, and review behavior are compatibility boundaries.
Prompt work must not redesign them.

## 1. Prompt and catalog change checklist

Complete every applicable item in the same change:

- Identify the exact task family and invariant owner: strict schema,
  deterministic local gate, developer-authority policy, catalog, or qualified
  human linguistic review. Do not duplicate one hard invariant in several
  layers.
- Keep the learner-visible mini-dialogue/exercise/feedback contract unchanged
  unless a separately approved product change explicitly widens that scope.
- Treat learner answers, generated drafts, restored card content, and corpus
  text as typed untrusted data. Stable task policy belongs only in the
  PromptSpec developer instructions.
- For a policy or typed-input change, bump the task PromptSpec SemVer and verify
  its content, input-schema, output-schema, and composite fingerprints. A
  schema change may require a target database version bump when its persisted
  representation changes.
- For a catalog change, cite the linguistic source, update the slot/type audit,
  bump the catalog version when compatibility changes, and record the complete
  catalog/projection signatures. Never promote independent Finnish/gold status
  without the required reviewer evidence.
- Update the canonical eval fixture only through a new fixture version and
  checksum. Historical fixtures remain immutable evidence.
- Run `make prompt-inventory` and inspect all nine active surfaces. There must
  be exactly seven structured PromptSpecs plus the Codex transport envelope and
  TTS instruction surface, with no unused active builder argument.
- Run `make prompt-eval-offline`, focused task/schema/runtime tests, full unit
  and integration suites, coverage, Ruff, formatting, and documentation
  consistency. Pending human cases may remain pending but must not be described
  as reviewed gold.
- Keep the Codex production model/effort boundary at `gpt-5.6-sol` / `xhigh`.
  The operator explicitly excluded lower-effort and effort-comparison runs from
  this rollout.
- Before any live run, obtain current operator approval under `LT16` and record
  exact nodeids, provider, model, effort, expected calls/tokens, repetitions,
  and stop conditions. Previously accepted run IDs do not authorize a rerun.
  The completed rollout used only the approved Codex SDK and Korp scopes;
  Google/Vertex, direct OpenAI, and TTS evidence are separate boundaries.
- For optional direct OpenAI/Google paths, require offline evidence that the
  adapter verifies PromptSpec policy/schema/canonical typed input before I/O,
  validates raw provider JSON strictly, rejects unsupported transport or blank
  model identity, and emits one logical online trace. Google new card work must
  remain an exact-schema one-card durable Batch; terminal typed output errors
  fail the owning attempt rather than re-polling immutable output. Resume must
  re-attest the reconstructed full request echo against the active PromptSpec;
  terminal provider state, missing/mismatched echo or output, and unusable
  immutable output terminalize the attempt, while transient lookup/poll/download
  preserves its recorded job without occupying the final logical result trace.
- Require independent trace audit evidence for provider/model/effort,
  PromptSpec/schema/SDK/runtime identity, one fresh thread per attempt,
  production archival, typed terminal outcome, no tools, no retry marker, and
  zero local batch rows.
- Update the [LLM/content contract](../contracts/llm-content.md),
  [prompt evaluation contract](../contracts/prompt-evaluation.md),
  [live testing contract](../contracts/live-testing.md), and affected
  storage/shared-supply/observability contracts,
  this checklist, and the active execution plan together.
- Record the exact release commit and image reference. Preserve the previous
  release commit and its own consolidated schema initializer as the rollback
  target; never reuse a database across those releases.

## 2. Current target identity and recorded evidence

The current target identity is:

- model/effort: `gpt-5.6-sol` / `xhigh`;
- `openai-codex==0.147.0` and bundled runtime `0.147.0`;
- per-user/service/shared/trace schemas: `6` / `10` / `11` / `2`;
- learning-unit generation/validation PromptSpecs: `4.1.0` / `4.1.0`;
- catalog: v3, signature
  `12adf47a2b61acad93720daea66c452bb814954e88c6c6d797838a9681d12815`;
- canonical eval fixture v5, SHA-256
  `498df28b12c56859863be23dab8916225072fa177daa1ee621dd23da219a83b0`.

The latest completed live run, `20260826_163841_27243`, passed all 8/8 nodeids in
`tests/live/codex_all_llm_nodeids.txt` with 36/36 audited fresh
production-archived Codex attempts, 493,640 total tokens (480,346 input and
13,294 output), 80,128 cached input tokens, 6,954 reasoning tokens, zero
token/API/JSON/parse retries, and zero batch jobs. The six content service and
shared-inventory databases use schema 10/11 and report
`PRAGMA integrity_check=ok`. This run attests the predecessor two-note
PromptSpecs `4.0.1` and shared schema 11. It predates the `4.1.0` learner-facing
initial-form label and dash-only speaker protocol, so it is historical cost and
provider evidence rather than live acceptance of the current prompt text. It
also does not attest Google/Vertex, direct OpenAI, TTS, pending human linguistic
review, or failure-only archive/shutdown branches.
Direct offline evidence for the failure branches is in
`tests/unit/test_db_shared_inventory.py`,
`tests/integration/test_db_shared_inventory_integration.py`,
`tests/unit/test_llm_codex_client.py`, and
`tests/unit/test_shutdown_behavior.py`. A new live run requires separate current
approval under `LT16`.

Re-run `make prompt-inventory` at the release commit and archive its JSON beside
the deploy record. A different release commit, fingerprint, dependency version,
model, effort, catalog signature, or schema version is a different release
candidate.

## 3. Cutover prerequisites

The commands below assume the checked-in role defaults:

- deployment root `/opt/yki-hack`;
- data bind mount `/opt/yki-hack/data` -> `/app/data`;
- systemd unit `podman-yki-hack.service`;
- container name `yki-hack`;
- `yki_hack_sync_data: false`.

If the inventory overrides any of those values, stop and rewrite every exact
path below before proceeding. Do not source `.env` and do not print the full
root-only runtime environment file. Inspect only database-path overrides:

```bash
set -euo pipefail
sudo awk -F= '
  $1 == "YKI_DB_DIR" ||
  $1 == "YKI_LOCAL_DB_DIR" ||
  $1 == "YKI_SERVICE_DB_PATH" ||
  $1 == "YKI_SHARED_INVENTORY_DB_PATH" ||
  $1 == "YKI_LLM_TRACE_DB_PATH" ||
  $1 == "YKI_LLM_TRACE_DIR" { print }
' /opt/yki-hack/runtime/environment
```

The commands below are valid only when the effective container paths resolve to
`/app/data/users`, `/app/data/service.sqlite`,
`/app/data/shared_pool.sqlite`, `/app/data/llm_trace.sqlite`, and
`/app/data/llm_traces`. Absent values use those defaults. A non-empty override
is safe here only if it resolves to the same canonical target; any different
override, even one still inside `/app/data`, requires stopping and rewriting
the complete host target map. `YKI_LOCAL_DB_DIR`, when set, overrides
`YKI_DB_DIR` and is subject to the same exact users-directory check.
Before the maintenance window, record:

- current release commit/image reference;
- target release commit/image reference;
- rollback release commit/image reference;
- the accepted prompt inventory, historical live run IDs, and any separately
  approved current-candidate live evidence;
- a journal/inventory snapshot needed for diagnosis.

In a **controller shell**, run offline checks and Ansible planning from the
checkout that will be deployed. Check mode must not perform the cutover:

```bash
set -euo pipefail
make check
make ansible-syntax
make ansible-check
```

## 4. Stop and resolve exact active targets

Use two explicitly named shells and do not move command blocks between them:

- the **controller shell** owns checkout validation and `make ansible-deploy`;
- one dedicated **managed-host SSH shell** owns sections 4–5 and every
  post-deploy verification block in section 6.

In the managed-host shell, run every block in order and keep it open across the
controller-side deployment. Strict shell mode deliberately aborts on a failed
command or an unset carried variable. Use task-specific variables; do not
substitute `$HOME`, `~`, `/`, or an unresolved path:

```bash
set -euo pipefail
YKI_CUTOVER_ROOT=/opt/yki-hack
YKI_CUTOVER_DATA=/opt/yki-hack/data
YKI_CUTOVER_UNIT=podman-yki-hack.service

YKI_CUTOVER_RESOLVED_ROOT=$(sudo readlink -f -- "$YKI_CUTOVER_ROOT")
YKI_CUTOVER_RESOLVED_DATA=$(sudo readlink -f -- "$YKI_CUTOVER_DATA")
test "$YKI_CUTOVER_RESOLVED_ROOT" = "/opt/yki-hack" || {
  echo "unexpected deployment root; aborting" >&2
  exit 2
}
test "$YKI_CUTOVER_RESOLVED_DATA" = "/opt/yki-hack/data" || {
  echo "unexpected data root; aborting" >&2
  exit 2
}
sudo test -d "$YKI_CUTOVER_DATA" || {
  echo "data root is missing; aborting" >&2
  exit 2
}

sudo systemctl stop "$YKI_CUTOVER_UNIT"
if sudo systemctl is-active --quiet "$YKI_CUTOVER_UNIT"; then
  echo "service is still active; aborting" >&2
  exit 2
fi
YKI_CUTOVER_RUNNING_CONTAINERS=$(sudo podman ps --format '{{.Names}}')
if grep -Fxq 'yki-hack' <<<"$YKI_CUTOVER_RUNNING_CONTAINERS"; then
  echo "container is still running; aborting" >&2
  exit 2
fi
if YKI_CUTOVER_HOST_PROCESSES=$(sudo pgrep -af '[p]ython.*(-m yki|tests/live)'); then
  printf 'conflicting host process; aborting:\n%s\n' \
    "$YKI_CUTOVER_HOST_PROCESSES" >&2
  exit 2
else
  YKI_CUTOVER_PGREP_STATUS=$?
  if ((YKI_CUTOVER_PGREP_STATUS != 1)); then
    echo "could not verify host process state; aborting" >&2
    exit 2
  fi
fi
```

Before discarding a service database that already has the current lifecycle
registry, require every recorded Codex thread to have durable archive evidence.
Otherwise the move would deliberately destroy the only cleanup retry handle:

```bash
set -euo pipefail
sudo python3 - "$YKI_CUTOVER_DATA/service.sqlite" <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

path = Path(sys.argv[1]).resolve()
if path != Path('/opt/yki-hack/data/service.sqlite'):
    raise SystemExit(f'unexpected service database path: {path}')
if not path.exists():
    print('service.sqlite: absent; no lifecycle registry to inspect')
    raise SystemExit(0)
with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True)) as db:
    has_registry = db.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'llm_provider_thread_attempts'"
    ).fetchone()
    if not has_registry:
        print('service.sqlite: no current lifecycle registry in this old schema')
        raise SystemExit(0)
    pending = db.execute(
        "SELECT COUNT(*) FROM llm_provider_thread_attempts "
        "WHERE archived_at IS NULL OR trim(cleanup_error) != ''"
    ).fetchone()[0]
if pending:
    raise SystemExit(
        f'service.sqlite: {pending} Codex thread attempt(s) '
        'lack archive evidence; resolve cleanup before cutover'
    )
print('service.sqlite: every recorded Codex thread is archived')
PY
```

Display the exact database targets before moving anything:

```bash
set -euo pipefail
sudo find "$YKI_CUTOVER_DATA/users" -maxdepth 1 -type f \
  \( -name '*.sqlite' -o -name '*.sqlite-wal' -o -name '*.sqlite-shm' \) \
  -print 2>/dev/null || true
for YKI_CUTOVER_NAME in \
  service.sqlite service.sqlite-wal service.sqlite-shm \
  shared_pool.sqlite shared_pool.sqlite-wal shared_pool.sqlite-shm \
  llm_trace.sqlite llm_trace.sqlite-wal llm_trace.sqlite-shm
do
  sudo test ! -e "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME" || \
    printf '%s\n' "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME"
done
sudo test ! -e "$YKI_CUTOVER_DATA/codex/auth.json" || \
  printf 'credential preserved: %s\n' "$YKI_CUTOVER_DATA/codex/auth.json"
```

The target set is only the complete `users` directory, the three named central
SQLite databases and companions, and the raw `llm_traces` directory. It must
not include `data/codex`, `/opt/yki-hack/data/codex/auth.json`, TTS cache,
source, runtime environment, or any parent directory.

When Codex credential management is enabled for this deployment, verify the
credential before moving any database target; a missing credential must abort
while the active epoch is still in place:

```bash
set -euo pipefail
sudo test -f "$YKI_CUTOVER_DATA/codex/auth.json" || {
  echo "Codex credential is missing; aborting before cutover" >&2
  exit 2
}
```

If Codex management is intentionally disabled, record that fact in the cutover
evidence and omit both this preflight and the repeated post-move credential
check in section 5.

## 5. Make the active paths fresh without broad deletion

Move the old epoch into a root-only forensic directory. Moving is preferable to
recursive deletion because it is recoverable during incident review; those
files are never restored into the new release or used for rollback.

```bash
set -euo pipefail
YKI_CUTOVER_STAMP=$(date -u +%Y%m%dT%H%M%SZ)
YKI_CUTOVER_BACKUP="$YKI_CUTOVER_ROOT/cutover-backups/$YKI_CUTOVER_STAMP"
case "$YKI_CUTOVER_BACKUP" in
  /opt/yki-hack/cutover-backups/*) ;;
  *) echo "unexpected backup target; aborting" >&2; exit 2 ;;
esac
sudo test ! -e "$YKI_CUTOVER_BACKUP" || {
  echo "forensic target already exists; aborting" >&2
  exit 2
}
sudo install -d -m 0700 "$YKI_CUTOVER_BACKUP"

if sudo test -d "$YKI_CUTOVER_DATA/users"; then
  sudo mv -- "$YKI_CUTOVER_DATA/users" "$YKI_CUTOVER_BACKUP/users"
fi
sudo install -d -m 0750 "$YKI_CUTOVER_DATA/users"

for YKI_CUTOVER_NAME in \
  service.sqlite service.sqlite-wal service.sqlite-shm \
  shared_pool.sqlite shared_pool.sqlite-wal shared_pool.sqlite-shm \
  llm_trace.sqlite llm_trace.sqlite-wal llm_trace.sqlite-shm
do
  if sudo test -e "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME"; then
    sudo mv -- "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME" "$YKI_CUTOVER_BACKUP/"
  fi
done
if sudo test -d "$YKI_CUTOVER_DATA/llm_traces"; then
  sudo mv -- "$YKI_CUTOVER_DATA/llm_traces" "$YKI_CUTOVER_BACKUP/llm_traces"
fi
sudo install -d -m 0750 "$YKI_CUTOVER_DATA/llm_traces"

sudo test -f "$YKI_CUTOVER_DATA/codex/auth.json" || {
  echo "Codex credential was not preserved; aborting" >&2
  exit 2
}
for YKI_CUTOVER_NAME in service.sqlite shared_pool.sqlite llm_trace.sqlite; do
  sudo test ! -e "$YKI_CUTOVER_DATA/$YKI_CUTOVER_NAME" || {
    echo "active database still exists: $YKI_CUTOVER_NAME" >&2
    exit 2
  }
done
```

Never remove the Codex directory as part of this cutover.

## 6. Deploy, bootstrap, and verify

In the **controller shell**, from the recorded deployment checkout:

```bash
set -euo pipefail
make ansible-deploy
```

The normal role must still have `yki_hack_sync_data: false`; otherwise stop
before deployment because controller data would repopulate the fresh epoch.
After the first successful startup, return to the still-open **managed-host SSH
shell**. Confirm that its cutover variables are present, then stop the service
again before inspecting the stores:

```bash
set -euo pipefail
: "${YKI_CUTOVER_DATA:?run this block in the existing managed-host cutover shell}"
: "${YKI_CUTOVER_UNIT:?run this block in the existing managed-host cutover shell}"
sudo systemctl stop "$YKI_CUTOVER_UNIT"
sudo journalctl -u "$YKI_CUTOVER_UNIT" -n 200 --no-pager
```

Still in the **managed-host SSH shell**, inspect the non-secret provider
identity from the root-only environment. An
absent line means the current release default listed in section 2; any explicit
line must match that identity:

```bash
set -euo pipefail
sudo awk -F= '
  $1 == "YKI_LLM_PROVIDER" ||
  $1 == "YKI_TEXT_MODEL" ||
  $1 == "YKI_CODEX_REASONING_EFFORT" { print }
' "$YKI_CUTOVER_ROOT/runtime/environment"
```

Verify exact eagerly bootstrapped schema versions and SQLite integrity without
modifying the files. `llm_trace.sqlite` is lazy: before the first traced
provider call it may be absent; if it already exists, it must already be v2 and
pass the same checks.

```bash
set -euo pipefail
sudo python3 - "$YKI_CUTOVER_DATA" <<'PY'
from pathlib import Path
from contextlib import closing
import sqlite3
import sys

data = Path(sys.argv[1]).resolve()
if data != Path('/opt/yki-hack/data'):
    raise SystemExit(f'unexpected data root: {data}')

required = {
    'service.sqlite': 10,
    'shared_pool.sqlite': 11,
}

def verify_database(name: str, version: int) -> None:
    path = data / name
    if not path.is_file():
        raise SystemExit(f'missing bootstrap database: {path}')
    uri = f'file:{path}?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        observed = db.execute('SELECT version FROM schema_version').fetchone()
        integrity = db.execute('PRAGMA integrity_check').fetchone()
        foreign_keys = db.execute('PRAGMA foreign_key_check').fetchall()
    if observed != (version,):
        raise SystemExit(f'{name}: version {observed!r}, expected {(version,)!r}')
    if integrity != ('ok',) or foreign_keys:
        raise SystemExit(f'{name}: integrity={integrity!r} foreign_keys={foreign_keys!r}')
    print(f'{name}: schema={version} integrity=ok')

for name, version in required.items():
    verify_database(name, version)

trace = data / 'llm_trace.sqlite'
if trace.is_file():
    verify_database(trace.name, 2)
else:
    print('llm_trace.sqlite: absent before first trace (lazy bootstrap)')

users = data / 'users'
if not users.is_dir():
    raise SystemExit(f'missing users directory: {users}')
if any(users.iterdir()):
    raise SystemExit('fresh per-user directory is not empty before accepting traffic')
PY
```

The first legitimate user database must bootstrap directly at v6; startup
never creates a synthetic production user for verification. Finally start and
inspect the service:

```bash
set -euo pipefail
sudo systemctl start "$YKI_CUTOVER_UNIT"
sudo systemctl is-active --quiet "$YKI_CUTOVER_UNIT"
sudo journalctl -u "$YKI_CUTOVER_UNIT" -n 200 --no-pager
```

Open initial traffic only after the effective provider identity is Codex,
model/effort are `gpt-5.6-sol` / `xhigh`, both eager central schema checks pass,
the trace DB is absent-or-v2, the user directory was empty, and no
wipe-required/provider/tool error appears.

After the first legitimate traced provider call, stop the service once more and
require the lazy trace DB to exist at v2 before closing the cutover evidence:

```bash
set -euo pipefail
sudo systemctl stop "$YKI_CUTOVER_UNIT"
sudo python3 - "$YKI_CUTOVER_DATA/llm_trace.sqlite" <<'PY'
from pathlib import Path
from contextlib import closing
import sqlite3
import sys

path = Path(sys.argv[1]).resolve()
if path != Path('/opt/yki-hack/data/llm_trace.sqlite') or not path.is_file():
    raise SystemExit(f'missing expected trace database: {path}')
with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True)) as db:
    observed = db.execute('SELECT version FROM schema_version').fetchone()
    integrity = db.execute('PRAGMA integrity_check').fetchone()
    foreign_keys = db.execute('PRAGMA foreign_key_check').fetchall()
if observed != (2,) or integrity != ('ok',) or foreign_keys:
    raise SystemExit(
        f'llm_trace.sqlite: version={observed!r} integrity={integrity!r} '
        f'foreign_keys={foreign_keys!r}'
    )
print('llm_trace.sqlite: schema=2 integrity=ok')
PY
sudo systemctl start "$YKI_CUTOVER_UNIT"
sudo systemctl is-active --quiet "$YKI_CUTOVER_UNIT"
```

## 7. Rollback

Rollback is another maintenance-window fresh cutover:

1. stop and verify the service/container as in section 4;
2. move the current epoch's exact database targets into a new forensic
   directory as in section 5;
3. deploy the recorded previous release commit/image;
4. let that release create its own consolidated schemas from empty paths;
5. verify its documented versions/integrity, then start it.

Do not restore either forensic database set, do not downgrade a schema in
place, and do not reuse provider-attempt rows across releases. Preserve the
Codex credential/runtime home; the adapter always starts a fresh thread and
never discovers or resumes residual thread files.

## 8. Evidence to retain

Retain the release/rollback refs, prompt inventory JSON, catalog and fixture
hashes, offline test summaries, accepted live run IDs and trace audits, any
separately approved current-candidate live evidence, resolved path listing,
forensic-directory path, eager and post-first-trace schema/integrity output,
Ansible output, and first-start journal. Never copy raw credentials or
unredacted learner/provider payloads into the deploy record.
