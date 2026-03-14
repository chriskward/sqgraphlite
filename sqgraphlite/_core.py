from __future__ import annotations

import uuid
from typing import Any

from ._ddl import build_schema_sql
from .exceptions import (
    AttachmentNotSupported,
    EdgeTypeNotFound,
    NodeTypeNotFound,
    SchemaError,
)
from .schema import EdgeTypeDef, NodeTypeDef


class _CoreMixin:
    # ── Schema initialisation ─────────────────────────────────────────────────

    def _initialize_schema(self) -> None:
        ddl = build_schema_sql(self.schema, self.backend.dialect)
        self.backend.executescript(ddl)
        self._persist_meta()

    def _persist_meta(self) -> None:
        """Upsert schema metadata into the _sqg_* tables."""
        for nt in self.schema.node_types:
            sql = self.backend.upsert_sql(
                "_sqg_node_types", "name", ["name", "has_attachment"]
            )
            self.backend.execute(sql, (nt.name, 1 if nt.has_attachment else 0))
            for attr in nt.attributes:
                sql2 = self.backend.upsert_sql(
                    "_sqg_attributes",
                    "owner",
                    ["owner", "type_name", "attr_name", "attr_type", "nullable"],
                )
                self.backend.execute(
                    sql2, ("node", nt.name, attr.name, attr.type, 1 if attr.nullable else 0)
                )

        for et in self.schema.edge_types:
            sql = self.backend.upsert_sql("_sqg_edge_types", "name", ["name"])
            self.backend.execute(sql, (et.name,))
            for attr in et.attributes:
                sql2 = self.backend.upsert_sql(
                    "_sqg_attributes",
                    "owner",
                    ["owner", "type_name", "attr_name", "attr_type", "nullable"],
                )
                self.backend.execute(
                    sql2, ("edge", et.name, attr.name, attr.type, 1 if attr.nullable else 0)
                )

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _get_node_type(self, name: str) -> NodeTypeDef:
        nt = self.schema.get_node_type(name)
        if nt is None:
            raise NodeTypeNotFound(f"Node type {name!r} is not defined in the schema")
        return nt

    def _get_edge_type(self, name: str) -> EdgeTypeDef:
        et = self.schema.get_edge_type(name)
        if et is None:
            raise EdgeTypeNotFound(f"Edge type {name!r} is not defined in the schema")
        return et

    def _validate_attrs(self, attrs: dict, valid_names: set[str], owner: str) -> None:
        unknown = set(attrs) - valid_names
        if unknown:
            raise SchemaError(
                f"Unknown attribute(s) {sorted(unknown)} for {owner}"
            )

    # ── Node CRUD ─────────────────────────────────────────────────────────────

    def add_node(self, node_type: str, node_id: str | None = None, **attrs: Any) -> str:
        """
        Insert a new node and return its ID.

        If *node_id* is not supplied, a UUID4 string is generated.
        Keyword arguments map to the attributes defined for *node_type*.
        """
        nt = self._get_node_type(node_type)
        node_id = node_id or str(uuid.uuid4())
        self._validate_attrs(attrs, nt.attr_names(), f"node type {nt.name!r}")

        table = f"node_{nt.name.lower()}"
        ph = self.backend.placeholder
        columns = ["id"] + list(attrs.keys())
        values = tuple([node_id] + list(attrs.values()))
        placeholders = ", ".join([ph] * len(columns))
        self.backend.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
            values,
        )
        return node_id

    def get_node(self, node_type: str, node_id: str) -> dict | None:
        """Return the node as a dict (including ``_type``), or *None* if not found."""
        nt = self._get_node_type(node_type)
        table = f"node_{nt.name.lower()}"
        ph = self.backend.placeholder
        rows = self.backend.execute(f"SELECT * FROM {table} WHERE id = {ph}", (node_id,))
        if not rows:
            return None
        row = rows[0]
        row["_type"] = nt.name
        return row

    def update_node(self, node_type: str, node_id: str, **attrs: Any) -> None:
        """Update one or more attributes of an existing node."""
        nt = self._get_node_type(node_type)
        if not attrs:
            return
        self._validate_attrs(attrs, nt.attr_names(), f"node type {nt.name!r}")

        table = f"node_{nt.name.lower()}"
        ph = self.backend.placeholder
        set_clause = ", ".join(f"{k} = {ph}" for k in attrs)
        values = tuple(list(attrs.values()) + [node_id])
        self.backend.execute(
            f"UPDATE {table} SET {set_clause} WHERE id = {ph}", values
        )

    def delete_node(self, node_type: str, node_id: str) -> None:
        """Delete a node (and its attachment, if any, via ON DELETE CASCADE)."""
        nt = self._get_node_type(node_type)
        table = f"node_{nt.name.lower()}"
        ph = self.backend.placeholder
        self.backend.execute(f"DELETE FROM {table} WHERE id = {ph}", (node_id,))

    def nodes(self, node_type: str, **filters: Any) -> list[dict]:
        """
        Return all nodes of *node_type*, optionally filtered by attribute equality.

        Example::

            graph.nodes("Person", age=30)
        """
        nt = self._get_node_type(node_type)
        table = f"node_{nt.name.lower()}"
        ph = self.backend.placeholder

        if filters:
            self._validate_attrs(filters, nt.attr_names(), f"node type {nt.name!r}")
            where = " AND ".join(f"{k} = {ph}" for k in filters)
            rows = self.backend.execute(
                f"SELECT * FROM {table} WHERE {where}", tuple(filters.values())
            )
        else:
            rows = self.backend.execute(f"SELECT * FROM {table}")

        for row in rows:
            row["_type"] = nt.name
        return rows

    def node_count(self, node_type: str) -> int:
        """Return the number of nodes of *node_type*."""
        nt = self._get_node_type(node_type)
        table = f"node_{nt.name.lower()}"
        return self.backend.execute(f"SELECT COUNT(*) AS cnt FROM {table}")[0]["cnt"]

    # ── Edge CRUD ─────────────────────────────────────────────────────────────

    def add_edge(
        self,
        edge_type: str,
        from_id: str,
        from_type: str,
        to_id: str,
        to_type: str,
        edge_id: str | None = None,
        **attrs: Any,
    ) -> str:
        """
        Insert a directed edge from *(from_id, from_type)* to *(to_id, to_type)*.

        Returns the edge ID (auto-generated if not supplied).
        """
        et = self._get_edge_type(edge_type)
        edge_id = edge_id or str(uuid.uuid4())
        self._validate_attrs(attrs, et.attr_names(), f"edge type {et.name!r}")

        table = f"edge_{et.name.lower()}"
        ph = self.backend.placeholder
        columns = [
            "id", "from_node_id", "from_node_type", "to_node_id", "to_node_type"
        ] + list(attrs.keys())
        values = tuple([edge_id, from_id, from_type, to_id, to_type] + list(attrs.values()))
        placeholders = ", ".join([ph] * len(columns))
        self.backend.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
            values,
        )
        return edge_id

    def get_edge(self, edge_type: str, edge_id: str) -> dict | None:
        """Return the edge as a dict (including ``_type``), or *None* if not found."""
        et = self._get_edge_type(edge_type)
        table = f"edge_{et.name.lower()}"
        ph = self.backend.placeholder
        rows = self.backend.execute(f"SELECT * FROM {table} WHERE id = {ph}", (edge_id,))
        if not rows:
            return None
        row = rows[0]
        row["_type"] = et.name
        return row

    def update_edge(self, edge_type: str, edge_id: str, **attrs: Any) -> None:
        """Update one or more attributes of an existing edge."""
        et = self._get_edge_type(edge_type)
        if not attrs:
            return
        self._validate_attrs(attrs, et.attr_names(), f"edge type {et.name!r}")

        table = f"edge_{et.name.lower()}"
        ph = self.backend.placeholder
        set_clause = ", ".join(f"{k} = {ph}" for k in attrs)
        values = tuple(list(attrs.values()) + [edge_id])
        self.backend.execute(
            f"UPDATE {table} SET {set_clause} WHERE id = {ph}", values
        )

    def delete_edge(self, edge_type: str, edge_id: str) -> None:
        """Delete an edge by ID."""
        et = self._get_edge_type(edge_type)
        table = f"edge_{et.name.lower()}"
        ph = self.backend.placeholder
        self.backend.execute(f"DELETE FROM {table} WHERE id = {ph}", (edge_id,))

    def edges(
        self,
        edge_type: str,
        from_id: str | None = None,
        to_id: str | None = None,
        **filters: Any,
    ) -> list[dict]:
        """
        Return edges, optionally filtered.

        *from_id* / *to_id* filter by source / target node ID.
        Additional keyword arguments filter by edge attributes.
        """
        et = self._get_edge_type(edge_type)
        table = f"edge_{et.name.lower()}"
        ph = self.backend.placeholder

        conditions: list[str] = []
        values: list[Any] = []

        if from_id is not None:
            conditions.append(f"from_node_id = {ph}")
            values.append(from_id)
        if to_id is not None:
            conditions.append(f"to_node_id = {ph}")
            values.append(to_id)
        for k, v in filters.items():
            conditions.append(f"{k} = {ph}")
            values.append(v)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = self.backend.execute(
            f"SELECT * FROM {table} {where}", tuple(values)
        )
        for row in rows:
            row["_type"] = et.name
        return rows

    def edge_count(self, edge_type: str) -> int:
        """Return the number of edges of *edge_type*."""
        et = self._get_edge_type(edge_type)
        table = f"edge_{et.name.lower()}"
        return self.backend.execute(f"SELECT COUNT(*) AS cnt FROM {table}")[0]["cnt"]

    # ── Attachment operations ─────────────────────────────────────────────────

    def set_attachment(
        self,
        node_type: str,
        node_id: str,
        data: bytes | str,
        mime_type: str | None = None,
    ) -> None:
        """
        Store a binary or text attachment for a node.

        String *data* is UTF-8 encoded before storage; the *mime_type* defaults
        to ``'text/plain; charset=utf-8'`` in that case.
        """
        nt = self._get_node_type(node_type)
        if not nt.has_attachment:
            raise AttachmentNotSupported(
                f"Node type {nt.name!r} was not defined with has_attachment=True"
            )
        if isinstance(data, str):
            data = data.encode("utf-8")
            if mime_type is None:
                mime_type = "text/plain; charset=utf-8"

        table = f"node_{nt.name.lower()}_attachment"
        sql = self.backend.upsert_sql(table, "node_id", ["node_id", "mime_type", "data"])
        self.backend.execute(sql, (node_id, mime_type, data))

    def get_attachment(
        self, node_type: str, node_id: str
    ) -> tuple[bytes, str | None] | None:
        """
        Retrieve the attachment for a node.

        Returns ``(data_bytes, mime_type)`` or ``None`` if no attachment is stored.
        """
        nt = self._get_node_type(node_type)
        if not nt.has_attachment:
            raise AttachmentNotSupported(
                f"Node type {nt.name!r} was not defined with has_attachment=True"
            )
        table = f"node_{nt.name.lower()}_attachment"
        ph = self.backend.placeholder
        rows = self.backend.execute(
            f"SELECT data, mime_type FROM {table} WHERE node_id = {ph}", (node_id,)
        )
        if not rows:
            return None
        return rows[0]["data"], rows[0]["mime_type"]

    def delete_attachment(self, node_type: str, node_id: str) -> None:
        """Remove the attachment for a node."""
        nt = self._get_node_type(node_type)
        if not nt.has_attachment:
            raise AttachmentNotSupported(
                f"Node type {nt.name!r} was not defined with has_attachment=True"
            )
        table = f"node_{nt.name.lower()}_attachment"
        ph = self.backend.placeholder
        self.backend.execute(f"DELETE FROM {table} WHERE node_id = {ph}", (node_id,))
