"""Per-user SQLite database manager."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from pathlib import Path
from typing import Literal, overload

import aiosqlite

from yki.db.migrations import apply_migrations

LOGGER = logging.getLogger(__name__)


class DBManager:
    """Creates and manages per-user SQLite database connections."""

    def __init__(self, db_dir: Path) -> None:
        self._db_dir = db_dir
        self._connections: dict[int, aiosqlite.Connection] = {}
        self._init_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    def _db_path(self, user_id: int) -> Path:
        return self._db_dir / f"{user_id}.sqlite"

    @overload
    async def get_db(
        self,
        user_id: int,
        *,
        create: Literal[True] = True,
    ) -> aiosqlite.Connection: ...

    @overload
    async def get_db(
        self,
        user_id: int,
        *,
        create: Literal[False],
    ) -> aiosqlite.Connection | None: ...

    async def get_db(
        self,
        user_id: int,
        *,
        create: bool = True,
    ) -> aiosqlite.Connection | None:
        """Get a database connection for the given user, optionally without creating it."""
        if user_id in self._connections:
            LOGGER.debug("Reusing DB connection user_id=%s", user_id)
            return self._connections[user_id]

        async with self._init_locks[user_id]:
            existing = self._connections.get(user_id)
            if existing is not None:
                LOGGER.debug("Reusing DB connection user_id=%s", user_id)
                return existing

            db_path = self._db_path(user_id)
            if not create and not db_path.exists():
                LOGGER.debug("User DB absent; not creating connection user_id=%s", user_id)
                return None

            self._db_dir.mkdir(parents=True, exist_ok=True)
            LOGGER.debug("Opening DB connection user_id=%s path=%s", user_id, db_path)
            db = await aiosqlite.connect(db_path)
            try:
                db.row_factory = aiosqlite.Row
                await apply_migrations(db)
            except BaseException:
                # A half-initialized connection would leak its worker thread.
                await self._close_connection(db)
                raise
            self._connections[user_id] = db
            LOGGER.info("DB connection initialized user_id=%s", user_id)
            return db

    async def close_all(self) -> None:
        """Close all open database connections."""
        LOGGER.debug("Closing all DB connections count=%d", len(self._connections))
        for db in self._connections.values():
            await self._close_connection(db)
        self._connections.clear()
        LOGGER.debug("All DB connections closed")

    async def close_user(self, user_id: int) -> None:
        """Close a specific user's database connection."""
        if user_id in self._connections:
            LOGGER.debug("Closing DB connection user_id=%s", user_id)
            await self._close_connection(self._connections[user_id])
            del self._connections[user_id]

    async def delete_user(self, user_id: int) -> None:
        """Close and delete a specific user's SQLite database files."""
        db_path = self._db_path(user_id)
        # Same lock as get_db: deletion must not interleave with its
        # existence-check-then-connect, which would recreate the file and
        # cache a connection to an empty database.
        async with self._init_locks[user_id]:
            await self.close_user(user_id)

            deleted_any = False
            for path in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue
                deleted_any = True

        if deleted_any:
            LOGGER.warning("Deleted user DB files user_id=%s path=%s", user_id, db_path)
        else:
            LOGGER.debug("User DB files already absent user_id=%s path=%s", user_id, db_path)

    def db_exists(self, user_id: int) -> bool:
        """Check if a database file exists for the given user."""
        return self._db_path(user_id).exists()

    def list_user_ids(self) -> list[int]:
        """List known user IDs from open connections and on-disk DB files."""
        known_ids = set(self._connections)
        if self._db_dir.exists():
            for path in self._db_dir.glob("*.sqlite"):
                try:
                    known_ids.add(int(path.stem))
                except ValueError:
                    LOGGER.debug("Ignoring unexpected DB filename path=%s", path)
        return sorted(known_ids)

    @staticmethod
    async def _close_connection(db: aiosqlite.Connection) -> None:
        worker = getattr(db, "_thread", None)
        await db.close()
        if worker is not None and worker.is_alive():
            await asyncio.to_thread(worker.join, 1.0)
