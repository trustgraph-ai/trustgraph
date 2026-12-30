"""Unit tests for the bulk client's embedding and entity-context exports.

The gateway sends these as batches, so an export that yields the frame gives
the caller a wrapper dict instead of the items it documents.
"""

import json
from unittest.mock import patch

import pytest

from trustgraph.api.async_bulk_client import AsyncBulkClient
from trustgraph.api.bulk_client import BulkClient
from trustgraph.gateway.dispatch.serialize import (
    serialize_document_embeddings,
    serialize_entity_contexts,
    serialize_graph_embeddings,
)
from trustgraph.schema import (
    ChunkEmbeddings, DocumentEmbeddings, EntityContext, EntityContexts,
    EntityEmbeddings, GraphEmbeddings, IRI, Metadata, Term,
)


class _MockWebSocket:
    def __init__(self, messages):
        self.messages = messages

    async def __aiter__(self):
        for message in self.messages:
            yield message

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _iri(value):
    return Term(type=IRI, iri=value)


def _graph_frame():
    return json.dumps(serialize_graph_embeddings(GraphEmbeddings(
        metadata=Metadata(id="doc1", collection="default"),
        entities=[
            EntityEmbeddings(entity=_iri("http://ex/e1"), vector=[0.1, 0.2]),
            EntityEmbeddings(
                entity=_iri("http://ex/e2"), vector=[0.3], chunk_id="urn:chunk:1",
            ),
        ],
    )))


def _document_frame():
    return json.dumps(serialize_document_embeddings(DocumentEmbeddings(
        metadata=Metadata(id="doc1", collection="default"),
        chunks=[
            ChunkEmbeddings(chunk_id="urn:chunk:1", vector=[0.1, 0.2]),
            ChunkEmbeddings(chunk_id="urn:chunk:2", vector=[0.3]),
        ],
    )))


def _context_frame():
    return json.dumps(serialize_entity_contexts(EntityContexts(
        metadata=Metadata(id="doc1", collection="default"),
        entities=[
            EntityContext(entity=_iri("http://ex/e1"), context="first"),
            EntityContext(
                entity=_iri("http://ex/e2"), context="second",
                chunk_id="urn:chunk:2",
            ),
        ],
    )))


def test_export_graph_embeddings_yields_the_entities_in_each_frame():
    ws = _MockWebSocket([_graph_frame()])

    with patch("trustgraph.api.bulk_client.websockets.connect", return_value=ws):
        client = BulkClient("http://localhost:8088", timeout=30, token=None)
        exported = list(client.export_graph_embeddings(flow="default"))

    assert [item["entity"]["i"] for item in exported] == ["http://ex/e1", "http://ex/e2"]
    assert [item["vector"] for item in exported] == [[0.1, 0.2], [0.3]]
    assert exported[1]["chunk_id"] == "urn:chunk:1"


@pytest.mark.asyncio
async def test_async_export_graph_embeddings_yields_the_entities_in_each_frame():
    ws = _MockWebSocket([_graph_frame()])

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        exported = [item async for item in client.export_graph_embeddings(flow="default")]

    assert [item["entity"]["i"] for item in exported] == ["http://ex/e1", "http://ex/e2"]
    assert [item["vector"] for item in exported] == [[0.1, 0.2], [0.3]]


def test_export_document_embeddings_yields_the_chunks_in_each_frame():
    ws = _MockWebSocket([_document_frame()])

    with patch("trustgraph.api.bulk_client.websockets.connect", return_value=ws):
        client = BulkClient("http://localhost:8088", timeout=30, token=None)
        exported = list(client.export_document_embeddings(flow="default"))

    assert [item["chunk_id"] for item in exported] == ["urn:chunk:1", "urn:chunk:2"]
    assert [item["vector"] for item in exported] == [[0.1, 0.2], [0.3]]


@pytest.mark.asyncio
async def test_async_export_document_embeddings_yields_the_chunks_in_each_frame():
    ws = _MockWebSocket([_document_frame()])

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        exported = [
            item async for item in client.export_document_embeddings(flow="default")
        ]

    assert [item["chunk_id"] for item in exported] == ["urn:chunk:1", "urn:chunk:2"]


def test_export_entity_contexts_yields_the_entities_in_each_frame():
    ws = _MockWebSocket([_context_frame()])

    with patch("trustgraph.api.bulk_client.websockets.connect", return_value=ws):
        client = BulkClient("http://localhost:8088", timeout=30, token=None)
        exported = list(client.export_entity_contexts(flow="default"))

    assert [item["context"] for item in exported] == ["first", "second"]
    assert exported[1]["chunk_id"] == "urn:chunk:2"


@pytest.mark.asyncio
async def test_async_export_entity_contexts_yields_the_entities_in_each_frame():
    ws = _MockWebSocket([_context_frame()])

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        exported = [item async for item in client.export_entity_contexts(flow="default")]

    assert [item["context"] for item in exported] == ["first", "second"]
