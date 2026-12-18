"""
Tests for Gateway Dispatch Serialization
"""

import pytest
from unittest.mock import MagicMock

from trustgraph.gateway.dispatch.serialize import (
    to_value, to_subgraph, serialize_value,
    serialize_graph_embeddings, serialize_entity_contexts,
    serialize_processing_metadata, to_criteria,
)
from trustgraph.schema import (
    Term, Triple, IRI, LITERAL, Metadata,
    GraphEmbeddings, EntityEmbeddings, EntityContexts, EntityContext,
    ProcessingMetadata, Criteria,
)


class TestDispatchSerialize:
    """Test cases for dispatch serialization functions"""

    def test_to_value_with_uri(self):
        """Test to_value function with URI"""
        input_data = {"t": "i", "i": "http://example.com/resource"}

        result = to_value(input_data)

        assert isinstance(result, Term)
        assert result.iri == "http://example.com/resource"
        assert result.type == IRI

    def test_to_value_with_literal(self):
        """Test to_value function with literal value"""
        input_data = {"t": "l", "v": "literal string"}

        result = to_value(input_data)

        assert isinstance(result, Term)
        assert result.value == "literal string"
        assert result.type == LITERAL

    def test_to_subgraph_with_multiple_triples(self):
        """Test to_subgraph function with multiple triples"""
        input_data = [
            {
                "s": {"t": "i", "i": "subject1"},
                "p": {"t": "i", "i": "predicate1"},
                "o": {"t": "l", "v": "object1"}
            },
            {
                "s": {"t": "l", "v": "subject2"},
                "p": {"t": "i", "i": "predicate2"},
                "o": {"t": "i", "i": "object2"}
            }
        ]

        result = to_subgraph(input_data)

        assert len(result) == 2
        assert all(isinstance(triple, Triple) for triple in result)

        # Check first triple
        assert result[0].s.iri == "subject1"
        assert result[0].s.type == IRI
        assert result[0].p.iri == "predicate1"
        assert result[0].p.type == IRI
        assert result[0].o.value == "object1"
        assert result[0].o.type == LITERAL

        # Check second triple
        assert result[1].s.value == "subject2"
        assert result[1].s.type == LITERAL

    def test_to_subgraph_with_empty_list(self):
        """Test to_subgraph function with empty input"""
        input_data = []
        
        result = to_subgraph(input_data)
        
        assert result == []

    def test_serialize_value_with_uri(self):
        """Test serialize_value function with URI value"""
        term = Term(type=IRI, iri="http://example.com/test")

        result = serialize_value(term)

        assert result == {"t": "i", "i": "http://example.com/test"}

    def test_serialize_value_with_literal(self):
        """Test serialize_value function with literal value"""
        term = Term(type=LITERAL, value="test literal")

        result = serialize_value(term)

        assert result == {"t": "l", "v": "test literal"}

class TestEmbeddingsExportProvenance:
    """Export must carry provenance the import side and stores rely on."""

    def test_graph_embeddings_export_keeps_chunk_id(self):
        message = GraphEmbeddings(
            metadata=Metadata(id="c1", root="doc1", collection="col"),
            entities=[
                EntityEmbeddings(
                    entity=Term(type=IRI, iri="http://example.org/alice"),
                    vector=[0.1, 0.2],
                    chunk_id="chunk-7",
                ),
                EntityEmbeddings(
                    entity=Term(type=IRI, iri="http://example.org/bob"),
                    vector=[0.3, 0.4],
                ),
            ],
        )

        result = serialize_graph_embeddings(message)

        assert result["metadata"]["root"] == "doc1"
        assert result["entities"][0]["chunk_id"] == "chunk-7"
        # Empty provenance is omitted rather than sent as ""
        assert "chunk_id" not in result["entities"][1]

    def test_entity_contexts_export_keeps_chunk_id_and_rdf_type(self):
        message = EntityContexts(
            metadata=Metadata(id="c1", root="doc1", collection="col"),
            entities=[
                EntityContext(
                    entity=Term(type=IRI, iri="http://example.org/alice"),
                    context="Alice is a person.",
                    chunk_id="chunk-7",
                    rdf_type=["http://example.org/Person"],
                ),
            ],
        )

        result = serialize_entity_contexts(message)

        entity = result["entities"][0]
        assert entity["chunk_id"] == "chunk-7"
        assert entity["rdf_type"] == ["http://example.org/Person"]


class TestProcessingMetadataAndCriteria:
    """Regression tests for serialize_processing_metadata and to_criteria."""

    def test_serialize_processing_metadata_includes_document_id_without_id(self):
        message = ProcessingMetadata(document_id="doc-123", flow="default")

        result = serialize_processing_metadata(message)

        assert result == {
            "document-id": "doc-123",
            "flow": "default",
            "tags": [],
        }

    def test_serialize_processing_metadata_omits_empty_document_id_when_id_set(self):
        message = ProcessingMetadata(id="proc-1", flow="default")

        result = serialize_processing_metadata(message)

        assert "document-id" not in result
        assert result == {
            "id": "proc-1",
            "flow": "default",
            "tags": [],
        }

    def test_serialize_processing_metadata_full(self):
        message = ProcessingMetadata(
            id="proc-1",
            document_id="doc-123",
            time=1700000000,
            flow="default",
            collection="col-1",
            tags=["a", "b"],
        )

        result = serialize_processing_metadata(message)

        assert result == {
            "id": "proc-1",
            "document-id": "doc-123",
            "time": 1700000000,
            "flow": "default",
            "collection": "col-1",
            "tags": ["a", "b"],
        }

    def test_to_criteria(self):
        input_data = [
            {"key": "tag", "value": "finance", "operator": "eq"},
            {"key": "kind", "value": "pdf", "operator": "ne"},
        ]

        result = to_criteria(input_data)

        assert result == [
            Criteria(key="tag", value="finance", operator="eq"),
            Criteria(key="kind", value="pdf", operator="ne"),
        ]

    def test_to_criteria_empty(self):
        assert to_criteria([]) == []
