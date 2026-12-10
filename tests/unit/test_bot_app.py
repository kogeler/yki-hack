"""Unit tests for Telegram app wiring and global error handling."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from telegram.error import NetworkError
from telegram.ext import CallbackQueryHandler, CommandHandler, ConversationHandler, MessageHandler

from tests.conftest import write_google_service_account_key_file
from yki.bot.app import (
    BOT_REQUEST_CONNECT_TIMEOUT_SEC,
    BOT_REQUEST_POOL_TIMEOUT_SEC,
    BOT_REQUEST_READ_TIMEOUT_SEC,
    BOT_REQUEST_WRITE_TIMEOUT_SEC,
    GET_UPDATES_CONNECT_TIMEOUT_SEC,
    GET_UPDATES_POOL_TIMEOUT_SEC,
    GET_UPDATES_READ_TIMEOUT_SEC,
    GET_UPDATES_WRITE_TIMEOUT_SEC,
    _application_error_handler,
    _build_llm_client,
    _post_init,
    _sync_access_classifications,
    _shutdown_resources,
    create_application,
)
from yki.bot.conversation import stop_lesson_handler
from yki.bot.handlers import grammar_notes_callback, grammar_notes_handler
from yki.config import Settings
from yki.db.repo import UserRepo
from yki.defaults import ALLOWED_LLM_PROVIDERS, DEFAULT_LLM_PROVIDER
from yki.llm.client import GoogleLLMClient, OpenAILLMClient
from yki.llm.codex_client import CodexLLMClient

pytestmark = pytest.mark.filterwarnings(
    "ignore:If 'per_message=False', 'CallbackQueryHandler' will not be tracked for every message.*"
)


NON_DEFAULT_LLM_PROVIDER = next(
    provider for provider in ALLOWED_LLM_PROVIDERS if provider != DEFAULT_LLM_PROVIDER
)
PROVIDER_TO_CLIENT_TYPE = {
    "codex": CodexLLMClient,
    "google": GoogleLLMClient,
    "openai": OpenAILLMClient,
}
DEFAULT_LLM_CLIENT_TYPE = PROVIDER_TO_CLIENT_TYPE[DEFAULT_LLM_PROVIDER]
NON_DEFAULT_LLM_CLIENT_TYPE = PROVIDER_TO_CLIENT_TYPE[NON_DEFAULT_LLM_PROVIDER]
PROVIDER_TO_MISSING_KEY_FIELD = {
    "google": "google_service_account_key_path",
    "openai": "openai_api_key",
}
PROVIDER_TO_MISSING_KEY_ENV = {
    "google": "YKI_GOOGLE_SERVICE_ACCOUNT_KEY_PATH",
    "openai": "YKI_OPENAI_API_KEY",
}
PROVIDER_TO_MISSING_KEY_VALUE = {
    "google": None,
    "openai": "",
}
_UNSET = object()


def _make_settings(
    tmp_path,
    *,
    llm_provider: str = DEFAULT_LLM_PROVIDER,
    openai_api_key: str = "test-openai-key",
    google_service_account_key_path=_UNSET,
    allowed_user_ids: list[int | str] | None = None,
    untrusted_user_ids: list[int | str] | None = None,
) -> Settings:
    if google_service_account_key_path is _UNSET:
        google_service_account_key_path = write_google_service_account_key_file(tmp_path)
    return Settings(
        telegram_token="test-token",
        llm_provider=llm_provider,
        openai_api_key=openai_api_key,
        google_service_account_key_path=google_service_account_key_path,
        allowed_user_ids=allowed_user_ids if allowed_user_ids is not None else [111],
        untrusted_user_ids=(untrusted_user_ids if untrusted_user_ids is not None else []),
        db_dir=tmp_path / "dbs",
        shared_inventory_db_path=tmp_path / "shared_inventory.sqlite",
        service_db_path=tmp_path / "service.sqlite",
        tts_cache_dir=tmp_path / "tts_cache",
        _env_file=None,
    )


def _create_application_for_test(settings: Settings):
    if settings.llm_provider != "google":
        return create_application(settings)
    batch_template = SimpleNamespace(
        fork=lambda: batch_template,
        gcs_bucket_name=settings.google_batch_gcs_bucket or "test-bucket",
    )
    with patch.object(GoogleLLMClient, "create_batch_collector", return_value=batch_template):
        return create_application(settings)


async def test_create_application_registers_error_handler_and_timeouts(tmp_path):
    settings = _make_settings(tmp_path)
    app = _create_application_for_test(settings)
    try:
        assert _application_error_handler in app.error_handlers

        get_updates_request, bot_request = app.bot._request
        get_updates_timeout = get_updates_request._client_kwargs["timeout"]
        bot_timeout = bot_request._client_kwargs["timeout"]

        assert get_updates_timeout.connect == GET_UPDATES_CONNECT_TIMEOUT_SEC
        assert get_updates_timeout.read == GET_UPDATES_READ_TIMEOUT_SEC
        assert get_updates_timeout.write == GET_UPDATES_WRITE_TIMEOUT_SEC
        assert get_updates_timeout.pool == GET_UPDATES_POOL_TIMEOUT_SEC

        assert bot_timeout.connect == BOT_REQUEST_CONNECT_TIMEOUT_SEC
        assert bot_timeout.read == BOT_REQUEST_READ_TIMEOUT_SEC
        assert bot_timeout.write == BOT_REQUEST_WRITE_TIMEOUT_SEC
        assert bot_timeout.pool == BOT_REQUEST_POOL_TIMEOUT_SEC
    finally:
        await _shutdown_resources(app)


async def test_create_application_partitions_id_and_username_allowlist(tmp_path):
    settings = _make_settings(
        tmp_path,
        allowed_user_ids=[111, "@Mixed_User"],
        untrusted_user_ids=[222, "@Guest_User"],
    )
    app = _create_application_for_test(settings)
    try:
        assert app.bot_data["allowed_ids"] == {111}
        assert app.bot_data["allowed_usernames"] == {"@mixed_user"}
        assert app.bot_data["untrusted_ids"] == {222}
        assert app.bot_data["untrusted_usernames"] == {"@guest_user"}
        assert app.bot_data["untrusted_generation_limit_24h"] == 5
    finally:
        await _shutdown_resources(app)


async def test_create_application_registers_restart_stop_commands_after_conversation(tmp_path):
    settings = _make_settings(tmp_path)
    app = _create_application_for_test(settings)
    try:
        handlers = app.handlers[0]
        conversation_index = next(
            index
            for index, handler in enumerate(handlers)
            if isinstance(handler, ConversationHandler)
        )
        unknown_index = next(
            index
            for index, handler in enumerate(handlers)
            if isinstance(handler, MessageHandler)
            and handler.callback.__name__ == "unknown_command_handler"
        )
        stop_indices = [
            index
            for index, handler in enumerate(handlers)
            if isinstance(handler, CommandHandler)
            and handler.callback is stop_lesson_handler
            and {"stop_lesson", "cancel"} & set(handler.commands)
        ]

        assert len(stop_indices) == 2
        assert all(conversation_index < index < unknown_index for index in stop_indices)
    finally:
        await _shutdown_resources(app)


async def test_grammar_note_controls_are_global_before_active_conversation(tmp_path):
    settings = _make_settings(tmp_path)
    app = _create_application_for_test(settings)
    try:
        handlers = app.handlers[0]
        conversation_index = next(
            index
            for index, handler in enumerate(handlers)
            if isinstance(handler, ConversationHandler)
        )
        command_index = next(
            index
            for index, handler in enumerate(handlers)
            if isinstance(handler, CommandHandler) and handler.callback is grammar_notes_handler
        )
        callback_index = next(
            index
            for index, handler in enumerate(handlers)
            if isinstance(handler, CallbackQueryHandler)
            and handler.callback is grammar_notes_callback
        )

        assert command_index < conversation_index
        assert callback_index < conversation_index
    finally:
        await _shutdown_resources(app)


async def test_post_init_configures_telegram_command_menu(tmp_path):
    settings = _make_settings(tmp_path)
    app = _create_application_for_test(settings)
    try:
        supply = app.bot_data["supply"]
        with (
            patch.object(
                type(app.bot), "set_my_commands", new=AsyncMock(return_value=True)
            ) as set_my_commands,
            patch.object(
                type(app.bot),
                "set_chat_menu_button",
                new=AsyncMock(return_value=True),
            ) as set_chat_menu_button,
            patch.object(supply, "start", new=AsyncMock(return_value=None)) as supply_start,
        ):
            await _post_init(app)

        set_my_commands.assert_awaited_once()
        commands = set_my_commands.call_args.args[0]
        assert any(command.command == "lesson" for command in commands)
        assert any(command.command == "stop_lesson" for command in commands)
        assert any(command.command == "grammar_notes" for command in commands)
        assert not any(command.command == "wipe_user" for command in commands)
        assert not any(command.command == "/lesson" for command in commands)
        set_chat_menu_button.assert_awaited_once()
        supply_start.assert_awaited_once()
    finally:
        await _shutdown_resources(app)


async def test_post_init_classifies_existing_numeric_user_databases_before_supply(tmp_path):
    settings = _make_settings(
        tmp_path,
        allowed_user_ids=[111],
        untrusted_user_ids=[222],
    )
    app = _create_application_for_test(settings)
    try:
        db_manager = app.bot_data["db_manager"]
        trusted = UserRepo(await db_manager.get_db(111))
        restricted = UserRepo(await db_manager.get_db(222))
        denied = UserRepo(await db_manager.get_db(333))
        assert await trusted.is_generation_quota_enabled() is True
        await restricted.set_generation_quota_enabled(False)
        await denied.set_generation_quota_enabled(False)
        supply = app.bot_data["supply"]
        with (
            patch.object(type(app.bot), "set_my_commands", new=AsyncMock(return_value=True)),
            patch.object(
                type(app.bot),
                "set_chat_menu_button",
                new=AsyncMock(return_value=True),
            ),
            patch.object(supply, "start", new=AsyncMock(return_value=None)),
        ):
            await _post_init(app)

        assert await trusted.is_generation_quota_enabled() is False
        assert await restricted.is_generation_quota_enabled() is True
        assert await trusted.is_telegram_access_allowed() is True
        assert await restricted.is_telegram_access_allowed() is True
        assert await denied.is_telegram_access_allowed() is False
        assert await denied.is_generation_quota_enabled() is True
    finally:
        await _shutdown_resources(app)


async def test_startup_untrusted_handle_wins_and_unknown_handle_state_fails_closed(tmp_path):
    settings = _make_settings(
        tmp_path,
        allowed_user_ids=[111, 222, 333],
        untrusted_user_ids=["@Guest_User"],
    )
    app = _create_application_for_test(settings)
    try:
        db_manager = app.bot_data["db_manager"]
        overlapping = UserRepo(await db_manager.get_db(111))
        unknown = UserRepo(await db_manager.get_db(222))
        observed_without_handle = UserRepo(await db_manager.get_db(333))
        await overlapping.set_telegram_access_state(
            access_allowed=True,
            generation_quota_enabled=False,
            username="@guest_user",
        )
        await unknown.set_generation_quota_enabled(False)
        await observed_without_handle.set_telegram_access_state(
            access_allowed=True,
            generation_quota_enabled=True,
            username=None,
        )

        await _sync_access_classifications(app)

        assert await overlapping.is_generation_quota_enabled() is True
        assert await unknown.is_generation_quota_enabled() is True
        assert await observed_without_handle.is_generation_quota_enabled() is False
        assert await overlapping.is_telegram_access_allowed() is True
        assert await unknown.is_telegram_access_allowed() is True
        assert await observed_without_handle.is_telegram_access_allowed() is True
    finally:
        await _shutdown_resources(app)


async def test_application_error_handler_logs_network_error_as_warning(caplog):
    caplog.set_level(logging.WARNING, logger="yki.bot.app")

    update = SimpleNamespace(update_id=42)
    context = SimpleNamespace(error=NetworkError("httpx.ReadError"))
    await _application_error_handler(update, context)

    assert any("Telegram network error" in record.message for record in caplog.records)
    assert not any(
        "Unhandled Telegram update error" in record.message for record in caplog.records
    )


async def test_application_error_handler_logs_unhandled_error(caplog):
    caplog.set_level(logging.ERROR, logger="yki.bot.app")

    update = SimpleNamespace(update_id=77)
    context = SimpleNamespace(error=RuntimeError("boom"))
    await _application_error_handler(update, context)

    assert any("Unhandled Telegram update error" in record.message for record in caplog.records)


async def test_create_application_uses_default_provider_client(tmp_path):
    settings = _make_settings(tmp_path, llm_provider=DEFAULT_LLM_PROVIDER)
    app = _create_application_for_test(settings)
    try:
        assert isinstance(app.bot_data["llm"], DEFAULT_LLM_CLIENT_TYPE)
        assert app.bot_data["feedback_max_tokens"] == settings.feedback_max_output_tokens
        supply = app.bot_data["supply"]
        assert supply.worker_count == settings.supply_worker_count
        assert (
            supply.finite_anchor_policy.initial_bootstrap_size
            == settings.initial_anchor_bootstrap_size
        )
        assert supply.finite_anchor_policy.prefetch_ahead == settings.anchor_prefetch_ahead
        assert app.bot_data["batch_collector"] is None
        assert app.bot_data["service_repo"] is not None
        assert "prefetch" not in app.bot_data
    finally:
        await _shutdown_resources(app)


async def test_create_application_uses_non_default_provider_client(tmp_path):
    settings = _make_settings(tmp_path, llm_provider=NON_DEFAULT_LLM_PROVIDER)
    app = _create_application_for_test(settings)
    try:
        assert isinstance(app.bot_data["llm"], NON_DEFAULT_LLM_CLIENT_TYPE)
    finally:
        await _shutdown_resources(app)


async def test_create_application_wires_google_batch_collector_for_google_provider(tmp_path):
    settings = _make_settings(
        tmp_path,
        llm_provider="google",
    )
    settings.google_batch_gcs_bucket = "test-bucket"
    batch_template = SimpleNamespace(
        fork=lambda: batch_template,
        gcs_bucket_name="test-bucket",
    )

    with patch.object(
        GoogleLLMClient,
        "create_batch_collector",
        return_value=batch_template,
    ) as create_batch_collector:
        app = create_application(settings)
    try:
        create_batch_collector.assert_called_once_with(
            gcs_bucket_name="test-bucket",
            poll_interval_sec=settings.google_batch_poll_interval_sec,
        )
        assert app.bot_data["batch_collector"] is batch_template
    finally:
        await _shutdown_resources(app)


@pytest.mark.parametrize("provider", ("google", "openai"))
def test_build_llm_client_requires_key_for_selected_provider(tmp_path, provider: str):
    settings = _make_settings(
        tmp_path,
        llm_provider=provider,
        **{PROVIDER_TO_MISSING_KEY_FIELD[provider]: PROVIDER_TO_MISSING_KEY_VALUE[provider]},
    )
    with pytest.raises(ValueError, match=PROVIDER_TO_MISSING_KEY_ENV[provider]):
        _build_llm_client(settings)


def test_build_codex_client_requires_no_api_key(tmp_path):
    settings = _make_settings(
        tmp_path,
        llm_provider="codex",
        openai_api_key="",
    )

    client = _build_llm_client(settings)
    assert isinstance(client, CodexLLMClient)
    assert client.max_output_tokens_retry_ceiling == settings.llm_max_output_tokens_retry_ceiling


def test_full_bot_requires_tts_key_even_with_codex_text(tmp_path):
    settings = _make_settings(
        tmp_path,
        llm_provider="codex",
        openai_api_key="",
    )

    with pytest.raises(ValueError, match="YKI_OPENAI_API_KEY"):
        create_application(settings)
