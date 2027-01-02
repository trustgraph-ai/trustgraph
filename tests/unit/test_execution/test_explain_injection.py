"""
Tests for framework-level explain port injection — the action worker
service injects an 'explain' output port into every handler and emits
a progress signal after each input delivery.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from trustgraph.schema import ActionRequest, ActionResponse
from trustgraph.execution.action_worker.common import (
    ActionHandler, BufferingActionHandler, HandlerError,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.service import Processor


class SimpleStreamingHandler(ActionHandler):

    inputs = {"data": {"artifact-type": "TextBlobArtifact"}}
    outputs = {"result": {"artifact-type": "TextBlobArtifact"}}

    async def on_input(self, invocation, port, artifact, is_final):
        if artifact:
            await invocation.send("result", {"text": "processed"})

    async def on_inputs_complete(self, invocation):
        await invocation.close()


class SimpleBufferingHandler(BufferingActionHandler):

    inputs = {"data": {"artifact-type": "TextBlobArtifact"}}
    outputs = {"result": {"artifact-type": "TextBlobArtifact"}}

    def __init__(self):
        super().__init__()

    async def process(self, invocation, inputs):
        return {"result": {"text": "done"}}


class HandlerWithExplain(ActionHandler):
    """Handler that already declares its own explain port."""

    inputs = {"data": {"artifact-type": "TextBlobArtifact"}}
    outputs = {
        "result": {"artifact-type": "TextBlobArtifact"},
        "explain": {"artifact-type": "SubgraphArtifact"},
    }

    async def on_input(self, invocation, port, artifact, is_final):
        pass

    async def on_inputs_complete(self, invocation):
        await invocation.close()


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
            "streaming": SimpleStreamingHandler(),
            "buffering": SimpleBufferingHandler(),
            "has-explain": HandlerWithExplain(),
        }
        p._invocations = {}
        p._timers = {}
        p._idle_timeout = 90
        p._explain_text_limit = 1000
        p._rag_timeout = 300
        return p


class TestHandlerOutputs:

    def test_injects_explain_when_absent(self, processor):
        handler = processor.handlers["streaming"]
        outputs = processor._handler_outputs(handler)
        assert "explain" in outputs
        assert outputs["explain"]["artifact-type"] == "ExplainArtifact"

    def test_preserves_existing_ports(self, processor):
        handler = processor.handlers["streaming"]
        outputs = processor._handler_outputs(handler)
        assert "result" in outputs

    def test_does_not_duplicate_existing_explain(self, processor):
        handler = processor.handlers["has-explain"]
        outputs = processor._handler_outputs(handler)
        assert outputs["explain"] == handler.outputs["explain"]

    def test_does_not_mutate_handler(self, processor):
        handler = processor.handlers["streaming"]
        processor._handler_outputs(handler)
        assert "explain" not in handler.outputs

    def test_describe_includes_explain(self, processor):
        handler = processor.handlers["streaming"]
        desc = processor._describe_handler("streaming", handler)
        assert "explain" in desc["outputs"]


class TestEmitExplain:

    @pytest.mark.asyncio
    async def test_emits_on_open_port(self, processor):
        sender = AsyncMock()
        inv = Invocation(
            run_id="r1", step_id="s1", user_context=None,
            input_ports={}, sender=sender, flow=None,
            output_ports={
                "explain": {"artifact-type": "ExplainArtifact"},
            },
        )

        await processor._emit_explain(inv)

        sender.assert_called_once()
        resp = sender.call_args[0][0]
        arts = json.loads(resp.artifacts)
        assert "explain" in arts
        assert arts["explain"]["artifact"]["signal"] == "input-consumed"
        assert arts["explain"]["artifact"]["count"] == 1

    @pytest.mark.asyncio
    async def test_sends_even_when_port_closed(self, processor):
        """Progress signals bypass the port system and are always sent."""
        sender = AsyncMock()
        inv = Invocation(
            run_id="r1", step_id="s1", user_context=None,
            input_ports={}, sender=sender, flow=None,
            output_ports={
                "explain": {"artifact-type": "ExplainArtifact"},
            },
        )
        inv._output_closed["explain"] = True

        await processor._emit_explain(inv)

        sender.assert_called_once()
        resp = sender.call_args[0][0]
        arts = json.loads(resp.artifacts)
        assert arts["explain"]["artifact"]["signal"] == "input-consumed"


class TestExplainDuringStreaming:

    @pytest.mark.asyncio
    async def test_explain_emitted_per_input(self, processor):
        """Each streaming input delivery produces an explain signal."""
        flow = make_flow()

        for i in range(3):
            request = ActionRequest(
                run_id="r1", step_id="s1", capability="streaming",
                inputs=json.dumps({"text": f"chunk-{i}"}),
                port="data", is_final=(i == 2),
            )
            await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        responses = [c[0][0] for c in producer.send.call_args_list]

        explain_sends = []
        for resp in responses:
            if not resp.artifacts:
                continue
            arts = json.loads(resp.artifacts)
            if "explain" in arts:
                explain_sends.append(arts["explain"])

        assert len(explain_sends) == 3

    @pytest.mark.asyncio
    async def test_explain_has_input_consumed_signal(self, processor):
        """Framework explain signals carry an input-consumed signal."""
        flow = make_flow()

        request = ActionRequest(
            run_id="r1", step_id="s1", capability="streaming",
            inputs=json.dumps({"text": "hello"}),
            port="data", is_final=True,
        )
        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        for call in producer.send.call_args_list:
            resp = call[0][0]
            if not resp.artifacts:
                continue
            arts = json.loads(resp.artifacts)
            if "explain" in arts:
                detail = arts["explain"]["artifact"]
                assert detail["signal"] == "input-consumed"
                assert detail["count"] == 1
                break
        else:
            raise AssertionError("No explain signal found")


class TestExplainDuringBundled:

    @pytest.mark.asyncio
    async def test_bundled_delivery_emits_explain(self, processor):
        """Bundled (port='') delivery also emits explain per port."""
        flow = make_flow()

        request = ActionRequest(
            run_id="r1", step_id="s1", capability="buffering",
            inputs=json.dumps({
                "data": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "hello"},
                },
            }),
        )
        await processor.on_message(make_msg(request), None, flow)

        producer = flow("response")
        responses = [c[0][0] for c in producer.send.call_args_list]

        explain_sends = [
            r for r in responses
            if r.artifacts and "explain" in json.loads(r.artifacts)
        ]
        assert len(explain_sends) >= 1


class TestExplainWithExistingPort:

    @pytest.mark.asyncio
    async def test_handler_own_explain_not_overridden(self, processor):
        """Handler that declares its own explain port keeps its
        declaration; framework does not override it."""
        handler = processor.handlers["has-explain"]
        outputs = processor._handler_outputs(handler)
        assert outputs["explain"] is handler.outputs["explain"]
