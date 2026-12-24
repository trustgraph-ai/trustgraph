import argparse
import asyncio
import base64
import io
import logging
import re
import uuid
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.librarian.librarian import Librarian
from trustgraph.librarian.service import Processor
from trustgraph.schema import DocumentMetadata, LibrarianRequest
from trustgraph.tables.library import (
    LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS, LibraryTableStore,
)

MAX_CHUNK_BODY = 16 * 1024


def normalized(query):
    return re.sub(r"\s+", " ", query).strip()


def batch_request(ids):
    request = LibrarianRequest(operation="get-document-batch")
    request.document_ids = list(ids)
    return request


def document_metadata(
    document_id="chunk-doc",
    document_type="chunk",
    parent_id="",
):
    return DocumentMetadata(
        id=document_id,
        time=1,
        kind="text/plain",
        title="chunk",
        comments="",
        metadata=[],
        tags=[],
        parent_id=parent_id,
        document_type=document_type,
    )


def add_request(body=b"body", document_type="chunk", document_id="chunk-doc"):
    return LibrarianRequest(
        operation="add-document",
        document_metadata=document_metadata(document_id, document_type),
        content=base64.b64encode(body),
    )


def child_request(body=b"body", document_type="chunk", document_id="child-doc"):
    return LibrarianRequest(
        operation="add-child-document",
        document_metadata=document_metadata(
            document_id, document_type, parent_id="parent-doc",
        ),
        content=base64.b64encode(body),
    )


def make_librarian(buckets=4):
    librarian = Librarian.__new__(Librarian)
    librarian.blob_store = SimpleNamespace(
        add=AsyncMock(),
        remove=AsyncMock(),
        get_first_range=AsyncMock(),
    )
    librarian.table_store = SimpleNamespace(
        document_exists=AsyncMock(return_value=False),
        add_document=AsyncMock(),
        remove_document=AsyncMock(),
        list_children=AsyncMock(return_value=[]),
        get_document_object_id=AsyncMock(),
        get_document_object_ids=AsyncMock(return_value={}),
        add_chunk_body_replica=AsyncMock(),
        remove_chunk_body_replica=AsyncMock(),
        get_chunk_body_replicas=AsyncMock(return_value={}),
    )
    librarian.load_document = AsyncMock()
    librarian.min_chunk_size = 1
    librarian.batch_object_read_budget = asyncio.Semaphore(4)
    librarian.chunk_body_replica_buckets = buckets
    return librarian


def uuid_for_bucket(bucket, bucket_count):
    assert 0 <= bucket < bucket_count
    return uuid.UUID(int=bucket_count + bucket)


def make_table_store(buckets=4):
    store = LibraryTableStore.__new__(LibraryTableStore)
    store.keyspace = "test_keyspace"
    store.replication_factor = 1
    store.chunk_body_replica_buckets = buckets
    store.cassandra = MagicMock()
    store.insert_chunk_body_replica_stmt = "insert-replica"
    store.get_chunk_body_replicas_stmt = "get-replicas"
    store.delete_chunk_body_replica_stmt = "delete-replica"
    store.chunk_body_replica_read_budget = asyncio.Semaphore(
        LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS
    )
    return store


@pytest.mark.parametrize("buckets", [-1, True, 1.5, "4"])
def test_librarian_rejects_invalid_replica_bucket_count(buckets):
    with patch("trustgraph.librarian.librarian.BlobStore"), \
         patch("trustgraph.librarian.librarian.LibraryTableStore"):
        with pytest.raises(ValueError, match="chunk_body_replica_buckets"):
            Librarian(
                cassandra_host="localhost",
                cassandra_username=None,
                cassandra_password=None,
                object_store_endpoint="localhost:9000",
                object_store_access_key="access",
                object_store_secret_key="secret",
                bucket_name="library",
                keyspace="test",
                load_document=AsyncMock(),
                chunk_body_replica_buckets=buckets,
            )


def test_librarian_constructor_defaults_off_and_passes_enabled_count_to_table_store():
    with patch("trustgraph.librarian.librarian.BlobStore"), \
         patch("trustgraph.librarian.librarian.LibraryTableStore") as table_store:
        default_librarian = Librarian(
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
        assert default_librarian.chunk_body_replica_buckets == 0
        assert table_store.call_args.kwargs["chunk_body_replica_buckets"] == 0

        table_store.reset_mock()
        enabled_librarian = Librarian(
            cassandra_host="localhost",
            cassandra_username=None,
            cassandra_password=None,
            object_store_endpoint="localhost:9000",
            object_store_access_key="access",
            object_store_secret_key="secret",
            bucket_name="library",
            keyspace="test",
            load_document=AsyncMock(),
            chunk_body_replica_buckets=4,
        )
        assert enabled_librarian.chunk_body_replica_buckets == 4
        assert table_store.call_args.kwargs["chunk_body_replica_buckets"] == 4


def test_chunk_body_replica_cli_binding_defaults_to_zero_and_accepts_four():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    assert parser.parse_args([]).chunk_body_replica_buckets == 0
    assert parser.parse_args([
        "--chunk-body-replica-buckets", "4",
    ]).chunk_body_replica_buckets == 4


@pytest.mark.parametrize("invalid", ["-1", str(2 ** 31 + 1)])
def test_chunk_body_replica_cli_rejects_out_of_range_count(invalid):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    with redirect_stderr(io.StringIO()):
        with pytest.raises(SystemExit):
            parser.parse_args(["--chunk-body-replica-buckets", invalid])


@pytest.mark.parametrize("buckets", [-1, True, 1.5, "4"])
def test_service_rejects_invalid_replica_bucket_count_before_starting(buckets):
    with patch(
        "trustgraph.librarian.service.WorkspaceProcessor.__init__",
        lambda self, **params: None,
    ), patch(
        "trustgraph.base.async_processor.AsyncProcessor.register_config_handler",
        lambda self, *args, **kwargs: None,
    ), patch("trustgraph.librarian.service.Librarian"):
        with pytest.raises(ValueError, match="chunk_body_replica_buckets"):
            Processor(chunk_body_replica_buckets=buckets)


def test_real_service_passes_replica_bucket_count_to_librarian():
    with patch(
        "trustgraph.librarian.service.WorkspaceProcessor.__init__",
        lambda self, **params: None,
    ), patch(
        "trustgraph.base.async_processor.AsyncProcessor.register_config_handler",
        lambda self, *args, **kwargs: None,
    ), patch("trustgraph.librarian.service.Librarian") as librarian_class:
        Processor(chunk_body_replica_buckets=4)

    assert librarian_class.call_args.kwargs["chunk_body_replica_buckets"] == 4


def test_enabled_table_store_ddl_adds_replica_table_with_workspace_bucket_key():
    store = make_table_store(buckets=4)
    queries = []
    store.cassandra.execute.side_effect = lambda query: queries.append(query)

    store.ensure_cassandra_schema()

    replica_ddl = [
        normalized(query) for query in queries
        if "chunk_body_replica" in query
    ]
    assert len(replica_ddl) == 1
    assert "CREATE TABLE IF NOT EXISTS chunk_body_replica" in replica_ddl[0]
    assert "workspace text" in replica_ddl[0]
    assert "bucket int" in replica_ddl[0]
    assert "object_id uuid" in replica_ddl[0]
    assert "body blob" in replica_ddl[0]
    assert "PRIMARY KEY ((workspace, bucket), object_id)" in replica_ddl[0]


def test_disabled_table_store_emits_no_replica_ddl_or_prepared_copy_queries():
    store = make_table_store(buckets=0)
    ddl = []
    prepared = []
    store.cassandra.execute.side_effect = lambda query: ddl.append(query)
    store.cassandra.prepare.side_effect = lambda query: prepared.append(query) or query

    store.ensure_cassandra_schema()
    store.prepare_statements()

    assert not any("chunk_body_replica" in query for query in ddl)
    assert not any("chunk_body_replica" in query for query in prepared)


def test_enabled_table_store_prepares_insert_select_and_delete_statements():
    store = make_table_store(buckets=4)
    prepared = []
    store.cassandra.prepare.side_effect = lambda query: prepared.append(query) or query

    store.prepare_statements()

    queries = [normalized(query) for query in prepared]
    assert (
        "INSERT INTO chunk_body_replica "
        "(workspace, bucket, object_id, body) VALUES (?, ?, ?, ?)"
    ) in queries
    assert (
        "SELECT object_id, body FROM chunk_body_replica "
        "WHERE workspace = ? AND bucket = ? AND object_id IN ?"
    ) in queries
    assert (
        "DELETE FROM chunk_body_replica "
        "WHERE workspace = ? AND bucket = ? AND object_id = ?"
    ) in queries


@pytest.mark.asyncio
async def test_replica_cql_uses_derived_bucket_and_real_list_binds():
    store = make_table_store(buckets=4)
    object_id = uuid.uuid4()
    other_id = uuid.uuid4()
    bucket = object_id.int % 4
    calls = []

    async def execute(session, statement, parameters, *, budget=None):
        calls.append((statement, parameters))
        return []

    with patch("trustgraph.tables.library.async_execute", new=execute):
        await store.add_chunk_body_replica("workspace-a", object_id, b"body")
        await store.get_chunk_body_replicas("workspace-a", [object_id, other_id])
        await store.remove_chunk_body_replica("workspace-a", object_id)

    assert calls[0] == (
        "insert-replica", ("workspace-a", bucket, object_id, b"body"),
    )

    select_calls = [call for call in calls if call[0] == "get-replicas"]
    assert select_calls
    for _, parameters in select_calls:
        assert parameters[0] == "workspace-a"
        assert isinstance(parameters[2], list)
        assert all(isinstance(value, uuid.UUID) for value in parameters[2])
    assert sum(len(parameters[2]) for _, parameters in select_calls) == 2

    assert calls[-1] == (
        "delete-replica", ("workspace-a", bucket, object_id),
    )


@pytest.mark.asyncio
async def test_disabled_or_invalid_replica_copy_operations_issue_no_cql():
    store = make_table_store(buckets=0)
    calls = []

    async def execute(session, statement, parameters, *, budget=None):
        calls.append(parameters)
        return []

    with patch("trustgraph.tables.library.async_execute", new=execute):
        await store.add_chunk_body_replica("workspace-a", uuid.uuid4(), b"body")
        assert await store.get_chunk_body_replicas(
            "workspace-a", [uuid.uuid4()],
        ) == {}
        await store.remove_chunk_body_replica("workspace-a", uuid.uuid4())

    assert calls == []

    store = make_table_store(buckets=4)
    with patch("trustgraph.tables.library.async_execute", new=execute):
        await store.add_chunk_body_replica("workspace-a", "not-a-uuid", b"body")
        assert await store.get_chunk_body_replicas(
            "workspace-a", ["not-a-uuid"],
        ) == {}
        await store.remove_chunk_body_replica("workspace-a", "not-a-uuid")

    assert calls == []


@pytest.mark.asyncio
async def test_replica_bucket_read_preserves_hits_when_another_bucket_fails():
    store = make_table_store(buckets=4)
    first = uuid_for_bucket(0, 4)
    second = uuid_for_bucket(1, 4)

    async def execute(session, statement, parameters, *, budget=None):
        if parameters[1] == 0:
            raise RuntimeError("bucket unavailable")
        return [(object_id, b"hit") for object_id in parameters[2]]

    with patch("trustgraph.tables.library.async_execute", new=execute):
        result = await store.get_chunk_body_replicas(
            "workspace-a", [first, second],
        )

    assert result == {second: b"hit"}


@pytest.mark.asyncio
async def test_replica_bucket_read_rejects_foreign_and_malformed_row_uuids():
    store = make_table_store(buckets=4)
    requested = uuid.uuid4()
    foreign = uuid.uuid4()

    async def execute(session, statement, parameters, *, budget=None):
        return [
            (foreign, b"foreign"),
            ("not-a-uuid", b"malformed"),
            (None, b"missing"),
            (requested, b"valid"),
        ]

    with patch("trustgraph.tables.library.async_execute", new=execute):
        result = await store.get_chunk_body_replicas("workspace-a", [requested])

    assert result == {requested: b"valid"}


@pytest.mark.asyncio
async def test_replica_bucket_fanout_is_bounded_across_workspaces():
    store = make_table_store(buckets=8)
    first_ids = [uuid_for_bucket(bucket, 8) for bucket in range(4)]
    second_ids = [uuid_for_bucket(bucket, 8) for bucket in range(4, 8)]
    active = 0
    peak = 0
    four_started = asyncio.Event()
    release = asyncio.Event()
    workspaces = []

    class DriverFuture:
        def __init__(self, parameters):
            self.parameters = parameters

        def add_callbacks(self, success, failure):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            workspaces.append(self.parameters[0])
            if active == 4:
                four_started.set()

            async def finish():
                nonlocal active
                await release.wait()
                active -= 1
                success([(object_id, b"x") for object_id in self.parameters[2]])

            asyncio.create_task(finish())

    store.cassandra.execute_async.side_effect = lambda stmt, params: DriverFuture(params)
    first = asyncio.create_task(
        store.get_chunk_body_replicas("workspace-a", first_ids),
    )
    second = asyncio.create_task(
        store.get_chunk_body_replicas("workspace-b", second_ids),
    )
    await asyncio.wait_for(four_started.wait(), timeout=1)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert active == 4
    release.set()
    first_result, second_result = await asyncio.gather(first, second)
    assert peak == 4
    assert set(workspaces) == {"workspace-a", "workspace-b"}
    assert set(first_result) == set(first_ids)
    assert set(second_result) == set(second_ids)


@pytest.mark.asyncio
async def test_replica_bucket_read_cancellation_propagates_and_drains_started_reads():
    store = make_table_store(buckets=8)
    ids = [uuid_for_bucket(bucket, 8) for bucket in range(8)]
    started = []
    cleaned = []
    four_started = asyncio.Event()

    async def execute(session, statement, parameters, *, budget=None):
        started.append((parameters[0], parameters[1]))
        if len(started) == 4:
            four_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.append((parameters[0], parameters[1]))

    with patch("trustgraph.tables.library.async_execute", new=execute):
        task = asyncio.create_task(
            store.get_chunk_body_replicas("workspace-a", ids),
        )
        await asyncio.wait_for(four_started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert len(started) == 4
    assert sorted(cleaned) == sorted(started)


@pytest.mark.parametrize("document_type,size,expected", [
    ("chunk", 0, True),
    ("chunk", MAX_CHUNK_BODY, True),
    ("chunk", MAX_CHUNK_BODY + 1, False),
    ("page", 8, False),
    ("extracted", 8, False),
    ("source", 8, False),
])
@pytest.mark.asyncio
async def test_add_document_replicates_only_small_typed_chunks(
    document_type, size, expected,
):
    librarian = make_librarian(buckets=4)
    body = b"x" * size

    response = await librarian.add_document(
        add_request(body=body, document_type=document_type), "workspace-a",
    )

    assert response.error is None
    object_id = librarian.blob_store.add.await_args.args[0]
    assert isinstance(object_id, uuid.UUID)
    librarian.blob_store.add.assert_awaited_once_with(
        object_id, body, "text/plain",
    )
    if expected:
        librarian.table_store.add_chunk_body_replica.assert_awaited_once_with(
            "workspace-a", object_id, body,
        )
    else:
        librarian.table_store.add_chunk_body_replica.assert_not_called()


@pytest.mark.asyncio
async def test_add_child_document_replicates_typed_chunk_and_skips_legacy_extracted():
    librarian = make_librarian(buckets=4)
    librarian.table_store.document_exists.side_effect = [True, False]
    body = b"child chunk"

    response = await librarian.add_child_document(
        child_request(body=body, document_type="chunk"), "workspace-a",
    )

    assert response.error is None
    object_id = librarian.blob_store.add.await_args.args[0]
    librarian.table_store.add_chunk_body_replica.assert_awaited_once_with(
        "workspace-a", object_id, body,
    )

    librarian = make_librarian(buckets=4)
    librarian.table_store.document_exists.side_effect = [True, False]
    response = await librarian.add_child_document(
        child_request(body=body, document_type="extracted"), "workspace-a",
    )

    assert response.error is None
    librarian.table_store.add_chunk_body_replica.assert_not_called()


@pytest.mark.asyncio
async def test_replica_write_failure_does_not_fail_successful_authoritative_write():
    librarian = make_librarian(buckets=4)
    librarian.table_store.add_chunk_body_replica.side_effect = RuntimeError(
        "replica unavailable",
    )

    response = await librarian.add_document(
        add_request(body=b"authoritative"), "workspace-a",
    )

    assert response.error is None
    librarian.blob_store.add.assert_awaited_once()
    librarian.table_store.add_document.assert_awaited_once()
    librarian.table_store.add_chunk_body_replica.assert_awaited_once()


@pytest.mark.asyncio
async def test_replica_write_is_time_boxed_and_does_not_leak_cancellation():
    librarian = make_librarian(buckets=4)
    store = make_table_store(buckets=4)
    calls = []
    librarian.table_store.add_chunk_body_replica = store.add_chunk_body_replica

    async def hang(session, statement, parameters, *, budget=None):
        calls.append(parameters)
        await asyncio.Event().wait()

    with patch("trustgraph.tables.library.async_execute", new=hang), \
         patch("trustgraph.tables.library.CHUNK_BODY_REPLICA_IO_TIMEOUT", 0.02):
        response = await asyncio.wait_for(
            librarian.add_document(add_request(body=b"body"), "workspace-a"),
            timeout=1,
        )

    assert response.error is None
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_disabled_librarian_does_not_write_or_read_replicas():
    librarian = make_librarian(buckets=0)
    body = b"small chunk"

    await librarian.add_document(add_request(body=body), "workspace-a")

    librarian.table_store.add_chunk_body_replica.assert_not_called()

    object_id = uuid.uuid4()
    librarian.table_store.get_document_object_ids.return_value = {
        "chunk-doc": object_id,
    }

    async def read(read_object_id, length):
        return len(body), body

    librarian.blob_store.get_first_range.side_effect = read
    response = await librarian.get_document_batch(
        batch_request(["chunk-doc"]), "workspace-a",
    )

    librarian.table_store.get_chunk_body_replicas.assert_not_called()
    assert response.document_contents["chunk-doc"] == base64.b64encode(
        body,
    ).decode("ascii")


@pytest.mark.asyncio
async def test_direct_delete_removes_replica_before_authoritative_blob():
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    librarian.table_store.document_exists.return_value = True
    librarian.table_store.get_document_object_id.return_value = object_id
    events = []

    def replica_delete(workspace, value):
        events.append(("replica", value))

    def blob_delete(value):
        events.append(("blob", value))

    librarian.table_store.remove_chunk_body_replica.side_effect = replica_delete
    librarian.blob_store.remove.side_effect = blob_delete
    request = LibrarianRequest(operation="remove-document", document_id="doc")

    await librarian.remove_document(request, "workspace-a")

    assert events[:2] == [("replica", object_id), ("blob", object_id)]
    librarian.table_store.remove_document.assert_awaited_once_with(
        "workspace-a", "doc",
    )


@pytest.mark.asyncio
async def test_child_cascade_delete_removes_matching_child_replica_before_blob():
    librarian = make_librarian(buckets=4)
    child_object_id = uuid.uuid4()
    parent_object_id = uuid.uuid4()
    child = SimpleNamespace(id="child-doc")
    librarian.table_store.document_exists.return_value = True
    librarian.table_store.list_children.return_value = [child]
    librarian.table_store.get_document_object_id.side_effect = [
        child_object_id, parent_object_id,
    ]
    events = []

    def replica_delete(workspace, value):
        events.append(("replica", value))

    def blob_delete(value):
        events.append(("blob", value))

    librarian.table_store.remove_chunk_body_replica.side_effect = replica_delete
    librarian.blob_store.remove.side_effect = blob_delete
    request = LibrarianRequest(operation="remove-document", document_id="parent-doc")

    await librarian.remove_document(request, "workspace-a")

    assert ("replica", child_object_id) in events
    assert ("blob", child_object_id) in events
    assert events.index(("replica", child_object_id)) < events.index(
        ("blob", child_object_id),
    )


@pytest.mark.asyncio
async def test_replica_delete_failure_does_not_block_authoritative_delete():
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    librarian.table_store.document_exists.return_value = True
    librarian.table_store.get_document_object_id.return_value = object_id
    librarian.table_store.remove_chunk_body_replica.side_effect = RuntimeError(
        "replica unavailable",
    )
    request = LibrarianRequest(operation="remove-document", document_id="doc")

    response = await librarian.remove_document(request, "workspace-a")

    assert response.error is None
    librarian.table_store.remove_chunk_body_replica.assert_awaited_once_with(
        "workspace-a", object_id,
    )
    librarian.blob_store.remove.assert_awaited_once_with(object_id)
    librarian.table_store.remove_document.assert_awaited_once_with(
        "workspace-a", "doc",
    )


@pytest.mark.asyncio
async def test_batch_read_serves_exact_and_empty_replicas_without_s3_reads():
    librarian = make_librarian(buckets=4)
    hit_id = uuid.uuid4()
    empty_id = uuid.uuid4()
    missing_id = uuid.uuid4()
    mapping = {
        "hit": hit_id,
        "empty": empty_id,
        "missing": missing_id,
    }
    librarian.table_store.get_document_object_ids.return_value = mapping
    librarian.table_store.get_chunk_body_replicas.return_value = {
        hit_id: b"replica-hit",
        empty_id: b"",
    }

    async def read(object_id, length):
        assert object_id == missing_id
        return len(b"s3!"), b"s3!"

    librarian.blob_store.get_first_range.side_effect = read

    response = await librarian.get_document_batch(
        batch_request(["hit", "empty", "missing", "unmapped"]), "workspace-a",
    )

    assert response.document_contents == {
        "hit": base64.b64encode(b"replica-hit").decode("ascii"),
        "empty": "",
        "missing": base64.b64encode(b"s3!").decode("ascii"),
        "unmapped": None,
    }
    assert librarian.blob_store.get_first_range.await_count == 1


@pytest.mark.asyncio
async def test_batch_read_uses_current_mapping_so_reused_document_id_ignores_stale_replica():
    librarian = make_librarian(buckets=4)
    stale_id = uuid.uuid4()
    current_id = uuid.uuid4()
    librarian.table_store.get_document_object_ids.return_value = {
        "reused-doc": current_id,
    }
    librarian.table_store.get_chunk_body_replicas.return_value = {
        stale_id: b"stale-body",
        current_id: b"current-body",
    }

    response = await librarian.get_document_batch(
        batch_request(["reused-doc"]), "workspace-a",
    )

    assert response.document_contents == {
        "reused-doc": base64.b64encode(b"current-body").decode("ascii"),
    }
    librarian.blob_store.get_first_range.assert_not_called()


@pytest.mark.asyncio
async def test_batch_read_replica_results_are_isolated_by_workspace():
    librarian = make_librarian(buckets=4)
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()
    librarian.table_store.get_document_object_ids.side_effect = [
        {"doc": first_id},
        {"doc": second_id},
    ]
    librarian.table_store.get_chunk_body_replicas.side_effect = [
        {first_id: b"workspace-a-body"},
        {second_id: b"workspace-b-body"},
    ]

    first = await librarian.get_document_batch(batch_request(["doc"]), "workspace-a")
    second = await librarian.get_document_batch(batch_request(["doc"]), "workspace-b")

    assert first.document_contents["doc"] == base64.b64encode(
        b"workspace-a-body",
    ).decode("ascii")
    assert second.document_contents["doc"] == base64.b64encode(
        b"workspace-b-body",
    ).decode("ascii")
    assert librarian.table_store.get_chunk_body_replicas.await_args_list[0].args[0] == "workspace-a"
    assert librarian.table_store.get_chunk_body_replicas.await_args_list[1].args[0] == "workspace-b"


@pytest.mark.parametrize("invalid_body", [
    memoryview(bytes(2 * MAX_CHUNK_BODY)).cast("I"),
    b"x" * (MAX_CHUNK_BODY + 1),
    "not-bytes",
    None,
])
@pytest.mark.asyncio
async def test_batch_read_rejects_oversized_or_malformed_replica_and_uses_s3(
    invalid_body,
):
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    librarian.table_store.get_document_object_ids.return_value = {"doc": object_id}
    librarian.table_store.get_chunk_body_replicas.return_value = {
        object_id: invalid_body,
    }

    async def read(read_object_id, length):
        assert read_object_id == object_id
        return 13, b"authoritative"

    librarian.blob_store.get_first_range.side_effect = read
    response = await librarian.get_document_batch(batch_request(["doc"]), "workspace-a")

    assert response.document_contents["doc"] == base64.b64encode(
        b"authoritative",
    ).decode("ascii")
    librarian.blob_store.get_first_range.assert_awaited_once()


@pytest.mark.asyncio
async def test_batch_read_ignores_foreign_uuid_rows_not_in_current_mapping():
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    foreign_id = uuid.uuid4()
    librarian.table_store.get_document_object_ids.return_value = {"doc": object_id}
    librarian.table_store.get_chunk_body_replicas.return_value = {
        foreign_id: b"foreign",
    }

    async def read(read_object_id, length):
        assert read_object_id == object_id
        return 7, b"correct"

    librarian.blob_store.get_first_range.side_effect = read
    response = await librarian.get_document_batch(batch_request(["doc"]), "workspace-a")

    assert response.document_contents["doc"] == base64.b64encode(
        b"correct",
    ).decode("ascii")


@pytest.mark.asyncio
async def test_batch_read_partial_replica_success_reads_s3_for_unresolved_only():
    librarian = make_librarian(buckets=4)
    hit_id = uuid.uuid4()
    failed_bucket_id = uuid.uuid4()
    librarian.table_store.get_document_object_ids.return_value = {
        "hit": hit_id,
        "failed-bucket": failed_bucket_id,
    }
    librarian.table_store.get_chunk_body_replicas.return_value = {
        hit_id: b"hit-body",
    }
    fallback_reads = []

    async def read(object_id, length):
        fallback_reads.append(object_id)
        body = b"fallback"
        return len(body), body

    librarian.blob_store.get_first_range.side_effect = read
    response = await librarian.get_document_batch(
        batch_request(["hit", "failed-bucket"]), "workspace-a",
    )

    assert fallback_reads == [failed_bucket_id]
    assert response.document_contents == {
        "hit": base64.b64encode(b"hit-body").decode("ascii"),
        "failed-bucket": base64.b64encode(b"fallback").decode("ascii"),
    }


@pytest.mark.asyncio
async def test_batch_read_replica_failure_leaves_all_currently_mapped_reads_to_s3():
    librarian = make_librarian(buckets=4)
    ids = [uuid.uuid4(), uuid.uuid4()]
    librarian.table_store.get_document_object_ids.return_value = {
        "first": ids[0],
        "second": ids[1],
    }
    librarian.table_store.get_chunk_body_replicas.side_effect = RuntimeError(
        "replica scan failed",
    )
    fallback_reads = []

    async def read(object_id, length):
        fallback_reads.append(object_id)
        body = object_id.bytes[:4]
        return len(body), body

    librarian.blob_store.get_first_range.side_effect = read
    response = await librarian.get_document_batch(
        batch_request(["first", "second"]), "workspace-a",
    )

    assert sorted(fallback_reads) == sorted(ids)
    assert response.document_contents["first"] is not None
    assert response.document_contents["second"] is not None


@pytest.mark.asyncio
async def test_batch_read_replica_lookup_is_time_boxed_and_falls_back_to_s3():
    librarian = make_librarian(buckets=4)
    store = make_table_store(buckets=4)
    object_id = uuid.uuid4()
    calls = []
    librarian.table_store.get_document_object_ids.return_value = {"doc": object_id}
    librarian.table_store.get_chunk_body_replicas = store.get_chunk_body_replicas

    async def hang(session, statement, parameters, *, budget=None):
        calls.append(parameters)
        await asyncio.Event().wait()

    async def read(read_object_id, length):
        return len(b"s3!"), b"s3!"

    librarian.blob_store.get_first_range.side_effect = read
    with patch("trustgraph.tables.library.async_execute", new=hang), \
         patch("trustgraph.tables.library.CHUNK_BODY_REPLICA_IO_TIMEOUT", 0.02):
        response = await asyncio.wait_for(
            librarian.get_document_batch(batch_request(["doc"]), "workspace-a"),
            timeout=1,
        )

    assert response.document_contents["doc"] == base64.b64encode(b"s3!").decode("ascii")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_table_store_rejects_invalid_constructor_bucket_count_before_connecting():
    with patch("trustgraph.tables.library.Cluster") as cluster:
        with pytest.raises(ValueError, match="chunk_body_replica_buckets"):
            LibraryTableStore(
                "localhost", None, None, "test", chunk_body_replica_buckets=-1,
            )

    cluster.assert_not_called()


@pytest.mark.asyncio
async def test_replica_bucket_timeout_preserves_hits_from_successful_buckets():
    store = make_table_store(buckets=4)
    hanging = uuid_for_bucket(0, 4)
    successful = uuid_for_bucket(1, 4)

    async def execute(session, statement, parameters, *, budget=None):
        if parameters[1] == 0:
            await asyncio.Event().wait()
        return [(object_id, b"hit") for object_id in parameters[2]]

    with patch("trustgraph.tables.library.async_execute", new=execute), \
         patch("trustgraph.tables.library.CHUNK_BODY_REPLICA_IO_TIMEOUT", 0.02):
        result = await asyncio.wait_for(
            store.get_chunk_body_replicas("workspace-a", [hanging, successful]),
            timeout=1,
        )

    assert result == {successful: b"hit"}


@pytest.mark.asyncio
async def test_replica_timeout_includes_waiting_for_a_read_slot():
    store = make_table_store(buckets=4)
    object_id = uuid_for_bucket(0, 4)
    budget = store.chunk_body_replica_read_budget
    for _ in range(LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS):
        await budget.acquire()

    with patch("trustgraph.tables.library.CHUNK_BODY_REPLICA_IO_TIMEOUT", 0.01):
        try:
            result = await asyncio.wait_for(
                store.get_chunk_body_replicas("workspace-a", [object_id]),
                timeout=0.25,
            )
        finally:
            for _ in range(LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS):
                budget.release()

    assert result == {}
    store.cassandra.execute_async.assert_not_called()


@pytest.mark.asyncio
async def test_complete_upload_never_writes_chunk_body_replica():
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    session = {
        "upload_id": "upload-1",
        "workspace": "workspace-a",
        "document_id": "multipart-doc",
        "document_metadata": (
            '{"id": "multipart-doc", "time": 1, "kind": "text/plain", '
            '"title": "", "comments": "", "tags": []}'
        ),
        "s3_upload_id": "s3-upload",
        "object_id": object_id,
        "total_size": 4,
        "chunk_size": 4,
        "total_chunks": 1,
        "chunks_received": {0: "etag"},
    }
    librarian.table_store.get_upload_session = AsyncMock(return_value=session)
    librarian.table_store.delete_upload_session = AsyncMock()
    librarian.blob_store.complete_multipart_upload = AsyncMock()
    request = LibrarianRequest(operation="complete-upload", upload_id="upload-1")

    response = await librarian.complete_upload(request, "workspace-a")

    assert response.error is None
    librarian.table_store.add_chunk_body_replica.assert_not_called()


@pytest.mark.asyncio
async def test_batch_read_accepts_exact_size_replica_body():
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    body = b"x" * MAX_CHUNK_BODY
    librarian.table_store.get_document_object_ids.return_value = {"doc": object_id}
    librarian.table_store.get_chunk_body_replicas.return_value = {object_id: body}

    response = await librarian.get_document_batch(batch_request(["doc"]), "workspace-a")

    assert response.document_contents["doc"] == base64.b64encode(body).decode("ascii")
    librarian.blob_store.get_first_range.assert_not_called()


@pytest.mark.asyncio
async def test_batch_read_cancellation_during_replica_lookup_propagates():
    librarian = make_librarian(buckets=4)
    object_id = uuid.uuid4()
    started = asyncio.Event()
    librarian.table_store.get_document_object_ids.return_value = {"doc": object_id}

    async def hang(workspace, object_ids):
        started.set()
        await asyncio.Event().wait()

    librarian.table_store.get_chunk_body_replicas.side_effect = hang
    task = asyncio.create_task(
        librarian.get_document_batch(batch_request(["doc"]), "workspace-a"),
    )
    await asyncio.wait_for(started.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    librarian.blob_store.get_first_range.assert_not_called()


@pytest.mark.asyncio
async def test_replica_write_failure_log_does_not_include_plaintext_body(caplog):
    librarian = make_librarian(buckets=4)
    body = b"plaintext-canary"
    librarian.table_store.add_chunk_body_replica.side_effect = RuntimeError(
        "plaintext-canary",
    )

    with caplog.at_level(logging.WARNING):
        response = await librarian.add_document(
            add_request(body=body), "workspace-a",
        )

    assert response.error is None
    assert "plaintext-canary" not in caplog.text


@pytest.mark.asyncio
async def test_batch_read_integrates_real_replica_fanout_with_current_mapping():
    librarian = make_librarian(buckets=4)
    store = make_table_store(buckets=4)
    object_id = uuid.uuid4()
    calls = []
    librarian.table_store.get_document_object_ids.return_value = {"doc": object_id}
    librarian.table_store.get_chunk_body_replicas = store.get_chunk_body_replicas

    async def execute(session, statement, parameters, *, budget=None):
        calls.append((statement, parameters))
        return [(object_id, b"integrated")]

    with patch("trustgraph.tables.library.async_execute", new=execute):
        response = await librarian.get_document_batch(
            batch_request(["doc"]), "workspace-a",
        )

    assert response.document_contents["doc"] == base64.b64encode(
        b"integrated",
    ).decode("ascii")
    assert calls == [(
        "get-replicas",
        (
            "workspace-a",
            object_id.int % 4,
            [object_id],
        ),
    )]
    librarian.blob_store.get_first_range.assert_not_called()


@pytest.mark.asyncio
async def test_malformed_mapping_object_ids_bypass_replica_and_keep_s3_behavior():
    librarian = make_librarian(buckets=4)
    librarian.table_store.get_document_object_ids.return_value = {
        "doc": "not-a-uuid",
    }

    async def read(object_id, length):
        assert object_id == "not-a-uuid"
        return 3, b"old"

    librarian.blob_store.get_first_range.side_effect = read
    response = await librarian.get_document_batch(batch_request(["doc"]), "workspace-a")

    librarian.table_store.get_chunk_body_replicas.assert_not_called()
    assert response.document_contents["doc"] == base64.b64encode(b"old").decode("ascii")


def test_replica_retention_warning_is_visible_in_cli_help():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    help_text = normalized(parser.format_help())
    assert "plaintext" in help_text
    assert "cleanup" in help_text


@pytest.mark.asyncio
async def test_incomplete_cascade_preserves_parent_for_retry():
    librarian = make_librarian()
    table = librarian.table_store
    ids = {"child": uuid.uuid4(), "parent": uuid.uuid4()}
    table.document_exists.return_value = True
    table.list_children.return_value = [SimpleNamespace(id="child")]
    table.get_document_object_id.side_effect = lambda ws, doc: ids[doc]
    table.remove_chunk_body_replica.side_effect = TimeoutError
    table.remove_document.side_effect = [RuntimeError("mapping still live"), None]
    request = LibrarianRequest(operation="remove-document", document_id="parent")

    with pytest.raises(RuntimeError, match="mapping still live"):
        await librarian.remove_document(request, "ws")

    table.remove_document.assert_awaited_once_with("ws", "child")
    librarian.blob_store.remove.assert_awaited_once_with(ids["child"])


@pytest.mark.asyncio
async def test_replica_deletes_share_a_budget_across_children_and_parent():
    librarian = make_librarian()
    table = librarian.table_store
    table.document_exists.return_value = True
    table.list_children.return_value = [SimpleNamespace(id=str(i)) for i in range(61)]
    table.get_document_object_id.side_effect = lambda *_: uuid.uuid4()
    table.remove_chunk_body_replica = make_table_store().remove_chunk_body_replica
    request = LibrarianRequest(operation="remove-document", document_id="parent")

    async def stall(*args):
        await asyncio.Event().wait()

    with patch("trustgraph.tables.library.async_execute", new=stall):
        await asyncio.wait_for(librarian.remove_document(request, "ws"), timeout=2)

    assert table.remove_document.await_count == 62
    assert librarian.blob_store.remove.await_count == 62


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_driver_callbacks_release_replica_slots_after_timeout_or_cancel(cancel):
    store = make_table_store()
    ids = [uuid.UUID(int=i) for i in range(4, 8)]
    pending = []
    started = asyncio.Event()

    class DriverFuture:
        def add_callbacks(self, success, failure):
            pending.append((success, failure))
            if len(pending) == 4:
                started.set()

    store.cassandra.execute_async.side_effect = lambda *_: DriverFuture()
    with patch("trustgraph.tables.library.CHUNK_BODY_REPLICA_IO_TIMEOUT", 0.05):
        first = asyncio.create_task(store.get_chunk_body_replicas("ws", ids))
        await asyncio.wait_for(started.wait(), timeout=1)
        if cancel:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            assert await first == {}
        assert await store.get_chunk_body_replicas("other", ids) == {}
        assert len(pending) == 4
        for i, (success, failure) in enumerate(pending):
            if i % 2:
                success([])
            else:
                failure(TimeoutError())
        pending.clear()
        started.clear()
        third = asyncio.create_task(store.get_chunk_body_replicas("ws", ids))
        await asyncio.wait_for(started.wait(), timeout=1)
        for success, _ in pending:
            success([(key, b"ok") for key in ids])
        assert await third == dict.fromkeys(ids, b"ok")
