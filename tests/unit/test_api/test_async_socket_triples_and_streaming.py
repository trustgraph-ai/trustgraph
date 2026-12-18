"""
Unit tests for AsyncSocketClient / AsyncSocketFlowInstance wire encoding,
streaming error propagation, and explain chunk parsing.
"""

import asyncio
import json

import pytest

from trustgraph.api.async_socket_client import (
    AsyncSocketClient,
    AsyncSocketFlowInstance,
)
from trustgraph.api.exceptions import GraphRagError, TrustGraphException
from trustgraph.messaging.translators.triples import TriplesQueryRequestTranslator
from trustgraph.schema import IRI, LITERAL


class _CapturingClient:
    """Minimal stand-in for AsyncSocketClient that records _send_request calls."""

    def __init__(self, response=None):
        self.calls = []
        self._response = response if response is not None else {"response": []}

    async def _send_request(self, service, flow, request):
        self.calls.append((service, flow, request))
        return self._response


class _FakeSocket:
    """Minimal websocket stand-in for _send_request_streaming tests."""

    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(json.loads(message))


def _make_connected_client():
    client = object.__new__(AsyncSocketClient)
    client._socket = _FakeSocket()
    client._pending = {}
    client._connected = True
    client._request_counter = 0
    client.workspace = "default"
    return client


class TestAsyncSocketTriplesQuery:

    async def test_triples_query_encodes_iri_and_literal_terms_for_translator(self):
        client = _CapturingClient()
        flow = AsyncSocketFlowInstance(client, "default")

        await flow.triples_query(
            s="http://example.org/entity/alice",
            p="urn:example:name",
            o="Alice",
            collection="people",
            limit=25,
        )

        assert len(client.calls) == 1
        service, flow_id, payload = client.calls[0]
        assert service == "triples"
        assert flow_id == "default"
        assert payload == {
            "limit": 25,
            "s": {"t": "i", "i": "http://example.org/entity/alice"},
            "p": {"t": "i", "i": "urn:example:name"},
            "o": {"t": "l", "v": "Alice"},
            "collection": "people",
        }

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s.type == IRI
        assert decoded.s.iri == "http://example.org/entity/alice"
        assert decoded.p.type == IRI
        assert decoded.p.iri == "urn:example:name"
        assert decoded.o.type == LITERAL
        assert decoded.o.value == "Alice"
        assert decoded.collection == "people"
        assert decoded.limit == 25

    async def test_triples_query_preserves_prebuilt_term_dicts_and_angle_iri(self):
        client = _CapturingClient()
        flow = AsyncSocketFlowInstance(client, "flow-1")
        typed_literal = {"t": "l", "v": "42", "dt": "xsd:integer"}

        await flow.triples_query(
            s="<https://example.org/item/1>",
            p={"t": "i", "i": "https://example.org/prop/count"},
            o=typed_literal,
            g="urn:graph:custom",
        )

        _, _, payload = client.calls[0]
        assert payload["s"] == {"t": "i", "i": "https://example.org/item/1"}
        assert payload["p"] == {"t": "i", "i": "https://example.org/prop/count"}
        assert payload["o"] == typed_literal
        assert payload["g"] == "urn:graph:custom"

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s.type == IRI
        assert decoded.s.iri == "https://example.org/item/1"
        assert decoded.p.type == IRI
        assert decoded.p.iri == "https://example.org/prop/count"
        assert decoded.o.type == LITERAL
        assert decoded.o.value == "42"
        assert decoded.o.datatype == "xsd:integer"
        assert decoded.g == "urn:graph:custom"

    async def test_triples_query_omits_none_wildcards(self):
        client = _CapturingClient()
        flow = AsyncSocketFlowInstance(client, "default")

        await flow.triples_query(limit=10)

        _, _, payload = client.calls[0]
        assert payload == {"limit": 10}
        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s is None
        assert decoded.p is None
        assert decoded.o is None
        assert decoded.limit == 10


class TestAsyncSocketStreamingErrors:

    async def test_send_request_streaming_raises_on_nested_response_error(self):
        client = _make_connected_client()

        async def _consume():
            chunks = []
            async for chunk in client._send_request_streaming("graph-rag", "default", {"query": "hi"}):
                chunks.append(chunk)
            return chunks

        task = asyncio.create_task(_consume())
        while not client._pending:
            await asyncio.sleep(0)

        request_id, queue = next(iter(client._pending.items()))
        await queue.put({
            "id": request_id,
            "response": {
                "error": {
                    "type": "graph-rag-error",
                    "message": "upstream failure",
                },
                "end_of_session": True,
            },
        })

        with pytest.raises(GraphRagError, match="upstream failure"):
            await asyncio.wait_for(task, timeout=2.0)

        assert request_id not in client._pending

    async def test_send_request_streaming_raises_on_top_level_error(self):
        client = _make_connected_client()

        async def _consume():
            async for _ in client._send_request_streaming("graph-rag", "default", {"query": "hi"}):
                pass

        task = asyncio.create_task(_consume())
        while not client._pending:
            await asyncio.sleep(0)

        request_id, queue = next(iter(client._pending.items()))
        await queue.put({
            "id": request_id,
            "error": {
                "type": "unexpected-error",
                "message": "boom",
            },
        })

        with pytest.raises(TrustGraphException, match="boom"):
            await asyncio.wait_for(task, timeout=2.0)


class TestAsyncSocketParseChunk:

    def test_parse_chunk_ignores_explain_message_type(self):
        client = _make_connected_client()
        chunk = client._parse_chunk({
            "message_type": "explain",
            "explain_id": "urn:trustgraph:question:1",
            "explain_graph": "urn:graph:retrieval",
            "explain_triples": [],
        })
        assert chunk is None

    def test_parse_chunk_ignores_legacy_provenance_message_type(self):
        client = _make_connected_client()
        chunk = client._parse_chunk({
            "message_type": "provenance",
            "content": "",
        })
        assert chunk is None
