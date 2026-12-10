"""Tests for DBManager connection cleanup."""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from yki.db.manager import DBManager


@pytest.mark.asyncio
class TestDBManagerCleanup:
    async def test_close_connection_stops_worker_thread(self, tmp_path):
        mgr = DBManager(tmp_path / "dbs")
        db = await mgr.get_db(111)

        worker = getattr(db, "_thread", None)
        assert worker is not None, "aiosqlite connection should have a worker thread"
        assert worker.is_alive()

        await mgr.close_all()

        assert not worker.is_alive(), "Worker thread should be stopped after close"

    async def test_close_all_clears_connections(self, tmp_path):
        mgr = DBManager(tmp_path / "dbs")
        await mgr.get_db(111)
        await mgr.get_db(222)

        assert len(mgr._connections) == 2

        await mgr.close_all()

        assert len(mgr._connections) == 0

    async def test_get_db_after_close_creates_new_connection(self, tmp_path):
        mgr = DBManager(tmp_path / "dbs")
        db1 = await mgr.get_db(111)
        await mgr.close_all()

        db2 = await mgr.get_db(111)
        assert db2 is not db1

        await mgr.close_all()

    async def test_get_db_create_false_does_not_create_missing_file(self, tmp_path):
        mgr = DBManager(tmp_path / "dbs")

        db = await mgr.get_db(111, create=False)

        assert db is None
        assert not (tmp_path / "dbs" / "111.sqlite").exists()
        assert mgr.list_user_ids() == []

    async def test_concurrent_get_db_single_connection(self, tmp_path, monkeypatch):
        """F-01-3 (FS05): two concurrent get_db of the same user open exactly
        one connection — no leaked aiosqlite worker thread."""
        mgr = DBManager(tmp_path / "dbs")
        connect_calls: list[object] = []
        original_connect = aiosqlite.connect

        def counting_connect(*args, **kwargs):
            conn = original_connect(*args, **kwargs)
            connect_calls.append(conn)
            return conn

        monkeypatch.setattr("yki.db.manager.aiosqlite.connect", counting_connect)

        db1, db2 = await asyncio.gather(mgr.get_db(111), mgr.get_db(111))

        assert db1 is db2
        assert len(connect_calls) == 1
        await mgr.close_all()

    async def test_delete_user_racing_get_db_keeps_file_deleted(self, tmp_path, monkeypatch):
        """FF03.2: delete_user interleaving between get_db(create=False)'s
        existence check and its connect must not recreate the file or leave a
        connection cached — close+unlink take the same per-user init lock."""
        mgr = DBManager(tmp_path / "dbs")
        db_path = tmp_path / "dbs" / "111.sqlite"
        await mgr.get_db(111)
        await mgr.close_all()
        assert db_path.exists()

        original_connect = aiosqlite.connect
        connect_entered = asyncio.Event()
        release_connect = asyncio.Event()

        async def gated_connect(*args, **kwargs):
            connect_entered.set()
            await release_connect.wait()
            return await original_connect(*args, **kwargs)

        monkeypatch.setattr("yki.db.manager.aiosqlite.connect", gated_connect)

        # get_db passed its existence check and is paused inside connect...
        get_task = asyncio.create_task(mgr.get_db(111, create=False))
        await asyncio.wait_for(connect_entered.wait(), timeout=5)
        # ...while delete_user runs concurrently.
        delete_task = asyncio.create_task(mgr.delete_user(111))
        await asyncio.sleep(0.05)
        release_connect.set()
        await asyncio.wait_for(get_task, timeout=5)
        await asyncio.wait_for(delete_task, timeout=5)

        file_recreated = db_path.exists()
        connection_cached = 111 in mgr._connections
        # Close before asserting: a cached connection in the failure mode
        # would otherwise leak its worker thread and hang interpreter exit.
        await mgr.close_all()
        assert not file_recreated, "deletion must win — no recreated empty DB file"
        assert not connection_cached, "no connection may stay cached after delete"

        monkeypatch.setattr("yki.db.manager.aiosqlite.connect", original_connect)
        assert await mgr.get_db(111, create=False) is None

    async def test_get_db_migration_failure_closes_connection(self, tmp_path, monkeypatch):
        """F-01-3 (FS05): a failed initialization closes the half-open
        connection (worker thread stopped) and caches nothing."""
        mgr = DBManager(tmp_path / "dbs")
        opened: list[object] = []
        original_connect = aiosqlite.connect

        def capturing_connect(*args, **kwargs):
            conn = original_connect(*args, **kwargs)
            opened.append(conn)
            return conn

        monkeypatch.setattr("yki.db.manager.aiosqlite.connect", capturing_connect)

        async def _bad_migrations(db):
            raise RuntimeError("migration failed")

        monkeypatch.setattr("yki.db.manager.apply_migrations", _bad_migrations)

        with pytest.raises(RuntimeError, match="migration failed"):
            await mgr.get_db(111)

        assert 111 not in mgr._connections
        assert len(opened) == 1
        worker = getattr(opened[0], "_thread", None)
        assert worker is not None
        assert not worker.is_alive(), "failed init must not leak the worker thread"
