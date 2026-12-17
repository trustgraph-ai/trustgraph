"""
Unit tests for trustgraph.cli.load_doc_embeds payload keys, --collection
override, and safe module import.
"""

import asyncio
import importlib
import inspect

import msgpack
import pytest

from trustgraph.messaging.translators.document_loading import (
    DocumentEmbeddingsTranslator,
)


def _write_core(tmp_path, messages):
    path = tmp_path / "core.msgpack"
    with open(path, "wb") as f:
        for msg in messages:
            f.write(msgpack.packb(msg, use_bin_type=True))
    return path


def _make_entry(
    doc_id="doc-1",
    root="root-doc-1",
    collection="original-col",
    chunks=None,
):
    if chunks is None:
        chunks = [
            {"c": "chunk-1", "v": [0.1, 0.2, 0.3]},
            {"c": "chunk-2", "v": [0.4, 0.5, 0.6]},
        ]
    return [
        "de",
        {
            "m": {
                "i": doc_id,
                "m": root,
                "c": collection,
            },
            "c": chunks,
        },
    ]


def _fake_session_factory(sent):
    class FakeWs:
        async def send_json(self, msg):
            sent.append(msg)

    class FakeConnect:
        async def __aenter__(self):
            return FakeWs()

        async def __aexit__(self, *exc):
            return False

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def ws_connect(self, url):
            return FakeConnect()

    return lambda *a, **k: FakeSession()


def test_module_import_is_safe_and_exposes_sync_main():
    mod = importlib.import_module("trustgraph.cli.load_doc_embeds")
    assert callable(mod.main)
    assert not inspect.iscoroutinefunction(mod.main)


async def test_loader_collection_override(tmp_path):
    mod = importlib.import_module("trustgraph.cli.load_doc_embeds")
    path = _write_core(
        tmp_path,
        [
            _make_entry(doc_id="doc-1", root="root-1", collection="old-col"),
            _make_entry(doc_id="doc-2", root="root-2", collection="other-col"),
        ],
    )

    running = mod.Running()
    queue = asyncio.Queue(maxsize=10)

    await asyncio.wait_for(
        mod.loader(running, queue, str(path), "msgpack", "override-col"),
        5,
    )

    first = queue.get_nowait()
    second = queue.get_nowait()
    sentinel = queue.get_nowait()

    assert first["m"] == {"i": "doc-1", "m": "root-1", "c": "override-col"}
    assert second["m"] == {"i": "doc-2", "m": "root-2", "c": "override-col"}
    assert sentinel is None


async def test_loader_preserves_collection_when_not_overridden(tmp_path):
    mod = importlib.import_module("trustgraph.cli.load_doc_embeds")
    path = _write_core(
        tmp_path,
        [_make_entry(doc_id="doc-1", root="root-1", collection="keep-col")],
    )

    running = mod.Running()
    queue = asyncio.Queue(maxsize=10)

    await asyncio.wait_for(
        mod.loader(running, queue, str(path), "msgpack", None),
        5,
    )

    first = queue.get_nowait()
    assert first["m"]["c"] == "keep-col"
    assert queue.get_nowait() is None


async def test_load_de_payload_decodes_with_translator(monkeypatch):
    mod = importlib.import_module("trustgraph.cli.load_doc_embeds")
    sent = []
    monkeypatch.setattr(mod.aiohttp, "ClientSession", _fake_session_factory(sent))

    running = mod.Running()
    queue = asyncio.Queue()
    entry = _make_entry(
        doc_id="doc-42",
        root="root-42",
        collection="my-collection",
        chunks=[
            {"c": "chunk-a", "v": [0.1, 0.2, 0.3]},
            {"c": "chunk-b", "v": [0.4, 0.5, 0.6]},
        ],
    )
    queue.put_nowait(entry[1])
    queue.put_nowait(None)

    await asyncio.wait_for(
        mod.load_de(running, queue, "ws://test/api/v1/flow/default/import/document-embeddings"),
        5,
    )

    assert len(sent) == 1
    payload = sent[0]
    assert payload["metadata"] == {
        "id": "doc-42",
        "root": "root-42",
        "collection": "my-collection",
    }
    assert payload["chunks"] == [
        {"chunk_id": "chunk-a", "vector": [0.1, 0.2, 0.3]},
        {"chunk_id": "chunk-b", "vector": [0.4, 0.5, 0.6]},
    ]

    decoded = DocumentEmbeddingsTranslator().decode(payload)
    assert decoded.metadata.id == "doc-42"
    assert decoded.metadata.root == "root-42"
    assert decoded.metadata.collection == "my-collection"
    assert len(decoded.chunks) == 2
    assert decoded.chunks[0].chunk_id == "chunk-a"
    assert decoded.chunks[0].vector == [0.1, 0.2, 0.3]
    assert decoded.chunks[1].chunk_id == "chunk-b"
    assert decoded.chunks[1].vector == [0.4, 0.5, 0.6]


async def test_loader_to_load_de_end_to_end_with_collection_override(
    tmp_path, monkeypatch
):
    mod = importlib.import_module("trustgraph.cli.load_doc_embeds")
    sent = []
    monkeypatch.setattr(mod.aiohttp, "ClientSession", _fake_session_factory(sent))

    path = _write_core(
        tmp_path,
        [
            _make_entry(
                doc_id="doc-e2e",
                root="root-e2e",
                collection="source-col",
                chunks=[{"c": "chunk-0", "v": [1.0, 2.0]}],
            )
        ],
    )

    running = mod.Running()
    queue = asyncio.Queue(maxsize=10)

    await asyncio.wait_for(
        asyncio.gather(
            mod.loader(running, queue, str(path), "msgpack", "target-col"),
            mod.load_de(running, queue, "ws://test/api/v1/flow/default/import/document-embeddings"),
        ),
        5,
    )

    assert len(sent) == 1
    decoded = DocumentEmbeddingsTranslator().decode(sent[0])
    assert decoded.metadata.id == "doc-e2e"
    assert decoded.metadata.root == "root-e2e"
    assert decoded.metadata.collection == "target-col"
    assert len(decoded.chunks) == 1
    assert decoded.chunks[0].chunk_id == "chunk-0"
    assert decoded.chunks[0].vector == [1.0, 2.0]
