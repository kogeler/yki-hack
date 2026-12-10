"""Entry point: python -m yki."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import tracemalloc
import warnings
from collections.abc import Sequence

from yki.bot.app import create_application
from yki.config import Settings
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo

LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
LOGGER = logging.getLogger(__name__)
POLLING_TIMEOUT_SECONDS = 30


class _HttpxRequestNoiseFilter(logging.Filter):
    """Hide noisy httpx request logs on INFO and keep them for debug runs."""

    def __init__(self, *, show_debug: bool) -> None:
        super().__init__()
        self._show_debug = show_debug

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "httpx" or record.levelno != logging.INFO:
            return True
        if not record.getMessage().startswith("HTTP Request:"):
            return True
        if not self._show_debug:
            return False
        record.levelno = logging.DEBUG
        record.levelname = "DEBUG"
        return True


def _stop_signals() -> tuple[int, ...] | None:
    signals = [
        value
        for attr in ("SIGINT", "SIGTERM", "SIGABRT")
        if (value := getattr(signal, attr, None)) is not None
    ]
    return tuple(signals) if signals else None


def _configure_logging(settings: Settings) -> None:
    """Configure global and app-specific logging levels."""
    root_level = getattr(logging, settings.log_level)
    app_level = getattr(logging, settings.app_log_level)
    logging.basicConfig(level=root_level, format=LOG_FORMAT)
    logging.captureWarnings(True)
    warnings.simplefilter("default", RuntimeWarning)
    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        for existing in list(handler.filters):
            if isinstance(existing, _HttpxRequestNoiseFilter):
                handler.removeFilter(existing)
        handler.addFilter(_HttpxRequestNoiseFilter(show_debug=root_level <= logging.DEBUG))
    logging.getLogger("yki").setLevel(app_level)
    if (
        root_level <= logging.DEBUG or app_level <= logging.DEBUG
    ) and not tracemalloc.is_tracing():
        tracemalloc.start(25)
    LOGGER.info(
        "Logging configured root_level=%s app_level=%s warnings_to_logging=%s tracemalloc=%s",
        settings.log_level,
        settings.app_log_level,
        True,
        tracemalloc.is_tracing(),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="YKI bot service")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dump-inventory-yaml",
        action="store_true",
        help="Print shared inventory, demand, and supply work as YAML",
    )
    group.add_argument(
        "--quarantine-learning-item",
        type=int,
        metavar="ID",
        help="Emergency-quarantine the active version of one learning item",
    )
    group.add_argument(
        "--cleanup-gcs",
        action="store_true",
        help="Delete all blobs in the GCS batch bucket and exit",
    )
    return parser


def _yaml_scalar(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _dump_yaml(value: object, *, indent: int = 0) -> str:
    prefix = " " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines: list[str] = []
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{prefix}{key}:")
                lines.append(_dump_yaml(item, indent=indent + 2))
            else:
                lines.append(f"{prefix}{key}: {_dump_yaml(item, indent=0)}")
        return "\n".join(lines)
    if isinstance(value, list):
        if not value:
            return "[]"
        lines = []
        for item in value:
            if isinstance(item, (dict, list)):
                lines.append(f"{prefix}-")
                lines.append(_dump_yaml(item, indent=indent + 2))
            else:
                lines.append(f"{prefix}- {_yaml_scalar(item)}")
        return "\n".join(lines)
    return _yaml_scalar(value)


async def _dump_inventory_yaml(settings: Settings) -> int:
    inventory = SharedInventoryRepo(settings.shared_inventory_db_path)
    service = ServiceRepo(settings.service_db_path)
    try:
        payload = {
            "inventory": await inventory.list_inventory_admin_rows(),
            "supply": await service.list_supply_admin_state(),
        }
    finally:
        await service.close()
        await inventory.close()
    sys.stdout.write(_dump_yaml(payload) + "\n")
    return 0


async def _quarantine_learning_item(settings: Settings, learning_item_id: int) -> int:
    inventory = SharedInventoryRepo(settings.shared_inventory_db_path)
    try:
        changed = await inventory.quarantine_active_card(learning_item_id)
    finally:
        await inventory.close()
    if not changed:
        print(f"Learning item {learning_item_id} has no active version.", file=sys.stderr)
        return 1
    print(f"Learning item {learning_item_id} quarantined; anchor frontier reconciled.")
    return 0


def _cleanup_gcs_blobs(settings: Settings) -> int:
    """Delete all blobs in the configured GCS batch bucket.

    Return non-zero when the bucket cannot be resolved or any blob deletion
    fails, so operator automation cannot report a partial cleanup as success.
    """
    from google.cloud import storage as gcs
    from google.oauth2 import service_account

    from yki.llm.client import GoogleLLMClient

    key_path = settings.google_service_account_key_path
    if key_path:
        credentials = service_account.Credentials.from_service_account_file(key_path)
        client = gcs.Client(credentials=credentials, project=credentials.project_id)
    else:
        credentials = None
        client = gcs.Client()
    try:
        bucket_name = settings.google_batch_gcs_bucket
        if not bucket_name:
            project_id = getattr(credentials, "project_id", None) or ""
            if not project_id:
                print("Cannot derive bucket name: no project_id available.", file=sys.stderr)
                return 1
            bucket_name = GoogleLLMClient._derive_batch_bucket_name(project_id)
        bucket = client.bucket(bucket_name)
        if not bucket.exists():
            print(f"GCS bucket '{bucket_name}' does not exist — nothing to clean.")
            return 0
        blobs = list(bucket.list_blobs())
        if not blobs:
            print(f"GCS bucket '{bucket_name}' is already empty.")
            return 0
        deleted = 0
        for blob in blobs:
            try:
                blob.delete()
                deleted += 1
            except Exception as exc:
                print(f"Failed to delete {blob.name}: {exc}", file=sys.stderr)
        print(f"GCS cleanup: deleted {deleted}/{len(blobs)} blobs from bucket '{bucket_name}'.")
        return 0 if deleted == len(blobs) else 1
    finally:
        client.close()


async def _run_cli_command(args: argparse.Namespace, settings: Settings) -> int:
    if args.dump_inventory_yaml:
        return await _dump_inventory_yaml(settings)
    if args.quarantine_learning_item is not None:
        return await _quarantine_learning_item(settings, args.quarantine_learning_item)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else [])
    settings = Settings()
    _configure_logging(settings)
    if args.dump_inventory_yaml or args.quarantine_learning_item is not None:
        return asyncio.run(_run_cli_command(args, settings))
    if args.cleanup_gcs:
        return _cleanup_gcs_blobs(settings)
    app = create_application(settings)
    app.run_polling(timeout=POLLING_TIMEOUT_SECONDS, stop_signals=_stop_signals())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
