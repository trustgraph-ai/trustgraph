import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.base.async_librarian_client import AsyncLibrarianClient
from trustgraph.base.serialization import dataclass_to_dict, dict_to_dataclass
from trustgraph.exceptions import RequestError
from trustgraph.librarian.librarian import Librarian
from trustgraph.librarian.service import Processor
from trustgraph.schema import Error, LibrarianRequest, LibrarianResponse
from trustgraph.tables.library import LibraryTableStore

pytestmark = pytest.mark.asyncio


def batch_request(ids):
    request = LibrarianRequest(operation="get-document-batch")
    request.document_ids = list(ids)
    return request


def batch_response(contents):
    response = LibrarianResponse()
    response.document_contents = dict(contents)
    return response


def unary_client(response):
    client = AsyncLibrarianClient()
    sent = []

    async def send(request, properties):
        sent.append(request)
        future = client._pending.get(properties["id"])
        if future is not None and response is not None:
            future.set_result(response)

    client._producer = SimpleNamespace(send=send)
    return client, sent


def make_librarian(object_ids, read_side_effect):
    table = SimpleNamespace(
        get_document_object_ids=AsyncMock(return_value=object_ids)
    )
    blob = SimpleNamespace(
        get_first_range=AsyncMock(side_effect=read_side_effect)
    )
    with patch("trustgraph.librarian.librarian.BlobStore", return_value=blob), \
         patch("trustgraph.librarian.librarian.LibraryTableStore", return_value=table):
        librarian = Librarian(
            cassandra_host="localhost",
            cassandra_username=None,
            cassandra_password=None,
            object_store_endpoint="localhost:9000",
            object_store_access_key="access",
            object_store_secret_key="secret",
            bucket_name="library",
            keyspace="test",
            load_document=AsyncMock(),
        )
    return librarian, table, blob


async def test_batch_operation_uses_registered_workspace_at_service_entrypoint():
    processor = Processor.__new__(Processor)
    processor.librarian = MagicMock()
    response = batch_response({"doc-a": base64.b64encode(b"text").decode("ascii")})
    processor.librarian.get_document_batch = AsyncMock(return_value=response)
    producer = SimpleNamespace(send=AsyncMock())
    processor.workspace_consumers = {
        "registered-workspace": {"librarian-response": producer}
    }

    request = batch_request(["doc-a"])
    message = MagicMock()
    message.value.return_value = request
    message.properties.return_value = {"id": "request-1"}

    await processor.on_librarian_request(
        message, None, None, workspace="registered-workspace",
    )

    processor.librarian.get_document_batch.assert_awaited_once_with(
        request, "registered-workspace",
    )
    producer.send.assert_awaited_once()
    sent_response = producer.send.await_args.args[0]
    assert sent_response.error is None
    assert sent_response.document_contents["doc-a"] == base64.b64encode(b"text").decode("ascii")


async def test_batch_fields_roundtrip_json_with_null_and_empty_values():
    request = batch_request(["empty", "missing"])
    request_wire = json.loads(json.dumps(dataclass_to_dict(request)))
    decoded_request = dict_to_dataclass(request_wire, LibrarianRequest)

    encoded_text = base64.b64encode("hello".encode()).decode("ascii")
    response = batch_response({
        "empty": "",
        "missing": None,
        "present": encoded_text,
    })
    response_wire = json.loads(json.dumps(dataclass_to_dict(response)))
    decoded_response = dict_to_dataclass(response_wire, LibrarianResponse)

    assert request_wire["document_ids"] == ["empty", "missing"]
    assert decoded_request.document_ids == ["empty", "missing"]
    assert response_wire["document_contents"] == {
        "empty": "",
        "missing": None,
        "present": encoded_text,
    }
    assert decoded_response.document_contents == {
        "empty": "",
        "missing": None,
        "present": encoded_text,
    }


async def test_fetch_document_texts_decodes_partial_results_and_preserves_empty():
    contents = {
        "present": base64.b64encode("hello 東京".encode()).decode("ascii"),
        "empty": "",
        "missing": None,
        "bad-base64": "!!!",
        "bad-utf8": base64.b64encode(b"\xff").decode("ascii"),
        "exact": base64.b64encode(b"x" * (16 * 1024)).decode("ascii"),
        "oversized": base64.b64encode(b"x" * (16 * 1024 + 1)).decode("ascii"),
    }
    client, sent = unary_client(batch_response(contents))

    result = await client.fetch_document_texts(
        [
            "present", "empty", "missing", "bad-base64", "bad-utf8",
            "exact", "oversized",
        ],
        timeout=7,
    )

    assert set(result) == {"present", "empty", "exact"}
    assert result["present"] == "hello 東京"
    assert result["empty"] == ""
    assert result["exact"] == "x" * (16 * 1024)
    assert len(sent) == 1
    assert sent[0].operation == "get-document-batch"
    assert sent[0].document_ids == [
        "present", "empty", "missing", "bad-base64", "bad-utf8",
        "exact", "oversized",
    ]


async def test_fetch_document_texts_rejects_malformed_response_envelope():
    response = LibrarianResponse()
    response.document_contents = ["not", "a", "mapping"]
    client, _ = unary_client(response)

    with pytest.raises(ValueError, match="document_contents"):
        await client.fetch_document_texts(["doc-a"])


async def test_fetch_document_texts_unknown_operation_returns_no_batch_results():
    client, sent = unary_client(LibrarianResponse(
        error=Error(
            type="request-error",
            message="Invalid operation: get-document-batch",
        )
    ))

    assert await client.fetch_document_texts(["doc-a"]) == {}
    assert len(sent) == 1


@pytest.mark.parametrize("ids", [
    [f"doc-{i}" for i in range(33)],
    [""],
    ["x" * 1025],
    ["valid", None],
])
async def test_fetch_document_texts_bounds_count_and_ids_before_sending(ids):
    client, sent = unary_client(batch_response({}))

    with pytest.raises(ValueError):
        await client.fetch_document_texts(ids)
    assert sent == []


async def test_fetch_document_texts_accepts_32_ids_in_one_request():
    ids = [f"doc-{i}" for i in range(32)]
    client, sent = unary_client(batch_response({key: "" for key in ids}))

    assert await client.fetch_document_texts(ids) == {key: "" for key in ids}
    assert len(sent) == 1
    assert sent[0].document_ids == ids


async def test_request_cleans_pending_on_timeout():
    client, _ = unary_client(None)

    with pytest.raises(RuntimeError, match="Timeout"):
        await client.request(batch_request(["doc-a"]), timeout=0.01)
    assert client._pending == {}


async def test_request_cleans_pending_on_send_error():
    client = AsyncLibrarianClient()

    async def fail_send(request, properties):
        raise RuntimeError("send failed")

    client._producer = SimpleNamespace(send=fail_send)

    with pytest.raises(RuntimeError, match="send failed"):
        await client.request(batch_request(["doc-a"]))
    assert client._pending == {}


async def test_request_cancellation_is_preserved_and_cleans_pending():
    client = AsyncLibrarianClient()
    started = asyncio.Event()

    async def send(request, properties):
        started.set()

    client._producer = SimpleNamespace(send=send)
    task = asyncio.create_task(client.request(batch_request(["doc-a"]), timeout=30))
    await asyncio.wait_for(started.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client._pending == {}


async def test_batch_read_returns_keyed_base64_independent_of_mapping_order():
    object_ids = {
        "doc-a": "object-a",
        "doc-b": "object-b",
        "doc-empty": "object-empty",
    }
    bodies = {
        "object-a": b"alpha",
        "object-b": b"beta",
        "object-empty": b"",
    }

    async def read(object_id, length):
        return len(bodies[object_id]), bodies[object_id]

    librarian, table, blob = make_librarian(object_ids, read)
    response = await librarian.get_document_batch(
        batch_request(["doc-b", "missing", "doc-empty", "doc-a"]),
        "workspace-a",
    )

    table.get_document_object_ids.assert_awaited_once_with(
        "workspace-a", ["doc-b", "missing", "doc-empty", "doc-a"],
    )
    assert blob.get_first_range.await_count == 3
    assert response.document_contents == {
        "doc-b": base64.b64encode(b"beta").decode("ascii"),
        "missing": None,
        "doc-empty": "",
        "doc-a": base64.b64encode(b"alpha").decode("ascii"),
    }


async def test_batch_read_leaves_oversize_failed_and_short_reads_unresolved():
    object_ids = {
        "small": "object-small",
        "exact": "object-exact",
        "large": "object-large",
        "failed": "object-failed",
        "short": "object-short",
    }

    async def read(object_id, length):
        if object_id == "object-small":
            return 5, b"small"
        if object_id == "object-exact":
            return 16 * 1024, b"x" * 16 * 1024
        if object_id == "object-large":
            return 16 * 1024 + 1, b"partial"
        if object_id == "object-short":
            return 5, b"abc"
        raise RuntimeError("object unavailable")

    librarian, _, _ = make_librarian(object_ids, read)
    response = await librarian.get_document_batch(
        batch_request(["small", "exact", "large", "failed", "short"]), "workspace-a",
    )

    assert response.document_contents == {
        "small": base64.b64encode(b"small").decode("ascii"),
        "exact": base64.b64encode(b"x" * 16 * 1024).decode("ascii"),
        "large": None,
        "failed": None,
        "short": None,
    }


async def test_batch_read_validates_count_and_ids_before_cassandra():
    librarian, table, blob = make_librarian({}, AsyncMock())

    for ids in (
        [f"doc-{i}" for i in range(33)],
        [""],
        ["x" * 1025],
        ["valid", None],
    ):
        with pytest.raises(RequestError):
            await librarian.get_document_batch(batch_request(ids), "workspace-a")

    table.get_document_object_ids.assert_not_called()
    blob.get_first_range.assert_not_called()


async def test_empty_batch_does_not_issue_empty_cassandra_in_query():
    librarian, table, blob = make_librarian({}, AsyncMock())

    response = await librarian.get_document_batch(batch_request([]), "workspace-a")

    assert response.document_contents == {}
    table.get_document_object_ids.assert_not_called()
    blob.get_first_range.assert_not_called()


async def test_concurrent_batches_share_four_object_read_budget():
    ids = [f"doc-{i}" for i in range(8)]
    object_ids = {key: f"object-{key}" for key in ids}
    active = 0
    peak = 0
    four_started = asyncio.Event()
    release = asyncio.Event()

    async def read(object_id, length):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 4:
            four_started.set()
        try:
            await release.wait()
            return 1, b"x"
        finally:
            active -= 1

    librarian, _, _ = make_librarian(object_ids, read)
    first = asyncio.create_task(
        librarian.get_document_batch(batch_request(ids[:4]), "workspace-a")
    )
    second = asyncio.create_task(
        librarian.get_document_batch(batch_request(ids[4:]), "workspace-a")
    )

    await asyncio.wait_for(four_started.wait(), timeout=1)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert peak <= 4
    release.set()
    responses = await asyncio.gather(first, second)

    assert peak == 4
    assert all(
        value == base64.b64encode(b"x").decode("ascii")
        for response in responses
        for value in response.document_contents.values()
    )


async def test_batch_read_cancellation_drains_started_object_reads():
    ids = [f"doc-{i}" for i in range(8)]
    object_ids = {key: f"object-{key}" for key in ids}
    started = []
    cleaned = []
    all_started = asyncio.Event()

    async def read(object_id, length):
        started.append(object_id)
        if len(started) == 4:
            all_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.append(object_id)

    librarian, _, _ = make_librarian(object_ids, read)
    task = asyncio.create_task(
        librarian.get_document_batch(batch_request(ids), "workspace-a")
    )
    await asyncio.wait_for(all_started.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(started) == 4
    assert sorted(cleaned) == sorted(started)


async def test_cassandra_batch_mapping_uses_workspace_list_bindings_and_row_ids():
    store = LibraryTableStore.__new__(LibraryTableStore)
    queries = []

    class FakeCassandra:
        def prepare(self, query):
            queries.append(" ".join(query.split()))
            return SimpleNamespace(query_string=query)

    store.cassandra = FakeCassandra()
    store.prepare_statements()
    matching = [
        query for query in queries
        if query == "SELECT id, object_id FROM document WHERE workspace = ? AND id IN ?"
    ]
    assert len(matching) == 1

    rows = [("doc-b", "object-b"), ("doc-a", "object-a")]
    calls = []

    async def execute(session, statement, parameters):
        calls.append((session, statement, parameters))
        return rows

    with patch("trustgraph.tables.library.async_execute", new=execute):
        result = await store.get_document_object_ids(
            "workspace-a", ["doc-a", "doc-b", "doc-a"],
        )

    assert result == {"doc-b": "object-b", "doc-a": "object-a"}
    assert len(calls) == 1
    assert calls[0][2] == ("workspace-a", ["doc-a", "doc-b"])


async def test_cassandra_batch_mapping_empty_ids_never_executes():
    store = LibraryTableStore.__new__(LibraryTableStore)
    calls = []

    async def execute(session, statement, parameters):
        calls.append(parameters)
        return []

    with patch("trustgraph.tables.library.async_execute", new=execute):
        assert await store.get_document_object_ids("workspace-a", []) == {}

    assert calls == []


async def test_batch_read_30_valid_ids_one_mapping_select_and_30_bounded_reads():
    ids = [f"doc-{i}" for i in range(30)]
    object_ids = {key: f"object-{key}" for key in ids}
    read_lengths = []

    async def read(object_id, length):
        read_lengths.append(length)
        body = object_id.encode("ascii")
        return len(body), body

    librarian, table, blob = make_librarian(object_ids, read)
    response = await librarian.get_document_batch(batch_request(ids), "workspace-a")

    table.get_document_object_ids.assert_awaited_once_with("workspace-a", ids)
    assert blob.get_first_range.await_count == 30
    assert read_lengths == [16 * 1024] * 30
    assert set(response.document_contents) == set(ids)
    assert all(
        response.document_contents[key]
        == base64.b64encode(f"object-{key}".encode("ascii")).decode("ascii")
        for key in ids
    )


async def test_batch_cancel_holds_slot_until_executor_response_is_released():
    import threading
    from trustgraph.librarian.blob_store import BlobStore

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    responses = []

    def get_object(**kwargs):
        response = MagicMock(status=206, headers={"Content-Range": "bytes 0-0/1"})
        response.read.return_value = b"x"
        responses.append(response)
        if len(responses) == 4:
            loop.call_soon_threadsafe(started.set)
        release.wait(timeout=3)
        return response

    ids = list("abcd")
    librarian, _, _ = make_librarian(dict(zip(ids, ids)), None)
    blob = BlobStore.__new__(BlobStore)
    blob.bucket_name = "test"
    blob.max_retries = 1
    blob.client = SimpleNamespace(get_object=get_object)
    librarian.blob_store = blob
    task = asyncio.create_task(librarian.get_document_batch(batch_request(ids), "a"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.05)
        assert not done
        assert librarian.batch_object_read_budget.locked()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert len(responses) == 4
    for response in responses:
        response.close.assert_called_once()
        response.release_conn.assert_called_once()
    result = await librarian.get_document_batch(batch_request(ids), "b")
    assert result.document_contents == dict.fromkeys(ids, "eA==")
