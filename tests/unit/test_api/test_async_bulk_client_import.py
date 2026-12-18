"""Unit tests for AsyncBulkClient.import_triples and import_entity_contexts."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from trustgraph.api import Literal, Triple, Uri
from trustgraph.api.async_bulk_client import AsyncBulkClient
from trustgraph.gateway.dispatch.entity_contexts_import import EntityContextsImport
from trustgraph.gateway.dispatch.triples_import import TriplesImport


async def _aiter(items):
    for item in items:
        yield item


class _MockWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeWsMessage:
    def __init__(self, raw: str):
        self._raw = raw

    def json(self):
        return json.loads(self._raw)


@pytest.mark.asyncio
async def test_import_triples_default_metadata_envelope_and_gateway_decode():
    ws = _MockWebSocket()
    triples = [
        Triple(
            s=Uri("http://ex/s1"),
            p=Uri("http://ex/p1"),
            o=Literal("hello", language="en"),
        ),
        Triple(
            s=Uri("http://ex/s2"),
            p=Uri("http://ex/p2"),
            o=Uri("http://ex/o2"),
            g="http://ex/g1",
        ),
    ]

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        await client.import_triples(flow="default", triples=_aiter(triples))

    assert len(ws.sent) == 1
    payload = json.loads(ws.sent[0])
    assert payload["metadata"] == {"id": "", "metadata": [], "collection": "default"}
    assert len(payload["triples"]) == 2
    assert payload["triples"][0] == {
        "s": {"t": "i", "i": "http://ex/s1"},
        "p": {"t": "i", "i": "http://ex/p1"},
        "o": {"t": "l", "v": "hello", "ln": "en"},
    }
    assert payload["triples"][1]["g"] == "http://ex/g1"

    # Verify gateway TriplesImport.receive decodes the frame without error
    importer = TriplesImport(ws=None, running=None, backend=None, queue="triples")
    importer.producer = AsyncMock()
    await importer.receive(_FakeWsMessage(ws.sent[0]))

    importer.producer.send.assert_awaited_once()
    decoded = importer.producer.send.await_args.args[0]
    assert decoded.metadata.id == ""
    assert decoded.metadata.collection == "default"
    assert len(decoded.triples) == 2
    assert decoded.triples[0].s.iri == "http://ex/s1"
    assert decoded.triples[0].o.value == "hello"
    assert decoded.triples[0].o.language == "en"
    assert decoded.triples[1].g == "http://ex/g1"


@pytest.mark.asyncio
async def test_import_triples_batches_and_custom_metadata():
    ws = _MockWebSocket()
    metadata = {"id": "doc-42", "root": "root-1", "collection": "research"}
    triples = [
        Triple(s=f"http://ex/s{i}", p="http://ex/p", o=f"val-{i}")
        for i in range(5)
    ]

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token="tok")
        await client.import_triples(
            flow="default",
            triples=_aiter(triples),
            metadata=metadata,
            batch_size=2,
        )

    assert len(ws.sent) == 3
    decoded_frames = [json.loads(raw) for raw in ws.sent]
    assert [len(frame["triples"]) for frame in decoded_frames] == [2, 2, 1]
    assert all(frame["metadata"] == metadata for frame in decoded_frames)

    importer = TriplesImport(ws=None, running=None, backend=None, queue="triples")
    importer.producer = AsyncMock()
    for raw in ws.sent:
        await importer.receive(_FakeWsMessage(raw))

    assert importer.producer.send.await_count == 3
    for call in importer.producer.send.await_args_list:
        msg = call.args[0]
        assert msg.metadata.id == "doc-42"
        assert msg.metadata.root == "root-1"
        assert msg.metadata.collection == "research"


@pytest.mark.asyncio
async def test_import_triples_empty_stream_sends_nothing():
    ws = _MockWebSocket()
    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        await client.import_triples(flow="default", triples=_aiter([]))

    assert ws.sent == []


@pytest.mark.asyncio
async def test_import_entity_contexts_default_metadata_envelope_and_gateway_decode():
    ws = _MockWebSocket()
    contexts = [
        {
            "entity": {"t": "i", "i": "http://ex/e1"},
            "context": "Entity one description",
            "chunk_id": "chunk-1",
            "rdf_type": ["http://ex/TypeA"],
        },
        {
            "entity": {"t": "i", "i": "http://ex/e2"},
            "context": "Entity two description",
        },
    ]

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        await client.import_entity_contexts(flow="default", contexts=_aiter(contexts))

    assert len(ws.sent) == 1
    payload = json.loads(ws.sent[0])
    assert payload["metadata"] == {"id": "", "metadata": [], "collection": "default"}
    assert payload["entities"] == contexts

    # Verify gateway EntityContextsImport.receive decodes the frame without error
    importer = EntityContextsImport(ws=None, running=None, backend=None, queue="contexts")
    importer.producer = AsyncMock()
    await importer.receive(_FakeWsMessage(ws.sent[0]))

    importer.producer.send.assert_awaited_once()
    decoded = importer.producer.send.await_args.args[0]
    assert decoded.metadata.id == ""
    assert decoded.metadata.collection == "default"
    assert len(decoded.entities) == 2
    assert decoded.entities[0].entity.iri == "http://ex/e1"
    assert decoded.entities[0].context == "Entity one description"
    assert decoded.entities[0].chunk_id == "chunk-1"
    assert decoded.entities[0].rdf_type == ["http://ex/TypeA"]
    assert decoded.entities[1].entity.iri == "http://ex/e2"
    assert decoded.entities[1].context == "Entity two description"


@pytest.mark.asyncio
async def test_import_entity_contexts_batches_and_custom_metadata():
    ws = _MockWebSocket()
    metadata = {"id": "doc-99", "root": "root-9", "collection": "entities-col"}
    contexts = [
        {"entity": {"t": "i", "i": f"http://ex/e{i}"}, "context": f"ctx-{i}"}
        for i in range(5)
    ]

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token="tok")
        await client.import_entity_contexts(
            flow="default",
            contexts=_aiter(contexts),
            metadata=metadata,
            batch_size=2,
        )

    assert len(ws.sent) == 3
    decoded_frames = [json.loads(raw) for raw in ws.sent]
    assert [len(frame["entities"]) for frame in decoded_frames] == [2, 2, 1]
    assert all(frame["metadata"] == metadata for frame in decoded_frames)

    importer = EntityContextsImport(ws=None, running=None, backend=None, queue="contexts")
    importer.producer = AsyncMock()
    for raw in ws.sent:
        await importer.receive(_FakeWsMessage(raw))

    assert importer.producer.send.await_count == 3
    for call in importer.producer.send.await_args_list:
        msg = call.args[0]
        assert msg.metadata.id == "doc-99"
        assert msg.metadata.root == "root-9"
        assert msg.metadata.collection == "entities-col"


@pytest.mark.asyncio
async def test_import_entity_contexts_empty_stream_sends_nothing():
    ws = _MockWebSocket()
    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        await client.import_entity_contexts(flow="default", contexts=_aiter([]))

    assert ws.sent == []
