"""Tests for allowlist middleware logging and access checks."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from yki.bot.middleware import (
    ACCESS_DENIED_USER_DATA_KEY,
    ACCESS_USERNAME_USER_DATA_KEY,
    UNTRUSTED_USER_DATA_KEY,
    ensure_user_allowed,
)


def _make_update(
    user_id: int = 999,
    chat_id: int = 999,
    callback: bool = False,
    username: str | None = None,
):
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = username
    update.effective_chat.id = chat_id
    if callback:
        update.callback_query = MagicMock()
        update.callback_query.answer = AsyncMock()
    else:
        update.callback_query = None
    return update


def _make_context(
    allowed_ids: set[int],
    allowed_usernames: set[str] | None = None,
    untrusted_ids: set[int] | None = None,
    untrusted_usernames: set[str] | None = None,
    db_manager: object | None = None,
    supply: object | None = None,
):
    context = MagicMock()
    context.bot_data = {
        "allowed_ids": allowed_ids,
        "allowed_usernames": allowed_usernames or set(),
        "untrusted_ids": untrusted_ids or set(),
        "untrusted_usernames": untrusted_usernames or set(),
    }
    if db_manager is not None:
        context.bot_data["db_manager"] = db_manager
    if supply is not None:
        context.bot_data["supply"] = supply
    context.user_data = {}
    context.bot.send_message = AsyncMock()
    return context


@pytest.mark.asyncio
async def test_user_is_allowed_by_numeric_id():
    update = _make_update(user_id=111, username="different_user")
    context = _make_context(allowed_ids={111})

    assert await ensure_user_allowed(update, context) is True
    assert context.user_data[UNTRUSTED_USER_DATA_KEY] is False
    context.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_is_allowed_by_case_insensitive_username():
    update = _make_update(user_id=999, username="Mixed_User")
    context = _make_context(allowed_ids=set(), allowed_usernames={"@mixed_user"})

    assert await ensure_user_allowed(update, context) is True
    context.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_untrusted_numeric_id_is_an_independent_access_list():
    update = _make_update(user_id=333, username="different_user")
    context = _make_context(allowed_ids=set(), untrusted_ids={333})

    assert await ensure_user_allowed(update, context) is True
    assert context.user_data[UNTRUSTED_USER_DATA_KEY] is True
    context.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_untrusted_username_grants_access_case_insensitively():
    update = _make_update(user_id=999, username="Guest_User")
    context = _make_context(
        allowed_ids=set(),
        untrusted_usernames={"@guest_user"},
    )

    assert await ensure_user_allowed(update, context) is True
    assert context.user_data[UNTRUSTED_USER_DATA_KEY] is True


@pytest.mark.asyncio
async def test_untrusted_match_wins_when_selectors_overlap():
    update = _make_update(user_id=111, username="trusted_handle")
    context = _make_context(
        allowed_ids={111},
        allowed_usernames={"@trusted_handle"},
        untrusted_ids={111},
    )

    assert await ensure_user_allowed(update, context) is True
    assert context.user_data[UNTRUSTED_USER_DATA_KEY] is True


@pytest.mark.asyncio
async def test_username_class_change_is_persisted_and_reconciled_immediately():
    observed_runtime_classes: list[bool] = []

    async def observe_runtime_class(_user_id: int) -> object:
        observed_runtime_classes.append(context.user_data[UNTRUSTED_USER_DATA_KEY])
        return object()

    db_manager = SimpleNamespace(get_db=AsyncMock(side_effect=observe_runtime_class))
    supply = SimpleNamespace(reconcile=AsyncMock(return_value=None))
    context = _make_context(
        allowed_ids={111},
        untrusted_usernames={"@guest_user"},
        db_manager=db_manager,
        supply=supply,
    )
    repo = MagicMock()
    repo.get_telegram_access_state = AsyncMock(
        side_effect=(
            SimpleNamespace(access_allowed=True, generation_quota_enabled=True),
            SimpleNamespace(access_allowed=True, generation_quota_enabled=False),
        )
    )
    repo.set_telegram_access_state = AsyncMock(side_effect=(True, True))

    with patch("yki.bot.middleware.UserRepo", return_value=repo):
        assert await ensure_user_allowed(
            _make_update(user_id=111, username="Member_User"), context
        )
        assert await ensure_user_allowed(_make_update(user_id=111, username="Guest_User"), context)

    assert repo.set_telegram_access_state.await_args_list[0].kwargs == {
        "access_allowed": True,
        "generation_quota_enabled": False,
        "username": "@member_user",
    }
    assert repo.set_telegram_access_state.await_args_list[1].kwargs == {
        "access_allowed": True,
        "generation_quota_enabled": True,
        "username": "@guest_user",
    }
    assert context.user_data[UNTRUSTED_USER_DATA_KEY] is True
    assert context.user_data[ACCESS_USERNAME_USER_DATA_KEY] == "@guest_user"
    assert observed_runtime_classes == [False, True]
    assert supply.reconcile.await_count == 2


@pytest.mark.asyncio
async def test_missing_username_does_not_match_username_allowlist():
    update = _make_update(user_id=999, username=None)
    context = _make_context(allowed_ids=set(), allowed_usernames={"@mixed_user"})

    assert await ensure_user_allowed(update, context) is False
    assert UNTRUSTED_USER_DATA_KEY not in context.user_data
    assert context.user_data[ACCESS_DENIED_USER_DATA_KEY] is True
    context.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_denial_clears_stale_untrusted_classification():
    update = _make_update(user_id=999)
    context = _make_context(allowed_ids={111})
    context.user_data[UNTRUSTED_USER_DATA_KEY] = True

    assert await ensure_user_allowed(update, context) is False
    assert UNTRUSTED_USER_DATA_KEY not in context.user_data


@pytest.mark.asyncio
async def test_denial_restricts_existing_database_without_creating_a_new_one():
    existing_db = object()
    db_manager = SimpleNamespace(get_db=AsyncMock(return_value=existing_db))
    supply = SimpleNamespace(reconcile=AsyncMock(return_value=None))
    context = _make_context(
        allowed_ids={111},
        db_manager=db_manager,
        supply=supply,
    )
    repo = MagicMock()
    repo.get_telegram_access_state = AsyncMock(
        return_value=SimpleNamespace(access_allowed=True, generation_quota_enabled=False)
    )
    repo.set_telegram_access_state = AsyncMock(return_value=True)

    with patch("yki.bot.middleware.UserRepo", return_value=repo):
        assert (
            await ensure_user_allowed(_make_update(user_id=999, username="Former_User"), context)
            is False
        )

    db_manager.get_db.assert_awaited_once_with(999, create=False)
    repo.set_telegram_access_state.assert_awaited_once_with(
        access_allowed=False,
        generation_quota_enabled=True,
        username="@former_user",
    )
    supply.reconcile.assert_awaited_once()
    assert context.user_data[ACCESS_DENIED_USER_DATA_KEY] is True


@pytest.mark.asyncio
async def test_username_only_change_does_not_reconcile_unchanged_access_class():
    db_manager = SimpleNamespace(get_db=AsyncMock(return_value=object()))
    supply = SimpleNamespace(reconcile=AsyncMock(return_value=None))
    context = _make_context(
        allowed_ids={111},
        db_manager=db_manager,
        supply=supply,
    )
    repo = MagicMock()
    repo.get_telegram_access_state = AsyncMock(
        return_value=SimpleNamespace(access_allowed=True, generation_quota_enabled=False)
    )
    repo.set_telegram_access_state = AsyncMock(return_value=True)

    with patch("yki.bot.middleware.UserRepo", return_value=repo):
        assert await ensure_user_allowed(
            _make_update(user_id=111, username="Renamed_User"), context
        )

    repo.set_telegram_access_state.assert_awaited_once()
    supply.reconcile.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_access_cache_cannot_hide_missing_durable_classification():
    db_manager = SimpleNamespace(get_db=AsyncMock(return_value=object()))
    supply = SimpleNamespace(reconcile=AsyncMock(return_value=None))
    context = _make_context(
        allowed_ids={111},
        db_manager=db_manager,
        supply=supply,
    )
    context.user_data.update(
        {
            UNTRUSTED_USER_DATA_KEY: False,
            ACCESS_USERNAME_USER_DATA_KEY: "@member_user",
        }
    )
    repo = MagicMock()
    repo.get_telegram_access_state = AsyncMock(
        return_value=SimpleNamespace(
            access_allowed=None,
            generation_quota_enabled=None,
        )
    )
    repo.set_telegram_access_state = AsyncMock(return_value=True)

    with patch("yki.bot.middleware.UserRepo", return_value=repo):
        assert await ensure_user_allowed(
            _make_update(user_id=111, username="Member_User"), context
        )

    repo.set_telegram_access_state.assert_awaited_once_with(
        access_allowed=True,
        generation_quota_enabled=False,
        username="@member_user",
    )
    supply.reconcile.assert_awaited_once()


@pytest.mark.asyncio
async def test_unauthorized_user_attempt_logged_with_user_id(caplog):
    update = _make_update(user_id=999, chat_id=555, callback=False)
    context = _make_context(allowed_ids={111, 222})

    with caplog.at_level(logging.DEBUG, logger="yki.bot.middleware"):
        allowed = await ensure_user_allowed(update, context)

    assert allowed is False
    assert any("Unauthorized access attempt user_id=999" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_unauthorized_callback_attempt_logs_user_id_and_answers_alert(caplog):
    update = _make_update(user_id=999, chat_id=555, callback=True)
    context = _make_context(allowed_ids={111, 222})

    with caplog.at_level(logging.DEBUG, logger="yki.bot.middleware"):
        allowed = await ensure_user_allowed(update, context)

    assert allowed is False
    assert any("Unauthorized access attempt user_id=999" in rec.message for rec in caplog.records)
    update.callback_query.answer.assert_awaited_once()
