"""Connection-scoped SQLite operation serialization with failure cleanup."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from types import TracebackType
from typing import Self

import aiosqlite

LOGGER = logging.getLogger(__name__)


class SQLiteOperationLock:
    """Serialize one connection and roll back before releasing it on failure.

    SQLite transactions belong to a connection, not a repository instance.
    The cleanup in ``__aexit__`` is therefore the final safety net for write
    methods, including cancellation between a DML statement and ``commit``.
    """

    def __init__(
        self,
        connection: Callable[[], aiosqlite.Connection | None],
    ) -> None:
        self._connection = connection
        self._lock = asyncio.Lock()

    async def acquire(self) -> bool:
        return await self._lock.acquire()

    def release(self) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()

    async def __aenter__(self) -> Self:
        await self.acquire()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        try:
            db = self._connection()
            if exc_type is not None and db is not None and db.in_transaction:
                try:
                    await db.rollback()
                except BaseException:
                    LOGGER.exception("Failed to roll back SQLite operation after an error")
        finally:
            self.release()
        return False
