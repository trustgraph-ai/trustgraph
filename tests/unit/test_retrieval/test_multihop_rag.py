"""
Unit tests for MultiHopRag core class (single-hop and iterative multi-hop RAG).
"""

import asyncio
import dataclasses
import json
import pytest
from jsonschema import ValidationError, validate as jsonschema_validate
from unittest.mock import MagicMock, AsyncMock

from trustgraph.retrieval.document_rag.document_rag import Query
from trustgraph.retrieval.multihop_rag.multihop_rag import (
    MultiHopRag,
    DEFAULT_MAX_HOPS,
    DEFAULT_TOTAL_DOC_LIMIT,
    _AccumulatedContext,
    _MAX_FOLLOW_UP_QUERIES_PER_HOP,
    _TERM_BUDGET_EXHAUSTED,
    _TERM_MAX_HOPS_REACHED,
    _TERM_NO_NEW_DOCUMENTS,
    _TERM_NO_NEW_QUERIES,
    _TERM_SUFFICIENT,
    _gather_strict,
    _normalize_query,
    validate_collection,
)
from trustgraph.retrieval.multihop_rag import reflection as reflection_module
from trustgraph.retrieval.multihop_rag.reflection import (
    REFLECTION_PROMPT_ID,
    REFLECTION_RESPONSE_SCHEMA,
    ReflectionDecision,
    get_reflection_response_schema,
    parse_reflection_response,
)
from trustgraph.base import PromptResult, is_strict_mode_compatible
from trustgraph.base.schema_compatibility import UNSUPPORTED_KEYWORDS
from trustgraph.template.prompt_manager import PromptManager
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
            max_hops=3,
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
        assert rag.max_hops == 3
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

    @pytest.mark.parametrize("bad_value", [0, -1, True, False, 1.5, "1"])
    def test_invalid_max_hops_raises(self, mock_clients, bad_value):
        with pytest.raises(ValueError, match="max_hops"):
            MultiHopRag(**mock_clients, max_hops=bad_value)

    @pytest.mark.parametrize("good_value", [1, 2, 3, 10])
    def test_positive_max_hops_accepted(self, mock_clients, good_value):
        rag = MultiHopRag(**mock_clients, max_hops=good_value)
        assert rag.max_hops == good_value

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


class TestReflectionSchema:

    def test_reflection_schema_is_strict_mode_compatible(self):
        assert is_strict_mode_compatible(REFLECTION_RESPONSE_SCHEMA) is True

    def test_reflection_schema_has_required_fields_and_no_unsupported_keywords(self):
        assert REFLECTION_RESPONSE_SCHEMA["type"] == "object"
        assert REFLECTION_RESPONSE_SCHEMA["additionalProperties"] is False
        assert set(REFLECTION_RESPONSE_SCHEMA["required"]) == {
            "status",
            "follow_up_queries",
        }
        assert set(REFLECTION_RESPONSE_SCHEMA["properties"].keys()) == {
            "status",
            "follow_up_queries",
        }

        def walk_keys(node):
            if isinstance(node, dict):
                assert not (UNSUPPORTED_KEYWORDS & node.keys())
                for val in node.values():
                    walk_keys(val)
            elif isinstance(node, list):
                for item in node:
                    walk_keys(item)

        walk_keys(REFLECTION_RESPONSE_SCHEMA)

    def test_reflection_schema_validates_expected_payloads(self):
        jsonschema_validate(
            instance={"status": "sufficient", "follow_up_queries": []},
            schema=REFLECTION_RESPONSE_SCHEMA,
        )
        jsonschema_validate(
            instance={"status": "follow_up", "follow_up_queries": ["q1", "q2"]},
            schema=REFLECTION_RESPONSE_SCHEMA,
        )

        with pytest.raises(ValidationError):
            jsonschema_validate(
                instance={"status": "unknown", "follow_up_queries": []},
                schema=REFLECTION_RESPONSE_SCHEMA,
            )

        with pytest.raises(ValidationError):
            jsonschema_validate(
                instance={
                    "status": "sufficient",
                    "follow_up_queries": [],
                    "extra": True,
                },
                schema=REFLECTION_RESPONSE_SCHEMA,
            )

    @pytest.mark.asyncio
    async def test_prompt_manager_uses_structured_output_for_reflection_prompt(self):
        template_str = (
            "Assess whether the retrieved documents are sufficient to answer "
            "the question.\n\n"
            "Question:\n{{ query }}\n\n"
            "{% if previous_queries %}Previous queries:\n"
            "{% for pq in previous_queries %}- {{ pq }}\n{% endfor %}\n{% endif %}"
            "Documents:\n"
            "{% for doc in documents %}- {{ doc }}\n{% endfor %}"
        )
        pm = PromptManager()
        pm.load_config({
            "system": json.dumps("Return valid JSON only."),
            f"template.{REFLECTION_PROMPT_ID}": json.dumps({
                "id": REFLECTION_PROMPT_ID,
                "prompt": template_str,
                "response-type": "json",
                "schema": REFLECTION_RESPONSE_SCHEMA,
            }),
        })

        mock_llm = AsyncMock(
            return_value='{"status": "follow_up", "follow_up_queries": ["GDPR article 17"]}'
        )
        obj = await pm.invoke(
            REFLECTION_PROMPT_ID,
            {
                "query": "How do retention and GDPR interact?",
                "documents": ["Retention is 7 years."],
                "previous_queries": ["retention policy"],
            },
            mock_llm,
        )

        assert obj == {
            "status": "follow_up",
            "follow_up_queries": ["GDPR article 17"],
        }
        llm_kwargs = mock_llm.call_args.kwargs
        assert llm_kwargs["response_format"] == "json"
        assert llm_kwargs["schema"] == REFLECTION_RESPONSE_SCHEMA
        assert "How do retention and GDPR interact?" in llm_kwargs["prompt"]
        assert "Retention is 7 years." in llm_kwargs["prompt"]
        assert "retention policy" in llm_kwargs["prompt"]

    def test_schema_defensive_copy_prevents_canonical_mutation(self):
        schema_copy = get_reflection_response_schema()

        assert is_strict_mode_compatible(schema_copy) is True
        assert json.loads(json.dumps(schema_copy)) == schema_copy
        jsonschema_validate(
            instance={"status": "sufficient", "follow_up_queries": []},
            schema=schema_copy,
        )

        # Mutate top-level and nested fields on the returned copy
        schema_copy["additionalProperties"] = True
        schema_copy["required"].append("extra")
        schema_copy["properties"]["status"]["enum"].append("invalid")
        schema_copy["properties"]["extra"] = {"type": "string"}

        # Mutate a module-attribute copy as well
        attr_copy = reflection_module.REFLECTION_RESPONSE_SCHEMA
        attr_copy["type"] = "array"
        attr_copy["properties"].clear()

        # Canonical schema must remain untouched for both access patterns
        fresh_helper = get_reflection_response_schema()
        fresh_attr = reflection_module.REFLECTION_RESPONSE_SCHEMA

        assert fresh_helper == fresh_attr
        assert fresh_helper["type"] == "object"
        assert fresh_helper["additionalProperties"] is False
        assert fresh_helper["required"] == ["status", "follow_up_queries"]
        assert set(fresh_helper["properties"].keys()) == {
            "status",
            "follow_up_queries",
        }
        assert fresh_helper["properties"]["status"]["enum"] == [
            "sufficient",
            "follow_up",
        ]
        assert is_strict_mode_compatible(fresh_helper) is True


class TestReflectionResponseValidation:

    def test_valid_sufficient_json_response(self):
        result = PromptResult(
            response_type="json",
            object={"status": "sufficient", "follow_up_queries": []},
            in_token=100,
            out_token=20,
            model="reflect-model",
        )
        decision = parse_reflection_response(result)

        assert decision == ReflectionDecision(
            status="sufficient",
            follow_up_queries=(),
        )

    def test_valid_follow_up_single_query_json_response(self):
        result = PromptResult(
            response_type="json",
            object={
                "status": "follow_up",
                "follow_up_queries": ["GDPR erasure timeline"],
            },
        )
        decision = parse_reflection_response(result)

        assert decision == ReflectionDecision(
            status="follow_up",
            follow_up_queries=("GDPR erasure timeline",),
        )

    def test_valid_follow_up_multiple_queries_json_response(self):
        result = PromptResult(
            response_type="json",
            object={
                "status": "follow_up",
                "follow_up_queries": [
                    "GDPR erasure timeline",
                    "backup retention exceptions",
                ],
            },
        )
        decision = parse_reflection_response(result)

        assert decision == ReflectionDecision(
            status="follow_up",
            follow_up_queries=(
                "GDPR erasure timeline",
                "backup retention exceptions",
            ),
        )

    def test_valid_text_response_fallback(self):
        sufficient_result = PromptResult(
            response_type="text",
            text='  {"status": "sufficient", "follow_up_queries": []}  ',
        )
        assert parse_reflection_response(sufficient_result) == ReflectionDecision(
            status="sufficient",
            follow_up_queries=(),
        )

        follow_up_result = PromptResult(
            response_type="text",
            text='{"status": "follow_up", "follow_up_queries": ["missing detail"]}',
        )
        assert parse_reflection_response(follow_up_result) == ReflectionDecision(
            status="follow_up",
            follow_up_queries=("missing detail",),
        )

    @pytest.mark.parametrize("fenced_text,expected", [
        (
            '```json\n{"status": "sufficient", "follow_up_queries": []}\n```',
            ReflectionDecision(status="sufficient", follow_up_queries=()),
        ),
        (
            '  ```\n{"status": "follow_up", "follow_up_queries": ["GDPR article 17"]}\n```  ',
            ReflectionDecision(
                status="follow_up",
                follow_up_queries=("GDPR article 17",),
            ),
        ),
        (
            '```json{"status": "sufficient", "follow_up_queries": []}```',
            ReflectionDecision(status="sufficient", follow_up_queries=()),
        ),
    ])
    def test_valid_markdown_fenced_json_text_response(
        self, fenced_text, expected,
    ):
        result = PromptResult(response_type="text", text=fenced_text)
        assert parse_reflection_response(result) == expected

    @pytest.mark.parametrize("bad_fenced_text", [
        '```json\n{not valid json}\n```',
        '```json\n{"status": "sufficient"\n```',
        '```json\n   \n```',
        '```\n\n```',
        '```json\n{"status": "sufficient", "follow_up_queries": []}\n',
        '```json\n{"status": "sufficient", "follow_up_queries": []}\n```\nHere is why it is sufficient.',
        'Here is the JSON:\n```json\n{"status": "sufficient", "follow_up_queries": []}\n```',
        '{"status": "sufficient", "follow_up_queries": []} Note: all details covered.',
        '```json\n{"status": "sufficient", "follow_up_queries": []}\n```\n```json\n{"status": "sufficient", "follow_up_queries": []}\n```',
        '```yaml\n{"status": "sufficient", "follow_up_queries": []}\n```',
    ])
    def test_malformed_fenced_json_and_prose_raise_value_error(
        self, bad_fenced_text,
    ):
        result = PromptResult(response_type="text", text=bad_fenced_text)
        with pytest.raises(ValueError):
            parse_reflection_response(result)

    def test_trims_whitespace_and_deduplicates_preserving_order(self):
        raw_list = [
            "  first query  ",
            "\tsecond query\n",
            "first query",
            "  second query ",
            "third query",
            "first query  ",
        ]
        payload = {"status": "follow_up", "follow_up_queries": raw_list}
        result = PromptResult(response_type="json", object=payload)

        decision = parse_reflection_response(result)

        assert decision.status == "follow_up"
        assert decision.follow_up_queries == (
            "first query",
            "second query",
            "third query",
        )

        # Mutating source payload after validation must not affect decision
        raw_list.append("mutated query")
        payload["status"] = "sufficient"
        assert decision == ReflectionDecision(
            status="follow_up",
            follow_up_queries=("first query", "second query", "third query"),
        )

    def test_reflection_decision_is_immutable(self):
        decision = ReflectionDecision(
            status="follow_up",
            follow_up_queries=("q1",),
        )
        assert isinstance(decision.follow_up_queries, tuple)
        with pytest.raises(dataclasses.FrozenInstanceError):
            decision.status = "sufficient"
        with pytest.raises(dataclasses.FrozenInstanceError):
            decision.follow_up_queries = ()

    @pytest.mark.parametrize("bad_text", [
        "{not valid json",
        '{"status": "sufficient"',
        "",
        "   \n\t  ",
        None,
        "sufficient",
    ])
    def test_malformed_json_text_raises_value_error(self, bad_text):
        result = PromptResult(response_type="text", text=bad_text)
        with pytest.raises(ValueError):
            parse_reflection_response(result)

    @pytest.mark.parametrize("bad_result", [
        PromptResult(response_type="json", object=None),
        PromptResult(response_type="json", object="sufficient"),
        PromptResult(response_type="json", object=123),
        PromptResult(response_type="json", object=True),
        PromptResult(response_type="json", object=["sufficient"]),
        PromptResult(response_type="jsonl", objects=[]),
        PromptResult(
            response_type="jsonl",
            objects=[{"status": "sufficient", "follow_up_queries": []}],
        ),
        PromptResult(response_type="text", text="[]"),
        PromptResult(response_type="text", text='"sufficient"'),
        PromptResult(response_type="text", text="42"),
        PromptResult(response_type="text", text="true"),
        PromptResult(response_type="text", text="null"),
        PromptResult(response_type="unknown", text="{}"),
        None,
    ])
    def test_non_dict_json_root_and_invalid_transport_raise_value_error(
        self, bad_result,
    ):
        with pytest.raises(ValueError):
            parse_reflection_response(bad_result)

    def test_missing_status_raises_value_error(self):
        result = PromptResult(
            response_type="json",
            object={"follow_up_queries": []},
        )
        with pytest.raises(ValueError, match="status"):
            parse_reflection_response(result)

    @pytest.mark.parametrize("bad_status", [
        "done",
        "SUFFICIENT",
        "FOLLOW_UP",
        " sufficient ",
        "",
        None,
        1,
        True,
    ])
    def test_unsupported_status_raises_value_error(self, bad_status):
        result = PromptResult(
            response_type="json",
            object={"status": bad_status, "follow_up_queries": []},
        )
        with pytest.raises(ValueError, match="status"):
            parse_reflection_response(result)

    @pytest.mark.parametrize("status", ["sufficient", "follow_up"])
    def test_missing_follow_up_queries_raises_value_error(self, status):
        result = PromptResult(
            response_type="json",
            object={"status": status},
        )
        with pytest.raises(ValueError, match="follow_up_queries"):
            parse_reflection_response(result)

    @pytest.mark.parametrize("bad_queries", [
        "single query string",
        None,
        123,
        True,
        {"query": "x"},
    ])
    def test_wrong_follow_up_queries_type_raises_value_error(self, bad_queries):
        result = PromptResult(
            response_type="json",
            object={"status": "follow_up", "follow_up_queries": bad_queries},
        )
        with pytest.raises(ValueError, match="follow_up_queries"):
            parse_reflection_response(result)

    def test_empty_follow_up_queries_when_follow_up_raises_value_error(self):
        result = PromptResult(
            response_type="json",
            object={"status": "follow_up", "follow_up_queries": []},
        )
        with pytest.raises(ValueError, match="follow_up"):
            parse_reflection_response(result)

    @pytest.mark.parametrize("queries", [
        ["unneeded query"],
        ["q1", "q2"],
        ["   "],
    ])
    def test_non_empty_follow_up_queries_when_sufficient_raises_value_error(
        self, queries,
    ):
        result = PromptResult(
            response_type="json",
            object={"status": "sufficient", "follow_up_queries": queries},
        )
        with pytest.raises(ValueError):
            parse_reflection_response(result)

    @pytest.mark.parametrize("bad_items", [
        [123],
        [None],
        [True],
        [{"query": "x"}],
        [["nested"]],
        ["valid query", 42],
    ])
    def test_non_string_follow_up_query_values_raise_value_error(self, bad_items):
        result = PromptResult(
            response_type="json",
            object={"status": "follow_up", "follow_up_queries": bad_items},
        )
        with pytest.raises(ValueError, match="must be a string"):
            parse_reflection_response(result)

    @pytest.mark.parametrize("blank_items", [
        [""],
        ["   "],
        ["\t\n "],
        ["valid query", "   "],
    ])
    def test_blank_or_whitespace_follow_up_queries_raise_value_error(
        self, blank_items,
    ):
        result = PromptResult(
            response_type="json",
            object={"status": "follow_up", "follow_up_queries": blank_items},
        )
        with pytest.raises(ValueError, match="must not be blank"):
            parse_reflection_response(result)

    @pytest.mark.parametrize("payload", [
        {
            "status": "sufficient",
            "follow_up_queries": [],
            "reason": "all info present",
        },
        {
            "status": "follow_up",
            "follow_up_queries": ["q1"],
            "confidence": 0.9,
        },
    ])
    def test_unexpected_additional_properties_raise_value_error(self, payload):
        result = PromptResult(response_type="json", object=payload)
        with pytest.raises(ValueError, match="unexpected properties"):
            parse_reflection_response(result)


class TestMultiHopRagReflectionExecution:

    def test_default_and_custom_reflection_prompt_id(self, mock_clients):
        default_rag = MultiHopRag(**mock_clients)
        assert default_rag.reflection_prompt_id == REFLECTION_PROMPT_ID == "multihop-reflect"

        custom_rag = MultiHopRag(
            **mock_clients,
            reflection_prompt_id="  custom-reflect  ",
        )
        assert custom_rag.reflection_prompt_id == "custom-reflect"

    @pytest.mark.parametrize("bad_prompt_id", ["", "   ", None, 123])
    def test_invalid_reflection_prompt_id_raises_value_error(
        self, mock_clients, bad_prompt_id,
    ):
        with pytest.raises(ValueError, match="reflection_prompt_id"):
            MultiHopRag(**mock_clients, reflection_prompt_id=bad_prompt_id)

    @pytest.mark.asyncio
    async def test_reflect_passes_prompt_id_and_variables_and_tracks_usage(
        self, mock_clients,
    ):
        reflect_result = PromptResult(
            response_type="json",
            object={
                "status": "follow_up",
                "follow_up_queries": [
                    "  GDPR article 17  ",
                    "backup deletion rules",
                    "GDPR article 17",
                ],
            },
            in_token=150,
            out_token=25,
            model="reflect-model",
        )
        mock_clients["prompt_client"].prompt.return_value = reflect_result

        rag = MultiHopRag(**mock_clients)
        tracker = MagicMock()

        decision = await rag._reflect(
            query="How do retention and GDPR interact?",
            documents=["Doc 1 text", "Doc 2 text"],
            previous_queries=["initial retention query"],
            track_usage=tracker,
        )

        assert decision == ReflectionDecision(
            status="follow_up",
            follow_up_queries=("GDPR article 17", "backup deletion rules"),
        )
        mock_clients["prompt_client"].prompt.assert_awaited_once_with(
            id="multihop-reflect",
            variables={
                "query": "How do retention and GDPR interact?",
                "documents": ["Doc 1 text", "Doc 2 text"],
                "previous_queries": ["initial retention query"],
            },
        )
        tracker.assert_called_once_with(reflect_result)

    @pytest.mark.asyncio
    async def test_reflect_defaults_previous_queries_to_empty_list(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="text",
            text='{"status": "sufficient", "follow_up_queries": []}',
            in_token=80,
            out_token=12,
            model="reflect-model",
        )
        rag = MultiHopRag(**mock_clients)

        decision = await rag._reflect(
            query="What is the SLA?",
            documents=[],
        )

        assert decision == ReflectionDecision(
            status="sufficient",
            follow_up_queries=(),
        )
        mock_clients["prompt_client"].prompt.assert_awaited_once_with(
            id="multihop-reflect",
            variables={
                "query": "What is the SLA?",
                "documents": [],
                "previous_queries": [],
            },
        )

    @pytest.mark.asyncio
    async def test_reflect_usage_accumulates_consistently_without_double_counting(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.return_value = PromptResult(
            response_type="json",
            object={"status": "sufficient", "follow_up_queries": []},
            in_token=65,
            out_token=15,
            model="reflect-model",
        )
        rag = MultiHopRag(**mock_clients)

        total_in = 0
        total_out = 0
        last_model = None
        calls = 0

        def track_usage(result):
            nonlocal total_in, total_out, last_model, calls
            calls += 1
            if getattr(result, "in_token", None) is not None:
                total_in += result.in_token
            if getattr(result, "out_token", None) is not None:
                total_out += result.out_token
            if getattr(result, "model", None) is not None:
                last_model = result.model

        # Simulate prior concept extraction usage followed by reflection
        track_usage(PromptResult(
            response_type="text", text="c1", in_token=10, out_token=5, model="concept-model",
        ))
        await rag._reflect(
            query="Combined usage test",
            documents=["doc"],
            previous_queries=["q0"],
            track_usage=track_usage,
        )

        assert calls == 2
        assert total_in == 75
        assert total_out == 20
        assert last_model == "reflect-model"

    @pytest.mark.asyncio
    async def test_reflect_propagates_prompt_client_errors_without_tracking_usage(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].prompt.side_effect = RuntimeError(
            "Prompt template 'multihop-reflect' not found"
        )
        rag = MultiHopRag(**mock_clients)
        tracker = MagicMock()

        with pytest.raises(RuntimeError, match="multihop-reflect"):
            await rag._reflect(
                query="Failing prompt call",
                documents=["doc"],
                track_usage=tracker,
            )

        tracker.assert_not_called()

    @pytest.mark.asyncio
    async def test_reflect_propagates_validation_failure_and_tracks_llm_usage_once(
        self, mock_clients,
    ):
        bad_result = PromptResult(
            response_type="text",
            text="not json at all",
            in_token=90,
            out_token=18,
            model="reflect-model",
        )
        mock_clients["prompt_client"].prompt.return_value = bad_result
        rag = MultiHopRag(**mock_clients)
        tracker = MagicMock()

        with pytest.raises(ValueError, match="Malformed reflection JSON"):
            await rag._reflect(
                query="Malformed reflection test",
                documents=["doc"],
                track_usage=tracker,
            )

        tracker.assert_called_once_with(bad_result)

    @pytest.mark.asyncio
    async def test_reflect_validates_input_arguments(self, mock_clients):
        rag = MultiHopRag(**mock_clients)

        with pytest.raises(ValueError, match="query"):
            await rag._reflect(query="   ", documents=["doc"])

        with pytest.raises(ValueError, match="documents"):
            await rag._reflect(query="Valid?", documents="bare-string")

        with pytest.raises(ValueError, match="documents\\[0\\]"):
            await rag._reflect(query="Valid?", documents=[123])

        with pytest.raises(ValueError, match="previous_queries"):
            await rag._reflect(
                query="Valid?",
                documents=["doc"],
                previous_queries="bare-string",
            )

        with pytest.raises(ValueError, match="previous_queries\\[0\\]"):
            await rag._reflect(
                query="Valid?",
                documents=["doc"],
                previous_queries=[None],
            )

        mock_clients["prompt_client"].prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_query_does_not_invoke_reflection_in_milestone_2a(
        self, mock_clients,
    ):
        mock_clients["prompt_client"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="Single-hop answer",
            in_token=20,
            out_token=8,
            model="synth-model",
        )
        rag = MultiHopRag(**mock_clients)

        answer, _ = await rag.query("Single-hop scope check")

        assert answer == "Single-hop answer"
        for call in mock_clients["prompt_client"].prompt.await_args_list:
            prompt_id = call.kwargs.get("id", call.args[0] if call.args else None)
            assert prompt_id != REFLECTION_PROMPT_ID


def _make_orchestration_harness(
    *,
    matches_by_query,
    chunks_by_id,
    reflections,
    max_hops=3,
    total_doc_limit=30,
    retrieval_mode="vector",
    kw_matches_by_query=None,
    concepts_by_query=None,
    reranker_client=None,
    rerank_diversity_mode="none",
    vector_weight=1.0,
    keyword_weight=1.0,
    synthesis_answer="Synthesized multi-hop answer.",
):
    """Build deterministic MultiHopRag test harness with per-query routing."""
    reflection_iter = iter(reflections)
    reflection_calls = []
    extract_calls = []
    fetched_ids = []
    doc_emb_calls = []
    kw_calls = []

    prompt_client = AsyncMock()

    async def _prompt(id, variables=None, timeout=600):
        if id == "extract-concepts":
            q = (variables or {}).get("query", "")
            extract_calls.append(q)
            extracted = (
                "\n".join(concepts_by_query[q])
                if concepts_by_query is not None and q in concepts_by_query
                else q
            )
            return PromptResult(
                response_type="text",
                text=extracted,
                in_token=10,
                out_token=4,
                model="concept-model",
            )
        if id == REFLECTION_PROMPT_ID:
            vars_copy = {
                "query": variables["query"],
                "documents": list(variables["documents"]),
                "previous_queries": list(variables["previous_queries"]),
            }
            reflection_calls.append(vars_copy)
            nxt = next(reflection_iter)
            if isinstance(nxt, BaseException):
                raise nxt
            if isinstance(nxt, PromptResult):
                return nxt
            return PromptResult(
                response_type="json",
                object=nxt,
                in_token=25,
                out_token=8,
                model="reflect-model",
            )
        raise AssertionError(f"Unexpected prompt id: {id}")

    async def _document_prompt(
        query, documents, timeout=600, streaming=False, chunk_callback=None,
    ):
        if streaming and chunk_callback is not None:
            await chunk_callback("Stream ", False)
            await chunk_callback("done.", True)
            return PromptResult(
                response_type="text",
                text="Stream done.",
                in_token=50,
                out_token=12,
                model="synth-model",
            )
        return PromptResult(
            response_type="text",
            text=synthesis_answer,
            in_token=50,
            out_token=12,
            model="synth-model",
        )

    prompt_client.prompt = AsyncMock(side_effect=_prompt)
    prompt_client.document_prompt = AsyncMock(side_effect=_document_prompt)

    query_to_vec = {}
    vec_to_query = {}

    embeddings_client = AsyncMock()

    async def _embed(texts):
        out = []
        for t in texts:
            if t not in query_to_vec:
                idx = float(len(query_to_vec) + 1)
                vec = [idx, 0.0]
                query_to_vec[t] = vec
                vec_to_query[tuple(vec)] = t
            out.append(query_to_vec[t])
        return out

    embeddings_client.embed = AsyncMock(side_effect=_embed)

    doc_embeddings_client = AsyncMock()

    async def _doc_query(vector, limit=20, workspace="default", collection="default"):
        q = vec_to_query[tuple(vector)]
        doc_emb_calls.append({"query": q, "limit": limit})
        val = matches_by_query.get(q, [])
        if isinstance(val, BaseException):
            raise val
        truncated = val[:max(0, limit)]
        return [
            MagicMock(chunk_id=cid, score=0.9 - 0.01 * i)
            for i, cid in enumerate(truncated)
        ]

    doc_embeddings_client.query = AsyncMock(side_effect=_doc_query)

    kw_index_client = None
    if retrieval_mode in ("keyword", "hybrid") or kw_matches_by_query is not None:
        kw_index_client = AsyncMock()

        async def _kw_query(query, limit=20, workspace="default", collection="default"):
            kw_calls.append({"query": query, "limit": limit})
            val = (kw_matches_by_query or {}).get(query, [])
            if isinstance(val, BaseException):
                raise val
            truncated = val[:max(0, limit)]
            return [
                MagicMock(chunk_id=cid, score=10.0 - i)
                for i, cid in enumerate(truncated)
            ]

        kw_index_client.query = AsyncMock(side_effect=_kw_query)

    async def _fetch_chunk(chunk_id):
        fetched_ids.append(chunk_id)
        val = chunks_by_id[chunk_id]
        if isinstance(val, BaseException):
            raise val
        return val

    rag = MultiHopRag(
        prompt_client=prompt_client,
        embeddings_client=embeddings_client,
        doc_embeddings_client=doc_embeddings_client,
        fetch_chunk=_fetch_chunk,
        reranker_client=reranker_client,
        kw_index_client=kw_index_client,
        max_hops=max_hops,
        total_doc_limit=total_doc_limit,
        retrieval_mode=retrieval_mode,
        vector_weight=vector_weight,
        keyword_weight=keyword_weight,
        rerank_diversity_mode=rerank_diversity_mode,
    )

    return rag, {
        "prompt_client": prompt_client,
        "embeddings_client": embeddings_client,
        "doc_embeddings_client": doc_embeddings_client,
        "kw_index_client": kw_index_client,
        "reflection_calls": reflection_calls,
        "extract_calls": extract_calls,
        "fetched_ids": fetched_ids,
        "doc_emb_calls": doc_emb_calls,
        "kw_calls": kw_calls,
    }


class TestAccumulatedContextAndNormalization:

    def test_accumulated_context_first_occurrence_wins_and_preserves_order(self):
        acc = _AccumulatedContext(total_doc_limit=4)
        assert acc.add("c1", "first text") is True
        assert acc.add("c2", "second text") is True
        # Duplicate chunk ID does not overwrite, reorder, or consume budget
        assert acc.add("c1", "overwritten text") is False
        # Identical text with distinct chunk ID remains distinct
        assert acc.add("c3", "first text") is True
        # Blank/whitespace/non-string chunk IDs ignored
        assert acc.add("", "blank") is False
        assert acc.add("   ", "spaces") is False
        assert acc.add(None, "none") is False
        # Valid chunk IDs with surrounding whitespace are NOT normalized/mutated
        assert acc.add(" c4 ", "exact id") is True
        # Budget now exhausted (4/4)
        assert acc.remaining_budget == 0
        assert acc.add("c5", "over budget") is False

        assert acc.chunk_ids == ["c1", "c2", "c3", " c4 "]
        assert acc.docs == ["first text", "second text", "first text", "exact id"]

    def test_normalize_query_collapses_whitespace_and_casefolds(self):
        assert _normalize_query("  What   IS\tGDPR? \n") == "what is gdpr?"
        assert _normalize_query("Straße") == _normalize_query("STRASSE")


class TestMultiHopOrchestrationCore:

    @pytest.mark.asyncio
    async def test_max_hops_1_runs_initial_retrieval_only_and_never_reflects(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1", "c2"]},
            chunks_by_id={"c1": "Doc 1", "c2": "Doc 2"},
            reflections=[AssertionError("reflect must not be called")],
            max_hops=1,
            total_doc_limit=10,
        )

        answer, usage = await rag.query("Q0", doc_limit=5)

        assert answer == "Synthesized multi-hop answer."
        assert h["reflection_calls"] == []
        assert h["extract_calls"] == ["Q0"]
        assert h["prompt_client"].document_prompt.await_count == 1
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "Doc 1", "Doc 2",
        ]
        # 10 (concept) + 50 (synth) = 60; 4 + 12 = 16
        assert usage == {"in_token": 60, "out_token": 16, "model": "synth-model"}

    @pytest.mark.asyncio
    async def test_max_hops_2_one_reflection_one_followup_batch_no_reflection_after_final_hop(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q1": ["c2"],
                "Q2": ["c3"],
            },
            chunks_by_id={"c1": "Doc 1", "c2": "Doc 2", "c3": "Doc 3"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1", "Q2"]},
                AssertionError("must not reflect after reaching max_hops=2"),
            ],
            max_hops=2,
            total_doc_limit=10,
        )

        answer, usage = await rag.query("Q0", doc_limit=5)

        assert answer == "Synthesized multi-hop answer."
        assert len(h["reflection_calls"]) == 1
        assert h["reflection_calls"][0] == {
            "query": "Q0",
            "documents": ["Doc 1"],
            "previous_queries": [],
        }
        assert h["extract_calls"] == ["Q0", "Q1", "Q2"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "Doc 1", "Doc 2", "Doc 3",
        ]
        # 3 concept extractions (3*10=30) + 1 reflection (25) + 1 synth (50) = 105
        # out: 3*4 + 8 + 12 = 32
        assert usage == {"in_token": 105, "out_token": 32, "model": "synth-model"}

    @pytest.mark.asyncio
    async def test_max_hops_3_two_reflections_two_batches_and_ordered_previous_queries(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Root": ["c1"],
                "Hop2A": ["c2"],
                "Hop2B": ["c3"],
                "Hop3A": ["c4"],
            },
            chunks_by_id={
                "c1": "Doc 1", "c2": "Doc 2", "c3": "Doc 3", "c4": "Doc 4",
            },
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Hop2A", "Hop2B"]},
                {"status": "follow_up", "follow_up_queries": ["Hop3A"]},
                AssertionError("must not reflect after Hop 3 when max_hops=3"),
            ],
            max_hops=3,
            total_doc_limit=20,
        )

        await rag.query("Root", doc_limit=5)

        assert len(h["reflection_calls"]) == 2
        assert h["reflection_calls"][0] == {
            "query": "Root",
            "documents": ["Doc 1"],
            "previous_queries": [],
        }
        assert h["reflection_calls"][1] == {
            "query": "Root",
            "documents": ["Doc 1", "Doc 2", "Doc 3"],
            "previous_queries": ["Hop2A", "Hop2B"],
        }
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "Doc 1", "Doc 2", "Doc 3", "Doc 4",
        ]

    @pytest.mark.asyncio
    async def test_reflection_sufficient_stops_immediately_without_followups(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1", "c2"]},
            chunks_by_id={"c1": "Doc 1", "c2": "Doc 2"},
            reflections=[
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
        )

        await rag.query("Q0", doc_limit=5)

        assert len(h["reflection_calls"]) == 1
        assert h["extract_calls"] == ["Q0"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "Doc 1", "Doc 2",
        ]

    @pytest.mark.asyncio
    async def test_initial_empty_retrieval_recovers_via_followup(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Vague Q": [],
                "Specific Q": ["c1", "c2"],
            },
            chunks_by_id={"c1": "Recovered 1", "c2": "Recovered 2"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Specific Q"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
        )

        await rag.query("Vague Q", doc_limit=5)

        assert h["reflection_calls"][0]["documents"] == []
        assert h["reflection_calls"][1]["documents"] == ["Recovered 1", "Recovered 2"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "Recovered 1", "Recovered 2",
        ]


class TestMultiHopStoppingConditions:

    @pytest.mark.asyncio
    async def test_termination_reason_sufficient(self):
        rag, _ = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"]},
            chunks_by_id={"c1": "Doc 1"},
            reflections=[{"status": "sufficient", "follow_up_queries": []}],
            max_hops=3,
        )
        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=5, fetch_limit=0, track_usage=lambda _: None,
        )
        assert res.termination_reason == _TERM_SUFFICIENT
        assert res.hops_executed == 1
        assert res.executed_queries == ()

    @pytest.mark.asyncio
    async def test_termination_reason_max_hops_reached(self):
        rag, _ = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"], "Q1": ["c2"]},
            chunks_by_id={"c1": "Doc 1", "c2": "Doc 2"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
        )
        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=5, fetch_limit=0, track_usage=lambda _: None,
        )
        assert res.termination_reason == _TERM_MAX_HOPS_REACHED
        assert res.hops_executed == 2
        assert res.executed_queries == ("Q1",)

    @pytest.mark.asyncio
    async def test_termination_reason_budget_exhausted_after_hop1(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1", "c2", "c3"]},
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3"},
            reflections=[AssertionError("must not reflect when budget exhausted")],
            max_hops=3,
            total_doc_limit=2,
        )
        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=5, fetch_limit=0, track_usage=lambda _: None,
        )
        assert res.termination_reason == _TERM_BUDGET_EXHAUSTED
        assert res.hops_executed == 1
        assert res.chunk_ids == ["c1", "c2"]
        assert h["reflection_calls"] == []

    @pytest.mark.asyncio
    async def test_termination_reason_budget_exhausted_mid_batch_skips_remaining_queries(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q1": ["c2", "c3"],
                "Q2": ["c4"],
            },
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3", "c4": "D4"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1", "Q2"]},
                AssertionError("must not reflect after budget exhaustion"),
            ],
            max_hops=3,
            total_doc_limit=3,
        )
        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=5, fetch_limit=0, track_usage=lambda _: None,
        )
        assert res.termination_reason == _TERM_BUDGET_EXHAUSTED
        assert res.hops_executed == 2
        assert res.chunk_ids == ["c1", "c2", "c3"]
        assert res.executed_queries == ("Q1",)
        assert "Q2" not in h["extract_calls"]
        # Q1 received remaining_budget=2 plus excluded_count=1 -> backend limit=3
        assert h["doc_emb_calls"][1] == {"query": "Q1", "limit": 3}

    @pytest.mark.asyncio
    async def test_termination_reason_no_new_documents(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q1": ["c1"],
                "Q2": [],
            },
            chunks_by_id={"c1": "D1"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1", "Q2"]},
                AssertionError("must not reflect after batch produces zero new docs"),
            ],
            max_hops=3,
        )
        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=5, fetch_limit=0, track_usage=lambda _: None,
        )
        assert res.termination_reason == _TERM_NO_NEW_DOCUMENTS
        assert res.hops_executed == 2
        assert res.executed_queries == ("Q1", "Q2")
        assert h["extract_calls"] == ["Q0", "Q1", "Q2"]

    @pytest.mark.asyncio
    async def test_termination_reason_no_new_queries(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"What is GDPR?": ["c1"]},
            chunks_by_id={"c1": "D1"},
            reflections=[
                {
                    "status": "follow_up",
                    "follow_up_queries": [
                        "what is gdpr?",
                        "  WHAT   is  GDPR? ",
                    ],
                },
            ],
            max_hops=3,
        )
        res = await rag._orchestrate_retrieval(
            query="What is GDPR?", workspace="default", collection="default",
            doc_limit=5, fetch_limit=0, track_usage=lambda _: None,
        )
        assert res.termination_reason == _TERM_NO_NEW_QUERIES
        assert res.hops_executed == 1
        assert res.executed_queries == ()
        assert h["extract_calls"] == ["What is GDPR?"]


class TestMultiHopDeduplicationBudgetAndPreFetchExclusion:

    @pytest.mark.asyncio
    async def test_previously_accumulated_chunks_excluded_before_librarian_fetch(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2"],
                "Q1": ["c1", "c2", "c3", "c4"],
            },
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3", "c4": "D4"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
            total_doc_limit=10,
        )

        await rag.query("Q0", doc_limit=2)

        # Hop 1 fetches c1, c2; Hop 2 excludes c1, c2 BEFORE fetch and selects c3, c4
        assert h["fetched_ids"] == ["c1", "c2", "c3", "c4"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2", "D3", "D4",
        ]

    @pytest.mark.asyncio
    async def test_duplicates_across_queries_in_same_batch_do_not_consume_budget_or_refetch(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q1": ["c1", "c2"],
                "Q2": ["c1", "c2", "c3"],
            },
            chunks_by_id={"c1": "Same", "c2": "Same", "c3": "Third"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1", "Q2"]},
            ],
            max_hops=2,
            total_doc_limit=3,
        )

        await rag.query("Q0", doc_limit=5)

        assert h["fetched_ids"] == ["c1", "c2", "c3"]
        # c1 and c2 have identical text but distinct IDs, so both remain distinct
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "Same", "Same", "Third",
        ]

    @pytest.mark.asyncio
    async def test_excluded_chunks_do_not_starve_reranker_or_mmr_slots(self):
        rerank_inputs = []
        reranker = AsyncMock()

        async def _rerank(queries, documents, limit=None):
            rerank_inputs.append([d["text"] for d in documents])
            effective_limit = limit if limit is not None else len(documents)
            return [
                MagicMock(document_id=str(i), score=1.0 - 0.1 * i)
                for i in range(min(effective_limit, len(documents)))
            ]

        reranker.rerank = AsyncMock(side_effect=_rerank)

        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2"],
                "Q1": ["c1", "c2", "c3", "c4"],
            },
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3", "c4": "D4"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
            ],
            max_hops=2,
            total_doc_limit=10,
            reranker_client=reranker,
            rerank_diversity_mode="mmr",
        )

        await rag.query("Q0", doc_limit=2, fetch_limit=2)

        assert rerank_inputs == [["D1", "D2"], ["D3", "D4"]]
        assert h["fetched_ids"] == ["c1", "c2", "c3", "c4"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2", "D3", "D4",
        ]

    @pytest.mark.asyncio
    async def test_hybrid_rrf_excludes_seen_chunks_before_limit_and_preserves_ranks(self):
        # On Q1 with doc_limit=2, fetch_limit=2:
        # vector list: [c1 (rank 1, seen), c_after (rank 2)]
        # keyword list: [c_top (rank 1), c2 (rank 2, seen)]
        # Because c1 is excluded BEFORE limit=2 while keeping rank 1,
        # c_top (rank 1) strictly outranks c_after (rank 2) and neither is starved!
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q1": ["c1", "c_after"],
            },
            kw_matches_by_query={
                "Q0": ["c2"],
                "Q1": ["c_top", "c2"],
            },
            chunks_by_id={
                "c1": "D1",
                "c2": "D2",
                "c_top": "Top New",
                "c_after": "After New",
            },
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
            ],
            max_hops=2,
            total_doc_limit=10,
            retrieval_mode="hybrid",
        )

        await rag.query("Q0", doc_limit=2, fetch_limit=2)

        assert h["fetched_ids"] == ["c1", "c2", "c_top", "c_after"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2", "Top New", "After New",
        ]

    @pytest.mark.asyncio
    async def test_keyword_mode_excludes_seen_chunks_before_librarian_fetch_without_starvation(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={},
            kw_matches_by_query={
                "Q0": ["c1", "c2"],
                "Q1": ["c1", "c2", "c3", "c4"],
            },
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3", "c4": "D4"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
            total_doc_limit=10,
            retrieval_mode="keyword",
        )

        await rag.query("Q0", doc_limit=2)

        assert h["kw_calls"] == [
            {"query": "Q0", "limit": 2},
            {"query": "Q1", "limit": 4},
        ]
        assert len(h["reflection_calls"]) == 2
        assert h["fetched_ids"] == ["c1", "c2", "c3", "c4"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2", "D3", "D4",
        ]

    @pytest.mark.asyncio
    async def test_vector_followup_does_not_starve_when_seen_chunks_fill_backend_limit(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2", "c5"],
                "Q1": ["c1", "c2", "c3", "c4", "c5"],
            },
            chunks_by_id={f"c{i}": f"D{i}" for i in range(1, 6)},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
            total_doc_limit=10,
            retrieval_mode="vector",
        )

        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=2, fetch_limit=0, track_usage=lambda _: None,
        )

        assert res.termination_reason == _TERM_SUFFICIENT
        assert res.chunk_ids == ["c1", "c2", "c3", "c4"]
        assert h["fetched_ids"] == ["c1", "c2", "c3", "c4"]
        assert h["doc_emb_calls"] == [
            {"query": "Q0", "limit": 2},
            {"query": "Q1", "limit": 4},
        ]

    @pytest.mark.asyncio
    async def test_vector_multiconcept_followup_does_not_starve_when_seen_chunks_fill_top_slots(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2"],
                "concept-a": ["c1", "c2", "c3", "c5"],
                "concept-b": ["c1", "c2", "c4", "c6"],
            },
            concepts_by_query={
                "Q0": ["Q0"],
                "Q1": ["concept-a", "concept-b"],
            },
            chunks_by_id={f"c{i}": f"D{i}" for i in range(1, 7)},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
            total_doc_limit=10,
            retrieval_mode="vector",
        )

        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=2, fetch_limit=0, track_usage=lambda _: None,
        )

        assert res.termination_reason == _TERM_SUFFICIENT
        assert res.chunk_ids == ["c1", "c2", "c3", "c4"]
        assert h["fetched_ids"] == ["c1", "c2", "c3", "c4"]
        # Base per-concept limit is max(1, 2 // 2) = 1; plus 2 excluded = 3 each
        assert h["doc_emb_calls"] == [
            {"query": "Q0", "limit": 2},
            {"query": "concept-a", "limit": 3},
            {"query": "concept-b", "limit": 3},
        ]

    @pytest.mark.asyncio
    async def test_hybrid_followup_does_not_starve_and_preserves_original_rrf_ranks(self):
        # Hop 1 accumulates c1 and c2.
        # On Q1 with doc_limit=2, fetch_limit=2:
        #   vector ranking:  [c1 (r1, excl), c2 (r2, excl), c_vec3 (r3), c_vec4 (r4)]
        #   keyword ranking: [c1 (r1, excl), c_kw2 (r2),    c2 (r3, excl), c_kw4 (r4)]
        # Without over-fetching, limit=2 truncates vector to [c1, c2] (0 new)
        # and keyword to [c1, c_kw2] (1 new), starving c_vec3!
        # With over-fetching (limit=2+2=4) and rank-preserving RRF:
        #   c_kw2 has rank 2 in keyword -> 1/(60+2) = 0.016129
        #   c_vec3 has rank 3 in vector -> 1/(60+3) = 0.015873
        #   (If ranks were recalculated from 1 after removing c1/c2, c_vec3 would
        #    become rank 1 and tie c_kw2 or outrank it; preserving original ranks
        #    strictly orders c_kw2 ahead of c_vec3.)
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2"],
                "Q1": ["c1", "c2", "c_vec3", "c_vec4", "c_extra"],
            },
            kw_matches_by_query={
                "Q0": ["c1", "c2"],
                "Q1": ["c1", "c_kw2", "c2", "c_kw4", "c_extra"],
            },
            chunks_by_id={
                "c1": "D1",
                "c2": "D2",
                "c_kw2": "KW Rank 2",
                "c_vec3": "Vec Rank 3",
                "c_vec4": "Vec Rank 4",
                "c_kw4": "KW Rank 4",
                "c_extra": "Extra",
            },
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
            total_doc_limit=10,
            retrieval_mode="hybrid",
        )

        res = await rag._orchestrate_retrieval(
            query="Q0", workspace="default", collection="default",
            doc_limit=2, fetch_limit=2, track_usage=lambda _: None,
        )

        assert res.termination_reason == _TERM_SUFFICIENT
        assert res.chunk_ids == ["c1", "c2", "c_kw2", "c_vec3"]
        assert h["fetched_ids"] == ["c1", "c2", "c_kw2", "c_vec3"]
        assert h["doc_emb_calls"] == [
            {"query": "Q0", "limit": 2},
            {"query": "Q1", "limit": 4},
        ]
        assert h["kw_calls"] == [
            {"query": "Q0", "limit": 2},
            {"query": "Q1", "limit": 4},
        ]

    @pytest.mark.asyncio
    async def test_reranker_non_mmr_followup_does_not_starve_candidate_pool(self):
        rerank_inputs = []
        reranker = AsyncMock()

        async def _rerank(queries, documents, limit=None):
            rerank_inputs.append([d["text"] for d in documents])
            effective_limit = limit if limit is not None else len(documents)
            # Prefer later documents to prove the full non-excluded pool was evaluated
            return [
                MagicMock(document_id=str(i), score=0.1 * (i + 1))
                for i in reversed(range(len(documents)))
            ][:effective_limit]

        reranker.rerank = AsyncMock(side_effect=_rerank)

        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2", "c9", "c10"],
                "Q1": ["c9", "c10", "c3", "c4", "c5", "c6", "c7"],
            },
            chunks_by_id={f"c{i}": f"D{i}" for i in range(1, 11)},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
            ],
            max_hops=2,
            total_doc_limit=10,
            reranker_client=reranker,
            rerank_diversity_mode="none",
        )

        await rag.query("Q0", doc_limit=2, fetch_limit=4)

        # Hop 1 fetched 4 candidates [D1, D2, D9, D10], reranker chose top 2 [D10, D9].
        # Hop 2 excludes {c9, c10} which occupy top 2 backend slots; over-fetching
        # limit = 4 + 2 = 6 yields the full 4 fresh candidates [D3, D4, D5, D6]
        # for reranking, and reranker selects top 2 [D6, D5].
        assert rerank_inputs == [
            ["D1", "D2", "D9", "D10"],
            ["D3", "D4", "D5", "D6"],
        ]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D10", "D9", "D6", "D5",
        ]

    @pytest.mark.asyncio
    async def test_remaining_budget_bounds_target_doc_limit_on_each_followup(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1", "c2"],
                "Q1": ["c3"],
                "Q2": ["c4", "c5", "c6"],
            },
            chunks_by_id={f"c{i}": f"D{i}" for i in range(1, 7)},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1", "Q2"]},
            ],
            max_hops=2,
            total_doc_limit=5,
        )

        await rag.query("Q0", doc_limit=4)

        # Hop 1: target=min(4, 5)=4, excluded=0 -> backend limit=4; gets c1, c2 (rem=3)
        # Q1: target=min(4, 3)=3, excluded=2 -> backend limit=5; gets c3 (rem=2)
        # Q2: target=min(4, 2)=2, excluded=3 -> backend limit=5; candidate cap=2 fetches only c4, c5
        assert h["doc_emb_calls"] == [
            {"query": "Q0", "limit": 4},
            {"query": "Q1", "limit": 5},
            {"query": "Q2", "limit": 5},
        ]
        assert h["fetched_ids"] == ["c1", "c2", "c3", "c4", "c5"]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2", "D3", "D4", "D5",
        ]


class TestMultiHopBatchExecutionAndSafetyLimit:

    @pytest.mark.asyncio
    async def test_followup_queries_execute_sequentially_in_order_and_empty_query_does_not_abort_batch(self):
        in_flight = 0
        max_in_flight = 0
        order = []

        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q_empty": [],
                "Q_second": ["c2"],
                "Q_third": ["c3"],
            },
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3"},
            reflections=[
                {
                    "status": "follow_up",
                    "follow_up_queries": ["Q_empty", "Q_second", "Q_third"],
                },
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
        )

        orig_retrieve = rag._retrieve_context

        async def _instrumented_retrieve(*args, **kwargs):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            order.append(kwargs["query"])
            try:
                await asyncio.sleep(0.005)
                return await orig_retrieve(*args, **kwargs)
            finally:
                in_flight -= 1

        rag._retrieve_context = _instrumented_retrieve

        await rag.query("Q0", doc_limit=5)

        assert max_in_flight == 1
        assert order == ["Q0", "Q_empty", "Q_second", "Q_third"]
        assert h["reflection_calls"][1]["previous_queries"] == [
            "Q_empty", "Q_second", "Q_third",
        ]
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2", "D3",
        ]

    @pytest.mark.asyncio
    async def test_repeated_and_variant_queries_filtered_across_hops_and_within_batch(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Retention policy": ["c1"],
                "GDPR deletion": ["c2"],
                "Legal hold exceptions": ["c3"],
            },
            chunks_by_id={"c1": "D1", "c2": "D2", "c3": "D3"},
            reflections=[
                {
                    "status": "follow_up",
                    "follow_up_queries": [
                        "RETENTION   policy",
                        "GDPR deletion",
                        "gdpr   DELETION",
                    ],
                },
                {
                    "status": "follow_up",
                    "follow_up_queries": [
                        "gdpr deletion",
                        "Legal hold exceptions",
                    ],
                },
            ],
            max_hops=3,
        )

        await rag.query("Retention policy", doc_limit=5)

        assert h["extract_calls"] == [
            "Retention policy",
            "GDPR deletion",
            "Legal hold exceptions",
        ]
        assert h["reflection_calls"][1]["previous_queries"] == ["GDPR deletion"]

    @pytest.mark.asyncio
    async def test_followup_batch_at_exact_safety_limit_succeeds(self):
        queries = [f"FollowUp {i}" for i in range(_MAX_FOLLOW_UP_QUERIES_PER_HOP)]
        matches = {"Root": ["c0"]}
        chunks = {"c0": "D0"}
        for i, q in enumerate(queries, start=1):
            matches[q] = [f"c{i}"]
            chunks[f"c{i}"] = f"D{i}"

        rag, h = _make_orchestration_harness(
            matches_by_query=matches,
            chunks_by_id=chunks,
            reflections=[
                {"status": "follow_up", "follow_up_queries": queries},
            ],
            max_hops=2,
            total_doc_limit=20,
        )

        await rag.query("Root", doc_limit=5)

        assert len(h["extract_calls"]) == 1 + _MAX_FOLLOW_UP_QUERIES_PER_HOP
        assert len(h["prompt_client"].document_prompt.call_args.kwargs["documents"]) == (
            1 + _MAX_FOLLOW_UP_QUERIES_PER_HOP
        )

    @pytest.mark.asyncio
    async def test_followup_batch_exceeding_safety_limit_raises_without_truncating_or_synthesizing(self):
        too_many = [f"FollowUp {i}" for i in range(_MAX_FOLLOW_UP_QUERIES_PER_HOP + 1)]
        rag, h = _make_orchestration_harness(
            matches_by_query={"Root": ["c0"]},
            chunks_by_id={"c0": "D0"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": too_many},
            ],
            max_hops=2,
        )

        with pytest.raises(ValueError, match="exceeding the maximum allowed per hop"):
            await rag.query("Root", doc_limit=5)

        assert h["extract_calls"] == ["Root"]
        h["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_followup_batch_cap_counts_executable_queries_after_deduplication(self):
        unique_queries = [f"FollowUp {i}" for i in range(_MAX_FOLLOW_UP_QUERIES_PER_HOP)]
        # 12 raw queries: 1 repeats root query, 1 is case/whitespace duplicate -> 10 executable
        raw_queries = ["  root  ", *unique_queries, "followup   0"]
        matches = {"Root": ["c0"]}
        chunks = {"c0": "D0"}
        for i, q in enumerate(unique_queries, start=1):
            matches[q] = [f"c{i}"]
            chunks[f"c{i}"] = f"D{i}"

        rag, h = _make_orchestration_harness(
            matches_by_query=matches,
            chunks_by_id=chunks,
            reflections=[
                {"status": "follow_up", "follow_up_queries": raw_queries},
            ],
            max_hops=2,
            total_doc_limit=20,
        )

        await rag.query("Root", doc_limit=5)

        assert h["extract_calls"] == ["Root", *unique_queries]


class TestMultiHopStrictErrorHandlingAndProvenanceBoundary:

    @pytest.mark.asyncio
    async def test_reflection_failure_propagates_without_synthesis(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"]},
            chunks_by_id={"c1": "D1"},
            reflections=[RuntimeError("reflection service down")],
            max_hops=2,
        )

        with pytest.raises(RuntimeError, match="reflection service down"):
            await rag.query("Q0", doc_limit=5)

        h["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_malformed_reflection_propagates_without_synthesis(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"]},
            chunks_by_id={"c1": "D1"},
            reflections=[
                PromptResult(
                    response_type="text",
                    text="invalid json",
                    in_token=30,
                    out_token=5,
                    model="reflect-model",
                ),
            ],
            max_hops=2,
        )

        with pytest.raises(ValueError, match="Malformed reflection JSON"):
            await rag.query("Q0", doc_limit=5)

        h["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_second_query_in_batch_failure_aborts_without_synthesis(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Q0": ["c1"],
                "Q1": ["c2"],
                "Q2": RuntimeError("vector store timeout on Q2"),
            },
            chunks_by_id={"c1": "D1", "c2": "D2"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1", "Q2"]},
            ],
            max_hops=2,
        )

        with pytest.raises(RuntimeError, match="vector store timeout on Q2"):
            await rag.query("Q0", doc_limit=5)

        h["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_followup_keyword_librarian_embedding_and_reranker_failures_abort_without_synthesis(self):
        # 1. Keyword failure on follow-up
        rag_kw, h_kw = _make_orchestration_harness(
            matches_by_query={},
            kw_matches_by_query={
                "Q0": ["c1"],
                "Q1": RuntimeError("keyword backend down"),
            },
            chunks_by_id={"c1": "D1"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
            retrieval_mode="keyword",
        )
        with pytest.raises(RuntimeError, match="keyword backend down"):
            await rag_kw.query("Q0", doc_limit=5)
        h_kw["prompt_client"].document_prompt.assert_not_awaited()

        # 2. Librarian fetch failure on follow-up
        rag_lib, h_lib = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"], "Q1": ["c2"]},
            chunks_by_id={"c1": "D1", "c2": RuntimeError("librarian 503")},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
        )
        with pytest.raises(RuntimeError, match="librarian 503"):
            await rag_lib.query("Q0", doc_limit=5)
        h_lib["prompt_client"].document_prompt.assert_not_awaited()

        # 3. Embedding failure on follow-up
        rag_emb, h_emb = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"]},
            chunks_by_id={"c1": "D1"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
        )
        orig_embed = h_emb["embeddings_client"].embed.side_effect

        async def _fail_on_q1(texts):
            if texts == ["Q1"]:
                raise RuntimeError("embeddings unavailable")
            return await orig_embed(texts)

        h_emb["embeddings_client"].embed.side_effect = _fail_on_q1
        with pytest.raises(RuntimeError, match="embeddings unavailable"):
            await rag_emb.query("Q0", doc_limit=5)
        h_emb["prompt_client"].document_prompt.assert_not_awaited()

        # 4. Reranker failure on follow-up
        reranker = AsyncMock()
        reranker.rerank.side_effect = [
            [MagicMock(document_id="0", score=0.9)],
            RuntimeError("reranker timeout"),
        ]
        rag_rr, h_rr = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"], "Q1": ["c2"]},
            chunks_by_id={"c1": "D1", "c2": "D2"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
            reranker_client=reranker,
        )
        with pytest.raises(RuntimeError, match="reranker timeout"):
            await rag_rr.query("Q0", doc_limit=5)
        h_rr["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancellation_during_followup_propagates_without_synthesis(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"], "Q1": ["c2"]},
            chunks_by_id={"c1": "D1", "c2": "D2"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
        )
        orig_doc_query = h["doc_embeddings_client"].query.side_effect

        async def _cancel_on_second(*args, **kwargs):
            if len(h["doc_emb_calls"]) >= 1:
                raise asyncio.CancelledError()
            return await orig_doc_query(*args, **kwargs)

        h["doc_embeddings_client"].query.side_effect = _cancel_on_second

        with pytest.raises(asyncio.CancelledError):
            await rag.query("Q0", doc_limit=5)

        h["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_external_cancellation_during_hybrid_followup_cleans_up_concurrent_tasks(self):
        both_started = asyncio.Event()
        started = 0
        cancelled_tasks = []

        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"]},
            kw_matches_by_query={"Q0": ["c2"]},
            chunks_by_id={"c1": "D1", "c2": "D2"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
            retrieval_mode="hybrid",
        )

        orig_doc_query = h["doc_embeddings_client"].query.side_effect
        orig_kw_query = h["kw_index_client"].query.side_effect

        async def _slow_vec_on_followup(*args, **kwargs):
            nonlocal started
            if len(h["doc_emb_calls"]) >= 1:
                started += 1
                if started == 2:
                    both_started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled_tasks.append("vector")
                    raise
            return await orig_doc_query(*args, **kwargs)

        async def _slow_kw_on_followup(query, *args, **kwargs):
            nonlocal started
            if query == "Q1":
                started += 1
                if started == 2:
                    both_started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled_tasks.append("keyword")
                    raise
            return await orig_kw_query(query, *args, **kwargs)

        h["doc_embeddings_client"].query.side_effect = _slow_vec_on_followup
        h["kw_index_client"].query.side_effect = _slow_kw_on_followup

        task = asyncio.create_task(rag.query("Q0", doc_limit=5))
        await asyncio.wait_for(both_started.wait(), timeout=2.0)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert set(cancelled_tasks) == {"vector", "keyword"}
        h["prompt_client"].document_prompt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_multihop_provenance_does_not_reuse_hop1_uris_on_followups(self):
        rag, _ = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"], "Q1": ["c2"]},
            chunks_by_id={"c1": "D1", "c2": "D2"},
            reflections=[
                {"status": "follow_up", "follow_up_queries": ["Q1"]},
                {"status": "sufficient", "follow_up_queries": []},
            ],
            max_hops=3,
        )

        emitted_ids = []

        async def _explain(triples, uri):
            emitted_ids.append(uri)

        await rag.query("Q0", doc_limit=5, explain_callback=_explain)

        # Exactly 4 events: Question, Grounding (Hop 1), Exploration (Hop 1), Synthesis
        # Follow-up Hop 2 must NOT re-emit colliding Grounding/Exploration URIs.
        assert len(emitted_ids) == 4
        assert len(set(emitted_ids)) == 4

    @pytest.mark.asyncio
    async def test_multihop_streaming_and_save_answer_preserve_behavior(self):
        rag, h = _make_orchestration_harness(
            matches_by_query={"Q0": ["c1"], "Q1": ["c2"]},
            chunks_by_id={"c1": "D1", "c2": "D2"},
            reflections=[{"status": "follow_up", "follow_up_queries": ["Q1"]}],
            max_hops=2,
        )

        streamed = []
        saved = []

        async def _chunk_cb(text, end):
            streamed.append((text, end))

        async def _save_cb(doc_id, text):
            saved.append((doc_id, text))

        answer, usage = await rag.query(
            "Q0",
            doc_limit=5,
            streaming=True,
            chunk_callback=_chunk_cb,
            save_answer_callback=_save_cb,
        )

        assert answer == "Stream done."
        assert streamed == [("Stream ", False), ("done.", True)]
        assert len(saved) == 1
        assert saved[0][1] == "Stream done."
        assert usage["in_token"] == 10 + 25 + 10 + 50
        assert usage["out_token"] == 4 + 8 + 4 + 12
        assert h["prompt_client"].document_prompt.call_args.kwargs["documents"] == [
            "D1", "D2",
        ]

    @pytest.mark.asyncio
    async def test_concurrent_multihop_queries_have_isolated_state(self):
        # Two overlapping multi-hop query() calls on the SAME MultiHopRag instance
        rag, h = _make_orchestration_harness(
            matches_by_query={
                "Alpha": ["a1"],
                "Alpha-follow": ["a2"],
                "Beta": ["b1"],
                "Beta-follow": ["b2"],
            },
            chunks_by_id={"a1": "A1", "a2": "A2", "b1": "B1", "b2": "B2"},
            reflections=[],
            max_hops=2,
        )

        async def _per_query_prompt(id, variables=None, timeout=600):
            if id == "extract-concepts":
                return PromptResult(
                    response_type="text",
                    text=variables["query"],
                    in_token=1, out_token=1, model="m",
                )
            q = variables["query"]
            await asyncio.sleep(0.01 if q == "Alpha" else 0.002)
            return PromptResult(
                response_type="json",
                object={
                    "status": "follow_up",
                    "follow_up_queries": [f"{q}-follow"],
                },
                in_token=1, out_token=1, model="m",
            )

        async def _per_query_synth(query, documents, **kwargs):
            return PromptResult(
                response_type="text",
                text=f"{query}:{'+'.join(documents)}",
                in_token=1, out_token=1, model="m",
            )

        h["prompt_client"].prompt.side_effect = _per_query_prompt
        h["prompt_client"].document_prompt.side_effect = _per_query_synth

        (ans_a, _), (ans_b, _) = await asyncio.gather(
            rag.query("Alpha", doc_limit=5),
            rag.query("Beta", doc_limit=5),
        )
        assert ans_a == "Alpha:A1+A2"
        assert ans_b == "Beta:B1+B2"
