"""
Generic DBAPI2 backend for PostgreSQL (psycopg2) and MySQL (mysql-connector).

Example — PostgreSQL::

    import psycopg2
    from sqgraphlite.backends import GenericSQLBackend

    backend = GenericSQLBackend(
        driver=psycopg2,
        dialect="postgresql",
        dsn="dbname=mydb user=postgres password=secret",
    )
    graph = Graph.connect_backend(schema, backend)

Example — MySQL::

    import mysql.connector
    from sqgraphlite.backends import GenericSQLBackend

    backend = GenericSQLBackend(
        driver=mysql.connector,
        dialect="mysql",
        host="localhost",
        database="mydb",
        user="root",
        password="secret",
    )
    graph = Graph.connect_backend(schema, backend)
"""

from __future__ import annotations

from .base import SQLBackend


class GenericSQLBackend(SQLBackend):
    """
    Backend wrapping any DBAPI2-compatible driver.

    *driver* should be the imported module (e.g. ``psycopg2`` or
    ``mysql.connector``).  All remaining keyword arguments are forwarded
    verbatim to ``driver.connect(**connect_kwargs)``.
    """

    def __init__(self, driver, dialect: str, **connect_kwargs) -> None:
        self._driver = driver
        self._dialect = dialect
        self._connect_kwargs = connect_kwargs
        self._conn = None

    # ── Identity ──────────────────────────────────────────────────────────────

    @property
    def dialect(self) -> str:
        return self._dialect

    @property
    def placeholder(self) -> str:
        return "%s"

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def connect(self) -> None:
        self._conn = self._driver.connect(**self._connect_kwargs)

    def close(self) -> None:
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    # ── Execution ─────────────────────────────────────────────────────────────

    def execute(self, sql: str, params: tuple = ()) -> list[dict]:
        cur = self._conn.cursor()
        cur.execute(sql, params)
        self._conn.commit()
        if cur.description:
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        return []

    def executemany(self, sql: str, params_list: list[tuple]) -> None:
        cur = self._conn.cursor()
        cur.executemany(sql, params_list)
        self._conn.commit()

    def executescript(self, sql: str) -> None:
        """Split on ';' and execute each statement individually."""
        cur = self._conn.cursor()
        for stmt in sql.split(";"):
            stmt = stmt.strip()
            if stmt:
                cur.execute(stmt)
        self._conn.commit()
