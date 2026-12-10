"""Tests for bounded shared-supply and application shutdown behavior."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from yki.bot.app import _shutdown_resources
from yki.core.prefetch import SharedSupplyService
from yki.core.prefetch.demand import DemandForwardingResult


class _FakeStore:
    def __init__(self) -> None:
        self.closed = False
        self.released_prefix = ""

    async def close(self) -> None:
        self.closed = True

    async def release_supply_work_leases(self, owner_prefix: str) -> int:
        self.released_prefix = owner_prefix
        return 0


async def _long_running_task() -> None:
    await asyncio.sleep(60)


class TestSupplyShutdown:
    async def test_clear_user_waits_for_reconciliation_then_withdraws_and_deletes(self):
        events: list[str] = []
        reconciliation_started = asyncio.Event()
        allow_reconciliation_to_finish = asyncio.Event()

        class _Forwarder:
            async def forward_pending_outboxes(self, *, now):
                return DemandForwardingResult(delivered=0, failed=0)

            async def reconcile_all_managed_users(self, *, now):
                events.append("reconcile_started")
                reconciliation_started.set()
                await allow_reconciliation_to_finish.wait()
                events.append("reconcile_finished")
                return DemandForwardingResult(delivered=0, failed=0)

            async def withdraw_user(self, user_id, *, now):
                events.append(f"withdraw:{user_id}")

        class _DBManager:
            async def delete_user(self, user_id):
                events.append(f"delete:{user_id}")

        service = SharedSupplyService(
            store=_FakeStore(),  # type: ignore[arg-type]
            db_manager=_DBManager(),  # type: ignore[arg-type]
            shared_inventory=SimpleNamespace(),  # type: ignore[arg-type]
            candidate_executor=lambda candidate: None,
            recovery=SimpleNamespace(),  # type: ignore[arg-type]
            demand_forwarder=_Forwarder(),  # type: ignore[arg-type]
        )
        reconcile_task = asyncio.create_task(service.reconcile())
        await reconciliation_started.wait()
        clear_task = asyncio.create_task(service.clear_user(111))
        await asyncio.sleep(0)

        assert events == ["reconcile_started"]

        allow_reconciliation_to_finish.set()
        await reconcile_task
        assert await clear_task is True
        assert events == [
            "reconcile_started",
            "reconcile_finished",
            "withdraw:111",
            "delete:111",
        ]

    async def test_clear_user_fails_closed_after_shutdown_starts(self):
        service = SharedSupplyService(
            store=_FakeStore(),  # type: ignore[arg-type]
            db_manager=SimpleNamespace(),  # type: ignore[arg-type]
            shared_inventory=SimpleNamespace(),  # type: ignore[arg-type]
            candidate_executor=lambda candidate: None,
            recovery=SimpleNamespace(),  # type: ignore[arg-type]
        )
        service._closing = True

        with pytest.raises(RuntimeError, match="withdrawal was not performed"):
            await service.clear_user(111)

    async def test_shutdown_waits_for_an_inflight_user_clear_before_store_close(self):
        withdraw_started = asyncio.Event()
        allow_withdraw_to_finish = asyncio.Event()
        events: list[str] = []

        class _Forwarder:
            async def withdraw_user(self, user_id, *, now):
                events.append("withdraw_started")
                withdraw_started.set()
                await allow_withdraw_to_finish.wait()
                events.append("withdraw_finished")

        class _DBManager:
            async def delete_user(self, user_id):
                events.append("user_deleted")

        class _Store(_FakeStore):
            async def close(self):
                events.append("store_closed")
                await super().close()

        store = _Store()
        service = SharedSupplyService(
            store=store,  # type: ignore[arg-type]
            db_manager=_DBManager(),  # type: ignore[arg-type]
            shared_inventory=SimpleNamespace(),  # type: ignore[arg-type]
            candidate_executor=lambda candidate: None,
            recovery=SimpleNamespace(),  # type: ignore[arg-type]
            demand_forwarder=_Forwarder(),  # type: ignore[arg-type]
        )
        clear_task = asyncio.create_task(service.clear_user(111))
        await withdraw_started.wait()
        close_task = asyncio.create_task(service.close())
        await asyncio.sleep(0)

        assert store.closed is False

        allow_withdraw_to_finish.set()
        assert await clear_task is True
        await close_task
        assert events == [
            "withdraw_started",
            "withdraw_finished",
            "user_deleted",
            "store_closed",
        ]

    async def test_close_cancels_stuck_worker_and_closes_store(self, monkeypatch):
        import yki.core.prefetch.service as service_module

        monkeypatch.setattr(service_module, "DEFAULT_SUPPLY_CLOSE_TIMEOUT_SEC", 0.01)
        store = _FakeStore()
        service = SharedSupplyService(
            store=store,  # type: ignore[arg-type]
            db_manager=SimpleNamespace(),  # type: ignore[arg-type]
            shared_inventory=SimpleNamespace(),  # type: ignore[arg-type]
            candidate_executor=lambda candidate: None,
            recovery=SimpleNamespace(),  # type: ignore[arg-type]
        )
        task = asyncio.create_task(_long_running_task())
        service._tasks["worker:0"] = task

        await service.close()

        assert store.closed is True
        assert task.cancelled()
        assert service._tasks == {}

    async def test_stop_releases_workers_and_leases_without_closing_shared_store(self):
        store = _FakeStore()
        service = SharedSupplyService(
            store=store,  # type: ignore[arg-type]
            db_manager=SimpleNamespace(),  # type: ignore[arg-type]
            shared_inventory=SimpleNamespace(),  # type: ignore[arg-type]
            candidate_executor=lambda candidate: None,
            recovery=SimpleNamespace(),  # type: ignore[arg-type]
        )

        await service.stop()

        assert service.closing is True
        assert store.released_prefix.startswith("proc-")
        assert store.closed is False

        await service.close()
        assert store.closed is True


class TestAppShutdownOrder:
    async def test_shutdown_closes_resources_in_safe_order(self):
        order: list[str] = []

        class _Close:
            def __init__(self, name: str) -> None:
                self.name = name

            async def close(self) -> None:
                order.append(self.name)

            async def stop(self) -> None:
                order.append(self.name)

        class _DBManager:
            async def close_all(self) -> None:
                order.append("db_manager")

        app = SimpleNamespace(
            bot_data={
                "supply": _Close("supply"),
                "llm": _Close("llm"),
                "service_repo": _Close("service_repo"),
                "tts": _Close("tts"),
                "korp": _Close("korp"),
                "shared_inventory": _Close("shared_inventory"),
                "db_manager": _DBManager(),
            }
        )

        await _shutdown_resources(app)  # type: ignore[arg-type]

        assert order == [
            "supply",
            "llm",
            "service_repo",
            "tts",
            "korp",
            "shared_inventory",
            "db_manager",
        ]

    async def test_shutdown_continues_after_one_resource_fails(self, caplog):
        order: list[str] = []

        class _Close:
            def __init__(self, name: str, *, fail: bool = False) -> None:
                self.name = name
                self.fail = fail

            async def close(self) -> None:
                order.append(self.name)
                if self.fail:
                    raise RuntimeError(f"{self.name} close failed")

            async def stop(self) -> None:
                await self.close()

        class _DBManager:
            async def close_all(self) -> None:
                order.append("db_manager")

        app = SimpleNamespace(
            bot_data={
                "supply": _Close("supply", fail=True),
                "service_repo": _Close("service_repo"),
                "llm": _Close("llm"),
                "tts": _Close("tts"),
                "korp": _Close("korp"),
                "trace_sink": _Close("trace_sink"),
                "shared_inventory": _Close("shared_inventory"),
                "db_manager": _DBManager(),
            }
        )

        await _shutdown_resources(app)  # type: ignore[arg-type]

        assert order == [
            "supply",
            "llm",
            "service_repo",
            "tts",
            "korp",
            "trace_sink",
            "shared_inventory",
            "db_manager",
        ]
        assert "Failed to close resource 'supply'" in caplog.text
