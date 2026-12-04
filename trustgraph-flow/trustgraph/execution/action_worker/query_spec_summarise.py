
import json
import logging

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

        result = await qf.summarise(
            query_spec=json.dumps(spec),
            goal=goal,
            timeout=300,
        )

        updated_spec = json.loads(result)

        logger.info(
            f"Query spec summarised: "
            f"group_by={updated_spec.get('group_by')}, "
            f"aggregations={len(updated_spec.get('aggregations', []))}"
        )

        return {"query-spec": updated_spec}
