"""
Unit tests for the agent tool of the MCP server.
"""

import os
from unittest.mock import Mock

import pytest
import trustgraph
from mcp import Client

# trustgraph-mcp isn't installed for the unit tests, import it from source
trustgraph.__path__.append(os.path.join(
    os.path.dirname(__file__), '..', '..', '..', 'trustgraph-mcp', 'trustgraph',
))

from trustgraph.mcp_server.mcp import McpServer
from trustgraph.messaging.translators.agent import AgentResponseTranslator
from trustgraph.schema import AgentResponse, Error


async def ask_agent(*responses):
    """Call the agent tool from an MCP client, with the gateway replaying
    the given responses. Returns the tool result and the log messages."""

    translator = AgentResponseTranslator()

    async def request(service, request_data, flow_id, workspace=None):
        assert service == "agent"
        assert request_data["question"] == "2+2?"
        for response in responses:
            if isinstance(response, AgentResponse):
                response = translator.encode(response)
            yield response

    async def get_manager(ctx):
        return Mock(request=request)

    server = McpServer()
    server._get_manager = get_manager

    logs = []

    async def on_log(params):
        logs.append(params.data)

    async with Client(
            server.mcp, mode="legacy", logging_callback=on_log,
    ) as client:
        result = await client.call_tool("agent", {"question": "2+2?"})

    return result, logs


class TestAgentTool:
    """Test how the agent tool reads the agent response stream."""

    async def test_answer(self):
        """The final answer is returned, other messages aren't part of it."""
        result, logs = await ask_agent(
            AgentResponse(message_type="explain", explain_id="urn:session"),
            AgentResponse(
                message_type="thought", content="add them",
                end_of_message=True,
            ),
            AgentResponse(
                message_type="observation", content="it is 4",
                end_of_message=True,
            ),
            AgentResponse(
                message_type="answer", content="4",
                end_of_message=True, end_of_dialog=True,
            ),
        )

        assert not result.is_error
        assert result.structured_content == {"answer": "4"}
        assert logs[1:] == ["Thinking: add them", "Observation: it is 4"]

    async def test_answer_in_chunks(self):
        """Answer chunks are joined until the end of the dialog."""
        result, _ = await ask_agent(
            AgentResponse(message_type="answer", content="The answer"),
            AgentResponse(message_type="answer", content=" is 4\n"),
            AgentResponse(
                message_type="answer",
                end_of_message=True, end_of_dialog=True,
            ),
        )

        assert not result.is_error
        assert result.structured_content == {"answer": "The answer is 4\n"}

    async def test_empty_answer(self):
        """An answer without any text is still an answer."""
        result, _ = await ask_agent(
            AgentResponse(
                message_type="answer",
                end_of_message=True, end_of_dialog=True,
            ),
        )

        assert not result.is_error
        assert result.structured_content == {"answer": ""}

    async def test_legacy_answer(self):
        """The older response format, with an answer key, still works."""
        result, _ = await ask_agent({"answer": "4"})

        assert not result.is_error
        assert result.structured_content == {"answer": "4"}

    @pytest.mark.parametrize("response", [
        # Agent failure
        AgentResponse(
            message_type="error", content="Too many agent iterations",
            end_of_message=True, end_of_dialog=True,
            error=Error(
                type="agent-error", message="Too many agent iterations",
            ),
        ),
        AgentResponse(
            message_type="error", content="Too many agent iterations",
            end_of_message=True, end_of_dialog=True,
        ),
        # AgentService and the gateway don't set the message type
        AgentResponse(
            end_of_message=True, end_of_dialog=True,
            error=Error(
                type="agent-error", message="Too many agent iterations",
            ),
        ),
    ])
    async def test_error(self, response):
        """The caller gets to see what went wrong."""
        result, _ = await ask_agent(
            AgentResponse(message_type="answer", content="The answer"),
            response,
        )

        assert result.is_error
        assert "Too many agent iterations" in result.content[0].text

    async def test_no_answer(self):
        """A dialog which ends without an answer is an error."""
        result, _ = await ask_agent(
            AgentResponse(
                message_type="thought", content="add them",
                end_of_message=True, end_of_dialog=True,
            ),
        )

        assert result.is_error
        assert "without an answer" in result.content[0].text
