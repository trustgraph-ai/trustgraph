"""
tg-get-document-content writes the body into the target file only once the
whole stream arrived.

It opened the output with "wb" and streamed straight into it, so a
connection that dropped part way left a truncated document at the real
filename and still printed that it had been written. Every failure also
printed "Exception: ..." and exited 0, so a caller could not tell a saved
document from a lost one.
"""

import pytest

from unittest.mock import Mock, patch

import requests

from trustgraph.cli import get_document_content


def _response(chunks, content_length=None):
    resp = Mock()
    resp.raise_for_status = Mock()
    resp.iter_content.return_value = iter(chunks)
    headers = {}
    if content_length is not None:
        headers["Content-Length"] = str(content_length)
    resp.headers = headers
    return resp


def _existing(tmp_path):
    output = tmp_path / "doc.bin"
    output.write_bytes(b"the document that was already there")
    return output


def test_a_dropped_stream_leaves_the_existing_file_alone(tmp_path):
    output = _existing(tmp_path)

    def chunks():
        yield b"first half"
        raise requests.exceptions.ChunkedEncodingError("connection closed")

    with patch.object(
        get_document_content.requests, "get", return_value=_response(chunks())
    ):
        with pytest.raises(requests.exceptions.ChunkedEncodingError):
            get_document_content.get_content(
                "http://x/", "doc-1", str(output),
            )

    assert output.read_bytes() == b"the document that was already there"
    assert not (tmp_path / "doc.bin.part").exists()


def test_a_body_shorter_than_its_content_length_is_refused(tmp_path):
    output = _existing(tmp_path)
    response = _response([b"only part"], content_length=100)

    with patch.object(get_document_content.requests, "get", return_value=response):
        with pytest.raises(requests.exceptions.ChunkedEncodingError):
            get_document_content.get_content("http://x/", "doc-1", str(output))

    assert output.read_bytes() == b"the document that was already there"
    assert not (tmp_path / "doc.bin.part").exists()


def test_a_complete_body_replaces_the_file(tmp_path, capsys):
    output = _existing(tmp_path)
    response = _response([b"hello ", b"world"], content_length=11)

    with patch.object(get_document_content.requests, "get", return_value=response):
        get_document_content.get_content("http://x/", "doc-1", str(output))

    assert output.read_bytes() == b"hello world"
    assert "Written 11 bytes" in capsys.readouterr().out


def test_a_failed_request_exits_non_zero(tmp_path):
    output = _existing(tmp_path)
    error = requests.exceptions.HTTPError("404 Client Error")

    with patch.object(get_document_content, "get_content", side_effect=error):
        with patch(
            "sys.argv",
            ["tg-get-document-content", "-o", str(output), "doc-1"],
        ):
            with pytest.raises(SystemExit) as exc_info:
                get_document_content.main()

    assert exc_info.value.code == 1
    assert output.read_bytes() == b"the document that was already there"
