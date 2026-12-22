import asyncio
from unittest.mock import AsyncMock

import pytest

from trustgraph.retrieval.document_rag.document_rag import DocumentRag, Query
from trustgraph.schema import ChunkMatch


def build_query(ids, fetch_chunk):
    index = AsyncMock()
    index.query.return_value = [ChunkMatch(chunk_id=key) for key in ids]
    rag = DocumentRag(
        None, None, None, fetch_chunk=fetch_chunk,
        retrieval_mode="keyword", kw_index_client=index,
    )
    return Query(rag, "workspace", "collection", verbose=False)


@pytest.mark.asyncio
async def test_get_docs_refills_free_slots_and_preserves_rank():
    ids = [f"chunk-{i}" for i in range(8)]
    started = asyncio.Queue()
    gates = {key: asyncio.Event() for key in ids}
    active = set()
    peak = 0

    async def fetch_chunk(key):
        nonlocal peak
        active.add(key)
        peak = max(peak, len(active))
        started.put_nowait(key)
        await gates[key].wait()
        active.remove(key)
        return f"content:{key}"

    task = asyncio.create_task(build_query(ids, fetch_chunk).get_docs([]))
    try:
        for _ in range(4):
            await asyncio.wait_for(started.get(), timeout=2)
        assert active == set(ids[:4])
        gates[ids[2]].set()
        assert await asyncio.wait_for(started.get(), timeout=2) == ids[4]
        assert active == {ids[0], ids[1], ids[3], ids[4]}
    finally:
        for gate in gates.values():
            gate.set()
        docs, chunk_ids = await task

    assert peak == 4
    assert docs == [f"content:{key}" for key in ids]
    assert chunk_ids == ids


@pytest.mark.asyncio
async def test_get_docs_skips_failed_fetches_and_keeps_duplicate_ids(caplog):
    ids = ["alpha", "", "failure", "timeout", "empty", "alpha", "late"]
    calls = []

    async def fetch_chunk(key):
        calls.append(key)
        if key == "failure":
            raise RuntimeError("fetch exploded")
        if key == "timeout":
            raise asyncio.TimeoutError("fetch timed out")
        return "" if key == "empty" else f"content:{key}"

    with caplog.at_level("WARNING"):
        docs, chunk_ids = await build_query(ids, fetch_chunk).get_docs([])

    assert "" not in calls
    assert chunk_ids == ["alpha", "empty", "alpha", "late"]
    assert docs == ["content:alpha", "", "content:alpha", "content:late"]
    assert "failure: fetch exploded" in caplog.text
    assert "timeout: fetch timed out" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_query", [True, False], ids=["query", "fetch"])
async def test_get_docs_cancellation_waits_for_outstanding_fetches(cancel_query):
    ids = [f"chunk-{i}" for i in range(8)]
    full = asyncio.Event()
    started = []
    cleaned_up = []

    async def fetch_chunk(key):
        started.append(key)
        if len(started) == 4:
            full.set()
        try:
            if not cancel_query and key == ids[0]:
                await full.wait()
                raise asyncio.CancelledError
            await asyncio.Event().wait()
        finally:
            # Keep some fetches in cleanup after the first one finishes.
            if key != ids[0]:
                await asyncio.sleep(0.01)
            cleaned_up.append(key)

    task = asyncio.create_task(build_query(ids, fetch_chunk).get_docs([]))
    try:
        if cancel_query:
            await asyncio.wait_for(full.wait(), timeout=2)
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert set(started) == set(ids[:4])
    assert set(cleaned_up) == set(started)
