
import logging

from . common import ActionHandler, HandlerError, term_to_str

logger = logging.getLogger(__name__)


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
