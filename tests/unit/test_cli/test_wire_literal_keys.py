"""
The CLI converters read literals off the wire as the gateway sends them.

Wire literals come from TermTranslator.encode, which names the datatype
"dt" and the language tag "ln". Every test here builds its terms with that
translator, so a converter that reads other keys loses the datatype and the
language tag without any error.
"""

import io

import pytest
import rdflib

from trustgraph.schema import Term, IRI, LITERAL
from trustgraph.messaging.translators.primitives import TermTranslator
from trustgraph.cli.nquads import serialize_nquads, encode_term
from trustgraph.cli.graph_to_turtle import term_to_rdflib
from trustgraph.cli.invoke_sparql_query import _term_str

XSD_DATE = "http://www.w3.org/2001/XMLSchema#date"


def wire_literal(value, datatype="", language=""):
    return TermTranslator().encode(
        Term(type=LITERAL, value=value, datatype=datatype, language=language)
    )


def wire_iri(iri):
    return TermTranslator().encode(Term(type=IRI, iri=iri))


class TestWireLiteralKeys:

    def test_translator_keys(self):
        assert wire_literal("x", datatype=XSD_DATE) == \
            {"t": "l", "v": "x", "dt": XSD_DATE}
        assert wire_literal("x", language="fr") == \
            {"t": "l", "v": "x", "ln": "fr"}

    @pytest.mark.parametrize("value,datatype,language", [
        ("2026-07-15", XSD_DATE, ""),
        ("bonjour", "", "fr"),
        ("bonjour", "", "fr-CA"),
    ])
    def test_graph_to_turtle_keeps_datatype_and_language(
            self, value, datatype, language):
        term = term_to_rdflib(wire_literal(value, datatype, language))
        assert term == rdflib.Literal(
            value,
            datatype=rdflib.URIRef(datatype) if datatype else None,
            lang=language or None,
        )

    def test_nquads_keep_datatype_and_language(self):
        s = wire_iri("http://example.com/s")
        p = wire_iri("http://example.com/p")
        batches = [[
            {"s": s, "p": p, "o": wire_literal("2026-07-15", XSD_DATE)},
            {"s": s, "p": p, "o": wire_literal("bonjour", language="fr")},
        ]]
        out = io.StringIO()
        assert serialize_nquads(batches, "urn:g", out) == (2, 0)
        ds = rdflib.Dataset()
        ds.parse(data=out.getvalue(), format="nquads")
        objects = {q[2] for q in ds.quads((None, None, None, None))}
        assert objects == {
            rdflib.Literal("2026-07-15", datatype=rdflib.URIRef(XSD_DATE)),
            rdflib.Literal("bonjour", lang="fr"),
        }

    def test_nquads_encode_term(self):
        assert encode_term(wire_literal("bonjour", language="fr"),
                           is_object=True) == '"bonjour"@fr'
        assert encode_term(wire_literal("2026-07-15", XSD_DATE),
                           is_object=True) == f'"2026-07-15"^^<{XSD_DATE}>'

    def test_sparql_construct_display_keeps_datatype_and_language(self):
        assert _term_str(wire_literal("bonjour", language="fr")) == \
            '"bonjour"@fr'
        assert _term_str(wire_literal("2026-07-15", XSD_DATE)) == \
            f'"2026-07-15"^^<{XSD_DATE}>'
