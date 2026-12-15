
import json
import logging
import time

from . common import BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)


class QueryFormulationHandler(BufferingActionHandler):

    inputs = {
        "question": {"artifact-type": "TextBlobArtifact"},
        "schema-name": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "query-spec": {"artifact-type": "QuerySpecArtifact"},
    }

    async def process(self, invocation, inputs):

        if "question" not in inputs:
            raise HandlerError(
                "query-formulation requires a 'question' input"
            )
        if "schema-name" not in inputs:
            raise HandlerError(
                "query-formulation requires a 'schema-name' input"
            )

        question = inputs["question"][0]["text"]
        schema_name = inputs["schema-name"][0]["text"]

        logger.info(
            f"Query formulation: schema={schema_name}, "
            f"question={question[:80]}..."
        )

        qf = invocation.flow("query-formulation-request")

        t0 = time.monotonic()

        query_spec_str = await qf.formulate(
            question=question,
            schema_name=schema_name,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        query_spec = json.loads(query_spec_str)

        logger.info(
            f"Query formulation: table={query_spec.get('table', '?')}, "
            f"type={query_spec.get('type', '?')}"
        )

        cap = invocation.explain_text_limit
        question_text = question
        if len(question_text) > cap:
            question_text = question_text[:cap] + f"... [{len(question)} chars]"

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        def _cap(text):
            if len(text) <= cap:
                return text
            return text[:cap] + f"... [{len(text)} chars]"

        spec_json = json.dumps(query_spec, indent=2)

        node = {
            "@id": base_uri + "/query-formulation",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/QueryFormulation",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Query Formulation"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/question": [
                {"@value": question_text},
            ],
            "https://trustgraph.ai/ns/schemaName": [
                {"@value": schema_name},
            ],
            "https://trustgraph.ai/ns/queryType": [
                {"@value": query_spec.get("type", "")},
            ],
            "https://trustgraph.ai/ns/querySpec": [
                {"@value": _cap(spec_json)},
            ],
        }

        if query_spec.get("type") == "select":
            table = query_spec.get("table", "")
            columns = query_spec.get("columns", [])
            node["https://trustgraph.ai/ns/table"] = [
                {"@value": table},
            ]
            node["https://trustgraph.ai/ns/columnCount"] = [
                {"@value": str(len(columns))},
            ]
            if query_spec.get("filters"):
                node["https://trustgraph.ai/ns/filterCount"] = [
                    {"@value": str(len(query_spec["filters"]))},
                ]
            if query_spec.get("order_by"):
                node["https://trustgraph.ai/ns/orderBy"] = [
                    {"@value": json.dumps(query_spec["order_by"])},
                ]
            if query_spec.get("limit"):
                node["https://trustgraph.ai/ns/queryLimit"] = [
                    {"@value": str(query_spec["limit"])},
                ]

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {"query-spec": query_spec}
