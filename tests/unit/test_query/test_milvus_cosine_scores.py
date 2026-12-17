"""
Regression tests for Milvus COSINE similarity score handling in
document and graph embeddings query services.
"""

import pytest
from unittest.mock import MagicMock, patch

from trustgraph.query.doc_embeddings.milvus.service import (
    Processor as DocProcessor,
)
from trustgraph.query.graph_embeddings.milvus.service import (
    Processor as GraphProcessor,
)
from trustgraph.schema import DocumentEmbeddingsRequest, GraphEmbeddingsRequest


class TestMilvusDocEmbeddingsCosineScores:
    """Verify DocVectors COSINE similarity scores are not inverted."""

    @pytest.fixture
    def processor(self):
        with patch(
            "trustgraph.query.doc_embeddings.milvus.service.DocVectors"
        ) as mock_doc_vectors:
            mock_doc_vectors.return_value = MagicMock()
            return DocProcessor(
                taskgroup=MagicMock(),
                id="test-milvus-de-cosine",
                store_uri="http://localhost:19530",
            )

    @pytest.mark.asyncio
    async def test_exact_match_returns_score_one(self, processor):
        query = DocumentEmbeddingsRequest(
            collection="test_collection",
            vector=[1.0, 0.0, 0.0],
            limit=5,
        )
        processor.vecstore.search.return_value = [
            {"entity": {"chunk_id": "exact-chunk"}, "distance": 1.0},
        ]

        result = await processor.query_document_embeddings("test_user", query)

        assert len(result) == 1
        assert result[0].chunk_id == "exact-chunk"
        assert result[0].score == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_higher_similarity_scores_higher_than_weak_match(self, processor):
        query = DocumentEmbeddingsRequest(
            collection="test_collection",
            vector=[0.1, 0.2, 0.3],
            limit=5,
        )
        processor.vecstore.search.return_value = [
            {"entity": {"chunk_id": "strong-match"}, "distance": 0.92},
            {"entity": {"chunk_id": "weak-match"}, "distance": 0.25},
        ]

        result = await processor.query_document_embeddings("test_user", query)

        assert len(result) == 2
        assert result[0].score == pytest.approx(0.92)
        assert result[1].score == pytest.approx(0.25)
        assert result[0].score > result[1].score

    @pytest.mark.asyncio
    async def test_zero_negative_and_missing_distance(self, processor):
        query = DocumentEmbeddingsRequest(
            collection="test_collection",
            vector=[0.1, 0.2, 0.3],
            limit=5,
        )
        processor.vecstore.search.return_value = [
            {"entity": {"chunk_id": "orthogonal"}, "distance": 0.0},
            {"entity": {"chunk_id": "opposite"}, "distance": -0.4},
            {"entity": {"chunk_id": "missing-distance"}},
        ]

        result = await processor.query_document_embeddings("test_user", query)

        assert len(result) == 3
        assert result[0].score == pytest.approx(0.0)
        assert result[1].score == pytest.approx(-0.4)
        assert result[2].score == pytest.approx(0.0)


class TestMilvusGraphEmbeddingsCosineScores:
    """Verify EntityVectors COSINE similarity scores are not inverted."""

    @pytest.fixture
    def processor(self):
        with patch(
            "trustgraph.query.graph_embeddings.milvus.service.EntityVectors"
        ) as mock_entity_vectors:
            mock_entity_vectors.return_value = MagicMock()
            return GraphProcessor(
                taskgroup=MagicMock(),
                id="test-milvus-ge-cosine",
                store_uri="http://localhost:19530",
            )

    @pytest.mark.asyncio
    async def test_exact_match_returns_score_one(self, processor):
        query = GraphEmbeddingsRequest(
            collection="test_collection",
            vector=[1.0, 0.0, 0.0],
            limit=5,
        )
        processor.vecstore.search.return_value = [
            {"entity": {"entity": "http://example.com/exact"}, "distance": 1.0},
        ]

        result = await processor.query_graph_embeddings("test_user", query)

        assert len(result) == 1
        assert result[0].entity.iri == "http://example.com/exact"
        assert result[0].score == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_higher_similarity_scores_higher_and_dedup_keeps_best(self, processor):
        query = GraphEmbeddingsRequest(
            collection="test_collection",
            vector=[0.1, 0.2, 0.3],
            limit=5,
        )
        processor.vecstore.search.return_value = [
            {"entity": {"entity": "http://example.com/strong"}, "distance": 0.95},
            {"entity": {"entity": "http://example.com/strong"}, "distance": 0.60},
            {"entity": {"entity": "http://example.com/weak"}, "distance": 0.20},
        ]

        result = await processor.query_graph_embeddings("test_user", query)

        assert len(result) == 2
        assert result[0].entity.iri == "http://example.com/strong"
        assert result[0].score == pytest.approx(0.95)
        assert result[1].entity.iri == "http://example.com/weak"
        assert result[1].score == pytest.approx(0.20)
        assert result[0].score > result[1].score

    @pytest.mark.asyncio
    async def test_zero_negative_and_missing_distance(self, processor):
        query = GraphEmbeddingsRequest(
            collection="test_collection",
            vector=[0.1, 0.2, 0.3],
            limit=5,
        )
        processor.vecstore.search.return_value = [
            {"entity": {"entity": "orthogonal"}, "distance": 0.0},
            {"entity": {"entity": "opposite"}, "distance": -0.5},
            {"entity": {"entity": "missing-distance"}},
        ]

        result = await processor.query_graph_embeddings("test_user", query)

        assert len(result) == 3
        assert result[0].score == pytest.approx(0.0)
        assert result[1].score == pytest.approx(-0.5)
        assert result[2].score == pytest.approx(0.0)
