
import logging

from . common import (
    ActionHandler, HandlerError, schema_term_to_dict,
    schema_triples_to_jsonld,
)

logger = logging.getLogger(__name__)


class ExtractionHandler(ActionHandler):

    inputs = {
        "text": {"artifact-type": "TextBlobArtifact", "optional": True},
        "document-id": {
            "artifact-type": "DocumentReferenceArtifact", "optional": True,
        },
    }
    outputs = {
        "extraction": {"artifact-type": "ExtractionArtifact"},
    }

    def __init__(self, flow_name):
        self.flow_name = flow_name

    async def on_input(self, invocation, port, artifact, is_final):
        if artifact is None:
            return

        text = ""
        document_id = ""

        if port == "text":
            text = artifact.get("text", "")
        elif port == "document-id":
            document_id = artifact.get("document-id", "")

        if not text and not document_id:
            return

        await self._extract(invocation, text, document_id)

    async def on_inputs_complete(self, invocation):
        await invocation.close("extraction")

    async def on_timeout(self, invocation):
        pass

    async def _extract(self, invocation, text, document_id):

        logger.info(
            f"Extraction via {self.flow_name}: "
            f"{len(text)} chars, doc={document_id}"
        )

        extractor = invocation.flow(self.flow_name)

        try:
            result = await extractor.extract(
                text=text,
                document_id=document_id,
                timeout=300,
            )
        except TimeoutError:
            raise HandlerError(
                f"Extraction via {self.flow_name} timed out: "
                f"is the extraction service running?"
            )
        except Exception as e:
            raise HandlerError(
                f"Extraction failed: {e}"
            ) from e

        def encode_entity_context(ec):
            d = {
                "entity": schema_term_to_dict(ec.entity),
                "context": ec.context,
            }
            if ec.chunk_id:
                d["chunk_id"] = ec.chunk_id
            return d

        await invocation.send("extraction", {
            "graph": schema_triples_to_jsonld(result.triples),
            "entity_contexts": [
                encode_entity_context(ec)
                for ec in result.entity_contexts
            ],
            "provenance": schema_triples_to_jsonld(
                result.provenance_triples
            ),
        })
