
import json
import logging
import time

from . common import (
    ActionHandler, HandlerError, term_to_str, schema_triples_to_jsonld,
)

logger = logging.getLogger(__name__)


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
        t0 = time.monotonic()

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
                jsonld = schema_triples_to_jsonld(resp.triples)
                await invocation.send(
                    "result",
                    {
                        "artifact-type": "SubgraphArtifact",
                        "graph": jsonld,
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

        duration_ms = int((time.monotonic() - t0) * 1000)

        logger.info(
            f"SPARQL query: {total} rows streamed"
        )

        await self._emit_explain_detail(
            invocation, query, collection, limit, total, duration_ms,
        )

        if not invocation.all_outputs_closed:
            await invocation.close("result")

    async def _emit_explain_detail(
        self, invocation, query, collection, limit, total, duration_ms,
    ):
        cap = invocation.explain_text_limit

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        query_text = query
        if len(query_text) > cap:
            query_text = query_text[:cap] + f"... [{len(query)} chars]"

        node = {
            "@id": base_uri + "/sparql-query",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/SparqlQuery",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "SPARQL Query"},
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
                {"@value": str(total)},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})
