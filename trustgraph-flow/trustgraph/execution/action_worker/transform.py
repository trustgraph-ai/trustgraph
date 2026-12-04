
import logging

from . common import (
    ActionHandler, BufferingActionHandler, HandlerError, term_dict_to_str,
)

logger = logging.getLogger(__name__)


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
        "items_key": "triples",
        "to_text": lambda item: " ".join([
            term_dict_to_str(item.get("s")),
            term_dict_to_str(item.get("p")),
            term_dict_to_str(item.get("o")),
        ]),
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
            return {
                "data": {
                    "artifact-type": artifact_type,
                    "artifact": merged,
                }
            }

        documents = [
            {"id": str(i), "text": to_text(item)}
            for i, item in enumerate(items)
        ]

        logger.info(
            f"Rerank: {len(documents)} {items_key} against "
            f"query {query[:80]}..."
        )

        reranker = invocation.flow("reranker-request")
        results = await reranker.rerank(
            queries=[{"id": "q", "text": query}],
            documents=documents,
            limit=top_k,
            timeout=300,
        )

        ranked_indices = [int(r.document_id) for r in results]
        reranked_items = [
            items[i] for i in ranked_indices if i < len(items)
        ]
        reranked_items = reranked_items[:top_k]

        logger.info(
            f"Rerank: {len(items)} → {len(reranked_items)} {items_key}"
        )

        result = dict(merged)
        result[items_key] = reranked_items
        return {
            "data": {
                "artifact-type": artifact_type,
                "artifact": result,
            }
        }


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

        # Stream redacted rows in batches
        batch = []
        for i, row in enumerate(rows):
            if method == "strip":
                new_row = {
                    k: v for k, v in row.items()
                    if k not in redact_columns
                }
            elif method == "mask":
                new_row = {
                    k: ("***" if k in redact_columns else v)
                    for k, v in row.items()
                }
            else:
                new_row = row

            batch.append(new_row)

            if len(batch) >= self.BATCH_SIZE or i == len(rows) - 1:
                is_final = (i == len(rows) - 1)
                await invocation.send(
                    "data",
                    {"columns": columns, "rows": batch},
                    is_final=is_final,
                )
                batch = []

        if not invocation.all_outputs_closed:
            await invocation.close("data")


class TabularJoinHandler(ActionHandler):

    BATCH_SIZE = 20

    inputs = {
        "tabular": {"artifact-type": "TabularArtifact"},
        "graph": {"artifact-type": "SubgraphArtifact"},
        "join-key": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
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
        await self._join(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _join(self, invocation, inputs):

        if "tabular" not in inputs:
            raise HandlerError(
                "tabular-join requires a 'tabular' input"
            )
        if "graph" not in inputs:
            raise HandlerError(
                "tabular-join requires a 'graph' input"
            )

        join_key = (
            inputs["join-key"][0].get("text", "id")
            if "join-key" in inputs else "id"
        )

        # Merge streamed tabular chunks
        columns = []
        rows = []
        for chunk in inputs["tabular"]:
            if not columns and chunk.get("columns"):
                columns = list(chunk["columns"])
            rows.extend(chunk.get("rows", []))

        # Merge streamed graph chunks and build index
        graph_data = {}
        for chunk in inputs["graph"]:
            for triple in chunk.get("triples", []):
                s = term_dict_to_str(triple.get("s"))
                p = term_dict_to_str(triple.get("p"))
                o = term_dict_to_str(triple.get("o"))
                if s not in graph_data:
                    graph_data[s] = {}
                graph_data[s][p] = o

        # Compute full column set upfront
        new_columns = set()
        for row in rows:
            key_value = row.get(join_key, "")
            if key_value in graph_data:
                for prop in graph_data[key_value]:
                    col_name = (
                        prop.rsplit("/", 1)[-1].rsplit("#", 1)[-1]
                    )
                    new_columns.add(col_name)

        for col_name in sorted(new_columns):
            if not any(c.get("name") == col_name for c in columns):
                columns.append({"name": col_name, "type": "string"})

        logger.info(
            f"Tabular join: {len(rows)} rows, "
            f"{len(new_columns)} new columns from graph"
        )

        # Stream enriched rows in batches
        batch = []
        for i, row in enumerate(rows):
            new_row = dict(row)
            key_value = row.get(join_key, "")
            if key_value in graph_data:
                for prop, val in graph_data[key_value].items():
                    col_name = (
                        prop.rsplit("/", 1)[-1].rsplit("#", 1)[-1]
                    )
                    new_row[col_name] = val
            batch.append(new_row)

            if len(batch) >= self.BATCH_SIZE or i == len(rows) - 1:
                is_final = (i == len(rows) - 1)
                await invocation.send(
                    "data",
                    {
                        "columns": columns,
                        "rows": batch,
                    },
                    is_final=is_final,
                )
                batch = []

        if not invocation.all_outputs_closed:
            await invocation.close("data")
