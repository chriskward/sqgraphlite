class SQGraphError(Exception):
    """Base exception for sqgraphlite."""


class NodeTypeNotFound(SQGraphError):
    """Raised when a node type is not defined in the schema."""


class EdgeTypeNotFound(SQGraphError):
    """Raised when an edge type is not defined in the schema."""


class NodeNotFound(SQGraphError):
    """Raised when a specific node ID does not exist."""


class EdgeNotFound(SQGraphError):
    """Raised when a specific edge ID does not exist."""


class AttachmentNotSupported(SQGraphError):
    """Raised when attachment operations are attempted on a type without attachment support."""


class SchemaError(SQGraphError):
    """Raised for schema validation errors (e.g. unknown attribute name)."""


class QueryError(SQGraphError):
    """Raised when a Gremlin, Cypher, or SPARQL query cannot be parsed or translated."""
