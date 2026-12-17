"""Regression tests for library metadata term types in tg-import-workspace."""

import datetime
import io
import json
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

from trustgraph.api.library import Library, from_value
from trustgraph.api.types import Triple
from trustgraph.cli.export_workspace import export_workspace
from trustgraph.cli.import_workspace import import_workspace
from trustgraph.knowledge import Literal, Uri


def _make_mock_api(docs=(), contents=None):
    mock_api = Mock()
    mock_api.workspace = "target-ws"
    mock_api.config.return_value.all.return_value = ({}, "v1")
    mock_api.config.return_value.list.return_value = []
    mock_api.collection.return_value.list_collections.return_value = []
    mock_api.socket.return_value.flow.return_value.triples_query_stream.return_value = iter([])

    library = mock_api.library.return_value
    library.get_documents.return_value = list(docs)
    library.get_document_content.side_effect = lambda doc_id: (contents or {}).get(doc_id, b"")
    return mock_api


def test_roundtrip_preserves_uri_and_literal_term_types(tmp_path):
    """Exported -> imported library metadata preserves Uri for s/p/IRI-o and Literal for literal-o."""
    doc = SimpleNamespace(
        id="https://trustgraph.ai/doc/1",
        time=datetime.datetime(2026, 7, 1, 12, 0, 0),
        kind="text/plain",
        title="Policy",
        comments="returns policy",
        metadata=[
            Triple(
                s=Uri("https://trustgraph.ai/doc/1"),
                p=Uri("http://www.w3.org/1999/02/22-rdf-syntax-ns#type"),
                o=Uri("https://schema.org/DigitalDocument"),
            ),
            Triple(
                s=Uri("https://trustgraph.ai/doc/1"),
                p=Uri("https://schema.org/publication"),
                o=Uri("urn:trustgraph:pubev:1"),
            ),
            Triple(
                s=Uri("https://trustgraph.ai/doc/1"),
                p=Uri("https://schema.org/name"),
                o=Literal("Policy"),
            ),
            Triple(
                s=Uri("https://trustgraph.ai/doc/1"),
                p=Uri("https://schema.org/description"),
                o=Literal("https://example.com is our homepage"),
            ),
        ],
        tags=["policy"],
        parent_id="",
        document_type="source",
    )

    bundle_path = tmp_path / "ws.tgx"
    export_api = _make_mock_api(
        docs=[doc],
        contents={"https://trustgraph.ai/doc/1": b"Policy body"},
    )
    with patch("trustgraph.cli.export_workspace.Api", return_value=export_api):
        export_workspace(
            url="http://api/",
            workspace="source-ws",
            output=str(bundle_path),
        )

    import_api = _make_mock_api()
    with patch("trustgraph.cli.import_workspace.Api", return_value=import_api):
        import_workspace(url="http://api/", input=str(bundle_path), overwrite=True)

    add_call = import_api.library.return_value.add_document.call_args
    imported_metadata = add_call.kwargs["metadata"]
    assert len(imported_metadata) == 4

    t_type, t_pub, t_name, t_desc = imported_metadata

    # Subject and predicate are always knowledge.Uri so library.from_value encodes them as IRIs.
    for triple in imported_metadata:
        assert isinstance(triple.s, Uri)
        assert isinstance(triple.p, Uri)
        assert from_value(triple.s) == {"t": "i", "i": str(triple.s)}
        assert from_value(triple.p) == {"t": "i", "i": str(triple.p)}

    # IRI objects (https:// and urn:) stay Uri and serialize as {"t": "i", ...}.
    assert isinstance(t_type.o, Uri)
    assert from_value(t_type.o) == {"t": "i", "i": "https://schema.org/DigitalDocument"}
    assert isinstance(t_pub.o, Uri)
    assert from_value(t_pub.o) == {"t": "i", "i": "urn:trustgraph:pubev:1"}

    # Literal objects (plain text and prose starting with a URL) stay Literal and serialize as {"t": "l", ...}.
    assert isinstance(t_name.o, Literal)
    assert from_value(t_name.o) == {"t": "l", "v": "Policy"}
    assert isinstance(t_desc.o, Literal)
    assert from_value(t_desc.o) == {"t": "l", "v": "https://example.com is our homepage"}


def test_child_document_metadata_wire_encoding(tmp_path):
    """Real Library.add_child_document encodes imported metadata triples with IRI/Literal wire types."""
    bundle_path = tmp_path / "child.tgx"
    manifest = {
        "format": "tgx",
        "format_version": 1,
        "workspace": "w",
        "contents": {"config": True, "knowledge": True},
    }
    child_meta = {
        "id": "https://trustgraph.ai/doc/1/page/1",
        "parent_id": "https://trustgraph.ai/doc/1",
        "title": "Page 1",
        "kind": "text/plain",
        "tags": [],
        "metadata": [
            {
                "s": "https://trustgraph.ai/doc/1/page/1",
                "p": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type",
                "o": "https://schema.org/DigitalDocument",
            },
            {
                "s": "https://trustgraph.ai/doc/1/page/1",
                "p": "https://schema.org/name",
                "o": "Page 1",
            },
        ],
    }
    entries = {
        "manifest.json": json.dumps(manifest).encode(),
        "knowledge/library/child.meta.json": json.dumps(child_meta).encode(),
        "knowledge/library/child.content": b"page text",
    }
    with tarfile.open(bundle_path, "w:gz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    mock_api = _make_mock_api()
    mock_api.request.side_effect = [
        {"document-metadatas": []},  # list-documents
        {},  # add-child-document
    ]
    real_library = Library(mock_api)
    mock_api.library.return_value = real_library

    with patch("trustgraph.cli.import_workspace.Api", return_value=mock_api):
        import_workspace(url="http://api/", input=str(bundle_path), overwrite=True)

    assert mock_api.request.call_count == 2
    _, add_payload = mock_api.request.call_args_list[1].args
    assert add_payload["operation"] == "add-child-document"
    assert add_payload["document-metadata"]["metadata"] == [
        {
            "s": {"t": "i", "i": "https://trustgraph.ai/doc/1/page/1"},
            "p": {"t": "i", "i": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"},
            "o": {"t": "i", "i": "https://schema.org/DigitalDocument"},
        },
        {
            "s": {"t": "i", "i": "https://trustgraph.ai/doc/1/page/1"},
            "p": {"t": "i", "i": "https://schema.org/name"},
            "o": {"t": "l", "v": "Page 1"},
        },
    ]


def test_wire_dict_metadata_terms_are_decoded(tmp_path):
    """Bundles carrying wire-format term dicts preserve explicit IRI vs Literal types."""
    bundle_path = tmp_path / "wire.tgx"
    manifest = {
        "format": "tgx",
        "format_version": 1,
        "workspace": "w",
        "contents": {"config": True, "knowledge": True},
    }
    doc_meta = {
        "id": "doc-wire",
        "title": "Wire",
        "kind": "text/plain",
        "tags": [],
        "metadata": [
            {
                "s": {"t": "i", "i": "https://trustgraph.ai/doc/wire"},
                "p": {"t": "i", "i": "https://schema.org/description"},
                "o": {"t": "l", "v": "https://example.com"},
            },
        ],
    }
    entries = {
        "manifest.json": json.dumps(manifest).encode(),
        "knowledge/library/doc-wire.meta.json": json.dumps(doc_meta).encode(),
        "knowledge/library/doc-wire.content": b"wire",
    }
    with tarfile.open(bundle_path, "w:gz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    import_api = _make_mock_api()
    with patch("trustgraph.cli.import_workspace.Api", return_value=import_api):
        import_workspace(url="http://api/", input=str(bundle_path), overwrite=True)

    triple = import_api.library.return_value.add_document.call_args.kwargs["metadata"][0]
    assert isinstance(triple.s, Uri)
    assert isinstance(triple.p, Uri)
    assert isinstance(triple.o, Literal)
    assert from_value(triple.o) == {"t": "l", "v": "https://example.com"}
