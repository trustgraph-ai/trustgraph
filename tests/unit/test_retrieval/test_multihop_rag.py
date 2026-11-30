"""
Unit tests for MultiHopRag core class skeleton (Part 1).
"""

import pytest
from unittest.mock import MagicMock, AsyncMock

from trustgraph.retrieval.document_rag.document_rag import Query
from trustgraph.retrieval.multihop_rag.multihop_rag import (
    MultiHopRag,
    DEFAULT_MAX_HOPS,
    DEFAULT_DOC_LIMIT_PER_HOP,
    DEFAULT_TOTAL_DOC_LIMIT,
)
from trustgraph.base import PromptResult


@pytest.fixture
def mock_fetch_chunk():
    async def fetch(chunk_id):
        return f"Content for {chunk_id}"
    return fetch


@pytest.fixture
def mock_clients(mock_fetch_chunk):
    prompt_client = AsyncMock()
    embeddings_client = AsyncMock()
    doc_embeddings_client = AsyncMock()
    return {
        "prompt_client": prompt_client,
        "embeddings_client": embeddings_client,
        "doc_embeddings_client": doc_embeddings_client,
        "fetch_chunk": mock_fetch_chunk,
    }


class TestMultiHopRagInitialization:

    def test_initialization_with_defaults(self, mock_clients):
        rag = MultiHopRag(**mock_clients)

        assert rag.prompt_client is mock_clients["prompt_client"]
        assert rag.embeddings_client is mock_clients["embeddings_client"]
        assert rag.doc_embeddings_client is mock_clients["doc_embeddings_client"]
        assert rag.fetch_chunk is mock_clients["fetch_chunk"]
        assert rag.reranker_client is None
        assert rag.kw_index_client is None
        assert rag.verbose is False
        assert rag.max_hops == DEFAULT_MAX_HOPS
        assert rag.doc_limit_per_hop == DEFAULT_DOC_LIMIT_PER_HOP
        assert rag.total_doc_limit == DEFAULT_TOTAL_DOC_LIMIT
        assert rag.retrieval_mode == "vector"
        assert rag.vector_weight == 1.0
        assert rag.keyword_weight == 1.0
        assert rag.rerank_diversity_mode == "none"
        assert rag.rerank_diversity_lambda == 0.7

    def test_initialization_with_custom_config(self, mock_clients):
        reranker = AsyncMock()
        kw_client = AsyncMock()

        rag = MultiHopRag(
            **mock_clients,
            reranker_client=reranker,
            kw_index_client=kw_client,
            verbose=True,
            max_hops=5,
            doc_limit_per_hop=8,
            total_doc_limit=40,
            retrieval_mode="hybrid",
            vector_weight=1.5,
            keyword_weight=0.5,
            rerank_diversity_mode="mmr",
            rerank_diversity_lambda=0.6,
        )

        assert rag.reranker_client is reranker
        assert rag.kw_index_client is kw_client
        assert rag.verbose is True
        assert rag.max_hops == 5
        assert rag.doc_limit_per_hop == 8
        assert rag.total_doc_limit == 40
        assert rag.retrieval_mode == "hybrid"
        assert rag.vector_weight == 1.5
        assert rag.keyword_weight == 0.5
        assert rag.rerank_diversity_mode == "mmr"
        assert rag.rerank_diversity_lambda == 0.6

    def test_create_query_reuses_shared_query_abstraction(self, mock_clients):
        rag = MultiHopRag(**mock_clients, verbose=True)
        tracker = MagicMock()

        query_helper = rag._create_query(
            workspace="ws1",
            collection="coll1",
            fetch_limit=15,
            track_usage=tracker,
        )

        assert isinstance(query_helper, Query)
        assert query_helper.rag is rag
        assert query_helper.workspace == "ws1"
        assert query_helper.collection == "coll1"
        assert query_helper.verbose is True
        assert query_helper.fetch_limit == 15
        assert query_helper.track_usage is tracker


class TestMultiHopRagConfigValidation:

    @pytest.mark.parametrize("missing_field", [
        "prompt_client",
        "embeddings_client",
        "doc_embeddings_client",
        "fetch_chunk",
    ])
    def test_missing_required_dependency_raises(self, mock_clients, missing_field):
        kwargs = dict(mock_clients)
        kwargs[missing_field] = None

        with pytest.raises(ValueError, match=missing_field):
            MultiHopRag(**kwargs)

    def test_non_callable_fetch_chunk_raises(self, mock_clients):
        kwargs = dict(mock_clients)
        kwargs["fetch_chunk"] = "not-callable"

        with pytest.raises(ValueError, match="fetch_chunk"):
            MultiHopRag(**kwargs)

    @pytest.mark.parametrize("bad_value", [0, -1, True, 1.5, "3"])
    def test_invalid_max_hops_raises(self, mock_clients, bad_value):
        with pytest.raises(ValueError, match="max_hops"):
            MultiHopRag(**mock_clients, max_hops=bad_value)

    @pytest.mark.parametrize("bad_value", [0, -3, False])
    def test_invalid_doc_limit_per_hop_raises(self, mock_clients, bad_value):
        with pytest.raises(ValueError, match="doc_limit_per_hop"):
            MultiHopRag(**mock_clients, doc_limit_per_hop=bad_value)

    @pytest.mark.parametrize("bad_value", [0, -10, False])
    def test_invalid_total_doc_limit_raises(self, mock_clients, bad_value):
        with pytest.raises(ValueError, match="total_doc_limit"):
            MultiHopRag(**mock_clients, total_doc_limit=bad_value)

    def test_invalid_retrieval_mode_raises(self, mock_clients):
        with pytest.raises(ValueError, match="retrieval_mode"):
            MultiHopRag(**mock_clients, retrieval_mode="dense")

    @pytest.mark.parametrize("mode", ["keyword", "hybrid"])
    def test_sparse_mode_without_kw_index_client_raises(self, mock_clients, mode):
        with pytest.raises(ValueError, match="keyword index client"):
            MultiHopRag(**mock_clients, retrieval_mode=mode, kw_index_client=None)

    @pytest.mark.parametrize("field", ["vector_weight", "keyword_weight"])
    @pytest.mark.parametrize("bad_value", [-0.1, float("nan"), float("inf"), float("-inf"), True])
    def test_invalid_weights_raise(self, mock_clients, field, bad_value):
        with pytest.raises(ValueError, match=field):
            MultiHopRag(**mock_clients, **{field: bad_value})

    def test_invalid_rerank_diversity_mode_raises(self, mock_clients):
        with pytest.raises(ValueError, match="rerank_diversity_mode"):
            MultiHopRag(**mock_clients, rerank_diversity_mode="invalid")

    @pytest.mark.parametrize("bad_lambda", [-0.1, 1.1, float("nan"), float("inf"), True, "0.5"])
    def test_invalid_rerank_diversity_lambda_raises(self, mock_clients, bad_lambda):
        with pytest.raises(ValueError, match="rerank_diversity_lambda"):
            MultiHopRag(**mock_clients, rerank_diversity_lambda=bad_lambda)


class TestMultiHopRagQueryHandling:

    @pytest.mark.asyncio
    async def test_non_streaming_query_returns_response_and_usage(self, mock_clients):
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Synthesized answer",
            in_token=42,
            out_token=18,
            model="test-model",
        )
        rag = MultiHopRag(**mock_clients)

        response, usage = await rag.query(
            "How do retention and GDPR interact?",
            workspace="ws1",
            collection="policies",
            doc_limit=10,
        )

        assert response == "Synthesized answer"
        assert usage == {
            "in_token": 42,
            "out_token": 18,
            "model": "test-model",
        }
        mock_clients["prompt_client"].document_prompt.assert_awaited_once_with(
            query="How do retention and GDPR interact?",
            documents=[],
        )

    @pytest.mark.asyncio
    async def test_non_streaming_query_handles_empty_text_and_zero_usage(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text=None,
            in_token=None,
            out_token=None,
            model=None,
        )
        rag = MultiHopRag(**mock_clients)

        response, usage = await rag.query("Test question")

        assert response == ""
        assert usage == {"in_token": None, "out_token": None, "model": None}

    @pytest.mark.asyncio
    async def test_streaming_query_forwards_chunks_and_tracks_usage(
        self, mock_clients,
    ):
        async def fake_document_prompt(
            query, documents, streaming=False, chunk_callback=None,
        ):
            assert streaming is True
            assert chunk_callback is not None
            await chunk_callback("Hello ", False)
            await chunk_callback("world!", True)
            return PromptResult(
                response_type="text",
                text="Hello world!",
                in_token=30,
                out_token=12,
                model="stream-model",
            )

        mock_clients["prompt_client"].document_prompt.side_effect = (
            fake_document_prompt
        )
        rag = MultiHopRag(**mock_clients)

        received = []

        async def on_chunk(chunk, end_of_stream):
            received.append((chunk, end_of_stream))

        response, usage = await rag.query(
            "Stream test",
            streaming=True,
            chunk_callback=on_chunk,
        )

        assert received == [("Hello ", False), ("world!", True)]
        assert response == "Hello world!"
        assert usage == {
            "in_token": 30,
            "out_token": 12,
            "model": "stream-model",
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_query", ["", "   ", None, 123])
    async def test_invalid_query_raises_value_error(self, mock_clients, bad_query):
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(ValueError, match="query"):
            await rag.query(bad_query)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_doc_limit", [0, -1, True])
    async def test_invalid_doc_limit_raises_value_error(
        self, mock_clients, bad_doc_limit,
    ):
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(ValueError, match="doc_limit"):
            await rag.query("Valid query", doc_limit=bad_doc_limit)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_fetch_limit", [-1, True])
    async def test_invalid_fetch_limit_raises_value_error(
        self, mock_clients, bad_fetch_limit,
    ):
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(ValueError, match="fetch_limit"):
            await rag.query("Valid query", fetch_limit=bad_fetch_limit)

    @pytest.mark.asyncio
    async def test_prompt_client_error_propagates(self, mock_clients):
        mock_clients["prompt_client"].document_prompt.side_effect = RuntimeError(
            "LLM backend unavailable"
        )
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(RuntimeError, match="LLM backend unavailable"):
            await rag.query("What is the architecture?")

    @pytest.mark.asyncio
    async def test_streaming_without_chunk_callback_raises_value_error(
        self, mock_clients,
    ):
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(ValueError, match="chunk_callback"):
            await rag.query("Stream without callback", streaming=True)

    @pytest.mark.asyncio
    async def test_streaming_chunk_callback_failure_propagates(
        self, mock_clients,
    ):
        async def fake_document_prompt(
            query, documents, streaming=False, chunk_callback=None,
        ):
            await chunk_callback("partial ", False)
            return PromptResult(response_type="text", text="partial ")

        mock_clients["prompt_client"].document_prompt.side_effect = (
            fake_document_prompt
        )
        rag = MultiHopRag(**mock_clients)

        async def failing_callback(chunk, end_of_stream):
            raise ConnectionError("Downstream stream closed")

        with pytest.raises(ConnectionError, match="Downstream stream closed"):
            await rag.query(
                "Stream callback failure",
                streaming=True,
                chunk_callback=failing_callback,
            )

    @pytest.mark.asyncio
    async def test_usage_accumulates_across_stages_and_preserves_zero_tokens(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Answer",
            in_token=0,
            out_token=15,
            model="synth-model",
        )
        rag = MultiHopRag(**mock_clients)

        async def stub_retrieve(
            query, workspace, collection, doc_limit, fetch_limit,
            track_usage, explain_callback=None,
        ):
            track_usage(PromptResult(
                response_type="text",
                text="concept-a",
                in_token=0,
                out_token=0,
                model="concept-model",
            ))
            return ["doc-1"], ["chunk-1"]

        rag._retrieve_context = stub_retrieve

        response, usage = await rag.query("Multi-stage usage test")

        assert response == "Answer"
        assert usage == {
            "in_token": 0,
            "out_token": 15,
            "model": "synth-model",
        }
        mock_clients["prompt_client"].document_prompt.assert_awaited_once_with(
            query="Multi-stage usage test",
            documents=["doc-1"],
        )

    @pytest.mark.asyncio
    async def test_shared_query_helper_executes_against_multihop_rag_clients(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text",
            text="retention policy\nGDPR",
            in_token=11,
            out_token=4,
            model="concept-model",
        )
        mock_clients["embeddings_client"].embed.return_value = [
            [0.1, 0.2],
            [0.3, 0.4],
        ]
        chunk_match_1 = MagicMock(chunk_id="chunk-1")
        chunk_match_2 = MagicMock(chunk_id="chunk-2")
        mock_clients["doc_embeddings_client"].query.side_effect = [
            [chunk_match_1],
            [chunk_match_1, chunk_match_2],
        ]

        tracked = []
        rag = MultiHopRag(**mock_clients)
        query_helper = rag._create_query(
            workspace="ws1",
            collection="policies",
            fetch_limit=10,
            track_usage=tracked.append,
        )

        concepts = await query_helper.extract_concepts("retention and GDPR")
        docs, chunk_ids = await query_helper.get_docs(concepts, "retention and GDPR")

        assert concepts == ["retention policy", "GDPR"]
        assert chunk_ids == ["chunk-1", "chunk-2"]
        assert docs == ["Content for chunk-1", "Content for chunk-2"]
        assert len(tracked) == 1
        assert tracked[0].in_token == 11
