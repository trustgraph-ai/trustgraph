"""
Tests for SparqlQueryHandler — input buffering via on_input,
streaming SELECT output via on_inputs_complete, and single-shot
ASK / CONSTRUCT / DESCRIBE paths.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock
from dataclasses import dataclass, field

from trustgraph.execution.action_worker.retrieval import SparqlQueryHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError
from trustgraph.schema.triples import (
    SparqlQueryResponse, SparqlBinding,
)
from trustgraph.schema.core.primitives import Term, Triple, IRI, LITERAL


def make_term(type, iri="", value=""):
    return Term(type=type, iri=iri, value=value)


def make_select_responses(variables, bindings_batches):
    """Build a list of SparqlQueryResponse for SELECT streaming."""
    responses = []
    for i, batch in enumerate(bindings_batches):
        is_final = (i == len(bindings_batches) - 1)
        bindings = [
            SparqlBinding(values=row) for row in batch
        ]
        responses.append(SparqlQueryResponse(
            query_type="select",
            variables=variables,
            bindings=bindings,
            is_final=is_final,
        ))
    return responses


def make_invocation(handler, sender=None, sparql_responses=None):

    if sparql_responses is None:
        sparql_responses = [
            SparqlQueryResponse(
                query_type="ask",
                ask_result=True,
                is_final=True,
            )
        ]

    async def fake_query(query, collection="default", limit=10000,
                         timeout=300):
        return sparql_responses[0]

    async def fake_query_stream(query, collection="default",
                                limit=10000, batch_size=20,
                                timeout=300, batch_callback=None):
        for resp in sparql_responses:
            if batch_callback:
                await batch_callback(resp, resp.is_final)

    sparql_client = MagicMock()
    sparql_client.query = AsyncMock(side_effect=fake_query)
    sparql_client.query_stream = AsyncMock(
        side_effect=fake_query_stream,
    )

    def flow_fn(name):
        if name == "sparql-request":
            return sparql_client
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports={**handler.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )


class TestSparqlQueryHandler:

    def test_has_expected_ports(self):
        h = SparqlQueryHandler()
        assert "query" in h.inputs
        assert "variables" in h.inputs
        assert "collection" in h.inputs
        assert "limit" in h.inputs
        assert "result" in h.outputs

    @pytest.mark.asyncio
    async def test_ask_query(self):
        h = SparqlQueryHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender, sparql_responses=[
            SparqlQueryResponse(
                query_type="ask",
                ask_result=True,
                is_final=True,
            ),
        ])

        await h.on_input(inv, "query", {"text": "ASK { ?s ?p ?o }"}, True)
        await h.on_inputs_complete(inv)

        data_calls = [
            c for c in sender.call_args_list
            if not (c[0][0].artifacts and '"explain"' in c[0][0].artifacts)
        ]
        assert len(data_calls) == 1

        resp = data_calls[0][0][0]
        assert resp.is_final is True
        artifacts = json.loads(resp.artifacts)
        result = artifacts["result"]["artifact"]
        assert result["text"] == "yes"

    @pytest.mark.asyncio
    async def test_construct_query(self):
        h = SparqlQueryHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender, sparql_responses=[
            SparqlQueryResponse(
                query_type="construct",
                triples=[
                    Triple(
                        s=make_term(IRI, iri="http://example.org/s"),
                        p=make_term(IRI, iri="http://example.org/p"),
                        o=make_term(LITERAL, value="hello"),
                    ),
                ],
                is_final=True,
            ),
        ])

        await h.on_input(
            inv, "query",
            {"text": "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }"},
            True,
        )
        await h.on_inputs_complete(inv)

        data_calls = [
            c for c in sender.call_args_list
            if not (c[0][0].artifacts and '"explain"' in c[0][0].artifacts)
        ]
        assert len(data_calls) == 1

        resp = data_calls[0][0][0]
        assert resp.is_final is True
        artifacts = json.loads(resp.artifacts)
        result = artifacts["result"]["artifact"]
        graph = result["graph"]
        assert len(graph) >= 1
        node = graph[0]
        assert node["@id"] == "http://example.org/s"
        assert "http://example.org/p" in node

    @pytest.mark.asyncio
    async def test_select_streams_batches(self):
        h = SparqlQueryHandler()
        sender = AsyncMock()

        v1 = make_term(IRI, iri="http://example.org/a")
        v2 = make_term(LITERAL, value="hello")
        v3 = make_term(IRI, iri="http://example.org/b")
        v4 = make_term(LITERAL, value="world")

        responses = make_select_responses(
            ["x", "y"],
            [
                [[v1, v2]],
                [[v3, v4]],
            ],
        )

        inv = make_invocation(h, sender=sender, sparql_responses=responses)

        await h.on_input(
            inv, "query", {"text": "SELECT ?x ?y WHERE { ?x ?p ?y }"},
            True,
        )
        await h.on_inputs_complete(inv)

        data_calls = [
            c for c in sender.call_args_list
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]
        non_final = [c for c in data_calls if not c[0][0].is_final]
        final = [c for c in data_calls if c[0][0].is_final]

        assert len(non_final) == 1
        assert len(final) == 1

        first = json.loads(non_final[0][0][0].artifacts)
        assert first["result"]["artifact"]["rows"][0]["x"] == (
            "http://example.org/a"
        )

        last = json.loads(final[0][0][0].artifacts)
        assert last["result"]["artifact"]["rows"][0]["y"] == "world"

    @pytest.mark.asyncio
    async def test_select_uses_query_stream(self):
        h = SparqlQueryHandler()

        responses = make_select_responses(["x"], [
            [[make_term(LITERAL, value="a")]],
        ])

        inv = make_invocation(h, sparql_responses=responses)

        await h.on_input(
            inv, "query", {"text": "SELECT ?x WHERE { ?x ?p ?o }"},
            True,
        )
        await h.on_inputs_complete(inv)

        sparql = inv.flow("sparql-request")
        sparql.query_stream.assert_called_once()

    @pytest.mark.asyncio
    async def test_variable_substitution(self):
        h = SparqlQueryHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender, sparql_responses=[
            SparqlQueryResponse(
                query_type="ask",
                ask_result=False,
                is_final=True,
            ),
        ])

        variables = {
            "entity": {"type": "iri", "value": "http://example.org/x"},
        }

        await h.on_input(
            inv, "query",
            {"text": "ASK { $entity ?p ?o }"},
            True,
        )
        await h.on_input(
            inv, "variables",
            {"text": json.dumps(variables)},
            True,
        )
        await h.on_inputs_complete(inv)

        sparql = inv.flow("sparql-request")
        call_kwargs = sparql.query_stream.call_args
        query = call_kwargs[1].get("query", call_kwargs[0][0]
                                   if call_kwargs[0] else "")
        assert "<http://example.org/x>" in query

    @pytest.mark.asyncio
    async def test_collection_and_limit_passed(self):
        h = SparqlQueryHandler()
        inv = make_invocation(h, sparql_responses=[
            SparqlQueryResponse(
                query_type="ask",
                ask_result=True,
                is_final=True,
            ),
        ])

        await h.on_input(inv, "query", {"text": "ASK {}"}, True)
        await h.on_input(inv, "collection", {"text": "my-col"}, True)
        await h.on_input(inv, "limit", {"text": "500"}, True)
        await h.on_inputs_complete(inv)

        sparql = inv.flow("sparql-request")
        call_kwargs = sparql.query_stream.call_args[1]
        assert call_kwargs["collection"] == "my-col"
        assert call_kwargs["limit"] == 500

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = SparqlQueryHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_on_input_does_not_trigger_processing(self):
        h = SparqlQueryHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(inv, "query", {"text": "ASK {}"}, True)

        sparql = inv.flow("sparql-request")
        sparql.query.assert_not_called()
        sparql.query_stream.assert_not_called()

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = SparqlQueryHandler()
        inv = make_invocation(h)

        await h.on_input(inv, "query", {"text": "ASK {}"}, True)
        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed_after_ask(self):
        h = SparqlQueryHandler()
        inv = make_invocation(h, sender=AsyncMock(), sparql_responses=[
            SparqlQueryResponse(
                query_type="ask",
                ask_result=True,
                is_final=True,
            ),
        ])

        await h.on_input(inv, "query", {"text": "ASK {}"}, True)
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("result", False) is True


class TestSparqlVariableFormatting:

    def test_iri(self):
        result = SparqlQueryHandler._format_sparql_value(
            {"type": "iri", "value": "http://example.org/x"}
        )
        assert result == "<http://example.org/x>"

    def test_literal(self):
        result = SparqlQueryHandler._format_sparql_value(
            {"type": "literal", "value": "hello"}
        )
        assert result == '"hello"'

    def test_literal_with_language(self):
        result = SparqlQueryHandler._format_sparql_value(
            {"type": "literal", "value": "hello", "language": "en"}
        )
        assert result == '"hello"@en'

    def test_literal_with_datatype(self):
        result = SparqlQueryHandler._format_sparql_value({
            "type": "literal",
            "value": "42",
            "datatype": "http://www.w3.org/2001/XMLSchema#integer",
        })
        assert result == (
            '"42"^^<http://www.w3.org/2001/XMLSchema#integer>'
        )

    def test_bare_string_raises(self):
        with pytest.raises(HandlerError, match="typed object"):
            SparqlQueryHandler._format_sparql_value("http://example.org")

    def test_unknown_type_raises(self):
        with pytest.raises(HandlerError, match="'iri' or 'literal'"):
            SparqlQueryHandler._format_sparql_value(
                {"type": "bnode", "value": "b1"}
            )
