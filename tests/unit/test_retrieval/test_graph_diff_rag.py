"""
Tests for GraphDiffRag triple rendering.
"""

import pytest
from unittest.mock import AsyncMock

from trustgraph.retrieval.graph_diff_rag.graph_diff_rag import (
    GraphDiffRag, term_to_str, format_triple,
)
from trustgraph.schema import Term, Triple, IRI, LITERAL
from trustgraph.base import PromptResult


def _iri(v):
    return Term(type=IRI, iri=v)


def _lit(v, language=""):
    return Term(type=LITERAL, value=v, language=language)


class TestTermToStr:

    def test_iri(self):
        assert term_to_str(_iri("http://example.com/a")) == \
            "http://example.com/a"

    def test_plain_literal(self):
        assert term_to_str(_lit("Paris")) == "Paris"

    def test_literal_keeps_language_tag(self):
        assert term_to_str(_lit("Paris", language="fr")) == "Paris@fr"

    def test_none(self):
        assert term_to_str(None) == ""

    def test_format_triple_with_language_tag(self):
        t = Triple(
            s=_iri("http://example.com/paris"),
            p=_iri("http://www.w3.org/2000/01/rdf-schema#label"),
            o=_lit("Paris", language="en"),
        )
        assert format_triple(t) == (
            "http://example.com/paris "
            "http://www.w3.org/2000/01/rdf-schema#label Paris@en"
        )


class TestGraphDiffRagQuery:

    @pytest.mark.asyncio
    async def test_language_change_is_visible_to_llm(self):
        """A literal whose language tag changed must not render as the
        same triple on both the added and removed side."""

        s = _iri("http://example.com/paris")
        p = _iri("http://www.w3.org/2000/01/rdf-schema#label")

        triples_client = AsyncMock()
        triples_client.diff.return_value = (
            [Triple(s=s, p=p, o=_lit("Paris", language="fr"))],
            [Triple(s=s, p=p, o=_lit("Paris", language="en"))],
        )

        prompt_client = AsyncMock()
        prompt_client.prompt.return_value = PromptResult(
            response_type="text", text="The label language changed.",
        )

        rag = GraphDiffRag(
            triples_client=triples_client,
            prompt_client=prompt_client,
        )

        answer, usage, added_count, removed_count = await rag.query(
            query="What changed?", named_graph="urn:g", v1="1", v2="2",
        )

        variables = prompt_client.prompt.call_args.kwargs["variables"]
        assert variables["added"] == [{
            "s": "http://example.com/paris",
            "p": "http://www.w3.org/2000/01/rdf-schema#label",
            "o": "Paris@fr",
        }]
        assert variables["removed"] == [{
            "s": "http://example.com/paris",
            "p": "http://www.w3.org/2000/01/rdf-schema#label",
            "o": "Paris@en",
        }]
        assert added_count == 1
        assert removed_count == 1
