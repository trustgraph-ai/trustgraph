
import json
import logging
import time

from . common import BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)


class McpToolHandler(BufferingActionHandler):

    inputs = {
        "tool-name": {"artifact-type": "TextBlobArtifact"},
        "parameters": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "result": {
            "artifact-type": [
                "TextBlobArtifact", "CompositeArtifact",
            ],
        },
    }

    async def process(self, invocation, inputs):

        if "tool-name" not in inputs:
            raise HandlerError(
                "mcp-tool requires a 'tool-name' input"
            )

        tool_name = inputs["tool-name"][0]["text"]
        parameters = {}
        if "parameters" in inputs:
            parameters = json.loads(inputs["parameters"][0]["text"])

        logger.info(f"MCP tool invocation: {tool_name}")

        client = invocation.flow("mcp-tool-request")

        t0 = time.monotonic()

        try:
            result = await client.invoke(
                name=tool_name, parameters=parameters, timeout=300,
            )
        except TimeoutError:
            raise HandlerError(
                f"MCP tool '{tool_name}' timed out: "
                f"is the MCP tool service running?"
            )
        except Exception as e:
            raise HandlerError(
                f"MCP tool '{tool_name}' failed: {e}"
            ) from e

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/mcp-tool",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/McpTool",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "MCP Tool"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/toolName": [
                {"@value": tool_name},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        if isinstance(result, str):
            return {"result": {"text": result}}

        return {"result": result}
