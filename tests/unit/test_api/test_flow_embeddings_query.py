"""
Regression tests for FlowInstance REST embeddings query helpers.

FlowInstance.embeddings() returns the unwrapped ``vectors`` list from
``service/embeddings``.  graph_embeddings_query(), document_embeddings_query(),
and row_embeddings_query() must extract the first vector from that list rather
than calling ``.get("vectors", ...)`` on it.
"""

from unittest.mock import MagicMock
import pytest

from trustgraph.api.flow import FlowInstance
from trustgraph.api.exceptions import ProtocolException


def _make_flow_instance(responses_by_path):
    """Build a FlowInstance whose .request() records calls and returns canned responses."""
    calls = []

    def fake_request(path, payload):
        calls.append((path, payload))
        return responses_by_path[path]

    instance = object.__new__(FlowInstance)
    instance.request = fake_request
    return instance, calls


class TestFlowInstanceEmbeddingsQueryHelpers:

    def test_graph_embeddings_query_extracts_vector_from_list(self):
        vector = [0.1, 0.2, 0.3]
        expected_resp = {"entities": [{"entity": {"i": "urn:e1"}, "score": 0.95}]}
        flow, calls = _make_flow_instance({
            "service/embeddings": {"vectors": [vector]},
            "service/graph-embeddings": expected_resp,
        })

        result = flow.graph_embeddings_query(
            text="quantum physics",
            collection="science",
            limit=5,
            rdf_type="urn:Scientist",
            attributes={"lang": "en"},
        )

        assert result == expected_resp
        assert calls == [
            ("service/embeddings", {"texts": ["quantum physics"]}),
            ("service/graph-embeddings", {
                "vector": vector,
                "collection": "science",
                "limit": 5,
                "rdf_type": "urn:Scientist",
                "attributes": {"lang": "en"},
            }),
        ]

    def test_document_embeddings_query_extracts_vector_from_list(self):
        vector = [0.4, 0.5, 0.6]
        expected_resp = {"chunks": [{"chunk_id": "doc1/p0/c0", "score": 0.88}]}
        flow, calls = _make_flow_instance({
            "service/embeddings": {"vectors": [vector]},
            "service/document-embeddings": expected_resp,
        })

        result = flow.document_embeddings_query(
            text="machine learning",
            collection="papers",
            limit=7,
            attributes={"year": "2026"},
        )

        assert result == expected_resp
        assert calls == [
            ("service/embeddings", {"texts": ["machine learning"]}),
            ("service/document-embeddings", {
                "vector": vector,
                "collection": "papers",
                "limit": 7,
                "attributes": {"year": "2026"},
            }),
        ]

    def test_row_embeddings_query_extracts_vector_from_list(self):
        vector = [0.7, 0.8, 0.9]
        expected_resp = {"matches": [{"index_name": "name", "score": 0.91}]}
        flow, calls = _make_flow_instance({
            "service/embeddings": {"vectors": [vector]},
            "service/row-embeddings": expected_resp,
        })

        result = flow.row_embeddings_query(
            text="John Smith",
            schema_name="customers",
            collection="sales",
            index_name="full_name",
            attributes={"region": "eu"},
            limit=3,
        )

        assert result == expected_resp
        assert calls == [
            ("service/embeddings", {"texts": ["John Smith"]}),
            ("service/row-embeddings", {
                "vector": vector,
                "schema_name": "customers",
                "collection": "sales",
                "limit": 3,
                "index_name": "full_name",
                "attributes": {"region": "eu"},
            }),
        ]

    def test_row_embeddings_query_raises_protocol_exception_on_error(self):
        flow, _ = _make_flow_instance({
            "service/embeddings": {"vectors": [[0.1, 0.2]]},
            "service/row-embeddings": {
                "error": {"type": "query-error", "message": "schema not found"},
            },
        })

        with pytest.raises(ProtocolException, match="query-error: schema not found"):
            flow.row_embeddings_query(text="foo", schema_name="missing")


class TestEmbedSingleEdgeCases:

    def test_embed_single_empty_list_returns_empty_vector(self):
        flow, calls = _make_flow_instance({
            "service/embeddings": {"vectors": []},
            "service/document-embeddings": {"chunks": []},
        })

        result = flow.document_embeddings_query(text="empty", collection="default")

        assert result == {"chunks": []}
        assert calls[1][1]["vector"] == []

    def test_embed_single_accepts_dict_from_subclass_or_mock(self):
        flow = object.__new__(FlowInstance)
        flow.embeddings = MagicMock(return_value={"vectors": [[1.0, 2.0]]})
        flow.request = MagicMock(return_value={"entities": []})

        flow.graph_embeddings_query(text="hi", collection="default")

        flow.embeddings.assert_called_once_with(texts=["hi"])
        flow.request.assert_called_once_with(
            "service/graph-embeddings",
            {"vector": [1.0, 2.0], "collection": "default", "limit": 10},
        )

    def test_embed_single_dict_without_vectors_returns_empty_vector(self):
        flow = object.__new__(FlowInstance)
        flow.embeddings = MagicMock(return_value={})
        flow.request = MagicMock(return_value={"chunks": []})

        flow.document_embeddings_query(text="hi", collection="default")

        flow.request.assert_called_once_with(
            "service/document-embeddings",
            {"vector": [], "collection": "default", "limit": 10},
        )
