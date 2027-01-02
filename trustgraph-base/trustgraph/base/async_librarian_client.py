"""
Async librarian client using the async pub/sub backend directly.

Replaces LibrarianClient's Consumer+Producer (which create OS threads)
with async backend producers/consumers and a dedicated receiver
coroutine. Supports both single-response and streaming operations.
"""

import asyncio
import base64
import logging
import uuid

from ..schema import (
    DocumentMetadata, LibrarianRequest, LibrarianResponse,
    LIBRARIAN_BATCH_MAX_DOCUMENT_BYTES, validate_batch_document_ids,
)

logger = logging.getLogger(__name__)

default_librarian_timeout = 120


class LibrarianClientStopped(RuntimeError):
    """A flow was stopped while a caller was using its Librarian client."""


class AsyncLibrarianClient:

    def __init__(self, default_timeout=default_librarian_timeout):
        self.default_timeout = default_timeout
        self._producer = None
        self._consumer = None
        self._receiver_task = None
        self._pending = {}
        self._streams = {}
        self.running = False
        self._stopped = False

    @classmethod
    async def create(
        cls, backend, request_topic, response_topic,
        subscription=None, default_timeout=default_librarian_timeout,
    ):
        client = cls(default_timeout=default_timeout)

        client._producer = await backend.create_producer(
            topic=request_topic,
            schema=LibrarianRequest,
        )

        if subscription is None:
            subscription = f"librarian-{uuid.uuid4().hex[:12]}"

        client._consumer = await backend.create_consumer(
            topic=response_topic,
            subscription=subscription,
            schema=LibrarianResponse,
            initial_position='latest',
        )

        client.running = True
        client._receiver_task = asyncio.create_task(
            client._response_loop(),
            name=f"librarian-receiver-{response_topic}",
        )

        logger.info(
            f"AsyncLibrarianClient created: "
            f"req={request_topic}, resp={response_topic}"
        )
        return client

    async def start(self):
        pass

    def _timeout(self, timeout):
        return self.default_timeout if timeout is None else timeout

    async def _response_loop(self):
        try:
            while self.running:
                msg = await self._consumer.receive()
                response = msg.value()
                request_id = msg.properties().get("id")

                if request_id:
                    if request_id in self._pending:
                        future = self._pending.pop(request_id)
                        if not future.done():
                            future.set_result(response)
                    elif request_id in self._streams:
                        await self._streams[request_id].put(response)

                await self._consumer.acknowledge(msg)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(
                f"Librarian response loop error: {e}", exc_info=True,
            )

    async def request(self, request, timeout=None):
        if self._stopped:
            raise LibrarianClientStopped("Librarian client stopped")
        timeout = self._timeout(timeout)
        request_id = str(uuid.uuid4())

        future = asyncio.get_event_loop().create_future()
        self._pending[request_id] = future

        try:
            await self._producer.send(
                request, properties={"id": request_id},
            )
            response = await asyncio.wait_for(future, timeout=timeout)

            if response is None:
                raise LibrarianClientStopped("Librarian client stopped")
            if response.error:
                raise RuntimeError(
                    f"Librarian error: {response.error.type}: "
                    f"{response.error.message}"
                )

            return response

        except asyncio.TimeoutError:
            raise RuntimeError("Timeout waiting for librarian response")
        finally:
            self._pending.pop(request_id, None)

    async def stream(self, request, timeout=None):
        if self._stopped:
            raise LibrarianClientStopped("Librarian client stopped")
        timeout = self._timeout(timeout)
        request_id = str(uuid.uuid4())

        q = asyncio.Queue()
        self._streams[request_id] = q

        try:
            await self._producer.send(
                request, properties={"id": request_id},
            )

            chunks = []
            while True:
                response = await asyncio.wait_for(
                    q.get(), timeout=timeout,
                )

                if response is None:
                    raise LibrarianClientStopped("Librarian client stopped")
                if response.error:
                    raise RuntimeError(
                        f"Librarian error: {response.error.type}: "
                        f"{response.error.message}"
                    )

                chunks.append(response)

                if response.is_final:
                    break

            return chunks

        except asyncio.TimeoutError:
            self._streams.pop(request_id, None)
            raise RuntimeError("Timeout waiting for librarian stream")
        finally:
            self._streams.pop(request_id, None)

    async def stop(self):
        self._stopped = True
        self.running = False

        if self._receiver_task:
            self._receiver_task.cancel()
            try:
                await self._receiver_task
            except asyncio.CancelledError:
                pass

        # Cancelling a reply future would also retire the shared pool worker
        # handling this flow. Wake it with the same sentinel as a stream.
        for future in self._pending.values():
            if not future.done():
                future.set_result(None)
        self._pending.clear()

        for q in self._streams.values():
            await q.put(None)
        self._streams.clear()

        if self._producer:
            try:
                await self._producer.close()
            except Exception as e:
                logger.warning(f"Error closing librarian producer: {e}")

        if self._consumer:
            try:
                await self._consumer.close()
            except Exception as e:
                logger.warning(f"Error closing librarian consumer: {e}")

        logger.info("AsyncLibrarianClient closed")

    async def fetch_document_content(self, document_id, timeout=None):
        req = LibrarianRequest(
            operation="stream-document",
            document_id=document_id,
        )
        chunks = await self.stream(req, timeout=timeout)

        raw = b""
        for chunk in chunks:
            if chunk.content:
                if isinstance(chunk.content, bytes):
                    raw += base64.b64decode(chunk.content)
                else:
                    raw += base64.b64decode(
                        chunk.content.encode("utf-8")
                    )

        return base64.b64encode(raw)

    async def fetch_document_text(self, document_id, timeout=None):
        content = await self.fetch_document_content(
            document_id, timeout=timeout,
        )
        return base64.b64decode(content).decode("utf-8")

    async def iter_document_chunks(self, document_id, timeout=None):
        if self._stopped:
            raise LibrarianClientStopped("Librarian client stopped")
        timeout = self._timeout(timeout)
        request_id = str(uuid.uuid4())

        q = asyncio.Queue()
        self._streams[request_id] = q

        try:
            await self._producer.send(
                LibrarianRequest(
                    operation="stream-document",
                    document_id=document_id,
                ),
                properties={"id": request_id},
            )

            while True:
                response = await asyncio.wait_for(
                    q.get(), timeout=timeout,
                )

                if response is None:
                    raise LibrarianClientStopped(
                        "Librarian client stopped"
                    )
                if response.error:
                    raise RuntimeError(
                        f"Librarian error: {response.error.type}: "
                        f"{response.error.message}"
                    )

                if response.content:
                    if isinstance(response.content, bytes):
                        yield base64.b64decode(response.content)
                    else:
                        yield base64.b64decode(
                            response.content.encode("utf-8")
                        )

                if response.is_final:
                    break

        except asyncio.TimeoutError:
            raise RuntimeError(
                "Timeout waiting for librarian document stream"
            )
        finally:
            self._streams.pop(request_id, None)

    async def fetch_document_texts(self, document_ids, timeout=None):
        """Return complete small texts by ID. Stream any missing IDs separately."""
        ids = validate_batch_document_ids(document_ids)
        if not ids:
            return {}

        request = LibrarianRequest(
            operation="get-document-batch",
            document_ids=ids,
        )
        try:
            response = await self.request(request, timeout=timeout)
        except RuntimeError as e:
            if str(e).endswith("Invalid operation: get-document-batch"):
                return {}
            raise

        contents = getattr(response, "document_contents", None)
        if not isinstance(contents, dict):
            raise ValueError("document_contents must be a mapping")

        texts = {}
        for document_id in ids:
            encoded = contents.get(document_id)
            if not isinstance(encoded, str):
                continue
            try:
                raw = base64.b64decode(encoded, validate=True)
                if len(raw) > LIBRARIAN_BATCH_MAX_DOCUMENT_BYTES:
                    logger.warning(
                        f"Discarding oversized batch document content: {document_id}"
                    )
                    continue
                texts[document_id] = raw.decode("utf-8")
            except ValueError:
                logger.warning(
                    f"Discarding undecodable batch document content: {document_id}"
                )
        return texts

    async def fetch_document_metadata(self, document_id, timeout=None):
        req = LibrarianRequest(
            operation="get-document-metadata",
            document_id=document_id,
        )
        response = await self.request(req, timeout=timeout)
        return response.document_metadata

    async def save_child_document(self, doc_id, parent_id, content,
                                  document_type="chunk", title=None,
                                  kind="text/plain", timeout=None):
        if isinstance(content, str):
            content = content.encode("utf-8")

        doc_metadata = DocumentMetadata(
            id=doc_id,
            kind=kind,
            title=title or doc_id,
            parent_id=parent_id,
            document_type=document_type,
        )

        req = LibrarianRequest(
            operation="add-child-document",
            document_metadata=doc_metadata,
            content=base64.b64encode(content).decode("utf-8"),
        )

        await self.request(req, timeout=timeout)
        return doc_id

    async def save_document(self, doc_id, content, title=None,
                            document_type="answer", kind="text/plain",
                            timeout=None):
        if isinstance(content, str):
            content = content.encode("utf-8")

        doc_metadata = DocumentMetadata(
            id=doc_id,
            kind=kind,
            title=title or doc_id,
            document_type=document_type,
        )

        req = LibrarianRequest(
            operation="add-document",
            document_id=doc_id,
            document_metadata=doc_metadata,
            content=base64.b64encode(content).decode("utf-8"),
        )

        await self.request(req, timeout=timeout)
        return doc_id
