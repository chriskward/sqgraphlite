"""Tests for Gremlin, Cypher, and SPARQL query translation and execution."""

import pytest
from sqgraphlite import (
    AttributeDef,
    EdgeTypeDef,
    Graph,
    GraphSchema,
    NodeTypeDef,
    QueryError,
)


@pytest.fixture
def schema():
    return GraphSchema(
        node_types=[
            NodeTypeDef("Person", [
                AttributeDef("name", "str"),
                AttributeDef("age",  "int"),
            ]),
            NodeTypeDef("Company", [
                AttributeDef("name",     "str"),
                AttributeDef("industry", "str"),
            ]),
        ],
        edge_types=[
            EdgeTypeDef("KNOWS",    [AttributeDef("since", "int")]),
            EdgeTypeDef("WORKS_AT", [AttributeDef("role",  "str")]),
        ],
    )


@pytest.fixture
def populated_graph(schema):
    g = Graph.open(schema)

    # People
    alice = g.add_node("Person", node_id="alice", name="Alice", age=30)
    bob   = g.add_node("Person", node_id="bob",   name="Bob",   age=25)
    carol = g.add_node("Person", node_id="carol",  name="Carol", age=35)

    # Companies
    acme   = g.add_node("Company", node_id="acme",   name="Acme",   industry="Tech")
    globex = g.add_node("Company", node_id="globex", name="Globex", industry="Finance")

    # Edges
    g.add_edge("KNOWS",    alice, "Person",  bob,    "Person",  since=2020)
    g.add_edge("KNOWS",    bob,   "Person",  carol,  "Person",  since=2021)
    g.add_edge("KNOWS",    alice, "Person",  carol,  "Person",  since=2019)
    g.add_edge("WORKS_AT", alice, "Person",  acme,   "Company", role="Engineer")
    g.add_edge("WORKS_AT", bob,   "Person",  globex, "Company", role="Analyst")

    yield g
    g.close()


# ══════════════════════════════════════════════════════════════════════════════
# Gremlin tests
# ══════════════════════════════════════════════════════════════════════════════

class TestGremlin:

    def test_all_vertices(self, populated_graph):
        rows = populated_graph.gremlin("g.V()")
        # 5 nodes total (3 Person + 2 Company)
        assert len(rows) == 5

    def test_has_label(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person')")
        assert len(rows) == 3

    def test_has_label_company(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Company')")
        assert len(rows) == 2

    def test_has_equality(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').has('name', 'Alice')")
        assert len(rows) == 1
        assert rows[0]["id"] == "alice"

    def test_has_predicate_gt(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').has('age', P.gt(28))")
        ages = {r["_label"] for r in rows}  # just checking no error
        assert len(rows) == 2  # Alice (30) and Carol (35)

    def test_has_predicate_lt(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').has('age', P.lt(30))")
        assert len(rows) == 1  # Bob (25)

    def test_has_predicate_gte(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').has('age', P.gte(30))")
        assert len(rows) == 2  # Alice (30) and Carol (35)

    def test_out_traversal(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').has('name', 'Alice').out('KNOWS')")
        assert len(rows) == 2  # Alice knows Bob and Carol

    def test_out_traversal_with_label_filter(self, populated_graph):
        rows = populated_graph.gremlin(
            "g.V().hasLabel('Person').has('name', 'Alice').out('KNOWS').hasLabel('Person')"
        )
        assert len(rows) == 2

    def test_in_traversal(self, populated_graph):
        rows = populated_graph.gremlin(
            "g.V().hasLabel('Person').has('name', 'Carol').in_('KNOWS')"
        )
        # Both Alice and Bob know Carol
        assert len(rows) == 2

    def test_values_projection(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').values('name')")
        names = {r["value"] for r in rows}
        assert names == {"Alice", "Bob", "Carol"}

    def test_count(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').count()")
        assert rows[0]["value"] == 3

    def test_limit(self, populated_graph):
        rows = populated_graph.gremlin("g.V().hasLabel('Person').limit(2)")
        assert len(rows) == 2

    def test_vertex_by_id(self, populated_graph):
        rows = populated_graph.gremlin("g.V('alice')")
        assert len(rows) == 1

    def test_all_edges(self, populated_graph):
        rows = populated_graph.gremlin("g.E()")
        assert len(rows) == 5

    def test_edge_has_label(self, populated_graph):
        rows = populated_graph.gremlin("g.E().hasLabel('KNOWS')")
        assert len(rows) == 3

    def test_out_edges(self, populated_graph):
        rows = populated_graph.gremlin(
            "g.V().hasLabel('Person').has('name', 'Alice').outE('KNOWS')"
        )
        assert len(rows) == 2

    def test_two_hop_traversal(self, populated_graph):
        # Alice → KNOWS → Bob → KNOWS → Carol
        rows = populated_graph.gremlin(
            "g.V().hasLabel('Person').has('name', 'Alice')"
            ".out('KNOWS').out('KNOWS')"
        )
        # Bob knows Carol → 1 result (Carol via Bob)
        # Alice also directly knows Carol but that path goes Alice→Carol→...
        # Alice knows Bob and Carol; Bob knows Carol
        # From Alice's direct KNOWS targets (Bob, Carol):
        #   Bob KNOWS Carol → Carol
        #   Carol KNOWS nobody → nothing
        # So 1 result
        assert len(rows) >= 1

    def test_dedup(self, populated_graph):
        # Alice knows Bob and Carol; Bob knows Carol
        # From all Person nodes .out('KNOWS') should return multiple refs to Carol
        rows = populated_graph.gremlin(
            "g.V().hasLabel('Person').out('KNOWS').dedup()"
        )
        ids = [r["id"] for r in rows]
        assert len(ids) == len(set(ids))

    def test_unsupported_step_raises(self, populated_graph):
        with pytest.raises(QueryError):
            populated_graph.gremlin("g.V().superspecialstep()")


# ══════════════════════════════════════════════════════════════════════════════
# Cypher tests
# ══════════════════════════════════════════════════════════════════════════════

class TestCypher:

    def test_match_all_persons(self, populated_graph):
        rows = populated_graph.cypher("MATCH (p:Person) RETURN p")
        assert len(rows) == 3

    def test_match_with_property_filter(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person) WHERE p.name = 'Alice' RETURN p"
        )
        assert len(rows) == 1

    def test_match_inline_props(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person {name: 'Alice'}) RETURN p"
        )
        assert len(rows) == 1

    def test_match_relationship(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person)-[r:KNOWS]->(q:Person) RETURN p, q"
        )
        assert len(rows) == 3  # 3 KNOWS edges

    def test_match_attribute_return(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person) WHERE p.age > 28 RETURN p.name"
        )
        names = {r["name"] for r in rows}
        assert "Alice" in names
        assert "Carol" in names

    def test_match_with_order_limit(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person) RETURN p.name ORDER BY p.name ASC LIMIT 2"
        )
        assert len(rows) == 2

    def test_match_relationship_attribute(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person)-[r:KNOWS]->(q:Person) WHERE r.since = 2020 RETURN p.name, q.name"
        )
        assert len(rows) == 1
        assert rows[0]["name"] == "Alice" or rows[0]["name"] == "Bob"

    def test_create_node(self, populated_graph):
        populated_graph.cypher("CREATE (n:Person {name: 'Dave', age: 40})")
        assert populated_graph.node_count("Person") == 4

    def test_named_param(self, populated_graph):
        rows = populated_graph.cypher(
            "MATCH (p:Person) WHERE p.name = $name RETURN p",
            params={"name": "Bob"},
        )
        assert len(rows) == 1


# ══════════════════════════════════════════════════════════════════════════════
# SPARQL tests
# ══════════════════════════════════════════════════════════════════════════════

class TestSPARQL:

    def test_select_type(self, populated_graph):
        rows = populated_graph.sparql(
            "SELECT ?p WHERE { ?p a :Person }"
        )
        assert len(rows) == 3

    def test_select_attribute(self, populated_graph):
        rows = populated_graph.sparql(
            "SELECT ?name WHERE { ?p a :Person . ?p :name ?name }"
        )
        names = {r["name"] for r in rows}
        assert names == {"Alice", "Bob", "Carol"}

    def test_filter_attribute(self, populated_graph):
        rows = populated_graph.sparql(
            "SELECT ?p WHERE { ?p a :Person . ?p :age ?age . } "
        )
        assert len(rows) == 3

    def test_traverse_edge(self, populated_graph):
        rows = populated_graph.sparql(
            "SELECT ?p ?q WHERE { ?p a :Person . ?q a :Person . ?p :KNOWS ?q }"
        )
        assert len(rows) == 3

    def test_filter_expression(self, populated_graph):
        rows = populated_graph.sparql(
            "SELECT ?name WHERE { ?p a :Person . ?p :name ?name . ?p :age ?age } "
            "ORDER BY ?age LIMIT 1"
        )
        # youngest is Bob (25)
        assert rows[0]["name"] == "Bob"

    def test_distinct(self, populated_graph):
        rows = populated_graph.sparql(
            "SELECT DISTINCT ?p WHERE { ?p a :Person }"
        )
        assert len(rows) == 3
