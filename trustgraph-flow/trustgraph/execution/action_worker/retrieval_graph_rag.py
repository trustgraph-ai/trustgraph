
import json
import logging

from trustgraph.schema import TraversalStep
from trustgraph.encoding.jsonld import triples_to_jsonld

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class GraphRagQueryHandler(ActionHandler):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
        "collection": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "entity-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "triple-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "max-subgraph-size": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "max-path-length": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "edge-score-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "edge-limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "max-reranker-input": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "grounding-seeds": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "graph-seeds": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "languages": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "traversal-instructions": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "graph": {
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
                "graph-rag-query requires a 'query' input"
            )

        query = inputs["query"][0]["text"]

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
        entity_limit = _int("entity-limit", 0)
        triple_limit = _int("triple-limit", 0)
        max_subgraph_size = _int("max-subgraph-size", 0)
        max_path_length = _int("max-path-length", 0)
        edge_score_limit = _int("edge-score-limit", 0)
        edge_limit = _int("edge-limit", 0)
        max_reranker_input = _int("max-reranker-input", 0)
        grounding_seeds = _list("grounding-seeds")
        graph_seeds = _list("graph-seeds")
        languages = _list("languages")
        graph = _text("graph") or None

        traversal_instructions = None
        if "traversal-instructions" in inputs:
            raw = json.loads(
                inputs["traversal-instructions"][0]["text"]
            )
            traversal_instructions = []
            for i, item in enumerate(raw):
                if not isinstance(item, dict):
                    raise HandlerError(
                        f"traversal-instructions[{i}] must be "
                        f"an object"
                    )
                traversal_instructions.append(TraversalStep(
                    types=item.get("types", []),
                    relationships=item.get("relationships", []),
                    graphs=item.get("graphs", []),
                ))

        logger.info(
            f"Graph RAG query: {query[:80]}... "
            f"collection={collection}"
        )

        graph_rag = invocation.flow("graph-rag-request")

        async def on_chunk(text, end_of_stream):
            if text:
                await invocation.send(
                    "response",
                    {"text": text},
                    is_final=end_of_stream,
                )
            elif end_of_stream:
                await invocation.send(
                    "response", None, is_final=True,
                )

        async def on_explain(explain_id, explain_graph, explain_triples):
            if explain_triples:
                jsonld = triples_to_jsonld(explain_triples)
                await invocation.send_explain({"graph": jsonld})

        await graph_rag.rag(
            query=query,
            collection=collection,
            entity_limit=entity_limit,
            triple_limit=triple_limit,
            max_subgraph_size=max_subgraph_size,
            max_path_length=max_path_length,
            edge_score_limit=edge_score_limit,
            edge_limit=edge_limit,
            max_reranker_input=max_reranker_input,
            grounding_seeds=grounding_seeds or None,
            graph_seeds=graph_seeds or None,
            languages=languages or None,
            traversal_instructions=traversal_instructions,
            graph=graph,
            timeout=invocation.rag_timeout,
            chunk_callback=on_chunk,
            explain_callback=on_explain,
            parent_uri=invocation.parent_uri,
        )

        logger.info("Graph RAG query: streaming complete")

        if not invocation.all_outputs_closed:
            await invocation.close("response")
