"""Contract guards for the current agent-handbook timeout inventory."""

from __future__ import annotations

from pathlib import Path

from tests.live_support import prefetch_helpers
from yki import prefetch_state
from yki.bot import conversation
from yki.core.prefetch import service
from yki.defaults import (
    DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC,
    DEFAULT_DEMAND_SOURCE_LEASE_DAYS,
)

ROOT = Path(__file__).resolve().parents[2]


def _inventory() -> str:
    return (
        (ROOT / "doc" / "agents" / "handbook.md")
        .read_text(encoding="utf-8")
        .split("## 16. Timeout Inventory", maxsplit=1)[1]
    )


def test_timeout_inventory_names_current_supply_and_lesson_durations() -> None:
    inventory = _inventory()
    expected = (
        "WORK_LEASE_TTL_SEC",
        "WORK_LEASE_HEARTBEAT_SEC",
        "DEFAULT_SUPPLY_POLL_INTERVAL_SEC",
        "DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC",
        "DEFAULT_DEMAND_SOURCE_LEASE_DAYS",
        "DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC",
        "LESSON_WAIT_POLL_INTERVAL_SEC",
        "LIVE_WAIT_FOR_INVENTORY_TIMEOUT_SEC",
    )
    assert all(f"`{name}`" in inventory for name in expected)
    assert prefetch_state.WORK_LEASE_TTL_SEC == 120
    assert prefetch_state.WORK_LEASE_HEARTBEAT_SEC == 40
    assert service.DEFAULT_SUPPLY_POLL_INTERVAL_SEC == 5.0
    assert DEFAULT_DEMAND_RECONCILE_INTERVAL_SEC == 5.0
    assert DEFAULT_DEMAND_SOURCE_LEASE_DAYS == 14
    assert service.DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC == 10.0
    assert conversation.LESSON_WAIT_POLL_INTERVAL_SEC == 0.35
    assert prefetch_helpers.LIVE_WAIT_FOR_INVENTORY_TIMEOUT_SEC == 21600.0
    assert "LIVE_WAIT_FOR_CARD_TIMEOUT_SEC" not in inventory
    assert "_wait_for_unpresented_card" not in inventory


def test_wait_literals_are_named_constants() -> None:
    supply_source = Path(service.__file__).read_text(encoding="utf-8")
    conversation_source = Path(conversation.__file__).read_text(encoding="utf-8")
    assert "asyncio.sleep(5.0)" not in supply_source
    assert "asyncio.sleep(0.35)" not in conversation_source
    assert "asyncio.sleep(LESSON_WAIT_POLL_INTERVAL_SEC)" in conversation_source


def test_database_wal_retry_inventory_matches_current_repositories() -> None:
    inventory = _inventory()
    expected_rows = (
        "Per-user WAL negotiation retry",
        "Shared-inventory WAL negotiation retry",
        "Service WAL negotiation retry",
        "LLM-trace WAL negotiation retry",
    )
    assert all(row in inventory for row in expected_rows)

    expected_retry_shapes = {
        "src/yki/db/migrations.py": ("for attempt in range(5)", "0.05 * (2**attempt)"),
        "src/yki/db/shared_inventory_repo.py": ("for attempt in range(20)", "sleep(0.05)"),
        "src/yki/db/service_repo.py": ("for attempt in range(5)", "0.05 * (2**attempt)"),
        "src/yki/db/llm_trace_repo.py": ("for attempt in range(5)", "0.05 * (2**attempt)"),
    }
    for relative_path, snippets in expected_retry_shapes.items():
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        assert all(snippet in source for snippet in snippets), relative_path
