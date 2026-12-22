"""
Randomized invariant tests for the recursive and token chunkers.

Uses a seeded stdlib ``random.Random`` (no extra dependencies) to generate
documents mixing ASCII, accented Latin, emoji, CJK, Devanagari, and separators
at random positions across a range of ``chunk_size`` and ``chunk_overlap``
values, checking all five invariants:

1. No chunk exceeds ``chunk_size`` (characters for recursive, tokens for token).
2. ``text[char_offset:char_offset + len(chunk)] == chunk`` for every chunk.
3. No chunk contains U+FFFD unless the input did.
4. Consecutive chunks overlap by at most ``chunk_overlap``.
5. Chunks together cover the document, apart from separators dropped at
   chunk boundaries by the recursive chunker.
"""

import random
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.chunking.recursive.chunker import Processor as RecursiveProcessor
from trustgraph.chunking.token.chunker import Processor as TokenProcessor


SEED = 1400
NUM_DOCS = 2000

ASCII_ALPHABET = "abcdefXYZ01239.,;:!?-_'\"()"
UNICODE_ALPHABET = (
    ASCII_ALPHABET
    # Accented Latin
    + "éèêëàâäùûüïîôöçñßÉÜ"
    # Emoji (multi-byte / multi-token in cl100k_base)
    + "😀🎉🚀🍮☕🌍🔥💡"
    # CJK
    + "東京你好世界日本語한국어"
    # Devanagari
    + "मुंबईनमस्तेहिंदीदेवनागरी"
)
SEPARATORS = ["\n\n", "\n", " ", ""]


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get("id", "test-service")
        self.specifications = []
        self.pubsub = MagicMock()
        self.taskgroup = params.get("taskgroup", MagicMock())


def _generate_doc(rng, alphabet=UNICODE_ALPHABET, min_len=0, max_len=250):
    target = rng.randint(min_len, max_len)
    parts = []
    cur = 0
    while cur < target:
        if rng.random() < 0.25:
            piece = rng.choice(SEPARATORS)
        else:
            piece = rng.choice(alphabet)
        parts.append(piece)
        cur += len(piece)
    return "".join(parts)


def _generate_cases(seed=SEED, count=NUM_DOCS, alphabet=UNICODE_ALPHABET):
    rng = random.Random(seed)
    cases = []
    for _ in range(count):
        text = _generate_doc(rng, alphabet=alphabet)
        chunk_size = rng.randint(1, 60)
        chunk_overlap = rng.randint(0, chunk_size - 1) if chunk_size > 1 else 0
        cases.append((text, chunk_size, chunk_overlap))
    return cases


def _match_recursive_offsets(text, chunks, chunk_overlap):
    """Find sequential ``(start, end)`` spans for recursive chunks.

    Uses ``max(prev_start + 1, prev_end - chunk_overlap)`` as the minimum
    search start so repeated substrings cannot jump backwards past the
    previous chunk's overlap window.
    """
    spans = []
    min_start = 0
    for chunk in chunks:
        offset = text.find(chunk, min_start)
        assert offset >= 0, (
            f"chunk {chunk!r} not found at or after {min_start} in {text!r}"
        )
        spans.append((offset, offset + len(chunk)))
        min_start = max(offset + 1, offset + len(chunk) - chunk_overlap)
    return spans


def _recursive_chunks_cover_non_separators(text, chunks, chunk_overlap):
    """Verify all non-separator chars in ``text`` can be covered by ``chunks``.

    When a chunk equals a short repeated token (e.g. ``'0'`` in ``'0\\n0'``),
    a naive ``text.find()`` can pick the earlier occurrence inside the previous
    chunk. Advancing past already-covered occurrences when a later match covers
    the next uncovered non-separator char distinguishes real drops from
    duplicate-substring ambiguity.
    """
    if not chunks:
        return all(ch in (" ", "\n") for ch in text)

    covered = [False] * len(text)
    prev_start = -1
    prev_end = 0

    for chunk in chunks:
        min_start = 0 if prev_start < 0 else max(prev_start + 1, prev_end - chunk_overlap)

        # Prefer the earliest match that covers the next uncovered non-sep char
        # if the naive match would fall entirely inside the previous chunk.
        offset = text.find(chunk, min_start)
        if offset < 0:
            return False

        # Find first uncovered non-separator char from min_start onward.
        next_uncovered = None
        for idx in range(min_start, len(text)):
            if not covered[idx] and text[idx] not in (" ", "\n"):
                next_uncovered = idx
                break

        if (
            next_uncovered is not None
            and offset + len(chunk) <= next_uncovered
            and text.startswith(chunk, next_uncovered)
        ):
            offset = next_uncovered

        end = offset + len(chunk)
        for idx in range(offset, end):
            covered[idx] = True
        prev_start = offset
        prev_end = end

    return all(covered[i] or ch in (" ", "\n") for i, ch in enumerate(text))


class TestRecursiveChunkerInvariants:
    """Randomized invariant checks for the recursive character chunker."""

    @pytest.fixture
    def chunker(self):
        with patch("trustgraph.base.async_processor.AsyncProcessor", MockAsyncProcessor):
            return RecursiveProcessor(
                id="test-recursive-inv",
                chunk_size=50,
                chunk_overlap=10,
                concurrency=1,
                taskgroup=AsyncMock(),
            )

    def test_length_within_chunk_size(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            chunks = chunker.split_text(text, chunk_size, chunk_overlap)
            for chunk in chunks:
                assert len(chunk) <= chunk_size, (
                    f"case {idx}: len({chunk!r})={len(chunk)} > chunk_size={chunk_size}"
                )

    def test_offsets_match_source_text(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            chunks = chunker.split_text(text, chunk_size, chunk_overlap)
            search_from = 0
            for chunk in chunks:
                char_offset = text.find(chunk, search_from)
                assert char_offset >= 0, (
                    f"case {idx}: chunk {chunk!r} missing from {search_from} in {text!r}"
                )
                assert text[char_offset:char_offset + len(chunk)] == chunk
                search_from = char_offset + 1

    def test_no_replacement_char_introduced(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            if "\ufffd" in text:
                continue
            chunks = chunker.split_text(text, chunk_size, chunk_overlap)
            for chunk in chunks:
                assert "\ufffd" not in chunk, (
                    f"case {idx}: U+FFFD introduced in chunk {chunk!r} from {text!r}"
                )

    def test_overlap_within_chunk_overlap(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            chunks = chunker.split_text(text, chunk_size, chunk_overlap)
            spans = _match_recursive_offsets(text, chunks, chunk_overlap)
            for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
                overlap = e1 - s2
                assert overlap <= chunk_overlap, (
                    f"case {idx}: overlap {overlap} > chunk_overlap={chunk_overlap} "
                    f"for {(s1, e1)} and {(s2, e2)} in {text!r}"
                )

    def test_coverage_of_non_separator_chars(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            chunks = chunker.split_text(text, chunk_size, chunk_overlap)
            assert _recursive_chunks_cover_non_separators(text, chunks, chunk_overlap), (
                f"case {idx}: non-separator char uncovered for cs={chunk_size}, "
                f"co={chunk_overlap}, text={text!r}, chunks={chunks!r}"
            )

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "on_message/on_chunk_request use search_from = char_offset + 1, "
            "so repeated substrings like 'b' in 'ab\\n\\nb' match inside the "
            "previous chunk (offset 1) instead of at their true position (offset 4)."
        ),
    )
    def test_offset_heuristic_handles_repeated_substring(self, chunker):
        text = "ab\n\nb"
        chunks = chunker.split_text(text, chunk_size=2, chunk_overlap=1)
        assert chunks == ["ab", "b"]
        search_from = 0
        offsets = []
        for chunk in chunks:
            off = text.find(chunk, search_from)
            offsets.append(off)
            search_from = off + 1
        assert offsets == [0, 4]


class TestTokenChunkerInvariants:
    """Randomized invariant checks for the tiktoken-based token chunker."""

    @pytest.fixture
    def chunker(self):
        with patch("trustgraph.base.async_processor.AsyncProcessor", MockAsyncProcessor):
            return TokenProcessor(
                id="test-token-inv",
                chunk_size=50,
                chunk_overlap=10,
                concurrency=1,
                taskgroup=AsyncMock(),
            )

    def test_ascii_all_five_invariants(self, chunker):
        enc = chunker.encoding
        for idx, (text, chunk_size, chunk_overlap) in enumerate(
            _generate_cases(alphabet=ASCII_ALPHABET)
        ):
            chunks = chunker._split_by_tokens(text, chunk_size, chunk_overlap)
            covered = [False] * len(text)

            for char_offset, chunk in chunks:
                # 1. Token length within chunk_size
                ntok = len(enc.encode(chunk, disallowed_special=()))
                assert ntok <= chunk_size, (
                    f"case {idx}: {ntok} tokens > chunk_size={chunk_size} for {chunk!r}"
                )
                # 2. Exact slice offset
                assert text[char_offset:char_offset + len(chunk)] == chunk
                # 3. No U+FFFD introduced
                if "\ufffd" not in text:
                    assert "\ufffd" not in chunk
                # Track coverage for (5)
                for pos in range(char_offset, char_offset + len(chunk)):
                    covered[pos] = True

            # 4. Consecutive overlap within chunk_overlap (in tokens)
            for (o1, c1), (o2, c2) in zip(chunks, chunks[1:]):
                end1 = o1 + len(c1)
                if end1 > o2:
                    ov_tok = len(enc.encode(text[o2:end1], disallowed_special=()))
                    assert ov_tok <= chunk_overlap, (
                        f"case {idx}: overlap {ov_tok} tokens > "
                        f"chunk_overlap={chunk_overlap} for {text[o2:end1]!r}"
                    )

            # 5. Full document coverage
            assert all(covered), f"case {idx}: uncovered char in {text!r}"

    def test_unicode_offsets_match_source_text(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            chunks = chunker._split_by_tokens(text, chunk_size, chunk_overlap)
            for char_offset, chunk in chunks:
                assert text[char_offset:char_offset + len(chunk)] == chunk, (
                    f"case {idx}: offset {char_offset} mismatch for {chunk!r}"
                )

    def test_unicode_no_replacement_char_introduced(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            if "\ufffd" in text:
                continue
            chunks = chunker._split_by_tokens(text, chunk_size, chunk_overlap)
            for _, chunk in chunks:
                assert "\ufffd" not in chunk, (
                    f"case {idx}: U+FFFD introduced in chunk {chunk!r} from {text!r}"
                )

    def test_unicode_full_coverage(self, chunker):
        for idx, (text, chunk_size, chunk_overlap) in enumerate(_generate_cases()):
            chunks = chunker._split_by_tokens(text, chunk_size, chunk_overlap)
            covered = [False] * len(text)
            for char_offset, chunk in chunks:
                for pos in range(char_offset, char_offset + len(chunk)):
                    covered[pos] = True
            assert all(covered), (
                f"case {idx}: uncovered char for cs={chunk_size}, "
                f"co={chunk_overlap}, text={text!r}"
            )

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "decode_with_offsets snaps a split multi-token UTF-8 character back "
            "to its starting character index, so re-encoding the slice can exceed "
            "chunk_size (e.g. '🚀' is 3 tokens in cl100k_base even when chunk_size=1)."
        ),
    )
    def test_unicode_chunk_length_within_chunk_size(self, chunker):
        text = "🚀"
        chunks = chunker._split_by_tokens(text, chunk_size=1, chunk_overlap=0)
        for _, chunk in chunks:
            assert len(chunker.encoding.encode(chunk, disallowed_special=())) <= 1

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "decode_with_offsets snaps the next chunk's start back to the start "
            "of a multi-token UTF-8 character, so the overlapping slice can "
            "re-encode to more tokens than chunk_overlap."
        ),
    )
    def test_unicode_overlap_within_chunk_overlap(self, chunker):
        text = "a🚀b"
        chunks = chunker._split_by_tokens(text, chunk_size=4, chunk_overlap=1)
        for (o1, c1), (o2, c2) in zip(chunks, chunks[1:]):
            end1 = o1 + len(c1)
            if end1 > o2:
                ov_tok = len(chunker.encoding.encode(text[o2:end1], disallowed_special=()))
                assert ov_tok <= 1
