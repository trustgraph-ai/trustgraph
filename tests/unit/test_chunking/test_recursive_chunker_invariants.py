"""
Seeded randomized invariant tests for the recursive chunker's split_text.

Each seed is its own parametrized case so a failure names the seed.
"""

import random
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.chunking.recursive.chunker import Processor

ALPHABET = list("abcde  \n") + ["\n\n", "é", "🚀", "字"]
SEEDS = range(200)


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get('id', 'test-service')
        self.specifications = []
        self.pubsub = MagicMock()
        self.taskgroup = params.get('taskgroup', MagicMock())


@pytest.fixture
def processor():
    with patch('trustgraph.base.async_processor.AsyncProcessor',
               MockAsyncProcessor):
        yield Processor(id='test-chunker', concurrency=1,
                        taskgroup=AsyncMock())


def random_case(seed):
    rng = random.Random(seed)
    text = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 300)))
    chunk_size = rng.randint(2, 40)
    chunk_overlap = rng.randint(0, chunk_size - 1)
    return text, chunk_size, chunk_overlap


def is_subsequence(needle, haystack):
    it = iter(haystack)
    return all(ch in it for ch in needle)


@pytest.mark.parametrize("seed", SEEDS)
def test_split_text_invariants(processor, seed):
    text, size, overlap = random_case(seed)
    context = f"seed={seed} size={size} overlap={overlap} text={text!r}"

    pairs = processor.split_text_with_offsets(text, size, overlap)

    prev_end = 0
    for chunk, offset in pairs:
        assert len(chunk) <= size, context
        assert chunk.strip(), context
        assert text[offset:offset + len(chunk)] == chunk, context
        # Consecutive chunks overlap by at most chunk_overlap characters
        assert prev_end - offset <= overlap, context
        prev_end = max(prev_end, offset + len(chunk))

    assert "\ufffd" in text or not any("\ufffd" in c for c, _ in pairs), context

    # Nothing silently dropped: non-whitespace content is preserved in order
    strip = lambda s: "".join(s.split())
    assert is_subsequence(
        strip(text), strip("".join(c for c, _ in pairs))
    ), context


def test_repeated_substring_offset_is_exact(processor):
    """Regression: "b" must resolve to offset 4, not inside the "ab" chunk"""
    assert processor.split_text_with_offsets("ab\n\nb", 2, 1) == [
        ("ab", 0), ("b", 4)
    ]
