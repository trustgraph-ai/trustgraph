"""
Tests for ChunkHandler — input buffering via on_input,
streaming chunk output via on_inputs_complete.
Outputs DocumentReferenceArtifact on 'document-id' port.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock
from dataclasses import dataclass

from trustgraph.base.chunker_client import ChunkerClient
from trustgraph.execution.action_worker.chunking import ChunkHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError
from trustgraph.messaging.translators.chunker import ChunkerRequestTranslator
from trustgraph.schema import ChunkerRequest, ChunkerResponse


@dataclass
class FakeChunkRef:
    document_id: str = ""
    index: int = 0
    char_offset: int = 0
    char_length: int = 0


def make_invocation(handler, sender=None, chunks=None):

    if chunks is None:
        chunks = [
            FakeChunkRef("urn:chunk:1", 0, 0, 100),
            FakeChunkRef("urn:chunk:2", 1, 80, 100),
            FakeChunkRef("urn:chunk:3", 2, 160, 100),
        ]

    async def fake_chunk_stream(document_id="", text="", chunk_size=0,
                                chunk_overlap=0, timeout=300,
                                chunk_callback=None):
        for i, chunk in enumerate(chunks):
            is_final = (i == len(chunks) - 1)
            if chunk_callback:
                await chunk_callback(chunk, is_final)

    chunker_client = MagicMock()
    chunker_client.chunk_stream = AsyncMock(
        side_effect=fake_chunk_stream,
    )

    def flow_fn(name):
        if name == "chunker-request":
            return chunker_client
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


class TestChunkHandler:

    def test_has_expected_ports(self):
        h = ChunkHandler()
        assert "document-id" in h.inputs
        assert "text" in h.inputs
        assert "chunk-size" in h.inputs
        assert "chunk-overlap" in h.inputs
        assert "document-id" in h.outputs

    @pytest.mark.asyncio
    async def test_streams_chunks_from_document_id(self):
        h = ChunkHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "document-id",
            {"document-id": "https://trustgraph.ai/doc/test"}, True,
        )
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list

        data_sends = [
            c for c in calls
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]

        assert len(data_sends) == 3
        assert inv._output_closed.get("document-id", False) is True

        first = json.loads(data_sends[0][0][0].artifacts)
        doc_id = first["document-id"]["artifact"]["document-id"]
        assert doc_id == "urn:chunk:1"

        second = json.loads(data_sends[1][0][0].artifacts)
        doc_id = second["document-id"]["artifact"]["document-id"]
        assert doc_id == "urn:chunk:2"

        third = json.loads(data_sends[2][0][0].artifacts)
        doc_id = third["document-id"]["artifact"]["document-id"]
        assert doc_id == "urn:chunk:3"

    @pytest.mark.asyncio
    async def test_streams_chunks_from_text(self):
        h = ChunkHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "text", {"text": "some long text to chunk"}, True,
        )
        await h.on_inputs_complete(inv)

        chunker = inv.flow("chunker-request")
        call_kwargs = chunker.chunk_stream.call_args[1]
        assert call_kwargs["text"] == "some long text to chunk"

    @pytest.mark.asyncio
    async def test_uses_chunk_stream(self):
        h = ChunkHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id",
            {"document-id": "https://trustgraph.ai/doc/test"}, True,
        )
        await h.on_inputs_complete(inv)

        chunker = inv.flow("chunker-request")
        chunker.chunk_stream.assert_called_once()

    @pytest.mark.asyncio
    async def test_chunk_size_and_overlap_passed(self):
        h = ChunkHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id",
            {"document-id": "https://trustgraph.ai/doc/test"}, True,
        )
        await h.on_input(
            inv, "chunk-size", {"text": "500"}, True,
        )
        await h.on_input(
            inv, "chunk-overlap", {"text": "50"}, True,
        )
        await h.on_inputs_complete(inv)

        chunker = inv.flow("chunker-request")
        call_kwargs = chunker.chunk_stream.call_args[1]
        assert call_kwargs["chunk_size"] == 500
        assert call_kwargs["chunk_overlap"] == 50

    @pytest.mark.asyncio
    async def test_missing_input_raises(self):
        h = ChunkHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="document-id"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_on_input_does_not_trigger_processing(self):
        h = ChunkHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(
            inv, "document-id",
            {"document-id": "https://trustgraph.ai/doc/test"}, True,
        )

        chunker = inv.flow("chunker-request")
        chunker.chunk_stream.assert_not_called()

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = ChunkHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id",
            {"document-id": "https://trustgraph.ai/doc/test"}, True,
        )
        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed_after_streaming(self):
        h = ChunkHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(
            inv, "document-id",
            {"document-id": "https://trustgraph.ai/doc/test"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("document-id", False) is True

    @pytest.mark.asyncio
    async def test_real_chunker_client_streams_chunks_from_text(self):
        """ChunkHandler._chunk with 'text' input works with real ChunkerClient.chunk_stream."""
        h = ChunkHandler()
        sender = AsyncMock()

        captured = []

        async def fake_request(req, timeout=300, recipient=None):
            captured.append(req)
            await recipient(ChunkerResponse(
                document_id="urn:chunk:inline-1",
                index=1,
                char_offset=0,
                char_length=23,
            ))
            await recipient(ChunkerResponse(end_of_stream=True))

        client = ChunkerClient()
        client.request = AsyncMock(side_effect=fake_request)

        inv = Invocation(
            run_id="run-1",
            step_id="step-1",
            user_context=None,
            input_ports=h.inputs,
            output_ports={**h.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
            sender=sender,
            flow=lambda name: client,
        )

        await h.on_input(
            inv, "text", {"text": "some long text to chunk"}, True,
        )
        await h.on_input(inv, "chunk-size", {"text": "200"}, True)
        await h.on_input(inv, "chunk-overlap", {"text": "20"}, True)
        await h.on_inputs_complete(inv)

        assert len(captured) == 1
        assert isinstance(captured[0], ChunkerRequest)
        assert captured[0].text == "some long text to chunk"
        assert captured[0].document_id == ""
        assert captured[0].chunk_size == 200
        assert captured[0].chunk_overlap == 20

        data_sends = [
            c for c in sender.call_args_list
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]
        assert len(data_sends) == 1
        sent = json.loads(data_sends[0][0][0].artifacts)
        assert sent["document-id"]["artifact"]["document-id"] == "urn:chunk:inline-1"
        assert inv._output_closed.get("document-id", False) is True

    @pytest.mark.asyncio
    async def test_real_chunker_client_chunk_accepts_text(self):
        """ChunkerClient.chunk() supports inline text requests."""
        captured = []

        async def fake_request(req, timeout=300, recipient=None):
            captured.append(req)
            await recipient(ChunkerResponse(
                document_id="urn:chunk:inline-1",
                index=1,
                char_offset=0,
                char_length=11,
            ))
            await recipient(ChunkerResponse(end_of_stream=True))

        client = ChunkerClient()
        client.request = AsyncMock(side_effect=fake_request)

        chunks = await client.chunk(text="hello world", chunk_size=100)
        assert len(captured) == 1
        assert captured[0].text == "hello world"
        assert captured[0].document_id == ""
        assert len(chunks) == 1
        assert chunks[0].document_id == "urn:chunk:inline-1"

    def test_chunker_request_translator_roundtrips_text(self):
        """ChunkerRequestTranslator encodes and decodes inline text."""
        translator = ChunkerRequestTranslator()
        req = translator.decode({
            "text": "inline body",
            "chunk_size": 128,
            "chunk_overlap": 16,
        })
        assert req.text == "inline body"
        assert req.document_id == ""
        assert req.chunk_size == 128
        assert req.chunk_overlap == 16

        encoded = translator.encode(req)
        assert encoded["text"] == "inline body"
        assert encoded["document_id"] == ""
        assert encoded["chunk_size"] == 128
        assert encoded["chunk_overlap"] == 16
