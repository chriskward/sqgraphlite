"""DDL (Data Definition Language) SQL generation for the graph schema."""

from __future__ import annotations

from .schema import AttributeDef, EdgeTypeDef, GraphSchema, NodeTypeDef

# ── Type mapping ──────────────────────────────────────────────────────────────

_TYPE_MAP: dict[str, dict[str, str]] = {
    "int":      {"sqlite": "INTEGER",          "postgresql": "INTEGER",          "mysql": "INT"},
    "float":    {"sqlite": "REAL",             "postgresql": "DOUBLE PRECISION", "mysql": "DOUBLE"},
    "str":      {"sqlite": "TEXT",             "postgresql": "TEXT",             "mysql": "TEXT"},
    "bool":     {"sqlite": "INTEGER",          "postgresql": "BOOLEAN",          "mysql": "TINYINT(1)"},
    "bytes":    {"sqlite": "BLOB",             "postgresql": "BYTEA",            "mysql": "LONGBLOB"},
    "datetime": {"sqlite": "TEXT",             "postgresql": "TIMESTAMP",        "mysql": "DATETIME"},
}


def attr_sql_type(attr_type: str, dialect: str) -> str:
    row = _TYPE_MAP.get(attr_type)
    if row is None:
        raise ValueError(f"Unknown attribute type: {attr_type!r}")
    return row.get(dialect, row["sqlite"])


# ── Statement builders ────────────────────────────────────────────────────────

def _col_def(attr: AttributeDef, dialect: str) -> str:
    sql_type = attr_sql_type(attr.type, dialect)
    null_clause = "" if attr.nullable else " NOT NULL"
    return f"{attr.name} {sql_type}{null_clause}"


def build_meta_tables_sql() -> list[str]:
    return [
        """CREATE TABLE IF NOT EXISTS _sqg_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
)""",
        """CREATE TABLE IF NOT EXISTS _sqg_node_types (
    name           TEXT PRIMARY KEY,
    has_attachment INTEGER NOT NULL DEFAULT 0
)""",
        """CREATE TABLE IF NOT EXISTS _sqg_edge_types (
    name TEXT PRIMARY KEY
)""",
        """CREATE TABLE IF NOT EXISTS _sqg_attributes (
    owner     TEXT NOT NULL,
    type_name TEXT NOT NULL,
    attr_name TEXT NOT NULL,
    attr_type TEXT NOT NULL,
    nullable  INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (owner, type_name, attr_name)
)""",
    ]


def build_node_table_sql(nt: NodeTypeDef, dialect: str) -> list[str]:
    table = f"node_{nt.name.lower()}"
    cols = ["id TEXT PRIMARY KEY"] + [_col_def(a, dialect) for a in nt.attributes]
    stmts = [f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(cols)})"]

    if nt.has_attachment:
        att = f"{table}_attachment"
        fk = f"REFERENCES {table}(id) ON DELETE CASCADE"
        stmts.append(
            f"CREATE TABLE IF NOT EXISTS {att} (\n"
            f"    node_id   TEXT PRIMARY KEY {fk},\n"
            f"    mime_type TEXT,\n"
            f"    data      BLOB NOT NULL\n"
            f")"
        )

    return stmts


def build_edge_table_sql(et: EdgeTypeDef, dialect: str) -> list[str]:
    table = f"edge_{et.name.lower()}"
    cols = [
        "id             TEXT NOT NULL PRIMARY KEY",
        "from_node_id   TEXT NOT NULL",
        "from_node_type TEXT NOT NULL",
        "to_node_id     TEXT NOT NULL",
        "to_node_type   TEXT NOT NULL",
    ] + [_col_def(a, dialect) for a in et.attributes]

    stmts = [f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(cols)})"]

    # Indexes to make traversal fast
    stmts.append(
        f"CREATE INDEX IF NOT EXISTS idx_{et.name.lower()}_from "
        f"ON {table}(from_node_id)"
    )
    stmts.append(
        f"CREATE INDEX IF NOT EXISTS idx_{et.name.lower()}_to "
        f"ON {table}(to_node_id)"
    )

    return stmts


def build_schema_sql(schema: GraphSchema, dialect: str) -> str:
    """Return a single SQL script that creates all schema tables."""
    stmts: list[str] = []
    stmts.extend(build_meta_tables_sql())
    for nt in schema.node_types:
        stmts.extend(build_node_table_sql(nt, dialect))
    for et in schema.edge_types:
        stmts.extend(build_edge_table_sql(et, dialect))
    return ";\n".join(stmts) + ";"
