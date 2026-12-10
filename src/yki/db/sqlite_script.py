"""Transaction-preserving execution of SQLite schema scripts."""

from __future__ import annotations

import sqlite3

import aiosqlite


async def execute_sql_script(
    db: aiosqlite.Connection,
    sql: str,
) -> None:
    """Execute complete SQLite statements without ``executescript`` auto-commit.

    Callers own the surrounding transaction. ``sqlite3.complete_statement`` is
    used instead of splitting on semicolons so trigger bodies remain intact.
    """
    buffer: list[str] = []
    for line in sql.splitlines(keepends=True):
        buffer.append(line)
        statement = "".join(buffer)
        if not sqlite3.complete_statement(statement):
            continue
        if statement.strip():
            await db.execute(statement)
        buffer.clear()

    trailing = "".join(buffer).strip()
    if trailing:
        raise ValueError("SQLite schema script ends with an incomplete statement")
