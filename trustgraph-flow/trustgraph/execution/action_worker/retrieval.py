
import json
import logging

from trustgraph.schema import TraversalStep

from . common import (
    ActionHandler, BufferingActionHandler, HandlerError,
    term_to_str, schema_term_to_dict, term_dict_to_str,
)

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

        concepts = await concept_extraction.extract(
            query, timeout=300,
        )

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

        triples = [
            {
                "s": {"type": "iri", "iri": e.s},
                "p": {"type": "iri", "iri": e.p},
                "o": {"type": "iri", "iri": e.o},
                "s_label": e.s_label, "p_label": e.p_label,
                "o_label": e.o_label,
                "score": e.score, "concept": e.concept,
            }
            for e in response.edges
        ]

        logger.info(
            f"Knowledge retrieval: {len(triples)} triples"
        )

        batch = []
        for i, triple in enumerate(triples):
            batch.append(triple)

            if len(batch) >= self.BATCH_SIZE or i == len(triples) - 1:
                is_final = (i == len(triples) - 1)
                await invocation.send(
                    "subgraph",
                    {"triples": batch},
                    is_final=is_final,
                )
                batch = []

        if not invocation.all_outputs_closed:
            await invocation.close("subgraph")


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
            timeout=300,
            chunk_callback=on_chunk,
        )

        logger.info("Graph RAG query: streaming complete")

        if not invocation.all_outputs_closed:
            await invocation.close("response")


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

        return {
            "entities": {
                "entities": results,
                "query": query,
            }
        }


class EntityTriplesQueryHandler(ActionHandler):

    inputs = {
        "entity-list": {
            "artifact-type": "EntityListArtifact", "optional": True,
        },
        "entity": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "entities": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "direction": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "collection": {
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
        await self._query(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _query(self, invocation, inputs):

        entity_uris = []

        if "entity-list" in inputs:
            entity_uris = [
                e.get("entity", "")
                for e in inputs["entity-list"][0].get("entities", [])
                if e.get("entity")
            ]
        else:
            if "entity" in inputs:
                entity_uris.append(
                    inputs["entity"][0]["text"].strip()
                )
            if "entities" in inputs:
                entity_uris.extend(
                    e.strip()
                    for e in inputs["entities"][0]["text"].split(",")
                    if e.strip()
                )

        if not entity_uris:
            raise HandlerError(
                "entity-triples-query requires at least one of: "
                "'entity-list', 'entity', or 'entities'"
            )

        limit = (
            int(inputs["limit"][0].get("text", "50"))
            if "limit" in inputs else 50
        )
        direction = (
            inputs["direction"][0].get("text", "both")
            if "direction" in inputs else "both"
        )
        collection = (
            inputs["collection"][0].get("text", "default")
            if "collection" in inputs else "default"
        )
        g = (
            inputs["graph"][0].get("text")
            if "graph" in inputs else None
        )

        logger.info(
            f"Entity triples query: {len(entity_uris)} entities, "
            f"limit={limit}, direction={direction}, "
            f"collection={collection}"
        )

        triples_client = invocation.flow("triples-request")
        seen = set()
        total = 0

        queries = []
        for entity_uri in entity_uris:
            if direction in ("outbound", "both"):
                queries.append(dict(s=entity_uri))
            if direction in ("inbound", "both"):
                queries.append(dict(o=entity_uri))

        for qi, qargs in enumerate(queries):
            is_last_query = (qi == len(queries) - 1)

            async def on_batch(batch, is_final, _last=is_last_query):
                nonlocal total

                triples = []
                for t in batch:
                    key = (
                        term_to_str(t.s), term_to_str(t.p),
                        term_to_str(t.o),
                    )
                    if key not in seen:
                        seen.add(key)
                        triples.append({
                            "s": _value_to_dict(t.s),
                            "p": _value_to_dict(t.p),
                            "o": _value_to_dict(t.o),
                        })

                total += len(triples)

                send_final = is_final and _last

                if triples or send_final:
                    await invocation.send(
                        "subgraph",
                        {"triples": triples} if triples else None,
                        is_final=send_final,
                    )

            await triples_client.query_stream(
                **qargs,
                limit=limit,
                collection=collection,
                g=g,
                timeout=300,
                batch_callback=on_batch,
            )

        logger.info(
            f"Entity triples query: {total} unique triples streamed"
        )

        if not invocation.all_outputs_closed:
            await invocation.close("subgraph")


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


class TriplesQueryHandler(ActionHandler):

    inputs = {
        "s": {"artifact-type": "TextBlobArtifact", "optional": True},
        "p": {"artifact-type": "TextBlobArtifact", "optional": True},
        "o": {"artifact-type": "TextBlobArtifact", "optional": True},
        "limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "collection": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "graph": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "languages": {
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
        await self._query(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _query(self, invocation, inputs):

        s = inputs["s"][0].get("text") if "s" in inputs else None
        p = inputs["p"][0].get("text") if "p" in inputs else None
        o = inputs["o"][0].get("text") if "o" in inputs else None

        limit = (
            int(inputs["limit"][0].get("text", "10000"))
            if "limit" in inputs else 10000
        )
        collection = (
            inputs["collection"][0].get("text", "default")
            if "collection" in inputs else "default"
        )
        g = (
            inputs["graph"][0].get("text")
            if "graph" in inputs else None
        )
        languages = []
        if "languages" in inputs:
            languages = [
                v.strip()
                for v in inputs["languages"][0].get(
                    "text", ""
                ).split(",")
                if v.strip()
            ]

        logger.info(
            f"Triples query: s={s}, p={p}, o={o}, "
            f"limit={limit}, collection={collection}"
        )

        triples_client = invocation.flow("triples-request")

        def triple_to_dict(t):
            return {
                "s": _value_to_dict(t.s),
                "p": _value_to_dict(t.p),
                "o": _value_to_dict(t.o),
            }

        total = 0

        async def on_batch(batch, is_final):

            nonlocal total

            triples = []
            for t in batch:
                if languages:
                    o_val = t.o
                    if (hasattr(o_val, 'is_literal')
                            and o_val.is_literal()
                            and hasattr(o_val, 'language')
                            and o_val.language
                            and o_val.language not in languages):
                        continue
                triples.append(triple_to_dict(t))

            total += len(triples)

            if triples or is_final:
                await invocation.send(
                    "subgraph",
                    {"triples": triples} if triples else None,
                    is_final=is_final,
                )

        await triples_client.query_stream(
            s=s, p=p, o=o,
            limit=limit,
            collection=collection,
            g=g,
            timeout=300,
            batch_callback=on_batch,
        )

        logger.info(
            f"Triples query: {total} triples streamed"
            + (f" (filtered by languages: {languages})"
               if languages else "")
        )

        if not invocation.all_outputs_closed:
            await invocation.close("subgraph")


def _value_to_dict(val):
    if val is None:
        return None
    if hasattr(val, 'is_uri') and val.is_uri():
        return {"type": "iri", "iri": str(val)}
    if hasattr(val, 'is_literal') and val.is_literal():
        d = {"type": "literal", "value": str(val)}
        if hasattr(val, 'language') and val.language:
            d["language"] = val.language
        if hasattr(val, 'datatype') and val.datatype:
            d["datatype"] = val.datatype
        return d
    return {"type": "literal", "value": str(val)}


class SparqlQueryHandler(ActionHandler):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
        "variables": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "collection": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "limit": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "result": {
            "artifact-type": [
                "TextBlobArtifact",
                "SubgraphArtifact",
                "TabularArtifact",
            ],
        },
    }

    def __init__(self):
        self._buffers = {}

    @staticmethod
    def _format_sparql_value(spec):
        if isinstance(spec, str):
            raise HandlerError(
                "SPARQL variable must be a typed object, "
                "not a bare string"
            )
        vtype = spec.get("type", "")
        value = spec.get("value", "")
        if vtype == "iri":
            escaped = value.replace("\\", "\\\\").replace(">", "\\>")
            return f"<{escaped}>"
        elif vtype == "literal":
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            lang = spec.get("language", "")
            datatype = spec.get("datatype", "")
            if lang:
                return f'"{escaped}"@{lang}'
            elif datatype:
                dt_escaped = datatype.replace("\\", "\\\\").replace(
                    ">", "\\>",
                )
                return f'"{escaped}"^^<{dt_escaped}>'
            return f'"{escaped}"'
        else:
            raise HandlerError(
                f"SPARQL variable type must be 'iri' or 'literal', "
                f"got '{vtype}'"
            )

    @classmethod
    def _substitute_variables(cls, query, variables):
        for name, spec in variables.items():
            sparql_value = cls._format_sparql_value(spec)
            query = query.replace(f"${name}", sparql_value)
        return query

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
            raise HandlerError("SPARQL query requires a 'query' input")

        query = inputs["query"][0]["text"]

        if "variables" in inputs:
            variables = json.loads(inputs["variables"][0]["text"])
            query = self._substitute_variables(query, variables)

        collection = (
            inputs["collection"][0].get("text", "default")
            if "collection" in inputs else "default"
        )
        limit = (
            int(inputs["limit"][0].get("text", "10000"))
            if "limit" in inputs else 10000
        )

        logger.info(
            f"SPARQL query: {query[:80]}... "
            f"collection={collection}, limit={limit}"
        )

        sparql = invocation.flow("sparql-request")

        total = 0

        async def on_response(resp, is_final):
            nonlocal total

            if resp.query_type == "ask":
                await invocation.send(
                    "result",
                    {
                        "artifact-type": "TextBlobArtifact",
                        "text": "yes" if resp.ask_result else "no",
                    },
                    is_final=True,
                )
                return

            if resp.query_type in ("construct", "describe"):
                triples = [
                    {
                        "s": schema_term_to_dict(t.s),
                        "p": schema_term_to_dict(t.p),
                        "o": schema_term_to_dict(t.o),
                    }
                    for t in resp.triples
                ]
                await invocation.send(
                    "result",
                    {
                        "artifact-type": "SubgraphArtifact",
                        "triples": triples,
                    },
                    is_final=True,
                )
                return

            # SELECT — stream rows in batches
            rows = []
            for binding in resp.bindings:
                row = {}
                for var, val in zip(resp.variables, binding.values):
                    row[var] = term_to_str(val) if val else ""
                rows.append(row)

            total += len(rows)

            columns = [
                {"name": v, "type": "string"}
                for v in resp.variables
            ]

            if rows or is_final:
                await invocation.send(
                    "result",
                    {
                        "artifact-type": "TabularArtifact",
                        "columns": columns,
                        "rows": rows,
                    } if rows else None,
                    is_final=is_final,
                )

        await sparql.query_stream(
            query=query,
            collection=collection,
            limit=limit,
            timeout=300,
            batch_callback=on_response,
        )

        logger.info(
            f"SPARQL query: {total} rows streamed"
        )

        if not invocation.all_outputs_closed:
            await invocation.close("result")
