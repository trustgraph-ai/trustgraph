
import logging
import time

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class ChunkHandler(ActionHandler):

    inputs = {
        "text": {"artifact-type": "TextBlobArtifact", "optional": True},
        "document-id": {
            "artifact-type": "DocumentReferenceArtifact", "optional": True,
        },
        "chunk-size": {"artifact-type": "TextBlobArtifact", "optional": True},
        "chunk-overlap": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "document-id": {"artifact-type": "DocumentReferenceArtifact"},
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

        if "document-id" not in inputs and "text" not in inputs:
            raise HandlerError(
                "Chunk requires a 'document-id' or 'text' input"
            )

        chunk_size = (
            int(inputs["chunk-size"][0].get("text", "0"))
            if "chunk-size" in inputs else 0
        )
        chunk_overlap = (
            int(inputs["chunk-overlap"][0].get("text", "0"))
            if "chunk-overlap" in inputs else 0
        )

        chunker = invocation.flow("chunker-request")
        total = 0
        t0 = time.monotonic()

        async def on_chunk(chunk, is_final):
            nonlocal total
            if chunk is not None:
                total += 1
                await invocation.send("document-id", {
                    "document-id": chunk.document_id,
                })

        for doc in inputs.get("document-id", []):
            document_id = doc["document-id"]

            logger.info(
                f"Chunk: {document_id} "
                f"(size={chunk_size}, overlap={chunk_overlap})"
            )

            await chunker.chunk_stream(
                document_id=document_id,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                timeout=300,
                chunk_callback=on_chunk,
            )

            logger.info(
                f"Chunk: {total} chunks streamed for {document_id}"
            )

        for text_item in inputs.get("text", []):
            text = text_item.get("text", "")

            logger.info(
                f"Chunk: inline text ({len(text)} chars) "
                f"(size={chunk_size}, overlap={chunk_overlap})"
            )

            await chunker.chunk_stream(
                text=text,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                timeout=300,
                chunk_callback=on_chunk,
            )

            logger.info(
                f"Chunk: {total} chunks streamed for inline text"
            )

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/chunking",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/Chunking",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Chunking"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/chunkCount": [
                {"@value": str(total)},
            ],
        }

        if chunk_size:
            node["https://trustgraph.ai/ns/chunkSize"] = [
                {"@value": str(chunk_size)},
            ]
        if chunk_overlap:
            node["https://trustgraph.ai/ns/chunkOverlap"] = [
                {"@value": str(chunk_overlap)},
            ]

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        await invocation.close("document-id")
