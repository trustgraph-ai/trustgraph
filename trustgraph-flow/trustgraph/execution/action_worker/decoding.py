
import logging
import time

from . common import BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)


class DocumentDecodeHandler(BufferingActionHandler):

    inputs = {
        "document-id": {"artifact-type": "TextBlobArtifact"},
        "mode": {"artifact-type": "TextBlobArtifact", "optional": True},
    }
    outputs = {
        "sections": {"artifact-type": "DocumentSectionsArtifact"},
    }

    async def process(self, invocation, inputs):

        if "document-id" not in inputs:
            raise HandlerError(
                "document-decode requires a 'document-id' input"
            )

        document_id = inputs["document-id"][0]["text"]
        mode = (
            inputs["mode"][0]["text"]
            if "mode" in inputs else "page"
        )

        logger.info(
            f"Document decode: {document_id} (mode={mode})"
        )

        decoder = invocation.flow("document-decode-request")

        t0 = time.monotonic()

        try:
            sections = await decoder.decode(
                document_id=document_id,
                mode=mode,
                timeout=600,
            )
        except Exception as e:
            raise HandlerError(
                f"Document decode failed: {e}"
            ) from e

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/document-decode",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/DocumentDecode",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Document Decode"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/documentId": [
                {"@value": document_id},
            ],
            "https://trustgraph.ai/ns/mode": [
                {"@value": mode},
            ],
            "https://trustgraph.ai/ns/sectionCount": [
                {"@value": str(len(sections))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {
            "sections": {
                "document_id": document_id,
                "sections": [
                    {
                        "document_id": s.document_id,
                        "page": s.page,
                        "section_type": s.section_type,
                    }
                    for s in sections
                ],
            }
        }
