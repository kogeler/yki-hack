"""Live-test LLM client factory.

Extracted from ``tests/live/conftest.py`` so the pytest glue there stays thin.
The factory deliberately delegates to the application bootstrap so live tests
cannot drift onto provider wiring that production never uses.
"""

from __future__ import annotations

import pytest

from yki.bot.app import _build_llm_client
from yki.config import Settings
from yki.db.service_repo import ServiceRepo
from yki.llm.client import LLMClient
from yki.llm.trace_sink import LLMTraceSink


def _create_live_llm_client(
    live_settings: Settings,
    *,
    fail_on_missing_credentials: bool,
    trace_sink: "LLMTraceSink | None" = None,
    service_repo: ServiceRepo | None = None,
) -> LLMClient | None:
    """Create the live LLM client for the selected provider.

    With ``fail_on_missing_credentials=True`` a missing credential hard-fails
    setup via ``pytest.fail`` (never a skip — LT11/LT13: a full live run must
    not report green-with-skips). With ``False`` it returns ``None`` so
    non-pytest callers can branch.
    """
    try:
        return _build_llm_client(
            live_settings,
            trace_sink=trace_sink,
            service_repo=service_repo,
        )
    except ValueError as exc:
        if fail_on_missing_credentials:
            pytest.fail(
                f"{exc}; LLM-backed live nodeids must fail, not skip (LT11/LT13).",
                pytrace=False,
            )
        return None
