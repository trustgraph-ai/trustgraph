"""
ERP Finance Remote Action Service - mock ERP finance data source.

Demonstrates a remote action service returning structured tabular
artifacts with streaming output.  In production this would connect
to a real ERP system; here it returns sample budget-vs-actual data.

Inputs:
    query: TextBlobArtifact with the finance query string.

Outputs:
    results: TabularArtifact with budget/actual/variance rows.

Example remote-action config:
{
    "erp-finance-query": "{
        \"request-topic\": \"request:tg:erp-finance\",
        \"response-topic\": \"response:tg:erp-finance\"
    }"
}
"""

import logging
import time

from ... base import RemoteActionService

logger = logging.getLogger(__name__)

default_ident = "erp-finance-action-service"
default_topic = "erp-finance"

BATCH_SIZE = 20

MOCK_COLUMNS = [
    {"name": "cost_centre", "type": "string"},
    {"name": "department", "type": "string"},
    {"name": "budget_q3", "type": "number"},
    {"name": "actual_q3", "type": "number"},
    {"name": "variance", "type": "number"},
]

MOCK_ROWS = [
    {
        "cost_centre": "CC-1001",
        "department": "Engineering",
        "budget_q3": "500000",
        "actual_q3": "485000",
        "variance": "-15000",
    },
    {
        "cost_centre": "CC-1002",
        "department": "Research",
        "budget_q3": "300000",
        "actual_q3": "312000",
        "variance": "12000",
    },
    {
        "cost_centre": "CC-1003",
        "department": "Operations",
        "budget_q3": "750000",
        "actual_q3": "743000",
        "variance": "-7000",
    },
]


class Processor(RemoteActionService):

    inputs = {
        "query": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "results": {"artifact-type": "TabularArtifact"},
    }

    def __init__(self, **params):
        super(Processor, self).__init__(**params)
        logger.info("ERP finance action service initialized")

    async def process(self, invocation, inputs):

        query = ""
        if "query" in inputs:
            query = inputs["query"][0].get("text", "")

        logger.info(
            f"ERP finance query (mock): {query[:80]}..."
        )

        t0 = time.monotonic()

        rows = list(MOCK_ROWS)

        for i in range(0, len(rows), BATCH_SIZE):
            batch = rows[i:i + BATCH_SIZE]
            is_final = (i + BATCH_SIZE >= len(rows))

            await invocation.send(
                "results",
                {"columns": MOCK_COLUMNS, "rows": batch},
                is_final=is_final,
            )

        duration_ms = int((time.monotonic() - t0) * 1000)

        cap = invocation.explain_text_limit

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}"
               f":{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/erp-finance-query",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/ErpFinanceQuery",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "ERP Finance Query"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/query": [
                {"@value": query[:cap] if query else "(none)"},
            ],
            "https://trustgraph.ai/ns/resultCount": [
                {"@value": str(len(rows))},
            ],
            "https://trustgraph.ai/ns/columnCount": [
                {"@value": str(len(MOCK_COLUMNS))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send_explain({"graph": [node]})

        if not invocation.all_outputs_closed:
            await invocation.close()

        return None

    @staticmethod
    def add_args(parser):
        RemoteActionService.add_args(parser)
        for action in parser._actions:
            if '--topic' in action.option_strings:
                action.default = default_topic
                break


def run():
    Processor.launch(default_ident, __doc__)
