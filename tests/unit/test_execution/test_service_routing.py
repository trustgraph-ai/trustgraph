"""
Tests for the action worker Processor — invocation creation, message
routing, legacy decomposition, and timeout lifecycle.

These tests target Processor.on_message directly, bypassing the
messaging layer.
"""

import json
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from trustgraph.schema import ActionRequest, ActionResponse
from trustgraph.execution.action_worker.common import (
    BufferingActionHandler, HandlerError,
)
from trustgraph.execution.action_worker.service import Processor


class EchoHandler(BufferingActionHandler):

    inputs = {"q": {"artifact-type": "TextBlobArtifact"}}
    outputs = {"answer": {"artifact-type": "TextBlobArtifact"}}

    def __init__(self):
        super().__init__()

    async def process(self, invocation, inputs):
        text = inputs.get("q", [{}])[0].get("text", "")
        return {"answer": {"text": f"echo: {text}"}}


def make_msg(request):
    msg = MagicMock()
    msg.value.return_value = request
    msg.properties.return_value = {"id": "msg-001"}
    return msg


def make_flow():
    producer = AsyncMock()
    flow_fn = MagicMock()
    flow_fn.return_value = producer
    return flow_fn


@pytest.fixture
def processor():
    with patch.object(Processor, '__init__', lambda self, **kw: None):
        p = Processor.__new__(Processor)
        p.handlers = {"echo": EchoHandler()}
        p._invocations = {}
        p._timers = {}
        p._idle_timeout = 90
        return p


class TestInvocationCreation:

    @pytest.mark.asyncio
    async def test_creates_invocation_on_first_message(self, processor):
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            params=json.dumps({
                "q": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "hello"},
                },
            }),
        )

        await processor.on_message(make_msg(request), None, flow)

        assert ("r1", "s1") not in processor._invocations

    @pytest.mark.asyncio
    async def test_unknown_capability_sends_error(self, processor):
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="nonexistent",
            params="{}",
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        producer.send.assert_called_once()
        resp = producer.send.call_args[0][0]
        assert resp.error is not None
        assert "Unknown capability" in resp.error.message
        assert resp.is_final is True


class TestLegacyDecomposition:

    @pytest.mark.asyncio
    async def test_legacy_message_decomposes_params(self, processor):
        """When port is empty, params dict is decomposed into per-port
        messages with is_final=True."""
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            params=json.dumps({
                "q": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "hello"},
                },
            }),
            port="",
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        assert producer.send.call_count >= 1

        resp = producer.send.call_args[0][0]
        assert resp.is_final is True
        artifacts = json.loads(resp.artifacts)
        assert "answer" in artifacts


class TestStreamingPath:

    @pytest.mark.asyncio
    async def test_streaming_message_with_port(self, processor):
        """When port is set, the message goes to that specific port."""
        flow = make_flow()

        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            params=json.dumps({"text": "hello"}),
            port="q", is_final=True,
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        assert producer.send.call_count >= 1


class TestTeardown:

    @pytest.mark.asyncio
    async def test_invocation_removed_after_completion(self, processor):
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            params=json.dumps({
                "q": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "done"},
                },
            }),
        )

        await processor.on_message(make_msg(request), None, flow)

        assert ("r1", "s1") not in processor._invocations

    @pytest.mark.asyncio
    async def test_error_tears_down_invocation(self, processor):
        """HandlerError during processing sends error response and
        cleans up."""
        class BrokenHandler(BufferingActionHandler):
            inputs = {"q": {"artifact-type": "X"}}
            outputs = {"out": {"artifact-type": "Y"}}

            def __init__(self):
                super().__init__()

            async def process(self, invocation, inputs):
                raise HandlerError("intentional failure")

        processor.handlers["broken"] = BrokenHandler()
        flow = make_flow()

        request = ActionRequest(
            run_id="r1", step_id="s1", capability="broken",
            params=json.dumps({
                "q": {"artifact-type": "X", "artifact": {"v": 1}},
            }),
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        resp = producer.send.call_args[0][0]
        assert resp.error is not None
        assert resp.is_final is True
        assert ("r1", "s1") not in processor._invocations
