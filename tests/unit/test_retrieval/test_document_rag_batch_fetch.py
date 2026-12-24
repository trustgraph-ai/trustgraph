import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.retrieval.document_rag.document_rag import DocumentRag, Query
from trustgraph.retrieval.document_rag.rag import Processor
from trustgraph.schema import ChunkMatch, DocumentRagQuery

pytestmark = pytest.mark.asyncio


def build_query(ids, fetch_chunk, fetch_chunks=None):
    index = AsyncMock()
    index.query.return_value = [ChunkMatch(chunk_id=key) for key in ids]
    kwargs = {}
    if fetch_chunks is not None:
        kwargs["fetch_chunks"] = fetch_chunks
    rag = DocumentRag(
        None, None, None, fetch_chunk=fetch_chunk,
        retrieval_mode="keyword", kw_index_client=index,
        **kwargs,
    )
    return Query(rag, "workspace", "collection", verbose=False)


async def test_batch_fetch_groups_unique_ids_and_preserves_rank_and_duplicates():
    ids = [f"chunk-{i}" for i in range(35)] + ["chunk-0", ""]
    batches = []

    async def fetch_chunks(group):
        batches.append(list(group))
        return {key: f"batch:{key}" for key in group}

    async def fetch_chunk(key):
        raise AssertionError("batch-resolved chunk used the stream path")

    docs, chunk_ids = await build_query(
        ids, fetch_chunk, fetch_chunks=fetch_chunks,
    ).get_docs([])

    assert batches == [
        [f"chunk-{i}" for i in range(32)],
        [f"chunk-{i}" for i in range(32, 35)],
    ]
    expected_ids = ids[:-1]
    assert chunk_ids == expected_ids
    assert docs == [f"batch:{key}" for key in expected_ids]


async def test_partial_batch_results_are_kept_and_only_missing_ids_use_streams():
    ids = [f"chunk-{i}" for i in range(33)]
    batches = []
    stream_calls = []

    async def fetch_chunks(group):
        batches.append(list(group))
        if len(group) > 1:
            return {"chunk-0": "batch:chunk-0", "chunk-5": ""}
        raise RuntimeError("unexpected batch response")

    async def fetch_chunk(key):
        stream_calls.append(key)
        return f"stream:{key}"

    docs, chunk_ids = await build_query(
        ids, fetch_chunk, fetch_chunks=fetch_chunks,
    ).get_docs([])

    assert [len(group) for group in batches] == [32, 1]
    assert stream_calls == [
        key for key in ids if key not in {"chunk-0", "chunk-5"}
    ]
    expected = []
    for key in ids:
        if key == "chunk-0":
            expected.append("batch:chunk-0")
        elif key == "chunk-5":
            expected.append("")
        else:
            expected.append(f"stream:{key}")
    assert chunk_ids == ids
    assert docs == expected


@pytest.mark.parametrize("failure", ["empty", "exception", "malformed"])
async def test_unsupported_or_unexpected_batch_response_falls_back_to_streams(failure):
    ids = ["alpha", "beta", "alpha"]
    stream_calls = []

    async def fetch_chunks(group):
        if failure == "empty":
            return {}
        if failure == "malformed":
            return ["not-a-mapping"]
        raise RuntimeError("operation unsupported")

    async def fetch_chunk(key):
        stream_calls.append(key)
        return f"stream:{key}"

    docs, chunk_ids = await build_query(
        ids, fetch_chunk, fetch_chunks=fetch_chunks,
    ).get_docs([])

    assert stream_calls == ids
    assert chunk_ids == ids
    assert docs == [f"stream:{key}" for key in ids]


async def test_batch_cancellation_is_not_converted_to_stream_fallback():
    stream_calls = []

    async def fetch_chunks(group):
        raise asyncio.CancelledError

    async def fetch_chunk(key):
        stream_calls.append(key)
        return f"stream:{key}"

    with pytest.raises(asyncio.CancelledError):
        await build_query(
            ["alpha"], fetch_chunk, fetch_chunks=fetch_chunks,
        ).get_docs([])

    assert stream_calls == []


async def test_without_batch_callback_preserves_single_fetch_semantics():
    ids = ["alpha", "", "beta", "alpha"]
    stream_calls = []

    async def fetch_chunk(key):
        stream_calls.append(key)
        return "" if key == "beta" else f"stream:{key}"

    docs, chunk_ids = await build_query(ids, fetch_chunk).get_docs([])

    assert stream_calls == ["alpha", "beta", "alpha"]
    assert chunk_ids == ["alpha", "beta", "alpha"]
    assert docs == ["stream:alpha", "", "stream:alpha"]


def make_processor(timeout=45):
    return Processor(
        taskgroup=MagicMock(),
        id="test-processor",
        doc_limit=10,
        fetch_chunk_timeout=timeout,
    )


def make_message():
    msg = MagicMock()
    msg.value.return_value = DocumentRagQuery(
        query="test query", collection="default", doc_limit=5,
    )
    msg.properties.return_value = {"id": "test-id"}
    return msg


def make_flow():
    flow = MagicMock()
    producer = AsyncMock()

    def route(service_name):
        if service_name == "response":
            return producer
        return AsyncMock()

    flow.side_effect = route
    return flow, producer


@patch("trustgraph.retrieval.document_rag.rag.DocumentRag")
async def test_fetch_chunks_callback_uses_configured_librarian_timeout(mock_document_rag):
    processor = make_processor(timeout=45)
    instance = AsyncMock()
    instance.query.return_value = (
        "response", {"in_token": None, "out_token": None, "model": None},
    )
    mock_document_rag.return_value = instance
    flow, _ = make_flow()
    flow.librarian.fetch_document_texts = AsyncMock(return_value={})

    await processor.on_request(make_message(), MagicMock(), flow)

    fetch_chunks = mock_document_rag.call_args.kwargs["fetch_chunks"]
    await fetch_chunks(["chunk-a"])
    flow.librarian.fetch_document_texts.assert_awaited_once_with(
        document_ids=["chunk-a"], timeout=45,
    )


@patch("trustgraph.retrieval.document_rag.rag.DocumentRag")
async def test_old_librarian_client_without_batch_method_keeps_single_fetch_wiring(
    mock_document_rag,
):
    processor = make_processor()
    instance = AsyncMock()
    instance.query.return_value = (
        "response", {"in_token": None, "out_token": None, "model": None},
    )
    mock_document_rag.return_value = instance
    flow, _ = make_flow()
    flow.librarian = SimpleNamespace(
        fetch_document_text=AsyncMock(return_value="text")
    )

    await processor.on_request(make_message(), MagicMock(), flow)

    assert mock_document_rag.call_args.kwargs.get("fetch_chunks") is None


@pytest.mark.parametrize("long_id", ["x" * 1025, "\ud800"])
async def test_ineligible_ids_stay_on_stream_path_without_poisoning_batch(long_id):
    ids = ["small", long_id, "other"]
    batches = []
    stream_calls = []

    async def fetch_chunks(group):
        batches.append(list(group))
        return {key: f"batch:{key}" for key in group}

    async def fetch_chunk(key):
        stream_calls.append(key)
        return f"stream:{key}"

    docs, chunk_ids = await build_query(
        ids, fetch_chunk, fetch_chunks=fetch_chunks,
    ).get_docs([])

    assert batches == [["small", "other"]]
    assert stream_calls == [long_id]
    assert chunk_ids == ids
    assert docs == ["batch:small", f"stream:{long_id}", "batch:other"]


async def test_client_stop_during_batch_does_not_cancel_handler_or_retry():
    from trustgraph.base import AsyncLibrarianClient

    sent = asyncio.Event()
    client = AsyncLibrarianClient()
    client._producer = AsyncMock()
    client._producer.send.side_effect = lambda *args, **kwargs: sent.set()
    stream = AsyncMock()
    query = build_query(["chunk"], stream, client.fetch_document_texts)
    handler = asyncio.create_task(query.get_docs([]))
    await asyncio.wait_for(sent.wait(), timeout=1)
    await client.stop()

    # A CancelledError here would retire the shared ReceiverPool worker.
    with pytest.raises(RuntimeError, match="stopped"):
        await handler
    stream.assert_not_called()
    assert not client._pending
