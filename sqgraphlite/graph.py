from __future__ import annotations

from ._core import _CoreMixin
from ._traversal import _TraversalMixin
from .backends.base import SQLBackend
from .backends.sqlite import SQLiteBackend
from .schema import GraphSchema


class Graph(_CoreMixin, _TraversalMixin):
    """
    A graph database backed by a SQL engine.

    Nodes and edges each have a *type* defined in the :class:`~sqgraphlite.GraphSchema`.
    Every type is stored in its own SQL table (``node_<type>`` / ``edge_<type>``),
    keeping the schema strongly typed while remaining flexible per type.

    Open a SQLite-backed graph (in-memory or on disk)::

        from sqgraphlite import Graph, GraphSchema, NodeTypeDef, EdgeTypeDef, AttributeDef

        schema = GraphSchema(
            node_types=[
                NodeTypeDef("Person", [AttributeDef("name", "str"), AttributeDef("age", "int")]),
                NodeTypeDef("Company", [AttributeDef("name", "str")], has_attachment=True),
            ],
            edge_types=[
                EdgeTypeDef("KNOWS", [AttributeDef("since", "int")]),
                EdgeTypeDef("WORKS_AT"),
            ],
        )

        graph = Graph.open(schema, "my_graph.db")
    """

    def __init__(self, schema: GraphSchema, backend: SQLBackend) -> None:
        self.schema = schema
        self.backend = backend

    # ── Factory methods ───────────────────────────────────────────────────────

    @classmethod
    def open(cls, schema: GraphSchema, path: str = ":memory:") -> "Graph":
        """Open (or create) a SQLite-backed graph at *path*."""
        backend = SQLiteBackend(path)
        backend.connect()
        g = cls(schema, backend)
        g._initialize_schema()
        return g

    @classmethod
    def connect_backend(cls, schema: GraphSchema, backend: SQLBackend) -> "Graph":
        """Open a graph using any :class:`~sqgraphlite.backends.SQLBackend`."""
        backend.connect()
        g = cls(schema, backend)
        g._initialize_schema()
        return g

    # ── Query interface ───────────────────────────────────────────────────────

    def gremlin(self, query: str) -> list[dict]:
        """
        Execute a Gremlin traversal query and return the results.

        A subset of the Gremlin traversal language is supported; see
        :mod:`sqgraphlite.query.gremlin` for details.
        """
        from .query.gremlin import GremlinTranslator
        sql, params = GremlinTranslator(self.schema, self.backend.dialect).translate(query)
        return self.backend.execute(sql, tuple(params))

    def cypher(self, query: str, params: dict | None = None) -> list[dict]:
        """
        Execute a Cypher query and return the results.

        A subset of openCypher READ/WRITE clauses is supported; see
        :mod:`sqgraphlite.query.cypher` for details.
        """
        from .query.cypher import CypherTranslator
        sql, sql_params = CypherTranslator(self.schema, self.backend.dialect).translate(
            query, params or {}
        )
        return self.backend.execute(sql, tuple(sql_params))

    def sparql(self, query: str) -> list[dict]:
        """
        Execute a SPARQL SELECT query and return the results.

        A subset of SPARQL 1.1 is supported; see
        :mod:`sqgraphlite.query.sparql` for details.
        """
        from .query.sparql import SPARQLTranslator
        sql, params = SPARQLTranslator(self.schema, self.backend.dialect).translate(query)
        return self.backend.execute(sql, tuple(params))

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def close(self) -> None:
        self.backend.close()

    def __enter__(self) -> "Graph":
        return self

    def __exit__(self, *_args) -> None:
        self.close()
