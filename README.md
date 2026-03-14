# sqgraphlite

A graph database backed by SQL. Define a typed schema, store nodes and edges, traverse the graph, and query with Gremlin, Cypher, or SPARQL — all without leaving Python and without any required external dependencies.

**Default backend:** SQLite (built-in).
**Optional backends:** PostgreSQL (`psycopg2`) and MySQL (`mysql-connector-python`).

---

## Installation

```bash
pip install sqgraphlite

# Optional: PostgreSQL or MySQL support
pip install sqgraphlite[postgres]
pip install sqgraphlite[mysql]
```

---

## Quick start

```python
from sqgraphlite import Graph, GraphSchema, NodeTypeDef, EdgeTypeDef, AttributeDef

schema = GraphSchema(
    node_types=[
        NodeTypeDef("Person", [
            AttributeDef("name", "str", nullable=False),
            AttributeDef("age",  "int"),
        ]),
        NodeTypeDef("Company", [
            AttributeDef("name", "str", nullable=False),
        ], has_attachment=True),
    ],
    edge_types=[
        EdgeTypeDef("KNOWS",    [AttributeDef("since", "int")]),
        EdgeTypeDef("WORKS_AT", [AttributeDef("role",  "str")]),
    ],
)

with Graph.open(schema, "my_graph.db") as g:
    alice = g.add_node("Person", name="Alice", age=30)
    bob   = g.add_node("Person", name="Bob",   age=25)
    acme  = g.add_node("Company", name="Acme Corp")

    g.add_edge("KNOWS",    alice, "Person",  bob,  "Person")
    g.add_edge("WORKS_AT", alice, "Person",  acme, "Company", role="Engineer")
```

Use `":memory:"` (the default) instead of a file path for a temporary in-memory database.

---

## Defining a schema

### `AttributeDef(name, type, nullable=True, default=None)`

| `type` value | Python / SQL meaning |
|---|---|
| `"str"` | TEXT |
| `"int"` | INTEGER |
| `"float"` | REAL |
| `"bool"` | INTEGER (0/1) |
| `"bytes"` | BLOB |
| `"datetime"` | TEXT (ISO-8601) |

### `NodeTypeDef(name, attributes=[], has_attachment=False)`

Each node type gets its own SQL table `node_<name>`. Setting `has_attachment=True` also creates a `node_<name>_attachment` table for storing binary or text payloads.

### `EdgeTypeDef(name, attributes=[], from_types=None, to_types=None)`

Each edge type gets its own SQL table `edge_<name>`. Edges are directed. `from_types` / `to_types` are optional lists of allowed node type names; `None` means any type is accepted.

---

## Opening a graph

```python
# SQLite file on disk
g = Graph.open(schema, "my_graph.db")

# SQLite in memory
g = Graph.open(schema)

# Context manager (auto-closes)
with Graph.open(schema, "my_graph.db") as g:
    ...
```

---

## Node operations

```python
# Add — returns the generated (or supplied) node ID
node_id = g.add_node("Person", name="Alice", age=30)
node_id = g.add_node("Person", node_id="alice-1", name="Alice", age=30)

# Get — returns dict with all attributes + "_type", or None
node = g.get_node("Person", node_id)
# {"id": "...", "name": "Alice", "age": 30, "_type": "Person"}

# Update
g.update_node("Person", node_id, age=31)

# Delete (cascades to attachment if present)
g.delete_node("Person", node_id)

# List — all nodes of a type, with optional equality filters
people = g.nodes("Person")
older  = g.nodes("Person", age=31)

# Count
n = g.node_count("Person")
```

---

## Edge operations

```python
# Add — returns the generated (or supplied) edge ID
edge_id = g.add_edge("KNOWS", alice_id, "Person", bob_id, "Person", since=2020)

# Get — returns dict with all attributes + "_type", or None
edge = g.get_edge("KNOWS", edge_id)

# Update
g.update_edge("KNOWS", edge_id, since=2021)

# Delete
g.delete_edge("KNOWS", edge_id)

# List — filter by source/target node ID or edge attributes
all_edges  = g.edges("KNOWS")
from_alice = g.edges("KNOWS", from_id=alice_id)
to_bob     = g.edges("KNOWS", to_id=bob_id)

# Count
n = g.edge_count("KNOWS")
```

---

## Attachments

Any node type defined with `has_attachment=True` can store a single binary or text payload.

```python
# Store bytes
g.set_attachment("Company", acme_id, b"\x89PNG...", mime_type="image/png")

# Store text (auto-encodes to UTF-8; mime_type defaults to "text/plain; charset=utf-8")
g.set_attachment("Company", acme_id, "<h1>Acme</h1>", mime_type="text/html")

# Retrieve — returns (bytes, mime_type) or None
data, mime = g.get_attachment("Company", acme_id)

# Delete
g.delete_attachment("Company", acme_id)
```

---

## Traversal

### `neighbors`

```python
# Outgoing neighbours (default)
nodes = g.neighbors(alice_id, "Person")

# Incoming neighbours
nodes = g.neighbors(alice_id, "Person", direction="in")

# Both directions, restricted to one edge type
nodes = g.neighbors(alice_id, "Person", edge_type="KNOWS", direction="both")
```

### `shortest_path`

BFS shortest path between two nodes. Returns a list of node dicts (endpoints inclusive) or `None` if no path exists.

```python
path = g.shortest_path(alice_id, "Person", bob_id, "Person")
path = g.shortest_path(alice_id, "Person", bob_id, "Person", edge_type="KNOWS", max_depth=10)
```

---

## Querying

### Gremlin

```python
results = g.gremlin("g.V().hasLabel('Person').has('age', P.gte(25)).values('name')")
results = g.gremlin("g.V('alice-1').out('KNOWS').hasLabel('Person')")
```

**Supported steps:**

| Category | Steps |
|---|---|
| Source | `g.V()`, `g.V(id)`, `g.E()`, `g.E(id)` |
| Filter | `.hasLabel()`, `.hasId()`, `.has(key, val)`, `.has(key, P.*)` |
| Traversal | `.out()`, `.in_()`, `.both()`, `.outE()`, `.inE()`, `.bothE()`, `.outV()`, `.inV()` |
| Projection | `.values(key)`, `.id()`, `.label()`, `.elementMap()` |
| Terminal | `.count()`, `.limit(n)`, `.skip(n)`, `.order()`, `.dedup()` |

Predicates: `P.gt`, `P.lt`, `P.gte`, `P.lte`, `P.eq`, `P.neq`, `P.within`, `P.without`, `P.between`, `P.startingWith`, `P.endingWith`, `P.containing`.

### Cypher

```python
results = g.cypher("MATCH (p:Person) WHERE p.age >= 25 RETURN p.name, p.age ORDER BY p.age")
results = g.cypher("MATCH (p:Person)-[r:WORKS_AT]->(c:Company) RETURN p.name, c.name")

# Named parameters
results = g.cypher("MATCH (p:Person) WHERE p.name = $name RETURN p", params={"name": "Alice"})
```

**Supported clauses:** `MATCH`, `WHERE`, `RETURN`, `CREATE`, `MERGE`, `SET`, `REMOVE`, `DELETE`, `DETACH DELETE`, `ORDER BY`, `LIMIT`, `SKIP`, `DISTINCT`.

### SPARQL

```python
results = g.sparql("""
    SELECT ?name ?age
    WHERE {
        ?p a :Person .
        ?p :name ?name .
        ?p :age  ?age .
        FILTER(?age >= 25)
    }
    ORDER BY ?age
""")

# Traverse an edge
results = g.sparql("""
    SELECT ?person ?company
    WHERE {
        ?p a :Person .    ?p :name ?person .
        ?c a :Company .   ?c :name ?company .
        ?p :WORKS_AT ?c .
    }
""")
```

**Supported:** `SELECT`, `SELECT DISTINCT`, `SELECT *`, `WHERE` triple patterns, `FILTER`, `OPTIONAL`, `UNION`, `GROUP BY`, `ORDER BY`, `LIMIT`, `OFFSET`, `COUNT`, prefixes.

---

## Alternative backends

### PostgreSQL

```python
import psycopg2
from sqgraphlite import Graph
from sqgraphlite.backends import GenericSQLBackend

backend = GenericSQLBackend(
    driver=psycopg2,
    dialect="postgresql",
    dsn="dbname=mydb user=postgres password=secret host=localhost",
)
g = Graph.connect_backend(schema, backend)
```

### MySQL

```python
import mysql.connector
from sqgraphlite import Graph
from sqgraphlite.backends import GenericSQLBackend

backend = GenericSQLBackend(
    driver=mysql.connector,
    dialect="mysql",
    host="localhost",
    database="mydb",
    user="root",
    password="secret",
)
g = Graph.connect_backend(schema, backend)
```

---

## Exceptions

All exceptions inherit from `SQGraphError`.

| Exception | Raised when |
|---|---|
| `NodeTypeNotFound` | Node type name is not in the schema |
| `EdgeTypeNotFound` | Edge type name is not in the schema |
| `NodeNotFound` | A specific node ID does not exist |
| `EdgeNotFound` | A specific edge ID does not exist |
| `AttachmentNotSupported` | Attachment operation on a type without `has_attachment=True` |
| `SchemaError` | Unknown attribute name passed to CRUD method |
| `QueryError` | Gremlin / Cypher / SPARQL query cannot be parsed |

---

## Running the tests

```bash
pip install sqgraphlite[test]
pytest tests/ -v
```
