"""
Unit tests for MultiHop RAG Processor microservice wiring (Part 1).
"""

import argparse
import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock, patch, ANY

import trustgraph.retrieval.multihop_rag as multihop_rag_pkg
from trustgraph.retrieval.multihop_rag import rag as multihop_rag_module
from trustgraph.retrieval.multihop_rag.rag import Processor, default_ident, run
from trustgraph.schema import DocumentRagQuery, DocumentRagResponse, Triples
from trustgraph.messaging import TranslatorRegistry
from trustgraph.provenance import GRAPH_RETRIEVAL
from trustgraph.base import (
    ConsumerSpec,
    ProducerSpec,
    EmbeddingsClientSpec,
    DocumentEmbeddingsClientSpec,
    PromptClientSpec,
    PromptResult,
    RerankerClientSpec,
    KeywordIndexClientSpec,
    LibrarianSpec,
)


def _make_flow():
    flow = MagicMock()
    flow.workspace = "test-workspace"
    flow.librarian.fetch_document_text = AsyncMock(return_value="chunk text")
    flow.librarian.save_document = AsyncMock()

    response_producer = AsyncMock()
    explain_producer = AsyncMock()
    prompt_client = AsyncMock()
    embeddings_client = AsyncMock()
    doc_embeddings_client = AsyncMock()
    reranker_client = AsyncMock()
    kw_index_client = AsyncMock()

    mapping = {
        "response": response_producer,
        "explainability": explain_producer,
        "prompt-request": prompt_client,
        "embeddings-request": embeddings_client,
        "document-embeddings-request": doc_embeddings_client,
        "reranker-request": reranker_client,
        "keyword-index-request": kw_index_client,
    }
    flow.side_effect = lambda name: mapping.get(name)
    return flow, mapping


class TestMultiHopRagProcessorInitialization:

    def test_package_exports_processor_and_run(self):
        assert multihop_rag_pkg.Processor is Processor
        assert multihop_rag_pkg.run is run

    def test_default_initialization(self):
        processor = Processor(taskgroup=MagicMock())

        assert processor.id == default_ident == "multihop-rag"
        assert processor.concurrency == 1
        assert processor.doc_limit == 20
        assert processor.fetch_limit == 0
        assert processor.max_hops == 3
        assert processor.doc_limit_per_hop == 5
        assert processor.total_doc_limit == 30
        assert processor.fetch_chunk_timeout == 120
        assert processor.retrieval_mode == "vector"
        assert processor.vector_weight == 1.0
        assert processor.keyword_weight == 1.0
        assert processor.rerank_diversity_mode == "none"
        assert processor.rerank_diversity_lambda == 0.7

    def test_custom_initialization(self):
        processor = Processor(
            taskgroup=MagicMock(),
            id="multihop-custom",
            concurrency=2,
            doc_limit=12,
            fetch_limit=36,
            max_hops=4,
            doc_limit_per_hop=6,
            total_doc_limit=25,
            fetch_chunk_timeout=45,
            retrieval_mode="hybrid",
            vector_weight=1.2,
            keyword_weight=0.8,
            rerank_diversity_mode="mmr",
            rerank_diversity_lambda=0.65,
        )

        assert processor.id == "multihop-custom"
        assert processor.concurrency == 2
        assert processor.doc_limit == 12
        assert processor.fetch_limit == 36
        assert processor.max_hops == 4
        assert processor.doc_limit_per_hop == 6
        assert processor.total_doc_limit == 25
        assert processor.fetch_chunk_timeout == 45
        assert processor.retrieval_mode == "hybrid"
        assert processor.vector_weight == 1.2
        assert processor.keyword_weight == 0.8
        assert processor.rerank_diversity_mode == "mmr"
        assert processor.rerank_diversity_lambda == 0.65

    def test_specifications_registered_in_vector_mode(self):
        processor = Processor(taskgroup=MagicMock(), retrieval_mode="vector")
        specs = processor.specifications

        consumer_specs = [s for s in specs if isinstance(s, ConsumerSpec)]
        producer_specs = [s for s in specs if isinstance(s, ProducerSpec)]
        reranker_specs = [s for s in specs if isinstance(s, RerankerClientSpec)]
        kw_specs = [s for s in specs if isinstance(s, KeywordIndexClientSpec)]

        assert len(consumer_specs) == 1
        assert consumer_specs[0].name == "request"
        assert consumer_specs[0].schema is DocumentRagQuery
        assert consumer_specs[0].handler == processor.on_request

        assert any(isinstance(s, EmbeddingsClientSpec) for s in specs)
        assert any(isinstance(s, DocumentEmbeddingsClientSpec) for s in specs)
        assert any(isinstance(s, PromptClientSpec) for s in specs)
        assert any(isinstance(s, LibrarianSpec) for s in specs)

        assert len(reranker_specs) == 1
        assert reranker_specs[0].optional is True
        assert kw_specs == []

        producer_map = {s.name: s.schema for s in producer_specs}
        assert producer_map == {
            "response": DocumentRagResponse,
            "explainability": Triples,
        }

    @pytest.mark.parametrize("mode", ["keyword", "hybrid"])
    def test_keyword_index_spec_registered_in_sparse_modes(self, mode):
        processor = Processor(taskgroup=MagicMock(), retrieval_mode=mode)
        kw_specs = [
            s for s in processor.specifications
            if isinstance(s, KeywordIndexClientSpec)
        ]

        assert len(kw_specs) == 1
        assert kw_specs[0].request_name == "keyword-index-request"
        assert kw_specs[0].response_name == "keyword-index-response"

    @pytest.mark.asyncio
    async def test_reranker_spec_is_optional_when_flow_omits_topics(self):
        processor = Processor(taskgroup=MagicMock())
        reranker_spec = next(
            s for s in processor.specifications
            if isinstance(s, RerankerClientSpec)
        )

        flow = MagicMock()
        flow.consumer = {}
        definition = {
            "topics": {
                "request": "request:tg:multihop-rag:ws:id",
                "response": "response:tg:multihop-rag:ws:id",
            }
        }

        result = await reranker_spec.register(flow, processor, definition)
        assert result is None
        assert "reranker-request" not in flow.consumer

    @pytest.mark.asyncio
    async def test_keyword_index_spec_is_optional_when_flow_omits_topics(self):
        processor = Processor(taskgroup=MagicMock(), retrieval_mode="hybrid")
        kw_spec = next(
            s for s in processor.specifications
            if isinstance(s, KeywordIndexClientSpec)
        )

        flow = MagicMock()
        flow.consumer = {}
        definition = {
            "topics": {
                "request": "request:tg:multihop-rag:ws:id",
                "response": "response:tg:multihop-rag:ws:id",
            }
        }

        result = await kw_spec.register(flow, processor, definition)
        assert result is None
        assert "keyword-index-request" not in flow.consumer

    def test_run_launches_processor_with_default_ident(self):
        with patch.object(Processor, "launch") as mock_launch:
            run()
            mock_launch.assert_called_once_with(
                default_ident, multihop_rag_module.__doc__,
            )

    def test_add_args_registers_expected_cli_options(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args([
            "--doc-limit", "15",
            "--fetch-limit", "45",
            "--max-hops", "4",
            "--doc-limit-per-hop", "6",
            "--total-doc-limit", "24",
            "--rerank-diversity-mode", "mmr",
            "--rerank-diversity-lambda", "0.5",
            "--fetch-chunk-timeout", "90",
            "--retrieval-mode", "hybrid",
            "--vector-weight", "1.5",
            "--keyword-weight", "0.5",
        ])

        assert args.doc_limit == 15
        assert args.fetch_limit == 45
        assert args.max_hops == 4
        assert args.doc_limit_per_hop == 6
        assert args.total_doc_limit == 24
        assert args.rerank_diversity_mode == "mmr"
        assert args.rerank_diversity_lambda == 0.5
        assert args.fetch_chunk_timeout == 90
        assert args.retrieval_mode == "hybrid"
        assert args.vector_weight == 1.5
        assert args.keyword_weight == 0.5


class TestMultiHopRagProcessorConfigValidation:

    @pytest.mark.parametrize("bad_kwargs,match", [
        ({"concurrency": 0}, "concurrency"),
        ({"doc_limit": 0}, "doc_limit"),
        ({"fetch_limit": -1}, "fetch_limit"),
        ({"fetch_chunk_timeout": 0}, "fetch_chunk_timeout"),
        ({"fetch_chunk_timeout": float("nan")}, "fetch_chunk_timeout"),
        ({"fetch_chunk_timeout": float("inf")}, "fetch_chunk_timeout"),
        ({"max_hops": 0}, "max_hops"),
        ({"doc_limit_per_hop": 0}, "doc_limit_per_hop"),
        ({"total_doc_limit": 0}, "total_doc_limit"),
        ({"retrieval_mode": "invalid"}, "retrieval_mode"),
        ({"vector_weight": -1.0}, "vector_weight"),
        ({"vector_weight": float("nan")}, "vector_weight"),
        ({"keyword_weight": -0.5}, "keyword_weight"),
        ({"keyword_weight": float("inf")}, "keyword_weight"),
        ({"rerank_diversity_mode": "invalid"}, "rerank_diversity_mode"),
        ({"rerank_diversity_lambda": 1.5}, "rerank_diversity_lambda"),
        ({"rerank_diversity_lambda": float("nan")}, "rerank_diversity_lambda"),
    ])
    def test_invalid_config_fails_before_pubsub_init(self, bad_kwargs, match):
        with patch("trustgraph.base.async_processor.get_async_pubsub") as mock_pubsub:
            with pytest.raises(ValueError, match=match):
                Processor(taskgroup=MagicMock(), **bad_kwargs)
            mock_pubsub.assert_not_called()


class TestMultiHopRagProcessorRequestHandling:

    @patch("trustgraph.retrieval.multihop_rag.rag.MultiHopRag")
    @pytest.mark.asyncio
    async def test_non_streaming_request_passes_params_and_sends_response(
        self, mock_rag_class,
    ):
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-multihop",
            doc_limit=15,
            max_hops=4,
            doc_limit_per_hop=6,
            total_doc_limit=24,
        )

        mock_rag = AsyncMock()
        mock_rag_class.return_value = mock_rag
        mock_rag.query.return_value = (
            "Multi-hop answer",
            {"in_token": 50, "out_token": 20, "model": "test-llm"},
        )

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="Compare v2 and v3 auth",
            collection="arch-docs",
            doc_limit=8,
            fetch_limit=24,
            streaming=False,
        )
        msg.properties.return_value = {"id": "req-123"}

        flow, mapping = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        mock_rag_class.assert_called_once_with(
            embeddings_client=mapping["embeddings-request"],
            doc_embeddings_client=mapping["document-embeddings-request"],
            prompt_client=mapping["prompt-request"],
            fetch_chunk=ANY,
            reranker_client=mapping["reranker-request"],
            verbose=True,
            max_hops=4,
            doc_limit_per_hop=6,
            total_doc_limit=24,
            rerank_diversity_mode="none",
            rerank_diversity_lambda=0.7,
            kw_index_client=mapping["keyword-index-request"],
            retrieval_mode="vector",
            vector_weight=1.0,
            keyword_weight=1.0,
        )

        mock_rag.query.assert_awaited_once_with(
            "Compare v2 and v3 auth",
            workspace="test-workspace",
            collection="arch-docs",
            doc_limit=8,
            fetch_limit=24,
            explain_callback=ANY,
            save_answer_callback=ANY,
        )

        response_producer = mapping["response"]
        response_producer.send.assert_awaited_once()
        sent_response = response_producer.send.call_args[0][0]
        sent_props = response_producer.send.call_args.kwargs["properties"]

        assert isinstance(sent_response, DocumentRagResponse)
        assert sent_response.response == "Multi-hop answer"
        assert sent_response.end_of_stream is True
        assert sent_response.end_of_session is True
        assert sent_response.error is None
        assert sent_response.in_token == 50
        assert sent_response.out_token == 20
        assert sent_response.model == "test-llm"
        assert sent_props == {"id": "req-123"}

    @patch("trustgraph.retrieval.multihop_rag.rag.MultiHopRag")
    @pytest.mark.asyncio
    async def test_request_defaults_fall_back_to_processor_config(
        self, mock_rag_class,
    ):
        processor = Processor(
            taskgroup=MagicMock(),
            doc_limit=12,
            fetch_limit=30,
        )

        mock_rag = AsyncMock()
        mock_rag_class.return_value = mock_rag
        mock_rag.query.return_value = (
            "Defaulted answer",
            {"in_token": None, "out_token": None, "model": None},
        )

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="Question using defaults",
            collection="",
            doc_limit=0,
            fetch_limit=0,
            streaming=False,
        )
        msg.properties.return_value = {"id": "req-defaults"}

        flow, _ = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        mock_rag.query.assert_awaited_once_with(
            "Question using defaults",
            workspace="test-workspace",
            collection="default",
            doc_limit=12,
            fetch_limit=30,
            explain_callback=ANY,
            save_answer_callback=ANY,
        )

    @patch("trustgraph.retrieval.multihop_rag.rag.MultiHopRag")
    @pytest.mark.asyncio
    async def test_streaming_request_emits_chunks_and_end_message(
        self, mock_rag_class,
    ):
        processor = Processor(taskgroup=MagicMock())

        async def fake_query(
            query, workspace, collection, doc_limit, fetch_limit,
            streaming=False, chunk_callback=None, explain_callback=None,
            save_answer_callback=None,
        ):
            assert streaming is True
            await chunk_callback("Part 1 ", False)
            await chunk_callback("Part 2", True)
            return "Part 1 Part 2", {"in_token": 10, "out_token": 5, "model": "m1"}

        mock_rag = AsyncMock()
        mock_rag.query.side_effect = fake_query
        mock_rag_class.return_value = mock_rag

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="Streaming question",
            collection="default",
            doc_limit=5,
            streaming=True,
        )
        msg.properties.return_value = {"id": "req-stream"}

        flow, mapping = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        response_producer = mapping["response"]
        assert response_producer.send.await_count == 3

        calls = response_producer.send.call_args_list
        chunk1, chunk2, end_msg = [c[0][0] for c in calls]

        assert chunk1.message_type == "chunk"
        assert chunk1.response == "Part 1 "
        assert chunk1.end_of_stream is False
        assert chunk1.error is None

        assert chunk2.message_type == "chunk"
        assert chunk2.response == "Part 2"
        assert chunk2.end_of_stream is True
        assert chunk2.error is None

        assert end_msg.message_type == "end"
        assert end_msg.response is None
        assert end_msg.end_of_session is True
        assert end_msg.in_token == 10
        assert end_msg.out_token == 5
        assert end_msg.model == "m1"

        for call in calls:
            assert call.kwargs["properties"] == {"id": "req-stream"}

    @patch("trustgraph.retrieval.multihop_rag.rag.MultiHopRag")
    @pytest.mark.asyncio
    async def test_fetch_chunk_uses_configured_timeout(self, mock_rag_class):
        processor = Processor(
            taskgroup=MagicMock(),
            fetch_chunk_timeout=45,
        )

        mock_rag = AsyncMock()
        mock_rag_class.return_value = mock_rag
        mock_rag.query.return_value = (
            "ok", {"in_token": None, "out_token": None, "model": None},
        )

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(query="Timeout test")
        msg.properties.return_value = {"id": "req-timeout"}

        flow, _ = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        fetch_chunk = mock_rag_class.call_args.kwargs["fetch_chunk"]
        await fetch_chunk("chunk-42")

        flow.librarian.fetch_document_text.assert_awaited_once_with(
            document_id="chunk-42", timeout=45,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload,expected_msg", [
        (None, "Empty request payload"),
        (DocumentRagQuery(query=""), "query must be a non-empty string"),
        (DocumentRagQuery(query="   "), "query must be a non-empty string"),
        (DocumentRagQuery(query="q", doc_limit=-1), "doc_limit must be an integer >= 0"),
        (DocumentRagQuery(query="q", fetch_limit=-5), "fetch_limit must be an integer >= 0"),
    ])
    async def test_invalid_request_sends_error_response(
        self, payload, expected_msg,
    ):
        processor = Processor(taskgroup=MagicMock())

        msg = MagicMock()
        msg.value.return_value = payload
        msg.properties.return_value = {"id": "req-bad"}

        flow, mapping = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        response_producer = mapping["response"]
        response_producer.send.assert_awaited_once()
        sent = response_producer.send.call_args[0][0]
        assert isinstance(sent, DocumentRagResponse)
        assert sent.response is None
        assert sent.error is not None
        assert sent.error.type == "multihop-rag-error"
        assert expected_msg in sent.error.message
        assert sent.end_of_stream is True
        assert sent.end_of_session is True
        assert response_producer.send.call_args.kwargs["properties"] == {
            "id": "req-bad",
        }

    @pytest.mark.asyncio
    async def test_missing_request_id_property_sends_error_response(self):
        processor = Processor(taskgroup=MagicMock())

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(query="Hello")
        msg.properties.return_value = {}

        flow, mapping = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        response_producer = mapping["response"]
        response_producer.send.assert_awaited_once()
        sent = response_producer.send.call_args[0][0]
        assert sent.error is not None
        assert sent.error.type == "multihop-rag-error"
        assert "id" in sent.error.message
        assert sent.end_of_stream is True
        assert sent.end_of_session is True
        assert response_producer.send.call_args.kwargs["properties"] == {}

    @patch("trustgraph.retrieval.multihop_rag.rag.MultiHopRag")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("streaming", [False, True])
    async def test_downstream_exception_propagates_as_error_response(
        self, mock_rag_class, streaming,
    ):
        processor = Processor(taskgroup=MagicMock())

        mock_rag = AsyncMock()
        mock_rag.query.side_effect = RuntimeError("Prompt service timed out")
        mock_rag_class.return_value = mock_rag

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="Failure test",
            streaming=streaming,
        )
        msg.properties.return_value = {"id": "req-err"}

        flow, mapping = _make_flow()

        await processor.on_request(msg, MagicMock(), flow)

        response_producer = mapping["response"]
        response_producer.send.assert_awaited_once()
        sent = response_producer.send.call_args[0][0]
        assert sent.response is None
        assert sent.error is not None
        assert sent.error.type == "multihop-rag-error"
        assert sent.error.message == "Prompt service timed out"
        assert sent.end_of_stream is True
        assert sent.end_of_session is True
        assert response_producer.send.call_args.kwargs["properties"] == {
            "id": "req-err",
        }

    @pytest.mark.asyncio
    async def test_missing_keyword_index_client_in_hybrid_mode_sends_error(self):
        processor = Processor(taskgroup=MagicMock(), retrieval_mode="hybrid")

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(query="Hybrid query")
        msg.properties.return_value = {"id": "req-no-kw"}

        flow, mapping = _make_flow()
        mapping["keyword-index-request"] = None

        await processor.on_request(msg, MagicMock(), flow)

        response_producer = mapping["response"]
        response_producer.send.assert_awaited_once()
        sent = response_producer.send.call_args[0][0]
        assert sent.error is not None
        assert sent.error.type == "multihop-rag-error"
        assert "keyword index client" in sent.error.message
        assert sent.end_of_stream is True
        assert sent.end_of_session is True
        assert response_producer.send.call_args.kwargs["properties"] == {
            "id": "req-no-kw",
        }

    @pytest.mark.asyncio
    async def test_whitespace_collection_defaults_and_non_string_errors(self):
        processor = Processor(taskgroup=MagicMock())

        # Whitespace-only collection should normalize to "default"
        flow_ok, mapping_ok = _make_flow()
        mapping_ok["prompt-request"].document_prompt.return_value = PromptResult(
            response_type="text",
            text="ok",
            in_token=5,
            out_token=2,
            model="m",
        )
        msg_ok = MagicMock()
        msg_ok.value.return_value = DocumentRagQuery(
            query="Valid question",
            collection="   ",
        )
        msg_ok.properties.return_value = {"id": "req-ws-coll"}

        await processor.on_request(msg_ok, MagicMock(), flow_ok)

        sent_ok = mapping_ok["response"].send.call_args[0][0]
        assert sent_ok.error is None
        assert sent_ok.response == "ok"

        # Non-string collection should produce a deterministic error response
        flow_bad, mapping_bad = _make_flow()
        msg_bad = MagicMock()
        msg_bad.value.return_value = DocumentRagQuery(
            query="Valid question",
            collection=123,  # type: ignore[arg-type]
        )
        msg_bad.properties.return_value = {"id": "req-bad-coll"}

        await processor.on_request(msg_bad, MagicMock(), flow_bad)

        sent_bad = mapping_bad["response"].send.call_args[0][0]
        assert sent_bad.error is not None
        assert sent_bad.error.type == "multihop-rag-error"
        assert "collection" in sent_bad.error.message

    @pytest.mark.asyncio
    async def test_empty_exception_message_uses_type_name_for_wire_contract(self):
        processor = Processor(taskgroup=MagicMock())

        flow, mapping = _make_flow()
        mapping["prompt-request"].document_prompt.side_effect = TimeoutError()

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(query="Timeout with empty msg")
        msg.properties.return_value = {"id": "req-empty-err"}

        await processor.on_request(msg, MagicMock(), flow)

        sent = mapping["response"].send.call_args[0][0]
        assert sent.error is not None
        assert sent.error.type == "multihop-rag-error"
        assert sent.error.message == "TimeoutError"

        # Verify the upstream gateway translator preserves the error and marks final
        translator = TranslatorRegistry.get_response_translator("document-rag")
        encoded, is_final = translator.encode_with_completion(sent)
        assert is_final is True
        assert encoded["error"] == {
            "type": "multihop-rag-error",
            "message": "TimeoutError",
        }

    @pytest.mark.asyncio
    async def test_mid_stream_failure_sends_terminating_error_frame(self):
        processor = Processor(taskgroup=MagicMock())
        flow, mapping = _make_flow()

        async def failing_stream(
            query, documents, streaming=False, chunk_callback=None,
        ):
            await chunk_callback("Partial chunk ", False)
            raise RuntimeError("Upstream stream dropped")

        mapping["prompt-request"].document_prompt.side_effect = failing_stream

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="Mid-stream failure test",
            streaming=True,
        )
        msg.properties.return_value = {"id": "req-mid-stream"}

        await processor.on_request(msg, MagicMock(), flow)

        calls = mapping["response"].send.call_args_list
        assert len(calls) == 2

        chunk_msg, err_msg = calls[0][0][0], calls[1][0][0]
        assert chunk_msg.message_type == "chunk"
        assert chunk_msg.response == "Partial chunk "
        assert chunk_msg.end_of_stream is False
        assert calls[0].kwargs["properties"] == {"id": "req-mid-stream"}

        assert err_msg.response is None
        assert err_msg.error is not None
        assert err_msg.error.type == "multihop-rag-error"
        assert err_msg.error.message == "Upstream stream dropped"
        assert err_msg.end_of_stream is True
        assert err_msg.end_of_session is True
        assert calls[1].kwargs["properties"] == {"id": "req-mid-stream"}

    @pytest.mark.asyncio
    async def test_error_response_send_failure_does_not_raise_secondary_exception(
        self,
    ):
        processor = Processor(taskgroup=MagicMock())
        flow, mapping = _make_flow()
        mapping["prompt-request"].document_prompt.side_effect = RuntimeError(
            "Primary failure"
        )
        mapping["response"].send.side_effect = ConnectionError("Broker gone")

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(query="Secondary failure")
        msg.properties.return_value = {"id": "req-sec-err"}

        # Must not propagate secondary exception out of on_request
        await processor.on_request(msg, MagicMock(), flow)

        mapping["response"].send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_missing_response_producer_in_error_path_does_not_raise(self):
        processor = Processor(taskgroup=MagicMock())
        flow, mapping = _make_flow()
        mapping["response"] = None
        mapping["prompt-request"].document_prompt.side_effect = RuntimeError(
            "Primary failure"
        )

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(query="No response producer")
        msg.properties.return_value = {"id": "req-no-prod"}

        await processor.on_request(msg, MagicMock(), flow)

    @pytest.mark.asyncio
    async def test_concurrent_requests_remain_isolated(self):
        processor = Processor(taskgroup=MagicMock(), concurrency=2)
        flow, mapping = _make_flow()

        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def fake_document_prompt(
            query, documents, streaming=False, chunk_callback=None,
        ):
            if query == "Question A":
                first_entered.set()
                await release_first.wait()
                await chunk_callback("Stream A", True)
                return PromptResult(
                    response_type="text",
                    text="Stream A",
                    in_token=10,
                    out_token=4,
                    model="model-a",
                )
            await first_entered.wait()
            release_first.set()
            return PromptResult(
                response_type="text",
                text="Answer B",
                in_token=20,
                out_token=8,
                model="model-b",
            )

        mapping["prompt-request"].document_prompt.side_effect = (
            fake_document_prompt
        )

        msg_a = MagicMock()
        msg_a.value.return_value = DocumentRagQuery(
            query="Question A", collection="coll-a", streaming=True,
        )
        msg_a.properties.return_value = {"id": "req-a"}

        msg_b = MagicMock()
        msg_b.value.return_value = DocumentRagQuery(
            query="Question B", collection="coll-b", streaming=False,
        )
        msg_b.properties.return_value = {"id": "req-b"}

        await asyncio.gather(
            processor.on_request(msg_a, MagicMock(), flow),
            processor.on_request(msg_b, MagicMock(), flow),
        )

        by_id: dict[str, list[DocumentRagResponse]] = {"req-a": [], "req-b": []}
        for call in mapping["response"].send.call_args_list:
            req_id = call.kwargs["properties"]["id"]
            by_id[req_id].append(call[0][0])

        assert len(by_id["req-a"]) == 2
        assert by_id["req-a"][0].message_type == "chunk"
        assert by_id["req-a"][0].response == "Stream A"
        assert by_id["req-a"][1].message_type == "end"
        assert by_id["req-a"][1].end_of_session is True
        assert by_id["req-a"][1].model == "model-a"

        assert len(by_id["req-b"]) == 1
        assert by_id["req-b"][0].response == "Answer B"
        assert by_id["req-b"][0].end_of_stream is True
        assert by_id["req-b"][0].end_of_session is True
        assert by_id["req-b"][0].model == "model-b"

    @patch("trustgraph.retrieval.multihop_rag.rag.MultiHopRag")
    @pytest.mark.asyncio
    async def test_explainability_and_save_answer_callbacks_wire_correctly(
        self, mock_rag_class,
    ):
        processor = Processor(taskgroup=MagicMock())
        flow, mapping = _make_flow()

        sample_triples = [MagicMock()]

        async def invoke_callbacks(
            query, workspace, collection, doc_limit, fetch_limit,
            explain_callback=None, save_answer_callback=None,
        ):
            await explain_callback(sample_triples, "urn:explain:1")
            await save_answer_callback("urn:answer:1", "Final answer text")
            return "Final answer text", {"in_token": 1, "out_token": 1, "model": "m"}

        mock_rag = AsyncMock()
        mock_rag.query.side_effect = invoke_callbacks
        mock_rag_class.return_value = mock_rag

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="Explainable question",
            collection="docs-coll",
            streaming=False,
        )
        msg.properties.return_value = {"id": "req-explain"}

        await processor.on_request(msg, MagicMock(), flow)

        # Verify explainability producer received Triples with Metadata
        mapping["explainability"].send.assert_awaited_once()
        sent_triples = mapping["explainability"].send.call_args[0][0]
        assert isinstance(sent_triples, Triples)
        assert sent_triples.metadata.id == "urn:explain:1"
        assert sent_triples.metadata.collection == "docs-coll"
        assert sent_triples.triples == sample_triples

        # Verify response producer got explain frame followed by final response
        resp_calls = mapping["response"].send.call_args_list
        assert len(resp_calls) == 2
        explain_resp = resp_calls[0][0][0]
        assert explain_resp.message_type == "explain"
        assert explain_resp.explain_id == "urn:explain:1"
        assert explain_resp.explain_graph == GRAPH_RETRIEVAL
        assert explain_resp.explain_triples == sample_triples
        assert resp_calls[0].kwargs["properties"] == {"id": "req-explain"}

        # Verify librarian saved answer
        flow.librarian.save_document.assert_awaited_once_with(
            doc_id="urn:answer:1",
            content="Final answer text",
            title="MultiHopRAG Answer: Explainable question...",
            document_type="answer",
        )
