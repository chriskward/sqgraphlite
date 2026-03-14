from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

AttrType = Literal["int", "float", "str", "bool", "bytes", "datetime"]

VALID_ATTR_TYPES: frozenset[str] = frozenset(
    {"int", "float", "str", "bool", "bytes", "datetime"}
)


@dataclass
class AttributeDef:
    """Definition of a single typed attribute on a node or edge type."""

    name: str
    type: AttrType
    nullable: bool = True
    default: Any = None

    def __post_init__(self) -> None:
        if self.type not in VALID_ATTR_TYPES:
            raise ValueError(
                f"Invalid attribute type '{self.type}'. "
                f"Must be one of: {sorted(VALID_ATTR_TYPES)}"
            )


@dataclass
class NodeTypeDef:
    """
    Definition of a node type.

    Each node type maps to a dedicated SQL table ``node_<name>``.
    If *has_attachment* is True, an additional table ``node_<name>_attachment``
    stores arbitrary binary or text payloads.
    """

    name: str
    attributes: list[AttributeDef] = field(default_factory=list)
    has_attachment: bool = False

    def attr_names(self) -> set[str]:
        return {a.name for a in self.attributes}


@dataclass
class EdgeTypeDef:
    """
    Definition of an edge type.

    Each edge type maps to a dedicated SQL table ``edge_<name>`` which stores
    the source node id/type, target node id/type and any user-defined attributes.
    Edges are unidirectional; bidirectional links require two edges.

    *from_types* / *to_types* are optional allow-lists of node type names.
    ``None`` means any node type is acceptable.
    """

    name: str
    attributes: list[AttributeDef] = field(default_factory=list)
    from_types: list[str] | None = None
    to_types: list[str] | None = None

    def attr_names(self) -> set[str]:
        return {a.name for a in self.attributes}


@dataclass
class GraphSchema:
    """
    Complete schema for a graph, comprising all node and edge type definitions.
    Pass an instance of this to :class:`sqgraphlite.Graph` when opening or
    creating a graph database.
    """

    node_types: list[NodeTypeDef] = field(default_factory=list)
    edge_types: list[EdgeTypeDef] = field(default_factory=list)

    def get_node_type(self, name: str) -> NodeTypeDef | None:
        nl = name.lower()
        for nt in self.node_types:
            if nt.name.lower() == nl:
                return nt
        return None

    def get_edge_type(self, name: str) -> EdgeTypeDef | None:
        nl = name.lower()
        for et in self.edge_types:
            if et.name.lower() == nl:
                return et
        return None

    def node_table(self, name: str) -> str:
        return f"node_{name.lower()}"

    def edge_table(self, name: str) -> str:
        return f"edge_{name.lower()}"
