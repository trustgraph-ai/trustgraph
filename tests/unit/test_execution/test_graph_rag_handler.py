"""
Tests for GraphRagQueryHandler — input buffering via on_input,
streaming text chunks from graph RAG service via chunk_callback.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.retrieval import (
    GraphRagQueryHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None, service_mock=None):

    def flow_fn(name):
        if service_mock and name == "graph-rag-request":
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


def make_rag_mock(chunks=None):
    if chunks is None:
        chunks = [("Hello ", False), ("world", False), ("!", True)]

    async def fake_rag(**kwargs):
        cb = kwargs.get("chunk_callback")
        if cb:
            for text, eos in chunks:
                await cb(text, eos)
        return "".join(text for text, _ in chunks)

    mock = MagicMock()
    mock.rag = AsyncMock(side_effect=fake_rag)
    return mock


class TestGraphRagQueryHandler:

    def test_has_expected_ports(self):
        h = GraphRagQueryHandler()
        assert "query" in h.inputs
        assert "collection" in h.inputs
        assert "entity-limit" in h.inputs
        assert "triple-limit" in h.inputs
        assert "max-subgraph-size" in h.inputs
        assert "max-path-length" in h.inputs
        assert "edge-score-limit" in h.inputs
        assert "edge-limit" in h.inputs
        assert "max-reranker-input" in h.inputs
        assert "grounding-seeds" in h.inputs
        assert "graph-seeds" in h.inputs
        assert "languages" in h.inputs
        assert "traversal-instructions" in h.inputs
        assert "graph" in h.inputs
        assert "response" in h.outputs

    @pytest.mark.asyncio
    async def test_streams_text_chunks(self):
        h = GraphRagQueryHandler()
        sender = AsyncMock()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, sender=sender, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "What is TrustGraph?"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        texts = []
        finals = []
        for c in calls:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "response" in arts:
                    artifact = arts["response"]["artifact"]
                    if artifact and "text" in artifact:
                        texts.append(artifact["text"])
                        finals.append(resp.is_final)

        assert texts == ["Hello ", "world", "!"]
        assert finals == [False, False, True]

    @pytest.mark.asyncio
    async def test_single_chunk(self):
        h = GraphRagQueryHandler()
        sender = AsyncMock()
        rag_mock = make_rag_mock(
            chunks=[("Complete answer.", True)],
        )
        inv = make_invocation(h, sender=sender, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        has_final = False
        for c in calls:
            resp = c[0][0]
            if resp.artifacts and resp.is_final:
                arts = json.loads(resp.artifacts)
                if "response" in arts:
                    artifact = arts["response"]["artifact"]
                    assert artifact["text"] == "Complete answer."
                    has_final = True
        assert has_final

    @pytest.mark.asyncio
    async def test_passes_params_to_service(self):
        h = GraphRagQueryHandler()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_input(
            inv, "collection", {"text": "my-col"}, True,
        )
        await h.on_input(
            inv, "entity-limit", {"text": "100"}, True,
        )
        await h.on_input(
            inv, "triple-limit", {"text": "50"}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = rag_mock.rag.call_args[1]
        assert call_kwargs["query"] == "question"
        assert call_kwargs["collection"] == "my-col"
        assert call_kwargs["entity_limit"] == 100
        assert call_kwargs["triple_limit"] == 50

    @pytest.mark.asyncio
    async def test_traversal_instructions_parsed(self):
        h = GraphRagQueryHandler()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, service_mock=rag_mock)

        instructions = json.dumps([
            {"types": ["Person"], "relationships": ["knows"]},
        ])

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_input(
            inv, "traversal-instructions", {"text": instructions}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = rag_mock.rag.call_args[1]
        ti = call_kwargs["traversal_instructions"]
        assert len(ti) == 1
        assert ti[0].types == ["Person"]
        assert ti[0].relationships == ["knows"]

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = GraphRagQueryHandler()
        inv = make_invocation(h, service_mock=make_rag_mock())

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = GraphRagQueryHandler()
        inv = make_invocation(h, service_mock=make_rag_mock())

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = GraphRagQueryHandler()
        sender = AsyncMock()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, sender=sender, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("response", False) is True

    @pytest.mark.asyncio
    async def test_empty_chunk_at_end_of_stream(self):
        """When the last chunk has no text but end_of_stream=True."""
        h = GraphRagQueryHandler()
        sender = AsyncMock()
        rag_mock = make_rag_mock(
            chunks=[("text", False), ("", True)],
        )
        inv = make_invocation(h, sender=sender, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        final_calls = [c for c in calls if c[0][0].is_final]
        assert len(final_calls) >= 1
        assert inv._output_closed.get("response", False) is True
