"""Allowlist middleware for Telegram bot."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from yki.db.repo import UserRepo

DENY_TEXT = "⛔ Доступ запрещён. Ваш аккаунт не в списке допущенных пользователей."
UNTRUSTED_USER_DATA_KEY = "_is_untrusted_user"
ACCESS_USERNAME_USER_DATA_KEY = "_access_username"
ACCESS_DENIED_USER_DATA_KEY = "_access_denied"
LOGGER = logging.getLogger(__name__)


async def ensure_user_allowed(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    send_message: bool = True,
) -> bool:
    """Validate user against allowlist from bot_data."""
    user = update.effective_user
    if user is None:
        LOGGER.warning("Allowlist check failed: missing effective_user")
        return False

    username = user.username
    clean_username = username.strip() if isinstance(username, str) else ""
    normalized_username = f"@{clean_username.casefold()}" if clean_username else None
    allowed_ids: set[int] = context.bot_data.get("allowed_ids", set())  # type: ignore[assignment]
    allowed_usernames: set[str] = context.bot_data.get(  # type: ignore[assignment]
        "allowed_usernames", set()
    )
    untrusted_ids: set[int] = context.bot_data.get("untrusted_ids", set())  # type: ignore[assignment]
    untrusted_usernames: set[str] = context.bot_data.get(  # type: ignore[assignment]
        "untrusted_usernames", set()
    )
    trusted_match = user.id in allowed_ids or (
        normalized_username is not None and normalized_username in allowed_usernames
    )
    untrusted_match = user.id in untrusted_ids or (
        normalized_username is not None and normalized_username in untrusted_usernames
    )
    if trusted_match or untrusted_match:
        # Publish the stricter runtime class before the first await. The waiter
        # runs concurrently with handlers and must not observe a transient
        # trusted gap while the durable update is committing.
        context.user_data.pop(ACCESS_DENIED_USER_DATA_KEY, None)
        context.user_data[UNTRUSTED_USER_DATA_KEY] = untrusted_match
        context.user_data[ACCESS_USERNAME_USER_DATA_KEY] = normalized_username
        # Runtime user_data is only a waiter-coordination cache. Re-read and
        # idempotently persist durable state on every allowed update so DB
        # replacement cannot leave a trusted user denied in supply state.
        db_manager = context.bot_data.get("db_manager")
        if db_manager is not None:
            db = await db_manager.get_db(user.id)
            repo = UserRepo(db)
            previous = await repo.get_telegram_access_state()
            await repo.set_telegram_access_state(
                access_allowed=True,
                generation_quota_enabled=untrusted_match,
                username=normalized_username,
            )
            previous_restricted = (
                previous.generation_quota_enabled
                if previous.generation_quota_enabled is not None
                else True
            )
            previous_allowed = (
                previous.access_allowed if previous.access_allowed is not None else False
            )
            if not previous_allowed or previous_restricted != untrusted_match:
                await _reconcile_access_change(context, user_id=user.id)
        LOGGER.debug(
            "Allowlist granted user_id=%s access_class=%s",
            user.id,
            "untrusted" if untrusted_match else "trusted",
        )
        return True

    context.user_data.pop(UNTRUSTED_USER_DATA_KEY, None)
    context.user_data[ACCESS_USERNAME_USER_DATA_KEY] = normalized_username
    context.user_data[ACCESS_DENIED_USER_DATA_KEY] = True

    # Do not create a database for random denied traffic. If this identity had
    # learner state from an earlier configuration/username, fail its background
    # generation class closed and reconcile the central demand promptly.
    db_manager = context.bot_data.get("db_manager")
    if db_manager is not None:
        try:
            db = await db_manager.get_db(user.id, create=False)
            if db is not None:
                repo = UserRepo(db)
                previous = await repo.get_telegram_access_state()
                await repo.set_telegram_access_state(
                    access_allowed=False,
                    generation_quota_enabled=True,
                    username=normalized_username,
                )
                if (
                    previous.access_allowed is not False
                    or previous.generation_quota_enabled is not True
                ):
                    await _reconcile_access_change(context, user_id=user.id)
        except Exception:
            LOGGER.exception(
                "Failed to persist denied access classification user_id=%s",
                user.id,
            )

    chat_id = update.effective_chat.id if update.effective_chat else None
    LOGGER.debug(
        "Unauthorized access attempt user_id=%s chat_id=%s callback=%s",
        user.id,
        chat_id,
        bool(update.callback_query),
    )
    LOGGER.warning("Allowlist denied for user_id=%s", user.id)

    if update.callback_query is not None:
        await update.callback_query.answer("Доступ запрещён.", show_alert=True)

    if send_message and update.effective_chat:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=DENY_TEXT,
        )
    return False


async def _reconcile_access_change(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user_id: int,
) -> None:
    """Promptly converge central supply after a durable access-class change."""
    supply = context.bot_data.get("supply")
    reconcile = getattr(supply, "reconcile", None)
    if not callable(reconcile):
        return
    try:
        await reconcile()
    except Exception:
        # Periodic reconciliation remains the correctness backstop. Access and
        # foreground quota state are already durable before this best-effort wake.
        LOGGER.exception("Failed to reconcile supply after access change user_id=%s", user_id)
