
import json
import logging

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

        query_spec_str = await qf.formulate(
            question=question,
            schema_name=schema_name,
            timeout=300,
        )

        query_spec = json.loads(query_spec_str)

        logger.info(
            f"Query formulation: table={query_spec.get('table', '?')}, "
            f"type={query_spec.get('type', '?')}"
        )

        return {"query-spec": query_spec}
