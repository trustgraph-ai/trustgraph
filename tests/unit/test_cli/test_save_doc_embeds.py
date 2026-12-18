"""
Unit tests for trustgraph.cli.save_doc_embeds payload keys, safe module import,
prog name, and round-trip compatibility with load_doc_embeds.
"""

import asyncio
import importlib
import inspect
import sys

import aiohttp
import pytest

from trustgraph.messaging.translators.document_loading import (
    DocumentEmbeddingsTranslator,
)
from trustgraph.schema import ChunkEmbeddings, DocumentEmbeddings, Metadata


class _FakeTextMessage:
    type = aiohttp.WSMsgType.TEXT

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _fake_receive_session_factory(payloads, running):
    remaining = list(payloads)

    class FakeWs:
        async def receive(self):
            if remaining:
                return _FakeTextMessage(remaining.pop(0))
            running.stop()
            raise asyncio.TimeoutError()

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


def _fake_send_session_factory(sent):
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
    mod = importlib.import_module("trustgraph.cli.save_doc_embeds")
    assert callable(mod.main)
    assert not inspect.iscoroutinefunction(mod.main)


async def test_fetch_de_decodes_translator_payload_with_root(monkeypatch):
    mod = importlib.import_module("trustgraph.cli.save_doc_embeds")
    translator = DocumentEmbeddingsTranslator()

    original = DocumentEmbeddings(
        metadata=Metadata(
            id="doc-42",
            root="root-42",
            collection="my-collection",
        ),
        chunks=[
            ChunkEmbeddings(chunk_id="chunk-a", vector=[0.1, 0.2, 0.3]),
            ChunkEmbeddings(chunk_id="chunk-b", vector=[0.4, 0.5, 0.6]),
        ],
    )
    encoded = translator.encode(original)

    running = mod.Running()
    queue = asyncio.Queue()
    monkeypatch.setattr(
        mod.aiohttp,
        "ClientSession",
        _fake_receive_session_factory([encoded], running),
    )

    await asyncio.wait_for(
        mod.fetch_de(
            running,
            queue,
            None,
            "ws://test/api/v1/flow/default/export/document-embeddings",
        ),
        5,
    )

    assert queue.qsize() == 1
    assert queue.get_nowait() == [
        "de",
        {
            "m": {
                "i": "doc-42",
                "m": "root-42",
                "c": "my-collection",
            },
            "c": [
                {"c": "chunk-a", "v": [0.1, 0.2, 0.3]},
                {"c": "chunk-b", "v": [0.4, 0.5, 0.6]},
            ],
        },
    ]


async def test_fetch_de_handles_missing_root_from_translator(monkeypatch):
    mod = importlib.import_module("trustgraph.cli.save_doc_embeds")
    translator = DocumentEmbeddingsTranslator()

    original = DocumentEmbeddings(
        metadata=Metadata(
            id="doc-no-root",
            root="",
            collection="default",
        ),
        chunks=[
            ChunkEmbeddings(chunk_id="chunk-0", vector=[1.0, 2.0]),
        ],
    )
    encoded = translator.encode(original)
    assert "root" not in encoded["metadata"]

    running = mod.Running()
    queue = asyncio.Queue()
    monkeypatch.setattr(
        mod.aiohttp,
        "ClientSession",
        _fake_receive_session_factory([encoded], running),
    )

    await asyncio.wait_for(
        mod.fetch_de(
            running,
            queue,
            None,
            "ws://test/api/v1/flow/default/export/document-embeddings",
        ),
        5,
    )

    assert queue.qsize() == 1
    assert queue.get_nowait() == [
        "de",
        {
            "m": {
                "i": "doc-no-root",
                "m": "",
                "c": "default",
            },
            "c": [
                {"c": "chunk-0", "v": [1.0, 2.0]},
            ],
        },
    ]


async def test_fetch_de_filters_by_collection(monkeypatch):
    mod = importlib.import_module("trustgraph.cli.save_doc_embeds")
    translator = DocumentEmbeddingsTranslator()

    keep = translator.encode(
        DocumentEmbeddings(
            metadata=Metadata(id="doc-keep", root="root-k", collection="keep-col"),
            chunks=[ChunkEmbeddings(chunk_id="chunk-k", vector=[0.5, 0.6])],
        )
    )
    skip = translator.encode(
        DocumentEmbeddings(
            metadata=Metadata(id="doc-skip", root="root-s", collection="skip-col"),
            chunks=[ChunkEmbeddings(chunk_id="chunk-s", vector=[0.7, 0.8])],
        )
    )

    running = mod.Running()
    queue = asyncio.Queue()
    monkeypatch.setattr(
        mod.aiohttp,
        "ClientSession",
        _fake_receive_session_factory([skip, keep], running),
    )

    await asyncio.wait_for(
        mod.fetch_de(
            running,
            queue,
            "keep-col",
            "ws://test/api/v1/flow/default/export/document-embeddings",
        ),
        5,
    )

    assert queue.qsize() == 1
    item = queue.get_nowait()
    assert item[1]["m"] == {"i": "doc-keep", "m": "root-k", "c": "keep-col"}
    assert item[1]["c"] == [{"c": "chunk-k", "v": [0.5, 0.6]}]


async def test_save_to_load_doc_embeds_round_trip(tmp_path, monkeypatch):
    save_mod = importlib.import_module("trustgraph.cli.save_doc_embeds")
    load_mod = importlib.import_module("trustgraph.cli.load_doc_embeds")
    translator = DocumentEmbeddingsTranslator()

    original_with_root = DocumentEmbeddings(
        metadata=Metadata(id="doc-rt-1", root="root-rt-1", collection="rt-col"),
        chunks=[
            ChunkEmbeddings(chunk_id="chunk-1", vector=[0.1, 0.2, 0.3]),
            ChunkEmbeddings(chunk_id="chunk-2", vector=[0.4, 0.5, 0.6]),
        ],
    )
    original_without_root = DocumentEmbeddings(
        metadata=Metadata(id="doc-rt-2", root="", collection="rt-col"),
        chunks=[
            ChunkEmbeddings(chunk_id="chunk-3", vector=[0.7, 0.8, 0.9]),
        ],
    )
    encoded_payloads = [
        translator.encode(original_with_root),
        translator.encode(original_without_root),
    ]

    core_path = tmp_path / "roundtrip.msgpack"
    save_running = save_mod.Running()
    save_queue = asyncio.Queue()
    fetch_running = save_mod.Running()
    monkeypatch.setattr(
        save_mod.aiohttp,
        "ClientSession",
        _fake_receive_session_factory(encoded_payloads, fetch_running),
    )

    await asyncio.wait_for(
        save_mod.fetch_de(
            fetch_running,
            save_queue,
            None,
            "ws://test/api/v1/flow/default/export/document-embeddings",
        ),
        5,
    )

    async def stop_output_when_empty():
        while not save_queue.empty():
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        save_running.stop()

    await asyncio.wait_for(
        asyncio.gather(
            save_mod.output(save_running, save_queue, str(core_path), "msgpack"),
            stop_output_when_empty(),
        ),
        5,
    )

    sent = []
    monkeypatch.setattr(
        load_mod.aiohttp,
        "ClientSession",
        _fake_send_session_factory(sent),
    )
    load_running = load_mod.Running()
    load_queue = asyncio.Queue(maxsize=10)

    await asyncio.wait_for(
        asyncio.gather(
            load_mod.loader(load_running, load_queue, str(core_path), "msgpack", None),
            load_mod.load_de(
                load_running,
                load_queue,
                "ws://test/api/v1/flow/default/import/document-embeddings",
            ),
        ),
        5,
    )

    assert len(sent) == 2

    decoded_1 = translator.decode(sent[0])
    assert decoded_1.metadata.id == "doc-rt-1"
    assert decoded_1.metadata.root == "root-rt-1"
    assert decoded_1.metadata.collection == "rt-col"
    assert [(c.chunk_id, c.vector) for c in decoded_1.chunks] == [
        ("chunk-1", [0.1, 0.2, 0.3]),
        ("chunk-2", [0.4, 0.5, 0.6]),
    ]

    decoded_2 = translator.decode(sent[1])
    assert decoded_2.metadata.id == "doc-rt-2"
    assert decoded_2.metadata.root == ""
    assert decoded_2.metadata.collection == "rt-col"
    assert [(c.chunk_id, c.vector) for c in decoded_2.chunks] == [
        ("chunk-3", [0.7, 0.8, 0.9]),
    ]


async def test_main_async_prog_name(monkeypatch, capsys):
    mod = importlib.import_module("trustgraph.cli.save_doc_embeds")
    monkeypatch.setattr(sys, "argv", ["tg-save-doc-embeds", "--help"])

    with pytest.raises(SystemExit) as excinfo:
        await mod.main_async(mod.Running())

    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert "usage: tg-save-doc-embeds" in captured.out
    assert "tg-save-kg-core" not in captured.out
