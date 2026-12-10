"""Shared test fixtures."""

from __future__ import annotations

import json
import os
from pathlib import Path

import aiosqlite.core
import pytest
import pytest_asyncio

from yki.config import Settings
from yki.db.manager import DBManager
from yki.db.shared_inventory_repo import SharedInventoryRepo

LIVE_ENV_ALLOWLIST = {
    "YKI_LLM_PROVIDER",
    "YKI_OPENAI_API_KEY",
    "YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH",
    # Consumed only by the opt-in live Telegram voice-delivery canary. Live
    # callers are responsible for exporting only credentials their scope needs.
    "YKI_TELEGRAM_TOKEN",
    "YKI_ALLOWED_USER_IDS",
    "YKI_UNTRUSTED_USER_IDS",
}


def _patch_aiosqlite_closed_loop_race() -> None:
    """Avoid pytest teardown warnings from aiosqlite worker threads.

    Under pytest-asyncio, a connection worker thread may finish just after the
    owning event loop has already closed. In that case there is no useful place
    to deliver the future result anymore, and upstream aiosqlite emits an
    unhandled thread exception warning during suite teardown.
    """

    if getattr(aiosqlite.core, "_yki_closed_loop_patch_applied", False):
        return

    original = aiosqlite.core._connection_worker_thread

    def patched_worker(tx):
        while True:
            future, function = tx.get()
            try:
                result = function()
                if future:
                    try:
                        future.get_loop().call_soon_threadsafe(
                            aiosqlite.core.set_result,
                            future,
                            result,
                        )
                    except RuntimeError as exc:
                        if "Event loop is closed" not in str(exc):
                            raise
                if result is aiosqlite.core._STOP_RUNNING_SENTINEL:
                    break
            except BaseException as exc:  # noqa: B036
                if future:
                    try:
                        future.get_loop().call_soon_threadsafe(
                            aiosqlite.core.set_exception,
                            future,
                            exc,
                        )
                    except RuntimeError as loop_exc:
                        if "Event loop is closed" not in str(loop_exc):
                            raise

    aiosqlite.core._connection_worker_thread = patched_worker
    aiosqlite.core._yki_closed_loop_patch_applied = True
    aiosqlite.core._yki_original_connection_worker_thread = original


_patch_aiosqlite_closed_loop_race()


def write_google_service_account_key_file(tmp_path: Path) -> Path:
    path = tmp_path / "google-service-account.json"
    path.write_text(
        json.dumps(
            {
                "type": "service_account",
                "project_id": "test-project",
                "private_key_id": "test-key-id",
                "private_key": "-----BEGIN PRIVATE KEY-----\\ninvalid\\n-----END PRIVATE KEY-----\\n",
                "client_email": "test@test-project.iam.gserviceaccount.com",
                "client_id": "1234567890",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture(autouse=True)
def isolate_settings_sources(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    node_path = getattr(request.node, "path", None)
    if node_path is None:
        node_path = request.node.fspath
    test_path = Path(str(node_path))
    allowed_env = LIVE_ENV_ALLOWLIST if "live" in test_path.parts else set()

    for key in tuple(os.environ):
        if key.startswith("YKI_") and key not in allowed_env:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    yield


@pytest.fixture
def settings(tmp_path):
    return Settings(
        telegram_token="test-token",
        openai_api_key="test-key",
        google_service_account_key_path=write_google_service_account_key_file(tmp_path),
        allowed_user_ids=[111, 222],
        db_dir=tmp_path / "dbs",
        shared_inventory_db_path=tmp_path / "shared_inventory.sqlite",
        _env_file=None,
    )


@pytest_asyncio.fixture
async def db_manager(settings):
    mgr = DBManager(settings.db_dir)
    yield mgr
    await mgr.close_all()


@pytest_asyncio.fixture
async def shared_inventory_repo(tmp_path):
    """Canonical fresh shared-inventory fixture for the supply cutover."""
    repo = SharedInventoryRepo(tmp_path / "shared_inventory.sqlite")
    yield repo
    await repo.close()
