"""
TrustGraph Synchronous Bulk Operations Client

This module provides synchronous bulk import/export operations via WebSocket
for efficient transfer of large datasets including triples, embeddings,
entity contexts, and objects.
"""

import json
import asyncio
import websockets
from typing import Optional, Iterator, Dict, Any, Coroutine

from trustgraph.knowledge import QuotedTriple

from . types import Triple, Uri, Literal
from . exceptions import ProtocolException


def _value_to_term(value) -> Dict[str, Any]:
    """Convert a Uri, Literal, QuotedTriple, or plain string to wire Term format."""
    if isinstance(value, Uri):
        return {"t": "i", "i": str(value)}
    if isinstance(value, Literal):
        result: Dict[str, Any] = {"t": "l", "v": str(value)}
        if value.datatype:
            result["dt"] = value.datatype
        if value.language:
            result["ln"] = value.language
        return result
    if isinstance(value, QuotedTriple):
        return {"t": "t", "tr": {
            "s": _value_to_term(value.s),
            "p": _value_to_term(value.p),
            "o": _value_to_term(value.o),
        }}
    if value.startswith("http://") or value.startswith("https://") or "://" in value:
        return {"t": "i", "i": value}
    return {"t": "l", "v": value}


def _term_to_value(term):
    """Convert a wire Term to a Uri, Literal, or QuotedTriple."""
    kind = term["t"]
    if kind == "i":
        return Uri(term["i"])
    if kind == "b":
        return Literal(term["d"])
    if kind == "l":
        return Literal(
            term.get("v", ""), datatype=term.get("dt"), language=term.get("ln")
        )
    if kind == "t":
        triple = term["tr"]
        return QuotedTriple(
            s=_term_to_value(triple["s"]),
            p=_term_to_value(triple["p"]),
            o=_term_to_value(triple["o"]),
        )
    raise ProtocolException(f"Unknown term type: {kind}")


class BulkClient:
    """
    Synchronous bulk operations client for import/export.

    Provides efficient bulk data transfer via WebSocket for large datasets.
    Wraps async WebSocket operations with synchronous generators for ease of use.

    Note: For true async support, use AsyncBulkClient instead.
    """

    def __init__(self, url: str, timeout: int, token: Optional[str], workspace: str = "default") -> None:
        """
        Initialize synchronous bulk client.

        Args:
            url: Base URL for TrustGraph API (HTTP/HTTPS will be converted to WS/WSS)
            timeout: WebSocket timeout in seconds
            token: Optional bearer token for authentication
            workspace: Workspace for data isolation
        """
        self.url: str = self._convert_to_ws_url(url)
        self.timeout: int = timeout
        self.token: Optional[str] = token
        self.workspace: str = workspace

    def _convert_to_ws_url(self, url: str) -> str:
        """Convert HTTP URL to WebSocket URL"""
        if url.startswith("http://"):
            return url.replace("http://", "ws://", 1)
        elif url.startswith("https://"):
            return url.replace("https://", "wss://", 1)
        elif url.startswith("ws://") or url.startswith("wss://"):
            return url
        else:
            return f"ws://{url}"

    def _build_ws_url(self, path: str) -> str:
        """Build a WebSocket URL with token and workspace query params."""
        ws_url = f"{self.url}{path}"
        params = []
        if self.token:
            params.append(f"token={self.token}")
        if self.workspace:
            params.append(f"workspace={self.workspace}")
        if params:
            ws_url = f"{ws_url}?{'&'.join(params)}"
        return ws_url

    def _connect_for_import(self, ws_url: str):
        """Open a WebSocket connection for a one-way import.

        Keepalive pings are off. The gateway reads frames in order and
        answers a ping only after it has handled every message sent before
        it; a client that sends faster than the gateway publishes can have
        tens of megabytes queued in the socket buffers, so the pong can
        take longer than any reasonable ping timeout, and a healthy import
        would be dropped. A stuck gateway is detected by ``_send`` instead.
        """
        return websockets.connect(ws_url, ping_interval=None)

    async def _send(self, websocket, message: Any) -> None:
        """Send one message, then let the event loop run.

        Sending waits only when the socket buffers are full, that is when
        the gateway has stopped reading; if it takes no data for
        ``self.timeout`` seconds the send fails with ``TimeoutError``. The
        connection is then aborted, since closing it normally would wait
        for the same full buffers.

        The import loops read plain iterators, and sending a small message
        does not wait, so the yield afterwards lets the connection answer
        pings from a server that sends them.
        """
        try:
            await asyncio.wait_for(websocket.send(json.dumps(message)),
                                   self.timeout)
        except TimeoutError:
            websocket.transport.abort()
            raise
        await asyncio.sleep(0)

    def _run_async(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """Run async coroutine synchronously"""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        return loop.run_until_complete(coro)

    def import_triples(
        self, flow: str, triples: Iterator[Triple],
        metadata: Optional[Dict[str, Any]] = None,
        batch_size: int = 100,
        **kwargs: Any
    ) -> None:
        """
        Bulk import RDF triples into a flow.

        Efficiently uploads large numbers of triples via WebSocket streaming.

        Args:
            flow: Flow identifier
            triples: Iterator yielding Triple objects
            metadata: Metadata dict with id, metadata, collection
            batch_size: Number of triples per batch (default 100)
            **kwargs: Additional parameters (reserved for future use)

        Example:
            ```python
            from trustgraph.api import Triple

            bulk = api.bulk()

            # Generate triples to import
            def triple_generator():
                yield Triple(s="subj1", p="pred", o="obj1")
                yield Triple(s="subj2", p="pred", o="obj2")
                # ... more triples

            # Import triples
            bulk.import_triples(
                flow="default",
                triples=triple_generator(),
                metadata={"id": "doc1", "metadata": [], "collection": "default"}
            )
            ```
        """
        self._run_async(self._import_triples_async(flow, triples, metadata, batch_size))

    async def _import_triples_async(
        self, flow: str, triples: Iterator[Triple],
        metadata: Optional[Dict[str, Any]], batch_size: int
    ) -> None:
        """Async implementation of triple import"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/import/triples")

        if metadata is None:
            metadata = {"id": "", "metadata": [], "collection": "default"}

        async with self._connect_for_import(ws_url) as websocket:
            batch = []
            for triple in triples:
                t = {
                    "s": _value_to_term(triple.s),
                    "p": _value_to_term(triple.p),
                    "o": _value_to_term(triple.o),
                }
                if triple.g:
                    t["g"] = triple.g
                batch.append(t)
                if len(batch) >= batch_size:
                    message = {
                        "metadata": metadata,
                        "triples": batch
                    }
                    await self._send(websocket, message)
                    batch = []
            # Send remaining items
            if batch:
                message = {
                    "metadata": metadata,
                    "triples": batch
                }
                await self._send(websocket, message)

    def export_triples(self, flow: str, **kwargs: Any) -> Iterator[Triple]:
        """
        Bulk export RDF triples from a flow.

        Efficiently downloads all triples via WebSocket streaming.

        Args:
            flow: Flow identifier
            **kwargs: Additional parameters (reserved for future use)

        Returns:
            Iterator[Triple]: Stream of Triple objects

        Example:
            ```python
            bulk = api.bulk()

            # Export and process triples
            for triple in bulk.export_triples(flow="default"):
                print(f"{triple.s} -> {triple.p} -> {triple.o}")
            ```
        """
        async_gen = self._export_triples_async(flow)

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        try:
            while True:
                try:
                    triple = loop.run_until_complete(async_gen.__anext__())
                    yield triple
                except StopAsyncIteration:
                    break
        finally:
            try:
                loop.run_until_complete(async_gen.aclose())
            except Exception:
                pass

    async def _export_triples_async(self, flow: str) -> Iterator[Triple]:
        """Async implementation of triple export"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/export/triples")

        async with websockets.connect(ws_url, ping_interval=20, ping_timeout=self.timeout) as websocket:
            async for raw_message in websocket:
                data = json.loads(raw_message)
                for triple in data["triples"]:
                    yield Triple(
                        s=_term_to_value(triple["s"]),
                        p=_term_to_value(triple["p"]),
                        o=_term_to_value(triple["o"]),
                        g=triple.get("g", ""),
                    )

    def import_graph_embeddings(self, flow: str, embeddings: Iterator[Dict[str, Any]], **kwargs: Any) -> None:
        """
        Bulk import graph embeddings into a flow.

        Efficiently uploads graph entity embeddings via WebSocket streaming.

        Args:
            flow: Flow identifier
            embeddings: Iterator yielding embedding dictionaries
            **kwargs: Additional parameters (reserved for future use)

        Example:
            ```python
            bulk = api.bulk()

            # Generate embeddings to import
            def embedding_generator():
                yield {"entity": "entity1", "embedding": [0.1, 0.2, ...]}
                yield {"entity": "entity2", "embedding": [0.3, 0.4, ...]}
                # ... more embeddings

            bulk.import_graph_embeddings(
                flow="default",
                embeddings=embedding_generator()
            )
            ```
        """
        self._run_async(self._import_graph_embeddings_async(flow, embeddings))

    async def _import_graph_embeddings_async(self, flow: str, embeddings: Iterator[Dict[str, Any]]) -> None:
        """Async implementation of graph embeddings import"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/import/graph-embeddings")

        async with self._connect_for_import(ws_url) as websocket:
            for embedding in embeddings:
                await self._send(websocket, embedding)

    def export_graph_embeddings(self, flow: str, **kwargs: Any) -> Iterator[Dict[str, Any]]:
        """
        Bulk export graph embeddings from a flow.

        Efficiently downloads all graph entity embeddings via WebSocket streaming.

        Args:
            flow: Flow identifier
            **kwargs: Additional parameters (reserved for future use)

        Returns:
            Iterator[Dict[str, Any]]: Stream of embedding dictionaries

        Example:
            ```python
            bulk = api.bulk()

            # Export and process embeddings
            for embedding in bulk.export_graph_embeddings(flow="default"):
                entity = embedding.get("entity")
                vector = embedding.get("embedding")
                print(f"{entity}: {len(vector)} dimensions")
            ```
        """
        async_gen = self._export_graph_embeddings_async(flow)

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        try:
            while True:
                try:
                    embedding = loop.run_until_complete(async_gen.__anext__())
                    yield embedding
                except StopAsyncIteration:
                    break
        finally:
            try:
                loop.run_until_complete(async_gen.aclose())
            except Exception:
                pass

    async def _export_graph_embeddings_async(self, flow: str) -> Iterator[Dict[str, Any]]:
        """Async implementation of graph embeddings export"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/export/graph-embeddings")

        async with websockets.connect(ws_url, ping_interval=20, ping_timeout=self.timeout) as websocket:
            async for raw_message in websocket:
                data = json.loads(raw_message)
                for entity in data["entities"]:
                    yield entity

    def import_document_embeddings(self, flow: str, embeddings: Iterator[Dict[str, Any]], **kwargs: Any) -> None:
        """
        Bulk import document embeddings into a flow.

        Efficiently uploads document chunk embeddings via WebSocket streaming
        for use in document RAG queries.

        Args:
            flow: Flow identifier
            embeddings: Iterator yielding embedding dictionaries
            **kwargs: Additional parameters (reserved for future use)

        Example:
            ```python
            bulk = api.bulk()

            # Generate document embeddings to import
            def doc_embedding_generator():
                yield {"chunk_id": "doc1/p0/c0", "embedding": [0.1, 0.2, ...]}
                yield {"chunk_id": "doc1/p0/c1", "embedding": [0.3, 0.4, ...]}
                # ... more embeddings

            bulk.import_document_embeddings(
                flow="default",
                embeddings=doc_embedding_generator()
            )
            ```
        """
        self._run_async(self._import_document_embeddings_async(flow, embeddings))

    async def _import_document_embeddings_async(self, flow: str, embeddings: Iterator[Dict[str, Any]]) -> None:
        """Async implementation of document embeddings import"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/import/document-embeddings")

        async with self._connect_for_import(ws_url) as websocket:
            for embedding in embeddings:
                await self._send(websocket, embedding)

    def export_document_embeddings(self, flow: str, **kwargs: Any) -> Iterator[Dict[str, Any]]:
        """
        Bulk export document embeddings from a flow.

        Efficiently downloads all document chunk embeddings via WebSocket streaming.

        Args:
            flow: Flow identifier
            **kwargs: Additional parameters (reserved for future use)

        Returns:
            Iterator[Dict[str, Any]]: Stream of embedding dictionaries

        Example:
            ```python
            bulk = api.bulk()

            # Export and process document embeddings
            for embedding in bulk.export_document_embeddings(flow="default"):
                chunk_id = embedding.get("chunk_id")
                vector = embedding.get("embedding")
                print(f"{chunk_id}: {len(vector)} dimensions")
            ```
        """
        async_gen = self._export_document_embeddings_async(flow)

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        try:
            while True:
                try:
                    embedding = loop.run_until_complete(async_gen.__anext__())
                    yield embedding
                except StopAsyncIteration:
                    break
        finally:
            try:
                loop.run_until_complete(async_gen.aclose())
            except Exception:
                pass

    async def _export_document_embeddings_async(self, flow: str) -> Iterator[Dict[str, Any]]:
        """Async implementation of document embeddings export"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/export/document-embeddings")

        async with websockets.connect(ws_url, ping_interval=20, ping_timeout=self.timeout) as websocket:
            async for raw_message in websocket:
                data = json.loads(raw_message)
                for chunk in data["chunks"]:
                    yield chunk

    def import_entity_contexts(
        self, flow: str, contexts: Iterator[Dict[str, Any]],
        metadata: Optional[Dict[str, Any]] = None,
        batch_size: int = 100,
        **kwargs: Any
    ) -> None:
        """
        Bulk import entity contexts into a flow.

        Efficiently uploads entity context information via WebSocket streaming.
        Entity contexts provide additional textual context about graph entities
        for improved RAG performance.

        Args:
            flow: Flow identifier
            contexts: Iterator yielding context dictionaries
            metadata: Metadata dict with id, metadata, collection
            batch_size: Number of contexts per batch (default 100)
            **kwargs: Additional parameters (reserved for future use)

        Example:
            ```python
            bulk = api.bulk()

            # Generate entity contexts to import
            def context_generator():
                yield {"entity": {"v": "entity1", "e": True}, "context": "Description..."}
                yield {"entity": {"v": "entity2", "e": True}, "context": "Description..."}
                # ... more contexts

            bulk.import_entity_contexts(
                flow="default",
                contexts=context_generator(),
                metadata={"id": "doc1", "metadata": [], "collection": "default"}
            )
            ```
        """
        self._run_async(self._import_entity_contexts_async(flow, contexts, metadata, batch_size))

    async def _import_entity_contexts_async(
        self, flow: str, contexts: Iterator[Dict[str, Any]],
        metadata: Optional[Dict[str, Any]], batch_size: int
    ) -> None:
        """Async implementation of entity contexts import"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/import/entity-contexts")

        if metadata is None:
            metadata = {"id": "", "metadata": [], "collection": "default"}

        async with self._connect_for_import(ws_url) as websocket:
            batch = []
            for context in contexts:
                batch.append(context)
                if len(batch) >= batch_size:
                    message = {
                        "metadata": metadata,
                        "entities": batch
                    }
                    await self._send(websocket, message)
                    batch = []
            # Send remaining items
            if batch:
                message = {
                    "metadata": metadata,
                    "entities": batch
                }
                await self._send(websocket, message)

    def export_entity_contexts(self, flow: str, **kwargs: Any) -> Iterator[Dict[str, Any]]:
        """
        Bulk export entity contexts from a flow.

        Efficiently downloads all entity context information via WebSocket streaming.

        Args:
            flow: Flow identifier
            **kwargs: Additional parameters (reserved for future use)

        Returns:
            Iterator[Dict[str, Any]]: Stream of context dictionaries

        Example:
            ```python
            bulk = api.bulk()

            # Export and process entity contexts
            for context in bulk.export_entity_contexts(flow="default"):
                entity = context.get("entity")
                text = context.get("context")
                print(f"{entity}: {text[:100]}...")
            ```
        """
        async_gen = self._export_entity_contexts_async(flow)

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        try:
            while True:
                try:
                    context = loop.run_until_complete(async_gen.__anext__())
                    yield context
                except StopAsyncIteration:
                    break
        finally:
            try:
                loop.run_until_complete(async_gen.aclose())
            except Exception:
                pass

    async def _export_entity_contexts_async(self, flow: str) -> Iterator[Dict[str, Any]]:
        """Async implementation of entity contexts export"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/export/entity-contexts")

        async with websockets.connect(ws_url, ping_interval=20, ping_timeout=self.timeout) as websocket:
            async for raw_message in websocket:
                data = json.loads(raw_message)
                for context in data["entities"]:
                    yield context

    def import_rows(
        self, flow: str, rows: Iterator[Dict[str, Any]],
        batch_size: int = 40,
        **kwargs: Any,
    ) -> None:
        """
        Bulk import structured rows into a flow.

        Efficiently uploads structured data rows via WebSocket streaming
        for use in GraphQL queries.

        Args:
            flow: Flow identifier
            rows: Iterator yielding row dictionaries
            batch_size: Number of rows per batch (default 40)
            **kwargs: Additional parameters (reserved for future use)

        Example:
            ```python
            bulk = api.bulk()

            # Generate rows to import
            def row_generator():
                yield {"id": "row1", "name": "Row 1", "value": 100}
                yield {"id": "row2", "name": "Row 2", "value": 200}
                # ... more rows

            bulk.import_rows(
                flow="default",
                rows=row_generator()
            )
            ```
        """
        self._run_async(self._import_rows_async(flow, rows, batch_size))

    async def _import_rows_async(
        self, flow: str, rows: Iterator[Dict[str, Any]],
        batch_size: int,
    ) -> None:
        """Async implementation of rows import"""
        ws_url = self._build_ws_url(f"/api/v1/flow/{flow}/import/rows")

        async with self._connect_for_import(ws_url) as websocket:
            batch = []
            template = None
            for row in rows:
                if template is None:
                    template = row
                batch.append(row.get("values", row))
                if len(batch) >= batch_size:
                    message = dict(template)
                    message["values"] = batch
                    await self._send(websocket, message)
                    batch = []
            if batch:
                message = dict(template)
                message["values"] = batch
                await self._send(websocket, message)

    def close(self) -> None:
        """Close connections"""
        # Cleanup handled by context managers
        pass
