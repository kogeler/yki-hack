"""ConversationHandler for /lesson and /review learning flows."""

from __future__ import annotations

import asyncio
import html
import logging
import math
import re
import secrets
import sys
from contextlib import suppress
from datetime import datetime, timezone
from time import monotonic
from typing import Any

from telegram import Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from yki.audio.tts import OpenAITTSService
from yki.bot.keyboards import retrieval_keyboard, session_stop_keyboard
from yki.bot.middleware import (
    ACCESS_DENIED_USER_DATA_KEY,
    UNTRUSTED_USER_DATA_KEY,
    ensure_user_allowed,
)
from yki.core.models import ReviewWindow
from yki.core.session import SessionOrchestrator, SessionState
from yki.core.themes import ThemeCatalog
from yki.db.manager import DBManager
from yki.db.repo import UserRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.defaults import (
    DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
    DEFAULT_REASONING_EFFORT,
)
from yki.llm.client import LLMClient
from yki.llm.schemas import LearningUnitOutput

# Conversation states
AWAITING_ANSWER = 1
LOGGER = logging.getLogger(__name__)
REVIEW_WINDOW_BY_COMMAND: dict[str, ReviewWindow] = {
    "/review": ReviewWindow.DAY,
    "/review_day": ReviewWindow.DAY,
    "/review_week": ReviewWindow.WEEK,
    "/review_month": ReviewWindow.MONTH,
    "/review_all": ReviewWindow.ALL,
}
REVIEW_WINDOW_LABELS: dict[ReviewWindow, str] = {
    ReviewWindow.DAY: "за сегодня",
    ReviewWindow.WEEK: "за 7 дней",
    ReviewWindow.MONTH: "за 30 дней",
    ReviewWindow.ALL: "за всё время",
}
GENERATION_PROGRESS_FRAMES: tuple[str, ...] = (
    "⏳ Подготавливаю карточку",
    "⏳ Подготавливаю карточку.",
    "⏳ Подготавливаю карточку..",
    "⏳ Подготавливаю карточку...",
)
GENERATION_PROGRESS_INTERVAL_SEC = 0.7
PREFETCH_WAIT_LOG_INTERVAL_SEC = 10.0
SESSION_ACTIVITY_CHECK_INTERVAL_SEC = 1.0
LESSON_WAIT_POLL_INTERVAL_SEC = 0.35
LESSON_WAIT_TASK_KEY = "_lesson_wait_task"
LESSON_WAIT_SESSION_ID_KEY = "_lesson_wait_session_id"
LESSON_WAIT_REMINDER_TEXT = (
    "⏳ Карточка ещё готовится. Я пришлю её сюда, как только она будет готова."
)
NO_ACTIVE_SESSION_TEXT = (
    "ℹ️ Сейчас нет активного урока.\n\n"
    "Используйте /start для первоначальной настройки или /lesson, чтобы начать урок.\n"
    "Все доступные команды: /help"
)
TELEGRAM_TEXT_LIMIT = 4096
TTS_SPEAKER_LABEL_RE = re.compile(r"^\s*(?:[A-Za-zА-Яа-яЁё0-9]{1,3})\s*[:：]\s*(?P<text>.+)$")


def _build_session_orchestrator(
    *,
    repo: UserRepo,
    llm: LLMClient,
    catalog: ThemeCatalog,
    shared_inventory: SharedInventoryRepo,
    user_id: int,
    effort: str = DEFAULT_REASONING_EFFORT,
    feedback_max_tokens: int = DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
    untrusted_generation_limit_24h: int | None = None,
) -> SessionOrchestrator:
    """Construct the session service used by Telegram and live acceptance."""
    return SessionOrchestrator(
        repo=repo,
        llm=llm,
        catalog=catalog,
        shared=shared_inventory,
        user_id=user_id,
        effort=effort,
        feedback_max_tokens=feedback_max_tokens,
        untrusted_generation_limit_24h=untrusted_generation_limit_24h,
    )


async def _get_orchestrator(context: ContextTypes.DEFAULT_TYPE) -> SessionOrchestrator:
    db_manager: DBManager = context.bot_data["db_manager"]
    user_id = context.user_data.get("_user_id")  # type: ignore[union-attr]
    if not isinstance(user_id, int) or user_id <= 0:
        raise RuntimeError("session user_id is unavailable")
    LOGGER.debug("Creating orchestrator for user_id=%s", user_id)
    db = await db_manager.get_db(user_id)
    shared_inventory = context.bot_data["shared_inventory"]
    repo = UserRepo(db)
    runtime_restricted = _runtime_generation_quota_enabled(context) is True
    # The middleware commits the current class before orchestration. Combining
    # runtime and durable state with OR keeps this boundary fail-closed if a
    # stale/missing process-local marker is ever observed.
    is_untrusted = runtime_restricted or await repo.is_generation_quota_enabled()
    generation_limit = None
    if is_untrusted:
        generation_limit = context.bot_data["untrusted_generation_limit_24h"]
        if not isinstance(generation_limit, int) or generation_limit < 1:
            raise RuntimeError("untrusted generation limit is unavailable")
    return _build_session_orchestrator(
        repo=repo,
        llm=context.bot_data["llm"],
        catalog=context.bot_data["catalog"],
        shared_inventory=shared_inventory,
        user_id=user_id,
        effort=context.bot_data.get("effort", DEFAULT_REASONING_EFFORT),
        feedback_max_tokens=context.bot_data.get(
            "feedback_max_tokens", DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS
        ),
        untrusted_generation_limit_24h=generation_limit,
    )


# --- /lesson entry ---


async def session_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle /lesson command — begin a learning session."""
    if not await ensure_user_allowed(update, context):
        return ConversationHandler.END

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    user_id = update.effective_user.id  # type: ignore[union-attr]
    LOGGER.info("Session start requested user_id=%s chat_id=%s", user_id, chat_id)
    context.user_data["_user_id"] = user_id  # type: ignore[index]

    db_manager: DBManager = context.bot_data["db_manager"]
    db = await db_manager.get_db(user_id)
    repo = UserRepo(db)
    catalog: ThemeCatalog = context.bot_data["catalog"]

    restored = await _hydrate_active_session(update, context, notify_user=True)
    if restored is not None:
        _, restored_state, _ = restored
        await _send_lesson_topic_banner(
            context,
            chat_id=chat_id,
            state=restored_state,
        )
        if restored_state.current_unit is not None:
            return await _show_unit(update, context, restored_state.current_unit)
        return await _generate_and_show_unit(update, context)

    mode = await repo.get_mode()
    if mode is None:
        LOGGER.debug("Session start aborted user_id=%s reason=mode_not_selected", user_id)
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "⚠️ Нельзя начать урок, пока не выбран режим обучения.\n"
                "Сначала явно выберите режим: /mode"
            ),
        )
        return ConversationHandler.END
    stored_topics = await repo.get_topics()
    topics = catalog.filter_topic_ids_for_mode(stored_topics, mode)
    if not topics:
        LOGGER.debug("Session start aborted user_id=%s reason=no_compatible_topics", user_id)
        await repo.set_topics([])
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Для текущего режима не выбраны темы. Откройте /topics.",
        )
        return ConversationHandler.END
    if len(topics) != len(stored_topics):
        await repo.set_topics(topics)
    topic_id = secrets.choice(topics)
    orchestrator = await _get_orchestrator(context)
    LOGGER.debug(
        "Session state init user_id=%s mode=%s topic_id=%s selected_topics=%d",
        user_id,
        mode.value,
        topic_id,
        len(topics),
    )

    state = await orchestrator.start_session(topic_id, mode)
    context.user_data["session_state"] = state  # type: ignore[index]
    context.user_data["orchestrator"] = orchestrator  # type: ignore[index]
    await _send_lesson_topic_banner(
        context,
        chat_id=chat_id,
        state=state,
    )

    return await _generate_and_show_unit(update, context)


# --- /review entry ---


async def review_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle /review command — begin a review-only session."""
    if not await ensure_user_allowed(update, context):
        return ConversationHandler.END

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    user_id = update.effective_user.id  # type: ignore[union-attr]
    LOGGER.info("Review start requested user_id=%s chat_id=%s", user_id, chat_id)
    context.user_data["_user_id"] = user_id  # type: ignore[index]

    restored = await _hydrate_active_session(update, context, notify_user=True)
    if restored is not None:
        _, restored_state, was_rehydrated = restored
        if was_rehydrated:
            await _send_lesson_topic_banner(
                context,
                chat_id=chat_id,
                state=restored_state,
            )
        if restored_state.current_unit is not None:
            return await _show_unit(update, context, restored_state.current_unit)
        return await _generate_and_show_unit(update, context)

    db_manager: DBManager = context.bot_data["db_manager"]
    db = await db_manager.get_db(user_id)
    repo = UserRepo(db)
    mode = await repo.get_mode()
    if mode is None:
        LOGGER.debug("Review start aborted user_id=%s reason=mode_not_selected", user_id)
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "⚠️ Нельзя начать повторение, пока не выбран режим обучения.\n"
                "Сначала явно выберите режим: /mode"
            ),
        )
        return ConversationHandler.END
    review_window = _resolve_review_window(update)

    orchestrator = await _get_orchestrator(context)
    state = await orchestrator.start_review_session(mode, review_window=review_window)

    if state is None:
        LOGGER.debug(
            "Review start finished user_id=%s reason=no_cards window=%s",
            user_id,
            review_window.value,
        )
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"✅ Нет карточек для повторения {REVIEW_WINDOW_LABELS[review_window]}.\n"
                "Начните новый урок: /lesson"
            ),
        )
        return ConversationHandler.END

    context.user_data["session_state"] = state  # type: ignore[index]
    context.user_data["orchestrator"] = orchestrator  # type: ignore[index]

    return await _generate_and_show_unit(update, context)


# --- Internal helpers ---


async def _hydrate_active_session(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    notify_user: bool,
) -> tuple[SessionOrchestrator, SessionState, bool] | None:
    orchestrator: SessionOrchestrator | None = context.user_data.get("orchestrator")  # type: ignore[union-attr]
    state: SessionState | None = context.user_data.get("session_state")  # type: ignore[union-attr]
    if orchestrator is not None and state is not None:
        orchestrator = await _orchestrator_for_current_access(context, orchestrator)
        return orchestrator, state, False

    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None:
        return None

    context.user_data["_user_id"] = user.id  # type: ignore[index]
    orchestrator = await _get_orchestrator(context)
    state = await orchestrator.restore_active_session()
    if state is None:
        return None

    context.user_data["orchestrator"] = orchestrator  # type: ignore[index]
    context.user_data["session_state"] = state  # type: ignore[index]
    if notify_user:
        await context.bot.send_message(
            chat_id=chat.id,
            text=(
                "↩️ Восстановил незавершённую сессию.\n"
                "🟢 <b>Сессия активна</b>: продолжаем с последнего шага."
            ),
            parse_mode="HTML",
        )
    return orchestrator, state, True


async def _orchestrator_for_current_access(
    context: ContextTypes.DEFAULT_TYPE,
    orchestrator: SessionOrchestrator,
) -> SessionOrchestrator:
    """Return an orchestrator aligned with the latest middleware classification."""
    current = context.user_data.get("orchestrator")  # type: ignore[union-attr]
    current_untrusted = _runtime_generation_quota_enabled(context)
    # No runtime marker means no Telegram access check has run in this process.
    # Keep the already durable-aware instance instead of rebuilding it on every
    # waiter poll while incorrectly treating an absent marker as trusted.
    if current_untrusted is None:
        return current if isinstance(current, SessionOrchestrator) else orchestrator
    if (
        isinstance(current, SessionOrchestrator)
        and current.generation_quota_enabled == current_untrusted
    ):
        return current
    if orchestrator.generation_quota_enabled == current_untrusted:
        return orchestrator
    replacement = await _get_orchestrator(context)
    context.user_data["orchestrator"] = replacement  # type: ignore[index]
    return replacement


def _runtime_generation_quota_enabled(
    context: ContextTypes.DEFAULT_TYPE,
) -> bool | None:
    """Return an explicit process-local access class, or ``None`` if unobserved."""
    if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
        return True
    marker = context.user_data.get(UNTRUSTED_USER_DATA_KEY)  # type: ignore[union-attr]
    return marker if type(marker) is bool else None


async def _send_lesson_topic_banner(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    chat_id: int,
    state: SessionState,
) -> None:
    if state.is_review or not state.topic_id:
        return
    catalog: ThemeCatalog = context.bot_data["catalog"]
    topic = catalog.get_topic(state.topic_id)
    if topic is None:
        topic_name = state.topic_id
        level = "—"
    else:
        topic_name = topic.name_ru
        level = topic.cefr
    await _send_html_message(
        context,
        chat_id=chat_id,
        text=(
            f"🎯 <b>Тема урока:</b> {html.escape(topic_name)}\n"
            f"📚 <b>Уровень:</b> {html.escape(level)}"
        ),
    )


async def _send_html_message(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    chat_id: int,
    text: str,
    reply_markup: Any = None,
) -> bool:
    """Send every HTML chunk while the latest access decision still permits it."""
    chunks = list(_split_telegram_text(text))
    for index, chunk in enumerate(chunks):
        user_data = getattr(context, "user_data", {})
        if user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:
            return False
        await context.bot.send_message(
            chat_id=chat_id,
            text=chunk,
            reply_markup=reply_markup if index == len(chunks) - 1 else None,
            parse_mode="HTML",
        )
        if user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:
            return False
    return True


def _split_telegram_text(text: str, limit: int = TELEGRAM_TEXT_LIMIT) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        boundary = _telegram_text_boundary(remaining, limit)
        chunk = remaining[:boundary].rstrip()
        if not chunk:
            boundary = limit
            chunk = remaining[:boundary]
        chunks.append(chunk)
        remaining = remaining[boundary:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _telegram_text_boundary(text: str, limit: int) -> int:
    limit = min(limit, len(text))
    candidates: list[int] = []
    for separator in ("\n\n", "\n", " "):
        index = text.rfind(separator, 0, limit + 1)
        if index > 0:
            candidates.append(index + len(separator))
    candidates.append(limit)

    for candidate in sorted(set(candidates), reverse=True):
        boundary = _rewind_from_partial_html_token(text, candidate)
        boundary = _rewind_from_unclosed_html_tag(text, boundary)
        if boundary > 0:
            return boundary
    return limit


def _rewind_from_partial_html_token(text: str, boundary: int) -> int:
    last_amp = text.rfind("&", 0, boundary)
    last_semicolon = text.rfind(";", 0, boundary)
    if last_amp > last_semicolon:
        boundary = last_amp

    last_lt = text.rfind("<", 0, boundary)
    last_gt = text.rfind(">", 0, boundary)
    if last_lt > last_gt:
        boundary = last_lt

    return boundary


_HTML_TAG_RE = re.compile(r"<(/?)([a-zA-Z][^\s>]*)(?:\s[^>]*)?>")


def _rewind_from_unclosed_html_tag(text: str, boundary: int) -> int:
    """Rewind the boundary to before the outermost tag left open in text[:boundary]."""
    open_tag_starts: list[int] = []
    for match in _HTML_TAG_RE.finditer(text, 0, boundary):
        if match.group(1):
            if open_tag_starts:
                open_tag_starts.pop()
        else:
            open_tag_starts.append(match.start())
    if open_tag_starts:
        return open_tag_starts[0]
    return boundary


async def _generate_and_show_unit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Select one scheduler unit, or enter the neutral no-ready waiter."""
    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    orchestrator: SessionOrchestrator = context.user_data["orchestrator"]  # type: ignore[index]
    state: SessionState = context.user_data["session_state"]  # type: ignore[index]
    user_id = context.user_data.get("_user_id")  # type: ignore[union-attr]
    await orchestrator.reconcile_active_state(state)

    # A restored review session may already be exhausted (e.g., after restart
    # between last answer and explicit completion message). End it gracefully.
    if state.is_review and not orchestrator.has_more_review_cards(state):
        LOGGER.info(
            "Review session exhausted before generation user_id=%s session_id=%s",
            user_id,
            state.session_id,
        )
        result = await orchestrator.finish_session(state)
        context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
        context.user_data.pop("session_state", None)  # type: ignore[union-attr]
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"📊 <b>Повторение завершено!</b>\n\n"
                f"Проверено карточек: {result['units_completed']}\n"
                f"Правильных: {result['units_correct']}"
            ),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    if not isinstance(user_id, int):
        return await _drop_inconsistent_session(
            update=update,
            context=context,
            orchestrator=orchestrator,
            state=state,
            exc=RuntimeError("missing user_id for session flow"),
            reason="session user_id unavailable",
        )
    try:
        unit = await orchestrator.activate_next_scheduled_unit(state)
    except (ValueError, RuntimeError) as exc:
        return await _drop_inconsistent_session(
            update=update,
            context=context,
            orchestrator=orchestrator,
            state=state,
            exc=exc,
            reason="scheduler activation failed",
        )
    await _send_generation_limit_notice(
        context=context,
        chat_id=chat_id,
        state=state,
    )
    if unit is not None:
        return await _show_unit(update, context, unit)
    if state.generation_limited_until is not None and not state.waiting_demands:
        await _cancel_pending_lesson_wait_task(context)
        await orchestrator.finish_session(state)
        context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
        context.user_data.pop("session_state", None)  # type: ignore[union-attr]
        return ConversationHandler.END
    await _ensure_lesson_wait_task(
        context=context,
        chat_id=chat_id,
        user_id=user_id,
        orchestrator=orchestrator,
        state=state,
    )
    return AWAITING_ANSWER


def _generation_limit_text(state: SessionState) -> str:
    """Explain the rolling-window limit without exposing internal scheduler terms."""
    retry_at = state.generation_limited_until
    if retry_at is None:
        raise ValueError("generation limit notice requires a retry timestamp")
    checked_at = state.generation_limit_checked_at or datetime.now(timezone.utc)
    remaining_minutes = max(1, math.ceil((retry_at - checked_at).total_seconds() / 60))
    hours, minutes = divmod(remaining_minutes, 60)
    if hours and minutes:
        remaining = f"{hours} ч {minutes} мин"
    elif hours:
        remaining = f"{hours} ч"
    else:
        remaining = f"{minutes} мин"
    return (
        "🚦 Генерация новых карточек временно ограничена. "
        "Уже готовые карточки и режим повторения остаются доступны. "
        f"Ограничение снимется через {remaining}."
    )


def _take_generation_limit_notice(state: SessionState) -> str | None:
    """Return one notice per blocked stable trigger in the current session."""
    if state.generation_limited_until is None:
        return None
    blocked = set(state.generation_limited_trigger_keys)
    if blocked and blocked <= state.generation_limit_notified_trigger_keys:
        return None
    state.generation_limit_notified_trigger_keys.update(blocked)
    return _generation_limit_text(state)


async def _send_generation_limit_notice(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    state: SessionState,
) -> bool:
    """Send one limit notice and keep it retryable after delivery failure."""
    notified_before = set(state.generation_limit_notified_trigger_keys)
    notice = _take_generation_limit_notice(state)
    if notice is None:
        return False
    try:
        await context.bot.send_message(chat_id=chat_id, text=notice)
    except BaseException:
        state.generation_limit_notified_trigger_keys.clear()
        state.generation_limit_notified_trigger_keys.update(notified_before)
        raise
    return True


async def _show_unit(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    unit: LearningUnitOutput,
) -> int:
    """Display an already-generated unit."""
    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    orchestrator: SessionOrchestrator = context.user_data["orchestrator"]  # type: ignore[index]
    state: SessionState = context.user_data["session_state"]  # type: ignore[index]
    await _show_unit_in_chat(
        context=context,
        chat_id=chat_id,
        orchestrator=orchestrator,
        state=state,
        unit=unit,
    )
    return AWAITING_ANSWER


async def _show_unit_in_chat(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    orchestrator: SessionOrchestrator,
    state: SessionState,
    unit: LearningUnitOutput,
) -> None:
    """Display the complete unit, then confirm its presentation exactly once."""
    LOGGER.debug(
        "Showing unit user_id=%s topic=%s lemma=%s form_focus=%s exercise=%s",
        context.user_data.get("_user_id"),  # type: ignore[union-attr]
        state.topic_id,
        unit.target_lemma,
        unit.form_focus,
        unit.exercise_type,
    )

    if state.is_review or state.current_unit_is_review:
        # In review mode, do not reveal the card before the first answer attempt.
        delivered = await _send_html_message(
            context,
            chat_id=chat_id,
            text=orchestrator.format_review_prompt(unit),
            reply_markup=session_stop_keyboard(),
        )
        if not delivered:
            return
    else:
        # INPUT phase
        delivered = await _send_html_message(
            context,
            chat_id=chat_id,
            text=orchestrator.format_input_phase(unit),
        )
        if not delivered:
            return

        # NOTICING phase
        grammar_note_level = await orchestrator.get_grammar_note_level()
        noticing_text = orchestrator.format_noticing_phase(unit, grammar_note_level)
        if noticing_text is not None:
            delivered = await _send_html_message(
                context,
                chat_id=chat_id,
                text=noticing_text,
            )
            if not delivered:
                return

        # RETRIEVAL phase — wait for answer
        delivered = await _send_html_message(
            context,
            chat_id=chat_id,
            text=orchestrator.format_retrieval_phase(unit),
            reply_markup=retrieval_keyboard(),
        )
        if not delivered:
            return
    await orchestrator.confirm_current_presentation(state)


async def session_tts_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Generate or reuse cached card audio and send it to the learner."""
    if not await ensure_user_allowed(update, context):
        return ConversationHandler.END

    query = update.callback_query
    await query.answer("Готовлю аудио...")  # type: ignore[union-attr]

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    user_id = update.effective_user.id  # type: ignore[union-attr]
    hydrated = await _hydrate_active_session(update, context, notify_user=False)
    if hydrated is None:
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Озвучка доступна только для текущего задания.",
        )
        return AWAITING_ANSWER
    _, state, _ = hydrated
    if state.current_unit is None:
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Озвучка доступна только для текущего задания.",
        )
        return AWAITING_ANSWER

    tts: OpenAITTSService | None = context.bot_data.get("tts")
    if tts is None:
        LOGGER.error("TTS service is not configured user_id=%s", user_id)
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Сервис озвучки сейчас недоступен.",
        )
        return AWAITING_ANSWER

    db_manager: DBManager = context.bot_data["db_manager"]
    db = await db_manager.get_db(user_id)
    repo = UserRepo(db)
    speed = await repo.get_tts_speed()
    content_fi = _tts_content_from_unit(state.current_unit)

    try:
        audio = await tts.get_or_create_card_audio(
            user_id=user_id,
            mode=state.mode,
            content_fi=content_fi,
            speed=speed,
        )
    except Exception:
        LOGGER.exception(
            "TTS generation failed user_id=%s mode=%s speed=%s content_len=%d",
            user_id,
            state.mode.value,
            speed.value,
            len(content_fi),
        )
        await context.bot.send_message(
            chat_id=chat_id,
            text="⚠️ Не удалось создать аудио. Попробуйте ещё раз.",
        )
        return AWAITING_ANSWER

    await context.bot.send_voice(chat_id=chat_id, voice=audio)
    return AWAITING_ANSWER


async def session_stop_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Finish current session from inline button."""
    if not await ensure_user_allowed(update, context):
        return ConversationHandler.END

    query = update.callback_query
    await query.answer("Завершаю сессию...")  # type: ignore[union-attr]
    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    user_id = update.effective_user.id  # type: ignore[union-attr]
    context.user_data["_user_id"] = user_id  # type: ignore[index]

    hydrated = await _hydrate_active_session(update, context, notify_user=False)
    if hydrated is None:
        await _cancel_pending_lesson_wait_task(context)
        await context.bot.send_message(
            chat_id=chat_id,
            text="ℹ️ Активной сессии нет.",
        )
        return ConversationHandler.END
    orchestrator, state, _ = hydrated

    await _cancel_pending_lesson_wait_task(context)
    result = await orchestrator.finish_session(state)
    context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
    context.user_data.pop("session_state", None)  # type: ignore[union-attr]
    with suppress(Exception):
        await query.edit_message_reply_markup(reply_markup=None)  # type: ignore[union-attr]
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"📊 <b>Сессия завершена!</b>\n\n"
            f"Выполнено заданий: {result['units_completed']}\n"
            f"Правильных: {result['units_correct']}"
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def answer_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the learner's answer to the exercise."""
    if not await ensure_user_allowed(update, context):
        return ConversationHandler.END

    if update.message is None or update.message.text is None:
        LOGGER.debug("answer_handler: ignoring update without message text")
        return AWAITING_ANSWER

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    learner_answer = update.message.text.strip()
    LOGGER.debug(
        "Answer received user_id=%s chat_id=%s answer_len=%d",
        update.effective_user.id,  # type: ignore[union-attr]
        chat_id,
        len(learner_answer),
    )

    hydrated = await _hydrate_active_session(update, context, notify_user=True)
    if hydrated is None:
        LOGGER.debug(
            "Plain text received without active session user_id=%s chat_id=%s",
            update.effective_user.id,  # type: ignore[union-attr]
            chat_id,
        )
        await context.bot.send_message(
            chat_id=chat_id,
            text=NO_ACTIVE_SESSION_TEXT,
        )
        return ConversationHandler.END
    orchestrator, state, was_rehydrated = hydrated
    if was_rehydrated:
        await _send_lesson_topic_banner(
            context,
            chat_id=chat_id,
            state=state,
        )
    await orchestrator.reconcile_active_state(state)
    try:
        if state.current_unit is None:
            if _has_pending_lesson_wait_task(context, session_id=state.session_id):
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=LESSON_WAIT_REMINDER_TEXT,
                )
                return AWAITING_ANSWER
            return await _generate_and_show_unit(update, context)

        if (
            state.current_decision is not None
            and not state.current_decision.presentation_confirmed
        ):
            return await _show_unit(update, context, state.current_unit)

        feedback = await orchestrator.evaluate_answer(state, learner_answer)
        review_unit = state.current_unit_is_review
        if feedback.is_correct:
            await orchestrator.complete_unit(state, was_correct=True)
            if state.is_review:
                await _send_html_message(
                    context,
                    chat_id=chat_id,
                    text=orchestrator.format_feedback(feedback),
                )
                if not orchestrator.has_more_review_cards(state):
                    result = await orchestrator.finish_session(state)
                    context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
                    context.user_data.pop("session_state", None)  # type: ignore[union-attr]
                    await _send_html_message(
                        context,
                        chat_id=chat_id,
                        text=(
                            f"📊 <b>Повторение завершено!</b>\n\n"
                            f"Проверено карточек: {result['units_completed']}\n"
                            f"Правильных: {result['units_correct']}"
                        ),
                    )
                    return ConversationHandler.END
            LOGGER.debug(
                "Answer correct user_id=%s review=%s completed=%d",
                update.effective_user.id,  # type: ignore[union-attr]
                review_unit,
                state.units_completed,
            )
            return await _generate_and_show_unit(update, context)

        await orchestrator.complete_unit(state, was_correct=False)
        LOGGER.debug(
            "Answer incorrect user_id=%s review=%s kept_for_retry=true",
            update.effective_user.id,  # type: ignore[union-attr]
            review_unit,
        )
        await _send_html_message(
            context,
            chat_id=chat_id,
            text=(
                orchestrator.format_review_retry(feedback)
                if review_unit
                else orchestrator.format_feedback(feedback)
            ),
        )
        if state.current_unit is not None:
            await _send_html_message(
                context,
                chat_id=chat_id,
                text=(
                    orchestrator.format_review_prompt(state.current_unit)
                    if review_unit
                    else orchestrator.format_retrieval_phase(state.current_unit)
                ),
                reply_markup=(session_stop_keyboard() if review_unit else retrieval_keyboard()),
            )
        return AWAITING_ANSWER
    except (ValueError, RuntimeError) as exc:
        return await _drop_inconsistent_session(
            update=update,
            context=context,
            orchestrator=orchestrator,
            state=state,
            exc=exc,
            reason="answer handling failed",
        )


async def stop_lesson_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle /stop_lesson during a session."""
    if not await ensure_user_allowed(update, context):
        return ConversationHandler.END

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    await _cancel_pending_lesson_wait_task(context)

    orchestrator = context.user_data.get("orchestrator")  # type: ignore[union-attr]
    state = context.user_data.get("session_state")  # type: ignore[union-attr]
    if orchestrator is None or state is None:
        hydrated = await _hydrate_active_session(update, context, notify_user=False)
        if hydrated is not None:
            orchestrator, state, _ = hydrated

    completion_text = "Текущая сессия завершена."
    if orchestrator and state:
        await orchestrator.finish_session(state)
        context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
        context.user_data.pop("session_state", None)  # type: ignore[union-attr]
        LOGGER.info(
            "Session stopped user_id=%s completed=%d correct=%d",
            update.effective_user.id,  # type: ignore[union-attr]
            state.units_completed,
            state.units_correct,
        )
        completion_text = "Повторение завершено." if state.is_review else "Текущий урок завершен."
    else:
        LOGGER.debug(
            "Stop lesson called without active session user_id=%s",
            update.effective_user.id,  # type: ignore[union-attr]
        )

    await context.bot.send_message(
        chat_id=chat_id,
        text=completion_text,
    )
    return ConversationHandler.END


def build_session_conversation() -> ConversationHandler:
    """Build the ConversationHandler for /lesson and /review."""
    return ConversationHandler(
        entry_points=[
            CommandHandler("lesson", session_start),
            CommandHandler("session", session_start),
            CommandHandler("learn", session_start),
            CommandHandler("review", review_start),
            CommandHandler("review_day", review_start),
            CommandHandler("review_week", review_start),
            CommandHandler("review_month", review_start),
            CommandHandler("review_all", review_start),
        ],
        states={
            AWAITING_ANSWER: [
                CallbackQueryHandler(session_tts_callback, pattern=r"^session:tts$"),
                CallbackQueryHandler(session_stop_callback, pattern=r"^session:stop$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, answer_handler),
            ],
        },
        fallbacks=[
            CommandHandler("stop_lesson", stop_lesson_handler),
            CommandHandler("cancel", stop_lesson_handler),
            CommandHandler("lesson", session_start),
            CommandHandler("session", session_start),
            CommandHandler("learn", session_start),
            CommandHandler("review", review_start),
            CommandHandler("review_day", review_start),
            CommandHandler("review_week", review_start),
            CommandHandler("review_month", review_start),
            CommandHandler("review_all", review_start),
        ],
    )


def _resolve_review_window(update: Update) -> ReviewWindow:
    text = update.message.text.strip() if update.message and update.message.text else ""  # type: ignore[union-attr]
    command = text.split(maxsplit=1)[0].split("@", maxsplit=1)[0].lower() if text else ""
    return REVIEW_WINDOW_BY_COMMAND.get(command, ReviewWindow.DAY)


async def _drop_inconsistent_session(
    *,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    orchestrator: SessionOrchestrator,
    state: SessionState,
    exc: Exception,
    reason: str,
) -> int:
    chat = update.effective_chat
    user_id = context.user_data.get("_user_id")  # type: ignore[union-attr]
    LOGGER.exception(
        "Dropping inconsistent session user_id=%s session_id=%s reason=%s",
        user_id,
        state.session_id,
        reason,
        exc_info=exc,
    )
    with suppress(Exception):
        await _cancel_pending_lesson_wait_task(context)
        await orchestrator.drop_active_session(state)
    context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
    context.user_data.pop("session_state", None)  # type: ignore[union-attr]
    if chat is not None:
        with suppress(Exception):
            await context.bot.send_message(
                chat_id=chat.id,
                text=(
                    "⚠️ Активная сессия оказалась в неконсистентном состоянии и была "
                    "автоматически сброшена.\n"
                    "Начните заново: /lesson"
                ),
                parse_mode="HTML",
            )
    return ConversationHandler.END


def _tts_content_from_unit(unit: LearningUnitOutput) -> str:
    dialogue = _normalize_dialogue_for_tts(unit.dialogue_fi)
    target_phrase = unit.target_phrase_fi.strip()
    if dialogue and target_phrase and target_phrase not in dialogue:
        return f"{dialogue}\n\n{target_phrase}"
    if dialogue:
        return dialogue
    return target_phrase


def _normalize_dialogue_for_tts(dialogue: str) -> str:
    lines: list[str] = []
    for raw_line in dialogue.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = line.lstrip("—-• ").strip()
        match = TTS_SPEAKER_LABEL_RE.match(line)
        if match:
            line = match.group("text").strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _has_pending_lesson_wait_task(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    session_id: int,
) -> bool:
    task = context.user_data.get(LESSON_WAIT_TASK_KEY)  # type: ignore[union-attr]
    task_session_id = context.user_data.get(LESSON_WAIT_SESSION_ID_KEY)  # type: ignore[union-attr]
    return isinstance(task, asyncio.Task) and not task.done() and task_session_id == session_id


async def _cancel_pending_lesson_wait_task(context: ContextTypes.DEFAULT_TYPE) -> None:
    task = context.user_data.pop(LESSON_WAIT_TASK_KEY, None)  # type: ignore[union-attr]
    context.user_data.pop(LESSON_WAIT_SESSION_ID_KEY, None)  # type: ignore[union-attr]
    if not isinstance(task, asyncio.Task) or task.done():
        return
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def _ensure_lesson_wait_task(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_id: int,
    orchestrator: SessionOrchestrator,
    state: SessionState,
) -> None:
    if _has_pending_lesson_wait_task(context, session_id=state.session_id):
        return

    await _cancel_pending_lesson_wait_task(context)
    progress_message = await context.bot.send_message(
        chat_id=chat_id,
        text=GENERATION_PROGRESS_FRAMES[0],
    )
    task = asyncio.create_task(
        _wait_and_show_lesson_unit(
            context=context,
            chat_id=chat_id,
            user_id=user_id,
            session_id=state.session_id,
            orchestrator=orchestrator,
            state=state,
            progress_message=progress_message,
        ),
        name=f"lesson-wait:{user_id}:{state.session_id}",
    )
    context.user_data[LESSON_WAIT_TASK_KEY] = task  # type: ignore[index]
    context.user_data[LESSON_WAIT_SESSION_ID_KEY] = state.session_id  # type: ignore[index]
    task.add_done_callback(lambda done: _on_lesson_wait_task_done(context, done))


def _on_lesson_wait_task_done(
    context: ContextTypes.DEFAULT_TYPE,
    done: asyncio.Task[None],
) -> None:
    current = context.user_data.get(LESSON_WAIT_TASK_KEY)  # type: ignore[union-attr]
    if current is done:
        context.user_data.pop(LESSON_WAIT_TASK_KEY, None)  # type: ignore[union-attr]
        context.user_data.pop(LESSON_WAIT_SESSION_ID_KEY, None)  # type: ignore[union-attr]
    if done.cancelled():
        return
    exc = done.exception()
    if exc is not None:
        LOGGER.exception("Lesson wait task failed", exc_info=exc)


async def _wait_and_show_lesson_unit(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_id: int,
    session_id: int,
    orchestrator: SessionOrchestrator,
    state: SessionState,
    progress_message,
) -> None:
    progress_task: asyncio.Task[None] | None = asyncio.create_task(
        _animate_generation_progress(progress_message)
    )
    wait_started_at = monotonic()
    last_wait_log_at = wait_started_at
    last_activity_check_at = wait_started_at - SESSION_ACTIVITY_CHECK_INTERVAL_SEC
    try:
        while True:
            if _application_is_stopping(context):
                return
            if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
                LOGGER.info(
                    "Stopping lesson wait task for denied user user_id=%s session_id=%s",
                    user_id,
                    session_id,
                )
                return
            # The waiter runs concurrently with Telegram handlers. A handle or
            # selector change may switch the user's class while it is polling;
            # never let the captured pre-change orchestrator enqueue new demand.
            previous_quota_class = orchestrator.generation_quota_enabled
            orchestrator = await _orchestrator_for_current_access(context, orchestrator)
            access_class_changed = orchestrator.generation_quota_enabled != previous_quota_class
            if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
                return
            now = monotonic()
            if (
                access_class_changed
                or now - last_activity_check_at >= SESSION_ACTIVITY_CHECK_INTERVAL_SEC
            ):
                if not await _active_session_matches(
                    context,
                    user_id=user_id,
                    session_id=session_id,
                ):
                    LOGGER.info(
                        "Stopping lesson wait task for inactive session user_id=%s session_id=%s",
                        user_id,
                        session_id,
                    )
                    return
                last_activity_check_at = now
            if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
                return
            if access_class_changed:
                # The old class may have written intent that the forwarder must
                # now discard. Re-run the durable decision boundary immediately
                # so the new class either admits/rejects that exact miss or uses
                # content that became ready during the transition.
                prefetched_unit = await orchestrator.activate_next_scheduled_unit(state)
                if await _finish_waiter_activation(
                    context=context,
                    chat_id=chat_id,
                    orchestrator=orchestrator,
                    state=state,
                    unit=prefetched_unit,
                ):
                    return
                await asyncio.sleep(LESSON_WAIT_POLL_INTERVAL_SEC)
                continue
            if await orchestrator.has_ready_scheduled_unit(state):
                if not await _active_session_matches(
                    context,
                    user_id=user_id,
                    session_id=session_id,
                ):
                    return
                if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
                    return
                orchestrator = await _orchestrator_for_current_access(context, orchestrator)
                if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
                    return
                prefetched_unit = await orchestrator.activate_next_scheduled_unit(state)
                if not await _finish_waiter_activation(
                    context=context,
                    chat_id=chat_id,
                    orchestrator=orchestrator,
                    state=state,
                    unit=prefetched_unit,
                ):
                    await asyncio.sleep(LESSON_WAIT_POLL_INTERVAL_SEC)
                    continue
                return
            if now - last_wait_log_at >= PREFETCH_WAIT_LOG_INTERVAL_SEC:
                LOGGER.debug(
                    "Waiting for scheduled inventory user_id=%s mode=%s topic=%s wait_sec=%.1f",
                    user_id,
                    state.mode.value,
                    state.topic_id,
                    now - wait_started_at,
                )
                last_wait_log_at = now
            await asyncio.sleep(LESSON_WAIT_POLL_INTERVAL_SEC)
    finally:
        await _finalize_progress_artifacts(
            progress_task=progress_task,
            progress_message=progress_message,
        )


async def _finish_waiter_activation(
    *,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    orchestrator: SessionOrchestrator,
    state: SessionState,
    unit: LearningUnitOutput | None,
) -> bool:
    """Handle one waiter activation; return whether the waiter must stop."""
    if context.user_data.get(ACCESS_DENIED_USER_DATA_KEY) is True:  # type: ignore[union-attr]
        return True
    await _send_generation_limit_notice(
        context=context,
        chat_id=chat_id,
        state=state,
    )
    if unit is not None:
        await _show_unit_in_chat(
            context=context,
            chat_id=chat_id,
            orchestrator=orchestrator,
            state=state,
            unit=unit,
        )
        return True
    if state.generation_limited_until is None or state.waiting_demands:
        return False
    await orchestrator.finish_session(state)
    if context.user_data.get("session_state") is state:  # type: ignore[union-attr]
        context.user_data.pop("orchestrator", None)  # type: ignore[union-attr]
        context.user_data.pop("session_state", None)  # type: ignore[union-attr]
    return True


async def _active_session_matches(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user_id: int,
    session_id: int,
) -> bool:
    db_manager: DBManager = context.bot_data["db_manager"]
    db = await db_manager.get_db(user_id, create=False)
    if db is None:
        return False
    repo = UserRepo(db)
    return await repo.session_is_open(session_id)


async def _animate_generation_progress(progress_message) -> None:
    frame_idx = 1
    while True:
        await asyncio.sleep(GENERATION_PROGRESS_INTERVAL_SEC)
        try:
            await progress_message.edit_text(
                GENERATION_PROGRESS_FRAMES[frame_idx % len(GENERATION_PROGRESS_FRAMES)]
            )
        except Exception:
            return
        frame_idx += 1


def _application_is_stopping(context: ContextTypes.DEFAULT_TYPE) -> bool:
    app = getattr(context, "application", None)
    if app is None:
        return False
    return not bool(getattr(app, "running", True))


async def _finalize_progress_artifacts(*, progress_task, progress_message) -> None:
    if progress_task is not None:
        progress_task.cancel()

    # During coroutine finalization Python injects GeneratorExit. In that path
    # we must not await cleanup operations, otherwise shutdown can emit
    # "coroutine ignored GeneratorExit" and loop-closed errors.
    if sys.exc_info()[0] is GeneratorExit:
        raise

    if progress_task is not None:
        with suppress(asyncio.CancelledError, RuntimeError):
            await progress_task
    with suppress(Exception):
        await progress_message.delete()
