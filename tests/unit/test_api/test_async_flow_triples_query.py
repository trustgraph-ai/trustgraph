"""
Regression tests for AsyncFlowInstance.triples_query wire Term encoding.

AsyncFlowInstance.triples_query must serialize s, p, and o as wire Term dicts
compatible with TriplesQueryRequestTranslator.decode, rather than raw strings.
"""

import pytest

from trustgraph.api.async_flow import AsyncFlow, AsyncFlowInstance
from trustgraph.api.types import Literal as ApiLiteral, Uri as ApiUri
from trustgraph.knowledge import (
    Literal as KnowledgeLiteral,
    QuotedTriple,
    Uri as KnowledgeUri,
)
from trustgraph.messaging.translators.triples import TriplesQueryRequestTranslator
from trustgraph.schema import BLANK, IRI, LITERAL, TRIPLE, Term


def _make_async_flow_instance(response=None):
    """Build an AsyncFlowInstance whose .request() records calls offline."""
    calls = []
    canned = response if response is not None else {"triples": []}

    async def fake_request(service, request_data):
        calls.append((service, request_data))
        return canned

    parent = AsyncFlow("http://localhost:8088/api/v1/", 30, None)
    instance = AsyncFlowInstance(parent, "default")
    instance.request = fake_request
    return instance, calls


class TestAsyncFlowTriplesQueryEncoding:

    async def test_string_uris_and_literal_encode_and_decode(self):
        flow, calls = _make_async_flow_instance()

        result = await flow.triples_query(
            s="http://example.org/alice",
            p="<https://schema.org/name>",
            o="Alice",
            collection="people",
            limit=25,
        )

        assert result == {"triples": []}
        assert len(calls) == 1
        service, payload = calls[0]
        assert service == "triples"
        assert payload == {
            "limit": 25,
            "collection": "people",
            "s": {"t": "i", "i": "http://example.org/alice"},
            "p": {"t": "i", "i": "https://schema.org/name"},
            "o": {"t": "l", "v": "Alice"},
        }

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s == Term(type=IRI, iri="http://example.org/alice")
        assert decoded.p == Term(type=IRI, iri="https://schema.org/name")
        assert decoded.o == Term(type=LITERAL, value="Alice")
        assert decoded.collection == "people"
        assert decoded.limit == 25

    async def test_urn_string_encodes_as_iri(self):
        flow, calls = _make_async_flow_instance()

        await flow.triples_query(
            s="urn:entity:123",
            p="urn:rel:linksTo",
            o="urn:entity:456",
        )

        _, payload = calls[0]
        assert payload["s"] == {"t": "i", "i": "urn:entity:123"}
        assert payload["p"] == {"t": "i", "i": "urn:rel:linksTo"}
        assert payload["o"] == {"t": "i", "i": "urn:entity:456"}

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s == Term(type=IRI, iri="urn:entity:123")
        assert decoded.p == Term(type=IRI, iri="urn:rel:linksTo")
        assert decoded.o == Term(type=IRI, iri="urn:entity:456")

    async def test_knowledge_uri_and_literal_objects(self):
        flow, calls = _make_async_flow_instance()

        await flow.triples_query(
            s=KnowledgeUri("urn:entity:subject"),
            p=KnowledgeUri("urn:relation:label"),
            o=KnowledgeLiteral("https://example.org/not-an-iri", language="en"),
        )

        _, payload = calls[0]
        assert payload["s"] == {"t": "i", "i": "urn:entity:subject"}
        assert payload["p"] == {"t": "i", "i": "urn:relation:label"}
        assert payload["o"] == {
            "t": "l",
            "v": "https://example.org/not-an-iri",
            "ln": "en",
        }

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s == Term(type=IRI, iri="urn:entity:subject")
        assert decoded.p == Term(type=IRI, iri="urn:relation:label")
        assert decoded.o == Term(
            type=LITERAL,
            value="https://example.org/not-an-iri",
            language="en",
        )

    async def test_api_uri_and_typed_literal_objects(self):
        flow, calls = _make_async_flow_instance()

        await flow.triples_query(
            s=ApiUri("http://example.org/item/1"),
            p=ApiUri("http://example.org/count"),
            o=ApiLiteral("42", datatype="http://www.w3.org/2001/XMLSchema#integer"),
        )

        _, payload = calls[0]
        assert payload["s"] == {"t": "i", "i": "http://example.org/item/1"}
        assert payload["p"] == {"t": "i", "i": "http://example.org/count"}
        assert payload["o"] == {
            "t": "l",
            "v": "42",
            "dt": "http://www.w3.org/2001/XMLSchema#integer",
        }

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s == Term(type=IRI, iri="http://example.org/item/1")
        assert decoded.p == Term(type=IRI, iri="http://example.org/count")
        assert decoded.o == Term(
            type=LITERAL,
            value="42",
            datatype="http://www.w3.org/2001/XMLSchema#integer",
        )

    async def test_schema_term_objects(self):
        flow, calls = _make_async_flow_instance()

        s_term = Term(type=BLANK, id="b0")
        p_term = Term(type=IRI, iri="http://example.org/label")
        o_term = Term(type=LITERAL, value="bonjour", language="fr")

        await flow.triples_query(s=s_term, p=p_term, o=o_term)

        _, payload = calls[0]
        assert payload["s"] == {"t": "b", "d": "b0"}
        assert payload["p"] == {"t": "i", "i": "http://example.org/label"}
        assert payload["o"] == {"t": "l", "v": "bonjour", "ln": "fr"}

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s == s_term
        assert decoded.p == p_term
        assert decoded.o == o_term

    async def test_pre_encoded_wire_term_dicts_pass_through(self):
        flow, calls = _make_async_flow_instance()

        s_wire = {"t": "i", "i": "http://example.org/s"}
        o_wire = {"t": "l", "v": "hello", "ln": "en"}

        await flow.triples_query(s=s_wire, o=o_wire)

        _, payload = calls[0]
        assert payload["s"] == s_wire
        assert "p" not in payload
        assert payload["o"] == o_wire

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s == Term(type=IRI, iri="http://example.org/s")
        assert decoded.p is None
        assert decoded.o == Term(type=LITERAL, value="hello", language="en")

    async def test_quoted_triple_object_encodes_and_decodes(self):
        flow, calls = _make_async_flow_instance()

        qt = QuotedTriple(
            s=KnowledgeUri("http://example.org/a"),
            p=KnowledgeUri("http://example.org/p"),
            o=KnowledgeLiteral("val"),
        )

        await flow.triples_query(
            s=KnowledgeUri("urn:subgraph:1"),
            p=KnowledgeUri("urn:tg:contains"),
            o=qt,
        )

        _, payload = calls[0]
        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.o.type == TRIPLE
        assert decoded.o.triple.s == Term(type=IRI, iri="http://example.org/a")
        assert decoded.o.triple.p == Term(type=IRI, iri="http://example.org/p")
        assert decoded.o.triple.o == Term(type=LITERAL, value="val")

    async def test_wildcard_query_omits_unset_terms(self):
        flow, calls = _make_async_flow_instance()

        await flow.triples_query(limit=10)

        _, payload = calls[0]
        assert payload == {"limit": 10}

        decoded = TriplesQueryRequestTranslator().decode(payload)
        assert decoded.s is None
        assert decoded.p is None
        assert decoded.o is None
        assert decoded.limit == 10
