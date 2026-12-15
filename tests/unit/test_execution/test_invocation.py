"""
Tests for the Invocation handle — port tracking, send, close,
inputs_complete flag, and output lifecycle.
"""

import json
import pytest
from unittest.mock import AsyncMock

from trustgraph.schema import ActionResponse
from trustgraph.execution.action_worker.invocation import Invocation


INPUT_PORTS = {
    "data": {"artifact-type": "TabularArtifact", "optional": True},
    "goal": {"artifact-type": "TextBlobArtifact"},
}

OUTPUT_PORTS = {
    "report": {"artifact-type": "ReportArtifact"},
}


def make_invocation(input_ports=None, output_ports=None, sender=None):
    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=input_ports or INPUT_PORTS,
        output_ports=output_ports or OUTPUT_PORTS,
        sender=sender or AsyncMock(),
        flow=None,
    )


class TestInputsComplete:

    def test_initially_false(self):
        inv = make_invocation()
        assert inv.inputs_complete is False

    def test_set_by_mark(self):
        inv = make_invocation()
        inv._mark_inputs_complete()
        assert inv.inputs_complete is True


class TestInputFinal:

    def test_port_not_final_initially(self):
        inv = make_invocation()
        assert inv.input_final("goal") is False

    def test_port_final_after_mark(self):
        inv = make_invocation()
        inv._mark_input("goal", True)
        assert inv.input_final("goal") is True

    def test_non_final_mark_does_not_set(self):
        inv = make_invocation()
        inv._mark_input("goal", False)
        assert inv.input_final("goal") is False


class TestSend:

    @pytest.mark.asyncio
    async def test_send_artifact(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await inv.send("report", {"format": "markdown", "narrative": "hi"})

        sender.assert_called_once()
        resp = sender.call_args[0][0]
        assert isinstance(resp, ActionResponse)
        assert resp.run_id == "run-1"
        assert resp.is_final is False

        artifacts = json.loads(resp.artifacts)
        assert "report" in artifacts
        assert artifacts["report"]["artifact-type"] == "ReportArtifact"
        assert artifacts["report"]["artifact"]["narrative"] == "hi"

    @pytest.mark.asyncio
    async def test_send_final_marks_port_closed(self):
        inv = make_invocation()
        await inv.send("report", {"data": "x"}, is_final=True)
        assert inv._output_closed["report"] is True

    @pytest.mark.asyncio
    async def test_send_none_artifact(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)
        await inv.send("report", None, is_final=True)

        resp = sender.call_args[0][0]
        assert resp.artifacts == ""
        assert resp.is_final is True

    @pytest.mark.asyncio
    async def test_send_unknown_port_raises(self):
        inv = make_invocation()
        with pytest.raises(ValueError, match="Unknown output port"):
            await inv.send("nonexistent", {"x": 1})


class TestClose:

    @pytest.mark.asyncio
    async def test_close_specific_port(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)
        await inv.close("report")

        assert sender.call_count == 1
        resp = sender.call_args[0][0]
        assert resp.is_final is True
        assert inv._output_closed["report"] is True

    @pytest.mark.asyncio
    async def test_close_all_ports(self):
        ports = {
            "a": {"artifact-type": "X"},
            "b": {"artifact-type": "Y"},
        }
        sender = AsyncMock()
        inv = make_invocation(output_ports=ports, sender=sender)

        await inv.close()

        assert sender.call_count == 2
        assert inv.all_outputs_closed is True

    @pytest.mark.asyncio
    async def test_close_skips_already_closed(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)
        await inv.send("report", None, is_final=True)
        sender.reset_mock()

        await inv.close("report")
        sender.assert_not_called()


class TestAllOutputsClosed:

    def test_initially_false(self):
        inv = make_invocation()
        assert inv.all_outputs_closed is False

    @pytest.mark.asyncio
    async def test_true_after_all_closed(self):
        inv = make_invocation()
        await inv.send("report", None, is_final=True)
        assert inv.all_outputs_closed is True

    @pytest.mark.asyncio
    async def test_false_with_partial_close(self):
        ports = {
            "a": {"artifact-type": "X"},
            "b": {"artifact-type": "Y"},
        }
        inv = make_invocation(output_ports=ports)
        await inv.send("a", None, is_final=True)
        assert inv.all_outputs_closed is False

    @pytest.mark.asyncio
    async def test_response_is_final_only_when_all_closed(self):
        ports = {
            "data": {"artifact-type": "X"},
            "explain": {"artifact-type": "Y"},
        }
        sender = AsyncMock()
        inv = make_invocation(output_ports=ports, sender=sender)

        await inv.send("data", {"x": 1}, is_final=True)
        resp1 = sender.call_args[0][0]
        assert resp1.is_final is False
        assert inv._output_closed["data"] is True

        await inv.send("explain", {"y": 2}, is_final=True)
        resp2 = sender.call_args[0][0]
        assert resp2.is_final is True
        assert inv.all_outputs_closed is True
