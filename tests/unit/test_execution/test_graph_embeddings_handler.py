"""
Tests for GraphEmbeddingsQueryHandler — BufferingActionHandler subclass,
two sequential service calls (embeddings then graph-embeddings query).
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.retrieval import (
    GraphEmbeddingsQueryHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError
from trustgraph.knowledge import Uri


class FakeEntityMatch:
    def __init__(self, entity, score=0.9, rdf_type=None, attributes=None):
        self.entity = entity
        self.score = score
        self.rdf_type = rdf_type or []
        self.attributes = attributes or {}


def make_invocation(handler, sender=None,
                    embeddings_mock=None, graph_embeddings_mock=None):
    def flow_fn(name):
        if name == "embeddings-request" and embeddings_mock:
            return embeddings_mock
        if name == "graph-embeddings-request" and graph_embeddings_mock:
            return graph_embeddings_mock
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


def make_standard_mocks(entities=None):
    embeddings = MagicMock()
    embeddings.embed = AsyncMock(return_value=[[0.1, 0.2, 0.3]])

    if entities is None:
        entities = [
            FakeEntityMatch(
                entity=Uri("http://ex.org/person1"),
                score=0.95,
                rdf_type=["Person"],
                attributes={"name": "Alice"},
            ),
            FakeEntityMatch(
                entity=Uri("http://ex.org/person2"),
                score=0.85,
                rdf_type=["Person"],
                attributes={"name": "Bob"},
            ),
        ]

    graph_embeddings = MagicMock()
    graph_embeddings.query = AsyncMock(return_value=entities)

    return embeddings, graph_embeddings


class TestGraphEmbeddingsQueryHandler:

    def test_has_expected_ports(self):
        h = GraphEmbeddingsQueryHandler()
        assert "query" in h.inputs
        assert "limit" in h.inputs
        assert "collection" in h.inputs
        assert "rdf-type" in h.inputs
        assert "attributes" in h.inputs
        assert "entities" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_query(self):
        h = GraphEmbeddingsQueryHandler()
        sender = AsyncMock()
        emb, ge = make_standard_mocks()

        inv = make_invocation(
            h, sender=sender,
            embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        await h.on_input(
            inv, "query", {"text": "find people"}, True,
        )
        await h.on_inputs_complete(inv)

        emb.embed.assert_awaited_once_with(["find people"], timeout=300)
        ge.query.assert_awaited_once()
        ge_kwargs = ge.query.call_args[1]
        assert ge_kwargs["vector"] == [0.1, 0.2, 0.3]
        assert ge_kwargs["limit"] == 20
        assert ge_kwargs["collection"] == "default"

        found = False
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "entities" in arts:
                    artifact = arts["entities"]["artifact"]
                    assert len(artifact["entities"]) == 2
                    assert artifact["entities"][0]["entity"] == (
                        "http://ex.org/person1"
                    )
                    assert artifact["entities"][0]["score"] == 0.95
                    assert artifact["query"] == "find people"
                    found = True
        assert found

    @pytest.mark.asyncio
    async def test_no_vectors_raises(self):
        h = GraphEmbeddingsQueryHandler()

        emb = MagicMock()
        emb.embed = AsyncMock(return_value=[])
        ge = MagicMock()

        inv = make_invocation(
            h, embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        await h.on_input(
            inv, "query", {"text": "test"}, True,
        )

        with pytest.raises(HandlerError, match="no vectors"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_custom_limit_and_collection(self):
        h = GraphEmbeddingsQueryHandler()
        sender = AsyncMock()
        emb, ge = make_standard_mocks()

        inv = make_invocation(
            h, sender=sender,
            embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        await h.on_input(
            inv, "query", {"text": "test"}, True,
        )
        await h.on_input(
            inv, "limit", {"text": "50"}, True,
        )
        await h.on_input(
            inv, "collection", {"text": "my-col"}, True,
        )
        await h.on_inputs_complete(inv)

        ge_kwargs = ge.query.call_args[1]
        assert ge_kwargs["limit"] == 50
        assert ge_kwargs["collection"] == "my-col"

    @pytest.mark.asyncio
    async def test_rdf_type_and_attributes(self):
        h = GraphEmbeddingsQueryHandler()
        sender = AsyncMock()
        emb, ge = make_standard_mocks()

        inv = make_invocation(
            h, sender=sender,
            embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        await h.on_input(
            inv, "query", {"text": "test"}, True,
        )
        await h.on_input(
            inv, "rdf-type", {"text": "Person"}, True,
        )
        await h.on_input(
            inv, "attributes",
            {"text": '{"org": "ACME"}'},
            True,
        )
        await h.on_inputs_complete(inv)

        ge_kwargs = ge.query.call_args[1]
        assert ge_kwargs["rdf_type"] == "Person"
        assert ge_kwargs["attributes"] == {"org": "ACME"}

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = GraphEmbeddingsQueryHandler()
        emb, ge = make_standard_mocks()
        inv = make_invocation(
            h, embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = GraphEmbeddingsQueryHandler()
        emb, ge = make_standard_mocks()
        inv = make_invocation(
            h, embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        await h.on_input(
            inv, "query", {"text": "test"}, True,
        )

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = GraphEmbeddingsQueryHandler()
        sender = AsyncMock()
        emb, ge = make_standard_mocks()

        inv = make_invocation(
            h, sender=sender,
            embeddings_mock=emb, graph_embeddings_mock=ge,
        )

        await h.on_input(
            inv, "query", {"text": "test"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("entities", False) is True
