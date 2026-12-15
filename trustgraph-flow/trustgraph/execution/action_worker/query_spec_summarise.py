
import json
import logging
import time

from . common import BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)


class QuerySpecSummariseHandler(BufferingActionHandler):

    inputs = {
        "query-spec": {"artifact-type": "QuerySpecArtifact"},
        "goal": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "query-spec": {"artifact-type": "QuerySpecArtifact"},
    }

    async def process(self, invocation, inputs):

        if "query-spec" not in inputs:
            raise HandlerError(
                "query-spec-summarise requires a 'query-spec' input"
            )
        if "goal" not in inputs:
            raise HandlerError(
                "query-spec-summarise requires a 'goal' input"
            )

        spec = inputs["query-spec"][0]
        goal = inputs["goal"][0]["text"]

        logger.info(
            f"Query spec summarise: goal={goal[:80]}..."
        )

        qf = invocation.flow("query-formulation-request")

        t0 = time.monotonic()

        result = await qf.summarise(
            query_spec=json.dumps(spec),
            goal=goal,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        updated_spec = json.loads(result)

        logger.info(
            f"Query spec summarised: "
            f"group_by={updated_spec.get('group_by')}, "
            f"aggregations={len(updated_spec.get('aggregations', []))}"
        )

        cap = invocation.explain_text_limit

        def _cap(text):
            if len(text) <= cap:
                return text
            return text[:cap] + f"... [{len(text)} chars]"

        goal_text = _cap(goal)
        input_spec_json = json.dumps(spec, indent=2)
        output_spec_json = json.dumps(updated_spec, indent=2)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/query-spec-summarise",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/QuerySpecSummarise",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Query Spec Summarise"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/goal": [
                {"@value": goal_text},
            ],
            "https://trustgraph.ai/ns/inputSpec": [
                {"@value": _cap(input_spec_json)},
            ],
            "https://trustgraph.ai/ns/outputSpec": [
                {"@value": _cap(output_spec_json)},
            ],
            "https://trustgraph.ai/ns/aggregationCount": [
                {"@value": str(len(updated_spec.get("aggregations", [])))},
            ],
        }

        if updated_spec.get("group_by"):
            node["https://trustgraph.ai/ns/groupBy"] = [
                {"@value": json.dumps(updated_spec["group_by"])},
            ]

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {"query-spec": updated_spec}
