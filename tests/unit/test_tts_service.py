"""Tests for on-demand TTS service and cache behavior."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from yki.audio import tts as tts_module
from yki.audio.tts import TTS_INSTRUCTIONS, OpenAITTSService
from yki.core.models import Mode, TTSSpeed
from yki.defaults import DEFAULT_TTS_MODEL


class _FakeBinaryResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class _FakeSpeechAPI:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeBinaryResponse(self.payload)


class TestOpenAITTSService:
    def test_empty_yki_key_is_rejected_without_ambient_fallback(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "ambient-key-must-not-be-used")

        with pytest.raises(ValueError, match="YKI_OPENAI_API_KEY"):
            OpenAITTSService(
                api_key=" ",
                model=DEFAULT_TTS_MODEL,
                cache_dir=tmp_path / "tts-cache",
            )

    async def test_cache_miss_then_hit_reuses_file(self, tmp_path):
        cache_dir = tmp_path / "tts-cache"
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=cache_dir,
        )
        speech = _FakeSpeechAPI(payload=b"audio-v1")
        service._client = SimpleNamespace(  # type: ignore[assignment]
            audio=SimpleNamespace(speech=speech),
        )

        first = await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.YKI,
            content_fi="A: Hei!\nB: Hei!",
            speed=TTSSpeed.NORMAL,
        )
        assert first == b"audio-v1"
        assert len(speech.calls) == 1

        speech.payload = b"audio-v2"
        second = await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.YKI,
            content_fi="A: Hei!\nB: Hei!",
            speed=TTSSpeed.NORMAL,
        )
        assert second == b"audio-v1"
        assert len(speech.calls) == 1
        assert len(list((cache_dir / "111" / "yki" / "normal").glob("*.mp3"))) == 1
        assert speech.calls[0]["speed"] == 1.0
        assert speech.calls[0]["instructions"] == TTS_INSTRUCTIONS

    async def test_cache_isolated_by_mode(self, tmp_path):
        cache_dir = tmp_path / "tts-cache"
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=cache_dir,
        )
        speech = _FakeSpeechAPI(payload=b"audio")
        service._client = SimpleNamespace(  # type: ignore[assignment]
            audio=SimpleNamespace(speech=speech),
        )

        await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )
        await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.REAL_LIFE,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )

        assert len(speech.calls) == 2
        assert len(list((cache_dir / "111" / "yki" / "normal").glob("*.mp3"))) == 1
        assert len(list((cache_dir / "111" / "real_life" / "normal").glob("*.mp3"))) == 1

    async def test_cache_isolated_by_speed(self, tmp_path):
        cache_dir = tmp_path / "tts-cache"
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=cache_dir,
        )
        speech = _FakeSpeechAPI(payload=b"audio")
        service._client = SimpleNamespace(  # type: ignore[assignment]
            audio=SimpleNamespace(speech=speech),
        )

        await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.SLOW,
        )
        await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.FAST,
        )

        assert len(speech.calls) == 2
        assert len(list((cache_dir / "111" / "yki" / "slow").glob("*.mp3"))) == 1
        assert len(list((cache_dir / "111" / "yki" / "fast").glob("*.mp3"))) == 1

    def test_cache_identity_includes_instruction_text(self, tmp_path, monkeypatch):
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=tmp_path / "tts-cache",
        )
        original = service._cache_key(
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )

        monkeypatch.setattr(tts_module, "TTS_INSTRUCTIONS", "Read more slowly.")

        changed = service._cache_key(
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )
        assert changed != original

    def test_cache_identity_includes_provider_speed_value(self, tmp_path, monkeypatch):
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=tmp_path / "tts-cache",
        )
        original = service._cache_key(
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )

        monkeypatch.setitem(tts_module.TTS_SPEED_VALUES, TTSSpeed.NORMAL, 0.95)

        changed = service._cache_key(
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )
        assert changed != original

    async def test_empty_phrase_rejected(self, tmp_path):
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=tmp_path / "tts-cache",
        )
        with pytest.raises(ValueError, match="must not be empty"):
            await service.get_or_create_card_audio(
                user_id=111,
                mode=Mode.YKI,
                content_fi=" ",
            )

    async def test_clear_user_cache_removes_only_target_user_dir(self, tmp_path):
        cache_dir = tmp_path / "tts-cache"
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=cache_dir,
        )
        speech = _FakeSpeechAPI(payload=b"audio")
        service._client = SimpleNamespace(  # type: ignore[assignment]
            audio=SimpleNamespace(speech=speech),
        )

        await service.get_or_create_card_audio(
            user_id=111,
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )
        await service.get_or_create_card_audio(
            user_id=222,
            mode=Mode.YKI,
            content_fi="Kiitos",
            speed=TTSSpeed.NORMAL,
        )
        assert (cache_dir / "111").exists()
        assert (cache_dir / "222").exists()

        removed = await service.clear_user_cache(111)

        assert removed is True
        assert not (cache_dir / "111").exists()
        assert (cache_dir / "222").exists()

    async def test_atomic_write_no_partial_file_on_error(self, tmp_path, monkeypatch):
        """If synthesis fails mid-write, no .tmp or partial cache file should remain."""
        cache_dir = tmp_path / "tts-cache"
        speech = _FakeSpeechAPI(payload=b"audio-v1")
        service = OpenAITTSService(
            api_key="test-key",
            model=DEFAULT_TTS_MODEL,
            cache_dir=cache_dir,
        )
        service._client = SimpleNamespace(audio=SimpleNamespace(speech=speech))

        async def _failing_synthesize(content_fi, *, speed):
            raise RuntimeError("Simulated TTS failure")

        monkeypatch.setattr(service, "_synthesize", _failing_synthesize)

        with pytest.raises(RuntimeError, match="Simulated TTS failure"):
            await service.get_or_create_card_audio(
                user_id=111,
                mode=Mode.YKI,
                content_fi="Hei!",
                speed=TTSSpeed.NORMAL,
            )

        # No .tmp files should be left behind
        if cache_dir.exists():
            tmp_files = list(cache_dir.rglob("*.tmp"))
            assert tmp_files == [], f"Leftover .tmp files: {tmp_files}"
