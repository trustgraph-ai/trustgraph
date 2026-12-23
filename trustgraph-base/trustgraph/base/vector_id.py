"""Deterministic UUIDv5 point ID generation for vector store writers."""

import json
import uuid

VECTOR_ID_NS = uuid.uuid5(
    uuid.NAMESPACE_URL, "https://trustgraph.ai/ns/vector-id"
)


def point_id(*parts: str) -> str:
    """Build a deterministic UUIDv5 point ID from string key parts.

    JSON serialization preserves part boundaries so ("a b", "c") and
    ("a", "b c") produce distinct IDs.
    """
    return str(uuid.uuid5(VECTOR_ID_NS, json.dumps(parts)))
