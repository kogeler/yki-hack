"""Telegram integration tests for the unified stable-item session API."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import NetworkError
from telegram.ext import ConversationHandler

from tests.learning_support import (
    DEFAULT_TOPIC,
    make_card_content,
    publish_lemma,
    publish_ranks,
)
from yki.adapters.fake import FakeLLMClient
from yki.bot.conversation import (
    AWAITING_ANSWER,
    _orchestrator_for_current_access,
    _send_generation_limit_notice,
    _show_unit_in_chat,
    _take_generation_limit_notice,
    _wait_and_show_lesson_unit,
    answer_handler,
    review_start,
    session_start,
    session_stop_callback,
    session_tts_callback,
    stop_lesson_handler,
)
from yki.core.models import GrammarNoteLevel, Mode, ReviewWindow
from yki.core.session import SessionOrchestrator, SessionState
from yki.core.themes import ThemeCatalog
from yki.db.repo import UserRepo
from yki.llm.prompt_inputs import LEARNER_FEEDBACK_ANSWER_MAX_CHARS

THEMES_PATH = Path(__file__).resolve().parents[2] / "content" / "themes.toml"


class FakeSupply:
    def __init__(self) -> None:
        self.clear_calls: list[int] = []
        self.refresh_calls = 0

    async def clear_user(self, user_id: int) -> None:
        self.clear_calls.append(user_id)

    async def reconcile(self) -> None:
        self.refresh_calls += 1


class FakeTTS:
    def __init__(self) -> None:
        self.audio_calls: list[dict] = []

    async def get_or_create_card_audio(self, **kwargs):
        self.audio_calls.append(kwargs)
        return b"ID3-test"


def _sent_message():
    message = MagicMock()
    message.delete = AsyncMock()
    message.edit_text = AsyncMock()
    return message


def _context(
    db_manager,
    shared_inventory,
    *,
    llm=None,
    supply=None,
    tts=None,
    allowed_ids=None,
    untrusted_ids=None,
    untrusted_generation_limit_24h=5,
):
    context = MagicMock()
    context.bot_data = {
        "db_manager": db_manager,
        "shared_inventory": shared_inventory,
        "allowed_ids": {111, 222} if allowed_ids is None else allowed_ids,
        "allowed_usernames": set(),
        "untrusted_ids": set() if untrusted_ids is None else untrusted_ids,
        "untrusted_usernames": set(),
        "untrusted_generation_limit_24h": untrusted_generation_limit_24h,
        "catalog": ThemeCatalog.load(THEMES_PATH),
        "llm": llm or FakeLLMClient(),
        "effort": "xhigh",
        "feedback_max_tokens": 1024,
    }
    if supply is not None:
        context.bot_data["supply"] = supply
    if tts is not None:
        context.bot_data["tts"] = tts
    context.user_data = {}
    context.application.running = True
    context.bot.send_message = AsyncMock(side_effect=lambda **_kwargs: _sent_message())
    context.bot.send_voice = AsyncMock()
    return context


def _message_update(text: str, *, user_id: int = 111):
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = None
    update.effective_chat.id = user_id
    update.message.text = text
    update.callback_query = None
    return update


def _callback_update(data: str, *, user_id: int = 111):
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = None
    update.effective_chat.id = user_id
    update.message = None
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()
    update.callback_query.edit_message_reply_markup = AsyncMock()
    return update


async def _configured_repo(db_manager, *, mode: Mode = Mode.YKI, topics=None):
    repo = UserRepo(await db_manager.get_db(111))
    await repo.set_mode(mode)
    await repo.set_topics(list(topics or [DEFAULT_TOPIC]))
    return repo


def _orchestrator(repo, shared_inventory, *, llm=None):
    return SessionOrchestrator(
        repo=repo,
        llm=llm or FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory,
        user_id=111,
    )


async def _completed_anchor(
    repo,
    shared_inventory,
    *,
    lemma="hei",
    anchor_content=None,
) -> int:
    (item_id,) = await publish_lemma(
        shared_inventory,
        rank=1,
        lemma=lemma,
        anchor_content=anchor_content,
    )
    orchestrator = _orchestrator(repo, shared_inventory)
    state = await orchestrator.start_session(DEFAULT_TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(state)
    assert unit is not None
    await orchestrator.confirm_current_presentation(state)
    state.last_answer = unit.correct_answer
    await orchestrator.complete_unit(state, True)
    await orchestrator.finish_session(state)
    return item_id


async def test_lesson_requires_mode_and_allowlist(db_manager, shared_inventory_repo):
    context = _context(db_manager, shared_inventory_repo)
    assert await session_start(_message_update("/lesson"), context) == ConversationHandler.END
    assert "режим" in context.bot.send_message.call_args.kwargs["text"]

    denied = _context(db_manager, shared_inventory_repo)
    denied.bot_data["allowed_ids"] = {111}
    assert (
        await session_start(_message_update("/lesson", user_id=999), denied)
        == ConversationHandler.END
    )
    assert "Доступ запрещён" in denied.bot.send_message.call_args.kwargs["text"]


async def test_lesson_selects_saved_topic_and_confirms_after_three_messages(
    db_manager, shared_inventory_repo, monkeypatch
):
    await _configured_repo(db_manager, topics=[DEFAULT_TOPIC, "food.meals"])
    await publish_lemma(shared_inventory_repo, rank=1, lemma="ruoka", topic_id="food.meals")
    monkeypatch.setattr("yki.bot.conversation.secrets.choice", lambda _items: "food.meals")
    context = _context(db_manager, shared_inventory_repo)

    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER
    state = context.user_data["session_state"]
    assert state.topic_id == "food.meals"
    assert state.current_decision.presentation_confirmed is True
    assert context.bot.send_message.await_count == 4  # banner + three teaching phases
    joined = "\n".join(call.kwargs["text"] for call in context.bot.send_message.call_args_list)
    assert "Начальная форма: ruoka" in joined
    assert "Значение: тестовое значение" not in joined
    assert "✏️" in context.bot.send_message.call_args.kwargs["text"]


async def test_lesson_can_hide_grammar_note_without_changing_confirmation(
    db_manager,
    shared_inventory_repo,
):
    repo = await _configured_repo(db_manager)
    await repo.set_grammar_note_level(GrammarNoteLevel.OFF)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    context = _context(db_manager, shared_inventory_repo)

    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER

    state = context.user_data["session_state"]
    joined = "\n".join(call.kwargs["text"] for call in context.bot.send_message.call_args_list)
    assert context.bot.send_message.await_count == 3  # banner + input + retrieval
    assert "На заметку" not in joined
    assert state.current_decision.presentation_confirmed is True


async def test_lesson_displays_only_advanced_note_when_selected(
    db_manager,
    shared_inventory_repo,
):
    repo = await _configured_repo(db_manager)
    await repo.set_grammar_note_level(GrammarNoteLevel.ADVANCED)
    content = make_card_content(
        phrase_fi="Hei!",
        phrase_ru="Привет!",
        dialogue_fi="— Hei!\n— Moi!",
        dialogue_ru="— Привет!\n— Привет!",
        exercise_prompt="Напиши приветствие.",
        correct_answer="Hei!",
        grammar_note_standard="Начальная форма: hei",
        grammar_note_advanced="Начальная форма: hei\nЗначение: привет",
    )
    await publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="hei",
        anchor_content=content,
    )
    context = _context(db_manager, shared_inventory_repo)

    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER

    joined = "\n".join(call.kwargs["text"] for call in context.bot.send_message.call_args_list)
    assert "Значение: привет" in joined
    assert joined.count("Начальная форма: hei") == 1


async def test_untrusted_only_user_can_consume_ready_shared_card(
    db_manager, shared_inventory_repo
):
    await _configured_repo(db_manager)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    context = _context(
        db_manager,
        shared_inventory_repo,
        allowed_ids=set(),
        untrusted_ids={111},
    )

    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER
    assert context.user_data["_is_untrusted_user"] is True
    assert context.user_data["session_state"].generation_limited_until is None


async def test_untrusted_user_is_told_retry_time_and_waiter_is_not_started_at_limit(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    restricted = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        untrusted_generation_limit_24h=5,
    )
    for _ in range(5):
        prior = await restricted.start_session(DEFAULT_TOPIC, Mode.YKI)
        assert await restricted.activate_next_scheduled_unit(prior) is None
        await restricted.finish_session(prior)

    context = _context(
        db_manager,
        shared_inventory_repo,
        allowed_ids=set(),
        untrusted_ids={111},
    )
    result = await session_start(_message_update("/lesson"), context)

    assert result == ConversationHandler.END
    notices = [
        call.kwargs["text"]
        for call in context.bot.send_message.await_args_list
        if "Генерация новых карточек временно ограничена" in call.kwargs["text"]
    ]
    assert len(notices) == 1
    assert "режим повторения остаются доступны" in notices[0]
    assert "Ограничение снимется через" in notices[0]
    assert "orchestrator" not in context.user_data
    assert "session_state" not in context.user_data
    assert "_lesson_wait_task" not in context.user_data


async def test_waiter_orchestrator_is_rebuilt_after_access_class_change(
    db_manager,
    shared_inventory_repo,
):
    repo = await _configured_repo(db_manager)
    trusted = _orchestrator(repo, shared_inventory_repo)
    context = _context(
        db_manager,
        shared_inventory_repo,
        allowed_ids={111},
        untrusted_ids={111},
    )
    context.user_data["_user_id"] = 111
    context.user_data["_access_denied"] = True
    context.user_data["orchestrator"] = trusted

    restricted = await _orchestrator_for_current_access(context, trusted)

    assert restricted is not trusted
    assert restricted.generation_quota_enabled is True
    assert context.user_data["orchestrator"] is restricted


async def test_missing_runtime_access_marker_keeps_durable_aware_orchestrator(
    db_manager,
    shared_inventory_repo,
):
    repo = await _configured_repo(db_manager)
    restricted = SessionOrchestrator(
        repo=repo,
        llm=FakeLLMClient(),
        catalog=ThemeCatalog.load(THEMES_PATH),
        shared=shared_inventory_repo,
        user_id=111,
        untrusted_generation_limit_24h=5,
    )
    context = _context(db_manager, shared_inventory_repo)
    context.user_data["orchestrator"] = restricted

    same = await _orchestrator_for_current_access(context, restricted)

    assert same is restricted


async def test_waiter_announces_new_generation_limit_before_ready_fallback(
    db_manager,
    shared_inventory_repo,
):
    context = _context(db_manager, shared_inventory_repo)
    state = SessionState(
        session_id=7,
        topic_id=DEFAULT_TOPIC,
        mode=Mode.YKI,
    )
    context.user_data["session_state"] = state
    checked_at = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
    unit = object()
    orchestrator = MagicMock()
    orchestrator.has_ready_scheduled_unit = AsyncMock(return_value=True)

    async def activate(current_state):
        current_state.generation_limited_until = checked_at + timedelta(hours=3)
        current_state.generation_limit_checked_at = checked_at
        current_state.generation_limited_trigger_keys = ("blocked-trigger",)
        return unit

    orchestrator.activate_next_scheduled_unit = AsyncMock(side_effect=activate)
    show = AsyncMock()
    with (
        patch(
            "yki.bot.conversation._orchestrator_for_current_access",
            new=AsyncMock(return_value=orchestrator),
        ),
        patch(
            "yki.bot.conversation._active_session_matches",
            new=AsyncMock(return_value=True),
        ),
        patch("yki.bot.conversation._show_unit_in_chat", new=show),
        patch(
            "yki.bot.conversation._animate_generation_progress",
            new=AsyncMock(return_value=None),
        ),
    ):
        await _wait_and_show_lesson_unit(
            context=context,
            chat_id=111,
            user_id=111,
            session_id=7,
            orchestrator=orchestrator,
            state=state,
            progress_message=_sent_message(),
        )

    notices = [call.kwargs["text"] for call in context.bot.send_message.await_args_list]
    assert len(notices) == 1
    assert "Ограничение снимется через 3 ч" in notices[0]
    assert _take_generation_limit_notice(state) is None
    show.assert_awaited_once()


async def test_generation_limit_notice_is_retryable_after_send_failure(
    db_manager,
    shared_inventory_repo,
):
    context = _context(db_manager, shared_inventory_repo)
    checked_at = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
    state = SessionState(
        generation_limited_until=checked_at + timedelta(hours=3),
        generation_limit_checked_at=checked_at,
        generation_limited_trigger_keys=("retryable-trigger",),
    )
    context.bot.send_message.side_effect = [RuntimeError("temporary send failure"), None]

    with pytest.raises(RuntimeError, match="temporary send failure"):
        await _send_generation_limit_notice(context=context, chat_id=111, state=state)
    assert state.generation_limit_notified_trigger_keys == set()

    assert await _send_generation_limit_notice(context=context, chat_id=111, state=state)
    assert state.generation_limit_notified_trigger_keys == {"retryable-trigger"}
    assert context.bot.send_message.await_count == 2
    assert _take_generation_limit_notice(state) is None


async def test_waiter_finishes_if_rechecked_demand_is_fully_blocked(
    db_manager,
    shared_inventory_repo,
):
    context = _context(db_manager, shared_inventory_repo)
    state = SessionState(session_id=8, topic_id=DEFAULT_TOPIC, mode=Mode.YKI)
    orchestrator = MagicMock()
    orchestrator.has_ready_scheduled_unit = AsyncMock(return_value=True)
    orchestrator.finish_session = AsyncMock(return_value={})

    async def block(current_state):
        checked_at = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
        current_state.generation_limited_until = checked_at + timedelta(hours=3)
        current_state.generation_limit_checked_at = checked_at
        current_state.generation_limited_trigger_keys = ("blocked-trigger",)
        current_state.waiting_demands = ()
        return None

    orchestrator.activate_next_scheduled_unit = AsyncMock(side_effect=block)
    context.user_data.update(
        {
            "orchestrator": orchestrator,
            "session_state": state,
        }
    )
    with (
        patch(
            "yki.bot.conversation._orchestrator_for_current_access",
            new=AsyncMock(return_value=orchestrator),
        ),
        patch(
            "yki.bot.conversation._active_session_matches",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "yki.bot.conversation._animate_generation_progress",
            new=AsyncMock(return_value=None),
        ),
    ):
        await _wait_and_show_lesson_unit(
            context=context,
            chat_id=111,
            user_id=111,
            session_id=8,
            orchestrator=orchestrator,
            state=state,
            progress_message=_sent_message(),
        )

    orchestrator.finish_session.assert_awaited_once_with(state)
    assert "orchestrator" not in context.user_data
    assert "session_state" not in context.user_data


async def test_waiter_rechecks_demand_immediately_after_access_class_change(
    db_manager,
    shared_inventory_repo,
):
    context = _context(db_manager, shared_inventory_repo)
    state = SessionState(session_id=18, topic_id=DEFAULT_TOPIC, mode=Mode.YKI)
    original = MagicMock()
    replacement = MagicMock()
    original.generation_quota_enabled = False
    replacement.generation_quota_enabled = True
    original.has_ready_scheduled_unit = AsyncMock(return_value=False)
    replacement.finish_session = AsyncMock(return_value={})

    async def block(current_state):
        checked_at = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
        current_state.generation_limited_until = checked_at + timedelta(hours=2)
        current_state.generation_limit_checked_at = checked_at
        current_state.generation_limited_trigger_keys = ("reclassified-trigger",)
        current_state.waiting_demands = ()
        return None

    replacement.activate_next_scheduled_unit = AsyncMock(side_effect=block)
    context.user_data.update(
        {
            "orchestrator": replacement,
            "session_state": state,
        }
    )
    with (
        patch(
            "yki.bot.conversation._orchestrator_for_current_access",
            new=AsyncMock(return_value=replacement),
        ),
        patch(
            "yki.bot.conversation._active_session_matches",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "yki.bot.conversation._animate_generation_progress",
            new=AsyncMock(return_value=None),
        ),
    ):
        await _wait_and_show_lesson_unit(
            context=context,
            chat_id=111,
            user_id=111,
            session_id=18,
            orchestrator=original,
            state=state,
            progress_message=_sent_message(),
        )

    replacement.activate_next_scheduled_unit.assert_awaited_once_with(state)
    replacement.finish_session.assert_awaited_once_with(state)
    original.has_ready_scheduled_unit.assert_not_awaited()
    notices = [call.kwargs["text"] for call in context.bot.send_message.await_args_list]
    assert len(notices) == 1
    assert "Ограничение снимется через 2 ч" in notices[0]
    assert "orchestrator" not in context.user_data
    assert "session_state" not in context.user_data


async def test_waiter_stops_before_polling_or_delivery_after_access_is_denied(
    db_manager,
    shared_inventory_repo,
):
    context = _context(db_manager, shared_inventory_repo)
    context.user_data["_access_denied"] = True
    state = SessionState(session_id=9, topic_id=DEFAULT_TOPIC, mode=Mode.YKI)
    orchestrator = MagicMock()
    orchestrator.has_ready_scheduled_unit = AsyncMock(return_value=True)
    orchestrator.activate_next_scheduled_unit = AsyncMock(return_value=object())

    with patch(
        "yki.bot.conversation._animate_generation_progress",
        new=AsyncMock(return_value=None),
    ):
        await _wait_and_show_lesson_unit(
            context=context,
            chat_id=111,
            user_id=111,
            session_id=9,
            orchestrator=orchestrator,
            state=state,
            progress_message=_sent_message(),
        )

    orchestrator.has_ready_scheduled_unit.assert_not_awaited()
    orchestrator.activate_next_scheduled_unit.assert_not_awaited()
    context.bot.send_message.assert_not_awaited()


@pytest.mark.parametrize(
    "grammar_note_level",
    [GrammarNoteLevel.STANDARD, GrammarNoteLevel.ADVANCED],
)
@pytest.mark.parametrize("failed_send", [1, 2, 3])
async def test_partial_delivery_never_confirms_exposure(
    db_manager,
    shared_inventory_repo,
    failed_send,
    grammar_note_level,
):
    repo = await _configured_repo(db_manager)
    await repo.set_grammar_note_level(grammar_note_level)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    orchestrator = _orchestrator(repo, shared_inventory_repo)
    state = await orchestrator.start_session(DEFAULT_TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(state)
    context = _context(db_manager, shared_inventory_repo)
    attempts = 0

    async def fail_selected(**_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == failed_send:
            raise RuntimeError(f"send {failed_send} failed")
        return _sent_message()

    context.bot.send_message.side_effect = fail_selected
    with pytest.raises(RuntimeError, match=f"send {failed_send} failed"):
        await _show_unit_in_chat(
            context=context,
            chat_id=111,
            orchestrator=orchestrator,
            state=state,
            unit=unit,
        )
    snapshot = await repo.load_scheduler_state(now=orchestrator._instant())
    assert snapshot.forms == ()
    assert snapshot.pairs[0].novel_presentation_seq == 0
    assert snapshot.active_decision.presentation_confirmed is False


@pytest.mark.parametrize("failed_send", [1, 2])
async def test_off_delivery_confirms_only_after_its_two_logical_sends(
    db_manager,
    shared_inventory_repo,
    failed_send,
):
    repo = await _configured_repo(db_manager)
    await repo.set_grammar_note_level(GrammarNoteLevel.OFF)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    orchestrator = _orchestrator(repo, shared_inventory_repo)
    state = await orchestrator.start_session(DEFAULT_TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(state)
    context = _context(db_manager, shared_inventory_repo)
    attempts = 0

    async def fail_selected(**_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == failed_send:
            raise RuntimeError(f"send {failed_send} failed")
        return _sent_message()

    context.bot.send_message.side_effect = fail_selected
    with pytest.raises(RuntimeError, match=f"send {failed_send} failed"):
        await _show_unit_in_chat(
            context=context,
            chat_id=111,
            orchestrator=orchestrator,
            state=state,
            unit=unit,
        )

    assert attempts == failed_send
    snapshot = await repo.load_scheduler_state(now=orchestrator._instant())
    assert snapshot.active_decision.presentation_confirmed is False


async def test_access_denial_during_multiphase_delivery_stops_and_never_confirms(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    orchestrator = _orchestrator(repo, shared_inventory_repo)
    state = await orchestrator.start_session(DEFAULT_TOPIC, Mode.YKI)
    unit = await orchestrator.activate_next_scheduled_unit(state)
    context = _context(db_manager, shared_inventory_repo)

    async def deny_after_first_send(**_kwargs):
        context.user_data["_access_denied"] = True
        return _sent_message()

    context.bot.send_message.side_effect = deny_after_first_send

    await _show_unit_in_chat(
        context=context,
        chat_id=111,
        orchestrator=orchestrator,
        state=state,
        unit=unit,
    )

    assert context.bot.send_message.await_count == 1
    snapshot = await repo.load_scheduler_state(now=orchestrator._instant())
    assert snapshot.forms == ()
    assert snapshot.active_decision.presentation_confirmed is False


async def test_restart_replays_unconfirmed_reservation_then_confirms_once(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    first = _orchestrator(repo, shared_inventory_repo)
    state = await first.start_session(DEFAULT_TOPIC, Mode.YKI)
    unit = await first.activate_next_scheduled_unit(state)
    broken = _context(db_manager, shared_inventory_repo)
    broken.bot.send_message.side_effect = [
        _sent_message(),
        RuntimeError("second send failed"),
    ]
    with pytest.raises(RuntimeError, match="second send failed"):
        await _show_unit_in_chat(
            context=broken,
            chat_id=111,
            orchestrator=first,
            state=state,
            unit=unit,
        )

    await repo.set_grammar_note_level(GrammarNoteLevel.ADVANCED)

    restarted = _orchestrator(repo, shared_inventory_repo)
    restored = await restarted.restore_active_session()
    replay = _context(db_manager, shared_inventory_repo)
    await _show_unit_in_chat(
        context=replay,
        chat_id=111,
        orchestrator=restarted,
        state=restored,
        unit=restored.current_unit,
    )
    replay_texts = [call.kwargs["text"] for call in replay.bot.send_message.await_args_list]
    assert len(replay_texts) == 3
    assert "Значение: тестовое значение" in replay_texts[1]
    assert await repo.get_grammar_note_level() is GrammarNoteLevel.ADVANCED
    snapshot = await repo.load_scheduler_state(now=restarted._instant())
    assert snapshot.pairs[0].novel_presentation_seq == 1
    assert snapshot.forms[0].presentation_count == 1


async def test_crash_after_confirm_replays_display_without_double_counters(
    db_manager, shared_inventory_repo, monkeypatch
):
    repo = await _configured_repo(db_manager)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    first = _orchestrator(repo, shared_inventory_repo)
    state = await first.start_session(DEFAULT_TOPIC, Mode.YKI)
    unit = await first.activate_next_scheduled_unit(state)
    original = first.confirm_current_presentation

    async def confirm_then_crash(value):
        await original(value)
        raise RuntimeError("crash after confirm")

    monkeypatch.setattr(first, "confirm_current_presentation", confirm_then_crash)
    with pytest.raises(RuntimeError, match="crash after confirm"):
        await _show_unit_in_chat(
            context=_context(db_manager, shared_inventory_repo),
            chat_id=111,
            orchestrator=first,
            state=state,
            unit=unit,
        )

    restarted = _orchestrator(repo, shared_inventory_repo)
    restored = await restarted.restore_active_session()
    await _show_unit_in_chat(
        context=_context(db_manager, shared_inventory_repo),
        chat_id=111,
        orchestrator=restarted,
        state=restored,
        unit=restored.current_unit,
    )
    snapshot = await repo.load_scheduler_state(now=restarted._instant())
    assert snapshot.pairs[0].novel_presentation_seq == 1
    assert snapshot.forms[0].presentation_count == 1


async def test_ordinary_wrong_is_persisted_once_and_retry_then_correct_advances(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    await publish_ranks(shared_inventory_repo, 2)
    llm = FakeLLMClient()
    llm.set_next_feedback_correct(False)
    context = _context(db_manager, shared_inventory_repo, llm=llm)
    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER
    first_item = context.user_data["session_state"].current_decision.reservation.learning_item_id

    assert await answer_handler(_message_update("väärin"), context) == AWAITING_ANSWER
    assert await answer_handler(_message_update("väärin"), context) == AWAITING_ANSWER
    form = (
        await repo.load_scheduler_state(now=context.user_data["orchestrator"]._instant())
    ).forms[0]
    assert form.failures == 1
    assert form.attempts == 1
    state = context.user_data["session_state"]
    assert state.current_decision.reservation.learning_item_id == first_item

    assert (
        await answer_handler(_message_update(state.current_unit.correct_answer), context)
        == AWAITING_ANSWER
    )
    state = context.user_data["session_state"]
    assert state.current_decision.reservation.learning_rank == 2
    form = await repo.load_scheduler_state(now=context.user_data["orchestrator"]._instant())
    first_form = next(
        candidate for candidate in form.forms if candidate.learning_item_id == first_item
    )
    assert first_form.failures == 1
    assert first_form.repetitions == 1


@pytest.mark.parametrize(
    "answer",
    ["   ", "x" * (LEARNER_FEEDBACK_ANSWER_MAX_CHARS + 1)],
    ids=["blank", "over-limit"],
)
async def test_invalid_feedback_input_is_incorrect_without_dropping_session(
    db_manager,
    shared_inventory_repo,
    answer,
):
    repo = await _configured_repo(db_manager)
    await publish_ranks(shared_inventory_repo, 1)
    llm = FakeLLMClient()
    context = _context(db_manager, shared_inventory_repo, llm=llm)
    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER
    first = context.user_data["session_state"]
    decision_id = first.current_decision.decision_id
    item_id = first.current_decision.reservation.learning_item_id

    assert await answer_handler(_message_update(answer), context) == AWAITING_ANSWER

    state = context.user_data["session_state"]
    assert state.current_decision.decision_id == decision_id
    assert state.current_decision.reservation.learning_item_id == item_id
    assert all(call["schema"] != "FeedbackOutput" for call in llm.call_log)
    form = (
        await repo.load_scheduler_state(now=context.user_data["orchestrator"]._instant())
    ).forms[0]
    assert form.failures == 1
    assert form.attempts == 1


async def test_telegram_failure_after_success_preserves_next_reserved_decision(
    db_manager,
    shared_inventory_repo,
):
    repo = await _configured_repo(db_manager)
    await publish_ranks(shared_inventory_repo, 2)
    context = _context(db_manager, shared_inventory_repo)
    await session_start(_message_update("/lesson"), context)
    first = context.user_data["session_state"]
    first_item_id = first.current_decision.reservation.learning_item_id
    context.bot.send_message.side_effect = NetworkError("temporary Telegram outage")

    with pytest.raises(NetworkError, match="temporary Telegram outage"):
        await answer_handler(_message_update(first.current_unit.correct_answer), context)

    snapshot = await repo.load_scheduler_state(now=context.user_data["orchestrator"]._instant())
    assert snapshot.forms[0].learning_item_id == first_item_id
    assert snapshot.forms[0].repetitions == 1
    assert snapshot.active_decision is not None
    assert snapshot.active_decision.reservation.learning_rank == 2
    assert snapshot.active_decision.presentation_confirmed is False
    assert await repo.session_is_open(first.session_id) is True


async def test_correct_answer_never_calls_legacy_pair_top_up(db_manager, shared_inventory_repo):
    await _configured_repo(db_manager)
    await publish_ranks(shared_inventory_repo, 2)
    supply = MagicMock()
    supply.request_pair_top_up = MagicMock()
    context = _context(db_manager, shared_inventory_repo, supply=supply)
    await session_start(_message_update("/lesson"), context)
    state = context.user_data["session_state"]
    await answer_handler(_message_update(state.current_unit.correct_answer), context)
    supply.request_pair_top_up.assert_not_called()


async def test_plain_text_without_active_session_returns_command_guidance(
    db_manager,
    shared_inventory_repo,
):
    context = _context(db_manager, shared_inventory_repo)

    result = await answer_handler(_message_update("случайное сообщение"), context)

    assert result == ConversationHandler.END
    context.bot.send_message.assert_awaited_once()
    text = context.bot.send_message.call_args.kwargs["text"]
    assert "нет активного урока" in text
    assert "/start" in text
    assert "/lesson" in text
    assert "/help" in text
    assert "session_state" not in context.user_data


async def test_review_window_uses_form_state_and_wrong_retains_same_item(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    await repo.set_grammar_note_level(GrammarNoteLevel.ADVANCED)
    content = make_card_content(
        phrase_fi="Hei!",
        phrase_ru="Привет!",
        dialogue_fi="— Hei!\n— Moi!",
        dialogue_ru="— Привет!\n— Привет!",
        exercise_prompt="Напиши приветствие.",
        correct_answer="Hei!",
        grammar_note_standard="Начальная форма: STANDARD_ONLY",
        grammar_note_advanced="Начальная форма: ADVANCED_ONLY\nЗначение: тест",
    )
    item_id = await _completed_anchor(
        repo,
        shared_inventory_repo,
        anchor_content=content,
    )
    context = _context(db_manager, shared_inventory_repo)
    assert await review_start(_message_update("/review_all"), context) == AWAITING_ANSWER
    state = context.user_data["session_state"]
    assert state.review_window == ReviewWindow.ALL
    assert state.current_decision.reservation.learning_item_id == item_id
    assert state.current_decision.reservation.decision_kind == "review"

    await answer_handler(_message_update("väärin"), context)
    state = context.user_data["session_state"]
    assert state.current_decision.reservation.learning_item_id == item_id
    form = (await repo.load_scheduler_state(now=state.current_decision.reserved_at)).forms[0]
    assert form.lapses == 1
    assert "Повтори" in context.bot.send_message.call_args_list[-2].kwargs["text"]
    assert all(
        "На заметку" not in call.kwargs["text"]
        and "STANDARD_ONLY" not in call.kwargs["text"]
        and "ADVANCED_ONLY" not in call.kwargs["text"]
        for call in context.bot.send_message.await_args_list
    )


async def test_review_correct_finishes_snapshot_queue(db_manager, shared_inventory_repo):
    repo = await _configured_repo(db_manager)
    await _completed_anchor(repo, shared_inventory_repo)
    context = _context(db_manager, shared_inventory_repo)
    await review_start(_message_update("/review_all"), context)
    state = context.user_data["session_state"]
    result = await answer_handler(_message_update(state.current_unit.correct_answer), context)
    assert result == ConversationHandler.END
    assert "Повторение завершено" in context.bot.send_message.call_args.kwargs["text"]
    assert "session_state" not in context.user_data


async def test_no_ready_waiter_polls_are_state_neutral_and_stop_cancels(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    await shared_inventory_repo.ensure_learning_pair(
        topic_id=DEFAULT_TOPIC,
        mode=Mode.YKI,
        cefr_level="A1",
    )
    context = _context(db_manager, shared_inventory_repo)
    assert await session_start(_message_update("/lesson"), context) == AWAITING_ANSWER
    task = context.user_data["_lesson_wait_task"]
    orchestrator = context.user_data["orchestrator"]
    state = context.user_data["session_state"]
    before = await repo.load_scheduler_state(now=orchestrator._instant())
    outbox_before = len(await repo.list_pending_outbox(now=orchestrator._instant()))
    for _ in range(4):
        assert await orchestrator.has_ready_scheduled_unit(state) is False
    after = await repo.load_scheduler_state(now=orchestrator._instant())
    assert after == before
    assert len(await repo.list_pending_outbox(now=orchestrator._instant())) == outbox_before

    assert (
        await stop_lesson_handler(_message_update("/stop_lesson"), context)
        == ConversationHandler.END
    )
    await asyncio.sleep(0)
    assert task.cancelled()
    assert await repo.session_is_open(state.session_id) is False


async def test_stop_after_confirm_keeps_unanswered_form_for_next_session(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    (item_id,) = await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    context = _context(db_manager, shared_inventory_repo)
    await session_start(_message_update("/lesson"), context)
    await stop_lesson_handler(_message_update("/stop_lesson"), context)
    snapshot = await repo.load_scheduler_state(
        now=_orchestrator(repo, shared_inventory_repo)._instant()
    )
    assert snapshot.active_decision is None
    assert snapshot.forms[0].unanswered is True

    second = _context(db_manager, shared_inventory_repo)
    await session_start(_message_update("/lesson"), second)
    state = second.user_data["session_state"]
    assert state.current_decision.reservation.learning_item_id == item_id
    assert state.current_decision.reservation.reason_code == "recover_blocking_unanswered_anchor"
    assert state.current_decision.reservation.is_novel is False


async def test_restart_rehydrates_current_unit_and_tts(db_manager, shared_inventory_repo):
    await _configured_repo(db_manager)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    first = _context(db_manager, shared_inventory_repo)
    await session_start(_message_update("/lesson"), first)

    tts = FakeTTS()
    restarted = _context(db_manager, shared_inventory_repo, tts=tts)
    result = await session_tts_callback(_callback_update("session:tts"), restarted)
    assert result == AWAITING_ANSWER
    assert tts.audio_calls
    restarted.bot.send_voice.assert_awaited_once()
    assert restarted.bot.send_voice.call_args.kwargs["voice"] == b"ID3-test"


async def test_session_stop_callback_removes_markup_and_finishes(
    db_manager, shared_inventory_repo
):
    await _configured_repo(db_manager)
    await publish_lemma(shared_inventory_repo, rank=1, lemma="hei")
    context = _context(db_manager, shared_inventory_repo)
    await session_start(_message_update("/lesson"), context)
    update = _callback_update("session:stop")
    assert await session_stop_callback(update, context) == ConversationHandler.END
    update.callback_query.edit_message_reply_markup.assert_awaited_once()
    assert "Сессия завершена" in context.bot.send_message.call_args.kwargs["text"]


async def test_html_is_escaped_and_long_retrieval_markup_is_on_last_chunk(
    db_manager, shared_inventory_repo
):
    repo = await _configured_repo(db_manager)
    await repo.set_grammar_note_level(GrammarNoteLevel.ADVANCED)
    content = make_card_content(
        phrase_fi="<b>Hei</b>",
        phrase_ru="<i>Привет</i>",
        dialogue_fi="— <b>Hei</b>",
        dialogue_ru="— <i>Привет</i>",
        exercise_prompt="&" * 700,
        correct_answer="<b>Hei</b>",
        grammar_note_standard="Начальная форма: test\nKPT: k → <tag>",
        grammar_note_advanced="Начальная форма: test\nЗначение: Не нажимай <tag>.",
        hints=("a" + ("&" * 239),),
    )
    await publish_lemma(
        shared_inventory_repo,
        rank=1,
        lemma="hei",
        forms=(("base", "<b>Hei</b>"),),
        anchor_content=content,
    )
    context = _context(db_manager, shared_inventory_repo)
    await session_start(_message_update("/lesson"), context)
    calls = context.bot.send_message.call_args_list
    joined = "\n".join(call.kwargs["text"] for call in calls)
    assert "— &lt;b&gt;Hei&lt;/b&gt;" in joined
    assert "Не нажимай &lt;tag&gt;." in joined
    assert "&amp;" * 700 in joined
    assert all(len(call.kwargs["text"]) <= 4096 for call in calls)
    assert len(calls) >= 5
    assert calls[-2].kwargs.get("reply_markup") is None
    assert calls[-1].kwargs["reply_markup"] is not None
