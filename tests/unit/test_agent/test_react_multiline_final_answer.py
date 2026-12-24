"""
Multi-line plain-text and Markdown Final Answers must preserve line breaks,
blank paragraph separators, and indentation in the batch ReAct parser.
"""

import logging

from trustgraph.agent.react.agent_manager import AgentManager
from trustgraph.agent.react.types import Final

logging.disable(logging.CRITICAL)


def test_multiline_final_answer_preserves_newlines_and_indentation():
    body = "Summary:\n\n- item one\n  - nested detail\n- item two"
    text = f"Thought: done\nFinal Answer: {body}\n"
    result = AgentManager(tools={}).parse_react_response(text)
    assert isinstance(result, Final)
    assert result.final == body


def test_multiline_final_answer_starting_on_next_line_and_stopping_at_thought():
    expected = "def greet():\n    return 'hi'"
    text = f"Thought: ready\nFinal Answer:\n\n{expected}\n\nThought: trailing"
    result = AgentManager(tools={}).parse_react_response(text)
    assert isinstance(result, Final)
    assert result.final == expected
