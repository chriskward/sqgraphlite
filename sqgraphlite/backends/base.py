from __future__ import annotations

from abc import ABC, abstractmethod


class SQLBackend(ABC):
    """
    Abstract SQL backend.

    Concrete implementations wrap a DBAPI2-compatible connection and provide
    a uniform interface used by :class:`~sqgraphlite.Graph`.
    """

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    @abstractmethod
    def dialect(self) -> str:
        """One of ``'sqlite'``, ``'postgresql'``, ``'mysql'``."""

    @property
    @abstractmethod
    def placeholder(self) -> str:
        """Parameter placeholder: ``'?'`` for SQLite, ``'%s'`` for others."""

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    @abstractmethod
    def connect(self) -> None:
        """Open / initialise the underlying connection."""

    @abstractmethod
    def close(self) -> None:
        """Close the connection and release resources."""

    # ── Execution ─────────────────────────────────────────────────────────────

    @abstractmethod
    def execute(self, sql: str, params: tuple = ()) -> list[dict]:
        """Execute *sql* with *params* and return all result rows as dicts."""

    @abstractmethod
    def executemany(self, sql: str, params_list: list[tuple]) -> None:
        """Execute *sql* once for each element of *params_list*."""

    @abstractmethod
    def executescript(self, sql: str) -> None:
        """Execute a multi-statement SQL script (used for DDL)."""

    # ── Helpers ───────────────────────────────────────────────────────────────

    def upsert_sql(self, table: str, conflict_col: str, columns: list[str]) -> str:
        """
        Return an INSERT … ON CONFLICT … statement appropriate for this dialect.

        *columns* must include *conflict_col*.
        """
        ph = self.placeholder
        cols = ", ".join(columns)
        placeholders = ", ".join([ph] * len(columns))
        update_cols = [c for c in columns if c != conflict_col]

        if self.dialect == "sqlite":
            return f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({placeholders})"

        if self.dialect == "postgresql":
            updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols)
            return (
                f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "
                f"ON CONFLICT ({conflict_col}) DO UPDATE SET {updates}"
            )

        # mysql
        updates = ", ".join(f"{c} = VALUES({c})" for c in update_cols)
        return (
            f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "
            f"ON DUPLICATE KEY UPDATE {updates}"
        )

    # ── Context manager ───────────────────────────────────────────────────────

    def __enter__(self) -> "SQLBackend":
        self.connect()
        return self

    def __exit__(self, *_args) -> None:
        self.close()
