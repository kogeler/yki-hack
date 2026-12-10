#!/usr/bin/env python3
"""Inspect and debug Vertex AI Gemini batch jobs used by YKI.

Examples:

    # List recent jobs
    .venv/bin/python scripts/vertex_batch_jobs.py list --limit 10

    # Show only failed jobs from the last 24 hours
    .venv/bin/python scripts/vertex_batch_jobs.py list --state JOB_STATE_FAILED --since-minutes 1440

    # Watch one job by short numeric id until it reaches a terminal state
    .venv/bin/python scripts/vertex_batch_jobs.py watch --job 1111111111111111111 --interval 15

    # Watch recent jobs once (useful for quick polling in agent loops)
    .venv/bin/python scripts/vertex_batch_jobs.py watch --since-minutes 120 --iterations 1

    # Show full metadata for a job and check whether GCS artifacts still exist
    .venv/bin/python scripts/vertex_batch_jobs.py show --job 1111111111111111111 --check-gcs

    # Request cancellation for one batch job
    .venv/bin/python scripts/vertex_batch_jobs.py cancel --job 1111111111111111111

    # Request cancellation for all active recent jobs
    .venv/bin/python scripts/vertex_batch_jobs.py cancel-active --since-minutes 1440

    # Read request JSONL for a job
    .venv/bin/python scripts/vertex_batch_jobs.py dump-request --job 2222222222222222222

    # Read response JSONL for a job
    .venv/bin/python scripts/vertex_batch_jobs.py dump-response --job 3333333333333333333

    # Read both request and response for one job
    .venv/bin/python scripts/vertex_batch_jobs.py dump-batch --job 3333333333333333333 --allow-missing
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for site_packages in sorted((PROJECT_ROOT / ".venv" / "lib").glob("python*/site-packages")):
    candidate = str(site_packages)
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_KEY_PATH = Path(
    os.getenv("YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH", "google-service-account.json")
)
DEFAULT_KEY_PATH = (
    DEFAULT_KEY_PATH if DEFAULT_KEY_PATH.is_absolute() else PROJECT_ROOT / DEFAULT_KEY_PATH
)
DEFAULT_LOCATION = os.getenv("YKI_GOOGLE_VERTEX_LOCATION", "global")
DEFAULT_PAGE_SIZE = 50
DEFAULT_SEARCH_LIMIT = 200
DEFAULT_MAX_CHARS = 12000
TERMINAL_STATES = frozenset(
    {
        "JOB_STATE_SUCCEEDED",
        "JOB_STATE_FAILED",
        "JOB_STATE_CANCELLED",
        "JOB_STATE_EXPIRED",
        "JOB_STATE_PARTIALLY_SUCCEEDED",
    }
)


def _add_common_connection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--key-path",
        type=Path,
        default=DEFAULT_KEY_PATH,
        help=f"Path to service-account JSON key. Default: {DEFAULT_KEY_PATH}",
    )
    parser.add_argument(
        "--project",
        default="",
        help="Optional explicit GCP project id override.",
    )
    parser.add_argument(
        "--location",
        default=DEFAULT_LOCATION,
        help=f"Vertex location. Default: {DEFAULT_LOCATION}.",
    )


def _add_recent_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum number of jobs to print after local filtering. Default: 20.",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        help="API page size for batches.list(). Default: 50.",
    )
    parser.add_argument(
        "--search-limit",
        type=int,
        default=DEFAULT_SEARCH_LIMIT,
        help="Maximum number of recent jobs to scan locally. Default: 200.",
    )
    parser.add_argument(
        "--since-minutes",
        type=float,
        default=0.0,
        help="Only include jobs created in the last N minutes. Default: disabled.",
    )
    parser.add_argument(
        "--state",
        action="append",
        default=[],
        help=(
            "State filter. Repeatable, e.g. --state JOB_STATE_FAILED "
            "--state JOB_STATE_PARTIALLY_SUCCEEDED"
        ),
    )
    parser.add_argument(
        "--contains",
        default="",
        help="Optional case-insensitive substring filter over name/display_name/model/src/dest.",
    )
    parser.add_argument(
        "--format",
        choices=("table", "json"),
        default="table",
        help="Output format. Default: table.",
    )


def _add_resolution_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        help="API page size for batches.list() during job resolution. Default: 50.",
    )
    parser.add_argument(
        "--search-limit",
        type=int,
        default=DEFAULT_SEARCH_LIMIT,
        help="Maximum number of recent jobs to scan while resolving a short ref. Default: 200.",
    )


def _add_cancel_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        help="API page size for batches.list(). Default: 50.",
    )
    parser.add_argument(
        "--search-limit",
        type=int,
        default=DEFAULT_SEARCH_LIMIT,
        help="Maximum number of recent jobs to scan locally. Default: 200.",
    )
    parser.add_argument(
        "--since-minutes",
        type=float,
        default=0.0,
        help="Only consider jobs created in the last N minutes. Default: disabled.",
    )
    parser.add_argument(
        "--contains",
        default="",
        help="Optional case-insensitive substring filter over name/display_name/model/src/dest.",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect and debug Vertex AI Gemini batch jobs.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List recent batch jobs.")
    _add_common_connection_args(list_parser)
    _add_recent_filter_args(list_parser)
    list_parser.add_argument(
        "--verbose",
        action="store_true",
        help="Include error/src/dest details in table output.",
    )

    watch_parser = subparsers.add_parser("watch", help="Poll batch jobs until stopped.")
    _add_common_connection_args(watch_parser)
    _add_recent_filter_args(watch_parser)
    watch_parser.add_argument(
        "--job",
        default="",
        help="Optional job ref: full resource name, short numeric id, or display_name substring.",
    )
    watch_parser.add_argument(
        "--interval",
        type=float,
        default=15.0,
        help="Polling interval in seconds. Default: 15.",
    )
    watch_parser.add_argument(
        "--iterations",
        type=int,
        default=0,
        help="Maximum polling iterations. 0 means unlimited. Default: 0.",
    )
    watch_parser.add_argument(
        "--stop-on-terminal",
        action="store_true",
        help="Stop when the watched job, or all shown jobs, are terminal.",
    )
    watch_parser.add_argument(
        "--verbose",
        action="store_true",
        help="Include error/src/dest details in table output.",
    )

    show_parser = subparsers.add_parser("show", help="Show full metadata for one job.")
    _add_common_connection_args(show_parser)
    show_parser.add_argument(
        "--job",
        required=True,
        help="Job ref: full resource name, short numeric id, or display_name substring.",
    )
    _add_resolution_args(show_parser)
    show_parser.add_argument(
        "--check-gcs",
        action="store_true",
        help="Check whether request/output GCS artifacts still exist.",
    )
    show_parser.add_argument(
        "--format",
        choices=("json", "pretty"),
        default="pretty",
        help="Output format. Default: pretty.",
    )

    cancel_parser = subparsers.add_parser("cancel", help="Request cancellation for one job.")
    _add_common_connection_args(cancel_parser)
    cancel_parser.add_argument(
        "--job",
        required=True,
        help="Job ref: full resource name, short numeric id, or display_name substring.",
    )
    _add_resolution_args(cancel_parser)

    cancel_active_parser = subparsers.add_parser(
        "cancel-active",
        help="Request cancellation for all currently active jobs matching the filters.",
    )
    _add_common_connection_args(cancel_active_parser)
    _add_cancel_filter_args(cancel_active_parser)

    for command_name, help_text in (
        ("dump-request", "Print request JSONL for one job."),
        ("dump-response", "Print response JSONL for one job."),
        ("dump-batch", "Print metadata, request JSONL, and response JSONL for one job."),
    ):
        subparser = subparsers.add_parser(command_name, help=help_text)
        _add_common_connection_args(subparser)
        subparser.add_argument(
            "--job",
            required=True,
            help="Job ref: full resource name, short numeric id, or display_name substring.",
        )
        _add_resolution_args(subparser)
        subparser.add_argument(
            "--max-chars",
            type=int,
            default=DEFAULT_MAX_CHARS,
            help="Maximum characters to print from JSONL content. Default: 12000.",
        )
        subparser.add_argument(
            "--raw",
            action="store_true",
            help="Print raw JSONL instead of pretty-printing each line as JSON.",
        )
        subparser.add_argument(
            "--allow-missing",
            action="store_true",
            help="Do not fail if GCS artifacts were already cleaned up.",
        )

    return parser


def _load_credentials(
    *,
    key_path: Path,
    explicit_project: str,
) -> tuple[Any, str]:
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(
        str(key_path),
        scopes=[SCOPE],
    )
    payload = json.loads(key_path.read_text())
    project_id = explicit_project.strip() or str(payload.get("project_id", "")).strip()
    if not project_id:
        raise RuntimeError(f"project_id is missing in {key_path}")
    return creds, project_id


def _make_clients(args: argparse.Namespace) -> tuple[Any, Any, str]:
    from google import genai
    from google.cloud import storage

    key_path = args.key_path
    if not key_path.is_file():
        raise RuntimeError(f"Service-account key not found: {key_path}")
    creds, project_id = _load_credentials(
        key_path=key_path,
        explicit_project=args.project,
    )
    location = str(args.location).strip() or DEFAULT_LOCATION
    genai_client = genai.Client(
        vertexai=True,
        project=project_id,
        location=location,
        credentials=creds,
    )
    storage_client = storage.Client(project=project_id, credentials=creds)
    return genai_client, storage_client, project_id


def _state_value(state: Any) -> str:
    if state is None:
        return ""
    return getattr(state, "value", str(state))


def _dt_to_str(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _truncate(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    if max_len <= 3:
        return value[:max_len]
    return f"{value[: max_len - 3]}..."


def _normalize_text(value: str) -> str:
    return value.strip().lower()


def _extract_src_uris(job: Any) -> list[str]:
    src = getattr(job, "src", None)
    uris = getattr(src, "gcs_uri", None)
    if isinstance(uris, list):
        return [str(item) for item in uris if str(item).strip()]
    if isinstance(uris, str) and uris.strip():
        return [uris]
    return []


def _extract_dest_uri(job: Any) -> str:
    dest = getattr(job, "dest", None)
    uri = getattr(dest, "gcs_uri", None)
    if isinstance(uri, str):
        return uri.strip()
    return ""


def _job_short_id(job: Any) -> str:
    name = str(getattr(job, "name", "")).strip()
    if not name:
        return ""
    return name.rsplit("/", 1)[-1]


def _job_to_dict(job: Any) -> dict[str, Any]:
    error = getattr(job, "error", None)
    return {
        "name": getattr(job, "name", None),
        "short_id": _job_short_id(job),
        "display_name": getattr(job, "display_name", None),
        "state": _state_value(getattr(job, "state", None)),
        "model": getattr(job, "model", None),
        "create_time": _dt_to_str(getattr(job, "create_time", None)),
        "update_time": _dt_to_str(getattr(job, "update_time", None)),
        "src_gcs_uri": _extract_src_uris(job),
        "dest_gcs_uri": _extract_dest_uri(job),
        "error": None if error is None else str(error),
        "completion_stats": None
        if getattr(job, "completion_stats", None) is None
        else str(getattr(job, "completion_stats", None)),
    }


def _fetch_recent_jobs(
    *,
    client: Any,
    page_size: int,
    search_limit: int,
) -> list[Any]:
    from google.genai import types as genai_types

    jobs: list[Any] = []
    pager = client.batches.list(config=genai_types.ListBatchJobsConfig(page_size=page_size))
    for job in pager:
        jobs.append(job)
        if len(jobs) >= search_limit:
            break
    return jobs


def _job_matches_filters(
    job: Any,
    *,
    states: set[str],
    contains: str,
    created_after: datetime | None,
) -> bool:
    state = _state_value(getattr(job, "state", None))
    if states and state not in states:
        return False

    created = getattr(job, "create_time", None)
    if created_after is not None and created is not None and created < created_after:
        return False

    if contains:
        blob = " ".join(
            [
                str(getattr(job, "name", "")),
                str(getattr(job, "display_name", "")),
                str(getattr(job, "model", "")),
                " ".join(_extract_src_uris(job)),
                _extract_dest_uri(job),
                str(getattr(job, "error", "")),
            ]
        ).lower()
        if contains not in blob:
            return False

    return True


def _resolve_job(
    *,
    client: Any,
    job_ref: str,
    page_size: int,
    search_limit: int,
) -> Any:
    ref = job_ref.strip()
    if not ref:
        raise RuntimeError("Job ref is empty")
    if ref.startswith("projects/"):
        return client.batches.get(name=ref)

    jobs = _fetch_recent_jobs(client=client, page_size=page_size, search_limit=search_limit)
    normalized = _normalize_text(ref)
    matches: list[Any] = []
    for job in jobs:
        name = str(getattr(job, "name", "")).strip()
        display_name = str(getattr(job, "display_name", "")).strip()
        short_id = _job_short_id(job)
        if short_id == ref:
            matches.append(job)
            continue
        if name.endswith(f"/{ref}"):
            matches.append(job)
            continue
        if normalized and normalized in _normalize_text(display_name):
            matches.append(job)
            continue
        if normalized and normalized in _normalize_text(name):
            matches.append(job)

    if not matches:
        raise RuntimeError(f"No batch job matches '{ref}' in the most recent {search_limit} jobs")
    if len(matches) > 1:
        rendered = "\n".join(
            f"- {getattr(job, 'name', '')}  state={_state_value(getattr(job, 'state', None))}  "
            f"display_name={getattr(job, 'display_name', '')}"
            for job in matches[:10]
        )
        raise RuntimeError(f"Job ref '{ref}' is ambiguous. Matching jobs:\n{rendered}")
    return matches[0]


def _parse_gcs_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("gs://"):
        raise RuntimeError(f"Invalid GCS URI: {uri}")
    without_prefix = uri[5:]
    slash_pos = without_prefix.find("/")
    if slash_pos < 0:
        return without_prefix, ""
    return without_prefix[:slash_pos], without_prefix[slash_pos + 1 :]


def _collect_output_blobs(
    *,
    storage_client: Any,
    output_gcs_uri: str,
) -> list[Any]:
    if not output_gcs_uri:
        return []
    bucket_name, prefix = _parse_gcs_uri(output_gcs_uri)
    bucket = storage_client.bucket(bucket_name)
    return list(bucket.list_blobs(prefix=prefix))


def _read_blob_text(
    *,
    storage_client: Any,
    gcs_uri: str,
) -> str | None:
    bucket_name, blob_name = _parse_gcs_uri(gcs_uri)
    bucket = storage_client.bucket(bucket_name)
    blob = bucket.blob(blob_name)
    if not blob.exists():
        return None
    return blob.download_as_text(encoding="utf-8")


def _read_output_jsonl(
    *,
    storage_client: Any,
    output_gcs_uri: str,
) -> tuple[str | None, list[str]]:
    blobs = _collect_output_blobs(storage_client=storage_client, output_gcs_uri=output_gcs_uri)
    blob_paths = [blob.name for blob in blobs]
    jsonl_blobs = [blob for blob in blobs if blob.name.endswith(".jsonl")]
    if not jsonl_blobs:
        return None, blob_paths
    parts = [blob.download_as_text(encoding="utf-8") for blob in jsonl_blobs]
    return "\n".join(parts), blob_paths


def _format_jsonl_content(*, text: str, raw: bool, max_chars: int) -> str:
    if raw:
        return _truncate(text, max_chars)

    pieces: list[str] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            pieces.append(f"--- line {index} (raw) ---\n{line}")
            continue
        rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        pieces.append(f"--- line {index} ---\n{rendered}")
    return _truncate("\n\n".join(pieces), max_chars)


def _created_after_from_args(args: argparse.Namespace) -> datetime | None:
    minutes = float(getattr(args, "since_minutes", 0.0) or 0.0)
    if minutes <= 0:
        return None
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def _find_cancellable_jobs(
    *,
    client: Any,
    page_size: int,
    search_limit: int,
    contains: str,
    created_after: datetime | None,
) -> list[Any]:
    jobs = _fetch_recent_jobs(
        client=client,
        page_size=page_size,
        search_limit=search_limit,
    )
    return [
        job
        for job in jobs
        if _state_value(getattr(job, "state", None)) not in TERMINAL_STATES
        and _job_matches_filters(
            job,
            states=set(),
            contains=contains,
            created_after=created_after,
        )
    ]


def _print_jobs_table(jobs: list[Any], *, verbose: bool) -> None:
    if not jobs:
        print("(no matching jobs)")
        return

    header = f"{'SHORT_ID':<19}  {'STATE':<28}  {'CREATED_UTC':<25}  {'MODEL':<32}  DISPLAY_NAME"
    print(header)
    print("-" * len(header))
    for job in jobs:
        short_id = _job_short_id(job)
        state = _state_value(getattr(job, "state", None))
        created = _dt_to_str(getattr(job, "create_time", None))
        model = str(getattr(job, "model", "")).replace("publishers/google/models/", "")
        display_name = str(getattr(job, "display_name", "")).strip()
        print(
            f"{_truncate(short_id, 19):<19}  "
            f"{_truncate(state, 28):<28}  "
            f"{_truncate(created, 25):<25}  "
            f"{_truncate(model, 32):<32}  "
            f"{display_name}"
        )
        if not verbose:
            continue
        src_uris = _extract_src_uris(job)
        dest_uri = _extract_dest_uri(job)
        error = getattr(job, "error", None)
        if src_uris:
            print(f"  src : {' , '.join(src_uris)}")
        if dest_uri:
            print(f"  dest: {dest_uri}")
        if error is not None:
            print(f"  error: {error}")


def _print_job_pretty(payload: dict[str, Any]) -> None:
    ordered_keys = (
        "project",
        "location",
        "name",
        "short_id",
        "display_name",
        "state",
        "model",
        "create_time",
        "update_time",
        "src_gcs_uri",
        "dest_gcs_uri",
        "error",
        "completion_stats",
        "request_artifacts",
        "response_artifacts",
    )
    for key in ordered_keys:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, indent=2)
            print(f"{key}:")
            print(rendered)
            continue
        print(f"{key}: {value}")


def _print_cancel_result(
    *,
    job: Any,
    before_state: str,
    after_state: str,
) -> None:
    print(
        f"cancel requested short_id={_job_short_id(job)} "
        f"state_before={before_state or '<unknown>'} "
        f"state_after={after_state or '<unknown>'} "
        f"name={getattr(job, 'name', '')} "
        f"display_name={getattr(job, 'display_name', '')}"
    )


def _cmd_list(args: argparse.Namespace) -> int:
    client, _storage_client, project_id = _make_clients(args)
    jobs = _fetch_recent_jobs(
        client=client,
        page_size=args.page_size,
        search_limit=args.search_limit,
    )
    states = {state.strip() for state in args.state if state.strip()}
    contains = _normalize_text(args.contains)
    created_after = _created_after_from_args(args)
    filtered = [
        job
        for job in jobs
        if _job_matches_filters(
            job,
            states=states,
            contains=contains,
            created_after=created_after,
        )
    ][: args.limit]

    if args.format == "json":
        payload = {
            "project": project_id,
            "location": args.location,
            "count": len(filtered),
            "jobs": [_job_to_dict(job) for job in filtered],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"Project: {project_id}")
    print(f"Location: {args.location}")
    _print_jobs_table(filtered, verbose=args.verbose)
    return 0


def _watch_print_snapshot(
    *,
    jobs: list[Any],
    as_json: bool,
    verbose: bool,
) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    print(f"[{timestamp}] snapshot count={len(jobs)}")
    if as_json:
        print(json.dumps([_job_to_dict(job) for job in jobs], ensure_ascii=False, indent=2))
        return
    _print_jobs_table(jobs, verbose=verbose)


def _cmd_watch(args: argparse.Namespace) -> int:
    client, _storage_client, project_id = _make_clients(args)
    states = {state.strip() for state in args.state if state.strip()}
    contains = _normalize_text(args.contains)
    created_after = _created_after_from_args(args)
    last_signature: str | None = None
    iteration = 0

    print(f"Project: {project_id}")
    print(f"Location: {args.location}")

    while True:
        if args.job:
            jobs = [
                _resolve_job(
                    client=client,
                    job_ref=args.job,
                    page_size=args.page_size,
                    search_limit=args.search_limit,
                )
            ]
        else:
            jobs = _fetch_recent_jobs(
                client=client,
                page_size=args.page_size,
                search_limit=args.search_limit,
            )
            jobs = [
                job
                for job in jobs
                if _job_matches_filters(
                    job,
                    states=states,
                    contains=contains,
                    created_after=created_after,
                )
            ][: args.limit]

        signature = json.dumps(
            [_job_to_dict(job) for job in jobs], ensure_ascii=False, sort_keys=True
        )
        if signature != last_signature:
            _watch_print_snapshot(
                jobs=jobs,
                as_json=args.format == "json",
                verbose=args.verbose,
            )
            last_signature = signature

        iteration += 1
        if args.iterations and iteration >= args.iterations:
            return 0
        if (
            args.stop_on_terminal
            and jobs
            and all(_state_value(getattr(job, "state", None)) in TERMINAL_STATES for job in jobs)
        ):
            return 0
        time.sleep(max(0.1, float(args.interval)))


def _cmd_show(args: argparse.Namespace) -> int:
    client, storage_client, project_id = _make_clients(args)
    job = _resolve_job(
        client=client,
        job_ref=args.job,
        page_size=args.page_size,
        search_limit=args.search_limit,
    )
    payload = _job_to_dict(job)
    payload["project"] = project_id
    payload["location"] = args.location

    if args.check_gcs:
        src_uris = _extract_src_uris(job)
        payload["request_artifacts"] = []
        for uri in src_uris:
            bucket_name, blob_name = _parse_gcs_uri(uri)
            bucket = storage_client.bucket(bucket_name)
            exists = bucket.blob(blob_name).exists()
            payload["request_artifacts"].append({"gcs_uri": uri, "exists": exists})
        dest_uri = _extract_dest_uri(job)
        output_blobs = _collect_output_blobs(
            storage_client=storage_client, output_gcs_uri=dest_uri
        )
        payload["response_artifacts"] = {
            "gcs_uri": dest_uri,
            "blob_count": len(output_blobs),
            "blob_paths": [blob.name for blob in output_blobs],
        }

    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    _print_job_pretty(payload)
    return 0


def _cmd_cancel(args: argparse.Namespace) -> int:
    client, _storage_client, project_id = _make_clients(args)
    job = _resolve_job(
        client=client,
        job_ref=args.job,
        page_size=args.page_size,
        search_limit=args.search_limit,
    )
    before_state = _state_value(getattr(job, "state", None))

    print(f"Project: {project_id}")
    print(f"Location: {args.location}")
    if before_state in TERMINAL_STATES:
        print(
            f"Job is already terminal short_id={_job_short_id(job)} "
            f"state={before_state} name={getattr(job, 'name', '')}"
        )
        return 0

    client.batches.cancel(name=getattr(job, "name"))
    refreshed = client.batches.get(name=getattr(job, "name"))
    after_state = _state_value(getattr(refreshed, "state", None))
    _print_cancel_result(job=refreshed, before_state=before_state, after_state=after_state)
    return 0


def _cmd_cancel_active(args: argparse.Namespace) -> int:
    client, _storage_client, project_id = _make_clients(args)
    contains = _normalize_text(args.contains)
    created_after = _created_after_from_args(args)
    jobs = _find_cancellable_jobs(
        client=client,
        page_size=args.page_size,
        search_limit=args.search_limit,
        contains=contains,
        created_after=created_after,
    )

    print(f"Project: {project_id}")
    print(f"Location: {args.location}")
    if not jobs:
        print("(no active jobs matched)")
        return 0

    for job in jobs:
        before_state = _state_value(getattr(job, "state", None))
        client.batches.cancel(name=getattr(job, "name"))
        refreshed = client.batches.get(name=getattr(job, "name"))
        after_state = _state_value(getattr(refreshed, "state", None))
        _print_cancel_result(job=refreshed, before_state=before_state, after_state=after_state)

    print(f"cancelled_jobs={len(jobs)}")
    return 0


def _print_missing_artifact(
    *,
    label: str,
    location: str,
    allow_missing: bool,
) -> int:
    message = (
        f"{label} artifact is not available: {location}. "
        "It may have been cleaned up after successful processing."
    )
    if allow_missing:
        print(message)
        return 0
    print(message, file=sys.stderr)
    return 2


def _cmd_dump_request(args: argparse.Namespace) -> int:
    client, storage_client, _project_id = _make_clients(args)
    job = _resolve_job(
        client=client,
        job_ref=args.job,
        page_size=args.page_size,
        search_limit=args.search_limit,
    )
    src_uris = _extract_src_uris(job)
    if not src_uris:
        return _print_missing_artifact(
            label="Request",
            location=f"job={getattr(job, 'name', '')}",
            allow_missing=args.allow_missing,
        )
    request_uri = src_uris[0]
    text = _read_blob_text(storage_client=storage_client, gcs_uri=request_uri)
    if text is None:
        return _print_missing_artifact(
            label="Request",
            location=request_uri,
            allow_missing=args.allow_missing,
        )
    print(f"# request_uri: {request_uri}")
    print(_format_jsonl_content(text=text, raw=args.raw, max_chars=args.max_chars))
    return 0


def _cmd_dump_response(args: argparse.Namespace) -> int:
    client, storage_client, _project_id = _make_clients(args)
    job = _resolve_job(
        client=client,
        job_ref=args.job,
        page_size=args.page_size,
        search_limit=args.search_limit,
    )
    dest_uri = _extract_dest_uri(job)
    if not dest_uri:
        return _print_missing_artifact(
            label="Response",
            location=f"job={getattr(job, 'name', '')}",
            allow_missing=args.allow_missing,
        )
    text, blob_paths = _read_output_jsonl(storage_client=storage_client, output_gcs_uri=dest_uri)
    if text is None:
        suffix = f"{dest_uri} (blob_paths={blob_paths})" if blob_paths else dest_uri
        return _print_missing_artifact(
            label="Response",
            location=suffix,
            allow_missing=args.allow_missing,
        )
    print(f"# response_uri: {dest_uri}")
    if blob_paths:
        print("# response_blobs:")
        for path in blob_paths:
            print(f"#   - {path}")
    print(_format_jsonl_content(text=text, raw=args.raw, max_chars=args.max_chars))
    return 0


def _cmd_dump_batch(args: argparse.Namespace) -> int:
    client, storage_client, project_id = _make_clients(args)
    job = _resolve_job(
        client=client,
        job_ref=args.job,
        page_size=args.page_size,
        search_limit=args.search_limit,
    )

    payload = _job_to_dict(job)
    payload["project"] = project_id
    payload["location"] = args.location
    print("=== metadata ===")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print()

    request_args = argparse.Namespace(**vars(args))
    response_args = argparse.Namespace(**vars(args))

    print("=== request ===")
    request_rc = _cmd_dump_request(request_args)
    print()
    print("=== response ===")
    response_rc = _cmd_dump_response(response_args)
    if request_rc != 0 and not args.allow_missing:
        return request_rc
    if response_rc != 0 and not args.allow_missing:
        return response_rc
    return 0


def main() -> int:
    args = _build_parser().parse_args()
    try:
        if args.command == "list":
            return _cmd_list(args)
        if args.command == "watch":
            return _cmd_watch(args)
        if args.command == "show":
            return _cmd_show(args)
        if args.command == "cancel":
            return _cmd_cancel(args)
        if args.command == "cancel-active":
            return _cmd_cancel_active(args)
        if args.command == "dump-request":
            return _cmd_dump_request(args)
        if args.command == "dump-response":
            return _cmd_dump_response(args)
        if args.command == "dump-batch":
            return _cmd_dump_batch(args)
        raise RuntimeError(f"Unsupported command: {args.command}")
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
