"""
Tests for librarian chunked upload operations:
begin_upload, upload_chunk, complete_upload, abort_upload, get_upload_status,
list_uploads, and stream_document.
"""

import base64
import io
import json
import math
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from minio import Minio
from minio.error import InvalidResponseError, S3Error
from urllib3 import HTTPResponse
from trustgraph.librarian.blob_store import BlobStore
from trustgraph.librarian.librarian import Librarian, DEFAULT_CHUNK_SIZE
from trustgraph.exceptions import RequestError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_librarian(min_chunk_size=1):
    """Create a Librarian with mocked blob_store and table_store."""
    lib = Librarian.__new__(Librarian)
    lib.blob_store = MagicMock()
    lib.blob_store.create_multipart_upload = AsyncMock()
    lib.blob_store.upload_part = AsyncMock()
    lib.blob_store.complete_multipart_upload = AsyncMock()
    lib.blob_store.abort_multipart_upload = AsyncMock()
    lib.table_store = AsyncMock()
    lib.load_document = AsyncMock()
    lib.min_chunk_size = min_chunk_size
    return lib


def _make_doc_metadata(
    doc_id="doc-1", kind="application/pdf", title="Test Doc"
):
    meta = MagicMock()
    meta.id = doc_id
    meta.kind = kind
    meta.title = title
    meta.time = 1700000000
    meta.comments = ""
    meta.tags = []
    return meta


def _make_begin_request(
    doc_id="doc-1", kind="application/pdf",
    total_size=10_000_000, chunk_size=0
):
    req = MagicMock()
    req.document_metadata = _make_doc_metadata(doc_id=doc_id, kind=kind)
    req.total_size = total_size
    req.chunk_size = chunk_size
    return req


def _make_upload_chunk_request(upload_id="up-1", chunk_index=0, content=b"data"):
    req = MagicMock()
    req.upload_id = upload_id
    req.chunk_index = chunk_index
    req.content = base64.b64encode(content)
    return req


def _make_session(
    workspace="alice", total_chunks=5, chunk_size=2_000_000,
    total_size=10_000_000, chunks_received=None, object_id="obj-1",
    s3_upload_id="s3-up-1", document_metadata=None, document_id="doc-1",
):
    if chunks_received is None:
        chunks_received = {}
    if document_metadata is None:
        document_metadata = json.dumps({
            "id": document_id, "kind": "application/pdf",
            "title": "Test", "time": 1700000000,
            "comments": "", "tags": [],
        })
    return {
        "workspace": workspace,
        "total_chunks": total_chunks,
        "chunk_size": chunk_size,
        "total_size": total_size,
        "chunks_received": chunks_received,
        "object_id": object_id,
        "s3_upload_id": s3_upload_id,
        "document_metadata": document_metadata,
        "document_id": document_id,
    }


def _mock_stream_chunks(lib, total_size, chunks):
    first = chunks[0] if chunks else b""
    lib.blob_store.get_first_range = AsyncMock(return_value=(total_size, first))
    lib.blob_store.get_range = AsyncMock(side_effect=chunks[1:])


# ---------------------------------------------------------------------------
# begin_upload
# ---------------------------------------------------------------------------

class TestBeginUpload:

    @pytest.mark.asyncio
    async def test_creates_session(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = False
        lib.blob_store.create_multipart_upload.return_value = "s3-upload-id"

        req = _make_begin_request(total_size=10_000_000)
        resp = await lib.begin_upload(req, "alice")

        assert resp.error is None
        assert resp.upload_id is not None
        assert resp.total_chunks == math.ceil(10_000_000 / DEFAULT_CHUNK_SIZE)
        assert resp.chunk_size == DEFAULT_CHUNK_SIZE

    @pytest.mark.asyncio
    async def test_custom_chunk_size(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = False
        lib.blob_store.create_multipart_upload.return_value = "s3-id"

        req = _make_begin_request(total_size=10_000, chunk_size=3000)
        resp = await lib.begin_upload(req, "alice")

        assert resp.chunk_size == 3000
        assert resp.total_chunks == math.ceil(10_000 / 3000)

    @pytest.mark.asyncio
    async def test_rejects_empty_kind(self):
        lib = _make_librarian()
        req = _make_begin_request(kind="")

        with pytest.raises(RequestError, match="MIME type.*required"):
            await lib.begin_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_duplicate_document(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = True

        req = _make_begin_request()
        with pytest.raises(RequestError, match="already exists"):
            await lib.begin_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_zero_size(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = False

        req = _make_begin_request(total_size=0)
        with pytest.raises(RequestError, match="positive"):
            await lib.begin_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_chunk_below_minimum(self):
        lib = _make_librarian(min_chunk_size=1024)
        lib.table_store.document_exists.return_value = False

        req = _make_begin_request(total_size=10_000, chunk_size=512)
        with pytest.raises(RequestError, match="below minimum"):
            await lib.begin_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_calls_s3_create_multipart(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = False
        lib.blob_store.create_multipart_upload.return_value = "s3-id"

        req = _make_begin_request(kind="application/pdf")
        await lib.begin_upload(req, "alice")

        lib.blob_store.create_multipart_upload.assert_called_once()
        # create_multipart_upload(object_id, kind) — positional args
        args = lib.blob_store.create_multipart_upload.call_args[0]
        assert args[1] == "application/pdf"

    @pytest.mark.asyncio
    async def test_stores_session_in_cassandra(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = False
        lib.blob_store.create_multipart_upload.return_value = "s3-id"

        req = _make_begin_request(total_size=5_000_000)
        resp = await lib.begin_upload(req, "alice")

        lib.table_store.create_upload_session.assert_called_once()
        kwargs = lib.table_store.create_upload_session.call_args[1]
        assert kwargs["upload_id"] == resp.upload_id
        assert kwargs["total_size"] == 5_000_000
        assert kwargs["total_chunks"] == resp.total_chunks

    @pytest.mark.asyncio
    async def test_accepts_text_plain(self):
        lib = _make_librarian()
        lib.table_store.document_exists.return_value = False
        lib.blob_store.create_multipart_upload.return_value = "s3-id"

        req = _make_begin_request(kind="text/plain", total_size=1000)
        resp = await lib.begin_upload(req, "alice")
        assert resp.error is None


# ---------------------------------------------------------------------------
# upload_chunk
# ---------------------------------------------------------------------------

class TestUploadChunk:

    @pytest.mark.asyncio
    async def test_successful_chunk_upload(self):
        lib = _make_librarian()
        session = _make_session(total_chunks=5, chunks_received={})
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "etag-1"

        req = _make_upload_chunk_request(chunk_index=0, content=b"chunk data")
        resp = await lib.upload_chunk(req, "alice")

        assert resp.error is None
        assert resp.chunk_index == 0
        assert resp.total_chunks == 5
        assert resp.chunks_received == 1

    @pytest.mark.asyncio
    async def test_s3_part_number_is_1_indexed(self):
        lib = _make_librarian()
        session = _make_session()
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "etag"

        req = _make_upload_chunk_request(chunk_index=0)
        await lib.upload_chunk(req, "alice")

        kwargs = lib.blob_store.upload_part.call_args[1]
        assert kwargs["part_number"] == 1  # 0-indexed chunk → 1-indexed part

    @pytest.mark.asyncio
    async def test_chunk_index_3_becomes_part_4(self):
        lib = _make_librarian()
        session = _make_session()
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "etag"

        req = _make_upload_chunk_request(chunk_index=3)
        await lib.upload_chunk(req, "alice")

        kwargs = lib.blob_store.upload_part.call_args[1]
        assert kwargs["part_number"] == 4

    @pytest.mark.asyncio
    async def test_rejects_expired_session(self):
        lib = _make_librarian()
        lib.table_store.get_upload_session.return_value = None

        req = _make_upload_chunk_request()
        with pytest.raises(RequestError, match="not found"):
            await lib.upload_chunk(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_wrong_user(self):
        lib = _make_librarian()
        session = _make_session(workspace="alice")
        lib.table_store.get_upload_session.return_value = session

        req = _make_upload_chunk_request()
        with pytest.raises(RequestError, match="Not authorized"):
            await lib.upload_chunk(req, "bob")

    @pytest.mark.asyncio
    async def test_rejects_negative_chunk_index(self):
        lib = _make_librarian()
        session = _make_session(total_chunks=5)
        lib.table_store.get_upload_session.return_value = session

        req = _make_upload_chunk_request(chunk_index=-1)
        with pytest.raises(RequestError, match="Invalid chunk index"):
            await lib.upload_chunk(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_out_of_range_chunk_index(self):
        lib = _make_librarian()
        session = _make_session(total_chunks=5)
        lib.table_store.get_upload_session.return_value = session

        req = _make_upload_chunk_request(chunk_index=5)
        with pytest.raises(RequestError, match="Invalid chunk index"):
            await lib.upload_chunk(req, "alice")

    @pytest.mark.asyncio
    async def test_progress_tracking(self):
        lib = _make_librarian()
        session = _make_session(
            total_chunks=4, chunk_size=1000, total_size=3500,
            chunks_received={0: "e1", 1: "e2"},
        )
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "e3"

        req = _make_upload_chunk_request(chunk_index=2)
        resp = await lib.upload_chunk(req, "alice")

        assert resp.chunks_received == 3
        assert resp.bytes_received == 3000
        assert resp.total_chunks == 4
        assert resp.total_bytes == 3500

    @pytest.mark.asyncio
    async def test_retry_short_last_chunk_before_middle_chunk(self):
        lib = _make_librarian()
        session = _make_session(
            total_chunks=3, chunk_size=1000, total_size=2500,
            chunks_received={0: "e1", 2: "e3"},
        )
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "replacement"
        req = _make_upload_chunk_request(chunk_index=2, content=b"x" * 500)

        status = await lib.get_upload_status(req, "alice")
        retry = await lib.upload_chunk(req, "alice")

        assert status.missing_chunks == [1]
        assert status.chunks_received == retry.chunks_received == 2
        assert status.bytes_received == retry.bytes_received == 1500

    @pytest.mark.asyncio
    async def test_bytes_capped_at_total_size(self):
        """bytes_received should not exceed total_size for the final chunk."""
        lib = _make_librarian()
        session = _make_session(
            total_chunks=2, chunk_size=3000, total_size=5000,
            chunks_received={0: "e1"},
        )
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "e2"

        req = _make_upload_chunk_request(chunk_index=1)
        resp = await lib.upload_chunk(req, "alice")

        assert resp.chunks_received == 2
        assert resp.bytes_received == 5000

    @pytest.mark.asyncio
    async def test_base64_decodes_content(self):
        lib = _make_librarian()
        session = _make_session()
        lib.table_store.get_upload_session.return_value = session
        lib.blob_store.upload_part.return_value = "etag"

        raw = b"hello world binary data"
        req = _make_upload_chunk_request(content=raw)
        await lib.upload_chunk(req, "alice")

        kwargs = lib.blob_store.upload_part.call_args[1]
        assert kwargs["data"] == raw


# ---------------------------------------------------------------------------
# complete_upload
# ---------------------------------------------------------------------------

class TestCompleteUpload:

    @pytest.mark.asyncio
    async def test_successful_completion(self):
        lib = _make_librarian()
        session = _make_session(
            total_chunks=3,
            chunks_received={0: "e1", 1: "e2", 2: "e3"},
        )
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        resp = await lib.complete_upload(req, "alice")

        assert resp.error is None
        assert resp.document_id == "doc-1"
        lib.blob_store.complete_multipart_upload.assert_called_once()
        lib.table_store.add_document.assert_called_once()
        lib.table_store.delete_upload_session.assert_called_once_with("up-1")

    @pytest.mark.asyncio
    async def test_parts_sorted_by_index(self):
        lib = _make_librarian()
        # Chunks received out of order
        session = _make_session(
            total_chunks=3,
            chunks_received={2: "e3", 0: "e1", 1: "e2"},
        )
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        await lib.complete_upload(req, "alice")

        parts = lib.blob_store.complete_multipart_upload.call_args[1]["parts"]
        part_numbers = [p[0] for p in parts]
        assert part_numbers == [1, 2, 3]  # Sorted, 1-indexed

    @pytest.mark.asyncio
    async def test_rejects_missing_chunks(self):
        lib = _make_librarian()
        session = _make_session(
            total_chunks=3,
            chunks_received={0: "e1", 2: "e3"},  # chunk 1 missing
        )
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        with pytest.raises(RequestError, match="Missing chunks"):
            await lib.complete_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_expired_session(self):
        lib = _make_librarian()
        lib.table_store.get_upload_session.return_value = None

        req = MagicMock()
        req.upload_id = "up-gone"

        with pytest.raises(RequestError, match="not found"):
            await lib.complete_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_wrong_user(self):
        lib = _make_librarian()
        session = _make_session(workspace="alice")
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        with pytest.raises(RequestError, match="Not authorized"):
            await lib.complete_upload(req, "bob")


# ---------------------------------------------------------------------------
# abort_upload
# ---------------------------------------------------------------------------

class TestAbortUpload:

    @pytest.mark.asyncio
    async def test_aborts_and_cleans_up(self):
        lib = _make_librarian()
        session = _make_session()
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        resp = await lib.abort_upload(req, "alice")

        assert resp.error is None
        lib.blob_store.abort_multipart_upload.assert_called_once_with(
            object_id="obj-1", upload_id="s3-up-1"
        )
        lib.table_store.delete_upload_session.assert_called_once_with("up-1")

    @pytest.mark.asyncio
    async def test_rejects_expired_session(self):
        lib = _make_librarian()
        lib.table_store.get_upload_session.return_value = None

        req = MagicMock()
        req.upload_id = "up-gone"

        with pytest.raises(RequestError, match="not found"):
            await lib.abort_upload(req, "alice")

    @pytest.mark.asyncio
    async def test_rejects_wrong_user(self):
        lib = _make_librarian()
        session = _make_session(workspace="alice")
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        with pytest.raises(RequestError, match="Not authorized"):
            await lib.abort_upload(req, "bob")


# ---------------------------------------------------------------------------
# get_upload_status
# ---------------------------------------------------------------------------

class TestGetUploadStatus:

    @pytest.mark.asyncio
    async def test_in_progress_status(self):
        lib = _make_librarian()
        session = _make_session(
            total_chunks=5, chunk_size=2000, total_size=10_000,
            chunks_received={0: "e1", 2: "e3", 4: "e5"},
        )
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        resp = await lib.get_upload_status(req, "alice")

        assert resp.upload_state == "in-progress"
        assert resp.chunks_received == 3
        assert resp.total_chunks == 5
        assert sorted(resp.received_chunks) == [0, 2, 4]
        assert sorted(resp.missing_chunks) == [1, 3]
        assert resp.total_bytes == 10_000

    @pytest.mark.asyncio
    async def test_expired_session(self):
        lib = _make_librarian()
        lib.table_store.get_upload_session.return_value = None

        req = MagicMock()
        req.upload_id = "up-expired"

        resp = await lib.get_upload_status(req, "alice")

        assert resp.upload_state == "expired"

    @pytest.mark.asyncio
    async def test_all_chunks_received(self):
        lib = _make_librarian()
        session = _make_session(
            total_chunks=3, chunk_size=1000, total_size=2500,
            chunks_received={0: "e1", 1: "e2", 2: "e3"},
        )
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        resp = await lib.get_upload_status(req, "alice")

        assert resp.missing_chunks == []
        assert resp.chunks_received == 3
        assert resp.bytes_received == 2500

    @pytest.mark.asyncio
    async def test_rejects_wrong_user(self):
        lib = _make_librarian()
        session = _make_session(workspace="alice")
        lib.table_store.get_upload_session.return_value = session

        req = MagicMock()
        req.upload_id = "up-1"

        with pytest.raises(RequestError, match="Not authorized"):
            await lib.get_upload_status(req, "bob")


# ---------------------------------------------------------------------------
# stream_document
# ---------------------------------------------------------------------------

class TestStreamDocument:

    @pytest.fixture
    def streaming_store(self):
        with patch("trustgraph.librarian.blob_store.Minio"):
            store = BlobStore("localhost:9000", "access", "secret", "test-bucket")
        lib = _make_librarian()
        lib.blob_store = store
        lib.table_store.get_document_object_id.return_value = "obj-1"
        return lib

    @pytest.mark.asyncio
    async def test_real_blob_store_streams_valid_first_range_without_stat(self, streaming_store):
        lib = streaming_store
        mock_minio = lib.blob_store.client
        payload = b"0123456789"
        chunk_size = 4
        range_calls = []
        responses = []

        def fake_get_object(**kwargs):
            offset = kwargs["offset"]
            length = kwargs["length"]
            end = min(offset + length, len(payload))
            body = payload[offset:end]
            response = MagicMock(
                status=206,
                headers={
                    "Content-Range": f"bytes {offset}-{end - 1}/{len(payload)}"
                },
            )
            response.read.side_effect = io.BytesIO(body).read
            range_calls.append((offset, length))
            responses.append(response)
            return response

        mock_minio.get_object.side_effect = fake_get_object
        mock_minio.stat_object.return_value.size = len(payload)

        req = MagicMock(document_id="doc-1", chunk_size=chunk_size)
        chunks = [r async for r in lib.stream_document(req, "alice")]

        assert all(chunk.error is None for chunk in chunks)
        assert [base64.b64decode(chunk.content) for chunk in chunks] == [
            b"0123", b"4567", b"89"
        ]
        assert [
            (
                chunk.chunk_index, chunk.chunks_received, chunk.total_chunks,
                chunk.bytes_received, chunk.total_bytes, chunk.is_final,
            )
            for chunk in chunks
        ] == [
            (0, 1, 3, 4, 10, False),
            (1, 2, 3, 8, 10, False),
            (2, 3, 3, 10, 10, True),
        ]
        assert range_calls == [(0, 4), (4, 4), (8, 2)]
        mock_minio.stat_object.assert_not_called()
        for response in responses:
            response.close.assert_called_once()
            response.release_conn.assert_called_once()

    @pytest.mark.asyncio
    async def test_real_blob_store_empty_stream_uses_invalid_range_stat_fallback(self, streaming_store):
        lib = streaming_store
        store = lib.blob_store
        mock_minio = store.client
        store.base_delay = 0
        mock_minio.get_object.side_effect = S3Error(
            MagicMock(), "InvalidRange", "range not satisfiable",
            "resource", "request", "host",
        )
        mock_minio.stat_object.return_value.size = 0
        req = MagicMock(document_id="doc-empty", chunk_size=2000)
        chunks = [r async for r in lib.stream_document(req, "alice")]

        assert len(chunks) == 1
        assert chunks[0].error is None
        assert chunks[0].content == b""
        assert chunks[0].chunk_index == 0
        assert chunks[0].chunks_received == 0
        assert chunks[0].total_chunks == 0
        assert chunks[0].bytes_received == 0
        assert chunks[0].total_bytes == 0
        assert chunks[0].is_final is True
        assert mock_minio.get_object.call_count == 1
        mock_minio.stat_object.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [416, 503])
    async def test_bodyless_range_error(self, streaming_store, status):
        lib = streaming_store
        store = lib.blob_store
        store.client = Minio("localhost:9000", region="us-east-1", secure=False)
        store.max_retries = 2
        store.base_delay = 0
        calls = []

        def respond(method, url, **kwargs):
            calls.append((method, kwargs["headers"].get("Range")))
            headers = {"Content-Length": "0"}
            if method == "GET" and status == 416:
                headers["Content-Range"] = "bytes */0"
            return HTTPResponse(
                body=io.BytesIO(), status=status if method == "GET" else 200,
                headers=headers, preload_content=False,
            )

        req = MagicMock(document_id="doc-empty", chunk_size=0)
        with patch.object(store.client._http, "urlopen", side_effect=respond):
            stream = lib.stream_document(req, "alice")
            if status == 503:
                with pytest.raises(InvalidResponseError):
                    await anext(stream)
                assert calls == [("GET", "bytes=0-1048575")] * 2
                return
            frames = [frame async for frame in stream]

        assert calls == [("GET", "bytes=0-1048575"), ("HEAD", None)]
        assert [(f.content, f.total_bytes, f.is_final) for f in frames] == [
            (b"", 0, True)
        ]

    @pytest.mark.asyncio
    async def test_streams_chunks_with_progress(self):
        lib = _make_librarian()
        lib.table_store.get_document_object_id.return_value = "obj-1"
        _mock_stream_chunks(
            lib, 5000, [b"x" * 2000, b"x" * 2000, b"x" * 1000]
        )

        req = MagicMock()
        req.document_id = "doc-1"
        req.chunk_size = 2000

        chunks = []
        async for resp in lib.stream_document(req, "alice"):
            chunks.append(resp)

        assert len(chunks) == 3  # ceil(5000/2000)
        assert chunks[0].chunk_index == 0
        assert chunks[0].total_chunks == 3
        assert chunks[0].is_final is False
        assert chunks[-1].is_final is True
        assert chunks[-1].chunk_index == 2

    @pytest.mark.asyncio
    async def test_single_chunk_document(self):
        lib = _make_librarian()
        lib.table_store.get_document_object_id.return_value = "obj-1"
        _mock_stream_chunks(lib, 500, [b"x" * 500])

        req = MagicMock()
        req.document_id = "doc-1"
        req.chunk_size = 2000

        chunks = []
        async for resp in lib.stream_document(req, "alice"):
            chunks.append(resp)

        assert len(chunks) == 1
        assert chunks[0].is_final is True
        assert chunks[0].bytes_received == 500
        assert chunks[0].total_bytes == 500

    @pytest.mark.asyncio
    async def test_byte_ranges_correct(self):
        lib = _make_librarian()
        lib.table_store.get_document_object_id.return_value = "obj-1"
        _mock_stream_chunks(
            lib, 5000, [b"x" * 2000, b"x" * 2000, b"x" * 1000]
        )

        req = MagicMock()
        req.document_id = "doc-1"
        req.chunk_size = 2000

        chunks = []
        async for resp in lib.stream_document(req, "alice"):
            chunks.append(resp)

        lib.blob_store.get_first_range.assert_awaited_once_with("obj-1", 2000)
        calls = lib.blob_store.get_range.call_args_list
        assert calls[0][0] == ("obj-1", 2000, 2000)
        assert calls[1][0] == ("obj-1", 4000, 1000)  # Last chunk: 5000-4000

    @pytest.mark.asyncio
    async def test_default_chunk_size(self):
        lib = _make_librarian()
        lib.table_store.get_document_object_id.return_value = "obj-1"
        one_mb = b"x" * (1024 * 1024)
        _mock_stream_chunks(lib, 2 * 1024 * 1024, [one_mb, one_mb])

        req = MagicMock()
        req.document_id = "doc-1"
        req.chunk_size = 0  # Should use default 1MB

        chunks = []
        async for resp in lib.stream_document(req, "alice"):
            chunks.append(resp)

        assert len(chunks) == 2  # ceil(2MB / 1MB)

    @pytest.mark.asyncio
    async def test_content_is_base64_encoded(self):
        lib = _make_librarian()
        lib.table_store.get_document_object_id.return_value = "obj-1"
        raw = b"hello world"
        _mock_stream_chunks(lib, len(raw), [raw])

        req = MagicMock()
        req.document_id = "doc-1"
        req.chunk_size = 1000

        chunks = []
        async for resp in lib.stream_document(req, "alice"):
            chunks.append(resp)

        assert chunks[0].content == base64.b64encode(raw)

    @pytest.mark.asyncio
    async def test_rejects_chunk_below_minimum(self):
        lib = _make_librarian(min_chunk_size=1024)
        lib.table_store.get_document_object_id.return_value = "obj-1"

        req = MagicMock()
        req.document_id = "doc-1"
        req.chunk_size = 512

        with pytest.raises(RequestError, match="below minimum"):
            async for _ in lib.stream_document(req, "alice"):
                pass

    @pytest.mark.asyncio
    async def test_empty_document_yields_single_final_chunk(self):
        lib = _make_librarian()
        lib.table_store.get_document_object_id.return_value = "obj-1"
        _mock_stream_chunks(lib, 0, [])

        req = MagicMock()
        req.document_id = "doc-empty"
        req.chunk_size = 2000

        chunks = []
        async for resp in lib.stream_document(req, "alice"):
            chunks.append(resp)

        assert len(chunks) == 1
        assert chunks[0].error is None
        assert chunks[0].content == b""
        assert chunks[0].chunk_index == 0
        assert chunks[0].chunks_received == 0
        assert chunks[0].total_chunks == 0
        assert chunks[0].bytes_received == 0
        assert chunks[0].total_bytes == 0
        assert chunks[0].is_final is True
        lib.blob_store.get_first_range.assert_awaited_once_with("obj-1", 2000)
        lib.blob_store.get_range.assert_not_awaited()


# ---------------------------------------------------------------------------
# list_uploads
# ---------------------------------------------------------------------------

class TestListUploads:

    @pytest.mark.asyncio
    async def test_returns_sessions(self):
        lib = _make_librarian()
        lib.table_store.list_upload_sessions.return_value = [
            {
                "upload_id": "up-1",
                "document_id": "doc-1",
                "document_metadata": '{"id":"doc-1"}',
                "total_size": 10000,
                "chunk_size": 2000,
                "total_chunks": 5,
                "chunks_received": {0: "e1", 1: "e2"},
                "created_at": "2024-01-01",
            },
        ]

        req = MagicMock()

        resp = await lib.list_uploads(req, "alice")

        assert resp.error is None
        assert len(resp.upload_sessions) == 1
        assert resp.upload_sessions[0].upload_id == "up-1"
        assert resp.upload_sessions[0].total_chunks == 5

    @pytest.mark.asyncio
    async def test_empty_uploads(self):
        lib = _make_librarian()
        lib.table_store.list_upload_sessions.return_value = []

        req = MagicMock()

        resp = await lib.list_uploads(req, "alice")

        assert resp.upload_sessions == []
