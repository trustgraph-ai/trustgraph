"""
The streaming ReAct parser must emit the final answer without the whitespace
that follows "Final Answer:", wherever the chunk boundaries fall.
"""

import logging

import pytest
from trustgraph.agent.react.streaming_parser import StreamingReActParser

logging.disable(logging.CRITICAL)

ANSWER = "Paris is the capital of France."
TEXT = f"Thought: I know this one.\nFinal Answer: {ANSWER}"


def _stream(chunks):
    emitted = []
    parser = StreamingReActParser(on_answer_chunk=emitted.append)
    for chunk in chunks:
        parser.feed(chunk)
    parser.finalize()
    return parser.get_result(), "".join(emitted)


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 11, 1000])
def test_answer_has_no_leading_space_for_any_chunk_size(size):
    chunks = [TEXT[i:i + size] for i in range(0, len(TEXT), size)]
    result, emitted = _stream(chunks)
    assert result.final == ANSWER
    assert emitted == ANSWER


def test_answer_has_no_leading_space_with_word_tokens():
    # LLM tokens usually carry the space before a word: "Final", " Answer:", " Paris", ...
    words = TEXT.split(" ")
    chunks = [words[0]] + [" " + w for w in words[1:]]
    result, emitted = _stream(chunks)
    assert result.final == ANSWER
    assert emitted == ANSWER


def test_answer_split_exactly_after_the_delimiter():
    cut = TEXT.index("Final Answer:") + len("Final Answer:")
    result, emitted = _stream([TEXT[:cut], TEXT[cut:]])
    assert result.final == ANSWER
    assert emitted == ANSWER
