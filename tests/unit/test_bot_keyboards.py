"""Unit tests for Telegram keyboard builders."""

from __future__ import annotations

from yki.bot.keyboards import (
    categories_keyboard,
    grammar_note_level_keyboard,
    topics_keyboard,
)
from yki.core.models import GrammarNoteLevel
from yki.core.themes import Category, Topic


def test_topics_keyboard_wraps_long_labels_and_keeps_cefr_visible():
    category = Category(
        id="official",
        name_ru="Официальные вопросы",
        topics=[
            Topic(
                id="official.social_service_navigation",
                name_ru="Навигация по социальным и муниципальным сервисам",
                cefr="B1",
            )
        ],
    )

    markup = topics_keyboard(category, selected=set())

    button = markup.inline_keyboard[0][0]
    assert button.text.startswith("[B1] ")
    assert "\n" in button.text


def test_topics_keyboard_marks_selected_topic():
    category = Category(
        id="greetings",
        name_ru="Приветствия",
        topics=[Topic(id="greetings.basic_hello", name_ru="Базовые приветствия", cefr="A1")],
    )

    markup = topics_keyboard(category, selected={"greetings.basic_hello"})

    button = markup.inline_keyboard[0][0]
    assert button.text.startswith("✅ [A1] ")


def test_categories_keyboard_marks_category_with_selected_topics():
    categories = [
        Category(
            id="greetings",
            name_ru="Приветствия",
            topics=[Topic(id="greetings.basic_hello", name_ru="Базовые приветствия", cefr="A1")],
        ),
        Category(
            id="food",
            name_ru="Еда",
            topics=[Topic(id="food.meals", name_ru="Приемы пищи", cefr="A1")],
        ),
    ]

    markup = categories_keyboard(categories, selected={"food.meals"})

    assert markup.inline_keyboard[0][0].text == "Приветствия (1)"
    assert markup.inline_keyboard[1][0].text == "✅ Еда (1/1)"


def test_grammar_note_keyboard_exposes_all_levels_and_marks_current():
    markup = grammar_note_level_keyboard(GrammarNoteLevel.ADVANCED)

    assert [row[0].callback_data for row in markup.inline_keyboard] == [
        "grammar_notes:off",
        "grammar_notes:standard",
        "grammar_notes:advanced",
    ]
    assert markup.inline_keyboard[2][0].text.startswith("✅ ")
