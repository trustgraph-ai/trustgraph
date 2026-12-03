"""
Tests for RemoteActionInvocation — send(), close(), port tracking,
all_outputs_closed. Mirrors the action worker Invocation but uses
RemoteActionResponse.
"""

import json
import pytest
from unittest.mock import AsyncMock

from trustgraph.base.remote_action_invocation import RemoteActionInvocation


_sentinel = object()


def make_invocation(
    input_ports=None, output_ports=_sentinel, sender=None,
    run_id="run-1", step_id="step-1",
):
    if output_ports is _sentinel:
        output_ports = {"out": {"artifact-type": "TextBlobArtifact"}}
    return RemoteActionInvocation(
        run_id=run_id,
        step_id=step_id,
        user_context=None,
        input_ports=input_ports or {},
        output_ports=output_ports,
        sender=sender or AsyncMock(),
    )


class TestSend:

    @pytest.mark.asyncio
    async def test_send_wraps_artifact(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await inv.send("out", {"text": "hello"}, is_final=False)

        assert sender.call_count == 1
        resp = sender.call_args[0][0]
        assert resp.run_id == "run-1"
        assert resp.step_id == "step-1"
        assert resp.is_final is False

        arts = json.loads(resp.artifacts)
        assert "out" in arts
        assert arts["out"]["artifact-type"] == "TextBlobArtifact"
        assert arts["out"]["artifact"]["text"] == "hello"

    @pytest.mark.asyncio
    async def test_send_final_marks_port_closed(self):
        inv = make_invocation()

        assert inv.all_outputs_closed is False

        await inv.send("out", {"text": "done"}, is_final=True)

        assert inv.all_outputs_closed is True

    @pytest.mark.asyncio
    async def test_send_none_artifact(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await inv.send("out", None, is_final=True)

        resp = sender.call_args[0][0]
        assert resp.artifacts == ""
        assert resp.is_final is True

    @pytest.mark.asyncio
    async def test_send_unknown_port_raises(self):
        inv = make_invocation()

        with pytest.raises(ValueError, match="Unknown output port"):
            await inv.send("nonexistent", {"text": "x"})

    @pytest.mark.asyncio
    async def test_multiple_sends_before_final(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await inv.send("out", {"text": "chunk1"}, is_final=False)
        await inv.send("out", {"text": "chunk2"}, is_final=False)
        await inv.send("out", {"text": "chunk3"}, is_final=True)

        assert sender.call_count == 3
        assert inv.all_outputs_closed is True


class TestClose:

    @pytest.mark.asyncio
    async def test_close_specific_port(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await inv.close("out")

        assert inv.all_outputs_closed is True
        resp = sender.call_args[0][0]
        assert resp.is_final is True

    @pytest.mark.asyncio
    async def test_close_all_ports(self):
        sender = AsyncMock()
        inv = make_invocation(
            output_ports={
                "a": {"artifact-type": "TextBlobArtifact"},
                "b": {"artifact-type": "TabularArtifact"},
            },
            sender=sender,
        )

        await inv.close()

        assert inv.all_outputs_closed is True
        assert sender.call_count == 2

    @pytest.mark.asyncio
    async def test_close_skips_already_closed(self):
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await inv.send("out", {"text": "done"}, is_final=True)
        sender.reset_mock()

        await inv.close("out")
        assert sender.call_count == 0

    @pytest.mark.asyncio
    async def test_close_all_skips_closed_ports(self):
        sender = AsyncMock()
        inv = make_invocation(
            output_ports={
                "a": {"artifact-type": "TextBlobArtifact"},
                "b": {"artifact-type": "TabularArtifact"},
            },
            sender=sender,
        )

        await inv.send("a", {"text": "done"}, is_final=True)
        sender.reset_mock()

        await inv.close()
        assert sender.call_count == 1


class TestAllOutputsClosed:

    @pytest.mark.asyncio
    async def test_empty_outputs_is_closed(self):
        inv = make_invocation(output_ports={})
        assert inv.all_outputs_closed is True

    @pytest.mark.asyncio
    async def test_multi_port_partial(self):
        inv = make_invocation(
            output_ports={
                "a": {"artifact-type": "TextBlobArtifact"},
                "b": {"artifact-type": "TabularArtifact"},
            },
        )

        await inv.send("a", {"text": "done"}, is_final=True)
        assert inv.all_outputs_closed is False

        await inv.send("b", {"columns": [], "rows": []}, is_final=True)
        assert inv.all_outputs_closed is True


class TestInputTracking:

    def test_mark_input_final(self):
        inv = make_invocation(
            input_ports={"q": {"artifact-type": "TextBlobArtifact"}},
        )

        assert inv.input_final("q") is False
        inv._mark_input("q", False)
        assert inv.input_final("q") is False
        inv._mark_input("q", True)
        assert inv.input_final("q") is True

    def test_inputs_complete(self):
        inv = make_invocation()

        assert inv.inputs_complete is False
        inv._mark_inputs_complete()
        assert inv.inputs_complete is True


class TestNoFlow:

    def test_no_flow_attribute(self):
        inv = make_invocation()
        assert not hasattr(inv, "flow")
