"""
Tests for DocumentRagQueryHandler — input buffering via on_input,
single text response from document RAG service.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.retrieval import (
    DocumentRagQueryHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None, service_mock=None):

    def flow_fn(name):
        if service_mock and name == "document-rag-request":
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


def make_rag_mock(response_text="This is the answer."):
    mock = MagicMock()
    mock.rag = AsyncMock(return_value=response_text)
    return mock


class TestDocumentRagQueryHandler:

    def test_has_expected_ports(self):
        h = DocumentRagQueryHandler()
        assert "query" in h.inputs
        assert "collection" in h.inputs
        assert "doc-limit" in h.inputs
        assert "fetch-limit" in h.inputs
        assert "response" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_query(self):
        h = DocumentRagQueryHandler()
        sender = AsyncMock()
        rag_mock = make_rag_mock("The document says X.")
        inv = make_invocation(h, sender=sender, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "What does it say?"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        found = False
        for c in calls:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "response" in arts:
                    artifact = arts["response"]["artifact"]
                    assert artifact["text"] == "The document says X."
                    found = True
        assert found
        assert inv._output_closed.get("response", False) is True

    @pytest.mark.asyncio
    async def test_default_params(self):
        h = DocumentRagQueryHandler()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = rag_mock.rag.call_args[1]
        assert call_kwargs["collection"] == "default"
        assert call_kwargs["doc_limit"] == 0
        assert call_kwargs["fetch_limit"] == 0

    @pytest.mark.asyncio
    async def test_custom_params(self):
        h = DocumentRagQueryHandler()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_input(
            inv, "collection", {"text": "docs-col"}, True,
        )
        await h.on_input(
            inv, "doc-limit", {"text": "5"}, True,
        )
        await h.on_input(
            inv, "fetch-limit", {"text": "20"}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = rag_mock.rag.call_args[1]
        assert call_kwargs["query"] == "question"
        assert call_kwargs["collection"] == "docs-col"
        assert call_kwargs["doc_limit"] == 5
        assert call_kwargs["fetch_limit"] == 20

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = DocumentRagQueryHandler()
        inv = make_invocation(h, service_mock=make_rag_mock())

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = DocumentRagQueryHandler()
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
        h = DocumentRagQueryHandler()
        sender = AsyncMock()
        rag_mock = make_rag_mock()
        inv = make_invocation(h, sender=sender, service_mock=rag_mock)

        await h.on_input(
            inv, "query", {"text": "question"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("response", False) is True
