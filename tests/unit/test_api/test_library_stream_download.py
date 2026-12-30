"""Unit tests for Library.stream_document_to_file.

A download that fails must not touch a file that is already at the target
path, and must not leave a short document under the real name.
"""

import base64
import os

import pytest

from trustgraph.api.library import Library


class _FakeApi:
    workspace = "default"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def request(self, service, payload):
        self.calls += 1
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _chunk(data, index, total):
    return {
        "content": base64.b64encode(data).decode(),
        "total-chunks": total,
        "total-bytes": None,
    }


def test_stream_document_to_file_writes_the_whole_document(tmp_path):
    target = tmp_path / "doc.bin"
    api = _FakeApi([
        _chunk(b"first-", 0, 2),
        _chunk(b"second", 1, 2),
    ])

    written = Library(api).stream_document_to_file(id="doc1", file_path=str(target))

    assert written == 12
    assert target.read_bytes() == b"first-second"
    assert [p.name for p in tmp_path.iterdir()] == ["doc.bin"]


def test_a_failed_download_leaves_an_existing_file_untouched(tmp_path):
    target = tmp_path / "report.pdf"
    target.write_bytes(b"the file that was already there")
    api = _FakeApi([
        _chunk(b"half a doc", 0, 3),
        RuntimeError("connection dropped"),
    ])

    with pytest.raises(RuntimeError):
        Library(api).stream_document_to_file(id="doc1", file_path=str(target))

    assert target.read_bytes() == b"the file that was already there"
    assert [p.name for p in tmp_path.iterdir()] == ["report.pdf"]


def test_a_download_that_fails_before_the_first_chunk_writes_nothing(tmp_path):
    target = tmp_path / "report.pdf"
    api = _FakeApi([RuntimeError("no such document")])

    with pytest.raises(RuntimeError):
        Library(api).stream_document_to_file(id="missing", file_path=str(target))

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_an_empty_document_creates_an_empty_file(tmp_path):
    target = tmp_path / "empty.bin"
    api = _FakeApi([_chunk(b"", 0, 1)])

    written = Library(api).stream_document_to_file(id="doc1", file_path=str(target))

    assert written == 0
    assert target.read_bytes() == b""
    assert [p.name for p in tmp_path.iterdir()] == ["empty.bin"]
