import asyncio
import io
import pytest
from unittest.mock import MagicMock, patch, AsyncMock
from uuid import uuid4
from minio.error import S3Error
from trustgraph.librarian.blob_store import BlobStore

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_blob_store():
    """Create a BlobStore with mocked Minio client."""
    mock_minio = MagicMock()
    with patch('trustgraph.librarian.blob_store.Minio', return_value=mock_minio):
        # Prevent ensure_bucket from making network calls during init
        with patch('trustgraph.librarian.blob_store.BlobStore.ensure_bucket'):
            store = BlobStore(
                endpoint="localhost:9000",
                access_key="access",
                secret_key="secret",
                bucket_name="test-bucket"
            )
    return store, mock_minio


class _RangeResponse:

    def __init__(self, status, headers, body, read_limit=None):
        self.status = status
        self.headers = headers
        self._body = io.BytesIO(body)
        self.read_limit = read_limit
        self.read_amounts = []
        self.closed = False
        self.released = False

    def read(self, amount=-1):
        self.read_amounts.append(amount)
        if self.read_limit is not None and (amount < 0 or amount > self.read_limit):
            amount = self.read_limit
        return self._body.read(amount)

    def close(self):
        self.closed = True

    def release_conn(self):
        self.released = True


def _stat(size):
    stat = MagicMock()
    stat.size = size
    return stat


def _ranged_response(body=b"abcd", total_size=6, read_limit=None):
    return _RangeResponse(
        status=206,
        headers={"Content-Range": f"bytes 0-{len(body) - 1}/{total_size}"},
        body=body,
        read_limit=read_limit,
    )

# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_first_range_valid_206_avoids_stat_and_bounds_reads():
    store, mock_minio = _make_blob_store()
    object_id = uuid4()
    response = _ranged_response(read_limit=2)
    mock_minio.get_object.return_value = response

    total_size, first = await store.get_first_range(object_id, 4)

    assert (total_size, first) == (6, b"abcd")
    mock_minio.get_object.assert_called_once_with(
        bucket_name="test-bucket",
        object_name="doc/" + str(object_id),
        offset=0,
        length=4,
    )
    mock_minio.stat_object.assert_not_called()
    assert response.read_amounts == [4, 2]
    assert response.closed
    assert response.released


@pytest.mark.asyncio
async def test_get_first_range_accepts_total_smaller_than_requested_range():
    store, mock_minio = _make_blob_store()
    response = _ranged_response(body=b"abcdef")
    mock_minio.get_object.return_value = response

    total_size, first = await store.get_first_range(uuid4(), 1024)

    assert (total_size, first) == (6, b"abcdef")
    mock_minio.stat_object.assert_not_called()
    assert response.read_amounts == [6]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, header, body, reads",
    [
        (200, None, b"abcde", []),
        (200, "bytes 0-3/6", b"abcde", []),
        (206, None, b"abcd", []),
        (206, "bytes 1-3/6", b"bcd", []),
        (206, "bytes 0-4/6", b"abcde", []),
        (206, "bytes 0-3/3", b"abcd", []),
        (206, "not-a-range", b"abcd", []),
        (206, "bytes 0-3/6", b"ab", [4, 2]),
    ],
)
async def test_first_range_falls_back_on_unusable_response(status, header, body, reads):
    store, mock_minio = _make_blob_store()
    headers = {"Content-Range": header} if header else {}
    invalid = _RangeResponse(status, headers, body)
    ranged = _ranged_response()
    mock_minio.get_object.side_effect = [invalid, ranged]
    mock_minio.stat_object.return_value = _stat(6)

    total_size, first = await store.get_first_range(uuid4(), 4)

    assert (total_size, first) == (6, b"abcd")
    assert mock_minio.get_object.call_count == 2
    mock_minio.stat_object.assert_called_once()
    assert invalid.read_amounts == reads
    assert ranged.read_amounts == [4]
    assert ranged.read_amounts == [4]
    assert invalid.closed and invalid.released
    assert ranged.closed and ranged.released


@pytest.mark.asyncio
async def test_get_first_range_invalid_range_empty_uses_stat_once_without_retry():
    store, mock_minio = _make_blob_store()
    store.base_delay = 0
    mock_minio.get_object.side_effect = S3Error(
        MagicMock(), "InvalidRange", "range not satisfiable",
        "resource", "request", "host",
    )
    mock_minio.stat_object.return_value = _stat(0)

    total_size, first = await store.get_first_range(uuid4(), 4)

    assert (total_size, first) == (0, b"")
    assert mock_minio.get_object.call_count == 1
    mock_minio.stat_object.assert_called_once()


@pytest.mark.asyncio
async def test_get_first_range_retries_transient_get_errors():
    store, mock_minio = _make_blob_store()
    store.base_delay = 0
    response = _ranged_response()
    mock_minio.get_object.side_effect = [Exception("temporary"), response]

    total_size, first = await store.get_first_range(uuid4(), 4)

    assert (total_size, first) == (6, b"abcd")
    assert mock_minio.get_object.call_count == 2
    mock_minio.stat_object.assert_not_called()


@pytest.mark.asyncio
async def test_first_range_416_without_error_code_does_not_retry():
    store, client = _make_blob_store()
    store.base_delay = 0
    client.get_object.side_effect = S3Error(
        MagicMock(status=416), None, "Range not satisfiable", None, None, None,
    )
    client.stat_object.return_value = _stat(0)

    assert await store.get_first_range(uuid4(), 1024) == (0, b"")
    client.get_object.assert_called_once()


@pytest.mark.asyncio
async def test_ignored_nonzero_range_cannot_repeat_the_first_chunk():
    store, client = _make_blob_store()
    response = _RangeResponse(200, {}, b"abcdefgh")
    client.get_object.return_value = response

    with pytest.raises(ValueError, match="range"):
        await store.get_range(uuid4(), 4, 4)
    assert response.read_amounts == []
    assert response.closed and response.released


@pytest.mark.asyncio
async def test_add_success_no_retry():
    store, mock_minio = _make_blob_store()
    object_id = uuid4()
    
    await store.add(object_id, b"data", "text/plain")

    mock_minio.put_object.assert_called_once()

@pytest.mark.asyncio
async def test_retry_recovery_on_transient_failure():
    store, mock_minio = _make_blob_store()
    store.base_delay = 0  # Disable delay for fast tests
    
    # Fail twice, succeed third time
    mock_minio.put_object.side_effect = [
        Exception("Error 1"),
        Exception("Error 2"),
        MagicMock()
    ]

    await store.add(uuid4(), b"data", "text/plain")
    
    assert mock_minio.put_object.call_count == 3

@pytest.mark.asyncio
async def test_retry_exhaustion_after_8_attempts():
    store, mock_minio = _make_blob_store()
    store.base_delay = 0
    
    # Permanent failure
    mock_minio.put_object.side_effect = Exception("Permanent failure")

    with pytest.raises(Exception, match="Permanent failure"):
        await store.add(uuid4(), b"data", "text/plain")
    
    # Author requirement: exactly 8 attempts
    assert mock_minio.put_object.call_count == 8

@pytest.mark.asyncio
async def test_s3_error_triggers_retry():
    store, mock_minio = _make_blob_store()
    store.base_delay = 0
    
    # Mock S3Error
    s3_err = S3Error("code", "msg", "res", "req", "host", None)
    mock_minio.get_object.side_effect = [s3_err, MagicMock()]

    await store.get(uuid4())
    
    assert mock_minio.get_object.call_count == 2

@pytest.mark.asyncio
async def test_exponential_backoff_delays():
    store, mock_minio = _make_blob_store()
    # Use real base_delay to check math
    store.base_delay = 0.25
    
    # Correct method name is stat_object, not get_size
    mock_minio.stat_object = MagicMock(side_effect=Exception("Wait"))

    with patch('asyncio.sleep', new_callable=AsyncMock) as mock_sleep:
        with pytest.raises(Exception):
            await store.get_size(uuid4())
        
        # Should have 7 sleep calls for 8 attempts
        assert mock_sleep.call_count == 7
        
        # Check actual sleep durations: 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0
        sleep_args = [call[0][0] for call in mock_sleep.call_args_list]
        assert sleep_args == [0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0]

@pytest.mark.asyncio
async def test_runs_in_executor():
    """Verify that synchronous Minio calls are offloaded to an executor."""
    store, mock_minio = _make_blob_store()
    
    # Mock response object with .read() method
    mock_response = MagicMock()
    mock_response.read.return_value = b"result"

    with patch('asyncio.get_event_loop') as mock_loop:
        mock_loop_instance = MagicMock()
        mock_loop.return_value = mock_loop_instance
        mock_loop_instance.run_in_executor = AsyncMock(return_value=mock_response)

        await store.get(uuid4())
        
        mock_loop_instance.run_in_executor.assert_called_once()

@pytest.mark.asyncio
async def test_add_retry_provides_fresh_bytesio_stream():
    """Each put_object retry attempt must receive an unread BytesIO stream."""
    store, mock_minio = _make_blob_store()
    store.base_delay = 0
    payload = b"hello world"
    observed_payloads = []

    def fake_put_object(**kwargs):
        observed_payloads.append(kwargs["data"].read())
        if len(observed_payloads) == 1:
            raise Exception("Transient upload failure")
        return MagicMock()

    mock_minio.put_object.side_effect = fake_put_object

    await store.add(uuid4(), payload, "text/plain")

    assert mock_minio.put_object.call_count == 2
    assert observed_payloads == [payload, payload]
