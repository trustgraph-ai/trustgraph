
import logging
import time

from . common import (
    ActionHandler, BufferingActionHandler, HandlerError,
)

logger = logging.getLogger(__name__)


def _jsonld_node_to_text(node):
    parts = []
    node_id = node.get("@id", "")
    if node_id:
        parts.append(node_id.rsplit("/", 1)[-1].rsplit("#", 1)[-1])
    for key, values in node.items():
        if key in ("@id", "@type", "@graph"):
            continue
        if not isinstance(values, list):
            continue
        for v in values:
            if isinstance(v, dict):
                val = v.get("@value") or v.get("@id", "")
                if val:
                    parts.append(str(val))
    return " ".join(parts)


_RERANK_SERIALISERS = {
    "EntityListArtifact": {
        "items_key": "entities",
        "to_text": lambda item: " ".join(filter(None, [
            item.get("entity", ""),
            " ".join(item.get("rdf_type", [])),
            " ".join(
                f"{k}={v}" for k, v in item.get("attributes", {}).items()
            ),
        ])),
    },
    "SubgraphArtifact": {
        "items_key": "graph",
        "to_text": _jsonld_node_to_text,
    },
    "KeywordsArtifact": {
        "items_key": "keywords",
        "to_text": lambda item: item,
    },
}


class RerankHandler(BufferingActionHandler):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
        "data": {
            "artifact-type": [
                "EntityListArtifact",
                "SubgraphArtifact",
                "KeywordsArtifact",
            ],
        },
        "top-k": {"artifact-type": "TextBlobArtifact", "optional": True},
    }
    outputs = {
        "data": {
            "artifact-type": [
                "EntityListArtifact",
                "SubgraphArtifact",
                "KeywordsArtifact",
            ],
        },
    }

    async def process(self, invocation, inputs):

        if "query" not in inputs:
            raise HandlerError("rerank requires a 'query' input")
        if "data" not in inputs:
            raise HandlerError("rerank requires a 'data' input")

        query = inputs["query"][0]["text"]
        top_k = (
            int(inputs["top-k"][0]["text"])
            if "top-k" in inputs else 10
        )

        # Merge streamed data chunks
        merged = {}
        for chunk in inputs["data"]:
            for key, val in chunk.items():
                if isinstance(val, list):
                    if key not in merged:
                        merged[key] = []
                    merged[key].extend(val)
                elif key not in merged:
                    merged[key] = val

        serialiser = None
        artifact_type = None
        for atype, ser in _RERANK_SERIALISERS.items():
            if ser["items_key"] in merged:
                artifact_type = atype
                serialiser = ser
                break

        if serialiser is None:
            raise HandlerError(
                "rerank input data does not match any known "
                "artifact structure"
            )

        items_key = serialiser["items_key"]
        to_text = serialiser["to_text"]
        items = merged.get(items_key, [])

        if not items:
            return {"data": merged}

        documents = [
            {"id": str(i), "text": to_text(item)}
            for i, item in enumerate(items)
        ]

        logger.info(
            f"Rerank: {len(documents)} {items_key} against "
            f"query {query[:80]}..."
        )

        reranker = invocation.flow("reranker-request")

        t0 = time.monotonic()

        results = await reranker.rerank(
            queries=[{"id": "q", "text": query}],
            documents=documents,
            limit=top_k,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        ranked_indices = [int(r.document_id) for r in results]
        reranked_items = [
            items[i] for i in ranked_indices if i < len(items)
        ]
        reranked_items = reranked_items[:top_k]

        logger.info(
            f"Rerank: {len(items)} → {len(reranked_items)} {items_key}"
        )

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/rerank",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/Rerank",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Rerank"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/inputCount": [
                {"@value": str(len(items))},
            ],
            "https://trustgraph.ai/ns/resultCount": [
                {"@value": str(len(reranked_items))},
            ],
            "https://trustgraph.ai/ns/topK": [
                {"@value": str(top_k)},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        result = dict(merged)
        result[items_key] = reranked_items
        return {"data": result}


REDACT_METHODS = ("strip", "mask")


class TabularRedactHandler(ActionHandler):

    BATCH_SIZE = 20

    inputs = {
        "data": {"artifact-type": "TabularArtifact"},
        "columns": {"artifact-type": "TextBlobArtifact"},
        "method": {"artifact-type": "TextBlobArtifact", "optional": True},
    }
    outputs = {
        "data": {"artifact-type": "TabularArtifact"},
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
        await self._redact(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _redact(self, invocation, inputs):

        if "data" not in inputs:
            raise HandlerError(
                "tabular-redact requires a 'data' input"
            )
        if "columns" not in inputs:
            raise HandlerError(
                "tabular-redact requires a 'columns' input"
            )

        redact_columns = [
            c.strip()
            for c in inputs["columns"][0]["text"].split(",")
            if c.strip()
        ]

        method = (
            inputs["method"][0].get("text", "strip")
            if "method" in inputs else "strip"
        )

        if method not in REDACT_METHODS:
            raise HandlerError(
                f"tabular-redact method must be one of "
                f"{', '.join(REDACT_METHODS)}, not {method!r}"
            )

        # Merge streamed tabular chunks
        columns = []
        rows = []
        for chunk in inputs["data"]:
            if not columns and chunk.get("columns"):
                columns = list(chunk["columns"])
            rows.extend(chunk.get("rows", []))

        if method == "strip":
            columns = [
                c for c in columns
                if c.get("name") not in redact_columns
            ]

        logger.info(
            f"Tabular redact: {len(redact_columns)} columns, "
            f"method={method}"
        )

        t0 = time.monotonic()

        # Stream redacted rows in batches
        batch = []
        for i, row in enumerate(rows):
            if method == "strip":
                new_row = {
                    k: v for k, v in row.items()
                    if k not in redact_columns
                }
            else:
                new_row = {
                    k: ("***" if k in redact_columns else v)
                    for k, v in row.items()
                }

            batch.append(new_row)

            if len(batch) >= self.BATCH_SIZE or i == len(rows) - 1:
                is_final = (i == len(rows) - 1)
                await invocation.send(
                    "data",
                    {"columns": columns, "rows": batch},
                    is_final=is_final,
                )
                batch = []

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/tabular-redact",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/TabularRedact",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Tabular Redact"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/redactMethod": [
                {"@value": method},
            ],
            "https://trustgraph.ai/ns/redactColumnCount": [
                {"@value": str(len(redact_columns))},
            ],
            "https://trustgraph.ai/ns/rowCount": [
                {"@value": str(len(rows))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        if not invocation.all_outputs_closed:
            await invocation.close("data")

