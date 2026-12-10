"""Live-test environment scrubbing, settings build, and credential/setup helpers.

Extracted from ``tests/live/conftest.py`` so the pytest glue there stays thin and
the offline guards import a stable support API instead of conftest internals.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.conftest import LIVE_ENV_ALLOWLIST
from yki.config import Settings
from yki.defaults import (
    ALLOWED_LLM_PROVIDERS,
    DEFAULT_CODEX_REASONING_EFFORT,
    DEFAULT_GOOGLE_BATCH_GCS_BUCKET,
    DEFAULT_GOOGLE_BATCH_POLL_INTERVAL_SEC,
    DEFAULT_GOOGLE_TEXT_MODEL,
    DEFAULT_GOOGLE_VERTEX_LOCATION,
    DEFAULT_GOOGLE_REASONING_EFFORT,
    DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE,
    DEFAULT_KORP_BASE_URL,
    DEFAULT_KORP_FREQUENCY_STRATEGY,
    DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING,
    DEFAULT_OPENAI_REASONING_EFFORT,
    DEFAULT_SUPPLY_WORKER_COUNT,
    DEFAULT_TEXT_MODEL,
    DEFAULT_TTS_MODEL,
)


def _require_explicit_live_provider() -> str:
    """Return the explicitly selected provider or hard-fail (never skip).

    Live acceptance requires explicit ``YKI_LLM_PROVIDER`` (LT11). A missing or
    invalid value must fail the session instead of skipping the whole suite, so
    a full run cannot report green-with-skips on a misconfigured environment.
    """
    provider = os.getenv("YKI_LLM_PROVIDER", "").strip().lower()
    if not provider:
        pytest.fail(
            "YKI_LLM_PROVIDER must be set explicitly for live tests; "
            "a live scope must not pass via skip.",
            pytrace=False,
        )
    if provider not in ALLOWED_LLM_PROVIDERS:
        pytest.fail(
            f"YKI_LLM_PROVIDER must be one of {sorted(ALLOWED_LLM_PROVIDERS)} for live tests; "
            f"got {provider!r}.",
            pytrace=False,
        )
    return provider


@contextmanager
def _sanitized_live_environ() -> Iterator[None]:
    """Remove ambient ``YKI_*`` variables outside the live allowlist.

    ``live_settings`` is a session-scoped fixture that builds ``Settings`` directly
    from the process environment, so the function-scoped ``isolate_settings_sources``
    scrub in ``tests/conftest.py`` is not guaranteed to run first. This context
    manager makes the scrub explicit at settings-build time so that only the
    provider plus the static credential allowlist can survive (LT12/LT13). The
    caller must export only credentials needed by the approved scope; everything
    else falls back to ``src/yki/defaults.py`` (LT15). Removed variables are
    restored on exit.
    """
    removed: dict[str, str] = {}
    for key in list(os.environ):
        if key.startswith("YKI_") and key not in LIVE_ENV_ALLOWLIST:
            removed[key] = os.environ.pop(key)
    try:
        yield
    finally:
        os.environ.update(removed)


def build_live_settings(provider: str) -> Settings:
    """Build session-safe live ``Settings`` from allowlisted env plus defaults.

    Provider/credential variables come from the explicitly exported environment;
    every other setting must resolve to its ``src/yki/defaults.py`` value so that
    ambient shell state cannot silently change cost, transport, or retry behavior.
    """
    with _sanitized_live_environ():
        settings = Settings(_env_file=None)

    # Provider/credential path: driven by allowlisted env (LT12/LT13).
    assert settings.llm_provider == provider
    assert settings.text_model == DEFAULT_TEXT_MODEL
    assert settings.google_text_model == DEFAULT_GOOGLE_TEXT_MODEL
    assert settings.google_vertex_location == DEFAULT_GOOGLE_VERTEX_LOCATION

    # Non-token / behavior-critical settings must come from defaults (LT15):
    # ambient YKI_* must not be able to change cost, transport, or retry paths.
    assert settings.codex_reasoning_effort == DEFAULT_CODEX_REASONING_EFFORT
    assert settings.openai_reasoning_effort == DEFAULT_OPENAI_REASONING_EFFORT
    assert settings.google_reasoning_effort == DEFAULT_GOOGLE_REASONING_EFFORT
    expected_effort = {
        "codex": DEFAULT_CODEX_REASONING_EFFORT,
        "openai": DEFAULT_OPENAI_REASONING_EFFORT,
        "google": DEFAULT_GOOGLE_REASONING_EFFORT,
    }[provider]
    assert settings.reasoning_effort == expected_effort
    assert settings.topic_seeds_reasoning_effort == expected_effort
    assert settings.llm_max_output_tokens_retry_ceiling == (
        DEFAULT_LLM_MAX_OUTPUT_TOKENS_RETRY_CEILING
    )
    assert settings.initial_anchor_bootstrap_size == DEFAULT_INITIAL_ANCHOR_BOOTSTRAP_SIZE
    assert settings.supply_worker_count == DEFAULT_SUPPLY_WORKER_COUNT
    assert settings.google_batch_poll_interval_sec == DEFAULT_GOOGLE_BATCH_POLL_INTERVAL_SEC
    # Live tests intentionally share the production-derived GCS bucket (empty
    # default -> bucket derived from the service-account project). Ambient env
    # must not silently point live batch traffic elsewhere; the shared-bucket
    # consequences (bot stopped during runs, post-run blob cleanup) are
    # contract-governed (LT18/LT19a).
    assert settings.google_batch_gcs_bucket == DEFAULT_GOOGLE_BATCH_GCS_BUCKET
    assert settings.korp_base_url == DEFAULT_KORP_BASE_URL
    assert settings.korp_frequency_strategy == DEFAULT_KORP_FREQUENCY_STRATEGY
    assert settings.tts_model == DEFAULT_TTS_MODEL
    return settings


def _require_live_openai_api_key(settings: Settings) -> str:
    """Return the OpenAI key or hard-fail setup (never skip).

    TTS live tests are their own explicit inventory boundary (LT7a/LT13). A missing
    key must fail the affected nodeid instead of silently skipping, so a full
    live run cannot report green-with-skips when the credential is absent.
    """
    if not settings.openai_api_key:
        pytest.fail(
            "YKI_OPENAI_API_KEY is required for live OpenAI-backed tests; "
            "full provider/TTS acceptance must not pass via skip.",
            pytrace=False,
        )
    return settings.openai_api_key


def _require_live_telegram_token(settings: Settings) -> str:
    """Return the Telegram bot token or hard-fail (never skip).

    Used by the opt-in real Telegram voice-delivery canary.
    """
    if not settings.telegram_token:
        pytest.fail(
            "YKI_TELEGRAM_TOKEN is required for the live Telegram delivery canary.",
            pytrace=False,
        )
    return settings.telegram_token


def _require_live_telegram_test_chat_id(settings: Settings) -> int:
    """Return the first numeric access selector as the delivery chat (fail if absent)."""
    selectors = (
        *settings.allowed_user_ids,
        *settings.untrusted_user_ids,
    )
    ids = [selector for selector in selectors if type(selector) is int]
    if not ids:
        pytest.fail(
            "YKI_ALLOWED_USER_IDS or YKI_UNTRUSTED_USER_IDS must contain at least one "
            "numeric id for the live Telegram delivery canary (used as the target chat).",
            pytrace=False,
        )
    return ids[0]


def _close_live_resource(resource: object) -> None:
    """Best-effort synchronous close for a session-scoped async resource.

    Session teardown runs outside any event loop, so an awaitable ``close()`` is
    driven to completion via ``asyncio.run``. Failures during close must never
    crash the session, so they are swallowed with a debug log.
    """
    close = getattr(resource, "close", None)
    if not callable(close):
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            asyncio.run(result)
    except Exception as exc:  # noqa: BLE001 - teardown must not crash the session
        logging.getLogger(__name__).debug("live resource close failed: %s", exc)
