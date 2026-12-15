"""
Unit tests for Literal.language preservation in TriplesClient to_value / from_value.
"""

import pytest

from trustgraph.base.triples_client import (
    TriplesClient,
    from_value,
    to_value,
)
from trustgraph.knowledge import Literal, Uri
from trustgraph.schema import (
    IRI,
    LITERAL,
    Term,
    Triple as SchemaTriple,
    TriplesQueryResponse,
)


class TestLiteralLanguage:

    def test_default_language_is_none(self):
        lit = Literal("Hello")
        assert lit == "Hello"
        assert lit.language is None
        assert lit.is_literal() is True
        assert lit.is_uri() is False

    def test_language_preserved_with_str_semantics(self):
        lit_en = Literal("Hello", language="en")
        lit_plain = Literal("Hello")

        assert isinstance(lit_en, str)
        assert lit_en == "Hello"
        assert lit_en == lit_plain
        assert hash(lit_en) == hash("Hello")
        assert hash(lit_en) == hash(lit_plain)
        assert lit_en.language == "en"
        assert str(lit_en) == "Hello"


class TestToFromValueLanguageRoundTrip:

    def test_to_value_preserves_language(self):
        term = Term(type=LITERAL, value="Bonjour", language="fr")
        val = to_value(term)

        assert isinstance(val, Literal)
        assert val == "Bonjour"
        assert val.language == "fr"

    def test_to_value_empty_language_becomes_none(self):
        term = Term(type=LITERAL, value="Hello", language="")
        val = to_value(term)

        assert isinstance(val, Literal)
        assert val == "Hello"
        assert val.language is None

    def test_to_value_iri_has_no_language_attr(self):
        term = Term(type=IRI, iri="http://example.com/entity")
        val = to_value(term)

        assert isinstance(val, Uri)
        assert val == "http://example.com/entity"
        assert not hasattr(val, "language")

    def test_from_value_preserves_language(self):
        lit = Literal("Bonjour", language="fr")
        term = from_value(lit)

        assert term.type == LITERAL
        assert term.value == "Bonjour"
        assert term.language == "fr"

    def test_from_value_none_language_becomes_empty_string(self):
        lit = Literal("Hello")
        term = from_value(lit)

        assert term.type == LITERAL
        assert term.value == "Hello"
        assert term.language == ""

    def test_round_trip_to_value_and_from_value(self):
        original = Term(type=LITERAL, value="Hallo", language="de")
        round_tripped = from_value(to_value(original))

        assert round_tripped.type == LITERAL
        assert round_tripped.value == "Hallo"
        assert round_tripped.language == "de"

    @pytest.mark.asyncio
    async def test_query_stream_preserves_literal_language(self):
        client = TriplesClient()

        async def request(req, timeout=None, recipient=None):
            resp = TriplesQueryResponse(
                triples=[
                    SchemaTriple(
                        s=Term(type=IRI, iri="http://example.com/e1"),
                        p=Term(type=IRI, iri="http://www.w3.org/2000/01/rdf-schema#label"),
                        o=Term(type=LITERAL, value="Bonjour", language="fr"),
                    ),
                ],
                is_final=True,
            )
            await recipient(resp)
            return resp

        client.request = request

        triples = await client.query_stream(collection="c")
        assert len(triples) == 1
        assert isinstance(triples[0].o, Literal)
        assert triples[0].o == "Bonjour"
        assert triples[0].o.language == "fr"
