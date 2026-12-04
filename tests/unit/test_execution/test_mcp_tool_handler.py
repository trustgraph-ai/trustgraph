"""
Tests for McpToolHandler — BufferingActionHandler that invokes MCP
tools via flow, returning polymorphic output (TextBlobArtifact or
CompositeArtifact depending on result type).
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.mcp_tool import McpToolHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None, service_mock=None):

    def flow_fn(name):
        if service_mock and name == "mcp-tool-request":
            return service_mock
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports=handler.outputs,
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )


class TestMcpToolHandler:

    def test_has_expected_ports(self):
        h = McpToolHandler()
        assert "tool-name" in h.inputs
        assert "parameters" in h.inputs
        assert "result" in h.outputs

    @pytest.mark.asyncio
    async def test_text_result(self):
        h = McpToolHandler()
        sender = AsyncMock()
        client = MagicMock()
        client.invoke = AsyncMock(return_value="hello from tool")
        inv = make_invocation(h, sender=sender, service_mock=client)

        await h.on_input(
            inv, "tool-name", {"text": "my-tool"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        found = False
        for c in calls:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "result" in arts:
                    assert arts["result"]["artifact-type"] == (
                        "TextBlobArtifact"
                    )
                    assert arts["result"]["artifact"]["text"] == (
                        "hello from tool"
                    )
                    found = True
        assert found

    @pytest.mark.asyncio
    async def test_structured_result(self):
        h = McpToolHandler()
        sender = AsyncMock()
        client = MagicMock()
        client.invoke = AsyncMock(
            return_value={"key": "value", "count": 42},
        )
        inv = make_invocation(h, sender=sender, service_mock=client)

        await h.on_input(
            inv, "tool-name", {"text": "data-tool"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        found = False
        for c in calls:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "result" in arts:
                    assert arts["result"]["artifact-type"] == (
                        "CompositeArtifact"
                    )
                    artifact = arts["result"]["artifact"]
                    assert artifact["key"] == "value"
                    assert artifact["count"] == 42
                    found = True
        assert found

    @pytest.mark.asyncio
    async def test_with_parameters(self):
        h = McpToolHandler()
        client = MagicMock()
        client.invoke = AsyncMock(return_value="ok")
        inv = make_invocation(h, service_mock=client)

        params = json.dumps({"arg1": "val1", "arg2": 2})

        await h.on_input(
            inv, "tool-name", {"text": "my-tool"}, True,
        )
        await h.on_input(
            inv, "parameters", {"text": params}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = client.invoke.call_args[1]
        assert call_kwargs["name"] == "my-tool"
        assert call_kwargs["parameters"] == {"arg1": "val1", "arg2": 2}

    @pytest.mark.asyncio
    async def test_no_parameters(self):
        h = McpToolHandler()
        client = MagicMock()
        client.invoke = AsyncMock(return_value="ok")
        inv = make_invocation(h, service_mock=client)

        await h.on_input(
            inv, "tool-name", {"text": "simple-tool"}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = client.invoke.call_args[1]
        assert call_kwargs["parameters"] == {}

    @pytest.mark.asyncio
    async def test_missing_tool_name_raises(self):
        h = McpToolHandler()
        client = MagicMock()
        client.invoke = AsyncMock(return_value="ok")
        inv = make_invocation(h, service_mock=client)

        with pytest.raises(HandlerError, match="tool-name"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_wraps_in_handler_error(self):
        h = McpToolHandler()
        client = MagicMock()
        client.invoke = AsyncMock(side_effect=TimeoutError("timed out"))
        inv = make_invocation(h, service_mock=client)

        await h.on_input(
            inv, "tool-name", {"text": "slow-tool"}, True,
        )

        with pytest.raises(HandlerError, match="timed out"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_service_error_wraps_in_handler_error(self):
        h = McpToolHandler()
        client = MagicMock()
        client.invoke = AsyncMock(
            side_effect=RuntimeError("service down"),
        )
        inv = make_invocation(h, service_mock=client)

        await h.on_input(
            inv, "tool-name", {"text": "broken-tool"}, True,
        )

        with pytest.raises(HandlerError, match="failed"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = McpToolHandler()
        inv = make_invocation(h, service_mock=MagicMock())

        await h.on_input(
            inv, "tool-name", {"text": "my-tool"}, True,
        )
        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = McpToolHandler()
        sender = AsyncMock()
        client = MagicMock()
        client.invoke = AsyncMock(return_value="done")
        inv = make_invocation(h, sender=sender, service_mock=client)

        await h.on_input(
            inv, "tool-name", {"text": "my-tool"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv.all_outputs_closed is True
