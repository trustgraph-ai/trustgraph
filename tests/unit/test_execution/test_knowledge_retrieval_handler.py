"""
Tests for KnowledgeRetrievalHandler — ActionHandler with manual buffering,
calls knowledge-retrieval service, batch-streams triples output.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.retrieval import (
    KnowledgeRetrievalHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


class FakeEdge:
    def __init__(self, s, p, o, s_label="", p_label="", o_label="",
                 score=0.9, concept=""):
        self.s = s
        self.p = p
        self.o = o
        self.s_label = s_label
        self.p_label = p_label
        self.o_label = o_label
        self.score = score
        self.concept = concept


class FakeRetrievalResponse:
    def __init__(self, edges=None, seed_entities=None):
        self.edges = edges or []
        self.seed_entities = seed_entities or []


def make_invocation(handler, sender=None, service_mock=None):
    def flow_fn(name):
        if service_mock and name == "knowledge-retrieval-request":
            return service_mock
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


def make_edges(n):
    return [
        FakeEdge(
            s=f"http://ex.org/s{i}",
            p=f"http://ex.org/p{i}",
            o=f"http://ex.org/o{i}",
            s_label=f"S{i}",
            p_label=f"P{i}",
            o_label=f"O{i}",
            score=0.9 - i * 0.01,
            concept=f"concept{i}",
        )
        for i in range(n)
    ]


class TestKnowledgeRetrievalHandler:

    def test_has_expected_ports(self):
        h = KnowledgeRetrievalHandler()
        assert "keywords" in h.inputs
        assert "concepts" in h.inputs
        assert "entities" in h.inputs
        assert "collection" in h.inputs
        assert "subgraph" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_retrieval_with_keywords(self):
        h = KnowledgeRetrievalHandler()
        sender = AsyncMock()

        edges = make_edges(3)
        service = MagicMock()
        service.retrieve = AsyncMock(
            return_value=FakeRetrievalResponse(edges=edges),
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "keywords",
            {"keywords": ["ukraine", "conflict"], "query": "test"},
            True,
        )
        await h.on_inputs_complete(inv)

        service.retrieve.assert_awaited_once()
        call_kwargs = service.retrieve.call_args[1]
        assert call_kwargs["concepts"] == ["ukraine", "conflict"]

        all_nodes = []
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "subgraph" in arts:
                    artifact = arts["subgraph"]["artifact"]
                    if artifact and artifact.get("graph"):
                        all_nodes.extend(artifact["graph"])

        assert len(all_nodes) > 0
        node_ids = {n.get("@id") for n in all_nodes if "@id" in n}
        assert "http://ex.org/s0" in node_ids
        assert "http://ex.org/p0" in node_ids
        assert "http://ex.org/o0" in node_ids

    @pytest.mark.asyncio
    async def test_concepts_from_text(self):
        h = KnowledgeRetrievalHandler()
        sender = AsyncMock()

        service = MagicMock()
        service.retrieve = AsyncMock(
            return_value=FakeRetrievalResponse(edges=make_edges(1)),
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "concepts", {"text": "ukraine, conflict"}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = service.retrieve.call_args[1]
        assert call_kwargs["concepts"] == ["ukraine", "conflict"]

    @pytest.mark.asyncio
    async def test_entities_from_text(self):
        h = KnowledgeRetrievalHandler()
        sender = AsyncMock()

        service = MagicMock()
        service.retrieve = AsyncMock(
            return_value=FakeRetrievalResponse(edges=make_edges(1)),
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "entities",
            {"text": "http://ex.org/a, http://ex.org/b"},
            True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = service.retrieve.call_args[1]
        assert call_kwargs["entities"] == [
            "http://ex.org/a", "http://ex.org/b",
        ]

    @pytest.mark.asyncio
    async def test_missing_concepts_and_entities_raises(self):
        h = KnowledgeRetrievalHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="at least one"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_batched_output_streaming(self):
        h = KnowledgeRetrievalHandler()
        h.BATCH_SIZE = 2
        sender = AsyncMock()

        service = MagicMock()
        service.retrieve = AsyncMock(
            return_value=FakeRetrievalResponse(edges=make_edges(5)),
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "concepts", {"text": "test"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        data_sends = [
            c for c in calls
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]

        assert len(data_sends) == 3
        assert inv._output_closed.get("subgraph", False) is True

        first_graph = json.loads(
            data_sends[0][0][0].artifacts
        )["subgraph"]["artifact"]["graph"]
        assert len(first_graph) > 0

        last_graph = json.loads(
            data_sends[2][0][0].artifacts
        )["subgraph"]["artifact"]["graph"]
        assert len(last_graph) > 0

    @pytest.mark.asyncio
    async def test_optional_params_passed(self):
        h = KnowledgeRetrievalHandler()
        sender = AsyncMock()

        service = MagicMock()
        service.retrieve = AsyncMock(
            return_value=FakeRetrievalResponse(edges=[]),
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "concepts", {"text": "test"}, True,
        )
        await h.on_input(
            inv, "collection", {"text": "my-col"}, True,
        )
        await h.on_input(
            inv, "entity-limit", {"text": "100"}, True,
        )
        await h.on_input(
            inv, "languages", {"text": "en, fr"}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = service.retrieve.call_args[1]
        assert call_kwargs["collection"] == "my-col"
        assert call_kwargs["entity_limit"] == 100
        assert call_kwargs["languages"] == ["en", "fr"]

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = KnowledgeRetrievalHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "concepts", {"text": "test"}, True,
        )

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = KnowledgeRetrievalHandler()
        sender = AsyncMock()

        service = MagicMock()
        service.retrieve = AsyncMock(
            return_value=FakeRetrievalResponse(edges=make_edges(2)),
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "concepts", {"text": "test"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("subgraph", False) is True
