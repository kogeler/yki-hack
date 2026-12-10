"""Telegram command handlers."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import ContextTypes

from yki.bot.conversation import _cancel_pending_lesson_wait_task
from yki.bot.keyboards import (
    categories_keyboard,
    confirm_keyboard,
    grammar_note_level_keyboard,
    mode_keyboard,
    topics_keyboard,
    tts_speed_keyboard,
)
from yki.bot.middleware import ensure_user_allowed
from yki.core.models import GrammarNoteLevel, Mode, TTSSpeed
from yki.core.prefetch import SharedSupplyService
from yki.core.themes import ThemeCatalog
from yki.db.manager import DBManager
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.db.shared_inventory_repo import SharedInventoryRepo

LOGGER = logging.getLogger(__name__)
MODE_LABELS = {Mode.YKI: "YKI (стандартный)", Mode.REAL_LIFE: "Real life (разговорный)"}
MODE_NOT_SELECTED_LABEL = "не выбран"
AVAILABLE_COMMANDS: list[tuple[str, str]] = [
    ("/start", "перезапустить онбординг"),
    ("/mode", "выбрать режим YKI / Real life"),
    ("/topics", "выбрать темы"),
    ("/lesson", "начать новый урок"),
    ("/review", "повторить карточки за сегодня"),
    ("/review_day", "ревью новых карточек за день"),
    ("/review_week", "ревью новых карточек за 7 дней"),
    ("/review_month", "ревью новых карточек за 30 дней"),
    ("/review_all", "ревью всех карточек"),
    ("/tts_speed", "скорость озвучки: медленно/нормально/быстро"),
    ("/grammar_notes", "уровень грамматических заметок"),
    ("/stats", "показать прогресс"),
    ("/help", "пошаговый гид по интерфейсу"),
    ("/reset", "полностью удалить персональную базу и начать заново"),
    ("/stop_lesson", "завершить текущий урок"),
]


def _commands_overview_text() -> str:
    return "\n".join(f"{command} — {description}" for command, description in AVAILABLE_COMMANDS)


def _get_user_id(update: Update) -> int:
    return update.effective_user.id  # type: ignore[union-attr]


def _get_chat_id(update: Update) -> int:
    return update.effective_chat.id  # type: ignore[union-attr]


async def _get_repo(update: Update, db_manager: DBManager) -> UserRepo:
    user_id = _get_user_id(update)
    LOGGER.debug("Loading repo for user_id=%s", user_id)
    db = await db_manager.get_db(user_id)
    return UserRepo(db)


def _topics_status_text(selected_count: int) -> str:
    if selected_count <= 0:
        return "не выбраны"
    return f"{selected_count} выбрано"


def _mode_status_text(mode: Mode | None) -> str:
    if mode is None:
        return MODE_NOT_SELECTED_LABEL
    return MODE_LABELS[mode]


def _build_current_status_text(mode: Mode | None, selected_count: int) -> str:
    return (
        "📌 <b>Текущий статус</b>\n"
        f"• Режим: <b>{_mode_status_text(mode)}</b>\n"
        f"• Темы: <b>{_topics_status_text(selected_count)}</b>"
    )


def _build_next_step_text(
    mode: Mode | None,
    selected_count: int,
    *,
    incompatible_topics: int = 0,
) -> str:
    lines = ["➡️ <b>Что делать сейчас</b>"]
    if mode is None:
        lines.extend(
            [
                "• Сначала явно выберите режим обучения: /mode",
                "• Затем выберите хотя бы одну тему: /topics",
                "• После этого начните урок: /lesson",
            ]
        )
        return "\n".join(lines)
    if incompatible_topics > 0:
        lines.append(f"• После смены режима скрыто недоступных тем: <b>{incompatible_topics}</b>")
    if selected_count <= 0:
        lines.extend(
            [
                "• Выберите хотя бы одну тему: /topics",
                "• Если нужен другой режим, переключите его через /mode",
                "• После выбора тем начните урок: /lesson",
            ]
        )
    else:
        lines.extend(
            [
                "• Можно сразу начать урок: /lesson",
                "• Сменить режим: /mode",
                "• Изменить набор тем: /topics",
            ]
        )
    return "\n".join(lines)


def _build_topic_selection_text(
    mode: Mode, selected_count: int, *, incompatible_topics: int = 0
) -> str:
    lines = [
        "📚 <b>Выберите категории и темы</b>",
        f"Текущий режим: <b>{MODE_LABELS[mode]}</b>",
        f"Выбрано тем: <b>{selected_count}</b>",
    ]
    if incompatible_topics > 0:
        lines.append(
            f"Недоступные для этого режима темы автоматически скрыты: <b>{incompatible_topics}</b>"
        )
    lines.append("")
    lines.append("Сначала откройте категорию, затем отметьте нужные темы.")
    return "\n".join(lines)


def _build_category_selection_text(category, selected: set[str]) -> str:
    selected_in_category = sum(1 for topic in category.topics if topic.id in selected)
    lines = [
        f"📂 <b>{html.escape(category.name_ru)}</b>",
        "",
        "Нажимайте темы в кнопках ниже, чтобы включать и убирать их.",
        f"Выбрано в этой категории: <b>{selected_in_category}</b>",
        f"Выбрано всего: <b>{len(selected)}</b>",
        "",
        "<b>Темы в категории</b>",
    ]
    for topic in category.topics:
        prefix = "✅" if topic.id in selected else "▫️"
        lines.append(f"{prefix} [{html.escape(topic.cefr)}] {html.escape(topic.name_ru)}")
    return "\n".join(lines)


async def _load_compatible_topics(
    repo: UserRepo,
    catalog: ThemeCatalog,
    mode: Mode | None,
    *,
    persist_changes: bool,
) -> tuple[list[str], int]:
    stored_topics = await repo.get_topics()
    if mode is None:
        return stored_topics, 0
    compatible_topics = catalog.filter_topic_ids_for_mode(stored_topics, mode)
    incompatible_count = len(stored_topics) - len(compatible_topics)
    if persist_changes and incompatible_count > 0:
        await repo.set_topics(compatible_topics)
    return compatible_topics, incompatible_count


async def _send_mode_required_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    action_text: str,
) -> None:
    await context.bot.send_message(
        chat_id=_get_chat_id(update),
        text=(
            f"⚠️ Нельзя {action_text}, пока не выбран режим обучения.\n"
            "Сначала явно выберите режим: /mode"
        ),
    )


async def _refresh_supply_active_pairs(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user_id: int,
) -> None:
    supply: SharedSupplyService | None = context.bot_data.get("supply")
    if supply is None:
        return
    try:
        db_manager: DBManager = context.bot_data["db_manager"]
        catalog: ThemeCatalog = context.bot_data["catalog"]
        db = await db_manager.get_db(user_id, create=False)
        if db is not None:
            repo = UserRepo(db)
            mode = await repo.get_mode()
            if mode is not None:
                topic_ids = catalog.filter_topic_ids_for_mode(
                    await repo.get_topics(),
                    mode,
                )
                await _ensure_learning_pairs(
                    context,
                    mode=mode,
                    topic_ids=topic_ids,
                )
        await supply.reconcile()
    except Exception:
        LOGGER.exception("Failed to refresh active topic-mode pairs user_id=%s", user_id)


async def _ensure_learning_pairs(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    mode: Mode,
    topic_ids: list[str],
) -> None:
    """Create stable pair identities before selected settings can reference them."""
    if context.bot_data.get("supply") is None:
        return
    catalog: ThemeCatalog = context.bot_data["catalog"]
    shared: SharedInventoryRepo = context.bot_data["shared_inventory"]
    for topic_id in topic_ids:
        topic = catalog.get_topic(topic_id)
        if topic is None or mode.value not in topic.modes:
            raise ValueError(f"topic {topic_id!r} is unavailable for mode {mode.value!r}")
        await shared.ensure_learning_pair(
            topic_id=topic_id,
            mode=mode,
            cefr_level=topic.cefr,
        )


# /start
async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command — onboarding."""
    if not await ensure_user_allowed(update, context):
        return

    db_manager: DBManager = context.bot_data["db_manager"]
    catalog: ThemeCatalog = context.bot_data["catalog"]
    user_id = _get_user_id(update)
    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /start for user_id=%s chat_id=%s", user_id, chat_id)

    # Ensure user DB exists
    repo = await _get_repo(update, db_manager)
    mode = await repo.get_mode()
    topics, incompatible_topics = await _load_compatible_topics(
        repo,
        catalog,
        mode,
        persist_changes=False,
    )

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "🇫🇮 <b>Добро пожаловать в бот для изучения финского языка!</b>\n\n"
            "Я помогу вам изучать финский с нуля до уверенного бытового уровня.\n\n"
            f"{_build_current_status_text(mode, len(topics))}\n\n"
            f"{_build_next_step_text(mode, len(topics), incompatible_topics=incompatible_topics)}\n\n"
            "📋 <b>Доступные команды:</b>\n"
            f"{_commands_overview_text()}"
        ),
        parse_mode="HTML",
    )


# /help
async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help command."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /help for user_id=%s chat_id=%s", _get_user_id(update), chat_id)
    db_manager: DBManager = context.bot_data["db_manager"]
    catalog: ThemeCatalog = context.bot_data["catalog"]
    repo = await _get_repo(update, db_manager)
    mode = await repo.get_mode()
    topics, incompatible_topics = await _load_compatible_topics(
        repo,
        catalog,
        mode,
        persist_changes=False,
    )
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "📖 <b>Гид по использованию бота</b>\n\n"
            f"{_build_current_status_text(mode, len(topics))}\n\n"
            f"{_build_next_step_text(mode, len(topics), incompatible_topics=incompatible_topics)}\n\n"
            "🎯 <b>Как устроен урок</b>\n"
            "• INPUT: мини-диалог и перевод\n"
            "• NOTICING: грамматическая заметка, если она включена\n"
            "• RETRIEVAL: задание на воспроизведение\n"
            "• FEEDBACK: проверка ответа\n"
            "• SPACING: карточка уходит в интервальные повторения\n\n"
            "🔊 В карточке задания нажмите «Озвучить карточку», чтобы услышать финский блок примера\n"
            "⚙️ /tts_speed — настройте скорость озвучки (медленно/нормально/быстро)\n"
            "📝 /grammar_notes — выключите заметки или выберите стандартный/расширенный вид\n\n"
            "🔁 <b>Ежедневный ритм</b>\n"
            "• /review — быстрый ревью-режим за сегодня\n"
            "• /review_week, /review_month — расширенные окна ревью\n"
            "• /review_all — пройти всю историю карточек\n"
            "• /lesson — добавляйте новый материал\n"
            "• /stats — контролируйте прогресс\n\n"
            "🧭 <b>Если что-то не работает</b>\n"
            "• Не выбран режим: используйте /mode\n"
            "• Не выбраны темы: используйте /topics\n"
            "• Команда не распознана: проверьте список ниже\n"
            "• Нужно завершить текущий урок: /stop_lesson\n"
            "• Нужно полностью удалить персональную базу и начать заново: /reset\n\n"
            "📋 <b>Список команд</b>\n"
            f"{_commands_overview_text()}"
        ),
        parse_mode="HTML",
    )


# /mode
async def mode_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /mode command — show mode selection."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /mode for user_id=%s chat_id=%s", _get_user_id(update), chat_id)
    db_manager: DBManager = context.bot_data["db_manager"]
    repo = await _get_repo(update, db_manager)
    current = await repo.get_mode()
    catalog: ThemeCatalog = context.bot_data["catalog"]
    topics = await repo.get_topics()
    incompatible_topics = 0
    if current is not None:
        topics, incompatible_topics = await _load_compatible_topics(
            repo,
            catalog,
            current,
            persist_changes=False,
        )
    mode_change_note = ""
    if current is None and topics:
        mode_change_note = (
            "Сохранённые темы будут проверены на совместимость после выбора режима.\n"
        )
    elif topics or incompatible_topics:
        mode_change_note = "Недоступные темы будут автоматически убраны после смены режима.\n"

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"Текущий режим: <b>{_mode_status_text(current)}</b>\n"
            f"Темы: <b>{_topics_status_text(len(topics))}</b>\n"
            f"{mode_change_note}\n"
            "Выберите режим обучения:"
        ),
        reply_markup=mode_keyboard(),
        parse_mode="HTML",
    )


async def mode_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle mode selection callback."""
    if not await ensure_user_allowed(update, context):
        return

    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]

    data = query.data  # type: ignore[union-attr]
    if not data or not data.startswith("mode:"):
        LOGGER.warning("Ignoring mode callback with invalid data=%s", data)
        return

    mode_str = data.split(":", 1)[1]
    try:
        mode = Mode(mode_str)
    except ValueError:
        LOGGER.warning(
            "Unknown mode callback value user_id=%s data=%s",
            _get_user_id(update),
            data,
        )
        await query.edit_message_text(  # type: ignore[union-attr]
            "⚠️ Неизвестный режим. Выберите режим заново: /mode",
            parse_mode="HTML",
        )
        return

    db_manager: DBManager = context.bot_data["db_manager"]
    catalog: ThemeCatalog = context.bot_data["catalog"]
    repo = await _get_repo(update, db_manager)
    stored_topics = await repo.get_topics()
    compatible_topics = catalog.filter_topic_ids_for_mode(stored_topics, mode)
    incompatible_topics = len(stored_topics) - len(compatible_topics)
    await _ensure_learning_pairs(
        context,
        mode=mode,
        topic_ids=compatible_topics,
    )
    await repo.set_mode_and_topics(mode, compatible_topics)
    for key in ("topic_categories", "selected_topics", "current_category"):
        context.user_data.pop(key, None)  # type: ignore[union-attr]
    await _refresh_supply_active_pairs(context, user_id=_get_user_id(update))
    LOGGER.info("Mode updated: user_id=%s mode=%s", _get_user_id(update), mode.value)

    lines = [f"✅ Режим изменён на: <b>{MODE_LABELS[mode]}</b>"]
    if incompatible_topics > 0:
        lines.append(
            f"Темы, недоступные в этом режиме, автоматически убраны: <b>{incompatible_topics}</b>"
        )
    if compatible_topics:
        lines.append(f"Доступных выбранных тем осталось: <b>{len(compatible_topics)}</b>")
        lines.append("Можно начинать урок: /lesson")
    else:
        lines.append("Теперь выберите темы: /topics")
    await query.edit_message_text(  # type: ignore[union-attr]
        "\n\n".join(lines),
        parse_mode="HTML",
    )


# /tts_speed
async def tts_speed_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /tts_speed command — choose TTS playback speed."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /tts_speed for user_id=%s chat_id=%s", _get_user_id(update), chat_id)
    db_manager: DBManager = context.bot_data["db_manager"]
    repo = await _get_repo(update, db_manager)
    current = await repo.get_tts_speed()
    labels = {
        TTSSpeed.SLOW: "медленно",
        TTSSpeed.NORMAL: "нормально",
        TTSSpeed.FAST: "быстро",
    }

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "🔊 <b>Скорость озвучки карточек</b>\n\n"
            f"Текущая скорость: <b>{labels[current]}</b>\n"
            "Выберите новую скорость:"
        ),
        reply_markup=tts_speed_keyboard(current),
        parse_mode="HTML",
    )


async def tts_speed_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle TTS speed selection callback."""
    if not await ensure_user_allowed(update, context):
        return

    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    data = query.data or ""  # type: ignore[union-attr]
    if not data.startswith("tts_speed:"):
        LOGGER.warning("Ignoring tts_speed callback with invalid data=%s", data)
        return

    speed_raw = data.split(":", 1)[1]
    try:
        speed = TTSSpeed(speed_raw)
    except ValueError:
        LOGGER.warning(
            "Unknown tts_speed callback value user_id=%s data=%s",
            _get_user_id(update),
            data,
        )
        await query.edit_message_text(  # type: ignore[union-attr]
            "⚠️ Неизвестная скорость. Выберите скорость заново: /tts_speed",
            parse_mode="HTML",
        )
        return

    db_manager: DBManager = context.bot_data["db_manager"]
    repo = await _get_repo(update, db_manager)
    await repo.set_tts_speed(speed)
    LOGGER.info("TTS speed updated: user_id=%s speed=%s", _get_user_id(update), speed.value)
    labels = {
        TTSSpeed.SLOW: "медленно",
        TTSSpeed.NORMAL: "нормально",
        TTSSpeed.FAST: "быстро",
    }
    await query.edit_message_text(  # type: ignore[union-attr]
        f"✅ Скорость озвучки изменена: <b>{labels[speed]}</b>",
        parse_mode="HTML",
    )


# /grammar_notes
async def grammar_notes_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /grammar_notes — choose the grammar-note detail level."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    db_manager: DBManager = context.bot_data["db_manager"]
    repo = await _get_repo(update, db_manager)
    current = await repo.get_grammar_note_level()
    labels = {
        GrammarNoteLevel.OFF: "выключены",
        GrammarNoteLevel.STANDARD: "стандартные",
        GrammarNoteLevel.ADVANCED: "расширенные",
    }
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "📝 <b>Грамматические заметки</b>\n\n"
            f"Текущий уровень: <b>{labels[current]}</b>\n"
            "Выберите, сколько деталей показывать в карточке:"
        ),
        reply_markup=grammar_note_level_keyboard(current),
        parse_mode="HTML",
    )


async def grammar_notes_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Persist a grammar-note level selected from the inline keyboard."""
    if not await ensure_user_allowed(update, context):
        return

    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    data = query.data or ""  # type: ignore[union-attr]
    if not data.startswith("grammar_notes:"):
        LOGGER.warning("Ignoring grammar_notes callback with invalid data=%s", data)
        return
    try:
        level = GrammarNoteLevel(data.split(":", 1)[1])
    except ValueError:
        LOGGER.warning(
            "Unknown grammar_notes callback value user_id=%s data=%s",
            _get_user_id(update),
            data,
        )
        await query.edit_message_text(  # type: ignore[union-attr]
            "⚠️ Неизвестный уровень. Выберите его заново: /grammar_notes",
            parse_mode="HTML",
        )
        return

    db_manager: DBManager = context.bot_data["db_manager"]
    repo = await _get_repo(update, db_manager)
    await repo.set_grammar_note_level(level)
    labels = {
        GrammarNoteLevel.OFF: "выключены",
        GrammarNoteLevel.STANDARD: "стандартные",
        GrammarNoteLevel.ADVANCED: "расширенные",
    }
    LOGGER.info(
        "Grammar-note level updated: user_id=%s level=%s",
        _get_user_id(update),
        level.value,
    )
    await query.edit_message_text(  # type: ignore[union-attr]
        f"✅ Грамматические заметки: <b>{labels[level]}</b>",
        parse_mode="HTML",
    )


# /topics
async def topics_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /topics command — show category selection."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /topics for user_id=%s chat_id=%s", _get_user_id(update), chat_id)
    db_manager: DBManager = context.bot_data["db_manager"]
    catalog: ThemeCatalog = context.bot_data["catalog"]
    repo = await _get_repo(update, db_manager)
    mode = await repo.get_mode()
    if mode is None:
        LOGGER.debug(
            "Topics handler blocked user_id=%s reason=mode_not_selected", _get_user_id(update)
        )
        await _send_mode_required_message(update, context, action_text="выбрать темы")
        return
    compatible_topics, incompatible_topics = await _load_compatible_topics(
        repo,
        catalog,
        mode,
        persist_changes=True,
    )
    selected = set(compatible_topics)

    categories = catalog.get_topics_for_mode(mode)
    context.user_data["topic_categories"] = categories  # type: ignore[index]
    context.user_data["selected_topics"] = selected  # type: ignore[index]
    LOGGER.debug(
        "Topics loaded for user_id=%s mode=%s categories=%d selected=%d",
        _get_user_id(update),
        mode.value,
        len(categories),
        len(selected),
    )

    await context.bot.send_message(
        chat_id=chat_id,
        text=_build_topic_selection_text(
            mode,
            len(selected),
            incompatible_topics=incompatible_topics,
        ),
        reply_markup=categories_keyboard(categories, selected=selected),
        parse_mode="HTML",
    )


async def topics_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle topic/category selection callbacks."""
    if not await ensure_user_allowed(update, context):
        return

    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    data = query.data  # type: ignore[union-attr]
    if not data:
        LOGGER.warning("Ignoring topics callback with empty data")
        return
    LOGGER.debug("Processing topics callback user_id=%s data=%s", _get_user_id(update), data)

    db_manager: DBManager = context.bot_data["db_manager"]
    catalog: ThemeCatalog = context.bot_data["catalog"]
    repo = await _get_repo(update, db_manager)
    current_mode = await repo.get_mode()
    if current_mode is None:
        await query.edit_message_text(  # type: ignore[union-attr]
            "⚠️ Сначала явно выберите режим обучения: /mode",
            parse_mode="HTML",
        )
        return

    categories = catalog.get_topics_for_mode(current_mode)
    allowed_topic_ids = catalog.topic_ids_for_mode(current_mode)
    cached_selected = context.user_data.get("selected_topics")  # type: ignore[union-attr]
    if isinstance(cached_selected, (set, list, tuple)):
        selected = {
            topic_id
            for topic_id in cached_selected
            if isinstance(topic_id, str) and topic_id in allowed_topic_ids
        }
    else:
        selected = set(catalog.filter_topic_ids_for_mode(await repo.get_topics(), current_mode))
    context.user_data["topic_categories"] = categories  # type: ignore[index]
    context.user_data["selected_topics"] = selected  # type: ignore[index]

    if data.startswith("cat_page:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            LOGGER.warning(
                "Invalid category page callback user_id=%s data=%s",
                _get_user_id(update),
                data,
            )
            await query.edit_message_text(  # type: ignore[union-attr]
                "⚠️ Некорректная страница. Откройте /topics заново.",
                parse_mode="HTML",
            )
            return
        await query.edit_message_reply_markup(  # type: ignore[union-attr]
            reply_markup=categories_keyboard(categories, page=page, selected=selected),
        )

    elif data.startswith("cat:"):
        cat_id = data.split(":", 1)[1]
        category = next((c for c in categories if c.id == cat_id), None)
        if category:
            context.user_data["current_category"] = category  # type: ignore[index]
            LOGGER.debug(
                "Category opened user_id=%s category=%s topics=%d",
                _get_user_id(update),
                cat_id,
                len(category.topics),
            )
            await query.edit_message_text(  # type: ignore[union-attr]
                _build_category_selection_text(category, selected),
                reply_markup=topics_keyboard(category, selected),
                parse_mode="HTML",
            )
        else:
            LOGGER.warning(
                "Category not found in callback user_id=%s category=%s",
                _get_user_id(update),
                cat_id,
            )
            await query.edit_message_text(  # type: ignore[union-attr]
                "⚠️ Эта категория недоступна в текущем режиме. Откройте /topics заново.",
                parse_mode="HTML",
            )

    elif data.startswith("topic:"):
        topic_id = data.split(":", 1)[1]
        category = next(
            (
                category
                for category in categories
                if any(topic.id == topic_id for topic in category.topics)
            ),
            None,
        )
        if topic_id not in allowed_topic_ids or category is None:
            LOGGER.warning(
                "Topic unavailable in callback user_id=%s mode=%s topic_id=%s",
                _get_user_id(update),
                current_mode.value,
                topic_id,
            )
            await query.edit_message_text(  # type: ignore[union-attr]
                "⚠️ Эта тема недоступна в текущем режиме. Откройте /topics заново.",
                parse_mode="HTML",
            )
            return
        if topic_id in selected:
            selected.discard(topic_id)
        else:
            selected.add(topic_id)
        context.user_data["selected_topics"] = selected  # type: ignore[index]
        context.user_data["current_category"] = category  # type: ignore[index]
        LOGGER.debug(
            "Topic toggled user_id=%s topic_id=%s selected_count=%d",
            _get_user_id(update),
            topic_id,
            len(selected),
        )

        await query.edit_message_text(  # type: ignore[union-attr]
            _build_category_selection_text(category, selected),
            reply_markup=topics_keyboard(category, selected),
            parse_mode="HTML",
        )

    elif data == "back_to_cats":
        await query.edit_message_text(  # type: ignore[union-attr]
            _build_topic_selection_text(current_mode, len(selected)),
            reply_markup=categories_keyboard(categories, selected=selected),
            parse_mode="HTML",
        )

    elif data == "topics_done":
        if not selected:
            await query.edit_message_text(  # type: ignore[union-attr]
                "⚠️ Сначала выберите хотя бы одну тему.\n\n"
                + _build_topic_selection_text(current_mode, 0),
                reply_markup=categories_keyboard(categories, selected=selected),
                parse_mode="HTML",
            )
            return
        selected_topics = sorted(selected)
        await _ensure_learning_pairs(
            context,
            mode=current_mode,
            topic_ids=selected_topics,
        )
        await repo.set_topics(selected_topics)
        await _refresh_supply_active_pairs(context, user_id=_get_user_id(update))
        LOGGER.info("Topics saved user_id=%s count=%d", _get_user_id(update), len(selected))
        await query.edit_message_text(  # type: ignore[union-attr]
            f"✅ Сохранено тем: <b>{len(selected)}</b>\n"
            f"Режим: <b>{_mode_status_text(current_mode)}</b>\n\n"
            "Можно начинать урок: /lesson",
            parse_mode="HTML",
        )


# /stats
async def stats_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /stats command."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /stats for user_id=%s chat_id=%s", _get_user_id(update), chat_id)
    db_manager: DBManager = context.bot_data["db_manager"]
    repo = await _get_repo(update, db_manager)
    stats = await repo.get_learning_stats(now=datetime.now(timezone.utc))
    mode = await repo.get_mode()
    topics = await repo.get_topics()

    accuracy = (
        f"{stats.units_correct / stats.units_completed * 100:.0f}%"
        if stats.units_completed > 0
        else "—"
    )

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"📊 <b>Ваша статистика:</b>\n\n"
            f"Режим: {_mode_status_text(mode)}\n"
            f"Выбрано тем: {len(topics)}\n"
            f"Слов начато: {stats.lemmas_introduced}\n"
            f"Форм введено: {stats.forms_introduced}\n"
            f"Форм освоено: {stats.forms_acquired}\n"
            f"Стабильных форм: {stats.forms_stable}\n"
            f"Сессий начато: {stats.sessions}\n"
            f"Заданий выполнено: {stats.units_completed}\n"
            f"Точность: {accuracy}\n"
            f"На повторение сейчас: {stats.forms_due}"
        ),
        parse_mode="HTML",
    )


# /reset
async def reset_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /reset command — ask for confirmation for personal DB deletion."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    LOGGER.debug("Handling /reset for user_id=%s chat_id=%s", _get_user_id(update), chat_id)
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "⚠️ <b>Подтвердите удаление персональной базы</b>\n\n"
            "Будет сделано:\n"
            "• сначала будут отозваны ваши запросы на общий контент;\n"
            "• удалится весь локальный прогресс по словам и их формам;\n"
            "• удалится история сессий;\n"
            "• удалится активная сессия;\n"
            "• удалятся настройки пользователя;\n"
            "• удалятся ссылки на уже архивированные Codex-треды обратной связи;\n"
            "• незавершённая очистка Codex будет явно указана в результате;\n"
            "• удалится персональный TTS-аудиокэш.\n\n"
            "Не будет удалено:\n"
            "• shared_pool.sqlite со стабильным общим инвентарём;\n"
            "• служебные append-only LLM-трейсы, хранимые для диагностики;\n"
            "• общий контент и прогресс других пользователей.\n\n"
            "После подтверждения файл вашей SQLite-базы будет удалён целиком."
        ),
        reply_markup=confirm_keyboard("reset"),
        parse_mode="HTML",
    )


def _clear_runtime_session_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.clear()  # type: ignore[union-attr]


async def _clear_feedback_thread_state(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user_id: int,
) -> bool:
    """Clear archived Codex feedback rows and retain unfinished rows for retry."""
    llm = context.bot_data.get("llm")
    clear_user_thread_state = getattr(llm, "clear_user_thread_state", None)
    provider_cleanup_complete: bool | None = None
    if callable(clear_user_thread_state):
        try:
            cleanup = await clear_user_thread_state(user_id)
            provider_cleanup_complete = bool(getattr(cleanup, "complete", False))
            if not provider_cleanup_complete:
                LOGGER.error(
                    "Provider thread cleanup incomplete user_id=%s result=%r",
                    user_id,
                    cleanup,
                )
        except Exception:
            provider_cleanup_complete = False
            LOGGER.exception(
                "Failed to clear provider thread state during reset user_id=%s",
                user_id,
            )

    # A deployment may be reset after switching away from Codex. The active LLM
    # then cannot archive an unfinished Codex thread, but the service registry can
    # still delete rows whose successful archival is already durable. Any row
    # left behind is the fail-closed retry handle for a later reset under Codex.
    service_repo: ServiceRepo | None = context.bot_data.get("service_repo")
    if service_repo is None:
        return provider_cleanup_complete is not False
    try:
        await service_repo.delete_archived_llm_provider_feedback_attempts(
            "codex",
            user_id=user_id,
        )
        remaining = await service_repo.list_llm_provider_thread_attempts(
            "codex",
            user_id=user_id,
        )
    except Exception:
        LOGGER.exception(
            "Failed to reconcile Codex feedback attempt rows during reset user_id=%s",
            user_id,
        )
        return False
    if remaining:
        LOGGER.error(
            "Codex feedback attempt cleanup remains incomplete user_id=%s rows=%d",
            user_id,
            len(remaining),
        )
        return False
    return True


async def reset_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle personal DB deletion confirmation callback."""
    if not await ensure_user_allowed(update, context):
        return

    query = update.callback_query
    await query.answer()  # type: ignore[union-attr]
    data = query.data  # type: ignore[union-attr]

    if data == "confirm:reset":
        user_id = _get_user_id(update)
        db_manager: DBManager = context.bot_data["db_manager"]
        await _cancel_pending_lesson_wait_task(context)
        supply: SharedSupplyService | None = context.bot_data.get("supply")
        if supply is not None:
            if await supply.clear_user(user_id) is not True:
                raise RuntimeError(
                    "shared supply did not confirm user withdrawal and database deletion"
                )
        else:
            await db_manager.delete_user(user_id)
        _clear_runtime_session_state(context)
        provider_cleanup_failed = not await _clear_feedback_thread_state(
            context,
            user_id=user_id,
        )
        if supply is not None:
            try:
                await supply.reconcile()
            except Exception:
                LOGGER.exception("Failed to reconcile supply after reset user_id=%s", user_id)
        tts = context.bot_data.get("tts")
        clear_user_cache = getattr(tts, "clear_user_cache", None)
        tts_cache_cleanup_failed = False
        if callable(clear_user_cache):
            try:
                await clear_user_cache(user_id)
            except Exception:
                tts_cache_cleanup_failed = True
                LOGGER.exception("Failed to clear TTS cache during reset user_id=%s", user_id)
        LOGGER.warning("User DB reset completed user_id=%s", user_id)
        cleanup_failures = []
        if provider_cleanup_failed:
            cleanup_failures.append("очистку ссылок на Codex-треды не удалось завершить")
        if tts_cache_cleanup_failed:
            cleanup_failures.append("TTS-аудиокэш не удалось очистить")
        if cleanup_failures:
            result_text = (
                "⚠️ Персональная база удалена, но часть очистки не завершена:\n• "
                + "\n• ".join(cleanup_failures)
                + ".\nМожно безопасно повторить /reset, чтобы повторить очистку.\n"
                "Общий shared pool не затронут."
            )
        else:
            result_text = (
                "✅ Персональная база удалена, а ссылки на Codex-треды "
                "обратной связи очищены.\n"
                "Можно начать заново: /start\n"
                "Общий shared pool не затронут."
            )
        await query.edit_message_text(  # type: ignore[union-attr]
            result_text,
            parse_mode="HTML",
        )
    elif data == "cancel:reset":
        LOGGER.debug("Reset cancelled user_id=%s", _get_user_id(update))
        await query.edit_message_text(  # type: ignore[union-attr]
            "Отменено.",
            parse_mode="HTML",
        )


async def unknown_command_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle any unsupported command and show command guide."""
    if not await ensure_user_allowed(update, context):
        return

    chat_id = _get_chat_id(update)
    raw_command = (
        update.message.text.strip()  # type: ignore[union-attr]
        if update.message and update.message.text
        else ""
    )
    LOGGER.info("Unknown command user_id=%s command=%s", _get_user_id(update), raw_command)

    escaped = html.escape(raw_command) if raw_command else "—"
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"⚠️ Неизвестная команда: <code>{escaped}</code>\n\n"
            "Используйте одну из доступных команд:\n"
            f"{_commands_overview_text()}\n\n"
            "Для подробного гида: /help"
        ),
        parse_mode="HTML",
    )
