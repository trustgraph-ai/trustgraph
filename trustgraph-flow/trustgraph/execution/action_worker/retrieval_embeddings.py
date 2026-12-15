
import json
import logging
import time

from . common import BufferingActionHandler, HandlerError, term_to_str

logger = logging.getLogger(__name__)


class GraphEmbeddingsQueryHandler(BufferingActionHandler):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
        "limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "collection": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "rdf-type": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "attributes": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "entities": {"artifact-type": "EntityListArtifact"},
    }

    async def process(self, invocation, inputs):

        if "query" not in inputs:
            raise HandlerError(
                "graph-embeddings-query requires a 'query' input"
            )

        query = inputs["query"][0]["text"]
        limit = (
            int(inputs["limit"][0]["text"])
            if "limit" in inputs else 20
        )
        collection = (
            inputs["collection"][0]["text"]
            if "collection" in inputs else "default"
        )
        rdf_type = (
            inputs["rdf-type"][0]["text"]
            if "rdf-type" in inputs else ""
        )
        attributes = None
        if "attributes" in inputs:
            attributes = json.loads(inputs["attributes"][0]["text"])

        logger.info(
            f"Graph embeddings query: {query[:80]}... "
            f"collection={collection}"
        )

        embeddings = invocation.flow("embeddings-request")

        t0 = time.monotonic()

        vectors = await embeddings.embed([query], timeout=300)

        if not vectors:
            raise HandlerError("Embeddings service returned no vectors")

        graph_embeddings = invocation.flow("graph-embeddings-request")
        entities = await graph_embeddings.query(
            vector=vectors[0],
            limit=limit,
            collection=collection,
            rdf_type=rdf_type,
            attributes=attributes,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        results = [
            {
                "entity": term_to_str(e.entity) if e.entity else "",
                "score": e.score,
                "rdf_type": e.rdf_type,
                "attributes": e.attributes,
            }
            for e in entities
        ]

        logger.info(
            f"Graph embeddings query: {len(results)} matches"
        )

        cap = invocation.explain_text_limit
        query_text = query
        if len(query_text) > cap:
            query_text = query_text[:cap] + f"... [{len(query)} chars]"

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/graph-embeddings-query",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/GraphEmbeddingsQuery",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Graph Embeddings Query"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/query": [
                {"@value": query_text},
            ],
            "https://trustgraph.ai/ns/collection": [
                {"@value": collection},
            ],
            "https://trustgraph.ai/ns/queryLimit": [
                {"@value": str(limit)},
            ],
            "https://trustgraph.ai/ns/resultCount": [
                {"@value": str(len(results))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {
            "entities": {
                "entities": results,
                "query": query,
            }
        }
