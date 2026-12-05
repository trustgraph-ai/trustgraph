
import logging

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class ChunkHandler(ActionHandler):

    inputs = {
        "document-id": {"artifact-type": "TextBlobArtifact"},
        "chunk-size": {"artifact-type": "TextBlobArtifact", "optional": True},
        "chunk-overlap": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "chunks": {"artifact-type": "ChunksArtifact"},
    }

    def __init__(self):
        self._buffers = {}

    async def on_input(self, invocation, port, artifact, is_final):
        key = (invocation.run_id, invocation.step_id)
        if key not in self._buffers:
            self._buffers[key] = {}
        buf = self._buffers[key]
        if port not in buf:
            buf[port] = []
        if artifact is not None:
            buf[port].append(artifact)

    async def on_inputs_complete(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        inputs = self._buffers.pop(key, {})
        await self._chunk(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _chunk(self, invocation, inputs):

        if "document-id" not in inputs:
            raise HandlerError("Chunk requires a 'document-id' input")

        document_id = inputs["document-id"][0]["text"]
        chunk_size = (
            int(inputs["chunk-size"][0].get("text", "0"))
            if "chunk-size" in inputs else 0
        )
        chunk_overlap = (
            int(inputs["chunk-overlap"][0].get("text", "0"))
            if "chunk-overlap" in inputs else 0
        )

        logger.info(
            f"Chunk: {document_id} "
            f"(size={chunk_size}, overlap={chunk_overlap})"
        )

        chunker = invocation.flow("chunker-request")

        total = 0

        async def on_chunk(chunk, is_final):
            nonlocal total

            artifact = None
            if chunk is not None:
                total += 1
                artifact = {
                    "document_id": chunk.document_id,
                    "chunks": [
                        {
                            "document_id": chunk.document_id,
                            "index": chunk.index,
                            "char_offset": chunk.char_offset,
                            "char_length": chunk.char_length,
                        },
                    ],
                }

            if artifact or is_final:
                await invocation.send(
                    "chunks", artifact, is_final=is_final,
                )

        await chunker.chunk_stream(
            document_id=document_id,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            timeout=300,
            chunk_callback=on_chunk,
        )

        logger.info(f"Chunk: {total} chunks streamed for {document_id}")

        if not invocation.all_outputs_closed:
            await invocation.close("chunks")
