
import logging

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
