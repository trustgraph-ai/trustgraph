
import logging
import time

from . common import (
    ActionHandler, HandlerError, schema_term_to_dict,
    schema_triples_to_jsonld,
)

logger = logging.getLogger(__name__)


ALL_OUTPUTS = {
    "graph": {"artifact-type": "SubgraphArtifact"},
    "entity-contexts": {"artifact-type": "EntityContextsArtifact"},
    "provenance": {"artifact-type": "SubgraphArtifact"},
}


class ExtractionHandler(ActionHandler):

    inputs = {
        "text": {"artifact-type": "TextBlobArtifact", "optional": True},
        "document-id": {
            "artifact-type": "DocumentReferenceArtifact", "optional": True,
        },
        "ontology-ids": {
            "artifact-type": "OntologySelectionArtifact", "optional": True,
        },
    }

    def __init__(self, flow_name, output_ports=None):
        self.flow_name = flow_name
        self.outputs = {
            k: v for k, v in ALL_OUTPUTS.items()
            if output_ports is None or k in output_ports
        }

    async def on_input(self, invocation, port, artifact, is_final):
        if artifact is None:
            return

        text = ""
        document_id = ""
        ontology_ids = None

        if port == "text":
            text = artifact.get("text", "")
        elif port == "document-id":
            document_id = artifact.get("document-id", "")
        elif port == "ontology-ids":
            invocation.state["ontology_ids"] = artifact.get(
                "ontology-ids", []
            )
            return

        if not text and not document_id:
            return

        ontology_ids = invocation.state.get("ontology_ids")

        await self._extract(invocation, text, document_id, ontology_ids)

    async def on_inputs_complete(self, invocation):
        await invocation.close()

    async def on_timeout(self, invocation):
        pass

    async def _extract(self, invocation, text, document_id, ontology_ids=None):

        logger.info(
            f"Extraction via {self.flow_name}: "
            f"{len(text)} chars, doc={document_id}"
        )

        extractor = invocation.flow(self.flow_name)

        t0 = time.monotonic()

        try:
            result = await extractor.extract(
                text=text,
                document_id=document_id,
                ontology_ids=ontology_ids,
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

        duration_ms = int((time.monotonic() - t0) * 1000)

        def encode_entity_context(ec):
            d = {
                "entity": schema_term_to_dict(ec.entity),
                "context": ec.context,
            }
            if ec.chunk_id:
                d["chunk_id"] = ec.chunk_id
            return d

        await invocation.send("graph", {
            "graph": schema_triples_to_jsonld(result.triples),
        })

        if "entity-contexts" in self.outputs:
            await invocation.send("entity-contexts", {
                "entity-contexts": [
                    encode_entity_context(ec)
                    for ec in result.entity_contexts
                ],
            })

        await invocation.send("provenance", {
            "graph": schema_triples_to_jsonld(
                result.provenance_triples
            ),
        })

        await self._emit_explain_detail(
            invocation, text, document_id, result, duration_ms,
        )

    async def _emit_explain_detail(
        self, invocation, text, document_id, result, duration_ms,
    ):

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/extraction",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/Extraction",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Extraction"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/extractor": [
                {"@value": self.flow_name},
            ],
            "https://trustgraph.ai/ns/inputLength": [
                {"@value": str(len(text))},
            ],
            "https://trustgraph.ai/ns/tripleCount": [
                {"@value": str(len(result.triples))},
            ],
            "https://trustgraph.ai/ns/entityContextCount": [
                {"@value": str(len(result.entity_contexts))},
            ],
            "https://trustgraph.ai/ns/provenanceTripleCount": [
                {"@value": str(len(result.provenance_triples))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        if document_id:
            node["https://trustgraph.ai/ns/documentId"] = [
                {"@value": document_id},
            ]

        await invocation.send("explain", {"graph": [node]})

