"""Live integration tests for OpenAI TTS and the Telegram TTS callback flow.

TTS is OpenAI-only (LC9); these tests form the separate OpenAI-audio acceptance
row and run under the canonical live env. Run with:
    YKI_OPENAI_API_KEY=... make live \\
        LIVE_PROVIDER=openai \\
        LIVE_NODEIDS=tests/live/test_tts_openai_live.py

Scope: one real OpenAI TTS miss/hit provider canary, one mocked-Telegram
callback smoke, and one real Telegram delivery canary. These nodeids do not
instantiate the text ``live_llm`` fixture or call text generation. Mode/speed/user
cache isolation is covered offline in tests/unit/test_tts_service.py and
tests/integration/test_bot_conversation_integration.py.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from yki.audio.tts import OpenAITTSService
from yki.bot.conversation import AWAITING_ANSWER, _tts_content_from_unit, session_tts_callback
from yki.config import Settings
from yki.core.models import Mode, TTSSpeed
from yki.core.session import SessionOrchestrator, SessionState
from yki.db.manager import DBManager
from yki.db.shared_inventory_repo import SharedInventoryRepo
from yki.llm.schemas import LearningUnitOutput

pytestmark = [
    pytest.mark.live_api,
]


# Uses the shared ``live_settings`` fixture from tests/live/conftest.py.


def _make_callback_update(
    user_id: int = 111,
    chat_id: int = 111,
    data: str = "session:tts",
):
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_chat.id = chat_id
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()
    update.callback_query.edit_message_reply_markup = AsyncMock()
    update.message = None
    return update


async def test_live_tts_cache_miss_then_hit_uses_cached_file(
    live_settings: Settings,
    live_openai_api_key: str,
    tmp_path: Path,
):
    service = OpenAITTSService(
        api_key=live_openai_api_key,
        model=live_settings.tts_model,
        cache_dir=tmp_path / "live-tts-cache",
    )
    user_id = 4242
    phrase = "Hei!"
    try:
        audio_first = await service.get_or_create_card_audio(
            user_id=user_id,
            mode=Mode.YKI,
            content_fi=f"A: {phrase}\nB: {phrase}",
            speed=TTSSpeed.NORMAL,
        )
        assert isinstance(audio_first, bytes)
        assert len(audio_first) > 100

        yki_dir = tmp_path / "live-tts-cache" / str(user_id) / "yki"
        files = list((yki_dir / "normal").glob("*.mp3"))
        assert len(files) == 1
        cached_file = files[0]
        mtime_before = cached_file.stat().st_mtime_ns

        audio_second = await service.get_or_create_card_audio(
            user_id=user_id,
            mode=Mode.YKI,
            content_fi=f"A: {phrase}\nB: {phrase}",
            speed=TTSSpeed.NORMAL,
        )
        assert audio_second == audio_first
        mtime_after = cached_file.stat().st_mtime_ns
        assert mtime_after == mtime_before
    finally:
        await service.close()


async def test_live_session_tts_callback_sends_voice(
    live_settings: Settings,
    live_openai_api_key: str,
    tmp_path: Path,
):
    """Real OpenAI TTS through session_tts_callback into a mocked Telegram send.

    Proves the handler synthesizes exactly the normalized card block returned by
    _tts_content_from_unit(), answers the callback query, sends a voice message
    with real audio bytes, does not emit a warning message, and persists a cache
    file for that normalized block. This is not a real Telegram delivery test.
    """
    cache_dir = tmp_path / "live-tts-cache"
    service = OpenAITTSService(
        api_key=live_openai_api_key,
        model=live_settings.tts_model,
        cache_dir=cache_dir,
    )
    user_id = 6161
    shared_inventory = SharedInventoryRepo(tmp_path / "live-shared-inventory.sqlite")
    db_manager = DBManager(tmp_path / "live-db")

    unit = LearningUnitOutput(
        dialogue_fi="A: Hei\nB: Hei",
        dialogue_ru="A: Привет\nB: Привет",
        target_lemma="kuulua",
        target_form_fi="kuuluu",
        form_focus="ind_pres_act_aff_3sg",
        target_phrase_fi="Mitä kuuluu?",
        target_phrase_ru="Как дела?",
        grammar_note_standard="Начальная форма: testi",
        grammar_note_advanced="Начальная форма: testi\nЗначение: тест",
        exercise_type="answer",
        exercise_prompt="Ответь по-фински, как у тебя дела.",
        correct_answer="Minulle kuuluu hyvää.",
        hints=[],
    )
    expected_content = _tts_content_from_unit(unit)

    try:
        context = MagicMock()
        context.bot_data = {
            "allowed_ids": {user_id},
            "tts": service,
            "db_manager": db_manager,
            "shared_inventory": shared_inventory,
        }
        orchestrator = SessionOrchestrator(
            repo=MagicMock(),
            llm=MagicMock(),
            catalog=MagicMock(),
            shared=shared_inventory,
            user_id=user_id,
        )
        context.user_data = {
            "_user_id": user_id,
            "orchestrator": orchestrator,
            "session_state": SessionState(mode=Mode.YKI, current_unit=unit),
        }
        context.bot.send_message = AsyncMock()
        context.bot.send_voice = AsyncMock()

        update = _make_callback_update(user_id=user_id)
        # The callback itself performs the single real TTS miss for this unit;
        # miss/hit reuse is covered by the provider canary above.
        result = await session_tts_callback(update, context)

        assert result == AWAITING_ANSWER
        update.callback_query.answer.assert_awaited_once()
        # No warning/error path was taken.
        context.bot.send_message.assert_not_called()
        context.bot.send_voice.assert_called_once()
        sent_audio = context.bot.send_voice.call_args.kwargs["voice"]
        assert isinstance(sent_audio, bytes)
        assert len(sent_audio) > 100

        # The callback cached exactly the normalized card block, not the raw
        # dialogue or bare target phrase. Deterministic path check FIRST: on a
        # normalization drift the follow-up call below would be a paid miss
        # instead of a free hit, so the drift must fail here before any extra
        # OpenAI call is made.
        normal_dir = cache_dir / str(user_id) / "yki" / "normal"
        cache_files = list(normal_dir.glob("*.mp3"))
        assert len(cache_files) == 1
        expected_cache_path = service._cache_path(
            user_id=user_id,
            mode=Mode.YKI,
            content_fi=expected_content,
            speed=TTSSpeed.NORMAL,
        )
        assert cache_files[0] == expected_cache_path, (
            "cached file does not match _tts_content_from_unit() normalization: "
            f"cached={cache_files[0].name} expected={expected_cache_path.name}"
        )
        mtime_before = cache_files[0].stat().st_mtime_ns

        cache_hit_audio = await service.get_or_create_card_audio(
            user_id=user_id,
            mode=Mode.YKI,
            content_fi=expected_content,
            speed=TTSSpeed.NORMAL,
        )
        assert cache_hit_audio == sent_audio
        assert cache_files[0].stat().st_mtime_ns == mtime_before
    finally:
        await shared_inventory.close()
        await service.close()
        await db_manager.close_all()


async def test_live_session_tts_delivers_voice_to_telegram(
    live_settings: Settings,
    live_openai_api_key: str,
    live_telegram_token: str,
    live_telegram_test_chat_id: int,
    tmp_path: Path,
):
    """Opt-in real end-to-end: OpenAI TTS bytes -> Telegram Bot API sendVoice.

    Proves Telegram accepts the OpenAI mp3 payload as a voice message
    (``Message.voice`` populated) — the boundary the mocked callback smoke cannot
    cover. Outward-facing: a short voice message is delivered to the first allowed
    user (the operator's chat) and then deleted.
    """
    from telegram import Bot

    service = OpenAITTSService(
        api_key=live_openai_api_key,
        model=live_settings.tts_model,
        cache_dir=tmp_path / "live-tts-cache",
    )
    try:
        audio = await service.get_or_create_card_audio(
            user_id=live_telegram_test_chat_id,
            mode=Mode.YKI,
            content_fi="Hei! Mitä kuuluu?",
            speed=TTSSpeed.NORMAL,
        )
        assert isinstance(audio, bytes)
        assert len(audio) > 100

        async with Bot(token=live_telegram_token) as bot:
            message = await bot.send_voice(
                chat_id=live_telegram_test_chat_id,
                voice=audio,
                caption="yki live delivery canary",
            )
            try:
                assert message.voice is not None, (
                    "Telegram did not accept the OpenAI mp3 payload as a voice message"
                )
                assert message.voice.file_id
                # Telegram extracts a playable duration only from OGG/Opus voice
                # payloads; for the mp3 this bot actually sends it stores the
                # voice with duration=0 (observed live 2026-07-09), so duration
                # proves nothing here. The real boundary is acceptance (voice +
                # file_id above) and an audio mime_type.
                if message.voice.mime_type:
                    assert "audio" in message.voice.mime_type, (
                        f"unexpected voice mime_type: {message.voice.mime_type!r}"
                    )
            finally:
                await bot.delete_message(
                    chat_id=live_telegram_test_chat_id,
                    message_id=message.message_id,
                )
    finally:
        await service.close()
