"""Text-to-speech service with on-disk cache."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import shutil
from pathlib import Path

from openai import AsyncOpenAI

from yki.core.models import Mode, TTSSpeed

LOGGER = logging.getLogger(__name__)
TTS_SPEED_VALUES: dict[TTSSpeed, float] = {
    TTSSpeed.SLOW: 0.85,
    TTSSpeed.NORMAL: 1.0,
    TTSSpeed.FAST: 1.2,
}
TTS_INSTRUCTIONS = (
    "Read this Finnish text clearly with natural pacing. "
    "If it is a dialogue, use subtle intonation contrast between alternating lines. "
    "Treat a leading em dash as visual turn punctuation and do not pronounce it. "
    "Do not pronounce legacy speaker prefixes such as 'A:' or 'B:'."
)
TTS_RESPONSE_FORMAT = "mp3"
TTS_CACHE_KEY_VERSION = 2


class OpenAITTSService:
    """Generate card audio with OpenAI and reuse cached files."""

    def __init__(
        self,
        api_key: str,
        model: str,
        cache_dir: Path,
        voice: str = "alloy",
    ) -> None:
        normalized_api_key = api_key.strip()
        if not normalized_api_key:
            raise ValueError("YKI_OPENAI_API_KEY must be set for TTS")
        self._client = AsyncOpenAI(api_key=normalized_api_key)
        self._model = model
        self._voice = voice
        self._cache_dir = cache_dir

    async def close(self) -> None:
        """Close underlying OpenAI HTTP resources if supported by SDK/client mock."""
        close_method = getattr(self._client, "close", None)
        if close_method is None:
            return
        maybe_awaitable = close_method()
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable

    async def get_or_create_card_audio(
        self,
        *,
        user_id: int,
        mode: Mode,
        content_fi: str,
        speed: TTSSpeed = TTSSpeed.NORMAL,
    ) -> bytes:
        """Return cached audio for Finnish card block, or generate and persist it."""
        content = content_fi.strip()
        if not content:
            raise ValueError("content_fi must not be empty")

        cache_path = self._cache_path(
            user_id=user_id,
            mode=mode,
            content_fi=content,
            speed=speed,
        )
        if cache_path.exists():
            LOGGER.debug("TTS cache hit path=%s", cache_path)
            return cache_path.read_bytes()

        LOGGER.debug(
            "TTS cache miss user_id=%s mode=%s speed=%s content_len=%d path=%s",
            user_id,
            mode.value,
            speed.value,
            len(content),
            cache_path,
        )
        audio = await self._synthesize(content, speed=speed)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_suffix(".tmp")
        tmp_path.write_bytes(audio)
        tmp_path.replace(cache_path)
        return audio

    async def clear_user_cache(self, user_id: int) -> bool:
        """Delete all cached TTS files for a user. Returns True if anything was removed."""
        user_dir = self._cache_dir / str(user_id)
        if not user_dir.exists():
            return False
        await asyncio.to_thread(shutil.rmtree, user_dir)
        LOGGER.debug("TTS cache cleared user_id=%s path=%s", user_id, user_dir)
        return True

    async def _synthesize(self, content_fi: str, *, speed: TTSSpeed) -> bytes:
        response = await self._client.audio.speech.create(
            model=self._model,
            voice=self._voice,
            input=content_fi,
            response_format=TTS_RESPONSE_FORMAT,
            speed=TTS_SPEED_VALUES[speed],
            instructions=TTS_INSTRUCTIONS,
        )
        audio = response.read()
        if not isinstance(audio, bytes):
            raise RuntimeError("OpenAI TTS returned non-bytes payload")
        return audio

    def _cache_path(
        self,
        *,
        user_id: int,
        mode: Mode,
        content_fi: str,
        speed: TTSSpeed,
    ) -> Path:
        cache_key = self._cache_key(mode=mode, content_fi=content_fi, speed=speed)
        return self._cache_dir / str(user_id) / mode.value / speed.value / f"{cache_key}.mp3"

    def _cache_key(self, *, mode: Mode, content_fi: str, speed: TTSSpeed) -> str:
        instruction_hash = hashlib.sha256(TTS_INSTRUCTIONS.encode("utf-8")).hexdigest()
        provider_speed = TTS_SPEED_VALUES[speed]
        raw = (
            f"v{TTS_CACHE_KEY_VERSION}|{instruction_hash}|{mode.value}|{self._model}|"
            f"{self._voice}|{speed.value}|{provider_speed}|{TTS_RESPONSE_FORMAT}|{content_fi}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
