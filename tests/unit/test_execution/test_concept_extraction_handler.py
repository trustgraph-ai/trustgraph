"""
Tests for ConceptExtractionHandler — BufferingActionHandler subclass,
single service call returning a keywords list.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.retrieval import (
    ConceptExtractionHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None, service_mock=None):
    def flow_fn(name):
        if service_mock and name == "concept-extraction-request":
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


class TestConceptExtractionHandler:

    def test_has_expected_ports(self):
        h = ConceptExtractionHandler()
        assert "query" in h.inputs
        assert "keywords" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_extraction(self):
        h = ConceptExtractionHandler()
        sender = AsyncMock()

        service = MagicMock()
        service.extract = AsyncMock(
            return_value=["ukraine", "conflict", "nato"],
        )

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "query", {"text": "Tell me about Ukraine"}, True,
        )
        await h.on_inputs_complete(inv)

        service.extract.assert_awaited_once()
        call_kwargs = service.extract.call_args
        assert call_kwargs[0][0] == "Tell me about Ukraine"

        calls = sender.call_args_list
        assert len(calls) >= 1

        found = False
        for c in calls:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "keywords" in arts:
                    artifact = arts["keywords"]["artifact"]
                    assert artifact["keywords"] == [
                        "ukraine", "conflict", "nato",
                    ]
                    assert artifact["query"] == "Tell me about Ukraine"
                    found = True
        assert found

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = ConceptExtractionHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = ConceptExtractionHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "query", {"text": "test"}, True,
        )

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = ConceptExtractionHandler()
        sender = AsyncMock()

        service = MagicMock()
        service.extract = AsyncMock(return_value=["a", "b"])

        inv = make_invocation(h, sender=sender, service_mock=service)

        await h.on_input(
            inv, "query", {"text": "test query"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("keywords", False) is True
