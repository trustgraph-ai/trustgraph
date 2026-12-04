
import json
import logging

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

        if isinstance(result, str):
            return {
                "result": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": result},
                }
            }

        return {
            "result": {
                "artifact-type": "CompositeArtifact",
                "artifact": result,
            }
        }
