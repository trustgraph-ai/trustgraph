"""
Unit tests for configurable chunk body replica I/O timeout in LibraryTableStore,
Librarian, and librarian Processor CLI/params.
"""

import argparse
import asyncio
import io
import uuid
from contextlib import redirect_stderr
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.librarian.librarian import Librarian
from trustgraph.librarian.service import Processor
from trustgraph.schema import LibrarianRequest
from trustgraph.tables.library import (
    CHUNK_BODY_REPLICA_IO_TIMEOUT,
    LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS,
    LibraryTableStore,
    validate_chunk_body_replica_io_timeout,
)


def _make_store_with_timeout(timeout):
    with patch("trustgraph.tables.library.Cluster") as mock_cluster:
        mock_cluster.return_value.connect.return_value = MagicMock()
        store = LibraryTableStore(
            cassandra_host="localhost",
            cassandra_username=None,
            cassandra_password=None,
            keyspace="test",
            chunk_body_replica_buckets=4,
            chunk_body_replica_io_timeout=timeout,
        )
    store.insert_chunk_body_replica_stmt = "insert-replica"
    store.get_chunk_body_replicas_stmt = "get-replicas"
    store.delete_chunk_body_replica_stmt = "delete-replica"
    store.chunk_body_replica_read_budget = asyncio.Semaphore(
        LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS
    )
    return store


def test_default_constant_and_validator():
    assert CHUNK_BODY_REPLICA_IO_TIMEOUT == 1.0
    assert validate_chunk_body_replica_io_timeout(2) == 2.0
    assert validate_chunk_body_replica_io_timeout(0.25) == 0.25


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -0.5, False, True, float("inf"), float("-inf"), float("nan"), "1.0", None],
)
def test_validator_rejects_invalid_timeouts(bad_timeout):
    with pytest.raises(ValueError, match="chunk_body_replica_io_timeout"):
        validate_chunk_body_replica_io_timeout(bad_timeout)


def test_library_table_store_default_and_custom_timeout():
    with patch("trustgraph.tables.library.Cluster") as mock_cluster:
        mock_cluster.return_value.connect.return_value = MagicMock()
        default_store = LibraryTableStore(
            cassandra_host="localhost",
            cassandra_username=None,
            cassandra_password=None,
            keyspace="test",
        )
        assert default_store.chunk_body_replica_io_timeout == 1.0

        custom_store = LibraryTableStore(
            cassandra_host="localhost",
            cassandra_username=None,
            cassandra_password=None,
            keyspace="test",
            chunk_body_replica_io_timeout=3.5,
        )
        assert custom_store.chunk_body_replica_io_timeout == 3.5


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, False, True, float("inf"), float("nan"), "2.0", None],
)
def test_library_table_store_rejects_invalid_timeout(bad_timeout):
    with patch("trustgraph.tables.library.Cluster") as mock_cluster:
        with pytest.raises(ValueError, match="chunk_body_replica_io_timeout"):
            LibraryTableStore(
                cassandra_host="localhost",
                cassandra_username=None,
                cassandra_password=None,
                keyspace="test",
                chunk_body_replica_io_timeout=bad_timeout,
            )
        mock_cluster.assert_not_called()


@pytest.mark.asyncio
async def test_add_chunk_body_replica_uses_configured_timeout():
    store = _make_store_with_timeout(2.75)
    seen_timeouts = []
    real_wait_for = asyncio.wait_for

    async def spy_wait_for(coro, timeout=None):
        seen_timeouts.append(timeout)
        return await real_wait_for(coro, timeout=timeout)

    async def fake_execute(*args, **kwargs):
        return None

    with patch("trustgraph.tables.library.async_execute", new=fake_execute), \
         patch("trustgraph.tables.library.asyncio.wait_for", side_effect=spy_wait_for):
        ok = await store.add_chunk_body_replica("ws-1", uuid.uuid4(), b"abc")

    assert ok is True
    assert seen_timeouts == [2.75]


@pytest.mark.asyncio
async def test_get_chunk_body_replicas_uses_configured_timeout_budget():
    store = _make_store_with_timeout(0.02)
    object_id = uuid.uuid4()

    async def hang(*args, **kwargs):
        await asyncio.Event().wait()

    with patch("trustgraph.tables.library.async_execute", new=hang):
        result = await asyncio.wait_for(
            store.get_chunk_body_replicas("ws-1", [object_id]),
            timeout=0.5,
        )

    assert result == {}


def test_librarian_threads_replica_io_timeout_into_table_store():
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
        assert default_librarian.chunk_body_replica_io_timeout == 1.0
        assert table_store.call_args.kwargs["chunk_body_replica_io_timeout"] == 1.0

        table_store.reset_mock()
        custom_librarian = Librarian(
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
            chunk_body_replica_io_timeout=4.25,
        )
        assert custom_librarian.chunk_body_replica_io_timeout == 4.25
        assert table_store.call_args.kwargs["chunk_body_replica_io_timeout"] == 4.25


@pytest.mark.parametrize(
    "bad_timeout",
    [0, -1, False, True, float("inf"), float("nan"), "1.0", None],
)
def test_librarian_rejects_invalid_replica_io_timeout(bad_timeout):
    with patch("trustgraph.librarian.librarian.BlobStore"), \
         patch("trustgraph.librarian.librarian.LibraryTableStore"):
        with pytest.raises(ValueError, match="chunk_body_replica_io_timeout"):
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
                chunk_body_replica_io_timeout=bad_timeout,
            )


@pytest.mark.asyncio
async def test_remove_document_uses_configured_replica_io_timeout():
    with patch("trustgraph.librarian.librarian.BlobStore") as mock_blob_cls, \
         patch("trustgraph.librarian.librarian.LibraryTableStore") as mock_table_cls:
        mock_blob_cls.return_value = MagicMock(remove=AsyncMock())
        mock_table_cls.return_value = MagicMock(
            document_exists=AsyncMock(return_value=True),
            list_children=AsyncMock(return_value=[]),
            get_document_object_id=AsyncMock(return_value=uuid.uuid4()),
            remove_chunk_body_replica=AsyncMock(return_value=None),
            remove_document=AsyncMock(return_value=None),
        )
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
            chunk_body_replica_buckets=4,
            chunk_body_replica_io_timeout=3.75,
        )

    seen_timeouts = []
    real_wait_for = asyncio.wait_for

    async def spy_wait_for(coro, timeout=None):
        seen_timeouts.append(timeout)
        return await real_wait_for(coro, timeout=timeout)

    with patch("trustgraph.librarian.librarian.asyncio.wait_for", side_effect=spy_wait_for):
        await librarian.remove_document(
            LibrarianRequest(operation="remove-document", document_id="doc-1"),
            "ws-1",
        )

    assert seen_timeouts == [3.75]


def test_processor_cli_parses_chunk_body_replica_io_timeout():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    assert parser.parse_args([]).chunk_body_replica_io_timeout == 1.0
    assert parser.parse_args([
        "--chunk-body-replica-io-timeout", "2.5",
    ]).chunk_body_replica_io_timeout == 2.5


@pytest.mark.parametrize("invalid", ["0", "-1", "nan", "inf", "-inf", "abc"])
def test_processor_cli_rejects_invalid_chunk_body_replica_io_timeout(invalid):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    with redirect_stderr(io.StringIO()):
        with pytest.raises(SystemExit):
            parser.parse_args(["--chunk-body-replica-io-timeout", invalid])


def test_processor_threads_chunk_body_replica_io_timeout_to_librarian():
    with patch("trustgraph.librarian.service.WorkspaceProcessor.__init__", return_value=None), \
         patch.object(Processor, "register_config_handler"), \
         patch("trustgraph.librarian.service.Librarian") as mock_librarian:
        Processor(
            id="librarian",
            chunk_body_replica_io_timeout=6.5,
        )

    assert mock_librarian.call_args.kwargs["chunk_body_replica_io_timeout"] == 6.5


@pytest.mark.parametrize(
    "bad_timeout",
    [0, -1, False, True, float("inf"), float("nan"), "1.0", None],
)
def test_processor_rejects_invalid_chunk_body_replica_io_timeout(bad_timeout):
    with patch("trustgraph.librarian.service.WorkspaceProcessor.__init__", return_value=None), \
         patch("trustgraph.librarian.service.Librarian"):
        with pytest.raises(ValueError, match="chunk_body_replica_io_timeout"):
            Processor(
                id="librarian",
                chunk_body_replica_io_timeout=bad_timeout,
            )
