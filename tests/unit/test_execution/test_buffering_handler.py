"""
Tests for BufferingActionHandler — buffering, dispatch on input_complete,
and timeout cleanup.
"""

import pytest
from unittest.mock import AsyncMock

from trustgraph.execution.action_worker.common import BufferingActionHandler
from trustgraph.execution.action_worker.invocation import Invocation


def make_invocation(
    input_ports, output_ports=None, sender=None,
    run_id="run-1", step_id="step-1",
):
    return Invocation(
        run_id=run_id,
        step_id=step_id,
        user_context=None,
        input_ports=input_ports,
        output_ports=output_ports or {"out": {"artifact-type": "X"}},
        sender=sender or AsyncMock(),
        flow=None,
    )


class StubHandler(BufferingActionHandler):

    inputs = {
        "a": {"artifact-type": "X"},
        "b": {"artifact-type": "Y", "optional": True},
    }
    outputs = {"out": {"artifact-type": "Z"}}

    def __init__(self):
        super().__init__()
        self.process_calls = []

    async def process(self, invocation, inputs):
        self.process_calls.append(inputs)
        return {"out": {"result": "ok"}}


class NoneResultHandler(BufferingActionHandler):
    """Handler that returns None from process — framework should close."""

    inputs = {"a": {"artifact-type": "X"}}
    outputs = {"out": {"artifact-type": "Z"}}

    def __init__(self):
        super().__init__()

    async def process(self, invocation, inputs):
        return None


class TestBuffering:

    @pytest.mark.asyncio
    async def test_buffers_until_complete(self):
        handler = StubHandler()
        inv = make_invocation(handler.inputs, handler.outputs)

        inv._mark_input("a", False)
        await handler.on_message(inv, "a", {"v": 1}, False)
        assert len(handler.process_calls) == 0

        inv._mark_input("a", True)
        await handler.on_message(inv, "a", {"v": 2}, True)
        assert len(handler.process_calls) == 1

        inputs = handler.process_calls[0]
        assert inputs["a"] == [{"v": 1}, {"v": 2}]

    @pytest.mark.asyncio
    async def test_optional_port_buffered(self):
        handler = StubHandler()
        inv = make_invocation(handler.inputs, handler.outputs)

        inv._mark_input("b", True)
        await handler.on_message(inv, "b", {"opt": True}, True)
        assert len(handler.process_calls) == 0

        inv._mark_input("a", True)
        await handler.on_message(inv, "a", {"req": True}, True)
        assert len(handler.process_calls) == 1
        assert "b" in handler.process_calls[0]

    @pytest.mark.asyncio
    async def test_none_artifact_not_buffered(self):
        handler = StubHandler()
        inv = make_invocation(handler.inputs, handler.outputs)

        inv._mark_input("a", False)
        await handler.on_message(inv, "a", None, False)
        inv._mark_input("a", True)
        await handler.on_message(inv, "a", None, True)

        assert handler.process_calls[0]["a"] == []

    @pytest.mark.asyncio
    async def test_process_result_sent(self):
        handler = StubHandler()
        sender = AsyncMock()
        inv = make_invocation(
            handler.inputs, handler.outputs, sender=sender,
        )

        inv._mark_input("a", True)
        await handler.on_message(inv, "a", {"v": 1}, True)

        assert sender.call_count >= 1
        assert inv.all_outputs_closed is True

    @pytest.mark.asyncio
    async def test_none_result_still_closes(self):
        handler = NoneResultHandler()
        sender = AsyncMock()
        inv = make_invocation(
            handler.inputs, handler.outputs, sender=sender,
        )

        inv._mark_input("a", True)
        await handler.on_message(inv, "a", {"v": 1}, True)

        assert inv.all_outputs_closed is True


class TestTimeout:

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        handler = StubHandler()
        inv = make_invocation(handler.inputs, handler.outputs)

        inv._mark_input("a", False)
        await handler.on_message(inv, "a", {"v": 1}, False)

        key = (inv.run_id, inv.step_id)
        assert key in handler._buffers

        await handler.on_timeout(inv)
        assert key not in handler._buffers


class TestMultipleInvocations:

    @pytest.mark.asyncio
    async def test_separate_buffers(self):
        handler = StubHandler()

        inv1 = make_invocation(
            handler.inputs, handler.outputs,
            run_id="r1", step_id="s1",
        )
        inv2 = make_invocation(
            handler.inputs, handler.outputs,
            run_id="r2", step_id="s2",
        )

        inv1._mark_input("a", False)
        await handler.on_message(inv1, "a", {"from": "inv1"}, False)

        inv2._mark_input("a", True)
        await handler.on_message(inv2, "a", {"from": "inv2"}, True)

        assert len(handler.process_calls) == 1
        assert handler.process_calls[0]["a"] == [{"from": "inv2"}]

        inv1._mark_input("a", True)
        await handler.on_message(inv1, "a", {"from": "inv1-2"}, True)

        assert len(handler.process_calls) == 2
        assert handler.process_calls[1]["a"] == [
            {"from": "inv1"}, {"from": "inv1-2"},
        ]
