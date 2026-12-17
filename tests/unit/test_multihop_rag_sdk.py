"""
Unit tests for MultiHop RAG Python SDK methods (sync/async REST & WebSocket).
"""

import pytest
from unittest.mock import MagicMock, AsyncMock

from trustgraph.api import (
    Api,
    MultiHopRagError,
    TextCompletionResult,
    RAGChunk,
    ProvenanceEvent,
)
from trustgraph.api.exceptions import raise_from_error_dict
from trustgraph.api.flow import FlowInstance
from trustgraph.api.async_flow import AsyncFlowInstance
from trustgraph.api.socket_client import SocketFlowInstance
from trustgraph.api.async_socket_client import AsyncSocketFlowInstance


class TestMultiHopRagExceptions:

    def test_error_mapping_raises_multihop_rag_error(self):
        with pytest.raises(MultiHopRagError, match="vector lookup failed") as exc:
            raise_from_error_dict({
                "type": "multihop-rag-error",
                "message": "vector lookup failed",
            })
        assert exc.value.error_type == "multihop-rag-error"


class TestMultiHopRagSyncFlowSdk:

    def test_flow_instance_multihop_rag_defaults_and_result(self):
        mock_flow = MagicMock()
        mock_flow.api.workspace = "default"
        mock_flow.request.return_value = {
            "response": "Grounded answer",
            "in_token": 100,
            "out_token": 40,
            "model": "test-model",
        }
        flow = FlowInstance(mock_flow, "default")

        result = flow.multihop_rag(query="What changed?")

        assert isinstance(result, TextCompletionResult)
        assert result.text == "Grounded answer"
        assert result.in_token == 100
        assert result.out_token == 40
        assert result.model == "test-model"

        mock_flow.request.assert_called_once_with(
            path="default/service/multihop-rag",
            request={
                "workspace": "default",
                "query": "What changed?",
                "collection": "default",
                "doc-limit": 0,
                "fetch-limit": 0,
                "max-hops": 0,
                "total-doc-limit": 0,
                "streaming": False,
            },
        )

    def test_flow_instance_multihop_rag_explicit_overrides(self):
        mock_flow = MagicMock()
        mock_flow.api.workspace = "ws1"
        mock_flow.request.return_value = {"response": "ok"}
        flow = FlowInstance(mock_flow, "flow-2")

        flow.multihop_rag(
            query="Q",
            collection="legal",
            doc_limit=10,
            fetch_limit=30,
            max_hops=1,
            total_doc_limit=25,
        )

        mock_flow.request.assert_called_once_with(
            path="flow-2/service/multihop-rag",
            request={
                "workspace": "ws1",
                "query": "Q",
                "collection": "legal",
                "doc-limit": 10,
                "fetch-limit": 30,
                "max-hops": 1,
                "total-doc-limit": 25,
                "streaming": False,
            },
        )

    @pytest.mark.parametrize(
        "kwargs,match",
        [
            ({"query": "   "}, "query"),
            ({"query": "ok", "doc_limit": -1}, "doc_limit"),
            ({"query": "ok", "doc_limit": True}, "doc_limit"),
            ({"query": "ok", "fetch_limit": -5}, "fetch_limit"),
            ({"query": "ok", "max_hops": -1}, "max_hops"),
            ({"query": "ok", "max_hops": True}, "max_hops"),
            ({"query": "ok", "max_hops": "2"}, "max_hops"),
            ({"query": "ok", "max_hops": 2.5}, "max_hops"),
            ({"query": "ok", "total_doc_limit": -1}, "total_doc_limit"),
        ],
    )
    def test_flow_instance_rejects_invalid_inputs(self, kwargs, match):
        flow = FlowInstance(MagicMock(), "default")
        with pytest.raises(ValueError, match=match):
            flow.multihop_rag(**kwargs)

    def test_flow_instance_accepts_multi_hop_values(self):
        parent_flow = MagicMock()
        parent_flow.request.return_value = {"response": "Multi-hop answer"}
        flow = FlowInstance(parent_flow, "default")

        result = flow.multihop_rag(query="Q", max_hops=3)

        assert result.text == "Multi-hop answer"
        payload = parent_flow.request.call_args.kwargs["request"]
        assert payload["max-hops"] == 3


class TestMultiHopRagAsyncFlowSdk:

    @pytest.mark.asyncio
    async def test_async_flow_instance_multihop_rag(self):
        parent_flow = MagicMock()
        parent_flow.request = AsyncMock(return_value={"response": "Async answer"})
        instance = AsyncFlowInstance(parent_flow, "default")

        result = await instance.multihop_rag(
            query="Async question",
            collection="docs",
            doc_limit=7,
            max_hops=3,
        )

        assert result == "Async answer"
        parent_flow.request.assert_awaited_once_with(
            "flow/default/service/multihop-rag",
            {
                "query": "Async question",
                "collection": "docs",
                "doc-limit": 7,
                "fetch-limit": 0,
                "max-hops": 3,
                "total-doc-limit": 0,
                "streaming": False,
            },
        )

    @pytest.mark.asyncio
    async def test_async_flow_rejects_invalid_max_hops(self):
        instance = AsyncFlowInstance(MagicMock(), "default")
        for bad in (-1, True, "3", 2.5):
            with pytest.raises(ValueError, match="max_hops"):
                await instance.multihop_rag(query="Q", max_hops=bad)


class TestMultiHopRagSocketSdk:

    def test_socket_non_streaming_skips_explain_frames_and_returns_result(self):
        client = MagicMock()
        client._send_request_sync.return_value = iter([
            {"message_type": "explain", "explain_id": "urn:q:1"},
            {
                "response": "Final answer",
                "end_of_stream": True,
                "end_of_session": True,
                "in_token": 20,
                "out_token": 10,
                "model": "m1",
            },
        ])
        flow = SocketFlowInstance(client, "default")

        res = flow.multihop_rag(query="Explain test", streaming=False)

        assert isinstance(res, TextCompletionResult)
        assert res.text == "Final answer"
        assert res.in_token == 20
        assert res.out_token == 10
        assert res.model == "m1"

    def test_socket_non_streaming_raises_multihop_rag_error(self):
        client = MagicMock()
        client._send_request_sync.return_value = iter([
            {
                "error": {
                    "type": "multihop-rag-error",
                    "message": "chunk fetch failed",
                },
                "end_of_session": True,
            },
        ])
        flow = SocketFlowInstance(client, "default")

        with pytest.raises(MultiHopRagError, match="chunk fetch failed"):
            flow.multihop_rag(query="Error test", streaming=False)

    def test_socket_non_streaming_preserves_text_across_trailing_end_frame(self):
        client = MagicMock()
        client._send_request_sync.return_value = iter([
            {"message_type": "explain", "explain_id": "urn:q:1"},
            {"message_type": "chunk", "response": "Part 1 "},
            {"message_type": "chunk", "response": "Part 2", "end_of_stream": True},
            {
                "message_type": "end",
                "end_of_session": True,
                "in_token": 42,
                "out_token": 11,
                "model": "test-model",
            },
        ])
        flow = SocketFlowInstance(client, "default")

        result = flow.multihop_rag(query="Multi-frame", streaming=False)
        assert result.text == "Part 1 Part 2"
        assert result.in_token == 42
        assert result.out_token == 11
        assert result.model == "test-model"

    def test_socket_streaming_yields_rag_chunks(self):
        client = MagicMock()
        client._send_request_sync.return_value = iter([
            RAGChunk(content="Hello ", end_of_stream=False),
            RAGChunk(content="world", end_of_stream=True, in_token=5, out_token=2),
        ])
        flow = SocketFlowInstance(client, "default")

        chunks = list(flow.multihop_rag(query="Stream test", streaming=True))
        assert [c.content for c in chunks] == ["Hello ", "world"]

    def test_socket_explain_yields_provenance_and_chunks(self):
        client = MagicMock()
        ev = ProvenanceEvent(explain_id="urn:q:1", explain_graph="urn:graph:retrieval")
        chunk = RAGChunk(content="Answer", end_of_stream=True)
        client._send_request_sync.return_value = iter([ev, chunk])
        flow = SocketFlowInstance(client, "default")

        events = list(flow.multihop_rag_explain(query="Explain stream", doc_limit=4))
        assert events == [ev, chunk]
        call_args = client._send_request_sync.call_args
        assert call_args.args[0] == "multihop-rag"
        assert call_args.args[2]["explainable"] is True
        assert call_args.kwargs["include_provenance"] is True


class TestMultiHopRagAsyncSocketSdk:

    @pytest.mark.asyncio
    async def test_async_socket_non_streaming_skips_explain_and_returns_text(self):
        client = MagicMock()

        async def fake_stream(service, flow_id, request):
            assert service == "multihop-rag"
            yield {"message_type": "explain", "explain_id": "urn:q:1"}
            yield {"response": "Async socket answer", "end_of_session": True}

        client._send_request_streaming_raw = fake_stream
        flow = AsyncSocketFlowInstance(client, "default")

        result = await flow.multihop_rag(query="Test", streaming=False)
        assert result == "Async socket answer"

    @pytest.mark.asyncio
    async def test_async_socket_non_streaming_accumulates_chunks_before_end(self):
        client = MagicMock()

        async def fake_stream(service, flow_id, request):
            yield {"message_type": "explain", "explain_id": "urn:q:1"}
            yield {"message_type": "chunk", "response": "Hello "}
            yield {"message_type": "chunk", "response": "world"}
            yield {"message_type": "end", "end_of_session": True}

        client._send_request_streaming_raw = fake_stream
        flow = AsyncSocketFlowInstance(client, "default")

        result = await flow.multihop_rag(query="Multi-frame", streaming=False)
        assert result == "Hello world"

    @pytest.mark.asyncio
    async def test_async_socket_streaming_yields_chunks_and_raises_on_error(self):
        client = MagicMock()

        async def fake_stream(service, flow_id, request):
            yield {"message_type": "explain", "explain_id": "urn:q:1"}
            yield {"message_type": "chunk", "response": "Part 1 "}
            yield {"message_type": "chunk", "response": "Part 2", "end_of_stream": True}
            yield {"message_type": "end", "end_of_session": True}

        client._send_request_streaming_raw = fake_stream
        flow = AsyncSocketFlowInstance(client, "default")

        stream = await flow.multihop_rag(query="Test", streaming=True)
        chunks = [c async for c in stream]
        assert chunks == ["Part 1 ", "Part 2"]

        async def failing_stream(service, flow_id, request):
            yield {
                "error": {
                    "type": "multihop-rag-error",
                    "message": "synthesis timeout",
                },
                "end_of_session": True,
            }

        client._send_request_streaming_raw = failing_stream
        err_stream = await flow.multihop_rag(query="Fail", streaming=True)
        with pytest.raises(MultiHopRagError, match="synthesis timeout"):
            _ = [c async for c in err_stream]


class TestMultiHopRagSdkValidationBypassAndCollection:
    """Regression tests for F-03 (no validation bypass) and F-04 (collection contract)."""

    def test_sync_flow_rejects_wire_key_and_unknown_kwargs(self):
        mock_flow = MagicMock()
        flow = FlowInstance(mock_flow, "default")
        with pytest.raises(TypeError):
            flow.multihop_rag(query="Q", **{"max-hops": 3})
        with pytest.raises(TypeError):
            flow.multihop_rag(query="Q", streaming=True)
        mock_flow.request.assert_not_called()

    @pytest.mark.asyncio
    async def test_async_flow_rejects_streaming_and_wire_key_overrides(self):
        parent_flow = MagicMock()
        parent_flow.request = AsyncMock()
        instance = AsyncFlowInstance(parent_flow, "default")

        with pytest.raises(TypeError):
            await instance.multihop_rag(query="Q", streaming=True)
        with pytest.raises(TypeError):
            await instance.multihop_rag(query="Q", **{"max-hops": 3})
        with pytest.raises(TypeError):
            await instance.multihop_rag(query="Q", **{"doc-limit": -5})
        parent_flow.request.assert_not_awaited()

    def test_socket_flow_rejects_wire_key_overrides_and_explain_bypass(self):
        client = MagicMock()
        flow = SocketFlowInstance(client, "default")

        with pytest.raises(TypeError):
            flow.multihop_rag(query="Q", **{"max-hops": 3})
        with pytest.raises(TypeError):
            flow.multihop_rag(query="Q", **{"doc-limit": -1})
        with pytest.raises(TypeError):
            flow.multihop_rag_explain(query="Q", streaming=False)
        with pytest.raises(TypeError):
            flow.multihop_rag_explain(query="Q", explainable=False)
        with pytest.raises(TypeError):
            flow.multihop_rag_explain(query="Q", **{"max-hops": 3})
        with pytest.raises(ValueError, match="max_hops"):
            flow.multihop_rag(query="Q", max_hops=-1)
        with pytest.raises(ValueError, match="max_hops"):
            flow.multihop_rag_explain(query="Q", max_hops=-1)
        client._send_request_sync.assert_not_called()

    def test_socket_flow_accepts_multi_hop_values(self):
        client = MagicMock()
        client._send_request_sync.return_value = iter([
            {"response": "ok", "end_of_stream": True, "end_of_session": True},
        ])
        flow = SocketFlowInstance(client, "default")

        result = flow.multihop_rag(query="Q", max_hops=3)
        assert result.text == "ok"
        sent_req = client._send_request_sync.call_args[0][2]
        assert sent_req["max-hops"] == 3

        client._send_request_sync.return_value = iter([
            RAGChunk(content="explained", end_of_stream=True),
        ])
        events = list(flow.multihop_rag_explain(query="Q", max_hops=3))
        assert len(events) == 1
        explain_req = client._send_request_sync.call_args[0][2]
        assert explain_req["max-hops"] == 3
        assert explain_req["explainable"] is True

    @pytest.mark.asyncio
    async def test_async_socket_flow_accepts_multi_hop_values(self):
        captured_requests = []
        client = MagicMock()

        async def fake_stream(service, flow_id, request):
            captured_requests.append(request)
            yield {"message_type": "chunk", "response": "ok", "end_of_stream": True}
            yield {"message_type": "end", "end_of_session": True}

        client._send_request_streaming_raw = fake_stream
        flow = AsyncSocketFlowInstance(client, "default")

        assert await flow.multihop_rag(query="Q", max_hops=3, streaming=False) == "ok"
        stream = await flow.multihop_rag(query="Q", max_hops=4, streaming=True)
        assert [c async for c in stream] == ["ok"]
        assert [r["max-hops"] for r in captured_requests] == [3, 4]

    @pytest.mark.asyncio
    async def test_async_socket_flow_rejects_wire_key_overrides_and_invalid_hops(self):
        client = MagicMock()
        client._send_request_streaming_raw = MagicMock()
        flow = AsyncSocketFlowInstance(client, "default")

        with pytest.raises(TypeError):
            await flow.multihop_rag(query="Q", **{"max-hops": 3})
        with pytest.raises(TypeError):
            await flow.multihop_rag(query="Q", **{"doc-limit": -1})
        with pytest.raises(ValueError, match="max_hops"):
            await flow.multihop_rag(query="Q", max_hops=-1)
        with pytest.raises(ValueError, match="max_hops"):
            await flow.multihop_rag(query="Q", max_hops=True)
        client._send_request_streaming_raw.assert_not_called()

    @pytest.mark.parametrize("raw_collection,expected", [
        (None, "default"),
        ("", "default"),
        ("   ", "default"),
        ("legal", "legal"),
        ("  legal  ", "legal"),
    ])
    def test_collection_normalization_in_sdk_request_builder(
        self, raw_collection, expected,
    ):
        from trustgraph.api.flow import build_multihop_rag_request

        req = build_multihop_rag_request(query="Q", collection=raw_collection)
        assert req["collection"] == expected

    def test_collection_omitted_defaults_in_sdk_request_builder(self):
        from trustgraph.api.flow import build_multihop_rag_request

        req = build_multihop_rag_request(query="Q")
        assert req["collection"] == "default"

    @pytest.mark.parametrize("bad_collection", [123, True, ["default"], {"c": 1}])
    def test_collection_rejects_non_string_in_sdk_request_builder(self, bad_collection):
        from trustgraph.api.flow import build_multihop_rag_request

        with pytest.raises(ValueError, match="collection"):
            build_multihop_rag_request(query="Q", collection=bad_collection)

