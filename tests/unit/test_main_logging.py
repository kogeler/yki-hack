"""Unit tests for entrypoint logging and stable inventory admin commands."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.conftest import write_google_service_account_key_file
from tests.supply_support import prepared_supply_target
from tests.learning_support import make_card_content
from yki import __main__ as entrypoint
from yki.__main__ import _HttpxRequestNoiseFilter
from yki.config import Settings
from yki.db.shared_inventory_repo import SharedInventoryRepo


def _record(name: str, level: int, message: str) -> logging.LogRecord:
    return logging.LogRecord(name, level, __file__, 1, message, (), None)


def _settings(tmp_path) -> Settings:
    return Settings(
        telegram_token="test-token",
        openai_api_key="test-key",
        google_service_account_key_path=write_google_service_account_key_file(tmp_path),
        db_dir=tmp_path / "dbs",
        shared_inventory_db_path=tmp_path / "shared_inventory.sqlite",
        service_db_path=tmp_path / "service.sqlite",
        _env_file=None,
    )


def test_httpx_filter_hides_info_and_demotes_it_in_debug() -> None:
    message = 'HTTP Request: POST https://x "HTTP/1.1 200 OK"'
    assert (
        _HttpxRequestNoiseFilter(show_debug=False).filter(_record("httpx", logging.INFO, message))
        is False
    )
    debug_record = _record("httpx", logging.INFO, message)
    assert _HttpxRequestNoiseFilter(show_debug=True).filter(debug_record) is True
    assert debug_record.levelno == logging.DEBUG


def test_main_uses_configured_polling_timeout(monkeypatch) -> None:
    fake_app = MagicMock()
    monkeypatch.setattr(entrypoint, "Settings", object)
    monkeypatch.setattr(entrypoint, "_configure_logging", lambda settings: None)
    monkeypatch.setattr(entrypoint, "create_application", lambda settings: fake_app)
    monkeypatch.setattr(entrypoint, "_stop_signals", lambda: (2, 15))

    assert entrypoint.main() == 0
    fake_app.run_polling.assert_called_once_with(
        timeout=entrypoint.POLLING_TIMEOUT_SECONDS,
        stop_signals=(2, 15),
    )


def test_admin_commands_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as exc_info:
        entrypoint._build_parser().parse_args(["--dump-inventory-yaml", "--cleanup-gcs"])

    assert exc_info.value.code == 2


def test_cleanup_gcs_exit_status_is_propagated(monkeypatch) -> None:
    monkeypatch.setattr(entrypoint, "Settings", object)
    monkeypatch.setattr(entrypoint, "_configure_logging", lambda settings: None)
    cleanup = MagicMock(return_value=1)
    monkeypatch.setattr(entrypoint, "_cleanup_gcs_blobs", cleanup)

    assert entrypoint.main(["--cleanup-gcs"]) == 1
    cleanup.assert_called_once()


def test_cleanup_gcs_partial_deletion_returns_nonzero_and_closes_client(
    monkeypatch, capsys
) -> None:
    good_blob = MagicMock()
    good_blob.name = "good.jsonl"
    failed_blob = MagicMock()
    failed_blob.name = "failed.jsonl"
    failed_blob.delete.side_effect = RuntimeError("denied")
    bucket = MagicMock()
    bucket.exists.return_value = True
    bucket.list_blobs.return_value = [good_blob, failed_blob]
    client = MagicMock()
    client.bucket.return_value = bucket
    monkeypatch.setattr("google.cloud.storage.Client", lambda: client)
    settings = SimpleNamespace(
        google_service_account_key_path=None,
        google_batch_gcs_bucket="test-bucket",
    )

    assert entrypoint._cleanup_gcs_blobs(settings) == 1
    assert "deleted 1/2 blobs" in capsys.readouterr().out
    good_blob.delete.assert_called_once_with()
    failed_blob.delete.assert_called_once_with()
    client.close.assert_called_once_with()


def test_configure_logging_routes_warnings_and_starts_debug_tracing(monkeypatch) -> None:
    capture_calls: list[bool] = []
    starts: list[int] = []
    monkeypatch.setattr(entrypoint.logging, "basicConfig", lambda **kwargs: None)
    monkeypatch.setattr(entrypoint.logging, "captureWarnings", capture_calls.append)
    monkeypatch.setattr(entrypoint.warnings, "simplefilter", lambda *args: None)
    monkeypatch.setattr(entrypoint.tracemalloc, "is_tracing", lambda: False)
    monkeypatch.setattr(entrypoint.tracemalloc, "start", starts.append)

    entrypoint._configure_logging(SimpleNamespace(log_level="DEBUG", app_log_level="INFO"))

    assert capture_calls == [True]
    assert starts == [25]


def test_inventory_dump_contains_identity_frontier_evidence_and_work(
    monkeypatch, tmp_path, capsys
):
    settings = _settings(tmp_path)

    async def seed() -> int:
        repo = SharedInventoryRepo(settings.shared_inventory_db_path)
        try:
            target = await prepared_supply_target(repo)
            return target.learning_item_id
        finally:
            await repo.close()

    item_id = asyncio.run(seed())
    monkeypatch.setattr(entrypoint, "Settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "_configure_logging", lambda configured: None)

    assert entrypoint.main(["--dump-inventory-yaml"]) == 0
    output = capsys.readouterr().out
    assert f"learning_item_id: {item_id}" in output
    assert "ready_frontier: 0" in output
    assert 'evidence_status: "catalog_prior"' in output
    assert "supply_card_work: []" in output


def test_emergency_quarantine_command_updates_item_state(monkeypatch, tmp_path, capsys):
    settings = _settings(tmp_path)

    async def seed() -> int:
        repo = SharedInventoryRepo(settings.shared_inventory_db_path)
        try:
            target = await prepared_supply_target(repo)
            await repo.activate_card_version(
                learning_item_id=target.learning_item_id,
                content=make_card_content(
                    phrase_fi="Hei",
                    phrase_ru="Привет",
                    dialogue_fi="— Hei\n— Hei",
                    dialogue_ru="— Привет\n— Привет",
                    exercise_prompt="Sano hei",
                    correct_answer="Hei",
                ),
            )
            return target.learning_item_id
        finally:
            await repo.close()

    item_id = asyncio.run(seed())
    monkeypatch.setattr(entrypoint, "Settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "_configure_logging", lambda configured: None)

    assert entrypoint.main(["--quarantine-learning-item", str(item_id)]) == 0
    assert "quarantined" in capsys.readouterr().out

    async def load_state() -> str:
        repo = SharedInventoryRepo(settings.shared_inventory_db_path)
        try:
            row = next(
                item
                for item in await repo.list_inventory_admin_rows()
                if item["learning_item_id"] == item_id
            )
            return str(row["availability_state"])
        finally:
            await repo.close()

    assert asyncio.run(load_state()) == "quarantined"
