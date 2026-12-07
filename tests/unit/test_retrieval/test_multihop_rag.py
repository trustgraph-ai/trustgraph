"""
Unit tests for MultiHopRag core class (Part 1: functional single-hop RAG).
"""

import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock

from trustgraph.retrieval.document_rag.document_rag import Query
from trustgraph.retrieval.multihop_rag.multihop_rag import (
    MultiHopRag,
    MAX_SUPPORTED_HOPS,
    DEFAULT_MAX_HOPS,
    DEFAULT_TOTAL_DOC_LIMIT,
    _gather_strict,
    validate_collection,
)
from trustgraph.base import PromptResult
from trustgraph.api.explainability import (
    ExplainEntity,
    Question,
    Grounding,
    Exploration,
    Focus,
    Synthesis,
)
from trustgraph.schema import IRI


def _triples_to_tuples(triples):
    """Convert trustgraph.schema.Triple objects to (s, p, o) strings for ExplainEntity."""
    tuples = []
    for t in triples:
        s = t.s.iri if t.s.type == IRI else t.s.value
        p = t.p.iri if t.p.type == IRI else t.p.value
        o = t.o.iri if t.o.type == IRI else t.o.value
        tuples.append((s, p, o))
    return tuples


@pytest.fixture
def mock_fetch_chunk():
    async def fetch(chunk_id):
        return f"Content for {chunk_id}"
    return fetch


@pytest.fixture
def mock_clients(mock_fetch_chunk):
    prompt_client = AsyncMock()
    prompt_client.prompt.return_value = PromptResult(
        response_type="text",
        text="concept one",
        in_token=10,
        out_token=4,
        model="concept-model",
    )
    embeddings_client = AsyncMock()
    embeddings_client.embed.return_value = [[0.1, 0.2]]
    doc_embeddings_client = AsyncMock()
    doc_embeddings_client.query.return_value = [
        MagicMock(chunk_id="chunk-1", score=0.9),
    ]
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
        assert MAX_SUPPORTED_HOPS == 1
        assert rag.max_hops == DEFAULT_MAX_HOPS == 1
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
            max_hops=1,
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
        assert rag.max_hops == 1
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

    @pytest.mark.parametrize("bad_value", [0, -1, 2, 3, True, 1.5, "1"])
    def test_invalid_or_unsupported_max_hops_raises(self, mock_clients, bad_value):
        with pytest.raises(ValueError, match="max_hops"):
            MultiHopRag(**mock_clients, max_hops=bad_value)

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


class TestMultiHopRagRetrievalAndSynthesis:

    @pytest.mark.asyncio
    async def test_vector_retrieval_fetches_deduped_chunks_and_accumulates_usage(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text",
            text="retention policy\nGDPR",
            in_token=12,
            out_token=5,
            model="concept-model",
        )
        mock_clients["embeddings_client"].embed.return_value = [
            [0.1, 0.2],
            [0.3, 0.4],
        ]
        mock_clients["doc_embeddings_client"].query.side_effect = [
            [MagicMock(chunk_id="c1"), MagicMock(chunk_id="c2")],
            [MagicMock(chunk_id="c2"), MagicMock(chunk_id="c3")],
        ]
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Synthesized answer",
            in_token=42,
            out_token=18,
            model="synth-model",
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
            "in_token": 54,
            "out_token": 23,
            "model": "synth-model",
        }
        mock_clients["prompt_client"].document_prompt.assert_awaited_once_with(
            query="How do retention and GDPR interact?",
            documents=["Content for c1", "Content for c2", "Content for c3"],
        )

    @pytest.mark.asyncio
    async def test_keyword_mode_skips_concept_extraction_and_uses_kw_index(
        self, mock_clients,
    ):
        kw_client = AsyncMock()
        kw_client.query.return_value = [
            MagicMock(chunk_id="kw-1", score=5.0),
            MagicMock(chunk_id="kw-2", score=3.0),
        ]
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Keyword answer",
            in_token=20,
            out_token=10,
            model="synth-model",
        )
        rag = MultiHopRag(
            **mock_clients,
            kw_index_client=kw_client,
            retrieval_mode="keyword",
        )

        response, usage = await rag.query("BM25 query", collection="docs", doc_limit=5)

        assert response == "Keyword answer"
        assert usage == {"in_token": 20, "out_token": 10, "model": "synth-model"}
        mock_clients["prompt_client"].prompt.assert_not_awaited()
        mock_clients["embeddings_client"].embed.assert_not_awaited()
        kw_client.query.assert_awaited_once_with(
            query="BM25 query", limit=5, collection="docs",
        )
        mock_clients["prompt_client"].document_prompt.assert_awaited_once_with(
            query="BM25 query",
            documents=["Content for kw-1", "Content for kw-2"],
        )

    @pytest.mark.asyncio
    async def test_hybrid_mode_fuses_vector_and_keyword_results(self, mock_clients):
        kw_client = AsyncMock()
        kw_client.query.return_value = [
            MagicMock(chunk_id="shared", score=4.0),
            MagicMock(chunk_id="kw-only", score=3.0),
        ]
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="vec-only", score=0.9),
            MagicMock(chunk_id="shared", score=0.8),
        ]
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Hybrid answer",
            in_token=30,
            out_token=12,
            model="synth-model",
        )
        rag = MultiHopRag(
            **mock_clients,
            kw_index_client=kw_client,
            retrieval_mode="hybrid",
            vector_weight=1.0,
            keyword_weight=1.0,
        )

        response, _ = await rag.query("Hybrid query", doc_limit=3)

        assert response == "Hybrid answer"
        docs_sent = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        # "shared" appears in both rankings so RRF promotes it to rank 0
        assert docs_sent[0] == "Content for shared"
        assert set(docs_sent) == {
            "Content for shared",
            "Content for vec-only",
            "Content for kw-only",
        }

    @pytest.mark.asyncio
    async def test_reranker_and_mmr_diversity_reorder_and_cap_docs(self, mock_clients):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="c0"),
            MagicMock(chunk_id="c1"),
            MagicMock(chunk_id="c2"),
        ]

        async def fetch(cid):
            return {
                "c0": "alpha beta gamma",
                "c1": "alpha beta gamma duplicate",
                "c2": "quantum photon entanglement",
            }[cid]

        mock_clients["fetch_chunk"] = fetch
        reranker = AsyncMock()
        reranker.rerank.return_value = [
            MagicMock(document_id="0", score=0.95),
            MagicMock(document_id="1", score=0.93),
            MagicMock(document_id="2", score=0.88),
        ]
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text", text="Reranked answer",
        )

        rag = MultiHopRag(
            **mock_clients,
            reranker_client=reranker,
            rerank_diversity_mode="mmr",
            rerank_diversity_lambda=0.5,
        )

        response, _ = await rag.query("Test rerank", doc_limit=2, fetch_limit=5)

        assert response == "Reranked answer"
        reranker.rerank.assert_awaited_once()
        docs_sent = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert len(docs_sent) == 2
        assert docs_sent[0] == "alpha beta gamma"
        assert docs_sent[1] == "quantum photon entanglement"

    @pytest.mark.asyncio
    async def test_limit_precedence_preserves_doc_limit_and_caps_at_total_doc_limit(
        self, mock_clients,
    ):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id=f"c{i}") for i in range(15)
        ]
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text", text="ok",
        )

        # total_doc_limit=10 allows doc_limit=8 in full, and caps doc_limit=12 to 10.
        rag = MultiHopRag(
            **mock_clients,
            total_doc_limit=10,
        )

        await rag.query("Explicit doc_limit below cap", doc_limit=8)
        docs_8 = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert len(docs_8) == 8

        await rag.query("Explicit doc_limit above cap", doc_limit=12)
        docs_10 = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert len(docs_10) == 10

    @pytest.mark.asyncio
    async def test_non_streaming_query_handles_empty_text_and_none_usage(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text", text="concept", in_token=None, out_token=None, model=None,
        )
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text", text=None, in_token=None, out_token=None, model=None,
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
            assert documents == ["Content for chunk-1"]
            await chunk_callback("Hello ", False)
            await chunk_callback("world!", True)
            return PromptResult(
                response_type="text",
                text="Hello world!",
                in_token=30,
                out_token=12,
                model="stream-model",
            )

        mock_clients["prompt_client"].document_prompt.side_effect = fake_document_prompt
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
            "in_token": 40,
            "out_token": 16,
            "model": "stream-model",
        }


class TestMultiHopRagStrictErrorHandling:

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_query", ["", "   ", None, 123])
    async def test_invalid_query_raises_value_error(self, mock_clients, bad_query):
        rag = MultiHopRag(**mock_clients)
        with pytest.raises(ValueError, match="query"):
            await rag.query(bad_query)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_doc_limit", [0, -1, True])
    async def test_invalid_doc_limit_raises_value_error(self, mock_clients, bad_doc_limit):
        rag = MultiHopRag(**mock_clients)
        with pytest.raises(ValueError, match="doc_limit"):
            await rag.query("Valid query", doc_limit=bad_doc_limit)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_fetch_limit", [-1, True])
    async def test_invalid_fetch_limit_raises_value_error(self, mock_clients, bad_fetch_limit):
        rag = MultiHopRag(**mock_clients)
        with pytest.raises(ValueError, match="fetch_limit"):
            await rag.query("Valid query", fetch_limit=bad_fetch_limit)

    @pytest.mark.asyncio
    async def test_streaming_without_chunk_callback_raises_value_error(self, mock_clients):
        rag = MultiHopRag(**mock_clients)
        with pytest.raises(ValueError, match="chunk_callback"):
            await rag.query("Stream without callback", streaming=True)

    @pytest.mark.asyncio
    async def test_vector_retrieval_failure_propagates_and_cancels_sibling(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text", text="c1\nc2",
        )
        mock_clients["embeddings_client"].embed.return_value = [[0.1], [0.2]]

        sibling_cancelled = False

        async def doc_query(vector, limit, collection):
            nonlocal sibling_cancelled
            if vector == [0.1]:
                await asyncio.sleep(0.01)
                raise RuntimeError("vector store offline")
            try:
                await asyncio.sleep(5)
                return []
            except asyncio.CancelledError:
                sibling_cancelled = True
                raise

        mock_clients["doc_embeddings_client"].query.side_effect = doc_query
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(RuntimeError, match="vector store offline"):
            await rag.query("Vector failure")

        assert sibling_cancelled is True

    @pytest.mark.asyncio
    async def test_hybrid_keyword_failure_propagates_and_cancels_vector_task(
        self, mock_clients,
    ):
        vector_cancelled = False

        async def slow_embed(concepts):
            nonlocal vector_cancelled
            try:
                await asyncio.sleep(5)
                return [[0.1]]
            except asyncio.CancelledError:
                vector_cancelled = True
                raise

        async def failing_kw(**kwargs):
            await asyncio.sleep(0.01)
            raise RuntimeError("keyword index unavailable")

        mock_clients["embeddings_client"].embed.side_effect = slow_embed
        kw_client = AsyncMock()
        kw_client.query.side_effect = failing_kw

        rag = MultiHopRag(
            **mock_clients,
            kw_index_client=kw_client,
            retrieval_mode="hybrid",
        )

        with pytest.raises(RuntimeError, match="keyword index unavailable"):
            await rag.query("Hybrid failure")

        assert vector_cancelled is True
        mock_clients["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_chunk_fetch_failure_propagates_without_partial_answer(
        self, mock_clients,
    ):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="ok-chunk"),
            MagicMock(chunk_id="broken-chunk"),
        ]

        async def flaky_fetch(chunk_id):
            if chunk_id == "broken-chunk":
                raise RuntimeError("librarian fetch failed")
            return "ok content"

        mock_clients["fetch_chunk"] = flaky_fetch
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(RuntimeError, match="librarian fetch failed"):
            await rag.query("Chunk fetch error")

        mock_clients["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reranker_failure_propagates(self, mock_clients):
        reranker = AsyncMock()
        reranker.rerank.side_effect = RuntimeError("reranker unavailable")
        rag = MultiHopRag(**mock_clients, reranker_client=reranker)

        with pytest.raises(RuntimeError, match="reranker unavailable"):
            await rag.query("Reranker failure")

        mock_clients["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_synthesis_failure_propagates(self, mock_clients):
        mock_clients["prompt_client"].document_prompt.side_effect = RuntimeError(
            "LLM backend unavailable"
        )
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(RuntimeError, match="LLM backend unavailable"):
            await rag.query("What is the architecture?")

    @pytest.mark.asyncio
    async def test_streaming_chunk_callback_failure_propagates(self, mock_clients):
        async def fake_document_prompt(
            query, documents, streaming=False, chunk_callback=None,
        ):
            await chunk_callback("partial ", False)
            return PromptResult(response_type="text", text="partial ")

        mock_clients["prompt_client"].document_prompt.side_effect = fake_document_prompt
        rag = MultiHopRag(**mock_clients)

        async def failing_callback(chunk, end_of_stream):
            raise ConnectionError("Downstream stream closed")

        with pytest.raises(ConnectionError, match="Downstream stream closed"):
            await rag.query(
                "Stream callback failure",
                streaming=True,
                chunk_callback=failing_callback,
            )


class TestMultiHopRagProvenanceAndSaveAnswer:

    @pytest.mark.asyncio
    async def test_provenance_stages_parse_with_explainability_entities(
        self, mock_clients,
    ):
        reranker = AsyncMock()
        reranker.rerank.return_value = [MagicMock(document_id="0", score=0.91)]
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Explainable answer",
            in_token=25,
            out_token=10,
            model="synth-model",
        )
        rag = MultiHopRag(**mock_clients, reranker_client=reranker)

        events = []

        async def on_explain(triples, explain_id):
            events.append((explain_id, triples))

        saved = []

        async def on_save(doc_id, text):
            saved.append((doc_id, text))

        answer, _ = await rag.query(
            "Explain provenance",
            explain_callback=on_explain,
            save_answer_callback=on_save,
        )

        assert answer == "Explainable answer"
        assert len(saved) == 1
        assert saved[0][1] == "Explainable answer"
        assert len(events) == 5

        entities = [
            ExplainEntity.from_triples(uri, _triples_to_tuples(triples))
            for uri, triples in events
        ]
        assert isinstance(entities[0], Question)
        assert entities[0].query == "Explain provenance"
        assert isinstance(entities[1], Grounding)
        assert entities[1].concepts == ["concept one"]
        assert isinstance(entities[2], Exploration)
        assert entities[2].chunk_count == 1
        assert isinstance(entities[3], Focus)
        assert isinstance(entities[4], Synthesis)
        assert entities[4].document == saved[0][0]

    @pytest.mark.asyncio
    async def test_save_answer_failure_is_best_effort_and_retains_answer(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Preserved answer",
            in_token=15,
            out_token=8,
            model="synth-model",
        )
        rag = MultiHopRag(**mock_clients)

        events = []

        async def on_explain(triples, explain_id):
            events.append((explain_id, triples))

        async def failing_save(doc_id, text):
            raise RuntimeError("librarian disk full")

        answer, usage = await rag.query(
            "Save failure test",
            explain_callback=on_explain,
            save_answer_callback=failing_save,
        )

        assert answer == "Preserved answer"
        assert usage["model"] == "synth-model"
        # Question, Grounding, Exploration, Synthesis (no reranker -> no Focus)
        assert len(events) == 4
        synth = ExplainEntity.from_triples(
            events[-1][0], _triples_to_tuples(events[-1][1]),
        )
        assert isinstance(synth, Synthesis)
        assert synth.document == ""

    @pytest.mark.asyncio
    async def test_failed_stage_does_not_emit_downstream_provenance(
        self, mock_clients,
    ):
        async def failing_fetch(chunk_id):
            raise RuntimeError("chunk missing")

        mock_clients["fetch_chunk"] = failing_fetch
        rag = MultiHopRag(**mock_clients)

        events = []

        async def on_explain(triples, explain_id):
            events.append((explain_id, triples))

        with pytest.raises(RuntimeError, match="chunk missing"):
            await rag.query("Failing provenance", explain_callback=on_explain)

        # Only Question and Grounding succeeded; Exploration and Synthesis must NOT be emitted
        assert len(events) == 2
        entities = [
            ExplainEntity.from_triples(uri, _triples_to_tuples(triples))
            for uri, triples in events
        ]
        assert isinstance(entities[0], Question)
        assert isinstance(entities[1], Grounding)

    def test_hybrid_mode_rejects_both_weights_zero(self, mock_clients):
        mock_clients["kw_index_client"] = AsyncMock()
        with pytest.raises(
            ValueError,
            match="hybrid retrieval_mode requires vector_weight \\+ keyword_weight > 0",
        ):
            MultiHopRag(
                **mock_clients,
                retrieval_mode="hybrid",
                vector_weight=0.0,
                keyword_weight=0.0,
            )

    @pytest.mark.asyncio
    async def test_concurrent_queries_preserve_isolated_rerank_provenance_parent(
        self, mock_clients,
    ):
        """Concurrent queries on one MultiHopRag must not share reranked state."""
        reranker = AsyncMock()
        reranker.rerank.return_value = [
            MagicMock(document_id="0", score=0.9),
        ]
        mock_clients["reranker_client"] = reranker

        # Query A returns chunks (reranked=True); Query B returns no chunks (reranked=False).
        query_a_synthesizing = asyncio.Event()
        release_query_a = asyncio.Event()

        async def mock_doc_embed_query(vector, limit, collection):
            if collection == "with-docs":
                return [MagicMock(chunk_id="c1", score=0.9)]
            return []

        mock_clients["doc_embeddings_client"].query.side_effect = (
            mock_doc_embed_query
        )

        async def mock_doc_prompt(query, documents, **kwargs):
            if query == "query-a":
                query_a_synthesizing.set()
                await release_query_a.wait()
                return PromptResult(
                    response_type="text", text="Answer A",
                    in_token=10, out_token=5, model="m",
                )
            return PromptResult(
                response_type="text", text="Answer B",
                in_token=8, out_token=4, model="m",
            )

        mock_clients["prompt_client"].document_prompt.side_effect = (
            mock_doc_prompt
        )

        rag = MultiHopRag(**mock_clients)
        events_a = []
        events_b = []

        async def on_explain_a(triples, explain_id):
            events_a.append((explain_id, triples))

        async def on_explain_b(triples, explain_id):
            events_b.append((explain_id, triples))

        task_a = asyncio.create_task(
            rag.query(
                "query-a",
                collection="with-docs",
                explain_callback=on_explain_a,
            )
        )
        await asyncio.wait_for(query_a_synthesizing.wait(), timeout=5.0)

        # Run query B to completion while query A is paused in synthesis
        await rag.query(
            "query-b",
            collection="empty-docs",
            explain_callback=on_explain_b,
        )
        release_query_a.set()
        await task_a

        # Query A had reranking -> Synthesis prov:wasDerivedFrom must be its Focus URI
        foc_a = [
            uri for uri, t in events_a
            if isinstance(
                ExplainEntity.from_triples(uri, _triples_to_tuples(t)), Focus
            )
        ]
        syn_a_tuples = _triples_to_tuples(events_a[-1][1])
        syn_a = ExplainEntity.from_triples(events_a[-1][0], syn_a_tuples)
        assert len(foc_a) == 1
        assert isinstance(syn_a, Synthesis)
        assert (
            events_a[-1][0],
            "http://www.w3.org/ns/prov#wasDerivedFrom",
            foc_a[0],
        ) in syn_a_tuples

        # Query B had 0 docs -> no Focus -> Synthesis prov:wasDerivedFrom must be Exploration URI
        exp_b = [
            uri for uri, t in events_b
            if isinstance(
                ExplainEntity.from_triples(uri, _triples_to_tuples(t)),
                Exploration,
            )
        ]
        syn_b_tuples = _triples_to_tuples(events_b[-1][1])
        syn_b = ExplainEntity.from_triples(events_b[-1][0], syn_b_tuples)
        assert len(exp_b) == 1
        assert isinstance(syn_b, Synthesis)
        assert (
            events_b[-1][0],
            "http://www.w3.org/ns/prov#wasDerivedFrom",
            exp_b[0],
        ) in syn_b_tuples


class TestGatherStrict:

    @pytest.mark.asyncio
    async def test_zero_coroutines_returns_empty_list(self):
        assert await _gather_strict() == []

    @pytest.mark.asyncio
    async def test_first_pending_second_cancels_itself_cancels_sibling_and_propagates(self):
        first_started = asyncio.Event()
        first_cancelled = False
        first_finished = False

        async def first():
            nonlocal first_cancelled, first_finished
            first_started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                first_cancelled = True
                raise
            finally:
                first_finished = True

        async def second():
            await first_started.wait()
            asyncio.current_task().cancel()
            await asyncio.sleep(0)

        with pytest.raises(asyncio.CancelledError):
            await _gather_strict(first(), second())

        assert first_cancelled is True
        assert first_finished is True

    @pytest.mark.asyncio
    async def test_first_cancels_itself_second_pending_cancels_sibling_and_propagates(self):
        second_started = asyncio.Event()
        second_cancelled = False
        second_finished = False

        async def first():
            await second_started.wait()
            asyncio.current_task().cancel()
            await asyncio.sleep(0)

        async def second():
            nonlocal second_cancelled, second_finished
            second_started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                second_cancelled = True
                raise
            finally:
                second_finished = True

        with pytest.raises(asyncio.CancelledError):
            await _gather_strict(first(), second())

        assert second_cancelled is True
        assert second_finished is True

    @pytest.mark.asyncio
    async def test_parent_cancellation_cancels_and_cleans_up_all_children(self):
        both_started = [asyncio.Event(), asyncio.Event()]
        cancelled_flags = [False, False]
        finished_flags = [False, False]

        async def child(idx):
            both_started[idx].set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled_flags[idx] = True
                raise
            finally:
                finished_flags[idx] = True

        parent = asyncio.create_task(_gather_strict(child(0), child(1)))
        await asyncio.wait_for(
            asyncio.gather(both_started[0].wait(), both_started[1].wait()),
            timeout=5.0,
        )

        parent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parent

        assert cancelled_flags == [True, True]
        assert finished_flags == [True, True]

    @pytest.mark.asyncio
    async def test_exception_cancels_pending_sibling_and_waits_for_termination(self):
        sibling_started = asyncio.Event()
        sibling_finished = False

        async def slow_sibling():
            nonlocal sibling_finished
            sibling_started.set()
            try:
                await asyncio.sleep(10)
            finally:
                sibling_finished = True

        async def failing():
            await sibling_started.wait()
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await _gather_strict(slow_sibling(), failing())

        assert sibling_finished is True

    @pytest.mark.asyncio
    async def test_multiple_exceptions_raises_first_and_drains_remaining(self):
        barrier = asyncio.Event()

        async def fail_first():
            await barrier.wait()
            raise ValueError("first failure")

        async def fail_second():
            barrier.set()
            raise KeyError("second failure")

        with pytest.raises((ValueError, KeyError)):
            await _gather_strict(fail_first(), fail_second())


class TestRerankerResultValidation:

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_id", ["-1", "-5", "2", "99", "not-an-int", "1.5", "", True, None])
    async def test_invalid_reranker_document_id_raises_value_error(
        self, mock_clients, bad_id,
    ):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="c0"),
            MagicMock(chunk_id="c1"),
        ]
        reranker = AsyncMock()
        reranker.rerank.return_value = [
            MagicMock(document_id=bad_id, score=0.9),
        ]
        rag = MultiHopRag(**mock_clients, reranker_client=reranker)

        with pytest.raises(ValueError, match="document_id"):
            await rag.query("Test invalid reranker id", doc_limit=2)

    @pytest.mark.asyncio
    async def test_duplicate_reranker_document_ids_are_deduplicated_preserving_order(
        self, mock_clients,
    ):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="c0"),
            MagicMock(chunk_id="c1"),
            MagicMock(chunk_id="c2"),
        ]
        reranker = AsyncMock()
        reranker.rerank.return_value = [
            MagicMock(document_id="2", score=0.95),
            MagicMock(document_id="2", score=0.90),
            MagicMock(document_id="0", score=0.80),
            MagicMock(document_id="0", score=0.70),
        ]
        rag = MultiHopRag(**mock_clients, reranker_client=reranker)

        await rag.query("Dedup rerank", doc_limit=3)

        docs_sent = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert docs_sent == ["Content for c2", "Content for c0"]

    @pytest.mark.asyncio
    async def test_empty_reranker_results_preserves_original_docs_and_skips_focus(
        self, mock_clients, caplog,
    ):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="c0"),
            MagicMock(chunk_id="c1"),
            MagicMock(chunk_id="c2"),
        ]
        reranker = AsyncMock()
        reranker.rerank.return_value = []
        rag = MultiHopRag(**mock_clients, reranker_client=reranker)

        events = []

        async def on_explain(triples, explain_id):
            events.append((explain_id, triples))

        with caplog.at_level("WARNING"):
            await rag.query(
                "Empty rerank fallback",
                doc_limit=2,
                fetch_limit=3,
                explain_callback=on_explain,
            )

        docs_sent = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert docs_sent == ["Content for c0", "Content for c1"]
        assert "Reranker returned no results" in caplog.text

        entities = [
            ExplainEntity.from_triples(uri, _triples_to_tuples(t))
            for uri, t in events
        ]
        assert not any(isinstance(e, Focus) for e in entities)
        # Synthesis must derive from Exploration when reranker returned no results
        exp_uri = events[2][0]
        syn_tuples = _triples_to_tuples(events[-1][1])
        assert (
            events[-1][0],
            "http://www.w3.org/ns/prov#wasDerivedFrom",
            exp_uri,
        ) in syn_tuples

    @pytest.mark.asyncio
    async def test_valid_reordered_reranker_results_and_empty_input_docs(
        self, mock_clients,
    ):
        mock_clients["doc_embeddings_client"].query.return_value = [
            MagicMock(chunk_id="c0"),
            MagicMock(chunk_id="c1"),
        ]
        reranker = AsyncMock()
        reranker.rerank.return_value = [
            MagicMock(document_id="1", score=0.98),
            MagicMock(document_id="0", score=0.55),
        ]
        rag = MultiHopRag(**mock_clients, reranker_client=reranker)

        await rag.query("Valid reorder", doc_limit=2)
        docs_sent = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert docs_sent == ["Content for c1", "Content for c0"]

        # Empty retrieved docs must not call reranker at all
        reranker.rerank.reset_mock()
        mock_clients["doc_embeddings_client"].query.return_value = []
        await rag.query("No docs found", doc_limit=2)
        reranker.rerank.assert_not_awaited()
        docs_sent_empty = mock_clients["prompt_client"].document_prompt.call_args.kwargs["documents"]
        assert docs_sent_empty == []


class TestCollectionNormalizationInCore:

    @pytest.mark.parametrize("raw,expected", [
        (None, "default"),
        ("", "default"),
        ("   ", "default"),
        ("policies", "policies"),
        ("  policies  ", "policies"),
    ])
    @pytest.mark.asyncio
    async def test_query_normalizes_collection(self, mock_clients, raw, expected):
        rag = MultiHopRag(**mock_clients)
        await rag.query("Collection check", collection=raw, doc_limit=2)
        call_kwargs = mock_clients["doc_embeddings_client"].query.call_args.kwargs
        assert call_kwargs["collection"] == expected

    @pytest.mark.parametrize("bad_collection", [123, True, ["default"], {"name": "x"}])
    @pytest.mark.asyncio
    async def test_query_rejects_non_string_collection(
        self, mock_clients, bad_collection,
    ):
        rag = MultiHopRag(**mock_clients)
        with pytest.raises(ValueError, match="collection"):
            await rag.query("Bad collection", collection=bad_collection)


class TestFetchLimitWithoutReranker:

    @pytest.mark.asyncio
    async def test_vector_mode_without_reranker_caps_fetch_to_doc_limit(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text", text="single-concept", in_token=1, out_token=1, model="m",
        )
        mock_clients["embeddings_client"].embed.return_value = [[[0.1, 0.2]]]
        rag = MultiHopRag(**mock_clients, retrieval_mode="vector")

        await rag.query("No reranker vector", doc_limit=5, fetch_limit=200)

        assert mock_clients["doc_embeddings_client"].query.call_args.kwargs["limit"] == 5

    @pytest.mark.asyncio
    async def test_keyword_mode_without_reranker_caps_fetch_to_doc_limit(
        self, mock_clients,
    ):
        kw_client = AsyncMock()
        kw_client.query.return_value = [MagicMock(chunk_id="kw-1", score=1.0)]
        rag = MultiHopRag(
            **mock_clients, kw_index_client=kw_client, retrieval_mode="keyword",
        )

        await rag.query("No reranker keyword", doc_limit=4, fetch_limit=150)

        assert kw_client.query.call_args.kwargs["limit"] == 4

    @pytest.mark.asyncio
    async def test_hybrid_mode_without_reranker_preserves_fetch_limit_for_rrf(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text", text="single-concept", in_token=1, out_token=1, model="m",
        )
        mock_clients["embeddings_client"].embed.return_value = [[[0.1, 0.2]]]
        kw_client = AsyncMock()
        kw_client.query.return_value = [MagicMock(chunk_id="kw-1", score=1.0)]
        rag = MultiHopRag(
            **mock_clients, kw_index_client=kw_client, retrieval_mode="hybrid",
        )

        await rag.query("Hybrid RRF pool", doc_limit=4, fetch_limit=20)

        assert mock_clients["doc_embeddings_client"].query.call_args.kwargs["limit"] == 20
        assert kw_client.query.call_args.kwargs["limit"] == 20

    @pytest.mark.asyncio
    async def test_vector_mode_with_reranker_honors_overfetch_and_explicit_fetch_limit(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text", text="single-concept", in_token=1, out_token=1, model="m",
        )
        mock_clients["embeddings_client"].embed.return_value = [[[0.1, 0.2]]]
        reranker = AsyncMock()
        reranker.rerank.return_value = [MagicMock(document_id="0", score=0.9)]
        rag = MultiHopRag(
            **mock_clients, reranker_client=reranker, retrieval_mode="vector",
        )

        await rag.query("Reranker explicit fetch", doc_limit=5, fetch_limit=25)
        assert mock_clients["doc_embeddings_client"].query.call_args.kwargs["limit"] == 25

        mock_clients["doc_embeddings_client"].query.reset_mock()
        await rag.query("Reranker default overfetch", doc_limit=5, fetch_limit=0)
        assert mock_clients["doc_embeddings_client"].query.call_args.kwargs["limit"] == 15
