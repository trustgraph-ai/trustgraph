"""
A plain-text Final Answer that spans several lines must keep its line breaks
in the batch ReAct parser, as the streaming parser already does.

The parser joined every line with a space, so a Markdown list, table or code
block in the answer came back as one run-on line ("- a - b"), and an answer
that started on the line after "Final Answer:" gained a leading space.
"""

import logging

from trustgraph.agent.react.agent_manager import AgentManager
from trustgraph.agent.react.types import Final

logging.disable(logging.CRITICAL)


def parse(text):
    result = AgentManager(tools={}).parse_react_response(text)
    assert isinstance(result, Final)
    return result.final


def test_multiline_answer_keeps_line_breaks():
    text = (
        "Thought: I know the answer\n"
        "Final Answer: Two options:\n"
        "- Paris\n"
        "- Lyon"
    )
    assert parse(text) == "Two options:\n- Paris\n- Lyon"


def test_answer_starting_on_next_line_has_no_leading_space():
    assert parse("Thought: t\nFinal Answer:\nParis") == "Paris"


def test_indentation_inside_the_answer_is_kept():
    text = "Thought: t\nFinal Answer: Use:\n\n    x = 1\n    y = 2"
    assert parse(text) == "Use:\n\n    x = 1\n    y = 2"


def test_single_line_answer_is_unchanged():
    assert parse("Thought: t\nFinal Answer: Paris.") == "Paris."
