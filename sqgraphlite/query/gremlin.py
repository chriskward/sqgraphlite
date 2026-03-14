"""
Gremlin traversal language → SQL translator.

Supported steps
---------------
Source steps:
  g.V()              all vertices (UNION ALL across all node tables)
  g.V(id)            vertex by id
  g.E()              all edges (UNION ALL across all edge tables)
  g.E(id)            edge by id

Filter steps:
  .hasLabel(type)    filter to a specific node/edge type
  .hasId(id)         filter by id
  .has(key, val)     attribute equality
  .has(key, P)       attribute predicate  (P.gt, P.lt, P.gte, P.lte, P.neq, P.eq,
                     P.within, P.without, P.between, P.startingWith,
                     P.endingWith, P.containing)
  .has(label, key, val_or_P)   combined label + attribute filter

Traversal steps:
  .out(label?)       follow outgoing edges (optionally of a specific type)
  .in_(label?)       follow incoming edges
  .both(label?)      follow edges in either direction
  .outE(label?)      get outgoing edge objects
  .inE(label?)       get incoming edge objects
  .bothE(label?)     get edge objects in either direction
  .outV()            from an edge, get the source vertex
  .inV()             from an edge, get the target vertex

Projection / terminal steps:
  .values(key)       return a single attribute column
  .id()              return just the id column
  .label()           return just the _label column
  .elementMap()      return id + _label + all columns (default if no projection)
  .count()           return a COUNT(*) integer
  .limit(n)          LIMIT n rows
  .skip(n)           OFFSET n rows
  .order()           ORDER BY id (stable ordering)
  .dedup()           DISTINCT

The translator produces a single SQL string + parameter list that is executed
in one round-trip.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..exceptions import QueryError
from ..schema import GraphSchema


# ── Gremlin parser ────────────────────────────────────────────────────────────

def _tokenize_chain(query: str) -> list[str]:
    """
    Split a dot-chained method call string into individual tokens, respecting
    nested parentheses and quoted strings.

    ``"g.V().hasLabel('Person').out('KNOWS')"``
    → ``["g", "V()", "hasLabel('Person')", "out('KNOWS')"]``
    """
    query = query.strip()
    tokens: list[str] = []
    depth = 0
    in_str = False
    str_char = ""
    start = 0
    i = 0
    while i < len(query):
        c = query[i]
        if in_str:
            if c == "\\" and i + 1 < len(query):
                i += 2
                continue
            if c == str_char:
                in_str = False
        elif c in ('"', "'"):
            in_str = True
            str_char = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "." and depth == 0:
            token = query[start:i].strip()
            if token:
                tokens.append(token)
            start = i + 1
        i += 1
    tail = query[start:].strip()
    if tail:
        tokens.append(tail)
    return tokens


def _parse_args_str(args_str: str) -> list[Any]:
    """
    Parse a comma-separated argument list string into Python values.
    Handles strings, ints, floats, booleans, null, and predicate calls like
    ``P.gt(30)``, ``gt(30)``, ``within('a', 'b')``.
    """
    args_str = args_str.strip()
    if not args_str:
        return []

    # Split top-level commas (not inside parens or strings)
    parts: list[str] = []
    depth = 0
    in_str = False
    str_char = ""
    start = 0
    i = 0
    while i < len(args_str):
        c = args_str[i]
        if in_str:
            if c == "\\" and i + 1 < len(args_str):
                i += 2
                continue
            if c == str_char:
                in_str = False
        elif c in ('"', "'"):
            in_str = True
            str_char = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(args_str[start:i].strip())
            start = i + 1
        i += 1
    tail = args_str[start:].strip()
    if tail:
        parts.append(tail)

    return [_parse_single_arg(p) for p in parts]


_PREDICATE_OPS = {
    "gt": ">", "lt": "<", "gte": ">=", "lte": "<=", "neq": "!=", "eq": "=",
    "startingWith": "LIKE_START", "endingWith": "LIKE_END", "containing": "LIKE_CONTAIN",
}


def _parse_single_arg(s: str) -> Any:
    s = s.strip()

    # Boolean / null
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s in ("null", "None", "nil"):
        return None

    # Quoted string
    if (s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"')):
        return s[1:-1]

    # Numeric
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        pass

    # Predicate: P.gt(30) or gt(30) or within('a','b') or between(1,10)
    pred_match = re.match(
        r"^(?:P\.)?(\w+)\s*\((.+)\)$", s, re.DOTALL
    )
    if pred_match:
        op_name = pred_match.group(1)
        inner = pred_match.group(2)
        inner_args = _parse_args_str(inner)

        if op_name in _PREDICATE_OPS:
            return {"__pred__": _PREDICATE_OPS[op_name], "val": inner_args[0]}
        if op_name == "within":
            return {"__pred__": "IN", "val": inner_args}
        if op_name == "without":
            return {"__pred__": "NOT IN", "val": inner_args}
        if op_name == "between":
            # between(lo, hi) → lo <= x < hi
            return {"__pred__": "BETWEEN", "val": inner_args}
        if op_name == "inside":
            return {"__pred__": "BETWEEN_INCLUSIVE", "val": inner_args}

    return s  # fall back to treating as raw identifier/string


def parse_gremlin(query: str) -> list[tuple[str, list[Any]]]:
    """
    Return a list of (step_name, args) tuples representing the traversal.
    The leading ``g`` token is stripped.
    """
    tokens = _tokenize_chain(query)
    steps: list[tuple[str, list]] = []
    for tok in tokens:
        if tok == "g":
            continue
        # Method call: name(args)
        m = re.match(r"^(\w+)\s*\((.*)\)$", tok, re.DOTALL)
        if m:
            name = m.group(1)
            args = _parse_args_str(m.group(2))
            steps.append((name, args))
        else:
            # bare identifier (shouldn't happen in valid Gremlin)
            steps.append((tok, []))
    return steps


# ── SQL predicate helpers ─────────────────────────────────────────────────────

def _predicate_sql(col: str, val: Any, params: list, ph: str) -> str:
    """
    Convert a predicate value (dict or plain value) to a SQL condition string,
    appending to *params* as needed.
    """
    if isinstance(val, dict) and "__pred__" in val:
        op = val["__pred__"]
        v = val["val"]
        if op in (">", "<", ">=", "<=", "!=", "="):
            params.append(v)
            return f"{col} {op} {ph}"
        if op == "IN":
            placeholders = ", ".join([ph] * len(v))
            params.extend(v)
            return f"{col} IN ({placeholders})"
        if op == "NOT IN":
            placeholders = ", ".join([ph] * len(v))
            params.extend(v)
            return f"{col} NOT IN ({placeholders})"
        if op == "BETWEEN":
            params.extend([v[0], v[1]])
            return f"{col} >= {ph} AND {col} < {ph}"
        if op == "BETWEEN_INCLUSIVE":
            params.extend([v[0], v[1]])
            return f"{col} >= {ph} AND {col} <= {ph}"
        if op == "LIKE_START":
            params.append(f"{v}%")
            return f"{col} LIKE {ph}"
        if op == "LIKE_END":
            params.append(f"%{v}")
            return f"{col} LIKE {ph}"
        if op == "LIKE_CONTAIN":
            params.append(f"%{v}%")
            return f"{col} LIKE {ph}"
        raise QueryError(f"Unknown predicate op: {op!r}")
    else:
        params.append(val)
        return f"{col} = {ph}"


# ── Traversal state ───────────────────────────────────────────────────────────

@dataclass
class _State:
    """
    Tracks the evolving SQL subquery that represents the current traversal scope.

    The subquery always produces at least ``(id TEXT, _label TEXT)`` columns.
    ``entity`` is ``'node'`` or ``'edge'``.
    """

    sql: str = ""
    params: list = field(default_factory=list)
    entity: str = "node"          # 'node' or 'edge'
    known_types: list[str] | None = None   # None = unknown/multiple
    limit_val: int | None = None
    skip_val: int | None = None
    distinct: bool = False
    ordered: bool = False
    projection: str | None = None  # 'values:key', 'id', 'label', 'count', 'elementMap'


# ── Union SQL builders ────────────────────────────────────────────────────────

def _all_nodes_sql(schema: GraphSchema) -> str:
    if not schema.node_types:
        return "SELECT NULL AS id, NULL AS _label WHERE 0=1"
    parts = [
        f"SELECT id, '{nt.name}' AS _label FROM node_{nt.name.lower()}"
        for nt in schema.node_types
    ]
    return "\nUNION ALL\n".join(parts)


def _all_edges_sql(schema: GraphSchema) -> str:
    if not schema.edge_types:
        return (
            "SELECT NULL AS id, NULL AS _label, NULL AS from_node_id, NULL AS from_node_type,"
            " NULL AS to_node_id, NULL AS to_node_type WHERE 0=1"
        )
    parts = [
        f"SELECT id, '{et.name}' AS _label, from_node_id, from_node_type, "
        f"to_node_id, to_node_type FROM edge_{et.name.lower()}"
        for et in schema.edge_types
    ]
    return "\nUNION ALL\n".join(parts)


def _edge_union_for_types(
    edge_types: list[str], schema: GraphSchema
) -> str | None:
    """Return UNION of edge tables restricted to *edge_types* (or None for all)."""
    if not edge_types:
        return _all_edges_sql(schema)
    parts: list[str] = []
    for et_name in edge_types:
        et = schema.get_edge_type(et_name)
        if et:
            parts.append(
                f"SELECT id, '{et.name}' AS _label, from_node_id, from_node_type, "
                f"to_node_id, to_node_type FROM edge_{et.name.lower()}"
            )
    if not parts:
        return (
            "SELECT NULL AS id, NULL AS _label, NULL AS from_node_id, NULL AS from_node_type,"
            " NULL AS to_node_id, NULL AS to_node_type WHERE 0=1"
        )
    return "\nUNION ALL\n".join(parts)


# ── Step processors ───────────────────────────────────────────────────────────

def _apply_V(state: _State, args: list, schema: GraphSchema, ph: str) -> None:
    state.entity = "node"
    if args:
        node_id = args[0]
        # Search all node tables for this id — generate UNION filtered by id
        parts = [
            f"SELECT id, '{nt.name}' AS _label FROM node_{nt.name.lower()} WHERE id = {ph}"
            for nt in schema.node_types
        ]
        # All parts share the same parameter
        state.params.extend([node_id] * len(schema.node_types))
        state.sql = "\nUNION ALL\n".join(parts) if parts else "SELECT NULL AS id, NULL AS _label WHERE 0=1"
        state.known_types = None
    else:
        state.sql = _all_nodes_sql(schema)
        state.known_types = None


def _apply_E(state: _State, args: list, schema: GraphSchema, ph: str) -> None:
    state.entity = "edge"
    if args:
        edge_id = args[0]
        parts = [
            f"SELECT id, '{et.name}' AS _label, from_node_id, from_node_type, "
            f"to_node_id, to_node_type FROM edge_{et.name.lower()} WHERE id = {ph}"
            for et in schema.edge_types
        ]
        state.params.extend([edge_id] * len(schema.edge_types))
        state.sql = "\nUNION ALL\n".join(parts) if parts else (
            "SELECT NULL AS id, NULL AS _label, NULL AS from_node_id, NULL AS from_node_type,"
            " NULL AS to_node_id, NULL AS to_node_type WHERE 0=1"
        )
        state.known_types = None
    else:
        state.sql = _all_edges_sql(schema)
        state.known_types = None


def _apply_hasLabel(state: _State, types: list[str], schema: GraphSchema, ph: str) -> None:
    if not types:
        return

    if state.entity == "node":
        # Rewrite: filter the current subquery to only these types,
        # then re-select directly from the matching node tables for a cleaner query.
        if len(types) == 1:
            t = types[0]
            nt = schema.get_node_type(t)
            if nt is None:
                raise QueryError(f"Unknown node type: {t!r}")
            prev = state.sql
            prev_params = list(state.params)
            state.params = prev_params + []
            state.sql = (
                f"SELECT id, '{nt.name}' AS _label FROM node_{nt.name.lower()} "
                f"WHERE id IN (SELECT id FROM ({prev}) _prev WHERE _prev._label = {ph})"
            )
            state.params.append(nt.name)
            state.known_types = [nt.name]
        else:
            parts = []
            prev = state.sql
            prev_params = list(state.params)
            for t in types:
                nt = schema.get_node_type(t)
                if nt is None:
                    raise QueryError(f"Unknown node type: {t!r}")
                parts.append(
                    f"SELECT id, '{nt.name}' AS _label FROM node_{nt.name.lower()} "
                    f"WHERE id IN (SELECT id FROM ({prev}) _prev WHERE _prev._label = {ph})"
                )
                state.params.extend(prev_params + [nt.name])
            state.sql = "\nUNION ALL\n".join(parts)
            state.known_types = [schema.get_node_type(t).name for t in types if schema.get_node_type(t)]
    else:
        # Edge hasLabel
        if len(types) == 1:
            t = types[0]
            et = schema.get_edge_type(t)
            if et is None:
                raise QueryError(f"Unknown edge type: {t!r}")
            prev = state.sql
            state.sql = (
                f"SELECT id, '{et.name}' AS _label, from_node_id, from_node_type, "
                f"to_node_id, to_node_type FROM edge_{et.name.lower()} "
                f"WHERE id IN (SELECT id FROM ({prev}) _prev)"
            )
            state.known_types = [et.name]
        else:
            prev = state.sql
            parts = []
            for t in types:
                et = schema.get_edge_type(t)
                if et:
                    parts.append(
                        f"SELECT id, '{et.name}' AS _label, from_node_id, from_node_type, "
                        f"to_node_id, to_node_type FROM edge_{et.name.lower()} "
                        f"WHERE id IN (SELECT id FROM ({prev}) _prev WHERE _prev._label = {ph})"
                    )
                    state.params.append(et.name)
            state.sql = "\nUNION ALL\n".join(parts)
            state.known_types = [t for t in types if schema.get_edge_type(t)]


def _apply_hasId(state: _State, node_id: Any, ph: str) -> None:
    prev = state.sql
    state.sql = f"SELECT * FROM ({prev}) _hid WHERE _hid.id = {ph}"
    state.params.append(node_id)


def _apply_has(state: _State, args: list, schema: GraphSchema, ph: str) -> None:
    """
    Handle .has(key, val), .has(key, P), .has(label, key, val_or_P).
    """
    if len(args) == 3:
        # .has(label, key, val)
        label, key, val = args
        _apply_hasLabel(state, [label], schema, ph)
        _apply_has(state, [key, val], schema, ph)
        return

    if len(args) < 2:
        return

    key, val = args[0], args[1]

    # Always use EXISTS to join back to the typed table — the current subquery
    # only guarantees (id, _label) columns; attribute columns are not projected.
    if state.entity == "node":
        # For multi-type or unknown-type, apply the condition via subquery per type
        # We need to find which types have this attribute
        matching_types = [
            nt for nt in schema.node_types
            if any(a.name == key for a in nt.attributes)
        ]
        if not matching_types:
            raise QueryError(f"No node type has attribute {key!r}")

        prev = state.sql
        if len(matching_types) == 1:
            nt = matching_types[0]
            cond = _predicate_sql(f"n.{key}", val, state.params, ph)
            state.sql = (
                f"SELECT _outer.id, _outer._label FROM ({prev}) _outer "
                f"WHERE EXISTS ("
                f"  SELECT 1 FROM node_{nt.name.lower()} n "
                f"  WHERE n.id = _outer.id AND _outer._label = '{nt.name}' AND {cond}"
                f")"
            )
        else:
            # Build OR across matching types
            prev = state.sql
            conds_parts = []
            for nt in matching_types:
                sub_params: list = []
                cond = _predicate_sql(f"n.{key}", val, sub_params, ph)
                state.params.extend(sub_params)
                conds_parts.append(
                    f"EXISTS (SELECT 1 FROM node_{nt.name.lower()} n "
                    f"WHERE n.id = _outer.id AND _outer._label = '{nt.name}' AND {cond})"
                )
            state.sql = (
                f"SELECT _outer.id, _outer._label FROM ({prev}) _outer "
                f"WHERE ({' OR '.join(conds_parts)})"
            )
    else:
        # Edge attribute filter
        if state.known_types and len(state.known_types) == 1:
            et_name = state.known_types[0]
            et = schema.get_edge_type(et_name)
            if et and any(a.name == key for a in et.attributes):
                prev = state.sql
                cond = _predicate_sql(f"_has.{key}", val, state.params, ph)
                state.sql = f"SELECT _has.* FROM ({prev}) _has WHERE {cond}"
                return
        prev = state.sql
        cond = _predicate_sql(f"_has.{key}", val, state.params, ph)
        state.sql = f"SELECT _has.* FROM ({prev}) _has WHERE {cond}"


def _apply_traversal(
    state: _State,
    direction: str,
    edge_labels: list[str],
    schema: GraphSchema,
    ph: str,
    return_edges: bool = False,
) -> None:
    """
    Handle .out(), .in_(), .both(), .outE(), .inE(), .bothE().

    *direction*: 'out', 'in', 'both'
    *return_edges*: if True, the result set is edges; otherwise nodes.
    """
    edge_sql = _edge_union_for_types(edge_labels, schema)

    prev = state.sql

    if return_edges:
        state.entity = "edge"
        state.known_types = edge_labels if edge_labels else None
        if direction == "out":
            state.sql = (
                f"SELECT _e.id, _e._label, _e.from_node_id, _e.from_node_type, "
                f"_e.to_node_id, _e.to_node_type "
                f"FROM ({edge_sql}) _e "
                f"WHERE _e.from_node_id IN (SELECT id FROM ({prev}) _src)"
            )
        elif direction == "in":
            state.sql = (
                f"SELECT _e.id, _e._label, _e.from_node_id, _e.from_node_type, "
                f"_e.to_node_id, _e.to_node_type "
                f"FROM ({edge_sql}) _e "
                f"WHERE _e.to_node_id IN (SELECT id FROM ({prev}) _src)"
            )
        else:  # both
            state.sql = (
                f"SELECT _e.id, _e._label, _e.from_node_id, _e.from_node_type, "
                f"_e.to_node_id, _e.to_node_type "
                f"FROM ({edge_sql}) _e "
                f"WHERE _e.from_node_id IN (SELECT id FROM ({prev}) _src) "
                f"   OR _e.to_node_id IN (SELECT id FROM ({prev}) _src)"
            )
        return

    # Return nodes
    state.entity = "node"
    state.known_types = None

    if direction == "out":
        state.sql = (
            f"SELECT _e.to_node_id AS id, _e.to_node_type AS _label "
            f"FROM ({edge_sql}) _e "
            f"WHERE _e.from_node_id IN (SELECT id FROM ({prev}) _src)"
        )
    elif direction == "in":
        state.sql = (
            f"SELECT _e.from_node_id AS id, _e.from_node_type AS _label "
            f"FROM ({edge_sql}) _e "
            f"WHERE _e.to_node_id IN (SELECT id FROM ({prev}) _src)"
        )
    else:  # both
        state.sql = (
            f"SELECT _e.to_node_id AS id, _e.to_node_type AS _label "
            f"FROM ({edge_sql}) _e "
            f"WHERE _e.from_node_id IN (SELECT id FROM ({prev}) _src) "
            f"UNION ALL "
            f"SELECT _e.from_node_id AS id, _e.from_node_type AS _label "
            f"FROM ({edge_sql}) _e "
            f"WHERE _e.to_node_id IN (SELECT id FROM ({prev}) _src)"
        )


def _apply_vertex_step(
    state: _State, direction: str, schema: GraphSchema, ph: str
) -> None:
    """Handle .outV() / .inV() — get the vertex at one end of the current edge set."""
    prev = state.sql
    state.entity = "node"
    state.known_types = None

    if direction == "out":
        col_id, col_type = "from_node_id", "from_node_type"
    else:
        col_id, col_type = "to_node_id", "to_node_type"

    state.sql = (
        f"SELECT _ev.{col_id} AS id, _ev.{col_type} AS _label "
        f"FROM ({prev}) _ev"
    )


# ── Final SQL assembly ────────────────────────────────────────────────────────

def _finalize(state: _State, schema: GraphSchema, ph: str) -> tuple[str, list]:
    """
    Build the final SELECT statement from *state*.
    """
    inner = state.sql
    params = list(state.params)

    proj = state.projection or "elementMap"

    if proj == "count":
        sql = f"SELECT COUNT(*) AS value FROM ({inner}) _fin"
        return sql, params

    if proj == "id":
        select = "_fin.id AS id"
    elif proj == "label":
        select = "_fin._label AS _label"
    elif proj.startswith("values:"):
        attr_key = proj.split(":", 1)[1]
        # Join back to type tables to get the attribute
        if state.known_types and len(state.known_types) == 1:
            nt_name = state.known_types[0]
            nt = schema.get_node_type(nt_name)
            if nt and any(a.name == attr_key for a in nt.attributes):
                join_sql = (
                    f"SELECT n.{attr_key} AS value "
                    f"FROM node_{nt_name.lower()} n "
                    f"WHERE n.id IN (SELECT id FROM ({inner}) _fin)"
                )
                return _wrap_modifiers(join_sql, state, params), params
        # Multi-type: UNION across types that have this attribute
        parts = []
        for nt in schema.node_types:
            if any(a.name == attr_key for a in nt.attributes):
                parts.append(
                    f"SELECT n.{attr_key} AS value "
                    f"FROM node_{nt.name.lower()} n "
                    f"WHERE n.id IN (SELECT id FROM ({inner}) _fin WHERE _fin._label = '{nt.name}')"
                )
        if not parts:
            raise QueryError(f"No node type has attribute {attr_key!r}")
        join_sql = "\nUNION ALL\n".join(parts)
        return _wrap_modifiers(join_sql, state, params), params
    else:
        # elementMap — return id + _label (full data requires post-processing,
        # but we return the traversal result set directly)
        select = "_fin.*"

    distinct = "DISTINCT " if state.distinct else ""
    sql = f"SELECT {distinct}{select} FROM ({inner}) _fin"
    return _wrap_modifiers(sql, state, params), params


def _wrap_modifiers(sql: str, state: _State, params: list) -> str:
    if state.ordered:
        sql = f"SELECT * FROM ({sql}) _ord ORDER BY id"
    if state.limit_val is not None:
        sql += f" LIMIT {state.limit_val}"
    if state.skip_val is not None:
        sql += f" OFFSET {state.skip_val}"
    return sql


# ── Main translator class ─────────────────────────────────────────────────────

class GremlinTranslator:
    """Translates a Gremlin traversal string to a (sql, params) pair."""

    def __init__(self, schema: GraphSchema, dialect: str) -> None:
        self.schema = schema
        self.dialect = dialect

    def translate(self, query: str) -> tuple[str, list]:
        ph = "?" if self.dialect == "sqlite" else "%s"
        steps = parse_gremlin(query)
        state = _State()

        for step_name, args in steps:

            # ── Source steps ──────────────────────────────────────────────────
            if step_name == "V":
                _apply_V(state, args, self.schema, ph)

            elif step_name == "E":
                _apply_E(state, args, self.schema, ph)

            # ── Filter steps ──────────────────────────────────────────────────
            elif step_name == "hasLabel":
                _apply_hasLabel(state, args, self.schema, ph)

            elif step_name in ("hasId", "id"):
                if args:
                    _apply_hasId(state, args[0], ph)
                else:
                    state.projection = "id"

            elif step_name == "has":
                _apply_has(state, args, self.schema, ph)

            # ── Traversal steps ───────────────────────────────────────────────
            elif step_name == "out":
                _apply_traversal(state, "out", args, self.schema, ph, return_edges=False)

            elif step_name in ("in_", "in"):
                _apply_traversal(state, "in", args, self.schema, ph, return_edges=False)

            elif step_name == "both":
                _apply_traversal(state, "both", args, self.schema, ph, return_edges=False)

            elif step_name == "outE":
                _apply_traversal(state, "out", args, self.schema, ph, return_edges=True)

            elif step_name == "inE":
                _apply_traversal(state, "in", args, self.schema, ph, return_edges=True)

            elif step_name == "bothE":
                _apply_traversal(state, "both", args, self.schema, ph, return_edges=True)

            elif step_name == "outV":
                _apply_vertex_step(state, "out", self.schema, ph)

            elif step_name == "inV":
                _apply_vertex_step(state, "in", self.schema, ph)

            # ── Projection / terminal steps ───────────────────────────────────
            elif step_name == "values":
                if args:
                    state.projection = f"values:{args[0]}"

            elif step_name in ("id",):
                state.projection = "id"

            elif step_name == "label":
                state.projection = "label"

            elif step_name in ("elementMap", "valueMap"):
                state.projection = "elementMap"

            elif step_name == "count":
                state.projection = "count"

            elif step_name == "limit":
                if args:
                    state.limit_val = int(args[0])

            elif step_name in ("skip", "range"):
                if args:
                    state.skip_val = int(args[0])

            elif step_name in ("order", "orderBy"):
                state.ordered = True

            elif step_name == "dedup":
                state.distinct = True

            elif step_name in ("toList", "next", "iterate", "terminal"):
                pass  # terminal steps — no-op for SQL generation

            else:
                raise QueryError(f"Unsupported Gremlin step: {step_name!r}")

        if not state.sql:
            raise QueryError("Gremlin query has no source step (g.V() or g.E())")

        return _finalize(state, self.schema, ph)
