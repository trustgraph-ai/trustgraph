"""
tg-get-kg-core / tg-get-de-core write the core into the target file only
once the whole stream arrived.

Both commands opened the output with "wb" before reading anything, so a
service error or a dropped connection left a truncated core at the real
filename, and an error response was printed (kg) or ignored (de) while the
command still exited 0. An export that looked complete then could not be
loaded back.
"""

import msgpack
import pytest

from unittest.mock import Mock, patch

from trustgraph.cli import get_de_core, get_kg_core
from trustgraph.cli._core_download import CoreFetchError

METADATA = {"id": "core-1", "root": "root-1", "collection": "coll"}

TRIPLES = {
    "triples": {
        "metadata": METADATA,
        "triples": [
            {"s": {"t": "i", "i": "http://ex.com/s"},
             "p": {"t": "i", "i": "http://ex.com/p"},
             "o": {"t": "i", "i": "http://ex.com/o"}},
        ],
    },
}

EMBEDDINGS = {
    "document-embeddings": {
        "metadata": METADATA,
        "chunks": [{"chunk_id": "chunk-1", "vector": [0.1, 0.2]}],
    },
}

GRAPH_EMBEDDINGS = {
    "graph-embeddings": {
        "metadata": METADATA,
        "entities": [{"entity": {"t": "i", "i": "http://ex.com/e"},
                      "vector": [0.1, 0.2]}],
    },
}

SERVICE_ERROR = {"error": {"type": "not-found", "message": "no such core"}}


def _api(responses):
    socket = Mock()
    socket.get_kg_core.return_value = iter(responses)
    socket.get_de_core.return_value = iter(responses)
    socket.close = Mock()
    api = Mock()
    api.socket.return_value = socket
    return api, socket


def _existing(tmp_path):
    output = tmp_path / "core.msgpack"
    output.write_bytes(b"the core that was already there")
    return output


def test_a_failed_kg_core_leaves_the_existing_file_alone(tmp_path):
    output = _existing(tmp_path)
    api, socket = _api([TRIPLES, SERVICE_ERROR])

    with patch.object(get_kg_core, "Api", return_value=api):
        with pytest.raises(CoreFetchError) as exc_info:
            get_kg_core.fetch("http://x/", "default", "core-1", str(output))

    assert "not-found" in str(exc_info.value)
    assert output.read_bytes() == b"the core that was already there"
    assert not (tmp_path / "core.msgpack.part").exists()
    socket.close.assert_called_once()


def test_a_dropped_kg_core_stream_leaves_the_existing_file_alone(tmp_path):
    output = _existing(tmp_path)

    def responses():
        yield TRIPLES
        raise ConnectionError("socket closed")

    api, _ = _api(responses())

    with patch.object(get_kg_core, "Api", return_value=api):
        with pytest.raises(ConnectionError):
            get_kg_core.fetch("http://x/", "default", "core-1", str(output))

    assert output.read_bytes() == b"the core that was already there"
    assert not (tmp_path / "core.msgpack.part").exists()


def test_a_complete_kg_core_replaces_the_file(tmp_path, capsys):
    output = _existing(tmp_path)
    api, _ = _api([TRIPLES, GRAPH_EMBEDDINGS])

    with patch.object(get_kg_core, "Api", return_value=api):
        get_kg_core.fetch("http://x/", "default", "core-1", str(output))

    written = list(msgpack.Unpacker(output.open("rb"), raw=False))
    assert [kind for kind, _ in written] == ["t", "ge"]
    assert "1 triple" in capsys.readouterr().out


def test_a_failed_kg_core_exits_non_zero(tmp_path):
    output = _existing(tmp_path)

    with patch.object(
        get_kg_core, "fetch", side_effect=CoreFetchError("not-found: no such core")
    ):
        with patch("sys.argv", ["tg-get-kg-core", "--id", "core-1", "-o", str(output)]):
            with pytest.raises(SystemExit) as exc_info:
                get_kg_core.main()

    assert exc_info.value.code == 1


def test_a_failed_de_core_leaves_the_existing_file_alone(tmp_path):
    output = _existing(tmp_path)
    api, _ = _api([SERVICE_ERROR])

    with patch.object(get_de_core, "Api", return_value=api):
        with pytest.raises(CoreFetchError):
            get_de_core.fetch("http://x/", "default", "core-1", str(output))

    assert output.read_bytes() == b"the core that was already there"
    assert not (tmp_path / "core.msgpack.part").exists()


def test_a_complete_de_core_replaces_the_file(tmp_path, capsys):
    output = _existing(tmp_path)
    api, _ = _api([EMBEDDINGS, EMBEDDINGS])

    with patch.object(get_de_core, "Api", return_value=api):
        get_de_core.fetch("http://x/", "default", "core-1", str(output))

    written = list(msgpack.Unpacker(output.open("rb"), raw=False))
    assert [kind for kind, _ in written] == ["de", "de"]
    assert "2 document embeddings messages" in capsys.readouterr().out
