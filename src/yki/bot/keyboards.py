"""Inline keyboard builders for Telegram bot."""

from __future__ import annotations

import textwrap

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from yki.core.models import GrammarNoteLevel, TTSSpeed
from yki.core.themes import Category

TOPIC_BUTTON_TEXT_WIDTH = 20
TOPIC_BUTTON_MAX_LINES = 3


def mode_keyboard() -> InlineKeyboardMarkup:
    """Build mode selection keyboard."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📚 YKI (стандартный финский)", callback_data="mode:yki")],
            [
                InlineKeyboardButton(
                    "💬 Real life (разговорный финский)", callback_data="mode:real_life"
                )
            ],
        ]
    )


def categories_keyboard(
    categories: list[Category],
    page: int = 0,
    page_size: int = 8,
    selected: set[str] | None = None,
) -> InlineKeyboardMarkup:
    """Build paginated category selection keyboard."""
    start = page * page_size
    end = start + page_size
    page_cats = categories[start:end]
    selected_ids = selected or set()

    buttons = []
    for cat in page_cats:
        count = len(cat.topics)
        selected_count = sum(1 for topic in cat.topics if topic.id in selected_ids)
        prefix = "✅ " if selected_count > 0 else ""
        suffix = f"({selected_count}/{count})" if selected_count > 0 else f"({count})"
        buttons.append(
            [
                InlineKeyboardButton(
                    f"{prefix}{cat.name_ru} {suffix}",
                    callback_data=f"cat:{cat.id}",
                )
            ]
        )

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Назад", callback_data=f"cat_page:{page - 1}"))
    if end < len(categories):
        nav_row.append(InlineKeyboardButton("Вперёд ➡️", callback_data=f"cat_page:{page + 1}"))
    if nav_row:
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton("✅ Готово", callback_data="topics_done")])
    return InlineKeyboardMarkup(buttons)


def _wrap_button_text(text: str, *, width: int, max_lines: int) -> str:
    wrapped = textwrap.wrap(
        text.strip(),
        width=width,
        break_long_words=False,
        break_on_hyphens=False,
    )
    if not wrapped:
        return ""
    if len(wrapped) <= max_lines:
        return "\n".join(wrapped)
    last_line = textwrap.shorten(
        " ".join(wrapped[max_lines - 1 :]),
        width=width,
        placeholder="...",
    )
    return "\n".join(wrapped[: max_lines - 1] + [last_line])


def topics_keyboard(category: Category, selected: set[str]) -> InlineKeyboardMarkup:
    """Build topic selection keyboard within a category."""
    buttons = []
    for topic in category.topics:
        check = "✅ " if topic.id in selected else ""
        wrapped_name = _wrap_button_text(
            topic.name_ru,
            width=TOPIC_BUTTON_TEXT_WIDTH,
            max_lines=TOPIC_BUTTON_MAX_LINES,
        )
        buttons.append(
            [
                InlineKeyboardButton(
                    f"{check}[{topic.cefr}] {wrapped_name}",
                    callback_data=f"topic:{topic.id}",
                )
            ]
        )
    buttons.append([InlineKeyboardButton("⬅️ К категориям", callback_data="back_to_cats")])
    return InlineKeyboardMarkup(buttons)


def confirm_keyboard(action: str = "reset") -> InlineKeyboardMarkup:
    """Build yes/no confirmation keyboard."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Да", callback_data=f"confirm:{action}"),
                InlineKeyboardButton("❌ Нет", callback_data=f"cancel:{action}"),
            ],
        ]
    )


def retrieval_keyboard() -> InlineKeyboardMarkup:
    """Keyboard shown with the exercise card."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔊 Озвучить карточку", callback_data="session:tts")],
            [InlineKeyboardButton("⏹ Завершить урок", callback_data="session:stop")],
        ]
    )


def session_stop_keyboard() -> InlineKeyboardMarkup:
    """Keyboard with a single stop-session action."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⏹ Завершить урок", callback_data="session:stop")],
        ]
    )


def tts_speed_keyboard(current_speed: TTSSpeed) -> InlineKeyboardMarkup:
    """Keyboard for selecting preferred TTS speed."""
    labels: list[tuple[TTSSpeed, str]] = [
        (TTSSpeed.SLOW, "🐢 Медленно"),
        (TTSSpeed.NORMAL, "🙂 Нормально"),
        (TTSSpeed.FAST, "⚡ Быстро"),
    ]
    buttons: list[list[InlineKeyboardButton]] = []
    for speed, label in labels:
        prefix = "✅ " if speed == current_speed else ""
        buttons.append(
            [
                InlineKeyboardButton(
                    f"{prefix}{label}",
                    callback_data=f"tts_speed:{speed.value}",
                )
            ]
        )
    return InlineKeyboardMarkup(buttons)


def grammar_note_level_keyboard(current_level: GrammarNoteLevel) -> InlineKeyboardMarkup:
    """Keyboard for selecting the learner-visible grammar-note detail level."""
    labels: list[tuple[GrammarNoteLevel, str]] = [
        (GrammarNoteLevel.OFF, "🔕 Выключены"),
        (GrammarNoteLevel.STANDARD, "📝 Стандартные"),
        (GrammarNoteLevel.ADVANCED, "📚 Расширенные"),
    ]
    buttons: list[list[InlineKeyboardButton]] = []
    for level, label in labels:
        prefix = "✅ " if level is current_level else ""
        buttons.append(
            [
                InlineKeyboardButton(
                    f"{prefix}{label}",
                    callback_data=f"grammar_notes:{level.value}",
                )
            ]
        )
    return InlineKeyboardMarkup(buttons)
