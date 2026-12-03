"""
In-process component round-trip integration test for MultiHop RAG (Part 1).

SCOPE NOTICE:
This test exercises the real TrustGraph MultiHop RAG component chain IN-PROCESS:
    CLI (tg-invoke-multihop-rag)
      -> Python SDK (Api / FlowInstance / SocketFlowInstance / ExplainabilityClient)
      -> Gateway dispatcher (MultiHopRagRequestor)
      -> Messaging translators (MultiHopRagRequestTranslator / MultiHopRagResponseTranslator)
      -> Service processor (trustgraph.retrieval.multihop_rag.rag.Processor)
      -> Retrieval engine (trustgraph.retrieval.multihop_rag.multihop_rag.MultiHopRag)

It uses an in-memory pub/sub bridge and fake external downstream services
(embeddings, doc-embeddings, librarian, prompt, explainability triple store).
It does NOT exercise a live Pulsar/RabbitMQ broker, live aiohttp HTTP/WebSocket
server, or Cassandra/Qdrant storage backend.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from trustgraph.api import Api, MultiHopRagError, TrustGraphException
from trustgraph.cli import invoke_multihop_rag
from trustgraph.gateway.dispatch.multihop_rag import MultiHopRagRequestor
from trustgraph.gateway.dispatch.requestor import _init_gateway_metrics
from trustgraph.messaging.translators.triples import TriplesQueryResponseTranslator
from trustgraph.retrieval.multihop_rag.rag import Processor
from trustgraph.base import PromptResult
from trustgraph.schema import (
    ChunkMatch,
    TriplesQueryResponse,
)


class _InMemoryExplainStore:
    """Stores emitted provenance Triples and answers triples queries by subject/graph."""

    def __init__(self):
        self.triples = []

    async def send(self, triples_msg):
        self.triples.extend(triples_msg.triples)

    def query_wire(self, request_dict):
        subj_filter = (request_dict.get("s") or {}).get("i")
        graph_filter = request_dict.get("g")
        matched = []
        for t in self.triples:
            if subj_filter and getattr(t.s, "iri", None) != subj_filter:
                continue
            if graph_filter and t.g != graph_filter:
                continue
            matched.append(t)

        translator = TriplesQueryResponseTranslator()
        encoded, _ = translator.encode_with_completion(
            TriplesQueryResponse(triples=matched)
        )
        return encoded


class _InMemoryFlowContext:
    """In-memory Flow context connecting Processor.on_request to fake downstream services."""

    def __init__(
        self,
        *,
        chunks_by_id,
        doc_matches,
        prompt_answer="Synthesized single-hop answer.",
        prompt_answer_fn=None,
        prompt_stream_chunks=None,
        vector_error=None,
        explain_store=None,
        enable_reranker=False,
        response_router=None,
    ):
        self.workspace = "default"
        self.response_queue = asyncio.Queue()
        self.explain_store = explain_store or _InMemoryExplainStore()
        self.saved_answers = {}

        embeddings_client = AsyncMock()
        embeddings_client.embed = AsyncMock(return_value=[[0.1, 0.2, 0.3]])

        doc_embeddings_client = AsyncMock()
        if vector_error is not None:
            doc_embeddings_client.query = AsyncMock(side_effect=vector_error)
        else:
            doc_embeddings_client.query = AsyncMock(return_value=doc_matches)

        librarian_client = AsyncMock()

        async def _fetch_document_text(document_id, timeout=120):
            return chunks_by_id[document_id]

        async def _save_document(doc_id, content, title, document_type):
            self.saved_answers[doc_id] = content

        librarian_client.fetch_document_text = AsyncMock(side_effect=_fetch_document_text)
        librarian_client.save_document = AsyncMock(side_effect=_save_document)
        self.librarian = librarian_client

        prompt_client = AsyncMock()

        async def _prompt(prompt_id, variables=None, timeout=600):
            assert prompt_id == "extract-concepts"
            return PromptResult(
                response_type="text",
                text="TrustGraph\nMultiHop",
                in_token=10,
                out_token=4,
                model="roundtrip-model",
            )

        async def _document_prompt(
            query, documents, timeout=600, streaming=False, chunk_callback=None,
        ):
            if streaming and chunk_callback is not None:
                parts = prompt_stream_chunks or ["Synthesized ", "streamed ", "answer."]
                for idx, part in enumerate(parts):
                    await chunk_callback(part, idx == len(parts) - 1)
                return PromptResult(
                    response_type="text",
                    text="".join(parts),
                    in_token=54,
                    out_token=14,
                    model="roundtrip-model",
                )
            text = (
                await prompt_answer_fn(query)
                if prompt_answer_fn is not None
                else prompt_answer
            )
            return PromptResult(
                response_type="text",
                text=text,
                in_token=40,
                out_token=8,
                model="roundtrip-model",
            )

        prompt_client.prompt = AsyncMock(side_effect=_prompt)
        prompt_client.document_prompt = AsyncMock(side_effect=_document_prompt)

        reranker_client = None
        if enable_reranker:
            from trustgraph.schema import RerankerResult
            reranker_client = AsyncMock()

            async def _rerank(queries, documents, top_n=None, **kwargs):
                limit = top_n or len(documents)
                return [
                    RerankerResult(document_id=str(i), score=1.0 - 0.1 * i)
                    for i in range(min(limit, len(documents)))
                ]

            reranker_client.rerank = AsyncMock(side_effect=_rerank)

        response_producer = AsyncMock()

        async def _send_response(resp, properties=None):
            if response_router is not None:
                await response_router(resp, properties)
            else:
                await self.response_queue.put(resp)

        response_producer.send = AsyncMock(side_effect=_send_response)

        self._services = {
            "embeddings-request": embeddings_client,
            "document-embeddings-request": doc_embeddings_client,
            "prompt-request": prompt_client,
            "reranker-request": reranker_client,
            "response": response_producer,
            "explainability": self.explain_store,
        }

    def __call__(self, name):
        return self._services.get(name)


class _InMemoryRequestResponseClient:
    """Bridges Gateway MultiHopRagRequestor directly to Processor.on_request.

    Routes responses strictly by the ``properties["id"]`` correlation header so
    multiple concurrent requests can share one processor and requestor cleanly.
    """

    def __init__(self, processor, flow_factory):
        self._processor = processor
        self._flow_factory = flow_factory
        self._seq = 0
        self._queues: dict[str, asyncio.Queue] = {}

    async def _route_response(self, resp, properties):
        req_id = (properties or {}).get("id")
        if not req_id or req_id not in self._queues:
            raise AssertionError(
                f"Response published with missing or unknown correlation id: {properties!r}"
            )
        await self._queues[req_id].put(resp)

    async def request_stream(self, req, timeout=600):
        self._seq += 1
        req_id = f"req-roundtrip-{self._seq}"
        queue: asyncio.Queue = asyncio.Queue()
        self._queues[req_id] = queue

        flow_ctx = self._flow_factory(self._route_response)
        msg = MagicMock()
        msg.value.return_value = req
        msg.properties.return_value = {"id": req_id}

        task = asyncio.create_task(
            self._processor.on_request(msg, consumer=MagicMock(), flow=flow_ctx)
        )

        try:
            while True:
                resp = await queue.get()
                yield resp
                if resp.error or resp.end_of_session:
                    break
        finally:
            await task
            self._queues.pop(req_id, None)


def _build_in_process_stack(
    *,
    prompt_answer="Synthesized single-hop answer.",
    prompt_answer_fn=None,
    prompt_stream_chunks=None,
    vector_error=None,
    enable_reranker=False,
):
    _init_gateway_metrics()

    explain_store = _InMemoryExplainStore()
    chunks_by_id = {
        "chunk-1": "TrustGraph supports modular RAG microservices.",
        "chunk-2": "MultiHop RAG Part 1 executes single-hop retrieval.",
    }
    doc_matches = [
        ChunkMatch(chunk_id="chunk-1", score=0.95),
        ChunkMatch(chunk_id="chunk-2", score=0.88),
    ]

    with patch.object(Processor, "register_specification"), \
         patch("trustgraph.retrieval.multihop_rag.rag.FlowProcessor.__init__", return_value=None):
        processor = Processor(
            id="multihop-rag-roundtrip",
            doc_limit=10,
            fetch_limit=0,
            max_hops=1,
            total_doc_limit=20,
            retrieval_mode="vector",
        )

    requestor = MultiHopRagRequestor(
        backend=MagicMock(),
        request_queue="non-persistent://tg/request/multihop-rag:default",
        response_queue="non-persistent://tg/response/multihop-rag:default",
        timeout=60,
        consumer="api-gateway",
        subscriber="api-gateway",
    )

    def _flow_factory(response_router):
        return _InMemoryFlowContext(
            chunks_by_id=chunks_by_id,
            doc_matches=doc_matches,
            prompt_answer=prompt_answer,
            prompt_answer_fn=prompt_answer_fn,
            prompt_stream_chunks=prompt_stream_chunks,
            vector_error=vector_error,
            explain_store=explain_store,
            enable_reranker=enable_reranker,
            response_router=response_router,
        )

    requestor.client = _InMemoryRequestResponseClient(processor, _flow_factory)
    return requestor, explain_store


class _FakeAsyncWebSocket:
    """In-process async WebSocket connection matching websockets.connect()."""

    def __init__(self, requestor, explain_store):
        self._requestor = requestor
        self._explain_store = explain_store
        self._queue = asyncio.Queue()
        self._closed = False

    async def send(self, raw_message):
        payload = json.loads(raw_message)
        if payload.get("type") == "auth":
            await self._queue.put(json.dumps({"type": "auth-ok"}))
            return

        req_id = payload["id"]
        service = payload["service"]
        request_body = payload["request"]

        if service == "multihop-rag":
            async def _responder(result, fin):
                await self._queue.put(json.dumps({
                    "id": req_id,
                    "response": result,
                    "complete": fin,
                }))

            asyncio.create_task(
                self._requestor.process(request_body, responder=_responder)
            )

        elif service == "triples":
            resp_body = self._explain_store.query_wire(request_body)
            await self._queue.put(json.dumps({
                "id": req_id,
                "response": resp_body,
                "complete": True,
            }))
        else:
            raise AssertionError(f"Unexpected WebSocket service in test: {service}")

    async def recv(self):
        item = await self._queue.get()
        if item is None:
            raise RuntimeError("WebSocket closed")
        return item

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self):
        if not self._closed:
            self._closed = True
            await self._queue.put(None)


class _FakeConnectCM:
    def __init__(self, ws):
        self._ws = ws

    async def __aenter__(self):
        return self._ws

    async def __aexit__(self, exc_type, exc, tb):
        await self._ws.close()
        return False


def _fake_ws_connect_factory(requestor, explain_store):
    def _connect(*args, **kwargs):
        return _FakeConnectCM(_FakeAsyncWebSocket(requestor, explain_store))

    return _connect


class TestMultiHopRagInProcessRoundTrip:

    def test_cli_non_streaming_rest_roundtrip(self, capsys):
        requestor, _ = _build_in_process_stack(
            prompt_answer="Single-hop REST round-trip succeeded."
        )

        def _fake_rest_post(url, json=None, headers=None, timeout=None):
            assert url.endswith("/api/v1/flow/default/service/multihop-rag")

            async def _run():
                # Matches _RoutedVariableEndpoint.handle: pass a no-op responder
                # and return the final dict returned by requestor.process().
                async def _noop_responder(result, fin):
                    pass

                return await requestor.process(json, responder=_noop_responder)

            final_result = asyncio.run(_run())
            assert final_result["response"] == "Single-hop REST round-trip succeeded."

            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = final_result
            return resp

        with patch("trustgraph.api.api.requests.post", side_effect=_fake_rest_post):
            invoke_multihop_rag.main([
                "--query", "What does Part 1 do?",
                "--doc-limit", "2",
                "--no-streaming",
                "--show-usage",
            ])

        captured = capsys.readouterr()
        assert captured.out == "Single-hop REST round-trip succeeded.\n"
        assert "Input tokens: 50" in captured.err
        assert "Output tokens: 12" in captured.err
        assert "Model: roundtrip-model" in captured.err

    def test_cli_streaming_websocket_roundtrip(self, capsys):
        requestor, explain_store = _build_in_process_stack(
            prompt_stream_chunks=["Part 1 ", "streams ", "cleanly."]
        )

        with patch(
            "trustgraph.api.socket_client.websockets.connect",
            side_effect=_fake_ws_connect_factory(requestor, explain_store),
        ):
            invoke_multihop_rag.main([
                "-q", "Stream the answer",
                "--show-usage",
            ])

        captured = capsys.readouterr()
        assert captured.out == "Part 1 streams cleanly.\n"
        assert "Input tokens: 64" in captured.err
        assert "Output tokens: 18" in captured.err
        assert "Model: roundtrip-model" in captured.err

    def test_cli_explainable_websocket_roundtrip_fetches_provenance_graph(self, capsys):
        requestor, explain_store = _build_in_process_stack(
            prompt_stream_chunks=["Grounded ", "answer."],
            enable_reranker=True,
        )

        with patch(
            "trustgraph.api.socket_client.websockets.connect",
            side_effect=_fake_ws_connect_factory(requestor, explain_store),
        ):
            invoke_multihop_rag.main([
                "--question", "Explain single-hop provenance",
                "--explainable",
            ])

        captured = capsys.readouterr()
        assert captured.out == "Grounded answer.\n"
        assert "[question]" in captured.err
        assert "Query: Explain single-hop provenance" in captured.err
        assert "[grounding]" in captured.err
        assert "[exploration]" in captured.err
        assert "Chunks retrieved: 2" in captured.err
        assert "[focus]" in captured.err
        assert "[synthesis]" in captured.err
        assert len(explain_store.triples) > 0

    def test_strict_error_propagation_roundtrip_over_rest_ws_and_cli(self, capsys):
        requestor, explain_store = _build_in_process_stack(
            vector_error=RuntimeError("qdrant connection refused")
        )

        def _fake_rest_post(url, json=None, headers=None, timeout=None):
            async def _run():
                # Matches _RoutedVariableEndpoint.handle: pass a no-op responder
                # and capture the return value of requestor.process().
                async def _noop_responder(result, fin):
                    pass

                return await requestor.process(json, responder=_noop_responder)

            final_result = asyncio.run(_run())
            assert "error" in final_result

            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = final_result
            return resp

        with patch("trustgraph.api.api.requests.post", side_effect=_fake_rest_post):
            api = Api(url="http://localhost:8888/")
            with pytest.raises(TrustGraphException, match="qdrant connection refused"):
                api.flow().id("default").multihop_rag(query="Will fail")

            with pytest.raises(SystemExit) as exc_info:
                invoke_multihop_rag.main([
                    "-q", "Will fail",
                    "--no-streaming",
                ])

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "qdrant connection refused" in captured.err

        with patch(
            "trustgraph.api.socket_client.websockets.connect",
            side_effect=_fake_ws_connect_factory(requestor, explain_store),
        ):
            api = Api(url="http://localhost:8888/")
            sock = api.socket()
            try:
                with pytest.raises(MultiHopRagError, match="qdrant connection refused"):
                    sock.flow("default").multihop_rag(query="Will fail", streaming=False)
            finally:
                sock.close()

        # No Exploration/Focus/Synthesis provenance emitted after retrieval failure
        predicates_and_types = {
            getattr(t.o, "iri", None) for t in explain_store.triples
        }
        assert "https://trustgraph.ai/ns/Exploration" not in predicates_and_types
        assert "https://trustgraph.ai/ns/Synthesis" not in predicates_and_types

    @pytest.mark.asyncio
    async def test_concurrent_correlated_requests_do_not_cross_talk(self):
        async def _answer_for_query(q):
            # Force the slower request to finish after the faster one so both
            # overlap on the shared processor and response router.
            if q == "slow-query":
                await asyncio.sleep(0.03)
                return "Answer for slow-query"
            await asyncio.sleep(0.005)
            return "Answer for fast-query"

        requestor, _ = _build_in_process_stack(prompt_answer_fn=_answer_for_query)

        async def _noop_responder(result, fin):
            pass

        slow_res, fast_res = await asyncio.gather(
            requestor.process(
                {"query": "slow-query", "collection": "default", "streaming": False},
                responder=_noop_responder,
            ),
            requestor.process(
                {"query": "fast-query", "collection": "default", "streaming": False},
                responder=_noop_responder,
            ),
        )

        assert slow_res["response"] == "Answer for slow-query"
        assert fast_res["response"] == "Answer for fast-query"

