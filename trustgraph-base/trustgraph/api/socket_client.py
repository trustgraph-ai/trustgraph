"""
TrustGraph Synchronous WebSocket Client

This module provides synchronous WebSocket-based access to TrustGraph services with
streaming support for real-time responses from agents, RAG queries, and text completions.

Uses a persistent WebSocket connection with a background reader task that
multiplexes requests by ID.
"""

import json
import base64
import asyncio
import websockets
from websockets.exceptions import ConnectionClosed
from typing import Optional, Dict, Any, Iterator, Union, List
from threading import Lock

from . types import AgentThought, AgentObservation, AgentAnswer, RAGChunk, StreamingChunk, ProvenanceEvent, TextCompletionResult, ImageToTextResult
from . exceptions import ProtocolException, raise_from_error_dict


def build_term(value: Any, term_type: Optional[str] = None,
               datatype: Optional[str] = None, language: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Build wire-format Term dict from a value.

    Auto-detection rules (when term_type is None):
      - Already a dict with 't' key -> return as-is (already a Term)
      - Starts with http://, https://, urn: -> IRI
      - Wrapped in <> (e.g., <http://...>) -> IRI (angle brackets stripped)
      - Anything else -> literal

    Args:
        value: The term value (string, dict, or None)
        term_type: One of 'iri', 'literal', or None for auto-detect
        datatype: Datatype for literal objects (e.g., xsd:integer)
        language: Language tag for literal objects (e.g., en)

    Returns:
        dict: Wire-format Term dict, or None if value is None
    """
    if value is None:
        return None

    # If already a Term dict, return as-is
    if isinstance(value, dict) and "t" in value:
        return value

    # Convert to string for processing
    value = str(value)

    # Auto-detect type if not specified
    if term_type is None:
        if value.startswith("<") and value.endswith(">") and not value.startswith("<<"):
            # Angle-bracket wrapped IRI: <http://...>
            value = value[1:-1]  # Strip < and >
            term_type = "iri"
        elif value.startswith(("http://", "https://", "urn:")):
            term_type = "iri"
        else:
            term_type = "literal"

    if term_type == "iri":
        # Strip angle brackets if present
        if value.startswith("<") and value.endswith(">"):
            value = value[1:-1]
        return {"t": "i", "i": value}
    elif term_type == "literal":
        result = {"t": "l", "v": value}
        if datatype:
            result["dt"] = datatype
        if language:
            result["ln"] = language
        return result
    else:
        raise ValueError(f"Unknown term type: {term_type}")


class SocketClient:
    """
    Synchronous WebSocket client with persistent connection.

    Maintains a single websocket connection and multiplexes requests
    by ID via a background reader task. Provides synchronous generators
    for streaming responses.
    """

    def __init__(
        self, url: str, timeout: int, token: Optional[str],
        workspace: str = "default",
    ) -> None:
        self.url: str = self._convert_to_ws_url(url)
        self.timeout: int = timeout
        self.token: Optional[str] = token
        self.workspace: str = workspace
        self._request_counter: int = 0
        self._lock: Lock = Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._socket = None
        self._connect_cm = None
        self._reader_task = None
        self._pending: Dict[str, asyncio.Queue] = {}
        self._connected: bool = False

    def _convert_to_ws_url(self, url: str) -> str:
        if url.startswith("http://"):
            return url.replace("http://", "ws://", 1)
        elif url.startswith("https://"):
            return url.replace("https://", "wss://", 1)
        elif url.startswith("ws://") or url.startswith("wss://"):
            return url
        else:
            return f"ws://{url}"

    def _build_ws_url(self):
        # /api/v1/socket uses the first-frame auth protocol — the
        # token is sent as the first frame after connecting rather
        # than in the URL.
        return f"{self.url.rstrip('/')}/api/v1/socket"

    def _get_loop(self):
        """Get or create the event loop, reusing across calls."""
        if self._loop is None or self._loop.is_closed():
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
            self._loop = loop
        return self._loop

    async def _ensure_connected(self):
        """Lazily establish the persistent websocket connection and
        run the first-frame auth handshake."""
        if self._connected:
            return

        ws_url = self._build_ws_url()
        self._connect_cm = websockets.connect(
            ws_url, ping_interval=20, ping_timeout=self.timeout
        )
        self._socket = await self._connect_cm.__aenter__()

        # First-frame auth — run before starting the reader so the
        # auth-ok / auth-failed response isn't consumed by the reader
        # loop's id-based routing.
        await self._socket.send(json.dumps({
            "type": "auth", "token": self.token or "",
        }))
        try:
            raw = await asyncio.wait_for(
                self._socket.recv(), timeout=self.timeout,
            )
        except asyncio.TimeoutError:
            await self._socket.close()
            raise ProtocolException("Timeout waiting for auth response")

        try:
            resp = json.loads(raw)
        except Exception:
            await self._socket.close()
            raise ProtocolException(
                f"Unexpected non-JSON auth response: {raw!r}"
            )

        if resp.get("type") == "auth-ok":
            if self.workspace == "default":
                self.workspace = resp.get(
                    "default_workspace", self.workspace,
                )
        elif resp.get("type") == "auth-failed":
            await self._socket.close()
            raise ProtocolException(
                f"auth failure: {resp.get('error', 'unknown')}"
            )
        else:
            await self._socket.close()
            raise ProtocolException(
                f"Unexpected auth response: {resp!r}"
            )

        self._connected = True
        self._reader_task = asyncio.create_task(self._reader())

    async def _reader(self):
        """Background task to read responses and route by request ID."""
        try:
            async for raw_message in self._socket:
                response = json.loads(raw_message)
                request_id = response.get("id")

                if request_id and request_id in self._pending:
                    await self._pending[request_id].put(response)

        except ConnectionClosed as e:
            for queue in self._pending.values():
                try:
                    await queue.put({
                        "error": {
                            "type": "connection-closed",
                            "message": f"Connection closed: {e}",
                        },
                    })
                except Exception:
                    pass
        except Exception as e:
            for queue in self._pending.values():
                try:
                    await queue.put({
                        "error": {
                            "type": "client-error",
                            "message": str(e),
                        },
                    })
                except Exception:
                    pass
        finally:
            self._connected = False

    def _next_request_id(self):
        with self._lock:
            self._request_counter += 1
            return f"req-{self._request_counter}"

    def flow(self, flow_id: str) -> "SocketFlowInstance":
        return SocketFlowInstance(self, flow_id)

    def _send_request_sync(
        self,
        service: str,
        flow: Optional[str],
        request: Dict[str, Any],
        streaming: bool = False,
        streaming_raw: bool = False,
        include_provenance: bool = False
    ) -> Union[Dict[str, Any], Iterator[StreamingChunk], Iterator[Dict[str, Any]]]:
        """Synchronous wrapper around async WebSocket communication."""
        loop = self._get_loop()

        if streaming_raw:
            return self._streaming_generator_raw(service, flow, request, loop)
        elif streaming:
            return self._streaming_generator(service, flow, request, loop, include_provenance)
        else:
            return loop.run_until_complete(self._send_request_async(service, flow, request))

    def _streaming_generator(
        self,
        service: str,
        flow: Optional[str],
        request: Dict[str, Any],
        loop: asyncio.AbstractEventLoop,
        include_provenance: bool = False
    ) -> Iterator[StreamingChunk]:
        """Generator that yields streaming chunks."""
        async_gen = self._send_request_async_streaming(service, flow, request, include_provenance)

        try:
            while True:
                try:
                    chunk = loop.run_until_complete(async_gen.__anext__())
                    yield chunk
                except StopAsyncIteration:
                    break
        finally:
            try:
                loop.run_until_complete(async_gen.aclose())
            except Exception:
                pass

    def _streaming_generator_raw(
        self,
        service: str,
        flow: Optional[str],
        request: Dict[str, Any],
        loop: asyncio.AbstractEventLoop
    ) -> Iterator[Dict[str, Any]]:
        """Generator that yields raw response dicts."""
        async_gen = self._send_request_async_streaming_raw(service, flow, request)

        try:
            while True:
                try:
                    data = loop.run_until_complete(async_gen.__anext__())
                    yield data
                except StopAsyncIteration:
                    break
        finally:
            try:
                loop.run_until_complete(async_gen.aclose())
            except Exception:
                pass

    async def _send_request_async_streaming_raw(
        self,
        service: str,
        flow: Optional[str],
        request: Dict[str, Any]
    ) -> Iterator[Dict[str, Any]]:
        """Async streaming that yields raw response dicts."""
        await self._ensure_connected()

        request_id = self._next_request_id()
        queue = asyncio.Queue()
        self._pending[request_id] = queue

        try:
            message = {
                "id": request_id,
                "workspace": self.workspace,
                "service": service,
                "request": request
            }
            if flow:
                message["flow"] = flow

            await self._socket.send(json.dumps(message))

            while True:
                response = await queue.get()

                if "error" in response:
                    raise_from_error_dict(response["error"])

                if "response" in response:
                    yield response["response"]

                    if response.get("complete"):
                        break

        finally:
            self._pending.pop(request_id, None)

    async def _send_request_async(
        self,
        service: str,
        flow: Optional[str],
        request: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Async non-streaming request over persistent connection."""
        await self._ensure_connected()

        request_id = self._next_request_id()
        queue = asyncio.Queue()
        self._pending[request_id] = queue

        try:
            message = {
                "id": request_id,
                "workspace": self.workspace,
                "service": service,
                "request": request
            }
            if flow:
                message["flow"] = flow

            await self._socket.send(json.dumps(message))

            response = await queue.get()

            if "error" in response:
                raise_from_error_dict(response["error"])

            if "response" not in response:
                raise ProtocolException("Missing response in message")

            return response["response"]

        finally:
            self._pending.pop(request_id, None)

    async def _send_request_async_streaming(
        self,
        service: str,
        flow: Optional[str],
        request: Dict[str, Any],
        include_provenance: bool = False
    ) -> Iterator[StreamingChunk]:
        """Async streaming request over persistent connection."""
        await self._ensure_connected()

        request_id = self._next_request_id()
        queue = asyncio.Queue()
        self._pending[request_id] = queue

        try:
            message = {
                "id": request_id,
                "workspace": self.workspace,
                "service": service,
                "request": request
            }
            if flow:
                message["flow"] = flow

            await self._socket.send(json.dumps(message))

            while True:
                response = await queue.get()

                if "error" in response:
                    raise_from_error_dict(response["error"])

                if "response" in response:
                    resp = response["response"]

                    if "error" in resp:
                        raise_from_error_dict(resp["error"])

                    chunk = self._parse_chunk(resp, include_provenance=include_provenance)
                    if chunk is not None:
                        yield chunk

                    if resp.get("end_of_session") or resp.get("end_of_dialog") or response.get("complete"):
                        break

        finally:
            self._pending.pop(request_id, None)

    def _parse_chunk(self, resp: Dict[str, Any], include_provenance: bool = False) -> Optional[StreamingChunk]:
        """Parse response chunk into appropriate type. Returns None for non-content messages."""
        message_type = resp.get("message_type")

        if message_type == "explain":
            if include_provenance:
                return self._build_provenance_event(resp)
            return None

        if message_type == "thought":
            return AgentThought(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False),
                message_id=resp.get("message_id", ""),
            )
        elif message_type == "observation":
            return AgentObservation(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False),
                message_id=resp.get("message_id", ""),
            )
        elif message_type == "answer" or message_type == "final-answer":
            return AgentAnswer(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False),
                end_of_dialog=resp.get("end_of_dialog", False),
                message_id=resp.get("message_id", ""),
                in_token=resp.get("in_token"),
                out_token=resp.get("out_token"),
                model=resp.get("model"),
            )
        elif message_type == "action":
            return AgentThought(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False)
            )
        else:
            content = resp.get("response", resp.get("chunk", resp.get("text", "")))
            return RAGChunk(
                content=content,
                end_of_stream=resp.get("end_of_stream", False),
                error=None,
                in_token=resp.get("in_token"),
                out_token=resp.get("out_token"),
                model=resp.get("model"),
                sources=resp.get("sources", []),
            )

    def _build_provenance_event(self, resp: Dict[str, Any]) -> ProvenanceEvent:
        """Build a ProvenanceEvent from a response dict, parsing inline triples
        into an ExplainEntity if available."""
        explain_id = resp.get("explain_id", "")
        explain_graph = resp.get("explain_graph", "")
        raw_triples = resp.get("explain_triples", [])

        entity = None
        if raw_triples:
            try:
                from .explainability import ExplainEntity
                # Convert wire-format triple dicts to (s, p, o) tuples
                parsed = []
                for t in raw_triples:
                    s = t.get("s", {}).get("i", "") if t.get("s") else ""
                    p = t.get("p", {}).get("i", "") if t.get("p") else ""
                    o_term = t.get("o", {})
                    if o_term:
                        if o_term.get("t") == "i":
                            o = o_term.get("i", "")
                        else:
                            o = o_term.get("v", "")
                    else:
                        o = ""
                    parsed.append((s, p, o))
                entity = ExplainEntity.from_triples(explain_id, parsed)
            except Exception:
                pass

        return ProvenanceEvent(
            explain_id=explain_id,
            explain_graph=explain_graph,
            entity=entity,
            triples=raw_triples,
        )

    def get_kg_core(self, id: str) -> Iterator[Dict[str, Any]]:
        request = {
            "operation": "get-kg-core",
            "workspace": self.workspace,
            "id": id,
        }
        for response in self._send_request_sync(
            "knowledge", None, request, streaming_raw=True,
        ):
            if response.get("eos"):
                break
            yield response

    def put_kg_core(
        self, id: str, triples=None, graph_embeddings=None,
        library_metadata=None, library_blob=None,
    ) -> Dict[str, Any]:
        request = {
            "operation": "put-kg-core",
            "workspace": self.workspace,
            "id": id,
        }
        if triples is not None:
            request["triples"] = triples
        if graph_embeddings is not None:
            request["graph-embeddings"] = graph_embeddings
        if library_metadata is not None:
            request["library-metadata"] = library_metadata
        if library_blob is not None:
            request["library-blob"] = library_blob
        return self._send_request_sync("knowledge", None, request)

    def get_de_core(self, id: str) -> Iterator[Dict[str, Any]]:
        request = {
            "operation": "get-de-core",
            "workspace": self.workspace,
            "id": id,
        }
        for response in self._send_request_sync(
            "knowledge", None, request, streaming_raw=True,
        ):
            if response.get("eos"):
                break
            yield response

    def put_de_core(
        self, id: str, document_embeddings=None,
    ) -> Dict[str, Any]:
        request = {
            "operation": "put-de-core",
            "workspace": self.workspace,
            "id": id,
        }
        if document_embeddings is not None:
            request["document-embeddings"] = document_embeddings
        return self._send_request_sync("knowledge", None, request)

    def close(self) -> None:
        """Close the persistent WebSocket connection."""
        if self._loop and not self._loop.is_closed():
            try:
                self._loop.run_until_complete(self._close_async())
            except Exception:
                pass

    async def _close_async(self):
        # Cancel reader task
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None

        # Exit the websockets context manager — this cleanly shuts down
        # the connection and its keepalive task
        if self._connect_cm:
            try:
                await self._connect_cm.__aexit__(None, None, None)
            except Exception:
                pass
            self._connect_cm = None

        self._socket = None
        self._connected = False
        self._pending.clear()


class SocketFlowInstance:
    """
    Synchronous WebSocket flow instance for streaming operations.

    Provides the same interface as REST FlowInstance but with WebSocket-based
    streaming support for real-time responses.
    """

    def __init__(self, client: SocketClient, flow_id: str) -> None:
        self.client: SocketClient = client
        self.flow_id: str = flow_id

    def agent(
        self,
        question: str,
        state: Optional[Dict[str, Any]] = None,
        group: Optional[str] = None,
        history: Optional[List[Dict[str, Any]]] = None,
        streaming: bool = False,
        **kwargs: Any
    ) -> Union[Dict[str, Any], Iterator[StreamingChunk]]:
        """Execute an agent operation with streaming support."""
        request = {
            "question": question,
            "streaming": streaming
        }
        if state is not None:
            request["state"] = state
        if group is not None:
            request["group"] = group
        if history is not None:
            request["history"] = history
        request.update(kwargs)

        return self.client._send_request_sync("agent", self.flow_id, request, streaming=True)

    def agent_explain(
        self,
        question: str,
        collection: str,
        state: Optional[Dict[str, Any]] = None,
        group: Optional[str] = None,
        history: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any
    ) -> Iterator[Union[StreamingChunk, ProvenanceEvent]]:
        """Execute an agent operation with explainability support."""
        request = {
            "question": question,
            "collection": collection,
            "streaming": True
        }
        if state is not None:
            request["state"] = state
        if group is not None:
            request["group"] = group
        if history is not None:
            request["history"] = history
        request.update(kwargs)

        return self.client._send_request_sync(
            "agent", self.flow_id, request,
            streaming=True, include_provenance=True
        )

    def text_completion(self, system: str, prompt: str, streaming: bool = False, **kwargs) -> Union[TextCompletionResult, Iterator[RAGChunk]]:
        """Execute text completion with optional streaming.

        Non-streaming: returns a TextCompletionResult with text and token counts.
        Streaming: returns an iterator of RAGChunk (with token counts on the final chunk).
        """
        request = {
            "system": system,
            "prompt": prompt,
            "streaming": streaming
        }
        request.update(kwargs)

        result = self.client._send_request_sync("text-completion", self.flow_id, request, streaming)

        if streaming:
            return self._text_completion_generator(result)
        else:
            return TextCompletionResult(
                text=result.get("response", ""),
                in_token=result.get("in_token"),
                out_token=result.get("out_token"),
                model=result.get("model"),
            )

    def list_models(self):
        """List available models from the text-completion backend."""
        request = {"operation": "list-models"}
        result = self.client._send_request_sync(
            "text-completion", self.flow_id, request, False,
        )
        return result.get("models", [])

    def _text_completion_generator(self, result: Iterator[StreamingChunk]) -> Iterator[RAGChunk]:
        for chunk in result:
            if isinstance(chunk, RAGChunk):
                yield chunk

    def image_to_text(self, image: bytes, mime_type: str,
                      prompt: Optional[str] = None,
                      system: Optional[str] = None,
                      **kwargs: Any) -> ImageToTextResult:
        """Describe an image using the image-to-text service (non-streaming).

        Returns an ImageToTextResult with the description text and token counts.
        """
        # The image rides the JSON wire format as base64 text
        request = {
            "image": base64.b64encode(image).decode("utf-8"),
            "mime_type": mime_type,
        }
        if prompt is not None:
            request["prompt"] = prompt
        if system is not None:
            request["system"] = system
        request.update(kwargs)

        result = self.client._send_request_sync("image-to-text", self.flow_id, request, False)

        # Service errors arrive inside the response body
        if isinstance(result, dict) and result.get("error"):
            raise_from_error_dict(result["error"])

        return ImageToTextResult(
            text=result.get("description", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    def graph_rag(
        self,
        query: str,
        collection: str,
        entity_limit: int = 50,
        triple_limit: int = 30,
        max_subgraph_size: int = 1000,
        max_path_length: int = 2,
        edge_score_limit: int = 30,
        edge_limit: int = 25,
        max_reranker_input: int = 350,
        streaming: bool = False,
        grounding_seeds: Optional[List[str]] = None,
        graph_seeds: Optional[List[str]] = None,
        languages: Optional[List[str]] = None,
        traversal_instructions: Optional[List[dict]] = None,
        graph: Optional[str] = None,
        version: Optional[str] = None,
        **kwargs: Any
    ) -> Union[TextCompletionResult, Iterator[RAGChunk]]:
        """Execute graph-based RAG query with optional streaming.

        Non-streaming: returns a TextCompletionResult with text and token counts.
        Streaming: returns an iterator of RAGChunk (with token counts on the final chunk).
        """
        request = {
            "query": query,
            "collection": collection,
            "entity-limit": entity_limit,
            "triple-limit": triple_limit,
            "max-subgraph-size": max_subgraph_size,
            "max-path-length": max_path_length,
            "edge-score-limit": edge_score_limit,
            "edge-limit": edge_limit,
            "max-reranker-input": max_reranker_input,
            "streaming": streaming
        }
        if grounding_seeds:
            request["grounding-seeds"] = grounding_seeds
        if graph_seeds:
            request["graph-seeds"] = graph_seeds
        if languages:
            request["languages"] = languages
        if traversal_instructions:
            request["traversal-instructions"] = traversal_instructions
        if graph is not None:
            request["graph"] = graph
        if version is not None:
            request["version"] = version
        request.update(kwargs)

        result = self.client._send_request_sync("graph-rag", self.flow_id, request, streaming)

        if streaming:
            return self._rag_generator(result)
        else:
            return TextCompletionResult(
                text=result.get("response", ""),
                in_token=result.get("in_token"),
                out_token=result.get("out_token"),
                model=result.get("model"),
                sources=result.get("sources", []),
            )

    def graph_diff_rag(
        self,
        named_graph: str,
        v1: str,
        v2: str,
        query: str = "What changed?",
        collection: str = "default",
        triple_limit: int = 0,
        streaming: bool = False,
        **kwargs: Any
    ) -> Union[TextCompletionResult, Iterator[RAGChunk]]:
        """Execute graph diff RAG query with optional streaming."""
        request = {
            "query": query,
            "collection": collection,
            "named-graph": named_graph,
            "v1": v1,
            "v2": v2,
            "triple-limit": triple_limit,
            "streaming": streaming,
        }
        request.update(kwargs)

        result = self.client._send_request_sync("graph-diff-rag", self.flow_id, request, streaming)

        if streaming:
            return self._rag_generator(result)
        else:
            return TextCompletionResult(
                text=result.get("response", ""),
                in_token=result.get("in_token"),
                out_token=result.get("out_token"),
                model=result.get("model"),
            )

    def graph_rag_explain(
        self,
        query: str,
        collection: str,
        entity_limit: int = 50,
        triple_limit: int = 30,
        max_subgraph_size: int = 1000,
        max_path_length: int = 2,
        edge_score_limit: int = 30,
        edge_limit: int = 25,
        max_reranker_input: int = 350,
        grounding_seeds: Optional[List[str]] = None,
        graph_seeds: Optional[List[str]] = None,
        languages: Optional[List[str]] = None,
        traversal_instructions: Optional[List[dict]] = None,
        graph: Optional[str] = None,
        version: Optional[str] = None,
        **kwargs: Any
    ) -> Iterator[Union[RAGChunk, ProvenanceEvent]]:
        """Execute graph-based RAG query with explainability support."""
        request = {
            "query": query,
            "collection": collection,
            "entity-limit": entity_limit,
            "triple-limit": triple_limit,
            "max-subgraph-size": max_subgraph_size,
            "max-path-length": max_path_length,
            "edge-score-limit": edge_score_limit,
            "edge-limit": edge_limit,
            "max-reranker-input": max_reranker_input,
            "streaming": True,
            "explainable": True,
        }
        if grounding_seeds:
            request["grounding-seeds"] = grounding_seeds
        if graph_seeds:
            request["graph-seeds"] = graph_seeds
        if languages:
            request["languages"] = languages
        if traversal_instructions:
            request["traversal-instructions"] = traversal_instructions
        if graph is not None:
            request["graph"] = graph
        if version is not None:
            request["version"] = version
        request.update(kwargs)

        return self.client._send_request_sync(
            "graph-rag", self.flow_id, request,
            streaming=True, include_provenance=True
        )

    def document_rag(
        self,
        query: str,
        collection: str,
        doc_limit: int = 10,
        fetch_limit: int = 0,
        streaming: bool = False,
        **kwargs: Any
    ) -> Union[TextCompletionResult, Iterator[RAGChunk]]:
        """Execute document-based RAG query with optional streaming.

        Non-streaming: returns a TextCompletionResult with text and token counts.
        Streaming: returns an iterator of RAGChunk (with token counts on the final chunk).
        """
        request = {
            "query": query,
            "collection": collection,
            "doc-limit": doc_limit,
            "fetch-limit": fetch_limit,
            "streaming": streaming
        }
        request.update(kwargs)

        result = self.client._send_request_sync("document-rag", self.flow_id, request, streaming)

        if streaming:
            return self._rag_generator(result)
        else:
            return TextCompletionResult(
                text=result.get("response", ""),
                in_token=result.get("in_token"),
                out_token=result.get("out_token"),
                model=result.get("model"),
            )

    def document_rag_explain(
        self,
        query: str,
        collection: str,
        doc_limit: int = 10,
        fetch_limit: int = 0,
        **kwargs: Any
    ) -> Iterator[Union[RAGChunk, ProvenanceEvent]]:
        """Execute document-based RAG query with explainability support."""
        request = {
            "query": query,
            "collection": collection,
            "doc-limit": doc_limit,
            "fetch-limit": fetch_limit,
            "streaming": True,
            "explainable": True,
        }
        request.update(kwargs)

        return self.client._send_request_sync(
            "document-rag", self.flow_id, request,
            streaming=True, include_provenance=True
        )

    def multihop_rag(
        self,
        query: str,
        collection: str = "default",
        doc_limit: int = 0,
        fetch_limit: int = 0,
        max_hops: int = 0,
        total_doc_limit: int = 0,
        streaming: bool = False,
    ) -> Union[TextCompletionResult, Iterator[RAGChunk]]:
        """Execute a MultiHop RAG query with optional streaming (single-hop in Part 1)."""
        from .flow import build_multihop_rag_request

        request = build_multihop_rag_request(
            query=query,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
            streaming=streaming,
        )

        if streaming:
            result = self.client._send_request_sync(
                "multihop-rag", self.flow_id, request, streaming=True,
            )
            return self._rag_generator(result)

        text_parts = []
        in_token = None
        out_token = None
        model = None
        for resp in self.client._send_request_sync(
            "multihop-rag", self.flow_id, request, streaming_raw=True,
        ):
            if "error" in resp:
                raise_from_error_dict(resp["error"])
            msg_type = resp.get("message_type")
            if msg_type == "explain":
                continue
            if msg_type != "end" and resp.get("response") is not None:
                text_parts.append(resp["response"])
            if resp.get("in_token") is not None:
                in_token = resp["in_token"]
            if resp.get("out_token") is not None:
                out_token = resp["out_token"]
            if resp.get("model") is not None:
                model = resp["model"]
            if resp.get("end_of_session"):
                break

        return TextCompletionResult(
            text="".join(text_parts),
            in_token=in_token,
            out_token=out_token,
            model=model,
        )

    def multihop_rag_explain(
        self,
        query: str,
        collection: str = "default",
        doc_limit: int = 0,
        fetch_limit: int = 0,
        max_hops: int = 0,
        total_doc_limit: int = 0,
    ) -> Iterator[Union[RAGChunk, ProvenanceEvent]]:
        """Execute a MultiHop RAG query with inline explainability provenance events."""
        from .flow import build_multihop_rag_request

        request = build_multihop_rag_request(
            query=query,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
            streaming=True,
        )
        request["explainable"] = True

        return self.client._send_request_sync(
            "multihop-rag", self.flow_id, request,
            streaming=True, include_provenance=True,
        )

    def _rag_generator(self, result: Iterator[StreamingChunk]) -> Iterator[RAGChunk]:
        for chunk in result:
            if isinstance(chunk, RAGChunk):
                yield chunk

    def prompt(
        self,
        id: str,
        variables: Dict[str, str],
        streaming: bool = False,
        **kwargs: Any
    ) -> Union[TextCompletionResult, Iterator[RAGChunk]]:
        """Execute a prompt template with optional streaming.

        Non-streaming: returns a TextCompletionResult with text and token counts.
        Streaming: returns an iterator of RAGChunk (with token counts on the final chunk).
        """
        request = {
            "id": id,
            "variables": variables,
            "streaming": streaming
        }
        request.update(kwargs)

        result = self.client._send_request_sync("prompt", self.flow_id, request, streaming)

        if streaming:
            return self._rag_generator(result)
        else:
            return TextCompletionResult(
                text=result.get("text", result.get("response", "")),
                in_token=result.get("in_token"),
                out_token=result.get("out_token"),
                model=result.get("model"),
            )

    def graph_embeddings_query(
        self,
        text: str,
        collection: str,
        limit: int = 10,
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Query knowledge graph entities using semantic similarity."""
        emb_result = self.embeddings(texts=[text])
        vector = emb_result.get("vectors", [[]])[0]

        request = {
            "vector": vector,
            "collection": collection,
            "limit": limit
        }
        request.update(kwargs)

        return self.client._send_request_sync("graph-embeddings", self.flow_id, request, False)

    def document_embeddings_query(
        self,
        text: str,
        collection: str,
        limit: int = 10,
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Query document chunks using semantic similarity."""
        emb_result = self.embeddings(texts=[text])
        vector = emb_result.get("vectors", [[]])[0]

        request = {
            "vector": vector,
            "collection": collection,
            "limit": limit
        }
        request.update(kwargs)

        return self.client._send_request_sync("document-embeddings", self.flow_id, request, False)

    def embeddings(self, texts: list, **kwargs: Any) -> Dict[str, Any]:
        """Generate vector embeddings for one or more texts."""
        request = {"texts": texts}
        request.update(kwargs)

        return self.client._send_request_sync("embeddings", self.flow_id, request, False)

    def rerank(self, queries: list, documents: list, limit: int = 10,
               **kwargs: Any) -> Dict[str, Any]:
        request = {
            "queries": queries,
            "documents": documents,
            "limit": limit,
        }
        request.update(kwargs)

        return self.client._send_request_sync(
            "reranker", self.flow_id, request, False,
        )

    def triples_query(
        self,
        s: Optional[Union[str, Dict[str, Any]]] = None,
        p: Optional[Union[str, Dict[str, Any]]] = None,
        o: Optional[Union[str, Dict[str, Any]]] = None,
        g: Optional[str] = None,
        collection: Optional[str] = None,
        limit: int = 100,
        **kwargs: Any
    ) -> List[Dict[str, Any]]:
        """Query knowledge graph triples using pattern matching."""
        request = {"limit": limit}

        s_term = build_term(s)
        p_term = build_term(p)
        o_term = build_term(o)

        if s_term is not None:
            request["s"] = s_term
        if p_term is not None:
            request["p"] = p_term
        if o_term is not None:
            request["o"] = o_term
        if g is not None:
            request["g"] = g
        if collection is not None:
            request["collection"] = collection
        request.update(kwargs)

        result = self.client._send_request_sync("triples", self.flow_id, request, False)
        if request.get("operation"):
            return result
        if isinstance(result, dict) and "response" in result:
            return result["response"]
        return result

    def triples_query_stream(
        self,
        s: Optional[Union[str, Dict[str, Any]]] = None,
        p: Optional[Union[str, Dict[str, Any]]] = None,
        o: Optional[Union[str, Dict[str, Any]]] = None,
        g: Optional[str] = None,
        collection: Optional[str] = None,
        limit: int = 100,
        batch_size: int = 20,
        **kwargs: Any
    ) -> Iterator[List[Dict[str, Any]]]:
        """Query knowledge graph triples with streaming batches."""
        request = {
            "limit": limit,
            "streaming": True,
            "batch-size": batch_size,
        }

        s_term = build_term(s)
        p_term = build_term(p)
        o_term = build_term(o)

        if s_term is not None:
            request["s"] = s_term
        if p_term is not None:
            request["p"] = p_term
        if o_term is not None:
            request["o"] = o_term
        if g is not None:
            request["g"] = g
        if collection is not None:
            request["collection"] = collection
        request.update(kwargs)

        for response in self.client._send_request_sync("triples", self.flow_id, request, streaming_raw=True):
            if isinstance(response, dict) and "error" in response:
                err = response["error"]
                raise_from_error_dict(err)
            if isinstance(response, dict) and "triples" in response:
                yield response["triples"]
            else:
                yield response

    def sparql_query_stream(
        self,
        query: str,
        collection: str = "default",
        limit: int = 10000,
        batch_size: int = 20,
        **kwargs: Any
    ) -> Iterator[Dict[str, Any]]:
        """Execute a SPARQL query with streaming batches."""
        request = {
            "query": query,
            "collection": collection,
            "limit": limit,
            "streaming": True,
            "batch-size": batch_size,
        }
        request.update(kwargs)

        for response in self.client._send_request_sync(
            "sparql", self.flow_id, request, streaming_raw=True
        ):
            yield response

    def rows_query(
        self,
        query: str,
        collection: str,
        variables: Optional[Dict[str, Any]] = None,
        operation_name: Optional[str] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Execute a GraphQL query against structured rows."""
        request = {
            "query": query,
            "collection": collection
        }
        if variables:
            request["variables"] = variables
        if operation_name:
            request["operationName"] = operation_name
        request.update(kwargs)

        return self.client._send_request_sync("rows", self.flow_id, request, False)

    def mcp_tool(
        self,
        name: str,
        parameters: Dict[str, Any],
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Execute a Model Context Protocol (MCP) tool."""
        request = {
            "name": name,
            "parameters": parameters
        }
        request.update(kwargs)

        return self.client._send_request_sync("mcp-tool", self.flow_id, request, False)

    def row_embeddings_query(
        self,
        text: str,
        schema_name: str,
        collection: str = "default",
        index_name: Optional[str] = None,
        limit: int = 10,
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Query row data using semantic similarity on indexed fields."""
        emb_result = self.embeddings(texts=[text])
        vector = emb_result.get("vectors", [[]])[0]

        request = {
            "vector": vector,
            "schema_name": schema_name,
            "collection": collection,
            "limit": limit
        }
        if index_name:
            request["index_name"] = index_name
        request.update(kwargs)

        return self.client._send_request_sync("row-embeddings", self.flow_id, request, False)

    def cloze(self, model: str, query: str, **kwargs: Any) -> Dict[str, Any]:
        """Classify a query using a trained cloze model instance."""
        request = {
            "operation": "predict",
            "model": model,
            "query": query,
        }
        request.update(kwargs)

        return self.client._send_request_sync("cloze", self.flow_id, request, False)

    def cloze_list_models(self, **kwargs: Any) -> Dict[str, Any]:
        """List cloze model instances in the current workspace."""
        request = {
            "operation": "list-models",
        }
        request.update(kwargs)

        return self.client._send_request_sync("cloze", self.flow_id, request, False)

    def decision_scoring(self, state: Dict[str, Any], questions: Dict[str, Any],
                         **kwargs: Any) -> Dict[str, Any]:
        """Score decisions using a System 1 decision model."""
        request = {
            "state": state,
            "questions": questions,
        }
        request.update(kwargs)

        return self.client._send_request_sync("decision-scoring", self.flow_id, request, False)

    def field_extraction(self, state: Dict[str, Any], fields: Dict[str, Any],
                         **kwargs: Any) -> Dict[str, Any]:
        """Extract fields from text using a span-extraction model."""
        request = {
            "state": state,
            "fields": fields,
        }
        request.update(kwargs)

        return self.client._send_request_sync("field-extraction", self.flow_id, request, False)

    def ontology_subset(self, text: str, top_k: int = 10,
                        similarity_threshold: float = 0.3,
                        ontology_ids: list[str] | None = None,
                        **kwargs: Any) -> Dict[str, Any]:
        """Select relevant ontology subset for the given text."""
        request = {
            "operation": "subset",
            "text": text,
            "top-k": top_k,
            "similarity-threshold": similarity_threshold,
            "ontology-ids": ontology_ids or [],
        }
        request.update(kwargs)

        return self.client._send_request_sync("ontology", self.flow_id, request, False)

    def ontology_list(self, **kwargs: Any) -> Dict[str, Any]:
        """List loaded ontologies and their status."""
        request = {
            "operation": "list",
        }
        request.update(kwargs)

        return self.client._send_request_sync("ontology", self.flow_id, request, False)

    def nl_to_sparql(self, question: str, collection: str = "default",
                     limit: int = 10, **kwargs: Any) -> Dict[str, Any]:
        """Translate a natural language question to SPARQL."""
        request = {
            "question": question,
            "collection": collection,
            "limit": limit,
        }
        request.update(kwargs)

        return self.client._send_request_sync("nl-sparql", self.flow_id, request, False)

    def sparql_nl_query(self, question: str, collection: str = "default",
                        limit: int = 10, **kwargs: Any) -> Dict[str, Any]:
        """Answer a natural language question via SPARQL."""
        request = {
            "question": question,
            "collection": collection,
            "limit": limit,
        }
        request.update(kwargs)

        return self.client._send_request_sync("sparql-nl-query", self.flow_id, request, False)

    def document_decode(self, document_id: str, mode: str = "page"):
        """Decode a document from the librarian into sections.

        Streams section responses. Returns a list of section dicts,
        each with document_id, page, and section_type.
        """
        request = {
            "document_id": document_id,
            "mode": mode,
        }

        sections = []
        for resp in self.client._send_request_sync(
            "document-decode", self.flow_id, request,
            streaming_raw=True,
        ):
            if resp.get("end_of_stream"):
                break
            if resp.get("error"):
                err = resp["error"]
                raise RuntimeError(
                    f"{err.get('type', 'error')}: {err.get('message', '')}"
                )
            if resp.get("document_id"):
                sections.append({
                    "document_id": resp["document_id"],
                    "page": resp.get("page", 0),
                    "section_type": resp.get("section_type", "text"),
                })

        return sections

    def chunk(self, document_id: str, chunk_size: int = 0,
              chunk_overlap: int = 0):
        """Chunk a document from the librarian.

        Streams chunk responses. Returns a list of chunk dicts,
        each with document_id, index, char_offset, and char_length.
        """
        request = {
            "document_id": document_id,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
        }

        chunks = []
        for resp in self.client._send_request_sync(
            "chunker", self.flow_id, request,
            streaming_raw=True,
        ):
            if resp.get("end_of_stream"):
                break
            if resp.get("error"):
                err = resp["error"]
                raise RuntimeError(
                    f"{err.get('type', 'error')}: {err.get('message', '')}"
                )
            if resp.get("document_id"):
                chunks.append({
                    "document_id": resp["document_id"],
                    "index": resp.get("index", 0),
                    "char_offset": resp.get("char_offset", 0),
                    "char_length": resp.get("char_length", 0),
                })

        return chunks

    def extract(self, kind: str, text: str, document_id: str = "",
                 ontology_ids: list[str] | None = None):
        """Run extraction (definitions, relationships, or ontology).

        Streams extraction responses. Returns a dict with triples,
        entity_contexts, and provenance_triples lists.
        """
        request = {
            "text": text,
            "document_id": document_id,
            "ontology_ids": ontology_ids or [],
        }

        result = {
            "triples": [],
            "entity_contexts": [],
            "provenance_triples": [],
        }

        for resp in self.client._send_request_sync(
            f"extract-{kind}", self.flow_id, request,
            streaming_raw=True,
        ):
            if resp.get("error"):
                err = resp["error"]
                raise RuntimeError(
                    f"{err.get('type', 'error')}: {err.get('message', '')}"
                )
            resp_kind = resp.get("kind", "")
            if resp_kind == "triples":
                result["triples"].extend(resp.get("triples", []))
            elif resp_kind == "entity-contexts":
                result["entity_contexts"].extend(
                    resp.get("entity_contexts", [])
                )
            elif resp_kind == "provenance":
                result["provenance_triples"].extend(
                    resp.get("triples", [])
                )
            if resp.get("end_of_stream"):
                break

        return result

    def orchestrator_stream(
        self,
        goal: str,
        run_id: str = "",
        **kwargs: Any
    ) -> Iterator[Dict[str, Any]]:
        """Stream orchestrator results as they arrive.

        Yields raw response dicts, each with step-id, artifacts,
        and is-final.
        """
        request: Dict[str, Any] = {
            "goal": goal,
        }
        if run_id:
            request["run-id"] = run_id
        request.update(kwargs)

        for chunk in self.client._send_request_sync(
            "orchestrator", self.flow_id, request,
            streaming_raw=True,
        ):
            if isinstance(chunk, dict) and chunk.get("error"):
                err = chunk["error"]
                raise RuntimeError(
                    f"{err.get('type', 'error')}: "
                    f"{err.get('message', '')}"
                )
            yield chunk

    def orchestrator(
        self,
        goal: str,
        run_id: str = "",
        **kwargs: Any
    ) -> Dict[str, Any]:
        """Execute an orchestrated plan for a goal.

        Returns a dict with run-id, plan-id, and artifacts keyed
        by step-id.
        """
        result: Dict[str, Any] = {
            "run-id": "",
            "plan-id": "",
            "artifacts": {},
            "explain-events": [],
            "explain": [],
            "explain-detail": [],
        }

        for chunk in self.orchestrator_stream(
            goal, run_id=run_id, **kwargs,
        ):
            result["run-id"] = chunk.get("run-id", result["run-id"])
            result["plan-id"] = chunk.get("plan-id", result["plan-id"])

            step_id = chunk.get("step-id", "")
            artifacts = chunk.get("artifacts", {})
            if step_id and artifacts:
                if step_id not in result["artifacts"]:
                    result["artifacts"][step_id] = {}
                for port, art in artifacts.items():
                    existing = result["artifacts"][step_id].get(port)
                    if existing:
                        ea = existing.get("artifact", {})
                        na = art.get("artifact", {})
                        if "narrative" in ea and "narrative" in na:
                            ea["narrative"] += na["narrative"]
                            continue
                        if "text" in ea and "text" in na:
                            ea["text"] += na["text"]
                            continue
                    result["artifacts"][step_id][port] = art

            explain_events = chunk.get("explain-events", [])
            if explain_events:
                result["explain-events"].extend(explain_events)

            explain = chunk.get("explain", [])
            if explain:
                result["explain"].extend(explain)

            explain_detail = chunk.get("explain-detail", [])
            if explain_detail:
                result["explain-detail"].extend(explain_detail)

        return result
