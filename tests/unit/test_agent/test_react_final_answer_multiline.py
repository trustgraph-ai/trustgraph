"""
Multi-line plain-text Final Answer responses must preserve line breaks and
indentation in the batch ReAct parser, matching the streaming parser.
"""

import logging

import pytest
from trustgraph.agent.react.agent_manager import AgentManager
from trustgraph.agent.react.streaming_parser import StreamingReActParser
from trustgraph.agent.react.types import Final

logging.disable(logging.CRITICAL)

MULTILINE_CASES = [
    pytest.param(
        "Thought: I know two cities.\nFinal Answer: Two options:\n- Paris\n- Lyon",
        "Two options:\n- Paris\n- Lyon",
        id="bullet-list-same-line",
    ),
    pytest.param(
        "Thought: I know two cities.\nFinal Answer:\nTwo options:\n- Paris\n- Lyon",
        "Two options:\n- Paris\n- Lyon",
        id="answer-starts-on-next-line",
    ),
    pytest.param(
        "Thought: Show code.\nFinal Answer: Example:\n    def add(a, b):\n        return a + b",
        "Example:\n    def add(a, b):\n        return a + b",
        id="indented-code-block",
    ),
    pytest.param(
        "Thought: Show fenced code.\nFinal Answer: Snippet:\n```python\n    def add(a, b):\n        return a + b\n```\nDone.",
        "Snippet:\n```python\n    def add(a, b):\n        return a + b\n```\nDone.",
        id="fenced-code-block",
    ),
    pytest.param(
        "Thought: Compare cities.\nFinal Answer:\n| City | Country |\n|------|---------|\n| Paris | France |\n| Lyon | France |",
        "| City | Country |\n|------|---------|\n| Paris | France |\n| Lyon | France |",
        id="markdown-table",
    ),
    pytest.param(
        "Thought: Two paragraphs.\nFinal Answer: First paragraph.\n\nSecond paragraph.",
        "First paragraph.\n\nSecond paragraph.",
        id="blank-line-paragraphs",
    ),
    pytest.param(
        "Thought: Simple.\nFinal Answer: Paris.",
        "Paris.",
        id="single-line-answer",
    ),
]


def _stream(text, size):
    parser = StreamingReActParser()
    for i in range(0, len(text), size):
        parser.feed(text[i:i + size])
    parser.finalize()
    return parser.get_result()


@pytest.mark.parametrize("text,expected", MULTILINE_CASES)
def test_batch_parser_preserves_multiline_final_answer(text, expected):
    result = AgentManager(tools={}).parse_react_response(text)
    assert isinstance(result, Final)
    assert result.final == expected


@pytest.mark.parametrize("text,expected", MULTILINE_CASES)
@pytest.mark.parametrize("size", [1, 7, 1000])
def test_batch_and_streaming_parsers_match(text, expected, size):
    batch_result = AgentManager(tools={}).parse_react_response(text)
    stream_result = _stream(text, size)
    assert isinstance(batch_result, Final)
    assert isinstance(stream_result, Final)
    assert batch_result.final == expected
    assert batch_result.final == stream_result.final


@pytest.mark.parametrize("delimiter", ["Thought: Trailing", "Action: some_tool"])
def test_batch_parser_stops_before_following_delimiter(delimiter):
    text = (
        "Thought: Done.\n"
        "Final Answer: Line one\n"
        "  Line two\n"
        "\n"
        f"{delimiter}"
    )
    result = AgentManager(tools={}).parse_react_response(text)
    assert isinstance(result, Final)
    assert result.final == "Line one\n  Line two"
