"""Unit tests for deterministic vector store point ID generation."""

import uuid

from trustgraph.base.vector_id import VECTOR_ID_NS, point_id


class TestVectorPointId:

    def test_namespace_matches_spec(self):
        expected = uuid.uuid5(
            uuid.NAMESPACE_URL, "https://trustgraph.ai/ns/vector-id"
        )
        assert VECTOR_ID_NS == expected

    def test_deterministic_valid_uuid5(self):
        first = point_id("doc-1", "sugar cane", "https://ex/plant")
        second = point_id("doc-1", "sugar cane", "https://ex/plant")

        assert first == second
        parsed = uuid.UUID(first)
        assert parsed.version == 5

    def test_part_boundaries_prevent_collisions(self):
        assert point_id("a b", "c") != point_id("a", "b c")
