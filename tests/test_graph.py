"""Tests for core Graph CRUD, traversal, and attachment operations."""

import pytest
from sqgraphlite import (
    AttributeDef,
    EdgeTypeDef,
    Graph,
    GraphSchema,
    NodeTypeDef,
    AttachmentNotSupported,
    SchemaError,
    NodeTypeNotFound,
    EdgeTypeNotFound,
)


@pytest.fixture
def schema():
    return GraphSchema(
        node_types=[
            NodeTypeDef("Person", [
                AttributeDef("name", "str", nullable=False),
                AttributeDef("age",  "int"),
            ]),
            NodeTypeDef("Company", [
                AttributeDef("name",  "str", nullable=False),
                AttributeDef("founded", "int"),
            ], has_attachment=True),
        ],
        edge_types=[
            EdgeTypeDef("KNOWS",    [AttributeDef("since", "int")]),
            EdgeTypeDef("WORKS_AT", [AttributeDef("role",  "str")]),
        ],
    )


@pytest.fixture
def graph(schema):
    g = Graph.open(schema)   # in-memory SQLite
    yield g
    g.close()


# ── Schema validation ─────────────────────────────────────────────────────────

def test_unknown_node_type_raises(graph):
    with pytest.raises(NodeTypeNotFound):
        graph.add_node("Unicorn", name="sparkle")


def test_unknown_edge_type_raises(graph):
    with pytest.raises(EdgeTypeNotFound):
        graph.add_edge("FLIES", "a", "Person", "b", "Person")


def test_unknown_attribute_raises(graph):
    with pytest.raises(SchemaError):
        graph.add_node("Person", name="Alice", zodiac="Aries")


# ── Node CRUD ─────────────────────────────────────────────────────────────────

def test_add_and_get_node(graph):
    nid = graph.add_node("Person", name="Alice", age=30)
    assert isinstance(nid, str)
    node = graph.get_node("Person", nid)
    assert node["name"] == "Alice"
    assert node["age"] == 30
    assert node["_type"] == "Person"


def test_add_node_custom_id(graph):
    graph.add_node("Person", node_id="alice-1", name="Alice")
    node = graph.get_node("Person", "alice-1")
    assert node is not None
    assert node["id"] == "alice-1"


def test_get_node_missing_returns_none(graph):
    assert graph.get_node("Person", "no-such-id") is None


def test_update_node(graph):
    nid = graph.add_node("Person", name="Alice", age=30)
    graph.update_node("Person", nid, age=31)
    assert graph.get_node("Person", nid)["age"] == 31


def test_delete_node(graph):
    nid = graph.add_node("Person", name="Alice")
    graph.delete_node("Person", nid)
    assert graph.get_node("Person", nid) is None


def test_nodes_filter(graph):
    graph.add_node("Person", name="Alice", age=30)
    graph.add_node("Person", name="Bob",   age=25)
    result = graph.nodes("Person", age=30)
    assert len(result) == 1
    assert result[0]["name"] == "Alice"


def test_node_count(graph):
    graph.add_node("Person", name="Alice")
    graph.add_node("Person", name="Bob")
    assert graph.node_count("Person") == 2


# ── Edge CRUD ─────────────────────────────────────────────────────────────────

def test_add_and_get_edge(graph):
    a = graph.add_node("Person",  name="Alice")
    b = graph.add_node("Person",  name="Bob")
    eid = graph.add_edge("KNOWS", a, "Person", b, "Person", since=2020)
    edge = graph.get_edge("KNOWS", eid)
    assert edge["from_node_id"] == a
    assert edge["to_node_id"]   == b
    assert edge["since"]        == 2020
    assert edge["_type"]        == "KNOWS"


def test_update_edge(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    eid = graph.add_edge("KNOWS", a, "Person", b, "Person", since=2020)
    graph.update_edge("KNOWS", eid, since=2022)
    assert graph.get_edge("KNOWS", eid)["since"] == 2022


def test_delete_edge(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    eid = graph.add_edge("KNOWS", a, "Person", b, "Person")
    graph.delete_edge("KNOWS", eid)
    assert graph.get_edge("KNOWS", eid) is None


def test_edges_filter_by_from_id(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    c = graph.add_node("Person", name="Carol")
    graph.add_edge("KNOWS", a, "Person", b, "Person")
    graph.add_edge("KNOWS", a, "Person", c, "Person")
    graph.add_edge("KNOWS", b, "Person", c, "Person")

    edges_from_a = graph.edges("KNOWS", from_id=a)
    assert len(edges_from_a) == 2


def test_edge_count(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    graph.add_edge("KNOWS", a, "Person", b, "Person")
    assert graph.edge_count("KNOWS") == 1


# ── Attachments ───────────────────────────────────────────────────────────────

def test_set_get_attachment_bytes(graph):
    cid = graph.add_node("Company", name="Acme")
    data = b"\x00\x01\x02PDF data"
    graph.set_attachment("Company", cid, data, mime_type="application/pdf")
    result, mime = graph.get_attachment("Company", cid)
    assert result == data
    assert mime == "application/pdf"


def test_set_get_attachment_text(graph):
    cid = graph.add_node("Company", name="Acme")
    graph.set_attachment("Company", cid, "Hello, world!")
    data, mime = graph.get_attachment("Company", cid)
    assert data == b"Hello, world!"
    assert mime == "text/plain; charset=utf-8"


def test_attachment_overwrite(graph):
    cid = graph.add_node("Company", name="Acme")
    graph.set_attachment("Company", cid, b"v1")
    graph.set_attachment("Company", cid, b"v2")
    data, _ = graph.get_attachment("Company", cid)
    assert data == b"v2"


def test_attachment_missing_returns_none(graph):
    cid = graph.add_node("Company", name="Acme")
    assert graph.get_attachment("Company", cid) is None


def test_attachment_not_supported_raises(graph):
    pid = graph.add_node("Person", name="Alice")
    with pytest.raises(AttachmentNotSupported):
        graph.set_attachment("Person", pid, b"data")


def test_delete_attachment(graph):
    cid = graph.add_node("Company", name="Acme")
    graph.set_attachment("Company", cid, b"data")
    graph.delete_attachment("Company", cid)
    assert graph.get_attachment("Company", cid) is None


def test_delete_node_cascades_attachment(graph):
    cid = graph.add_node("Company", name="Acme")
    graph.set_attachment("Company", cid, b"data")
    graph.delete_node("Company", cid)
    # Table entry should be gone (CASCADE)
    result = graph.backend.execute(
        "SELECT * FROM node_company_attachment WHERE node_id = ?", (cid,)
    )
    assert result == []


# ── Traversal ─────────────────────────────────────────────────────────────────

def test_neighbors_out(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    c = graph.add_node("Person", name="Carol")
    graph.add_edge("KNOWS", a, "Person", b, "Person")
    graph.add_edge("KNOWS", a, "Person", c, "Person")

    neighbors = graph.neighbors(a, "Person", edge_type="KNOWS", direction="out")
    names = {n["name"] for n in neighbors}
    assert names == {"Bob", "Carol"}


def test_neighbors_in(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    graph.add_edge("KNOWS", b, "Person", a, "Person")

    neighbors = graph.neighbors(a, "Person", direction="in")
    assert len(neighbors) == 1
    assert neighbors[0]["name"] == "Bob"


def test_neighbors_both(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    c = graph.add_node("Person", name="Carol")
    graph.add_edge("KNOWS", a, "Person", b, "Person")
    graph.add_edge("KNOWS", c, "Person", a, "Person")

    neighbors = graph.neighbors(a, "Person", direction="both")
    names = {n["name"] for n in neighbors}
    assert names == {"Bob", "Carol"}


def test_shortest_path_direct(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    graph.add_edge("KNOWS", a, "Person", b, "Person")

    path = graph.shortest_path(a, "Person", b, "Person")
    assert path is not None
    assert len(path) == 2
    assert path[0]["id"] == a
    assert path[1]["id"] == b


def test_shortest_path_two_hops(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    c = graph.add_node("Person", name="Carol")
    graph.add_edge("KNOWS", a, "Person", b, "Person")
    graph.add_edge("KNOWS", b, "Person", c, "Person")

    path = graph.shortest_path(a, "Person", c, "Person")
    assert path is not None
    assert len(path) == 3


def test_shortest_path_no_path(graph):
    a = graph.add_node("Person", name="Alice")
    b = graph.add_node("Person", name="Bob")
    assert graph.shortest_path(a, "Person", b, "Person") is None


def test_shortest_path_same_node(graph):
    a = graph.add_node("Person", name="Alice")
    path = graph.shortest_path(a, "Person", a, "Person")
    assert path is not None
    assert len(path) == 1


# ── Context manager ───────────────────────────────────────────────────────────

def test_context_manager(schema):
    with Graph.open(schema) as g:
        nid = g.add_node("Person", name="Alice")
        assert g.get_node("Person", nid) is not None
