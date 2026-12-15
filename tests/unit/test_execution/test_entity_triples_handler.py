"""
Tests for EntityTriplesQueryHandler — input buffering via on_input,
streaming triples output via on_inputs_complete, deduplication
across multiple entity queries.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.retrieval import (
    EntityTriplesQueryHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError
from trustgraph.knowledge import Uri, Literal


class FakeTriple:
    def __init__(self, s, p, o, g=None):
        self.s = s
        self.p = p
        self.o = o
        self.g = g


def make_invocation(handler, sender=None, query_batches=None):

    if query_batches is None:
        query_batches = [
            [
                FakeTriple(
                    Uri("http://ex.org/a"),
                    Uri("http://ex.org/rel"),
                    Literal("hello"),
                ),
            ],
        ]

    call_count = 0

    async def fake_query_stream(s=None, p=None, o=None, limit=50,
                                collection="default", g=None,
                                timeout=300, batch_callback=None):
        nonlocal call_count
        idx = min(call_count, len(query_batches) - 1)
        call_count += 1
        batches = query_batches[idx] if isinstance(
            query_batches[idx], list
        ) and query_batches[idx] and isinstance(
            query_batches[idx][0], list
        ) else [query_batches[idx]]

        for i, batch in enumerate(batches):
            is_final = (i == len(batches) - 1)
            if batch_callback:
                await batch_callback(batch, is_final)

    triples_client = MagicMock()
    triples_client.query_stream = AsyncMock(
        side_effect=fake_query_stream,
    )

    def flow_fn(name):
        if name == "triples-request":
            return triples_client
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


class TestEntityTriplesQueryHandler:

    def test_has_expected_ports(self):
        h = EntityTriplesQueryHandler()
        assert "entity" in h.inputs
        assert "entities" in h.inputs
        assert "entity-list" in h.inputs
        assert "subgraph" in h.outputs

    @pytest.mark.asyncio
    async def test_streams_triples_for_single_entity(self):
        h = EntityTriplesQueryHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        assert len(calls) >= 1

        has_triples = False
        for c in calls:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "subgraph" in arts:
                    artifact = arts["subgraph"]["artifact"]
                    if artifact and artifact.get("graph"):
                        has_triples = True
        assert has_triples

    @pytest.mark.asyncio
    async def test_entity_from_text_input(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_inputs_complete(inv)

        triples_client = inv.flow("triples-request")
        assert triples_client.query_stream.call_count >= 1

    @pytest.mark.asyncio
    async def test_entities_from_comma_separated(self):
        h = EntityTriplesQueryHandler()

        batches = [
            [FakeTriple(
                Uri("http://ex.org/a"), Uri("http://ex.org/p"),
                Literal("x"),
            )],
            [FakeTriple(
                Uri("http://ex.org/b"), Uri("http://ex.org/p"),
                Literal("y"),
            )],
        ]

        inv = make_invocation(h, query_batches=batches)

        await h.on_input(
            inv, "entities",
            {"text": "http://ex.org/a,http://ex.org/b"},
            True,
        )
        await h.on_input(
            inv, "direction", {"text": "outbound"}, True,
        )
        await h.on_inputs_complete(inv)

        triples_client = inv.flow("triples-request")
        assert triples_client.query_stream.call_count == 2

    @pytest.mark.asyncio
    async def test_direction_both_queries_outbound_and_inbound(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_input(
            inv, "direction", {"text": "both"}, True,
        )
        await h.on_inputs_complete(inv)

        triples_client = inv.flow("triples-request")
        assert triples_client.query_stream.call_count == 2

        first_call = triples_client.query_stream.call_args_list[0]
        assert first_call[1].get("s") == "http://ex.org/a"

        second_call = triples_client.query_stream.call_args_list[1]
        assert second_call[1].get("o") == "http://ex.org/a"

    @pytest.mark.asyncio
    async def test_direction_outbound_only(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_input(
            inv, "direction", {"text": "outbound"}, True,
        )
        await h.on_inputs_complete(inv)

        triples_client = inv.flow("triples-request")
        assert triples_client.query_stream.call_count == 1
        assert triples_client.query_stream.call_args[1].get("s") == (
            "http://ex.org/a"
        )

    @pytest.mark.asyncio
    async def test_deduplicates_across_queries(self):
        h = EntityTriplesQueryHandler()
        sender = AsyncMock()

        same_triple = FakeTriple(
            Uri("http://ex.org/a"), Uri("http://ex.org/p"),
            Literal("val"),
        )
        batches = [
            [same_triple],
            [same_triple],
        ]

        inv = make_invocation(h, sender=sender, query_batches=batches)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_inputs_complete(inv)

        all_nodes = []
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "subgraph" in arts:
                    artifact = arts["subgraph"]["artifact"]
                    if artifact and artifact.get("graph"):
                        all_nodes.extend(artifact["graph"])

        assert len(all_nodes) == 1

    @pytest.mark.asyncio
    async def test_no_seed_entities_in_output(self):
        h = EntityTriplesQueryHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "subgraph" in arts:
                    artifact = arts["subgraph"]["artifact"]
                    if artifact:
                        assert "seed_entities" not in artifact

    @pytest.mark.asyncio
    async def test_missing_entity_raises(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="at least one"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_collection_and_limit_passed(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_input(
            inv, "collection", {"text": "my-col"}, True,
        )
        await h.on_input(inv, "limit", {"text": "200"}, True)
        await h.on_input(
            inv, "direction", {"text": "outbound"}, True,
        )
        await h.on_inputs_complete(inv)

        triples_client = inv.flow("triples-request")
        call_kwargs = triples_client.query_stream.call_args[1]
        assert call_kwargs["collection"] == "my-col"
        assert call_kwargs["limit"] == 200

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = EntityTriplesQueryHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(
            inv, "entity", {"text": "http://ex.org/a"}, True,
        )
        await h.on_input(
            inv, "direction", {"text": "outbound"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("subgraph", False) is True
