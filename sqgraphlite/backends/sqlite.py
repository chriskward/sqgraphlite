from __future__ import annotations

import sqlite3

from .base import SQLBackend


class SQLiteBackend(SQLBackend):
    """
    SQLite backend (default).

    Pass ``path=':memory:'`` for an in-memory database (default) or a file path
    to persist the graph to disk.
    """

    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        self._conn: sqlite3.Connection | None = None

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    def dialect(self) -> str:
        return "sqlite"

    @property
    def placeholder(self) -> str:
        return "?"

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def connect(self) -> None:
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ── Execution ─────────────────────────────────────────────────────────────

    def execute(self, sql: str, params: tuple = ()) -> list[dict]:
        cur = self._conn.execute(sql, params)
        self._conn.commit()
        return [dict(row) for row in cur.fetchall()]

    def executemany(self, sql: str, params_list: list[tuple]) -> None:
        self._conn.executemany(sql, params_list)
        self._conn.commit()

    def executescript(self, sql: str) -> None:
        # sqlite3.executescript implicitly commits any pending transaction
        # and does not support parameterised statements — DDL only.
        self._conn.executescript(sql)
