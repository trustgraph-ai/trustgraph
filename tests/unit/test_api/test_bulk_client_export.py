"""Unit tests for BulkClient and AsyncBulkClient.export_triples."""

import json
from unittest.mock import patch

import pytest

from trustgraph.api import Literal, Triple, Uri
from trustgraph.api.async_bulk_client import AsyncBulkClient
from trustgraph.api.bulk_client import (
    BulkClient, _term_to_value, _value_to_term,
)
from trustgraph.gateway.dispatch.serialize import serialize_triples
from trustgraph.knowledge import QuotedTriple
from trustgraph.schema import IRI, LITERAL, TRIPLE, Metadata, Term, Triples
from trustgraph.schema import Triple as SchemaTriple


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


def _export_frame():
    """One frame as the gateway's triples export writes it."""
    return json.dumps(serialize_triples(Triples(
        metadata=Metadata(id="doc1", collection="default"),
        triples=[
            SchemaTriple(
                s=_iri("http://ex/s1"),
                p=_iri("http://ex/p1"),
                o=Term(type=LITERAL, value="hello", language="en"),
            ),
            SchemaTriple(
                s=_iri("http://ex/s2"),
                p=_iri("http://ex/p2"),
                o=_iri("http://ex/o2"),
                g="http://ex/g1",
            ),
            SchemaTriple(
                s=Term(type=TRIPLE, triple=SchemaTriple(
                    s=_iri("http://ex/s3"),
                    p=_iri("http://ex/p3"),
                    o=_iri("http://ex/o3"),
                )),
                p=_iri("http://ex/p4"),
                o=Term(type=LITERAL, value="3", datatype="http://ex/int"),
            ),
        ],
    )))


EXPECTED = [
    Triple(s=Uri("http://ex/s1"), p=Uri("http://ex/p1"), o=Literal("hello")),
    Triple(
        s=Uri("http://ex/s2"), p=Uri("http://ex/p2"), o=Uri("http://ex/o2"),
        g="http://ex/g1",
    ),
]


def _check(exported):
    assert exported[:2] == EXPECTED
    # Uri and Literal compare as plain strings, so check the types too
    assert [type(t.o) for t in exported] == [Literal, Uri, Literal]
    assert exported[0].o.language == "en"
    assert exported[2].o.datatype == "http://ex/int"

    quoted = exported[2].s
    assert isinstance(quoted, QuotedTriple)
    assert (quoted.s, quoted.p, quoted.o) == (
        "http://ex/s3", "http://ex/p3", "http://ex/o3",
    )


def test_export_triples_yields_the_triples_in_each_frame():
    ws = _MockWebSocket([_export_frame()])

    with patch("trustgraph.api.bulk_client.websockets.connect", return_value=ws):
        client = BulkClient("http://localhost:8088", timeout=30, token=None)
        exported = list(client.export_triples(flow="default"))

    _check(exported)


@pytest.mark.asyncio
async def test_async_export_triples_yields_the_triples_in_each_frame():
    ws = _MockWebSocket([_export_frame()])

    with patch("trustgraph.api.async_bulk_client.websockets.connect", return_value=ws):
        client = AsyncBulkClient("http://localhost:8088", timeout=30, token=None)
        exported = [t async for t in client.export_triples(flow="default")]

    _check(exported)


def test_exported_quoted_triple_can_be_imported_again():
    term = {"t": "t", "tr": {
        "s": {"t": "i", "i": "http://ex/s"},
        "p": {"t": "i", "i": "http://ex/p"},
        "o": {"t": "l", "v": "hello", "ln": "en"},
    }}

    assert _value_to_term(_term_to_value(term)) == term
