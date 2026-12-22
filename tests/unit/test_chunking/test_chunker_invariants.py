"""
Invariants that every chunker must keep, checked on seeded random documents.

For chunks returned with their offsets into the source text:

1. no chunk is longer than chunk_size (characters for the recursive
   chunker, tokens for the token chunker)
2. offsets are exact: text[offset:offset + len(chunk)] == chunk
3. no U+FFFD appears unless the input has one
4. consecutive chunks overlap by at most chunk_overlap
5. every non-whitespace character of the input is in some chunk

Each case is its own test id (seed, size, overlap), so a failure names the
document that broke it.
"""

import random
from unittest.mock import AsyncMock, patch

import pytest

from trustgraph.chunking.recursive.chunker import Processor as RecursiveChunker
from trustgraph.chunking.token.chunker import Processor as TokenChunker


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get('id', 'test-service')
        self.specifications = []
        self.pubsub = AsyncMock()
        self.taskgroup = params.get('taskgroup', AsyncMock())


# Short, repeated words make the same substring appear many times in one
# document, which is where offset tracking by text search goes wrong.
WORDS = ["a", "b", "ab", "ba", "aab", "lorem", "ipsum", "x" * 7]
SEPARATORS = ["\n\n", "\n", " ", " ", " "]
UNICODE_WORDS = ["é", "日本", "\U0001f680", "naïve"]

SIZES = [(2, 0), (2, 1), (5, 2), (8, 0), (12, 4), (30, 10)]
CASES = [
    pytest.param(seed, size, overlap, id=f"seed{seed}-size{size}-overlap{overlap}")
    for seed in range(40)
    for size, overlap in SIZES
]


def random_document(seed, unicode=False):
    rng = random.Random(seed)
    words = WORDS + (UNICODE_WORDS if unicode else [])
    parts = []
    for _ in range(rng.randint(1, 40)):
        parts.append(rng.choice(words))
        parts.append(rng.choice(SEPARATORS))
    return "".join(parts[:-1])


def make(cls):
    with patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor):
        return cls(id='test-chunker', concurrency=1, taskgroup=AsyncMock())


@pytest.fixture(scope="module")
def recursive():
    return make(RecursiveChunker)


@pytest.fixture(scope="module")
def token():
    return make(TokenChunker)


def check_offsets_overlap_and_coverage(text, chunks, chunk_overlap):
    for offset, chunk in chunks:
        assert text[offset:offset + len(chunk)] == chunk, (offset, chunk)
        if "�" not in text:
            assert "�" not in chunk

    for (prev_off, prev), (next_off, _) in zip(chunks, chunks[1:]):
        assert next_off > prev_off
        assert prev_off + len(prev) - next_off <= chunk_overlap

    covered = set()
    for offset, chunk in chunks:
        covered.update(range(offset, offset + len(chunk)))
    missing = [i for i, ch in enumerate(text) if not ch.isspace() and i not in covered]
    assert missing == []


@pytest.mark.parametrize("seed,chunk_size,chunk_overlap", CASES)
def test_recursive_chunker_invariants(recursive, seed, chunk_size, chunk_overlap):
    text = random_document(seed, unicode=True)
    chunks = recursive.split_text_with_offsets(text, chunk_size, chunk_overlap)

    assert [c for _, c in chunks] == recursive.split_text(text, chunk_size, chunk_overlap)
    assert all(len(chunk) <= chunk_size for _, chunk in chunks)
    check_offsets_overlap_and_coverage(text, chunks, chunk_overlap)


@pytest.mark.parametrize("seed,chunk_size,chunk_overlap", CASES)
def test_token_chunker_invariants(token, seed, chunk_size, chunk_overlap):
    # Sizes and overlaps are only exact in tokens when no character spans
    # several tokens; the unicode cases below cover the rest.
    text = random_document(seed)
    chunks = token.split_text_with_offsets(text, chunk_size, chunk_overlap)

    def tokens(s):
        return len(token.encoding.encode(s, disallowed_special=()))

    assert all(tokens(chunk) <= chunk_size for _, chunk in chunks)
    for (prev_off, prev), (next_off, _) in zip(chunks, chunks[1:]):
        assert tokens(text[next_off:prev_off + len(prev)]) <= chunk_overlap
    check_offsets_overlap_and_coverage(text, chunks, len(text))


@pytest.mark.parametrize("seed", range(40))
def test_token_chunker_offsets_and_coverage_with_unicode(token, seed):
    text = random_document(seed, unicode=True)
    chunks = token.split_text_with_offsets(text, 5, 2)
    check_offsets_overlap_and_coverage(text, chunks, len(text))


def test_recursive_offset_of_a_chunk_repeated_inside_the_previous_one(recursive):
    # "b" also occurs inside "ab", one character before where the chunk starts.
    assert recursive.split_text_with_offsets("ab\n\nb", 2, 1) == [(0, "ab"), (4, "b")]


@pytest.mark.xfail(
    strict=True,
    reason="decode_with_offsets snaps a split inside a multi-token character "
           "back to the character boundary, so the chunk holds more tokens",
)
def test_token_chunk_with_multi_token_character_stays_within_chunk_size(token):
    chunks = token.split_text_with_offsets("\U0001f680", 1, 0)
    assert all(len(token.encoding.encode(c)) <= 1 for _, c in chunks)


@pytest.mark.xfail(
    strict=True,
    reason="same cause as above: the overlap is widened to a whole character",
)
def test_token_overlap_with_multi_token_character_stays_within_chunk_overlap(token):
    text = "a\U0001f680b"
    chunks = token.split_text_with_offsets(text, 4, 1)
    for (prev_off, prev), (next_off, _) in zip(chunks, chunks[1:]):
        assert len(token.encoding.encode(text[next_off:prev_off + len(prev)])) <= 1
