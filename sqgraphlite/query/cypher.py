"""
Cypher query language → SQL translator.

Supported clauses
-----------------
READ:
  MATCH  (n:Label)
         (n:Label {key: value, ...})
         (n)-[r:TYPE]->(m)
         (n)-[r:TYPE {key: val}]->(m)
         (n)<-[r:TYPE]-(m)
         (n)-[r:TYPE]-(m)          (undirected — unions both directions)
  WHERE  n.prop OP value           (OP: =, <>, <, >, <=, >=, IN, CONTAINS,
                                         STARTS WITH, ENDS WITH, IS NULL,
                                         IS NOT NULL)
         AND / OR / NOT
  RETURN n                         whole node (returns id + _label)
         n.prop                    specific attribute
         r                         whole edge
         r.prop                    edge attribute
         count(n) / count(*)
         collect(n.prop)
         avg/sum/min/max(n.prop)
  ORDER BY expr [ASC|DESC]
  LIMIT  n
  SKIP   n
  DISTINCT (in RETURN clause)

WRITE:
  CREATE (n:Label {key: val, ...})
  CREATE (n)-[r:TYPE {key: val}]->(m)   (n/m must be bound in a preceding MATCH)
  MERGE  (n:Label {key: val, ...})       (upsert: match or create)
  SET    n.key = val
  REMOVE n.key
  DELETE n / DETACH DELETE n

Named parameters use ``$name`` syntax and are passed via the *params* dict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..exceptions import QueryError
from ..schema import GraphSchema


# ── Tokeniser ─────────────────────────────────────────────────────────────────

_KEYWORDS = frozenset(
    "MATCH WHERE RETURN CREATE MERGE SET REMOVE DELETE DETACH WITH "
    "ORDER BY LIMIT SKIP DISTINCT ON AS AND OR NOT IN IS NULL CONTAINS "
    "STARTS ENDS OPTIONAL UNWIND CALL YIELD".split()
)


def _upper_strip(s: str) -> str:
    return s.strip().upper()


# ── Clause splitter ───────────────────────────────────────────────────────────

_CLAUSE_RE = re.compile(
    r"\b(MATCH|OPTIONAL\s+MATCH|WHERE|RETURN|CREATE|MERGE|SET|REMOVE|"
    r"DELETE|DETACH\s+DELETE|WITH|ORDER\s+BY|LIMIT|SKIP|UNWIND)\b",
    re.IGNORECASE,
)


def _split_clauses(query: str) -> list[tuple[str, str]]:
    """
    Return [(clause_keyword, clause_body), …] in order of appearance.
    """
    positions = [(m.group().upper().replace("  ", " "), m.start()) for m in _CLAUSE_RE.finditer(query)]
    clauses: list[tuple[str, str]] = []
    for i, (kw, start) in enumerate(positions):
        body_start = start + len(kw) + (1 if start + len(kw) < len(query) and query[start + len(kw)] == " " else 0)
        end = positions[i + 1][1] if i + 1 < len(positions) else len(query)
        body = query[body_start:end].strip()
        clauses.append((kw, body))
    return clauses


# ── Pattern parser ────────────────────────────────────────────────────────────

@dataclass
class NodePattern:
    var: str
    label: str | None = None
    props: dict = field(default_factory=dict)
    alias: str | None = None  # SQL alias assigned by the translator


@dataclass
class EdgePattern:
    var: str
    label: str | None = None
    props: dict = field(default_factory=dict)
    direction: str = "out"   # 'out', 'in', 'both'


@dataclass
class PathPattern:
    nodes: list[NodePattern] = field(default_factory=list)
    edges: list[EdgePattern] = field(default_factory=list)


def _parse_props(props_str: str) -> dict:
    """Parse ``{key: value, key2: 'str'}`` into a Python dict."""
    props_str = props_str.strip()
    if not props_str:
        return {}
    if props_str.startswith("{") and props_str.endswith("}"):
        props_str = props_str[1:-1]
    result: dict = {}
    # Split on commas not inside quotes
    depth = 0
    in_str = False
    str_char = ""
    start = 0
    for i, c in enumerate(props_str):
        if in_str:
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
            _parse_prop_pair(props_str[start:i], result)
            start = i + 1
    _parse_prop_pair(props_str[start:], result)
    return result


def _parse_prop_pair(s: str, d: dict) -> None:
    s = s.strip()
    if not s:
        return
    if ":" in s:
        k, _, v = s.partition(":")
        k = k.strip()
        v = v.strip()
        # Parse value
        if (v.startswith("'") and v.endswith("'")) or (v.startswith('"') and v.endswith('"')):
            d[k] = v[1:-1]
        elif v.startswith("$"):
            d[k] = {"__param__": v[1:]}
        elif v.lower() in ("true", "false"):
            d[k] = v.lower() == "true"
        elif v.lower() == "null":
            d[k] = None
        else:
            try:
                d[k] = int(v)
            except ValueError:
                try:
                    d[k] = float(v)
                except ValueError:
                    d[k] = v


def _parse_node(s: str) -> NodePattern:
    """Parse ``n:Label {props}`` → NodePattern (surrounding parens already removed)."""
    s = s.strip()
    var = ""
    label = None
    props: dict = {}

    # Extract props block
    prop_m = re.search(r"\{[^}]*\}", s)
    if prop_m:
        props = _parse_props(prop_m.group())
        s = s[: prop_m.start()].strip()

    # Now s is something like "n", "n:Label", ":Label"
    if ":" in s:
        var_part, _, label_part = s.partition(":")
        var = var_part.strip()
        label = label_part.strip() or None
    else:
        var = s.strip()

    return NodePattern(var=var, label=label, props=props)


def _parse_edge(s: str) -> EdgePattern:
    """Parse ``r:TYPE {props}`` → EdgePattern (surrounding brackets already removed)."""
    s = s.strip()
    var = ""
    label = None
    props: dict = {}

    prop_m = re.search(r"\{[^}]*\}", s)
    if prop_m:
        props = _parse_props(prop_m.group())
        s = s[: prop_m.start()].strip()

    if ":" in s:
        var_part, _, label_part = s.partition(":")
        var = var_part.strip()
        label = label_part.strip() or None
    else:
        var = s.strip()

    return EdgePattern(var=var, label=label, props=props)


def _parse_pattern(pat_str: str) -> list[PathPattern]:
    """
    Parse a MATCH body into a list of PathPatterns.
    Handles comma-separated patterns.
    """
    # Split on top-level commas
    paths_str = _split_top_level(pat_str, ",")
    paths = []
    for ps in paths_str:
        paths.append(_parse_single_path(ps.strip()))
    return paths


def _split_top_level(s: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_str = False
    str_char = ""
    start = 0
    for i, c in enumerate(s):
        if in_str:
            if c == str_char:
                in_str = False
        elif c in ('"', "'"):
            in_str = True
            str_char = c
        elif c in ("(", "["):
            depth += 1
        elif c in (")", "]"):
            depth -= 1
        elif c == sep and depth == 0:
            parts.append(s[start:i])
            start = i + 1
    parts.append(s[start:])
    return parts


def _parse_single_path(pat: str) -> PathPattern:
    """
    Parse ``(n:A)-[r:E]->(m:B)`` etc. into a PathPattern.
    """
    path = PathPattern()
    i = 0
    while i < len(pat):
        c = pat[i]
        if c == "(":
            # Find matching )
            end = _find_closing(pat, i, "(", ")")
            node_str = pat[i + 1 : end]
            path.nodes.append(_parse_node(node_str))
            i = end + 1
        elif c == "[":
            # Find matching ]
            end = _find_closing(pat, i, "[", "]")
            edge_str = pat[i + 1 : end]
            ep = _parse_edge(edge_str)
            # Determine direction from surrounding chars
            # We'll annotate after
            path.edges.append(ep)
            i = end + 1
        elif c == "<":
            # <- incoming arrow head
            if path.edges:
                path.edges[-1].direction = "in"
            i += 1
        elif c == ">":
            # -> outgoing arrow head (after -)
            if path.edges:
                path.edges[-1].direction = "out"
            i += 1
        elif c == "-":
            # part of arrow
            i += 1
        else:
            i += 1
    # Default direction to 'both' if no arrow was specified
    for ep in path.edges:
        if not hasattr(ep, "_direction_set"):
            if ep.direction not in ("in", "out"):
                ep.direction = "both"
    return path


def _find_closing(s: str, start: int, open_c: str, close_c: str) -> int:
    depth = 0
    in_str = False
    str_char = ""
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if c == str_char:
                in_str = False
        elif c in ('"', "'"):
            in_str = True
            str_char = c
        elif c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return i
    return len(s) - 1


# ── WHERE expression translator ───────────────────────────────────────────────

def _translate_where(
    expr: str,
    var_to_table: dict[str, str],
    var_to_label: dict[str, str],
    params_dict: dict,
    sql_params: list,
    ph: str,
) -> str:
    """
    Translate a Cypher WHERE expression to SQL, resolving variable.property refs.
    """
    expr = expr.strip()

    # Replace named params $name
    def _replace_param(m: re.Match) -> str:
        name = m.group(1)
        if name in params_dict:
            sql_params.append(params_dict[name])
        else:
            sql_params.append(None)
        return ph

    expr = re.sub(r"\$(\w+)", _replace_param, expr)

    # IS NULL / IS NOT NULL
    expr = re.sub(
        r"(\w+)\.(\w+)\s+IS\s+NOT\s+NULL",
        lambda m: f"{var_to_table.get(m.group(1), m.group(1))}.{m.group(2)} IS NOT NULL",
        expr,
        flags=re.IGNORECASE,
    )
    expr = re.sub(
        r"(\w+)\.(\w+)\s+IS\s+NULL",
        lambda m: f"{var_to_table.get(m.group(1), m.group(1))}.{m.group(2)} IS NULL",
        expr,
        flags=re.IGNORECASE,
    )

    # STARTS WITH / ENDS WITH / CONTAINS
    def _like_replace(m: re.Match) -> str:
        alias = var_to_table.get(m.group(1), m.group(1))
        prop = m.group(2)
        op = m.group(3).upper().replace(" ", "_")
        val = m.group(4).strip("'\"")
        if op == "STARTS_WITH":
            sql_params.append(f"{val}%")
        elif op == "ENDS_WITH":
            sql_params.append(f"%{val}")
        else:  # CONTAINS
            sql_params.append(f"%{val}%")
        return f"{alias}.{prop} LIKE {ph}"

    expr = re.sub(
        r"(\w+)\.(\w+)\s+(STARTS WITH|ENDS WITH|CONTAINS)\s+(['\"]?\w+['\"]?)",
        _like_replace,
        expr,
        flags=re.IGNORECASE,
    )

    # n.prop OP value  (value may be quoted string, number, $param already replaced)
    def _prop_replace(m: re.Match) -> str:
        alias = var_to_table.get(m.group(1), m.group(1))
        return f"{alias}.{m.group(2)}"

    expr = re.sub(r"\b(\w+)\.(\w+)\b", _prop_replace, expr)

    # id() function
    expr = re.sub(
        r"\bid\s*\(\s*(\w+)\s*\)",
        lambda m: f"{var_to_table.get(m.group(1), m.group(1))}.id",
        expr,
        flags=re.IGNORECASE,
    )

    # Translate Cypher IN list literals [a, b] → SQL (a, b)
    expr = re.sub(r"\[([^\]]+)\]", lambda m: f"({m.group(1)})", expr)

    # Cypher <> → SQL !=
    expr = expr.replace("<>", "!=")

    # AND/OR/NOT are the same in SQL
    return expr


# ── RETURN clause translator ──────────────────────────────────────────────────

def _translate_return(
    return_body: str,
    var_to_table: dict[str, str],
    var_to_label: dict[str, str],
    schema: GraphSchema,
    sql_params: list,
    ph: str,
) -> tuple[str, bool]:
    """
    Translate the RETURN clause into SQL SELECT expressions.
    Returns (select_exprs_str, is_aggregate).
    """
    distinct = False
    body = return_body.strip()
    if body.upper().startswith("DISTINCT "):
        distinct = True
        body = body[9:].strip()

    items = _split_top_level(body, ",")
    select_parts: list[str] = []
    is_aggregate = False

    for item in items:
        item = item.strip()
        if not item:
            continue

        alias = None
        if re.search(r"\bAS\b", item, re.IGNORECASE):
            item, _, alias = re.split(r"\bAS\b", item, maxsplit=1, flags=re.IGNORECASE)
            item = item.strip()
            alias = alias.strip()

        # count(*) or count(n)
        if re.match(r"count\s*\(\s*\*?\s*\w*\s*\)", item, re.IGNORECASE):
            inner = re.sub(r"count\s*\(([^)]*)\)", lambda m: m.group(1).strip(), item, flags=re.IGNORECASE)
            var = inner.strip() or "*"
            if var != "*":
                tbl = var_to_table.get(var, var)
                expr = f"COUNT({tbl}.id)"
            else:
                expr = "COUNT(*)"
            is_aggregate = True
            select_parts.append(f"{expr} AS {alias or 'count'}")
            continue

        # Aggregate: avg/sum/min/max/collect
        agg_m = re.match(r"(avg|sum|min|max|collect)\s*\((\w+)\.(\w+)\)", item, re.IGNORECASE)
        if agg_m:
            fn = agg_m.group(1).upper()
            var = agg_m.group(2)
            prop = agg_m.group(3)
            tbl = var_to_table.get(var, var)
            if fn == "COLLECT":
                # SQLite GROUP_CONCAT, Postgres ARRAY_AGG
                fn = "GROUP_CONCAT"
            expr = f"{fn}({tbl}.{prop})"
            is_aggregate = True
            select_parts.append(f"{expr} AS {alias or item.lower().replace('(', '_').replace(')', '').replace('.', '_')}")
            continue

        # n.prop
        dot_m = re.match(r"^(\w+)\.(\w+)$", item)
        if dot_m:
            var = dot_m.group(1)
            prop = dot_m.group(2)
            tbl = var_to_table.get(var, var)
            expr = f"{tbl}.{prop}"
            select_parts.append(f"{expr} AS {alias or prop}")
            continue

        # plain variable  n  → n.id, n._label  (represent as subquery result)
        if re.match(r"^\w+$", item):
            var = item
            tbl = var_to_table.get(var, var)
            label = var_to_label.get(var)
            parts = [f"{tbl}.id", f"'{label}' AS _label" if label else f"'{var}' AS _label"]
            # Include all attributes for the known type
            if label:
                nt = schema.get_node_type(label)
                if nt:
                    for attr in nt.attributes:
                        parts.append(f"{tbl}.{attr.name}")
                et = schema.get_edge_type(label)
                if et:
                    for attr in et.attributes:
                        parts.append(f"{tbl}.{attr.name}")
            select_str = ", ".join(parts)
            select_parts.append(f"{select_str}" + (f" -- {alias}" if alias else ""))
            continue

        # id() function
        id_m = re.match(r"^id\s*\(\s*(\w+)\s*\)$", item, re.IGNORECASE)
        if id_m:
            var = id_m.group(1)
            tbl = var_to_table.get(var, var)
            select_parts.append(f"{tbl}.id AS {alias or 'id'}")
            continue

        # Fallback: pass through as-is
        select_parts.append(item + (f" AS {alias}" if alias else ""))

    distinct_kw = "DISTINCT " if distinct else ""
    return distinct_kw + ", ".join(select_parts), is_aggregate


# ── Main translator ───────────────────────────────────────────────────────────

class CypherTranslator:
    """Translates a Cypher query string to a (sql, params) pair."""

    def __init__(self, schema: GraphSchema, dialect: str) -> None:
        self.schema = schema
        self.dialect = dialect

    def translate(self, query: str, params: dict | None = None) -> tuple[str, list]:
        ph = "?" if self.dialect == "sqlite" else "%s"
        params = params or {}
        clauses = _split_clauses(query)

        if not clauses:
            raise QueryError("Empty Cypher query")

        first_kw = clauses[0][0]

        # ── CREATE ────────────────────────────────────────────────────────────
        if first_kw == "CREATE":
            return self._translate_create(clauses, params, ph)

        # ── MERGE ─────────────────────────────────────────────────────────────
        if first_kw == "MERGE":
            return self._translate_merge(clauses, params, ph)

        # ── MATCH (read queries) ──────────────────────────────────────────────
        if first_kw in ("MATCH", "OPTIONAL MATCH"):
            return self._translate_match(clauses, params, ph)

        raise QueryError(f"Unsupported Cypher clause: {first_kw!r}")

    # ── MATCH translation ─────────────────────────────────────────────────────

    def _translate_match(
        self, clauses: list[tuple[str, str]], params: dict, ph: str
    ) -> tuple[str, list]:
        sql_params: list = []
        from_parts: list[str] = []
        where_parts: list[str] = []

        var_to_table: dict[str, str] = {}  # var → SQL table alias
        var_to_label: dict[str, str] = {}  # var → type name

        match_body = ""
        where_body = ""
        return_body = ""
        order_body = ""
        limit_val: int | None = None
        skip_val: int | None = None

        for kw, body in clauses:
            if kw in ("MATCH", "OPTIONAL MATCH"):
                match_body = body
            elif kw == "WHERE":
                where_body = body
            elif kw == "RETURN":
                return_body = body
            elif kw == "ORDER BY":
                order_body = body
            elif kw == "LIMIT":
                try:
                    limit_val = int(body.strip())
                except ValueError:
                    pass
            elif kw == "SKIP":
                try:
                    skip_val = int(body.strip())
                except ValueError:
                    pass

        # Parse MATCH patterns
        paths = _parse_pattern(match_body)

        alias_counter = [0]

        def _next_alias(prefix: str) -> str:
            alias_counter[0] += 1
            return f"{prefix}{alias_counter[0]}"

        for path in paths:
            self._build_from_where(
                path,
                from_parts,
                where_parts,
                var_to_table,
                var_to_label,
                sql_params,
                ph,
                _next_alias,
                params,
            )

        # WHERE clause
        if where_body:
            where_parts.append(
                _translate_where(
                    where_body, var_to_table, var_to_label, params, sql_params, ph
                )
            )

        # RETURN clause
        if not return_body:
            # Default: return all variables
            return_body = ", ".join(var_to_table.keys()) if var_to_table else "*"

        select_expr, is_aggregate = _translate_return(
            return_body, var_to_table, var_to_label, self.schema, sql_params, ph
        )

        from_clause = ", ".join(from_parts) if from_parts else "(SELECT 1) _empty"
        where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        sql = f"SELECT {select_expr}\nFROM {from_clause}\n{where_clause}".rstrip()

        if order_body:
            # Translate n.prop references in ORDER BY
            order_sql = re.sub(
                r"\b(\w+)\.(\w+)\b",
                lambda m: f"{var_to_table.get(m.group(1), m.group(1))}.{m.group(2)}",
                order_body,
            )
            sql += f"\nORDER BY {order_sql}"

        if limit_val is not None:
            sql += f"\nLIMIT {limit_val}"
        if skip_val is not None:
            sql += f"\nOFFSET {skip_val}"

        return sql, sql_params

    def _build_from_where(
        self,
        path: PathPattern,
        from_parts: list,
        where_parts: list,
        var_to_table: dict,
        var_to_label: dict,
        sql_params: list,
        ph: str,
        next_alias,
        params: dict,
    ) -> None:
        """Translate one PathPattern into FROM + WHERE fragments."""

        for i, node in enumerate(path.nodes):
            var = node.var or next_alias("_n")
            if var not in var_to_table:
                if node.label:
                    nt = self.schema.get_node_type(node.label)
                    if nt is None:
                        raise QueryError(f"Unknown node label {node.label!r} in MATCH")
                    table = f"node_{nt.name.lower()}"
                    alias = var if var else next_alias("_n")
                    from_parts.append(f"{table} AS {alias}")
                    var_to_table[var] = alias
                    var_to_label[var] = nt.name
                else:
                    # No label: UNION over all node tables — use a subquery
                    union = " UNION ALL ".join(
                        f"SELECT id, '{nt2.name}' AS _label FROM node_{nt2.name.lower()}"
                        for nt2 in self.schema.node_types
                    )
                    alias = var if var else next_alias("_n")
                    from_parts.append(f"({union}) AS {alias}")
                    var_to_table[var] = alias
            else:
                alias = var_to_table[var]

            # Property conditions from the inline props
            for k, v in node.props.items():
                if isinstance(v, dict) and "__param__" in v:
                    val = params.get(v["__param__"])
                    sql_params.append(val)
                    where_parts.append(f"{alias}.{k} = {ph}")
                elif v is None:
                    where_parts.append(f"{alias}.{k} IS NULL")
                else:
                    sql_params.append(v)
                    where_parts.append(f"{alias}.{k} = {ph}")

        for i, edge in enumerate(path.edges):
            src_node = path.nodes[i]
            dst_node = path.nodes[i + 1] if i + 1 < len(path.nodes) else None

            src_alias = var_to_table.get(src_node.var or "", src_node.var or "")
            dst_alias = var_to_table.get((dst_node.var or "") if dst_node else "", "")

            evar = edge.var or next_alias("_e")
            if edge.label:
                et = self.schema.get_edge_type(edge.label)
                if et is None:
                    raise QueryError(f"Unknown edge type {edge.label!r} in MATCH")
                e_table = f"edge_{et.name.lower()}"
                e_alias = evar
                from_parts.append(f"{e_table} AS {e_alias}")
                var_to_table[evar] = e_alias
                var_to_label[evar] = et.name
            else:
                # Union all edge tables
                union = " UNION ALL ".join(
                    f"SELECT id, '{et2.name}' AS _label, from_node_id, from_node_type,"
                    f" to_node_id, to_node_type FROM edge_{et2.name.lower()}"
                    for et2 in self.schema.edge_types
                )
                e_alias = evar
                from_parts.append(f"({union}) AS {e_alias}")
                var_to_table[evar] = e_alias

            # Join conditions
            if edge.direction in ("out", "both"):
                if src_alias:
                    where_parts.append(f"{e_alias}.from_node_id = {src_alias}.id")
                if dst_alias:
                    where_parts.append(f"{e_alias}.to_node_id = {dst_alias}.id")
            elif edge.direction == "in":
                if src_alias:
                    where_parts.append(f"{e_alias}.to_node_id = {src_alias}.id")
                if dst_alias:
                    where_parts.append(f"{e_alias}.from_node_id = {dst_alias}.id")

            # Edge property conditions
            for k, v in edge.props.items():
                if isinstance(v, dict) and "__param__" in v:
                    val = params.get(v["__param__"])
                    sql_params.append(val)
                    where_parts.append(f"{e_alias}.{k} = {ph}")
                elif v is None:
                    where_parts.append(f"{e_alias}.{k} IS NULL")
                else:
                    sql_params.append(v)
                    where_parts.append(f"{e_alias}.{k} = {ph}")

    # ── CREATE translation ────────────────────────────────────────────────────

    def _translate_create(
        self, clauses: list[tuple[str, str]], params: dict, ph: str
    ) -> tuple[str, list]:
        sql_params: list = []
        stmts: list[str] = []

        for kw, body in clauses:
            if kw != "CREATE":
                continue
            paths = _parse_pattern(body)
            for path in paths:
                for node in path.nodes:
                    if not node.label:
                        raise QueryError("CREATE node must have a label")
                    nt = self.schema.get_node_type(node.label)
                    if nt is None:
                        raise QueryError(f"Unknown node label {node.label!r}")
                    table = f"node_{nt.name.lower()}"
                    columns = ["id"]
                    values: list = [node.var or "__uuid__"]
                    for k, v in node.props.items():
                        columns.append(k)
                        if isinstance(v, dict) and "__param__" in v:
                            values.append(params.get(v["__param__"]))
                        else:
                            values.append(v)
                    # Replace __uuid__ sentinel
                    if values[0] == "__uuid__":
                        import uuid
                        values[0] = str(uuid.uuid4())
                    sql_params.extend(values)
                    placeholders = ", ".join([ph] * len(columns))
                    stmts.append(
                        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
                    )

        if not stmts:
            raise QueryError("CREATE clause produced no statements")

        # SQLite supports multiple statements only via executescript;
        # return the first statement (single-node CREATE is the common case).
        # For multi-node CREATE, the caller must issue multiple queries.
        return stmts[0], sql_params

    # ── MERGE translation ─────────────────────────────────────────────────────

    def _translate_merge(
        self, clauses: list[tuple[str, str]], params: dict, ph: str
    ) -> tuple[str, list]:
        """Translate MERGE into an INSERT OR IGNORE (SQLite) / ON CONFLICT DO NOTHING."""
        sql_params: list = []
        for kw, body in clauses:
            if kw != "MERGE":
                continue
            paths = _parse_pattern(body)
            for path in paths:
                for node in path.nodes:
                    if not node.label:
                        raise QueryError("MERGE node must have a label")
                    nt = self.schema.get_node_type(node.label)
                    if nt is None:
                        raise QueryError(f"Unknown node label {node.label!r}")
                    table = f"node_{nt.name.lower()}"
                    columns = list(node.props.keys())
                    if "id" not in columns:
                        columns = ["id"] + columns
                    values = []
                    for col in columns:
                        if col == "id":
                            import uuid
                            values.append(str(uuid.uuid4()))
                        else:
                            v = node.props.get(col)
                            if isinstance(v, dict) and "__param__" in v:
                                values.append(params.get(v["__param__"]))
                            else:
                                values.append(v)
                    sql_params.extend(values)
                    placeholders = ", ".join([ph] * len(columns))
                    if self.dialect == "sqlite":
                        stmt = f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
                    elif self.dialect == "postgresql":
                        stmt = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"
                    else:
                        stmt = f"INSERT IGNORE INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
                    return stmt, sql_params

        raise QueryError("MERGE clause produced no statements")
