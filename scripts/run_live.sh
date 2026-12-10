#!/usr/bin/env bash

# Run any explicitly selected live-test subset and audit any resulting LLM traces.
set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
provider="${LIVE_PROVIDER:-}"
nodeid_text="${LIVE_NODEIDS:-}"
nodeids_file_input="${LIVE_NODEIDS_FILE:-}"
workers="${LIVE_WORKERS:-1}"
require_llm_traces="${LIVE_REQUIRE_LLM_TRACES:-0}"
expected_model="${LIVE_EXPECTED_MODEL:-}"
expected_transport="${LIVE_EXPECTED_TRANSPORT:-}"
expected_reasoning_effort="${LIVE_EXPECTED_REASONING_EFFORT:-}"
extra_args_text="${LIVE_PYTEST_ARGS:-}"

cd "$PROJECT_ROOT" || exit 2
test -x "$PYTHON_BIN" || {
    echo "Missing .venv; run 'make bootstrap' first."
    exit 2
}
test -n "$provider" || {
    echo "LIVE_PROVIDER is required."
    exit 2
}
if test -n "$nodeids_file_input" && ! test -f "$nodeids_file_input"; then
    echo "LIVE_NODEIDS_FILE does not exist: $nodeids_file_input"
    exit 2
fi
if test -n "$nodeid_text" && test -n "$nodeids_file_input"; then
    echo "Set only one of LIVE_NODEIDS or LIVE_NODEIDS_FILE."
    exit 2
fi
if test -z "$nodeid_text" && test -z "$nodeids_file_input"; then
    echo "LIVE_NODEIDS or LIVE_NODEIDS_FILE is required."
    exit 2
fi
case "$workers" in
    0|auto|[1-9]|[1-9][0-9]*) ;;
    *) echo "LIVE_WORKERS must be 0, auto, or a positive integer."; exit 2 ;;
esac
case "$require_llm_traces" in
    0|1) ;;
    *) echo "LIVE_REQUIRE_LLM_TRACES must be 0 or 1."; exit 2 ;;
esac

if pgrep -af '[p]ython -m pytest' | grep -F 'tests/live' | grep -v '/bin/bash' | grep -q .; then
    echo "ABORT: a live-test controller is already running"
    pgrep -af '[p]ython -m pytest' | grep -F 'tests/live' | grep -v '/bin/bash'
    exit 3
fi

if test -n "$nodeids_file_input"; then
    mapfile -t nodeids < <(sed -e 's/[[:space:]]*#.*$//' -e '/^[[:space:]]*$/d' "$nodeids_file_input")
else
    read -r -a nodeids <<< "$nodeid_text"
fi
test "${#nodeids[@]}" -gt 0 || {
    echo "No live test paths or nodeids were selected."
    exit 2
}
read -r -a extra_args <<< "$extra_args_text"
worker_args=()
if test "$workers" != "0"; then
    worker_args=(-n "$workers" --dist=load)
fi

mkdir -p temp
timestamp="$(date +%Y%m%d_%H%M%S)"
random_suffix="${RANDOM}"
run_id="${timestamp}_${random_suffix}"
safe_provider="$(printf '%s' "$provider" | tr -c '[:alnum:]_-' '_')"
logfile="temp/live_${safe_provider}_${run_id}.log"
basetemp="$PROJECT_ROOT/temp/live_${safe_provider}_${run_id}_pytest"
auditfile="temp/live_${safe_provider}_${run_id}_trace_audit.json"
selected_nodeids_file="temp/live_${safe_provider}_${run_id}_nodeids.txt"
cache_dir="$PROJECT_ROOT/.pytest_cache/yki_live/$run_id"
touch "$logfile"
printf '%s\n' "${nodeids[@]}" > "$selected_nodeids_file"

YKI_LLM_PROVIDER="$provider" \
LIVE_ARTIFACT_RUN_ID="$run_id" \
LIVE_REQUIRE_LLM_TRACES="$require_llm_traces" \
PYTHONASYNCIODEBUG=1 \
PYTHONFAULTHANDLER=1 \
"$PYTHON_BIN" -m pytest "${nodeids[@]}" \
    "${worker_args[@]}" \
    --basetemp="$basetemp" \
    -vv -s -rA --tb=long --showlocals --durations=0 \
    --log-cli-level=DEBUG \
    -o faulthandler_timeout=41400 \
    "${extra_args[@]}" \
    >> "$logfile" 2>&1 &
pytest_pid=$!
echo "RUN_ID=$run_id PID=$pytest_pid LOG=$logfile BASETEMP=$basetemp CACHE=$cache_dir AUDIT=$auditfile NODEIDS=$selected_nodeids_file PROVIDER=$provider WORKERS=$workers" \
    | tee temp/live_latest.info

wait "$pytest_pid"
pytest_status=$?
echo "PYTEST_EXIT=$pytest_status" | tee -a "$logfile"

audit_args=(
    --basetemp "$basetemp"
    --expected-provider "$provider"
    --output "$auditfile"
)
if test -n "$expected_model"; then
    audit_args+=(--expected-model "$expected_model")
fi
if test -n "$expected_transport"; then
    audit_args+=(--expected-transport "$expected_transport")
fi
if test -n "$expected_reasoning_effort"; then
    audit_args+=(--expected-reasoning-effort "$expected_reasoning_effort")
fi
if test "$require_llm_traces" = "1"; then
    audit_args+=(--require-traces)
fi
"$PYTHON_BIN" scripts/audit_live_traces.py "${audit_args[@]}" >> "$logfile" 2>&1
audit_status=$?
echo "TRACE_AUDIT_EXIT=$audit_status" | tee -a "$logfile"

if test "$pytest_status" -ne 0; then
    exit "$pytest_status"
fi
exit "$audit_status"
