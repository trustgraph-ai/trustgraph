"""
Tests for the action worker Processor — invocation creation, message
routing, bundled delivery, inputs_complete lifecycle, and teardown.

These tests target Processor.on_message directly, bypassing the
messaging layer.
"""

import json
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


class AllOptionalHandler(BufferingActionHandler):

    inputs = {
        "a": {"artifact-type": "TextBlobArtifact", "optional": True},
        "b": {"artifact-type": "TextBlobArtifact", "optional": True},
    }
    outputs = {"out": {"artifact-type": "TextBlobArtifact"}}

    def __init__(self):
        super().__init__()
        self.process_calls = []

    async def process(self, invocation, inputs):
        self.process_calls.append(inputs)
        return {"out": {"text": "done"}}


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
        p.handlers = {
            "echo": EchoHandler(),
            "optional": AllOptionalHandler(),
        }
        p._invocations = {}
        p._timers = {}
        p._idle_timeout = 90
        p._explain_text_limit = 1000
        p._rag_timeout = 300
        return p


class TestBundledDelivery:

    @pytest.mark.asyncio
    async def test_bundled_message_delivers_all_ports(self, processor):
        """Bundled message (port='') delivers all ports and triggers
        on_inputs_complete."""
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            inputs=json.dumps({
                "q": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "hello"},
                },
            }),
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        assert producer.send.call_count >= 1

        resp = producer.send.call_args[0][0]
        assert resp.is_final is True

    @pytest.mark.asyncio
    async def test_all_optional_ports_delivered(self, processor):
        """All optional ports are buffered before on_inputs_complete
        fires."""
        handler = processor.handlers["optional"]
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="optional",
            inputs=json.dumps({
                "a": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "first"},
                },
                "b": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "second"},
                },
            }),
        )

        await processor.on_message(make_msg(request), None, flow)

        assert len(handler.process_calls) == 1
        inputs = handler.process_calls[0]
        assert "a" in inputs
        assert "b" in inputs
        assert inputs["a"][0]["text"] == "first"
        assert inputs["b"][0]["text"] == "second"


class TestStreamingDelivery:

    @pytest.mark.asyncio
    async def test_streaming_message_with_port(self, processor):
        """When port is set, on_input is called for that port."""
        flow = make_flow()

        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            inputs=json.dumps({"text": "hello"}),
            port="q", is_final=True, inputs_complete=True,
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        assert producer.send.call_count >= 1

    @pytest.mark.asyncio
    async def test_no_processing_without_inputs_complete(self, processor):
        """Without inputs_complete, on_inputs_complete is not called."""
        handler = processor.handlers["optional"]
        flow = make_flow()

        request = ActionRequest(
            run_id="r1", step_id="s1", capability="optional",
            inputs=json.dumps({"text": "hello"}),
            port="a", is_final=True, inputs_complete=False,
        )

        await processor.on_message(make_msg(request), None, flow)

        assert len(handler.process_calls) == 0
        assert ("r1", "s1") in processor._invocations


class TestUnknownCapability:

    @pytest.mark.asyncio
    async def test_sends_error(self, processor):
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="nonexistent",
            inputs="{}",
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        producer.send.assert_called_once()
        resp = producer.send.call_args[0][0]
        assert resp.error is not None
        assert "Unknown capability" in resp.error.message
        assert resp.is_final is True


class TestTeardown:

    @pytest.mark.asyncio
    async def test_invocation_removed_after_completion(self, processor):
        flow = make_flow()
        request = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            inputs=json.dumps({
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
            inputs=json.dumps({
                "q": {"artifact-type": "X", "artifact": {"v": 1}},
            }),
        )

        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        resp = producer.send.call_args[0][0]
        assert resp.error is not None
        assert resp.is_final is True
        assert ("r1", "s1") not in processor._invocations
