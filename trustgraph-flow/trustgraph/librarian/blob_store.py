from .. schema import LibrarianRequest, LibrarianResponse, Error
from .. knowledge import hash
from .. exceptions import RequestError

from minio import Minio
from minio.datatypes import Part
from minio.error import InvalidResponseError, S3Error
import io
import logging
import re
from typing import Iterator, List, Tuple
from uuid import UUID
import asyncio

# Module logger
logger = logging.getLogger(__name__)

class BlobStore:

    def __init__(
            self,
            endpoint, access_key, secret_key, bucket_name,
            use_ssl=False, region=None,
    ):


        self.client = Minio(
            endpoint = endpoint,
            access_key = access_key,
            secret_key = secret_key,
            secure = use_ssl,
            region = region,
        )

        self.bucket_name = bucket_name

        protocol = "https" if use_ssl else "http"
        logger.info(f"Connected to S3-compatible storage at {protocol}://{endpoint}")

        # Retry and Exponential delay configuration
        self.max_retries = 8
        self.base_delay = 0.25

        self.ensure_bucket()

    @staticmethod
    def _release_response(response):
        try:
            response.close()
        finally:
            response.release_conn()

    async def _with_retry(self, operation, *args, on_cancel=None, **kwargs):
        """Execute a minio operation with exponential backoff retry."""
        last_exception = None
        for attempt in range(self.max_retries):
            try:
                # Run the synchronous minio call in the default executor to avoid blocking
                pending = asyncio.get_event_loop().run_in_executor(
                    None, lambda: operation(*args, **kwargs)
                )
                if on_cancel is None:
                    return await pending
                try:
                    return await asyncio.shield(pending)
                except asyncio.CancelledError:
                    # An executor GET cannot be interrupted. Keep its read
                    # slot until the opened response has been released.
                    try:
                        response = await pending
                        if response is not None:
                            on_cancel(response)
                    except Exception:
                        logger.debug("Cancelled S3 read failed", exc_info=True)
                    raise
            except (S3Error, Exception) as e:
                last_exception = e
                if attempt < self.max_retries - 1:
                    delay = self.base_delay * (2 ** attempt)
                    logger.warning(
                        f"S3 operation failed: {e}. "
                        f"Retrying in {delay}s... (Attempt {attempt + 1}/{self.max_retries})"
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(f"S3 operation failed after {self.max_retries} attempts: {e}")

        if last_exception:
            raise last_exception

    def ensure_bucket(self):

        # Make the bucket if it doesn't exist.
        found = self.client.bucket_exists(bucket_name=self.bucket_name)
        if not found:
            self.client.make_bucket(bucket_name=self.bucket_name)
            logger.info(f"Created bucket {self.bucket_name}")
        else:
            logger.debug(f"Bucket {self.bucket_name} already exists")

    async def add(self, object_id, blob, kind):

        await self._with_retry(
            lambda: self.client.put_object(
                bucket_name = self.bucket_name,
                object_name = "doc/" + str(object_id),
                length = len(blob),
                data = io.BytesIO(blob),
                content_type = kind,
            )
        )

        logger.debug("Add blob complete")

    async def remove(self, object_id):

        await self._with_retry(
            self.client.remove_object,
            bucket_name = self.bucket_name,
            object_name = "doc/" + str(object_id),
        )

        logger.debug("Remove blob complete")


    async def get(self, object_id):

        resp = await self._with_retry(
            self.client.get_object,
            bucket_name = self.bucket_name,
            object_name = "doc/" + str(object_id),
        )

        return resp.read()

    @staticmethod
    def _first_range_size(resp, length: int) -> int | None:
        if resp.status != 206:
            return None
        header = resp.headers.get("Content-Range", "")
        match = re.fullmatch(r"bytes 0-([0-9]{1,20})/([0-9]{1,20})", header.strip())
        if not match:
            return None
        end, size = map(int, match.groups())
        if end + 1 != min(length, size):
            return None
        return size

    @staticmethod
    def _read_exact(resp, length: int) -> bytes:
        data = resp.read(length)
        if len(data) == length:
            return data
        parts = [data]
        remaining = length - len(data)
        while data and remaining > 0:
            data = resp.read(remaining)
            parts.append(data)
            remaining -= len(data)
        if remaining:
            raise EOFError("Unexpected range response length")
        return b"".join(parts)

    async def get_first_range(self, object_id, length: int) -> tuple[int, bytes]:
        """Return the object size and first frame from a single ranged GET."""
        if length <= 0:
            raise ValueError("length must be positive")

        def open_first_range():
            try:
                return self.client.get_object(
                    bucket_name=self.bucket_name,
                    object_name="doc/" + str(object_id),
                    offset=0,
                    length=length,
                )
            except S3Error as exc:
                # An empty object can reject every range. Check its size without
                # retrying the same unsatisfiable request.
                if exc.code == "InvalidRange" or getattr(exc.response, "status", None) == 416:
                    return None
                raise
            except InvalidResponseError as exc:
                # MinIO exposes a non-XML response's status only as _code.
                if getattr(exc, "_code", None) == 416:
                    return None
                raise

        resp = await self._with_retry(
            open_first_range, on_cancel=self._release_response,
        )
        if resp is not None:
            try:
                size = self._first_range_size(resp, length)
                if size is not None:
                    return size, self._read_exact(resp, min(length, size))
            except EOFError:
                pass
            finally:
                self._release_response(resp)

        # Fall back to an exact range when the server ignored Range or did
        # not provide a usable Content-Range.
        size = await self.get_size(object_id)
        if not size:
            return 0, b""
        return size, await self.get_range(object_id, 0, min(length, size))

    async def get_range(self, object_id, offset: int, length: int) -> bytes:
        """Fetch a specific byte range from an object."""
        resp = await self._with_retry(
            self.client.get_object,
            on_cancel=self._release_response,
            bucket_name=self.bucket_name,
            object_name="doc/" + str(object_id),
            offset=offset,
            length=length,
        )
        try:
            if offset and resp.status != 206:
                raise ValueError("Object store ignored a nonzero byte range")
            return self._read_exact(resp, length)
        finally:
            self._release_response(resp)

    async def get_size(self, object_id) -> int:
        """Get the size of an object without downloading it."""
        stat = await self._with_retry(
            self.client.stat_object,
            bucket_name=self.bucket_name,
            object_name="doc/" + str(object_id),
        )
        return stat.size

    def get_stream(self, object_id, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
        """
        Stream document content in chunks.

        Yields chunks of the document, allowing processing without loading
        the entire document into memory.

        Args:
            object_id: The UUID of the document object
            chunk_size: Size of each chunk in bytes (default 1MB)

        Yields:
            Chunks of document content as bytes
        """
        resp = self.client.get_object(
            bucket_name=self.bucket_name,
            object_name="doc/" + str(object_id),
        )

        try:
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            resp.close()
            resp.release_conn()

        logger.debug("Stream complete")

    async def create_multipart_upload(self, object_id: UUID, kind: str) -> str:
        """
        Initialize a multipart upload.

        Args:
            object_id: The UUID for the new object
            kind: MIME type of the document

        Returns:
            The S3 upload_id for this multipart upload session
        """
        object_name = "doc/" + str(object_id)

        # Use minio's internal method to create multipart upload
        upload_id = await self._with_retry(
            self.client._create_multipart_upload,
            bucket_name=self.bucket_name,
            object_name=object_name,
            headers={"Content-Type": kind},
        )

        logger.info(f"Created multipart upload {upload_id} for {object_id}")
        return upload_id

    async def upload_part(
        self,
        object_id: UUID,
        upload_id: str,
        part_number: int,
        data: bytes
    ) -> str:
        """
        Upload a single part of a multipart upload.

        Args:
            object_id: The UUID of the object being uploaded
            upload_id: The S3 upload_id from create_multipart_upload
            part_number: Part number (1-indexed, as per S3 spec)
            data: The chunk data to upload

        Returns:
            The ETag for this part (needed for complete_multipart_upload)
        """
        object_name = "doc/" + str(object_id)

        etag = await self._with_retry(
            self.client._upload_part,
            bucket_name=self.bucket_name,
            object_name=object_name,
            data=data,
            headers={"Content-Length": str(len(data))},
            upload_id=upload_id,
            part_number=part_number,
        )

        logger.debug(f"Uploaded part {part_number} for {object_id}, etag={etag}")
        return etag

    async def complete_multipart_upload(
        self,
        object_id: UUID,
        upload_id: str,
        parts: List[Tuple[int, str]]
    ) -> None:
        """
        Complete a multipart upload, assembling all parts into the final object.

        S3 coalesces the parts server-side - no data transfer through this client.

        Args:
            object_id: The UUID of the object
            upload_id: The S3 upload_id from create_multipart_upload
            parts: List of (part_number, etag) tuples in order
        """
        object_name = "doc/" + str(object_id)

        # Convert to Part objects as expected by minio
        part_objects = [
            Part(part_number, etag)
            for part_number, etag in parts
        ]

        await self._with_retry(
            self.client._complete_multipart_upload,
            bucket_name=self.bucket_name,
            object_name=object_name,
            upload_id=upload_id,
            parts=part_objects,
        )

        logger.info(f"Completed multipart upload for {object_id}")

    async def abort_multipart_upload(self, object_id: UUID, upload_id: str) -> None:
        """
        Abort a multipart upload, cleaning up any uploaded parts.

        Args:
            object_id: The UUID of the object
            upload_id: The S3 upload_id from create_multipart_upload
        """
        object_name = "doc/" + str(object_id)

        await self._with_retry(
            self.client._abort_multipart_upload,
            bucket_name=self.bucket_name,
            object_name=object_name,
            upload_id=upload_id,
        )

        logger.info(f"Aborted multipart upload {upload_id} for {object_id}")

