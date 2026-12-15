"""
Tests for DocumentDecodeHandler — buffers inputs via
BufferingActionHandler, calls decoder service, returns sections.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.decoding import DocumentDecodeHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


class FakeSection:
    def __init__(self, document_id, page, section_type):
        self.document_id = document_id
        self.page = page
        self.section_type = section_type


def make_invocation(handler, sender=None, sections=None):

    if sections is None:
        sections = [
            FakeSection("doc-1", 1, "text"),
            FakeSection("doc-1", 2, "table"),
        ]

    async def fake_decode(document_id, mode="page", timeout=600):
        return sections

    decoder_client = MagicMock()
    decoder_client.decode = AsyncMock(side_effect=fake_decode)

    def flow_fn(name):
        if name == "document-decode-request":
            return decoder_client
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


class TestDocumentDecodeHandler:

    def test_has_expected_ports(self):
        h = DocumentDecodeHandler()
        assert "document-id" in h.inputs
        assert "mode" in h.inputs
        assert "sections" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_decode(self):
        h = DocumentDecodeHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "document-id", {"text": "doc-1"}, True,
        )
        await h.on_input(
            inv, "mode", {"text": "section"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        assert len(calls) >= 1

        data_sends = [
            c for c in calls
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]
        assert len(data_sends) == 1
        assert inv._output_closed.get("sections", False) is True

        arts = json.loads(data_sends[0][0][0].artifacts)
        artifact = arts["sections"]["artifact"]
        assert artifact["document_id"] == "doc-1"
        assert len(artifact["sections"]) == 2
        assert artifact["sections"][0]["page"] == 1
        assert artifact["sections"][0]["section_type"] == "text"
        assert artifact["sections"][1]["page"] == 2
        assert artifact["sections"][1]["section_type"] == "table"

    @pytest.mark.asyncio
    async def test_default_mode(self):
        h = DocumentDecodeHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id", {"text": "doc-1"}, True,
        )
        await h.on_inputs_complete(inv)

        decoder = inv.flow("document-decode-request")
        call_kwargs = decoder.decode.call_args[1]
        assert call_kwargs["mode"] == "page"

    @pytest.mark.asyncio
    async def test_custom_mode(self):
        h = DocumentDecodeHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id", {"text": "doc-1"}, True,
        )
        await h.on_input(
            inv, "mode", {"text": "section"}, True,
        )
        await h.on_inputs_complete(inv)

        decoder = inv.flow("document-decode-request")
        call_kwargs = decoder.decode.call_args[1]
        assert call_kwargs["mode"] == "section"

    @pytest.mark.asyncio
    async def test_missing_document_id_raises(self):
        h = DocumentDecodeHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="document-id"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_decode_failure_wraps_in_handler_error(self):
        h = DocumentDecodeHandler()

        decoder_client = MagicMock()
        decoder_client.decode = AsyncMock(
            side_effect=RuntimeError("decode failed"),
        )

        def flow_fn(name):
            if name == "document-decode-request":
                return decoder_client
            raise ValueError(f"Unknown flow: {name}")

        inv = Invocation(
            run_id="run-1",
            step_id="step-1",
            user_context=None,
            input_ports=h.inputs,
            output_ports={**h.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
            sender=AsyncMock(),
            flow=flow_fn,
        )

        await h.on_input(
            inv, "document-id", {"text": "doc-1"}, True,
        )

        with pytest.raises(HandlerError, match="Document decode failed"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = DocumentDecodeHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id", {"text": "doc-1"}, True,
        )
        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = DocumentDecodeHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(
            inv, "document-id", {"text": "doc-1"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("sections", False) is True
