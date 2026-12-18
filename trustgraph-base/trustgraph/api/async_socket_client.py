
import json
import base64
import asyncio
import websockets
from typing import Optional, Dict, Any, AsyncIterator, Union

from . types import AgentThought, AgentObservation, AgentAnswer, RAGChunk, TextCompletionResult, ImageToTextResult
from . exceptions import ProtocolException, raise_from_error_dict
from . socket_client import build_term


class AsyncSocketClient:
    """Asynchronous WebSocket client with persistent connection.

    Maintains a single websocket connection and multiplexes requests
    by ID, routing responses via a background reader task.

    Use as an async context manager for proper lifecycle management:

        async with AsyncSocketClient(url, timeout, token) as client:
            result = await client._send_request(...)

    Or call connect()/aclose() manually.
    """

    def __init__(
        self, url: str, timeout: int, token: Optional[str],
        workspace: str = "default",
    ):
        self.url = self._convert_to_ws_url(url)
        self.timeout = timeout
        self.token = token
        self.workspace = workspace
        self._workspace_explicit = workspace != "default"
        self._request_counter = 0
        self._socket = None
        self._connect_cm = None
        self._reader_task = None
        self._pending = {}  # request_id -> asyncio.Queue
        self._connected = False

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

    def _build_ws_url(self):
        # /api/v1/socket uses the first-frame auth protocol — the
        # token is sent as the first frame after connecting rather
        # than in the URL.  This avoids browser issues with 401 on
        # the WebSocket handshake and lets long-lived sockets
        # refresh credentials mid-session.
        return f"{self.url.rstrip('/')}/api/v1/socket"

    async def connect(self):
        """Establish the persistent websocket connection and run the
        first-frame auth handshake."""
        if self._connected:
            return

        ws_url = self._build_ws_url()
        self._connect_cm = websockets.connect(
            ws_url, ping_interval=20, ping_timeout=self.timeout
        )
        self._socket = await self._connect_cm.__aenter__()

        # First-frame auth: send {"type":"auth","token":"..."} and
        # wait for auth-ok / auth-failed.  Run before starting the
        # reader task so the response isn't consumed by the reader's
        # id-based routing.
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
            if not self._workspace_explicit:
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

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.aclose()

    async def _ensure_connected(self):
        """Lazily connect if not already connected."""
        if not self._connected:
            await self.connect()

    async def _reader(self):
        """Background task to read responses and route by request ID."""
        error = {
            "type": "connection-closed",
            "message": "Connection closed",
        }
        try:
            async for raw_message in self._socket:
                response = json.loads(raw_message)
                request_id = response.get("id")

                if request_id and request_id in self._pending:
                    await self._pending[request_id].put(response)
                # Ignore messages for unknown request IDs

        except websockets.exceptions.ConnectionClosed as e:
            error = {
                "type": "connection-closed",
                "message": f"Connection closed: {e}",
            }
        except Exception as e:
            error = {
                "type": "client-error",
                "message": str(e),
            }
        finally:
            self._connected = False
            for queue in self._pending.values():
                try:
                    queue.put_nowait({"error": error})
                except Exception:
                    pass

    def _next_request_id(self):
        self._request_counter += 1
        return f"req-{self._request_counter}"

    def flow(self, flow_id: str):
        """Get async flow instance for WebSocket operations"""
        return AsyncSocketFlowInstance(self, flow_id)

    async def _send_request(self, service: str, flow: Optional[str], request: Dict[str, Any]):
        """Send a request and wait for a single response."""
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

    async def _send_request_streaming(self, service: str, flow: Optional[str], request: Dict[str, Any]):
        """Send a request and yield streaming response chunks."""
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

                    chunk = self._parse_chunk(resp)
                    if chunk is not None:
                        yield chunk

                    if resp.get("end_of_session") or resp.get("end_of_dialog") or response.get("complete"):
                        break

        finally:
            self._pending.pop(request_id, None)

    async def _send_request_streaming_raw(self, service: str, flow: Optional[str], request: Dict[str, Any]):
        """Send a request and yield raw response dicts."""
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

    def _parse_chunk(self, resp: Dict[str, Any]):
        """Parse response chunk into appropriate type. Returns None for non-content messages."""
        message_type = resp.get("message_type")

        # Handle new GraphRAG message format with message_type
        if message_type in ("explain", "provenance"):
            return None

        if message_type == "thought":
            return AgentThought(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False)
            )
        elif message_type == "observation":
            return AgentObservation(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False)
            )
        elif message_type == "answer" or message_type == "final-answer":
            return AgentAnswer(
                content=resp.get("content", ""),
                end_of_message=resp.get("end_of_message", False),
                end_of_dialog=resp.get("end_of_dialog", False),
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

    async def aclose(self):
        """Close the persistent WebSocket connection cleanly."""
        # Wait for reader to finish (socket close will cause it to exit)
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


class AsyncSocketFlowInstance:
    """Asynchronous WebSocket flow instance"""

    def __init__(self, client: AsyncSocketClient, flow_id: str):
        self.client = client
        self.flow_id = flow_id

    async def agent(self, question: str, state: Optional[Dict[str, Any]] = None,
                    group: Optional[str] = None, history: Optional[list] = None,
                    streaming: bool = False, **kwargs) -> Union[Dict[str, Any], AsyncIterator]:
        """Agent with optional streaming"""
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

        if streaming:
            return self.client._send_request_streaming("agent", self.flow_id, request)
        else:
            return await self.client._send_request("agent", self.flow_id, request)

    async def text_completion(self, system: str, prompt: str, streaming: bool = False, **kwargs):
        """Text completion with optional streaming.

        Non-streaming: returns a TextCompletionResult with text and token counts.
        Streaming: returns an async iterator of RAGChunk (with token counts on the final chunk).
        """
        request = {
            "system": system,
            "prompt": prompt,
            "streaming": streaming
        }
        request.update(kwargs)

        if streaming:
            return self._text_completion_streaming(request)
        else:
            result = await self.client._send_request("text-completion", self.flow_id, request)
            return TextCompletionResult(
                text=result.get("response", ""),
                in_token=result.get("in_token"),
                out_token=result.get("out_token"),
                model=result.get("model"),
            )

    async def _text_completion_streaming(self, request):
        """Helper for streaming text completion. Yields RAGChunk objects."""
        async for chunk in self.client._send_request_streaming("text-completion", self.flow_id, request):
            if isinstance(chunk, RAGChunk):
                yield chunk

    async def image_to_text(self, image: bytes, mime_type: str,
                            prompt: Optional[str] = None,
                            system: Optional[str] = None,
                            **kwargs) -> ImageToTextResult:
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

        result = await self.client._send_request("image-to-text", self.flow_id, request)

        # Service errors arrive inside the response body
        if isinstance(result, dict) and result.get("error"):
            raise_from_error_dict(result["error"])

        return ImageToTextResult(
            text=result.get("description", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    async def graph_rag(self, query: str, collection: str,
                        max_subgraph_size: int = 1000, max_subgraph_count: int = 5,
                        max_entity_distance: int = 3, streaming: bool = False, **kwargs):
        """Graph RAG with optional streaming"""
        request = {
            "query": query,
            "collection": collection,
            "max-subgraph-size": max_subgraph_size,
            "max-subgraph-count": max_subgraph_count,
            "max-entity-distance": max_entity_distance,
            "streaming": streaming
        }
        request.update(kwargs)

        if streaming:
            return self._graph_rag_streaming(request)
        else:
            result = await self.client._send_request("graph-rag", self.flow_id, request)
            return result.get("response", "")

    async def _graph_rag_streaming(self, request):
        """Helper for streaming graph RAG"""
        async for chunk in self.client._send_request_streaming("graph-rag", self.flow_id, request):
            if hasattr(chunk, 'content'):
                yield chunk.content

    async def document_rag(self, query: str, collection: str,
                           doc_limit: int = 10, fetch_limit: int = 0,
                           streaming: bool = False, **kwargs):
        """Document RAG with optional streaming"""
        request = {
            "query": query,
            "collection": collection,
            "doc-limit": doc_limit,
            "fetch-limit": fetch_limit,
            "streaming": streaming
        }
        request.update(kwargs)

        if streaming:
            return self._document_rag_streaming(request)
        else:
            result = await self.client._send_request("document-rag", self.flow_id, request)
            return result.get("response", "")

    async def _document_rag_streaming(self, request):
        """Helper for streaming document RAG"""
        async for chunk in self.client._send_request_streaming("document-rag", self.flow_id, request):
            if hasattr(chunk, 'content'):
                yield chunk.content

    async def multihop_rag(
        self,
        query: str,
        collection: str = "default",
        doc_limit: int = 0,
        fetch_limit: int = 0,
        max_hops: int = 0,
        total_doc_limit: int = 0,
        streaming: bool = False,
    ):
        """Execute a MultiHop RAG query with optional streaming."""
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
            return self._multihop_rag_streaming(request)

        text_parts = []
        async for resp in self.client._send_request_streaming_raw(
            "multihop-rag", self.flow_id, request,
        ):
            if "error" in resp:
                raise_from_error_dict(resp["error"])
            msg_type = resp.get("message_type")
            if msg_type == "explain":
                continue
            if msg_type != "end" and resp.get("response") is not None:
                text_parts.append(resp["response"])
            if resp.get("end_of_session"):
                break
        return "".join(text_parts)

    async def _multihop_rag_streaming(self, request):
        """Helper for streaming MultiHop RAG with strict error propagation."""
        async for resp in self.client._send_request_streaming_raw(
            "multihop-rag", self.flow_id, request,
        ):
            if "error" in resp:
                raise_from_error_dict(resp["error"])
            if resp.get("message_type") in ("explain", "end"):
                if resp.get("end_of_session"):
                    break
                continue
            text = resp.get("response")
            if text is not None:
                yield text
            if resp.get("end_of_session"):
                break

    async def prompt(self, id: str, variables: Dict[str, str], streaming: bool = False, **kwargs):
        """Execute prompt with optional streaming"""
        request = {
            "id": id,
            "variables": variables,
            "streaming": streaming
        }
        request.update(kwargs)

        if streaming:
            return self._prompt_streaming(request)
        else:
            result = await self.client._send_request("prompt", self.flow_id, request)
            return result.get("response", "")

    async def _prompt_streaming(self, request):
        """Helper for streaming prompt"""
        async for chunk in self.client._send_request_streaming("prompt", self.flow_id, request):
            if hasattr(chunk, 'content'):
                yield chunk.content

    async def graph_embeddings_query(self, text: str, collection: str, limit: int = 10, **kwargs):
        """Query graph embeddings for semantic search"""
        emb_result = await self.embeddings(texts=[text])
        vector = emb_result.get("vectors", [[]])[0]

        request = {
            "vector": vector,
            "collection": collection,
            "limit": limit
        }
        request.update(kwargs)

        return await self.client._send_request("graph-embeddings", self.flow_id, request)

    async def embeddings(self, texts: list, **kwargs):
        """Generate text embeddings"""
        request = {"texts": texts}
        request.update(kwargs)

        return await self.client._send_request("embeddings", self.flow_id, request)

    async def rerank(self, queries: list, documents: list, limit: int = 10,
                     **kwargs):
        request = {
            "queries": queries,
            "documents": documents,
            "limit": limit,
        }
        request.update(kwargs)

        return await self.client._send_request(
            "reranker", self.flow_id, request,
        )

    async def triples_query(self, s=None, p=None, o=None, collection=None, limit=100, **kwargs):
        """Triple pattern query"""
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
        if collection is not None:
            request["collection"] = collection
        request.update(kwargs)

        return await self.client._send_request("triples", self.flow_id, request)

    async def rows_query(self, query: str, collection: str, variables: Optional[Dict] = None,
                         operation_name: Optional[str] = None, **kwargs):
        """GraphQL query against structured rows"""
        request = {
            "query": query,
            "collection": collection
        }
        if variables:
            request["variables"] = variables
        if operation_name:
            request["operationName"] = operation_name
        request.update(kwargs)

        return await self.client._send_request("rows", self.flow_id, request)

    async def mcp_tool(self, name: str, parameters: Dict[str, Any], **kwargs):
        """Execute MCP tool"""
        request = {
            "name": name,
            "parameters": parameters
        }
        request.update(kwargs)

        return await self.client._send_request("mcp-tool", self.flow_id, request)

    async def row_embeddings_query(
        self, text: str, schema_name: str,
        collection: str = "default", index_name: Optional[str] = None,
        limit: int = 10, **kwargs
    ):
        """Query row embeddings for semantic search on structured data"""
        emb_result = await self.embeddings(texts=[text])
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

        return await self.client._send_request("row-embeddings", self.flow_id, request)

    async def cloze(self, model: str, query: str, **kwargs) -> Dict[str, Any]:
        """Classify a query using a trained cloze model instance."""
        request = {
            "operation": "predict",
            "model": model,
            "query": query,
        }
        request.update(kwargs)

        return await self.client._send_request("cloze", self.flow_id, request)

    async def cloze_list_models(self, **kwargs) -> Dict[str, Any]:
        """List cloze model instances in the current workspace."""
        request = {
            "operation": "list-models",
        }
        request.update(kwargs)

        return await self.client._send_request("cloze", self.flow_id, request)

    async def decision_scoring(self, state: Dict[str, Any],
                               questions: Dict[str, Any], **kwargs) -> Dict[str, Any]:
        """Score decisions using a System 1 decision model."""
        request = {
            "state": state,
            "questions": questions,
        }
        request.update(kwargs)

        return await self.client._send_request("decision-scoring", self.flow_id, request)

    async def field_extraction(self, state: Dict[str, Any],
                               fields: Dict[str, Any], **kwargs) -> Dict[str, Any]:
        """Extract fields from text using a span-extraction model."""
        request = {
            "state": state,
            "fields": fields,
        }
        request.update(kwargs)

        return await self.client._send_request("field-extraction", self.flow_id, request)

    async def document_decode(self, document_id: str, mode: str = "page"):
        """Decode a document from the librarian into sections.

        Returns a list of section dicts with document_id, page,
        and section_type.
        """
        request = {
            "document_id": document_id,
            "mode": mode,
        }

        sections = []
        async for resp in self.client._send_request_streaming_raw(
            "document-decode", self.flow_id, request,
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

    async def chunk(self, document_id: str, chunk_size: int = 0,
                    chunk_overlap: int = 0):
        """Chunk a document from the librarian.

        Returns a list of chunk dicts with document_id, index,
        char_offset, and char_length.
        """
        request = {
            "document_id": document_id,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
        }

        chunks = []
        async for resp in self.client._send_request_streaming_raw(
            "chunker", self.flow_id, request,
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

    async def extract(self, kind: str, text: str, document_id: str = "",
                       ontology_ids: list[str] | None = None):
        """Run extraction (definitions, relationships, or ontology).

        Returns a dict with triples, entity_contexts, and
        provenance_triples lists.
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

        async for resp in self.client._send_request_streaming_raw(
            f"extract-{kind}", self.flow_id, request,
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
