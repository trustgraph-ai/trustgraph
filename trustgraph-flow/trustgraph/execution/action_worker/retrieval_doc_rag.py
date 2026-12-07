
import logging

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class DocumentRagQueryHandler(ActionHandler):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
        "collection": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "doc-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "fetch-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "response": {"artifact-type": "TextBlobArtifact"},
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
        await self._query(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _query(self, invocation, inputs):

        if "query" not in inputs:
            raise HandlerError(
                "document-rag-query requires a 'query' input"
            )

        query = inputs["query"][0]["text"]
        collection = (
            inputs["collection"][0]["text"]
            if "collection" in inputs else "default"
        )
        doc_limit = (
            int(inputs["doc-limit"][0]["text"])
            if "doc-limit" in inputs else 0
        )
        fetch_limit = (
            int(inputs["fetch-limit"][0]["text"])
            if "fetch-limit" in inputs else 0
        )

        logger.info(
            f"Document RAG query: {query[:80]}... "
            f"collection={collection}"
        )

        doc_rag = invocation.flow("document-rag-request")

        # DocumentRagClient.rag() accumulates text internally;
        # it doesn't expose chunk_callback yet.  Send the
        # complete response as a single artifact for now.
        response = await doc_rag.rag(
            query=query,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            timeout=300,
        )

        await invocation.send(
            "response",
            {"text": response},
            is_final=True,
        )

        logger.info("Document RAG query complete")

        if not invocation.all_outputs_closed:
            await invocation.close("response")
