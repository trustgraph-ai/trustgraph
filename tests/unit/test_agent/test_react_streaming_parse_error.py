"""
Regression tests for streaming ReAct parse error recovery in AgentManager.reason().

When StreamingReActParser raises ValueError during parser.feed() (e.g. malformed
Args JSON) or parser.finalize() (e.g. truncated/incomplete output), reason()
must catch it and return an Action with name="__parse_error__" rather than
crashing the agent session, matching the non-streaming path.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from trustgraph.agent.react.agent_manager import AgentManager
from trustgraph.agent.react.types import Action


def _make_streaming_context(chunks, prompt_result=None):
    """Build a mock context whose prompt-request client streams the given chunks."""
    if prompt_result is None:
        prompt_result = SimpleNamespace(
            text="".join(chunks),
            in_token=10,
            out_token=20,
            model="test-model",
        )

    async def fake_agent_react(variables, streaming=False, chunk_callback=None):
        for i, chunk in enumerate(chunks):
            await chunk_callback(chunk, i == len(chunks) - 1)
        return prompt_result

    client = MagicMock()
    client.agent_react = AsyncMock(side_effect=fake_agent_react)

    context = MagicMock(return_value=client)
    return context, client


@pytest.mark.asyncio
async def test_streaming_malformed_args_json_returns_parse_error():
    """Malformed JSON in Args: raises ValueError in parser.feed() and returns __parse_error__."""
    chunks = [
        "Thought: I should search for the answer.\n",
        "Action: search\n",
        "Args: {not valid json}\n",
    ]
    context, _ = _make_streaming_context(chunks)
    agent = AgentManager(tools={})
    # Seed a stale _last_prompt_result from a prior turn to verify it is cleared
    agent._last_prompt_result = SimpleNamespace(in_token=99, out_token=88, model="stale")

    result = await agent.reason(
        question="What is the capital of France?",
        history=[],
        context=context,
        streaming=True,
        think=AsyncMock(),
    )

    assert isinstance(result, Action)
    assert result.name == "__parse_error__"
    assert result.arguments == {}
    assert result.tool_error
    assert "Invalid JSON in Args" in result.tool_error
    assert agent._last_prompt_result is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks",
    [
        # Truncated after Thought (no Action or Final Answer)
        ["Thought: I am thinking about this", " but the stream cuts off"],
        # Truncated inside Args JSON (unclosed brace)
        ["Thought: Need a tool.\n", "Action: search\n", 'Args: {"query": "unterminated'],
        # Unrecognized output with no ReAct delimiters at all
        ["Here is a plain response without any ReAct format."],
    ],
)
async def test_streaming_truncated_output_returns_parse_error(chunks):
    """Truncated/incomplete streaming output raises ValueError in parser.finalize() and returns __parse_error__."""
    context, _ = _make_streaming_context(chunks)
    agent = AgentManager(tools={})

    result = await agent.reason(
        question="What is the capital of France?",
        history=[],
        context=context,
        streaming=True,
        think=AsyncMock(),
    )

    assert isinstance(result, Action)
    assert result.name == "__parse_error__"
    assert result.arguments == {}
    assert result.tool_error
    assert "LLM parse error:" in result.tool_error


@pytest.mark.asyncio
async def test_react_streaming_parse_error_allows_self_correction():
    """react(..., streaming=True) handles __parse_error__ cleanly via observe() without crashing."""
    chunks = [
        "Thought: Calling tool.\n",
        "Action: search\n",
        "Args: {bad_json}\n",
    ]
    context, _ = _make_streaming_context(chunks)
    agent = AgentManager(tools={})
    think = AsyncMock()
    observe = AsyncMock()

    result = await agent.react(
        question="Test question",
        history=[],
        think=think,
        observe=observe,
        context=context,
        streaming=True,
    )

    assert isinstance(result, Action)
    assert result.name == "__parse_error__"
    assert result.tool_error
    assert result.observation.startswith("Error: ")
    observe.assert_awaited_once_with(result.observation, is_final=True)
