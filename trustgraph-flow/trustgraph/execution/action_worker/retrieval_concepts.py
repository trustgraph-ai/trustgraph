
import json
import logging
import time

from rdflib import Dataset, URIRef, Literal as RdfLiteral
from rdflib.namespace import RDFS

from . common import BufferingActionHandler, ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class ConceptExtractionHandler(BufferingActionHandler):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "keywords": {"artifact-type": "KeywordsArtifact"},
    }

    async def process(self, invocation, inputs):

        if "query" not in inputs:
            raise HandlerError(
                "concept-extraction requires a 'query' input"
            )

        query = inputs["query"][0]["text"]

        logger.info(f"Concept extraction: {query[:80]}...")

        concept_extraction = invocation.flow(
            "concept-extraction-request"
        )

        t0 = time.monotonic()

        concepts = await concept_extraction.extract(
            query, timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        cap = invocation.explain_text_limit
        query_text = query
        if len(query_text) > cap:
            query_text = query_text[:cap] + f"... [{len(query)} chars]"

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/concept-extraction",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/ConceptExtraction",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Concept Extraction"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/query": [
                {"@value": query_text},
            ],
            "https://trustgraph.ai/ns/conceptCount": [
                {"@value": str(len(concepts))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {
            "keywords": {
                "keywords": concepts,
                "query": query,
            }
        }


class KnowledgeRetrievalHandler(ActionHandler):

    BATCH_SIZE = 20

    inputs = {
        "keywords": {
            "artifact-type": "KeywordsArtifact", "optional": True,
        },
        "concepts": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "entities": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "collection": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "entity-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "triple-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "max-path-length": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "edge-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "max-reranker-input": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "languages": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "graph": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "subgraph": {"artifact-type": "SubgraphArtifact"},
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
        await self._retrieve(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _retrieve(self, invocation, inputs):

        if "keywords" in inputs:
            concepts = inputs["keywords"][0].get("keywords", [])
        elif "concepts" in inputs:
            concepts = [
                c.strip()
                for c in inputs["concepts"][0]["text"].split(",")
                if c.strip()
            ]
        else:
            concepts = []

        if "entities" in inputs:
            entities = [
                e.strip()
                for e in inputs["entities"][0]["text"].split(",")
                if e.strip()
            ]
        else:
            entities = []

        if not concepts and not entities:
            raise HandlerError(
                "knowledge-retrieval requires at least one of: "
                "'keywords', 'concepts', or 'entities'"
            )

        def _int(name, default):
            if name in inputs:
                return int(inputs[name][0]["text"])
            return default

        def _text(name, default=""):
            if name in inputs:
                return inputs[name][0]["text"]
            return default

        def _list(name):
            if name in inputs:
                return [
                    v.strip()
                    for v in inputs[name][0]["text"].split(",")
                    if v.strip()
                ]
            return []

        collection = _text("collection", "default")
        entity_limit = _int("entity-limit", 50)
        triple_limit = _int("triple-limit", 30)
        max_path_length = _int("max-path-length", 2)
        edge_limit = _int("edge-limit", 25)
        max_reranker_input = _int("max-reranker-input", 350)
        languages = _list("languages")
        graph = _text("graph")

        logger.info(
            f"Knowledge retrieval: {len(concepts)} concepts, "
            f"{len(entities)} seed entities, "
            f"collection={collection}"
        )

        knowledge_retrieval = invocation.flow(
            "knowledge-retrieval-request"
        )

        t0 = time.monotonic()

        response = await knowledge_retrieval.retrieve(
            concepts=concepts or None,
            entities=entities or None,
            collection=collection,
            entity_limit=entity_limit,
            triple_limit=triple_limit,
            max_path_length=max_path_length,
            edge_limit=edge_limit,
            max_reranker_input=max_reranker_input,
            languages=languages or None,
            graph=graph,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        logger.info(
            f"Knowledge retrieval: {len(response.edges)} edges"
        )

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/knowledge-retrieval",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/KnowledgeRetrieval",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Knowledge Retrieval"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/conceptCount": [
                {"@value": str(len(concepts))},
            ],
            "https://trustgraph.ai/ns/seedEntityCount": [
                {"@value": str(len(entities))},
            ],
            "https://trustgraph.ai/ns/collection": [
                {"@value": collection},
            ],
            "https://trustgraph.ai/ns/edgeCount": [
                {"@value": str(len(response.edges))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        batch = []
        for i, e in enumerate(response.edges):
            batch.append(e)

            if len(batch) >= self.BATCH_SIZE or i == len(response.edges) - 1:
                is_final = (i == len(response.edges) - 1)

                ds = Dataset()
                for edge in batch:
                    s = URIRef(edge.s)
                    p = URIRef(edge.p)
                    o = URIRef(edge.o)
                    ds.add((s, p, o))
                    if edge.s_label:
                        ds.add((s, RDFS.label, RdfLiteral(edge.s_label)))
                    if edge.p_label:
                        ds.add((p, RDFS.label, RdfLiteral(edge.p_label)))
                    if edge.o_label:
                        ds.add((o, RDFS.label, RdfLiteral(edge.o_label)))

                jsonld = json.loads(ds.serialize(format="json-ld"))

                await invocation.send(
                    "subgraph",
                    {"graph": jsonld},
                    is_final=is_final,
                )
                batch = []

        if not invocation.all_outputs_closed:
            await invocation.close("subgraph")
