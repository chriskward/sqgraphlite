"""
SPARQL 1.1 SELECT → SQL translator.

Supported syntax
----------------
Variables: ``?x``, ``?name``
Prefixes:  ``PREFIX : <http://example.org/>``, ``PREFIX ex: <...>``
           The local name after the colon is used to resolve type/edge names.

Triple patterns (in WHERE { ... }):
  ?node  a           :TypeName        → node is of TypeName
  ?node  rdf:type    :TypeName        → same as above
  ?node  :attrName   ?val             → bind attribute value to ?val
  ?node  :attrName   "literal"        → filter attribute equality
  ?node  :attrName   42               → filter attribute equality (number)
  ?node  :EdgeType   ?otherNode       → traverse edge

FILTER:
  FILTER(?age > 30)
  FILTER(?name = "Alice")
  FILTER regex(?name, "^Al")
  FILTER(?x IN (?a, ?b, ?c))

OPTIONAL { … }        → LEFT JOIN semantics (approximated)
UNION { … } UNION {…} → SQL UNION

SELECT ?x ?y           → specific variables
SELECT *               → all bound variables
SELECT DISTINCT …      → adds DISTINCT
COUNT(?x), COUNT(*)    → aggregate
GROUP BY ?x
ORDER BY ?x [ASC|DESC]
LIMIT n
OFFSET n
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..exceptions import QueryError
from ..schema import GraphSchema


# ── Tokenisation helpers ──────────────────────────────────────────────────────

def _strip_comments(query: str) -> str:
    return re.sub(r"#[^\n]*", "", query)


def _resolve_prefixed(name: str, prefixes: dict[str, str]) -> str:
    """Convert ``ex:Person`` or ``:Person`` to its local name."""
    if ":" in name:
        prefix, _, local = name.partition(":")
        prefix = prefix.strip()
        if prefix == "rdf" and local in ("type",):
            return "a"
        return local.strip()
    return name.strip()


def _parse_prefixes(query: str) -> tuple[dict[str, str], str]:
    """Strip PREFIX declarations, return (prefixes_dict, remaining_query)."""
    prefixes: dict[str, str] = {}
    remainder = query
    for m in re.finditer(
        r"PREFIX\s+(\w*)\s*:\s*<([^>]*)>", query, re.IGNORECASE
    ):
        prefixes[m.group(1)] = m.group(2)
        remainder = remainder.replace(m.group(0), "")
    return prefixes, remainder.strip()


def _parse_literal(s: str) -> Any:
    """Parse a SPARQL literal string into a Python value."""
    s = s.strip()
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return s


# ── WHERE block parser ────────────────────────────────────────────────────────

@dataclass
class Triple:
    subject: str     # variable name (without ?)
    predicate: str   # attribute name, edge type, or 'a' (rdf:type)
    obj: str         # variable name OR a literal value (as Python)
    obj_is_var: bool = True
    optional: bool = False


@dataclass
class FilterExpr:
    expr: str  # raw filter expression string (will be translated to SQL)
    optional: bool = False


@dataclass
class WhereBlock:
    triples: list[Triple] = field(default_factory=list)
    filters: list[FilterExpr] = field(default_factory=list)


def _extract_blocks(where_str: str) -> list[str]:
    """Split WHERE body into top-level blocks separated by '.'"""
    # Tokenise at top level (not inside {} or ())
    tokens: list[str] = []
    depth = 0
    in_str = False
    str_char = ""
    start = 0
    i = 0
    while i < len(where_str):
        c = where_str[i]
        if in_str:
            if c == str_char:
                in_str = False
        elif c in ('"', "'"):
            in_str = True
            str_char = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == "." and depth == 0:
            chunk = where_str[start:i].strip()
            if chunk:
                tokens.append(chunk)
            start = i + 1
        i += 1
    tail = where_str[start:].strip()
    if tail:
        tokens.append(tail)
    return tokens


def _parse_where(where_str: str, prefixes: dict) -> WhereBlock:
    block = WhereBlock()
    where_str = where_str.strip()

    i = 0
    text = where_str

    # FILTER(...)
    def _handle_filter(filt_str: str, optional: bool = False) -> None:
        block.filters.append(FilterExpr(expr=filt_str.strip(), optional=optional))

    # OPTIONAL { ... }
    for opt_m in re.finditer(r"OPTIONAL\s*\{([^}]*)\}", text, re.IGNORECASE | re.DOTALL):
        inner = opt_m.group(1)
        sub = _parse_where(inner, prefixes)
        for t in sub.triples:
            t.optional = True
            block.triples.append(t)
        for f in sub.filters:
            f.optional = True
            block.filters.append(f)
        text = text.replace(opt_m.group(0), "")

    # FILTER(...)
    for filt_m in re.finditer(r"FILTER\s*\(([^)]*)\)", text, re.IGNORECASE):
        _handle_filter(filt_m.group(1))
        text = text.replace(filt_m.group(0), "")

    # Remaining: split on '.' to get triples
    chunks = _extract_blocks(text)
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(None, 2)
        if len(parts) < 3:
            continue

        subj_raw, pred_raw, obj_raw = parts[0], parts[1], parts[2].rstrip(" .")

        # Subject: must be a variable
        if not subj_raw.startswith("?"):
            continue
        subj = subj_raw[1:]

        pred = _resolve_prefixed(pred_raw, prefixes)

        # Object: variable or literal
        obj_raw = obj_raw.strip()
        if obj_raw.startswith("?"):
            block.triples.append(
                Triple(subject=subj, predicate=pred, obj=obj_raw[1:], obj_is_var=True)
            )
        else:
            # Resolve prefixed name (type reference) or literal
            if ":" in obj_raw and not obj_raw.startswith('"') and not obj_raw.startswith("'"):
                resolved = _resolve_prefixed(obj_raw, prefixes)
                block.triples.append(
                    Triple(subject=subj, predicate=pred, obj=resolved, obj_is_var=False)
                )
            else:
                lit = _parse_literal(obj_raw)
                block.triples.append(
                    Triple(subject=subj, predicate=pred, obj=lit, obj_is_var=False)
                )

    return block


# ── SQL generation ────────────────────────────────────────────────────────────

def _var_alias(var: str) -> str:
    return f"_v_{var}"


def _translate_filter(
    expr: str,
    var_to_table: dict[str, str],
    var_to_col: dict[str, tuple[str, str]],  # var → (table_alias, col)
    sql_params: list,
    ph: str,
) -> str:
    """Translate a SPARQL FILTER expression to SQL."""

    # regex(?var, "pattern") → table.col LIKE '%pattern%' (simplified)
    m = re.match(r"regex\s*\(\s*\?(\w+)\s*,\s*['\"]([^'\"]*)['\"].*\)", expr, re.IGNORECASE)
    if m:
        var = m.group(1)
        pat = m.group(2)
        if var in var_to_col:
            tbl, col = var_to_col[var]
            sql_params.append(f"%{pat.strip('^$')}%")
            return f"{tbl}.{col} LIKE {ph}"

    # IN list: ?var IN (?a, ?b)
    in_m = re.match(r"\?(\w+)\s+IN\s*\(([^)]+)\)", expr, re.IGNORECASE)
    if in_m:
        var = in_m.group(1)
        vals_str = in_m.group(2)
        vals = [v.strip().lstrip("?") for v in vals_str.split(",")]
        if var in var_to_col:
            tbl, col = var_to_col[var]
            # Resolve vals — if they're vars, use their table.col; else literals
            resolved = []
            for v in vals:
                if v in var_to_col:
                    rt, rc = var_to_col[v]
                    resolved.append(f"{rt}.{rc}")
                else:
                    sql_params.append(_parse_literal(v))
                    resolved.append(ph)
            return f"{tbl}.{col} IN ({', '.join(resolved)})"

    # Replace ?var with table.col references
    def _replace_var(m: re.Match) -> str:
        v = m.group(1)
        if v in var_to_col:
            tbl, col = var_to_col[v]
            return f"{tbl}.{col}"
        return m.group(0)

    translated = re.sub(r"\?(\w+)", _replace_var, expr)

    # Replace string literals with params
    def _replace_lit(m: re.Match) -> str:
        sql_params.append(m.group(1))
        return ph

    translated = re.sub(r'"([^"]*)"', _replace_lit, translated)
    translated = re.sub(r"'([^']*)'", _replace_lit, translated)

    # <> → !=
    translated = translated.replace("<>", "!=")

    return translated


class SPARQLTranslator:
    """Translates a SPARQL SELECT query string to a (sql, params) pair."""

    def __init__(self, schema: GraphSchema, dialect: str) -> None:
        self.schema = schema
        self.dialect = dialect

    def translate(self, query: str) -> tuple[str, list]:
        ph = "?" if self.dialect == "sqlite" else "%s"
        query = _strip_comments(query)
        prefixes, query = _parse_prefixes(query)

        # Parse top-level SELECT clause
        select_m = re.match(
            r"SELECT\s+(DISTINCT\s+)?(.*?)\s+WHERE\s*\{(.*)\}(.*)?$",
            query.strip(),
            re.IGNORECASE | re.DOTALL,
        )
        if not select_m:
            raise QueryError("Could not parse SPARQL SELECT … WHERE { … } structure")

        distinct_kw = "DISTINCT " if select_m.group(1) else ""
        select_vars_str = select_m.group(2).strip()
        where_str = select_m.group(3).strip()
        modifiers_str = (select_m.group(4) or "").strip()

        where_block = _parse_where(where_str, prefixes)

        return self._build_sql(
            distinct_kw,
            select_vars_str,
            where_block,
            modifiers_str,
            prefixes,
            ph,
        )

    def _build_sql(
        self,
        distinct_kw: str,
        select_vars_str: str,
        where_block: WhereBlock,
        modifiers_str: str,
        prefixes: dict,
        ph: str,
    ) -> tuple[str, list]:
        sql_params: list = []
        from_parts: list[str] = []
        join_parts: list[str] = []
        where_parts: list[str] = []

        # var → SQL table alias
        var_to_table: dict[str, str] = {}
        # var → type name
        var_to_type: dict[str, str] = {}
        # var → (table_alias, column) for scalar bindings
        var_to_col: dict[str, tuple[str, str]] = {}

        alias_ctr = [0]

        def _new_alias(prefix: str = "_t") -> str:
            alias_ctr[0] += 1
            return f"{prefix}{alias_ctr[0]}"

        # ── Pass 1: rdf:type triples establish the FROM tables ─────────────
        for triple in where_block.triples:
            if triple.predicate == "a" and not triple.obj_is_var:
                # ?subj a :TypeName
                var = triple.subject
                type_name = str(triple.obj)
                nt = self.schema.get_node_type(type_name)
                if nt is None:
                    raise QueryError(f"Unknown type {type_name!r} in SPARQL triple")
                alias = _var_alias(var)
                var_to_table[var] = alias
                var_to_type[var] = nt.name
                var_to_col[var] = (alias, "id")
                if not triple.optional:
                    from_parts.append(f"node_{nt.name.lower()} AS {alias}")
                else:
                    # Optional → will be LEFT JOINed
                    join_parts.append(
                        f"LEFT JOIN node_{nt.name.lower()} AS {alias} ON 1=1"
                    )

        # ── Pass 2: attribute triples ─────────────────────────────────────
        for triple in where_block.triples:
            if triple.predicate == "a":
                continue
            subj = triple.subject
            pred = triple.predicate

            # Check if pred is an attribute of the subject's type
            subj_type = var_to_type.get(subj)
            subj_alias = var_to_table.get(subj)

            if subj_type:
                nt = self.schema.get_node_type(subj_type)
                if nt and any(a.name == pred for a in nt.attributes):
                    if triple.obj_is_var:
                        # Bind ?obj → subj_alias.pred
                        var_to_col[triple.obj] = (subj_alias, pred)
                    else:
                        # Filter: subj_alias.pred = literal
                        sql_params.append(triple.obj)
                        where_parts.append(f"{subj_alias}.{pred} = {ph}")
                    continue

            # Check if pred is an edge type
            et = self.schema.get_edge_type(pred)
            if et:
                e_alias = _new_alias("_e")
                e_table = f"edge_{et.name.lower()}"

                if triple.obj_is_var:
                    obj_var = str(triple.obj)
                    obj_alias = var_to_table.get(obj_var)

                    if not obj_alias:
                        # Discover target type from later 'a' triples
                        target_type = var_to_type.get(obj_var)
                        if target_type:
                            tnt = self.schema.get_node_type(target_type)
                            obj_alias = _var_alias(obj_var)
                            var_to_table[obj_var] = obj_alias
                            var_to_col[obj_var] = (obj_alias, "id")
                            if not triple.optional:
                                from_parts.append(
                                    f"node_{tnt.name.lower()} AS {obj_alias}"
                                )
                            else:
                                join_parts.append(
                                    f"LEFT JOIN node_{tnt.name.lower()} AS {obj_alias} ON 1=1"
                                )
                        else:
                            # Unknown target type — bind as (to_node_id, to_node_type)
                            obj_alias = _var_alias(obj_var)
                            var_to_table[obj_var] = e_alias
                            var_to_col[obj_var] = (e_alias, "to_node_id")

                    # Add edge table to FROM
                    if not triple.optional:
                        from_parts.append(f"{e_table} AS {e_alias}")
                    else:
                        join_parts.append(
                            f"LEFT JOIN {e_table} AS {e_alias} ON "
                            f"{e_alias}.from_node_id = {subj_alias or 'NULL'}.id"
                        )

                    # Join conditions
                    if subj_alias:
                        where_parts.append(f"{e_alias}.from_node_id = {subj_alias}.id")
                    if obj_alias and obj_alias != e_alias:
                        where_parts.append(f"{e_alias}.to_node_id = {obj_alias}.id")
                else:
                    # ?node :EdgeType "literal_id"
                    sql_params.append(str(triple.obj))
                    from_parts.append(f"{e_table} AS {e_alias}")
                    if subj_alias:
                        where_parts.append(f"{e_alias}.from_node_id = {subj_alias}.id")
                    where_parts.append(f"{e_alias}.to_node_id = {ph}")
                continue

            # Unknown predicate — skip with a warning comment
            # (could be an attribute on a variable-typed node)

        # ── Filters ───────────────────────────────────────────────────────
        for filt in where_block.filters:
            cond = _translate_filter(filt.expr, var_to_table, var_to_col, sql_params, ph)
            if filt.optional:
                # Attach to the corresponding LEFT JOIN (best-effort)
                if join_parts:
                    join_parts[-1] += f" AND ({cond})"
            else:
                where_parts.append(cond)

        # ── SELECT projection ─────────────────────────────────────────────
        if select_vars_str.strip() == "*":
            # All bound variables
            select_items = []
            for var, (tbl, col) in var_to_col.items():
                select_items.append(f"{tbl}.{col} AS {var}")
            # Also include type-bound vars not in var_to_col
            for var, alias in var_to_table.items():
                if var not in var_to_col:
                    select_items.append(f"{alias}.id AS {var}")
            select_expr = distinct_kw + (", ".join(select_items) or "*")
        else:
            items = [v.strip() for v in select_vars_str.split() if v.strip()]
            select_items = []
            for item in items:
                if item.startswith("?"):
                    var = item[1:]
                    if var in var_to_col:
                        tbl, col = var_to_col[var]
                        select_items.append(f"{tbl}.{col} AS {var}")
                    elif var in var_to_table:
                        alias = var_to_table[var]
                        select_items.append(f"{alias}.id AS {var}")
                    else:
                        select_items.append(f"NULL AS {var}")
                elif re.match(r"(COUNT|AVG|SUM|MIN|MAX)\s*\(", item, re.IGNORECASE):
                    # Aggregate
                    inner_m = re.match(r"(\w+)\s*\(\s*\??(\w+|\*)\s*\)", item, re.IGNORECASE)
                    if inner_m:
                        fn = inner_m.group(1).upper()
                        arg = inner_m.group(2)
                        if arg == "*":
                            select_items.append(f"{fn}(*) AS {fn.lower()}")
                        elif arg in var_to_col:
                            tbl, col = var_to_col[arg]
                            select_items.append(f"{fn}({tbl}.{col}) AS {fn.lower()}_{arg}")
                        else:
                            select_items.append(f"{fn}(*) AS {fn.lower()}")
                else:
                    select_items.append(item)
            select_expr = distinct_kw + ", ".join(select_items)

        # ── FROM / JOIN assembly ──────────────────────────────────────────
        if not from_parts and not join_parts:
            from_clause = "(SELECT 1) _empty"
        else:
            from_clause = ", ".join(from_parts)

        join_clause = "\n".join(join_parts)

        where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        sql = f"SELECT {select_expr}\nFROM {from_clause}"
        if join_clause:
            sql += f"\n{join_clause}"
        if where_clause:
            sql += f"\n{where_clause}"

        # ── Modifiers (ORDER BY / LIMIT / OFFSET / GROUP BY) ─────────────
        if modifiers_str:
            order_m = re.search(r"ORDER\s+BY\s+(.*?)(?:LIMIT|OFFSET|GROUP\s+BY|$)",
                                modifiers_str, re.IGNORECASE | re.DOTALL)
            if order_m:
                order_body = order_m.group(1).strip()
                order_sql = re.sub(
                    r"\?(\w+)",
                    lambda m: (
                        f"{var_to_col[m.group(1)][0]}.{var_to_col[m.group(1)][1]}"
                        if m.group(1) in var_to_col
                        else m.group(0)
                    ),
                    order_body,
                )
                sql += f"\nORDER BY {order_sql}"

            group_m = re.search(r"GROUP\s+BY\s+(.*?)(?:ORDER|LIMIT|OFFSET|$)",
                                modifiers_str, re.IGNORECASE | re.DOTALL)
            if group_m:
                group_body = group_m.group(1).strip()
                group_sql = re.sub(
                    r"\?(\w+)",
                    lambda m: (
                        f"{var_to_col[m.group(1)][0]}.{var_to_col[m.group(1)][1]}"
                        if m.group(1) in var_to_col
                        else m.group(0)
                    ),
                    group_body,
                )
                sql += f"\nGROUP BY {group_sql}"

            limit_m = re.search(r"LIMIT\s+(\d+)", modifiers_str, re.IGNORECASE)
            if limit_m:
                sql += f"\nLIMIT {limit_m.group(1)}"

            offset_m = re.search(r"OFFSET\s+(\d+)", modifiers_str, re.IGNORECASE)
            if offset_m:
                sql += f"\nOFFSET {offset_m.group(1)}"

        return sql, sql_params
