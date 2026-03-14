"""
sqgraphlite — a graph database backed by SQL.

Quick start::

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
        acme  = g.add_node("Company", name="Acme Corp")
        g.add_edge("WORKS_AT", alice, "Person", acme, "Company", role="Engineer")

        # Gremlin
        results = g.gremlin("g.V().hasLabel('Person').has('age', P.gte(25)).values('name')")

        # Cypher
        results = g.cypher("MATCH (p:Person)-[r:WORKS_AT]->(c:Company) RETURN p.name, c.name")

        # SPARQL
        results = g.sparql(
            "SELECT ?name WHERE { ?p a :Person . ?p :name ?name . ?p :WORKS_AT ?c }"
        )
"""

from .schema import AttributeDef, EdgeTypeDef, GraphSchema, NodeTypeDef
from .graph import Graph
from .exceptions import (
    SQGraphError,
    NodeTypeNotFound,
    EdgeTypeNotFound,
    NodeNotFound,
    EdgeNotFound,
    AttachmentNotSupported,
    SchemaError,
    QueryError,
)
from .backends import SQLBackend, SQLiteBackend, GenericSQLBackend

__all__ = [
    # Schema
    "AttributeDef",
    "NodeTypeDef",
    "EdgeTypeDef",
    "GraphSchema",
    # Graph
    "Graph",
    # Exceptions
    "SQGraphError",
    "NodeTypeNotFound",
    "EdgeTypeNotFound",
    "NodeNotFound",
    "EdgeNotFound",
    "AttachmentNotSupported",
    "SchemaError",
    "QueryError",
    # Backends
    "SQLBackend",
    "SQLiteBackend",
    "GenericSQLBackend",
]
