"""Integration tests for Telegram command flows using fakes.

These tests exercise the full flow through handlers with real SQLite
databases on tmp_path, but with FakeLLMClient and no network calls.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from yki.adapters.fake import FakeLLMClient
from yki.bot.handlers import (
    grammar_notes_callback,
    grammar_notes_handler,
    help_handler,
    mode_callback,
    mode_handler,
    reset_callback,
    reset_handler,
    start_handler,
    stats_handler,
    topics_callback,
    topics_handler,
    tts_speed_callback,
    tts_speed_handler,
    unknown_command_handler,
)
from yki.core.models import GrammarNoteLevel, Mode, TTSSpeed
from yki.core.themes import ThemeCatalog
from yki.db.manager import DBManager
from yki.db.repo import UserRepo
from yki.db.service_repo import ServiceRepo
from yki.defaults import (
    DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
    DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS,
)
from yki.llm.thread_scope import LLMThreadScope
from tests.learning_support import publish_lemma

THEMES_PATH = Path(__file__).resolve().parents[2] / "content" / "themes.toml"


class _FakeSupplyService:
    def __init__(self, *, clear_result: bool = True) -> None:
        self.clear_calls: list[int] = []
        self.refresh_calls: int = 0
        self.clear_result = clear_result
        self.db_manager: DBManager | None = None

    async def clear_user(self, user_id: int) -> bool:
        self.clear_calls.append(user_id)
        if self.clear_result and self.db_manager is not None:
            await self.db_manager.delete_user(user_id)
        return self.clear_result

    async def reconcile(self) -> None:
        self.refresh_calls += 1


class _FakeTTSService:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.clear_calls: list[int] = []
        self.error = error

    async def clear_user_cache(self, user_id: int) -> bool:
        self.clear_calls.append(user_id)
        if self.error is not None:
            raise self.error
        return True


class _FakeProviderCleanup:
    def __init__(self, *, complete: bool = True, error: Exception | None = None) -> None:
        self.clear_calls: list[int] = []
        self.complete = complete
        self.error = error

    async def clear_user_thread_state(self, user_id: int):
        self.clear_calls.append(user_id)
        if self.error is not None:
            raise self.error
        return MagicMock(complete=self.complete)


def _make_update(
    user_id: int = 111,
    chat_id: int = 111,
    callback_data: str | None = None,
    username: str | None = None,
):
    """Create a mock Telegram Update."""
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = username
    update.effective_chat.id = chat_id

    if callback_data:
        update.callback_query.data = callback_data
        update.callback_query.answer = AsyncMock()
        update.callback_query.edit_message_text = AsyncMock()
        update.callback_query.edit_message_reply_markup = AsyncMock()
    else:
        update.callback_query = None

    return update


def _make_context(
    db_manager: DBManager,
    allowed_ids: set[int] | None = None,
    allowed_usernames: set[str] | None = None,
    untrusted_ids: set[int] | None = None,
    untrusted_usernames: set[str] | None = None,
    catalog: ThemeCatalog | None = None,
    llm: object | None = None,
    service_repo: ServiceRepo | None = None,
    supply: _FakeSupplyService | None = None,
    tts: _FakeTTSService | None = None,
    shared_inventory=None,
):
    """Create a mock context with bot_data."""
    context = MagicMock()
    context.bot_data = {
        "db_manager": db_manager,
        "allowed_ids": allowed_ids if allowed_ids is not None else {111, 222},
        "allowed_usernames": allowed_usernames or set(),
        "untrusted_ids": untrusted_ids or set(),
        "untrusted_usernames": untrusted_usernames or set(),
        "untrusted_generation_limit_24h": 5,
        "catalog": catalog or ThemeCatalog.load(THEMES_PATH),
        "llm": llm or FakeLLMClient(),
        "effort": DEFAULT_REASONING_EFFORT,
        "feedback_max_tokens": DEFAULT_FEEDBACK_MAX_OUTPUT_TOKENS,
        "topic_seeds_max_tokens": DEFAULT_TOPIC_SEEDS_MAX_OUTPUT_TOKENS,
        "lemma_forms_max_tokens": DEFAULT_LEMMA_FORMS_MAX_OUTPUT_TOKENS,
        "shared_inventory": shared_inventory or AsyncMock(),
    }
    if supply is not None:
        supply.db_manager = db_manager
        context.bot_data["supply"] = supply
    if service_repo is not None:
        context.bot_data["service_repo"] = service_repo
    if tts is not None:
        context.bot_data["tts"] = tts
    context.user_data = {}
    context.bot.send_message = AsyncMock()
    return context


class TestStartCommand:
    async def test_allowed_user_gets_welcome(self, db_manager):
        update = _make_update(user_id=111)
        context = _make_context(db_manager)

        await start_handler(update, context)

        context.bot.send_message.assert_called_once()
        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Добро пожаловать" in text
        repo = UserRepo(await db_manager.get_db(111))
        assert await repo.is_telegram_access_allowed() is True
        assert await repo.is_generation_quota_enabled() is False

    async def test_disallowed_user_rejected(self, db_manager):
        update = _make_update(user_id=999)
        context = _make_context(db_manager)

        await start_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Доступ запрещён" in text
        assert await db_manager.get_db(999, create=False) is None

    async def test_user_is_allowed_by_case_insensitive_username(self, db_manager):
        update = _make_update(user_id=999, username="Mixed_User")
        context = _make_context(
            db_manager,
            allowed_ids=set(),
            allowed_usernames={"@mixed_user"},
        )

        await start_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Добро пожаловать" in text

    async def test_untrusted_user_list_grants_access_independently(self, db_manager):
        update = _make_update(user_id=333)
        context = _make_context(
            db_manager,
            allowed_ids=set(),
            untrusted_ids={333},
        )

        await start_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Добро пожаловать" in text
        assert context.user_data["_is_untrusted_user"] is True
        repo = UserRepo(await db_manager.get_db(333))
        assert await repo.is_telegram_access_allowed() is True
        assert await repo.is_generation_quota_enabled() is True

    async def test_start_creates_user_db(self, db_manager, settings):
        update = _make_update(user_id=111)
        context = _make_context(db_manager)

        await start_handler(update, context)
        assert (settings.db_dir / "111.sqlite").exists()

    async def test_start_points_new_user_to_topics_first(self, db_manager):
        update = _make_update(user_id=111)
        context = _make_context(db_manager)

        await start_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Сначала явно выберите режим обучения: /mode" in text
        assert "Можно сразу начать урок: /lesson" not in text

    async def test_start_points_configured_user_to_lesson(self, db_manager):
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.REAL_LIFE)
        await repo.set_topics(["food.meals"])

        update = _make_update(user_id=111)
        context = _make_context(db_manager)

        await start_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Можно сразу начать урок: /lesson" in text

    @pytest.mark.parametrize(
        "user_id,should_welcome",
        [
            (111, True),
            (222, True),
            (999, False),
        ],
    )
    async def test_allowlist_parametrized(self, db_manager, user_id, should_welcome):
        update = _make_update(user_id=user_id)
        context = _make_context(db_manager)

        await start_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        if should_welcome:
            assert "Добро пожаловать" in text
        else:
            assert "Доступ запрещён" in text


class TestHelpCommand:
    async def test_help_returns_russian_text(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)

        await help_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "/lesson" in text
        assert "/review" in text
        assert "/mode" in text
        assert "/tts_speed" in text
        assert "NOTICING: грамматическая заметка, если она включена" in text
        assert "/wipe_user" not in text


class TestUnknownCommand:
    async def test_unknown_command_shows_command_list(self, db_manager):
        update = _make_update()
        update.message = MagicMock()
        update.message.text = "/abracadabra"
        context = _make_context(db_manager)

        await unknown_command_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Неизвестная команда" in text
        assert "/help" in text
        assert "/mode" in text


class TestModeCommand:
    async def test_mode_shows_current(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)

        await mode_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "не выбран" in text

    async def test_mode_callback_changes_mode_and_prunes_unavailable_topics(self, db_manager):
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_topics(["greetings.formal_address"])

        update = _make_update(callback_data="mode:real_life")
        context = _make_context(db_manager)

        await mode_callback(update, context)

        assert await repo.get_mode() == Mode.REAL_LIFE
        assert await repo.get_topics() == []
        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "автоматически убраны" in edited_text
        assert "/topics" in edited_text

    async def test_mode_callback_discards_stale_topic_selection_state(self, db_manager):
        update = _make_update(callback_data="mode:real_life")
        context = _make_context(db_manager)
        context.user_data.update(
            {
                "topic_categories": [object()],
                "selected_topics": {"greetings.formal_address"},
                "current_category": object(),
                "unrelated": "preserved",
            }
        )

        await mode_callback(update, context)

        assert context.user_data == {
            "unrelated": "preserved",
            "_is_untrusted_user": False,
            "_access_username": None,
        }

    async def test_mode_callback_does_not_persist_mode_before_pair_identity_exists(
        self, db_manager
    ):
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.YKI)
        await repo.set_topics(["food.meals"])
        shared = AsyncMock()
        shared.ensure_learning_pair.side_effect = RuntimeError("shared DB unavailable")
        context = _make_context(
            db_manager,
            supply=_FakeSupplyService(),
            shared_inventory=shared,
        )
        update = _make_update(callback_data="mode:real_life")

        with pytest.raises(RuntimeError, match="shared DB unavailable"):
            await mode_callback(update, context)

        assert await repo.get_mode() == Mode.YKI
        assert await repo.get_topics() == ["food.meals"]

    async def test_mode_disallowed_user_rejected(self, db_manager, settings):
        update = _make_update(user_id=999)
        context = _make_context(db_manager, allowed_ids={111})

        await mode_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Доступ запрещён" in text
        assert not (settings.db_dir / "999.sqlite").exists()


class TestTTSSpeedCommand:
    async def test_tts_speed_shows_current_value(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)

        await tts_speed_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Скорость озвучки" in text
        assert "нормально" in text

    async def test_tts_speed_callback_changes_setting(self, db_manager):
        update = _make_update(callback_data="tts_speed:fast")
        context = _make_context(db_manager)
        await db_manager.get_db(111)

        await tts_speed_callback(update, context)

        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        assert await repo.get_tts_speed() == TTSSpeed.FAST

    async def test_tts_speed_callback_rejects_unknown_value(self, db_manager):
        update = _make_update(callback_data="tts_speed:warp")
        context = _make_context(db_manager)
        await db_manager.get_db(111)

        await tts_speed_callback(update, context)

        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "Неизвестная скорость" in edited_text


class TestGrammarNotesCommand:
    async def test_command_shows_standard_default(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)

        await grammar_notes_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Грамматические заметки" in text
        assert "стандартные" in text

    @pytest.mark.parametrize(
        ("level", "label"),
        [
            (GrammarNoteLevel.OFF, "выключены"),
            (GrammarNoteLevel.STANDARD, "стандартные"),
            (GrammarNoteLevel.ADVANCED, "расширенные"),
        ],
    )
    async def test_callback_changes_level(self, db_manager, level, label):
        update = _make_update(callback_data=f"grammar_notes:{level.value}")
        context = _make_context(db_manager)

        await grammar_notes_callback(update, context)

        repo = UserRepo(await db_manager.get_db(111))
        assert await repo.get_grammar_note_level() is level
        assert label in update.callback_query.edit_message_text.call_args.args[0]

    async def test_mid_session_selection_preserves_conversation_state(self, db_manager):
        context = _make_context(db_manager)
        orchestrator = object()
        session_state = object()
        context.user_data["orchestrator"] = orchestrator
        context.user_data["session_state"] = session_state

        await grammar_notes_handler(_make_update(), context)
        await grammar_notes_callback(
            _make_update(callback_data="grammar_notes:advanced"),
            context,
        )

        repo = UserRepo(await db_manager.get_db(111))
        assert await repo.get_grammar_note_level() is GrammarNoteLevel.ADVANCED
        assert context.user_data["orchestrator"] is orchestrator
        assert context.user_data["session_state"] is session_state

    async def test_denied_callback_does_not_create_or_mutate_user_setting(
        self,
        db_manager,
        settings,
    ):
        update = _make_update(user_id=999, callback_data="grammar_notes:advanced")
        context = _make_context(db_manager, allowed_ids={111})

        await grammar_notes_callback(update, context)

        update.callback_query.answer.assert_awaited_once_with(
            "Доступ запрещён.",
            show_alert=True,
        )
        assert not (settings.db_dir / "999.sqlite").exists()

    async def test_callback_rejects_unknown_level(self, db_manager):
        update = _make_update(callback_data="grammar_notes:maximal")
        context = _make_context(db_manager)

        await grammar_notes_callback(update, context)

        edited = update.callback_query.edit_message_text.call_args.args[0]
        assert "Неизвестный уровень" in edited


class TestTopicsCommand:
    async def test_topics_requires_explicit_mode(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)
        await db_manager.get_db(111)

        await topics_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "Сначала явно выберите режим" in text
        assert "/mode" in text

    async def test_topics_shows_categories(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)
        db = await db_manager.get_db(111)
        await UserRepo(db).set_mode(Mode.YKI)

        await topics_handler(update, context)

        assert context.bot.send_message.called
        text = context.bot.send_message.call_args.kwargs["text"]
        assert "категории" in text.lower() or "темы" in text.lower()

    async def test_topics_shows_selected_category_counts_in_keyboard(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.YKI)
        await repo.set_topics(["greetings.basic_hello"])

        await topics_handler(update, context)

        markup = context.bot.send_message.call_args.kwargs["reply_markup"]
        button_texts = [row[0].text for row in markup.inline_keyboard[:-1]]
        assert any(text.startswith("✅ ") for text in button_texts)

    async def test_topic_selection_toggle(self, db_manager):
        catalog = ThemeCatalog.load(THEMES_PATH)
        update = _make_update(callback_data="topic:greetings.basic_hello")
        context = _make_context(db_manager, catalog=catalog)
        db = await db_manager.get_db(111)
        await UserRepo(db).set_mode(Mode.YKI)
        context.user_data["selected_topics"] = set()
        context.user_data["topic_categories"] = catalog.get_topics_for_mode(Mode.YKI)

        # Find category containing the topic
        for cat in catalog.categories:
            for t in cat.topics:
                if t.id == "greetings.basic_hello":
                    context.user_data["current_category"] = cat
                    break

        await topics_callback(update, context)

        assert "greetings.basic_hello" in context.user_data["selected_topics"]

    async def test_topic_callback_rejects_topic_unavailable_in_current_mode(self, db_manager):
        update = _make_update(callback_data="topic:greetings.formal_address")
        context = _make_context(db_manager)
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.REAL_LIFE)
        context.user_data["selected_topics"] = {"greetings.formal_address"}

        await topics_callback(update, context)

        assert context.user_data["selected_topics"] == set()
        assert await repo.get_topics() == []
        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "недоступна в текущем режиме" in edited_text

    async def test_topics_done_filters_forged_or_stale_incompatible_selection(self, db_manager):
        update = _make_update(callback_data="topics_done")
        context = _make_context(db_manager)
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.REAL_LIFE)
        context.user_data["selected_topics"] = {
            "food.meals",
            "greetings.formal_address",
            "not.a.catalog.topic",
        }

        await topics_callback(update, context)

        assert await repo.get_topics() == ["food.meals"]
        assert context.user_data["selected_topics"] == {"food.meals"}

    async def test_topic_callback_rehydrates_selection_after_runtime_state_loss(self, db_manager):
        update = _make_update(callback_data="back_to_cats")
        context = _make_context(db_manager)
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.YKI)
        await repo.set_topics(["greetings.basic_hello"])

        await topics_callback(update, context)

        assert context.user_data["selected_topics"] == {"greetings.basic_hello"}

    async def test_topics_done_saves(self, db_manager):
        update = _make_update(callback_data="topics_done")
        supply = _FakeSupplyService()
        context = _make_context(db_manager, supply=supply)
        context.user_data["selected_topics"] = {"greetings.basic_hello", "food.meals"}
        db = await db_manager.get_db(111)
        await UserRepo(db).set_mode(Mode.YKI)

        await topics_callback(update, context)

        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        topics = await repo.get_topics()
        assert "greetings.basic_hello" in topics
        assert "food.meals" in topics
        # This test opens an unclassified DB without application startup, so
        # middleware first converges fail-closed access and the command then
        # reconciles its topic mutation.
        assert supply.refresh_calls == 2

    async def test_mode_callback_refreshes_active_topic_pairs(self, db_manager):
        supply = _FakeSupplyService()
        update = _make_update(callback_data="mode:yki")
        context = _make_context(db_manager, supply=supply)
        await db_manager.get_db(111)

        await mode_callback(update, context)

        assert supply.refresh_calls == 2

    async def test_topics_done_rejects_empty_selection(self, db_manager):
        update = _make_update(callback_data="topics_done")
        context = _make_context(db_manager)
        catalog = context.bot_data["catalog"]
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.YKI)
        mode = await repo.get_mode()
        assert mode is not None
        context.user_data["selected_topics"] = set()
        context.user_data["topic_categories"] = catalog.get_topics_for_mode(mode)

        await topics_callback(update, context)

        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "Сначала выберите хотя бы одну тему" in edited_text
        assert await repo.get_topics() == []

    async def test_open_category_shows_full_topic_names_in_message_text(self, db_manager):
        catalog = ThemeCatalog.load(THEMES_PATH)
        update = _make_update(callback_data="cat:official")
        context = _make_context(db_manager, catalog=catalog)
        db = await db_manager.get_db(111)
        await UserRepo(db).set_mode(Mode.YKI)
        context.user_data["selected_topics"] = set()
        context.user_data["topic_categories"] = catalog.get_topics_for_mode(Mode.YKI)

        await topics_callback(update, context)

        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "Навигация по социальным и муниципальным сервисам" in edited_text

    async def test_open_category_marks_preselected_topics_in_text_and_buttons(self, db_manager):
        catalog = ThemeCatalog.load(THEMES_PATH)
        topic = catalog.get_topic("greetings.basic_hello")
        assert topic is not None
        update = _make_update(callback_data="cat:greetings")
        context = _make_context(db_manager, catalog=catalog)
        db = await db_manager.get_db(111)
        await UserRepo(db).set_mode(Mode.YKI)
        context.user_data["selected_topics"] = {"greetings.basic_hello"}
        context.user_data["topic_categories"] = catalog.get_topics_for_mode(Mode.YKI)

        await topics_callback(update, context)

        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "Выбрано в этой категории" in edited_text
        assert f"✅ [{topic.cefr}] {topic.name_ru}" in edited_text
        markup = call.kwargs["reply_markup"]
        button_texts = [row[0].text for row in markup.inline_keyboard[:-1]]
        assert any(text.startswith("✅ [A1]") for text in button_texts)


class TestStatsCommand:
    async def test_stats_shows_data(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)
        await db_manager.get_db(111)

        await stats_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "статистика" in text.lower()
        assert "слов начато" in text.lower()
        assert "форм введено" in text.lower()
        assert "форм освоено" in text.lower()
        assert "на повторение сейчас" in text.lower()
        assert "не выбран" in text


class TestResetCommand:
    async def test_reset_asks_confirmation(self, db_manager):
        update = _make_update()
        context = _make_context(db_manager)

        await reset_handler(update, context)

        text = context.bot.send_message.call_args.kwargs["text"]
        assert "удаление персональной базы" in text.lower()
        assert "shared_pool.sqlite" in text.lower()
        assert "sqlite-базы" in text.lower()
        assert "tts-аудиокэш" in text.lower()
        assert "append-only llm-трейсы" in text.lower()
        assert "незавершённая очистка codex" in text.lower()

    async def test_reset_confirmed_deletes_personal_db_and_keeps_shared_inventory(
        self, db_manager, shared_inventory_repo
    ):
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.REAL_LIFE)
        await repo.set_topics(["food.meals"])
        await repo.set_grammar_note_level(GrammarNoteLevel.ADVANCED)
        await repo.start_session("food.meals", Mode.REAL_LIFE)
        item_ids = await publish_lemma(
            shared_inventory_repo,
            rank=1,
            lemma="syödä",
            topic_id="food.meals",
            mode=Mode.REAL_LIFE,
        )
        tts = _FakeTTSService()
        llm = _FakeProviderCleanup()
        supply = _FakeSupplyService()
        runtime_context = _make_context(db_manager, llm=llm, tts=tts, supply=supply)
        runtime_context.user_data["orchestrator"] = object()
        runtime_context.user_data["session_state"] = {"topic_id": "food.meals"}
        wait_task = asyncio.create_task(asyncio.sleep(60))
        runtime_context.user_data["_lesson_wait_task"] = wait_task
        runtime_context.user_data["_lesson_wait_session_id"] = 123

        update = _make_update(callback_data="confirm:reset")
        assert db_manager.db_exists(111) is True

        await reset_callback(update, runtime_context)

        assert db_manager.db_exists(111) is False
        assert runtime_context.user_data == {}
        assert wait_task.cancelled()
        assert tts.clear_calls == [111]
        assert llm.clear_calls == [111]
        assert supply.clear_calls == [111]
        assert supply.refresh_calls == 2
        success_call = update.callback_query.edit_message_text.call_args
        success_text = success_call.kwargs.get(
            "text", success_call.args[0] if success_call.args else ""
        )
        assert "ссылки на Codex-треды" in success_text
        assert "история обратной связи удалена" not in success_text
        assert set(await shared_inventory_repo.hydrate_items(item_ids)) == set(item_ids)

        recreated_db = await db_manager.get_db(111)
        recreated_repo = UserRepo(recreated_db)
        assert (
            await recreated_repo.load_scheduler_state(now=datetime.now(timezone.utc))
        ).forms == ()
        assert await recreated_repo.get_mode() is None
        assert await recreated_repo.get_topics() == []
        assert await recreated_repo.get_grammar_note_level() is GrammarNoteLevel.STANDARD
        stats = await recreated_repo.get_learning_stats(now=datetime.now(timezone.utc))
        assert stats.sessions == 0

    async def test_reset_cancelled(self, db_manager):
        update = _make_update(callback_data="cancel:reset")
        context = _make_context(db_manager)

        await reset_callback(update, context)

        update.callback_query.edit_message_text.assert_called_once()
        text = update.callback_query.edit_message_text.call_args.kwargs.get(
            "text", update.callback_query.edit_message_text.call_args.args[0]
        )
        assert "Отменено" in text

    async def test_reset_clears_supply_for_user(self, db_manager):
        db = await db_manager.get_db(111)
        repo = UserRepo(db)
        await repo.set_mode(Mode.REAL_LIFE)

        supply = _FakeSupplyService()
        update = _make_update(callback_data="confirm:reset")
        context = _make_context(db_manager, supply=supply)

        await reset_callback(update, context)

        assert supply.clear_calls == [111]
        assert supply.refresh_calls == 2

    async def test_reset_does_not_delete_db_without_confirmed_supply_withdrawal(
        self,
        db_manager,
    ):
        await db_manager.get_db(111)
        supply = _FakeSupplyService(clear_result=False)
        update = _make_update(callback_data="confirm:reset")
        context = _make_context(db_manager, supply=supply)

        with pytest.raises(RuntimeError, match="did not confirm user withdrawal"):
            await reset_callback(update, context)

        assert supply.clear_calls == [111]
        assert db_manager.db_exists(111) is True
        update.callback_query.edit_message_text.assert_not_awaited()

    async def test_reset_remains_complete_when_followup_reconcile_fails(self, db_manager):
        await db_manager.get_db(111)
        supply = _FakeSupplyService()
        supply.reconcile = AsyncMock(side_effect=RuntimeError("reconcile unavailable"))
        update = _make_update(callback_data="confirm:reset")
        context = _make_context(db_manager, supply=supply)

        await reset_callback(update, context)

        assert supply.clear_calls == [111]
        assert db_manager.db_exists(111) is False
        update.callback_query.edit_message_text.assert_called_once()

    async def test_reset_reports_partial_tts_cache_cleanup_failure(self, db_manager):
        await db_manager.get_db(111)
        tts = _FakeTTSService(error=OSError("cache filesystem unavailable"))
        update = _make_update(callback_data="confirm:reset")
        context = _make_context(db_manager, tts=tts)

        await reset_callback(update, context)

        assert db_manager.db_exists(111) is False
        assert tts.clear_calls == [111]
        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "база удалена" in edited_text
        assert "аудиокэш не удалось" in edited_text
        assert "повторить /reset" in edited_text

    @pytest.mark.parametrize("raises", [False, True])
    async def test_reset_reports_partial_codex_cleanup_failure(self, db_manager, raises):
        await db_manager.get_db(111)
        llm = _FakeProviderCleanup(
            complete=False,
            error=RuntimeError("archive unavailable") if raises else None,
        )
        update = _make_update(callback_data="confirm:reset")
        context = _make_context(db_manager, llm=llm)

        await reset_callback(update, context)

        assert db_manager.db_exists(111) is False
        assert llm.clear_calls == [111]
        call = update.callback_query.edit_message_text.call_args
        edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
        assert "база удалена" in edited_text
        assert "очистку ссылок на Codex-треды не удалось" in edited_text
        assert "повторить /reset" in edited_text

    async def test_reset_after_provider_switch_deletes_only_archived_codex_feedback_rows(
        self,
        db_manager,
        tmp_path,
    ):
        await db_manager.get_db(111)
        service_repo = ServiceRepo(tmp_path / "service.sqlite")
        scope = LLMThreadScope.learner_feedback(
            user_id=111,
            topic_id="food.meals",
            cefr_level="A1",
            mode="yki",
        )
        try:
            await service_repo.create_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="archived-attempt",
                thread_scope=scope,
                task_id="learner_feedback",
                task_role="feedback",
                prompt_fingerprint="a" * 64,
                model="test-model",
                thread_id="archived-thread",
            )
            await service_repo.finalize_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="archived-attempt",
                lifecycle_state="completed",
                outcome="completed",
            )
            await service_repo.create_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="unfinished-attempt",
                thread_scope=scope,
                task_id="learner_feedback",
                task_role="feedback",
                prompt_fingerprint="b" * 64,
                model="test-model",
                thread_id="unfinished-thread",
            )
            await service_repo.finalize_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="unfinished-attempt",
                lifecycle_state="failed",
                outcome="provider_error",
                cleanup_error="archive unavailable",
            )
            update = _make_update(callback_data="confirm:reset")
            context = _make_context(
                db_manager,
                llm=FakeLLMClient(),
                service_repo=service_repo,
            )

            await reset_callback(update, context)

            remaining = await service_repo.list_llm_provider_thread_attempts(
                "codex",
                user_id=111,
            )
            assert [record.provider_attempt_id for record in remaining] == ["unfinished-attempt"]
            call = update.callback_query.edit_message_text.call_args
            edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
            assert "очистку ссылок на Codex-треды не удалось" in edited_text
        finally:
            await service_repo.close()

    async def test_reset_after_provider_switch_clears_archived_codex_feedback_rows(
        self,
        db_manager,
        tmp_path,
    ):
        await db_manager.get_db(111)
        service_repo = ServiceRepo(tmp_path / "service.sqlite")
        try:
            await service_repo.create_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="archived-attempt",
                thread_scope=LLMThreadScope.learner_feedback(
                    user_id=111,
                    topic_id="food.meals",
                    cefr_level="A1",
                    mode="yki",
                ),
                task_id="learner_feedback",
                task_role="feedback",
                prompt_fingerprint="a" * 64,
                model="test-model",
                thread_id="archived-thread",
            )
            await service_repo.finalize_llm_provider_thread_attempt(
                "codex",
                provider_attempt_id="archived-attempt",
                lifecycle_state="completed",
                outcome="completed",
            )
            update = _make_update(callback_data="confirm:reset")
            context = _make_context(
                db_manager,
                llm=FakeLLMClient(),
                service_repo=service_repo,
            )

            await reset_callback(update, context)

            assert (
                await service_repo.list_llm_provider_thread_attempts(
                    "codex",
                    user_id=111,
                )
                == []
            )
            call = update.callback_query.edit_message_text.call_args
            edited_text = call.kwargs.get("text", call.args[0] if call.args else "")
            assert "ссылки на Codex-треды обратной связи очищены" in edited_text
        finally:
            await service_repo.close()


class TestPerUserIsolationIntegration:
    """Verify two different users don't share state through handlers."""

    async def test_two_users_separate_modes(self, db_manager):
        # User 111 sets real_life
        update1 = _make_update(user_id=111, callback_data="mode:real_life")
        context1 = _make_context(db_manager)
        await db_manager.get_db(111)
        await mode_callback(update1, context1)

        # User 222 checks mode — should still be yki
        db2 = await db_manager.get_db(222)
        repo2 = UserRepo(db2)
        assert await repo2.get_mode() is None

    async def test_two_users_separate_topics(self, db_manager):
        # User 111 saves topics
        update1 = _make_update(user_id=111, callback_data="topics_done")
        context1 = _make_context(db_manager)
        context1.user_data["selected_topics"] = {"food.meals"}
        db1 = await db_manager.get_db(111)
        await UserRepo(db1).set_mode(Mode.YKI)
        await topics_callback(update1, context1)

        # User 222 should have no topics
        db2 = await db_manager.get_db(222)
        repo2 = UserRepo(db2)
        assert await repo2.get_topics() == []
