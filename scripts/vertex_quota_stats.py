#!/usr/bin/env python3
"""Vertex AI quota and usage statistics via Cloud Monitoring API.

Queries serviceruntime and aiplatform quota metrics for the project
referenced in the service-account key file.

Examples:

    # Summary for last 24 hours (default)
    .venv/bin/python scripts/vertex_quota_stats.py

    # Last 7 days
    .venv/bin/python scripts/vertex_quota_stats.py --days 7

    # Only 429 errors
    .venv/bin/python scripts/vertex_quota_stats.py --only-errors

    # Verbose: per-minute breakdown
    .venv/bin/python scripts/vertex_quota_stats.py --verbose
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from google.auth.transport.requests import Request as AuthRequest
from google.oauth2 import service_account

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DEFAULT_KEY_PATH = Path(__file__).resolve().parents[1] / "google-service-account.json"
MONITORING_BASE = "https://monitoring.googleapis.com/v3"
SERVICE = "aiplatform.googleapis.com"
CHAT_METHOD = "google.cloud.aiplatform.v1.PredictionService.ChatCompletions"
BATCH_METHOD_SUFFIXES = (
    "CreateBatchPredictionJob",
    "GetBatchPredictionJob",
    "ListBatchPredictionJobs",
)
BATCH_LONG_RUNNING_METRICS = (
    "aiplatform.googleapis.com/quota/long_running_online_prediction_requests_per_base_model/limit",
    "aiplatform.googleapis.com/quota/long_running_online_prediction_requests_per_base_model/usage",
    "aiplatform.googleapis.com/quota/long_running_online_prediction_requests_per_base_model/exceeded",
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Vertex AI quota and usage statistics via Cloud Monitoring API.",
    )
    parser.add_argument(
        "--key-path",
        type=Path,
        default=DEFAULT_KEY_PATH,
        help=f"Path to service-account JSON key. Default: {DEFAULT_KEY_PATH}",
    )
    parser.add_argument(
        "--days",
        type=float,
        default=1.0,
        help="Look-back window in days. Default: 1.",
    )
    parser.add_argument(
        "--only-errors",
        action="store_true",
        help="Show only minutes that had 429 errors.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show per-minute breakdown.",
    )
    return parser.parse_args()


def _load_credentials(key_path: Path) -> tuple[str, str]:
    """Return (access_token, project_id)."""
    creds = service_account.Credentials.from_service_account_file(
        str(key_path),
        scopes=[SCOPE],
    )
    creds.refresh(AuthRequest())
    if not creds.token:
        raise RuntimeError("Credentials refresh succeeded but token is empty")
    payload = json.loads(key_path.read_text())
    project_id = str(payload.get("project_id", "")).strip()
    if not project_id:
        raise RuntimeError(f"project_id is missing in {key_path}")
    return creds.token, project_id


def _query_time_series(
    *,
    token: str,
    project: str,
    filter_str: str,
    start: datetime,
    end: datetime,
) -> list[dict]:
    """Query Cloud Monitoring timeSeries, handling pagination."""
    all_series: list[dict] = []
    page_token: str | None = None
    while True:
        params: dict[str, str] = {
            "filter": filter_str,
            "interval.startTime": start.isoformat(),
            "interval.endTime": end.isoformat(),
        }
        if page_token:
            params["pageToken"] = page_token
        url = f"{MONITORING_BASE}/projects/{project}/timeSeries?{urlencode(params)}"
        req = Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            resp = urlopen(req, timeout=60)
        except HTTPError as exc:
            body = exc.read().decode()[:300]
            print(f"Monitoring API error: HTTP {exc.code}: {body}", file=sys.stderr)
            return all_series
        data = json.loads(resp.read())
        all_series.extend(data.get("timeSeries", []))
        page_token = data.get("nextPageToken")
        if not page_token:
            return all_series


def _collect_request_counts(
    *,
    token: str,
    project: str,
    start: datetime,
    end: datetime,
) -> dict[str, dict[str, int]]:
    """Return {timestamp: {response_code: count}} for ChatCompletions."""
    filter_str = (
        f'metric.type = "serviceruntime.googleapis.com/api/request_count" AND '
        f'resource.labels.service = "{SERVICE}" AND '
        f'resource.labels.method = "{CHAT_METHOD}"'
    )
    series_list = _query_time_series(
        token=token,
        project=project,
        filter_str=filter_str,
        start=start,
        end=end,
    )
    buckets: dict[str, dict[str, int]] = {}
    for series in series_list:
        code = series.get("metric", {}).get("labels", {}).get("response_code", "?")
        for pt in series.get("points", []):
            ts = pt.get("interval", {}).get("endTime", "")
            val = int(
                pt.get("value", {}).get("int64Value", pt.get("value", {}).get("doubleValue", 0))
            )
            bucket = buckets.setdefault(ts, {})
            bucket[code] = bucket.get(code, 0) + val
    return buckets


def _collect_batch_request_counts(
    *,
    token: str,
    project: str,
    start: datetime,
    end: datetime,
) -> dict[str, dict[str, dict[str, int]]]:
    """Return {method_suffix: {timestamp: {response_code: count}}} for batch JobService calls."""
    filter_str = (
        f'metric.type = "serviceruntime.googleapis.com/api/request_count" AND '
        f'resource.labels.service = "{SERVICE}"'
    )
    series_list = _query_time_series(
        token=token,
        project=project,
        filter_str=filter_str,
        start=start,
        end=end,
    )
    by_method: dict[str, dict[str, dict[str, int]]] = {}
    for series in series_list:
        method = str(series.get("resource", {}).get("labels", {}).get("method", "")).strip()
        matched_suffix = next(
            (suffix for suffix in BATCH_METHOD_SUFFIXES if method.endswith(suffix)),
            "",
        )
        if not matched_suffix:
            continue
        code = series.get("metric", {}).get("labels", {}).get("response_code", "?")
        method_buckets = by_method.setdefault(matched_suffix, {})
        for pt in series.get("points", []):
            ts = pt.get("interval", {}).get("endTime", "")
            val = int(
                pt.get("value", {}).get("int64Value", pt.get("value", {}).get("doubleValue", 0))
            )
            bucket = method_buckets.setdefault(ts, {})
            bucket[code] = bucket.get(code, 0) + val
    return by_method


def _collect_metric_series_presence(
    *,
    token: str,
    project: str,
    start: datetime,
    end: datetime,
    metric_types: tuple[str, ...],
) -> list[dict]:
    """Return series/point counts for the selected metric types."""
    results: list[dict] = []
    for metric_type in metric_types:
        series_list = _query_time_series(
            token=token,
            project=project,
            filter_str=f'metric.type = "{metric_type}"',
            start=start,
            end=end,
        )
        point_count = sum(len(series.get("points", [])) for series in series_list)
        results.append(
            {
                "metric": metric_type,
                "series_count": len(series_list),
                "point_count": point_count,
            }
        )
    return results


def _collect_quota_limits(
    *,
    token: str,
    project: str,
    start: datetime,
    end: datetime,
) -> list[dict]:
    """Return available aiplatform quota limit metrics."""
    filter_str = 'metric.type = starts_with("aiplatform.googleapis.com/quota/")'
    params = urlencode({"filter": filter_str, "pageSize": "500"})
    url = f"{MONITORING_BASE}/projects/{project}/metricDescriptors?{params}"
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        resp = urlopen(req, timeout=60)
    except HTTPError:
        return []
    data = json.loads(resp.read())
    descriptors = data.get("metricDescriptors", [])

    limit_descriptors = [d for d in descriptors if d.get("type", "").endswith("/limit")]

    results: list[dict] = []
    for desc in limit_descriptors:
        metric_type = desc["type"]
        res_types = desc.get("monitoredResourceTypes", [])
        res_type = res_types[0] if res_types else "aiplatform.googleapis.com/Location"
        filter_str = f'metric.type = "{metric_type}" AND resource.type = "{res_type}"'
        series_list = _query_time_series(
            token=token,
            project=project,
            filter_str=filter_str,
            start=start,
            end=end,
        )
        for series in series_list:
            labels = series.get("metric", {}).get("labels", {})
            base_model = labels.get("base_model", "")
            points = series.get("points", [])
            if not points:
                continue
            val = points[0].get("value", {})
            value = int(val.get("int64Value", val.get("doubleValue", 0)))
            short = metric_type.replace("aiplatform.googleapis.com/quota/", "")
            results.append({"metric": short, "base_model": base_model, "limit": value})
    return results


def _summarize_buckets(buckets: dict[str, dict[str, int]]) -> dict[str, int]:
    total_ok = 0
    total_429 = 0
    total_other = 0
    minutes_with_429 = 0
    peak_ok_rate = 0
    peak_429_rate = 0

    sorted_times = sorted(buckets.items())
    for _ts, codes in sorted_times:
        ok = codes.get("200", 0)
        err429 = codes.get("429", 0)
        other = sum(v for k, v in codes.items() if k not in ("200", "429"))
        total_ok += ok
        total_429 += err429
        total_other += other
        if err429 > 0:
            minutes_with_429 += 1
        peak_ok_rate = max(peak_ok_rate, ok)
        peak_429_rate = max(peak_429_rate, err429)

    return {
        "minutes_with_data": len(buckets),
        "total_ok": total_ok,
        "total_429": total_429,
        "total_other": total_other,
        "total": total_ok + total_429 + total_other,
        "minutes_with_429": minutes_with_429,
        "peak_ok_rate": peak_ok_rate,
        "peak_429_rate": peak_429_rate,
    }


def _print_summary(
    title: str,
    buckets: dict[str, dict[str, int]],
    *,
    only_errors: bool,
    verbose: bool,
) -> None:
    summary = _summarize_buckets(buckets)
    print(f"=== {title} ===")
    print(f"  Period minutes with data : {summary['minutes_with_data']}")
    print(f"  Total requests           : {summary['total']}")
    print(f"  Successful (200)         : {summary['total_ok']}")
    print(f"  Rate-limited (429)       : {summary['total_429']}")
    print(f"  Other errors             : {summary['total_other']}")
    if summary["total"] > 0:
        print(f"  Error rate (429)         : {summary['total_429'] / summary['total'] * 100:.1f}%")
    print(f"  Minutes with 429         : {summary['minutes_with_429']}")
    print(f"  Peak ok/min              : {summary['peak_ok_rate']}")
    print(f"  Peak 429/min             : {summary['peak_429_rate']}")

    if verbose:
        print()
        print("=== Per-minute breakdown ===")
        for ts, codes in sorted(buckets.items()):
            ok = codes.get("200", 0)
            err429 = codes.get("429", 0)
            other = sum(v for k, v in codes.items() if k not in ("200", "429"))
            if only_errors and err429 == 0:
                continue
            total_min = ok + err429 + other
            marker = " <<<" if err429 > 0 else ""
            print(f"  {ts}  total={total_min:3d}  ok={ok:3d}  429={err429:3d}{marker}")


def _print_batch_request_summary(
    batches: dict[str, dict[str, dict[str, int]]],
    *,
    only_errors: bool,
    verbose: bool,
) -> None:
    print("\n=== Batch JobService request summary ===")
    if not batches:
        print("  (no batch JobService request data found)")
        return

    total_all = 0
    total_ok_all = 0
    total_429_all = 0
    total_other_all = 0
    for suffix in BATCH_METHOD_SUFFIXES:
        buckets = batches.get(suffix, {})
        summary = _summarize_buckets(buckets)
        total_all += summary["total"]
        total_ok_all += summary["total_ok"]
        total_429_all += summary["total_429"]
        total_other_all += summary["total_other"]
        if summary["total"] == 0:
            continue
        print(
            f"  {suffix:28s} total={summary['total']:4d} "
            f"ok={summary['total_ok']:4d} 429={summary['total_429']:4d} "
            f"other={summary['total_other']:4d} minutes={summary['minutes_with_data']:3d}"
        )

    print(
        f"  {'TOTAL':28s} total={total_all:4d} ok={total_ok_all:4d} 429={total_429_all:4d} other={total_other_all:4d}"
    )

    if verbose:
        print()
        print("=== Batch per-minute breakdown ===")
        printed_any = False
        for suffix in BATCH_METHOD_SUFFIXES:
            buckets = batches.get(suffix, {})
            if not buckets:
                continue
            printed_header = False
            for ts, codes in sorted(buckets.items()):
                ok = codes.get("200", 0)
                err429 = codes.get("429", 0)
                other = sum(v for k, v in codes.items() if k not in ("200", "429"))
                if only_errors and err429 == 0:
                    continue
                if not printed_header:
                    print(f"  [{suffix}]")
                    printed_header = True
                    printed_any = True
                total_min = ok + err429 + other
                marker = " <<<" if err429 > 0 else ""
                print(
                    f"    {ts}  total={total_min:3d}  ok={ok:3d}  429={err429:3d}  other={other:3d}{marker}"
                )
        if not printed_any:
            print("  (no matching batch minutes for the selected filters)")


def _print_batch_metric_presence(results: list[dict]) -> None:
    print("\n=== Batch quota/usage metric probe ===")
    if not results:
        print("  (no batch-related metrics were queried)")
        return
    found_any = False
    for entry in results:
        metric = entry["metric"].replace("aiplatform.googleapis.com/quota/", "")
        series_count = int(entry["series_count"])
        point_count = int(entry["point_count"])
        if series_count > 0 or point_count > 0:
            found_any = True
        print(f"  {metric:70s}  series={series_count:3d}  points={point_count:4d}")
    if not found_any:
        print("  Note: Cloud Monitoring still shows no time series for these batch quota metrics.")


def _print_quota_limits(limits: list[dict]) -> None:
    if not limits:
        print("\n=== Quota limits (aiplatform) ===")
        print("  (no aiplatform quota limit data found in monitoring)")
        return
    print("\n=== Quota limits (aiplatform) ===")
    for entry in limits:
        model = entry["base_model"] or "(default)"
        print(f"  {entry['metric']:60s}  model={model:30s}  limit={entry['limit']}")


def main() -> int:
    args = _parse_args()
    if not args.key_path.is_file():
        print(f"Service-account key not found: {args.key_path}", file=sys.stderr)
        return 1

    token, project = _load_credentials(args.key_path)
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=args.days)

    print(f"Project  : {project}")
    print(f"Window   : {start.isoformat()} .. {end.isoformat()}")
    print(f"Days     : {args.days}")
    print()

    buckets = _collect_request_counts(
        token=token,
        project=project,
        start=start,
        end=end,
    )
    _print_summary(
        "ChatCompletions request summary",
        buckets,
        only_errors=args.only_errors,
        verbose=args.verbose,
    )

    batch_buckets = _collect_batch_request_counts(
        token=token,
        project=project,
        start=start,
        end=end,
    )
    _print_batch_request_summary(
        batch_buckets,
        only_errors=args.only_errors,
        verbose=args.verbose,
    )

    batch_metric_presence = _collect_metric_series_presence(
        token=token,
        project=project,
        start=start,
        end=end,
        metric_types=BATCH_LONG_RUNNING_METRICS,
    )
    _print_batch_metric_presence(batch_metric_presence)

    limits = _collect_quota_limits(
        token=token,
        project=project,
        start=start,
        end=end,
    )
    _print_quota_limits(limits)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
