"""
TrustGraph Flow Management

This module provides interfaces for managing and executing TrustGraph flows.
Flows are the primary execution units that provide access to various services
including LLM operations, RAG queries, knowledge graph management, and more.
"""

import json
import base64

from .. knowledge import hash, Uri, Literal, QuotedTriple
from .. schema import IRI, LITERAL, TRIPLE
from .. base.serialization import dataclass_to_dict
from . types import Triple, TextCompletionResult, ImageToTextResult
from . exceptions import ProtocolException


def _validate_non_negative_int(name: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def _validate_collection(value) -> str:
    if value is None:
        return "default"
    if not isinstance(value, str):
        raise ValueError("collection must be a string")
    return value.strip() or "default"


def build_multihop_rag_request(
    *,
    query: str,
    collection: str = "default",
    doc_limit: int = 0,
    fetch_limit: int = 0,
    max_hops: int = 0,
    total_doc_limit: int = 0,
    streaming: bool = False,
) -> dict:
    """Validate and build a MultiHop RAG wire request payload (Part 1)."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    collection = _validate_collection(collection)
    if not isinstance(streaming, bool):
        raise ValueError(f"streaming must be a boolean, got {streaming!r}")

    doc_limit = _validate_non_negative_int("doc_limit", doc_limit)
    fetch_limit = _validate_non_negative_int("fetch_limit", fetch_limit)
    max_hops = _validate_non_negative_int("max_hops", max_hops)
    if max_hops > 1:
        raise ValueError(
            f"max_hops={max_hops} is not supported yet: Part 1 implements "
            "single-hop retrieval only (max_hops must be 0 or 1)"
        )
    total_doc_limit = _validate_non_negative_int(
        "total_doc_limit", total_doc_limit,
    )

    return {
        "query": query,
        "collection": collection,
        "doc-limit": doc_limit,
        "fetch-limit": fetch_limit,
        "max-hops": max_hops,
        "total-doc-limit": total_doc_limit,
        "streaming": streaming,
    }


def to_value(x):
    """Convert wire format to Uri, Literal, or QuotedTriple."""
    if x.get("t") == IRI:
        return Uri(x.get("i", ""))
    elif x.get("t") == LITERAL:
        return Literal(x.get("v", ""))
    elif x.get("t") == TRIPLE:
        # Wire format uses "tr" key for nested triple dict
        triple_data = x.get("tr")
        if triple_data:
            return QuotedTriple(
                s=to_value(triple_data.get("s", {})),
                p=to_value(triple_data.get("p", {})),
                o=to_value(triple_data.get("o", {})),
            )
        return Literal("")
    # Fallback for any other type
    return Literal(x.get("v", x.get("i", "")))


def from_value(v):
    """Convert Uri, Literal, or QuotedTriple to wire format."""
    if isinstance(v, Uri):
        return {"t": IRI, "i": str(v)}
    elif isinstance(v, QuotedTriple):
        return {
            "t": TRIPLE,
            "tr": {
                "s": from_value(v.s),
                "p": from_value(v.p),
                "o": from_value(v.o),
            }
        }
    else:
        return {"t": LITERAL, "v": str(v)}

class Flow:
    """
    Flow management client for blueprint and flow instance operations.

    This class provides methods for managing flow blueprints (templates) and
    flow instances (running flows). Blueprints define the structure and
    parameters of flows, while instances represent active flows that can
    execute services.
    """

    def __init__(self, api):
        """
        Initialize Flow client.

        Args:
            api: Parent Api instance for making requests
        """
        self.api = api

    def request(self, path=None, request=None):
        """
        Make a flow-scoped API request.

        Args:
            path: Optional path suffix for flow endpoints
            request: Request payload dictionary

        Returns:
            dict: Response object

        Raises:
            RuntimeError: If request parameter is not specified
        """

        if request is None:
            raise RuntimeError("request must be specified")

        if path:
            return self.api.request(f"flow/{path}", request)
        else:
            return self.api.request(f"flow", request)

    def id(self, id="default"):
        """
        Get a FlowInstance for executing operations on a specific flow.

        Args:
            id: Flow identifier (default: "default")

        Returns:
            FlowInstance: Flow instance for service operations

        Example:
            ```python
            flow = api.flow().id("my-flow")
            response = flow.text_completion(
                system="You are helpful",
                prompt="Hello"
            )
            ```
        """
        return FlowInstance(api=self, id=id)

    def list_blueprints(self):
        """List blueprints in the current workspace."""

        input = {
            "operation": "list-blueprints",
            "workspace": self.api.workspace,
        }

        return self.request(request = input)["blueprint-names"]

    def get_blueprint(self, blueprint_name):
        """Get a flow blueprint definition by name."""

        input = {
            "operation": "get-blueprint",
            "workspace": self.api.workspace,
            "blueprint-name": blueprint_name,
        }

        return json.loads(self.request(request = input)["blueprint-definition"])

    def put_blueprint(self, blueprint_name, definition):
        """Create or update a flow blueprint."""

        input = {
            "operation": "put-blueprint",
            "workspace": self.api.workspace,
            "blueprint-name": blueprint_name,
            "blueprint-definition": json.dumps(definition),
        }

        self.request(request = input)

    def delete_blueprint(self, blueprint_name):
        """Delete a flow blueprint."""

        input = {
            "operation": "delete-blueprint",
            "workspace": self.api.workspace,
            "blueprint-name": blueprint_name,
        }

        self.request(request = input)

    def list(self):
        """List flow instances in the current workspace."""

        input = {
            "operation": "list-flows",
            "workspace": self.api.workspace,
        }

        return self.request(request = input)["flow-ids"]

    def get(self, id):
        """Get the definition of a flow instance."""

        input = {
            "operation": "get-flow",
            "workspace": self.api.workspace,
            "flow-id": id,
        }

        return json.loads(self.request(request = input)["flow"])

    def start(self, blueprint_name, id, description, parameters=None):
        """Start a new flow instance from a blueprint."""

        input = {
            "operation": "start-flow",
            "workspace": self.api.workspace,
            "flow-id": id,
            "blueprint-name": blueprint_name,
            "description": description,
        }

        if parameters:
            input["parameters"] = parameters

        self.request(request = input)

    def stop(self, id):
        """Stop a running flow instance."""

        input = {
            "operation": "stop-flow",
            "workspace": self.api.workspace,
            "flow-id": id,
        }

        self.request(request = input)

class FlowInstance:
    """
    Flow instance client for executing services on a specific flow.

    This class provides access to all TrustGraph services including:
    - Text completion and embeddings
    - Agent operations with state management
    - Graph and document RAG queries
    - Knowledge graph operations (triples, objects)
    - Document loading and processing
    - Natural language to GraphQL query conversion
    - Structured data analysis and schema detection
    - MCP tool execution
    - Prompt templating

    Services are accessed through a running flow instance identified by ID.
    """

    def __init__(self, api, id):
        """
        Initialize FlowInstance.

        Args:
            api: Parent Flow client
            id: Flow instance identifier
        """
        self.api = api
        self.id = id

    def request(self, path, request):
        """
        Make a service request on this flow instance.

        Args:
            path: Service path (e.g., "service/text-completion")
            request: Request payload dictionary

        Returns:
            dict: Service response
        """
        # Inject workspace so the gateway can route to the right
        # workspace's flow. If already present, keep the caller's value.
        if isinstance(request, dict) and "workspace" not in request:
            request = {
                "workspace": self.api.api.workspace,
                **request,
            }
        return self.api.request(path = f"{self.id}/{path}", request = request)

    def text_completion(self, system, prompt):
        """
        Execute text completion using the flow's LLM.

        Args:
            system: System prompt defining the assistant's behavior
            prompt: User prompt/question

        Returns:
            TextCompletionResult: Result with text, in_token, out_token, model

        Example:
            ```python
            flow = api.flow().id("default")
            result = flow.text_completion(
                system="You are a helpful assistant",
                prompt="What is quantum computing?"
            )
            print(result.text)
            print(f"Tokens: {result.in_token} in, {result.out_token} out")
            ```
        """

        # The input consists of system and prompt strings
        input = {
            "system": system,
            "prompt": prompt
        }

        result = self.request(
            "service/text-completion",
            input
        )

        return TextCompletionResult(
            text=result.get("response", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    def image_to_text(self, image, mime_type, prompt=None, system=None):
        """
        Describe an image using the flow's image-to-text service.

        Args:
            image: Image content as bytes
            mime_type: Image MIME type (e.g. "image/jpeg")
            prompt: Optional user prompt (backend default used if None)
            system: Optional system prompt

        Returns:
            ImageToTextResult: Result with text, in_token, out_token, model

        Example:
            ```python
            flow = api.flow().id("default")
            with open("photo.jpg", "rb") as f:
                result = flow.image_to_text(
                    image=f.read(),
                    mime_type="image/jpeg",
                )
            print(result.text)
            print(f"Tokens: {result.in_token} in, {result.out_token} out")
            ```
        """

        # The image rides the JSON wire format as base64 text
        input = {
            "image": base64.b64encode(image).decode("utf-8"),
            "mime_type": mime_type,
        }
        if prompt is not None:
            input["prompt"] = prompt
        if system is not None:
            input["system"] = system

        result = self.request(
            "service/image-to-text",
            input
        )

        return ImageToTextResult(
            text=result.get("description", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    def agent(self, question,state=None, group=None, history=None):
        """
        Execute an agent operation with reasoning and tool use capabilities.

        Agents can perform multi-step reasoning, use tools, and maintain conversation
        state across interactions. This is a synchronous non-streaming version.

        Args:
            question: User question or instruction
            state: Optional state dictionary for stateful conversations
            group: Optional group identifier for multi-user contexts
            history: Optional conversation history as list of message dicts

        Returns:
            str: Agent's final answer

        Example:
            ```python
            flow = api.flow().id("default")

            # Simple question
            answer = flow.agent(
                question="What is the capital of France?",
                )

            # With conversation history
            history = [
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "Hi! How can I help?"}
            ]
            answer = flow.agent(
                question="Tell me about Paris",history=history
            )
            ```
        """

        # The input consists of a question and optional context
        input = {
            "question": question,
        }
        
        # Only include state if it has a value
        if state is not None:
            input["state"] = state
            
        # Only include group if it has a value
        if group is not None:
            input["group"] = group
            
        # Always include history (empty list if None)
        input["history"] = history or []

        return self.request(
            "service/agent",
            input
        )["answer"]

    def graph_rag(
            self, query, collection="default",
            entity_limit=50, triple_limit=30, max_subgraph_size=150,
            max_path_length=2, edge_score_limit=30, edge_limit=25,
            max_reranker_input=350,
            user_context=None,
            grounding_seeds=None,
            graph_seeds=None,
            languages=None,
            traversal_instructions=None,
            graph=None,
            version=None,
    ):
        """
        Execute graph-based Retrieval-Augmented Generation (RAG) query.

        Graph RAG uses knowledge graph structure to find relevant context by
        traversing entity relationships, then generates a response using an LLM.

        Args:
            query: Natural language query
            collection: Collection identifier (default: "default")
            entity_limit: Maximum entities to retrieve (default: 50)
            triple_limit: Maximum triples per entity (default: 30)
            max_subgraph_size: Maximum total triples in subgraph (default: 150)
            max_path_length: Maximum traversal depth (default: 2)
            edge_score_limit: Max edges for semantic pre-filter (default: 50)
            edge_limit: Max edges after LLM scoring (default: 25)
            max_reranker_input: Max candidate edges sent to reranker per hop (default: 350)
            grounding_seeds: Optional list of concept strings to bypass LLM extraction
            graph_seeds: Optional list of entity IRIs as traversal starting points
            languages: Optional list of language tags to filter by
            traversal_instructions: Optional list of dicts with per-hop restrictions

        Returns:
            str: Generated response incorporating graph context

        Example:
            ```python
            flow = api.flow().id("default")
            response = flow.graph_rag(
                query="Tell me about Marie Curie's discoveries",
                collection="scientists",
                entity_limit=20,
                max_path_length=3
            )
            print(response)
            ```
        """

        # The input consists of a question
        input = {
            "query": query,
            "collection": collection,
            "entity-limit": entity_limit,
            "triple-limit": triple_limit,
            "max-subgraph-size": max_subgraph_size,
            "max-path-length": max_path_length,
            "edge-score-limit": edge_score_limit,
            "edge-limit": edge_limit,
            "max-reranker-input": max_reranker_input,
        }

        if user_context is not None:
            input["user-context"] = dataclass_to_dict(user_context)
        if grounding_seeds:
            input["grounding-seeds"] = grounding_seeds
        if graph_seeds:
            input["graph-seeds"] = graph_seeds
        if languages:
            input["languages"] = languages
        if traversal_instructions:
            input["traversal-instructions"] = traversal_instructions
        if graph is not None:
            input["graph"] = graph
        if version is not None:
            input["version"] = version

        result = self.request(
            "service/graph-rag",
            input
        )

        return TextCompletionResult(
            text=result.get("response", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
            sources=result.get("sources", []),
        )

    def graph_diff_rag(
            self, named_graph, v1, v2,
            query="What changed?",
            collection="default",
            triple_limit=0,
    ):
        input = {
            "query": query,
            "collection": collection,
            "named-graph": named_graph,
            "v1": v1,
            "v2": v2,
            "triple-limit": triple_limit,
        }

        result = self.request(
            "service/graph-diff-rag",
            input
        )

        return TextCompletionResult(
            text=result.get("response", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    def document_rag(
            self, query,collection="default",
            doc_limit=10, fetch_limit=0,
    ):
        """
        Execute document-based Retrieval-Augmented Generation (RAG) query.

        Document RAG uses vector embeddings to find relevant document chunks,
        then generates a response using an LLM with those chunks as context.

        Args:
            query: Natural language query
            collection: Collection identifier (default: "default")
            doc_limit: Document chunks selected into the prompt (default: 10)
            fetch_limit: Candidate chunks fetched from the vector store before
                reranking (default: 0 = derive from doc_limit)

        Returns:
            str: Generated response incorporating document context

        Example:
            ```python
            flow = api.flow().id("default")
            response = flow.document_rag(
                query="Summarize the key findings",collection="research-papers",
                doc_limit=5
            )
            print(response)
            ```
        """

        # The input consists of a question
        input = {
            "query": query,
            "collection": collection,
            "doc-limit": doc_limit,
            "fetch-limit": fetch_limit,
        }

        result = self.request(
            "service/document-rag",
            input
        )

        return TextCompletionResult(
            text=result.get("response", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    def multihop_rag(
            self,
            query,
            collection="default",
            doc_limit=0,
            fetch_limit=0,
            max_hops=0,
            total_doc_limit=0,
    ):
        """
        Execute a MultiHop RAG query (single-hop in Part 1).

        Optional numeric limits default to ``0`` to defer to the processor's
        configured defaults. Effective synthesis limit is
        ``min(doc_limit, total_doc_limit)``. In Part 1, ``max_hops`` must be
        ``0`` (use default ``1``) or ``1``; values ``> 1`` raise ``ValueError``.

        Args:
            query: Natural language query
            collection: Collection identifier (default: "default")
            doc_limit: Target chunks selected into the prompt (0 = processor default)
            fetch_limit: Candidate chunks fetched before reranking (0 = derive/default)
            max_hops: Maximum retrieval hops (0 or 1 in Part 1)
            total_doc_limit: Safety cap on total unique chunks (0 = processor default)

        Returns:
            TextCompletionResult: Result with text, in_token, out_token, model
        """
        payload = build_multihop_rag_request(
            query=query,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
            streaming=False,
        )

        result = self.request(
            "service/multihop-rag",
            payload,
        )

        return TextCompletionResult(
            text=result.get("response", ""),
            in_token=result.get("in_token"),
            out_token=result.get("out_token"),
            model=result.get("model"),
        )

    def embeddings(self, texts):
        """
        Generate vector embeddings for one or more texts.

        Converts texts into dense vector representations suitable for semantic
        search and similarity comparison.

        Args:
            texts: List of input texts to embed

        Returns:
            list[list[list[float]]]: Vector embeddings, one set per input text

        Example:
            ```python
            flow = api.flow().id("default")
            vectors = flow.embeddings(["quantum computing"])
            print(f"Embedding dimension: {len(vectors[0][0])}")
            ```
        """

        input = {
            "texts": texts
        }

        return self.request(
            "service/embeddings",
            input
        )["vectors"]

    def _embed_single(self, text: str):
        """Embed a single text string and return its first vector."""
        emb_result = self.embeddings(texts=[text])
        if isinstance(emb_result, dict):
            vectors = emb_result.get("vectors", [])
        else:
            vectors = emb_result
        return vectors[0] if vectors else []

    def rerank(self, queries, documents, limit=10):

        input = {
            "queries": queries,
            "documents": documents,
            "limit": limit,
        }

        return self.request(
            "service/reranker",
            input
        )

    def graph_embeddings_query(
        self, text, collection, limit=10,
        rdf_type=None, attributes=None,
    ):
        """
        Query knowledge graph entities using semantic similarity.

        Finds entities in the knowledge graph whose descriptions are semantically
        similar to the input text, using vector embeddings.

        Args:
            text: Query text for semantic search
            collection: Collection identifier
            limit: Maximum number of results (default: 10)
            rdf_type: Optional RDF type IRI to filter results
            attributes: Optional dict of key-value attributes to filter results

        Returns:
            dict: Query results with similar entities

        Example:
            ```python
            flow = api.flow().id("default")
            results = flow.graph_embeddings_query(
                text="physicist who discovered radioactivity",collection="scientists",
                limit=5
            )
            # results contains {"entities": [{"entity": {...}, "score": 0.95}, ...]}
            ```
        """

        # First convert text to embedding vector
        vector = self._embed_single(text)

        # Query graph embeddings for semantic search
        input = {
            "vector": vector,
            "collection": collection,
            "limit": limit
        }

        if rdf_type:
            input["rdf_type"] = rdf_type
        if attributes:
            input["attributes"] = attributes

        return self.request(
            "service/graph-embeddings",
            input
        )

    def document_embeddings_query(
        self, text, collection, limit=10, attributes=None,
    ):
        """
        Query document chunks using semantic similarity.

        Finds document chunks whose content is semantically similar to the
        input text, using vector embeddings.

        Args:
            text: Query text for semantic search
            collection: Collection identifier
            limit: Maximum number of results (default: 10)
            attributes: Optional dict of key-value attributes to filter results

        Returns:
            dict: Query results with chunks containing chunk_id and score

        Example:
            ```python
            flow = api.flow().id("default")
            results = flow.document_embeddings_query(
                text="machine learning algorithms",collection="research-papers",
                limit=5
            )
            # results contains {"chunks": [{"chunk_id": "doc1/p0/c0", "score": 0.95}, ...]}
            ```
        """

        # First convert text to embedding vector
        vector = self._embed_single(text)

        # Query document embeddings for semantic search
        input = {
            "vector": vector,
            "collection": collection,
            "limit": limit
        }

        if attributes:
            input["attributes"] = attributes

        return self.request(
            "service/document-embeddings",
            input
        )

    def prompt(self, id, variables):
        """
        Execute a prompt template with variable substitution.

        Prompt templates allow reusable prompt patterns with dynamic variable
        substitution, useful for consistent prompt engineering.

        Args:
            id: Prompt template identifier
            variables: Dictionary of variable name to value mappings

        Returns:
            str or dict: Rendered prompt result (text or structured object)

        Raises:
            ProtocolException: If response format is invalid

        Example:
            ```python
            flow = api.flow().id("default")

            # Text template
            result = flow.prompt(
                id="summarize-template",
                variables={"topic": "quantum computing", "length": "brief"}
            )

            # Structured template
            result = flow.prompt(
                id="extract-entities",
                variables={"text": "Marie Curie won Nobel Prizes"}
            )
            ```
        """

        input = {
            "id": id,
            "variables": variables
        }

        object = self.request(
            "service/prompt",
            input
        )

        if "text" in object:
            return object["text"]

        if "object" in object:
            try:
                return json.loads(object["object"])
            except Exception as e:
                raise ProtocolException(
                    "Returned object not well-formed JSON"
                )

        raise ProtocolException("Response not formatted correctly")

    def mcp_tool(self, name, parameters={}):
        """
        Execute a Model Context Protocol (MCP) tool.

        MCP tools provide extensible functionality for agents and workflows,
        allowing integration with external systems and services.

        Args:
            name: Tool name/identifier
            parameters: Tool parameters dictionary (default: {})

        Returns:
            str or dict: Tool execution result

        Raises:
            ProtocolException: If response format is invalid

        Example:
            ```python
            flow = api.flow().id("default")

            # Execute a tool
            result = flow.mcp_tool(
                name="search-web",
                parameters={"query": "latest AI news", "limit": 5}
            )
            ```
        """

        # The input consists of name and parameters
        input = {
            "name": name,
            "parameters": parameters,
        }

        object = self.request(
            "service/mcp-tool",
            input
        )

        if "text" in object:
            return object["text"]

        if "object" in object:
            try:
                return object["object"]
            except Exception as e:
                raise ProtocolException(
                    "Returned object not well-formed JSON"
                )

        raise ProtocolException("Response not formatted correctly")

    def triples_query(
            self, s=None, p=None, o=None, g=None,
            collection=None, limit=10000,
            user_context=None,
    ):
        """
        Query knowledge graph triples using pattern matching.

        Searches for RDF triples matching the given subject, predicate, and/or
        object patterns. Unspecified parameters act as wildcards.

        Args:
            s: Subject URI as Uri or string (optional, None for wildcard)
            p: Predicate URI as Uri or string (optional, None for wildcard)
            o: Object as Uri, Literal, or string (optional, None for wildcard)
            g: Named graph identifier (None for default graph, "*" for all)
            collection: Collection identifier (optional)
            limit: Maximum results to return (default: 10000)

        Returns:
            list[Triple]: List of matching Triple objects

        Raises:
            RuntimeError: If a query term has an unsupported type

        Example:
            ```python
            from trustgraph.knowledge import Uri, Literal

            flow = api.flow().id("default")

            # Find all triples about a specific subject
            triples = flow.triples_query(
                s=Uri("http://example.org/person/marie-curie"),collection="scientists"
            )

            # Find all instances of a specific relationship
            triples = flow.triples_query(
                p=Uri("http://example.org/ontology/discovered"),
                limit=100
            )
            ```
        """

        input = {
            "limit": limit
        }
        if collection:
            input["collection"] = collection

        if s:
            if isinstance(s, str) and not isinstance(s, (Uri, Literal)):
                s = Uri(s)
            if not isinstance(s, Uri):
                raise RuntimeError("s must be Uri or str")
            input["s"] = from_value(s)

        if p:
            if isinstance(p, str) and not isinstance(p, (Uri, Literal)):
                p = Uri(p)
            if not isinstance(p, Uri):
                raise RuntimeError("p must be Uri or str")
            input["p"] = from_value(p)

        if o:
            if isinstance(o, str) and not isinstance(o, (Uri, Literal)):
                if o.startswith("<") and o.endswith(">"):
                    o = Uri(o[1:-1])
                elif o.startswith(("http://", "https://", "urn:")):
                    o = Uri(o)
                else:
                    o = Literal(o)
            if not isinstance(o, Uri) and not isinstance(o, Literal):
                raise RuntimeError("o must be Uri, Literal, or str")
            input["o"] = from_value(o)

        if g is not None:
            input["g"] = g

        if user_context is not None:
            input["user-context"] = dataclass_to_dict(user_context)

        object = self.request(
            "service/triples",
            input
        )

        return [
            Triple(
                s=to_value(t["s"]),
                p=to_value(t["p"]),
                o=to_value(t["o"])
            )
            for t in object["triples"]
        ]

    def load_document(
            self, document, id=None, metadata=None,
            collection=None,
    ):
        """
        Load a binary document for processing.

        Uploads a document (PDF, DOCX, images, etc.) for extraction and
        processing through the flow's document pipeline.

        Args:
            document: Document content as bytes
            id: Optional document identifier (auto-generated if None)
            metadata: Optional metadata (list of Triples or object with emit method)
            collection: Collection identifier (optional)

        Returns:
            dict: Processing response

        Raises:
            RuntimeError: If metadata is provided without id

        Example:
            ```python
            flow = api.flow().id("default")

            # Load a PDF document
            with open("research.pdf", "rb") as f:
                result = flow.load_document(
                    document=f.read(),
                    id="research-001",collection="papers"
                )
            ```
        """

        if id is None:

            if metadata is not None:

                # Situation makes no sense.  What can the metadata possibly
                # mean if the caller doesn't know the document ID.
                # Metadata should relate to the document by ID
                raise RuntimeError("Can't specify metadata without id")

            id = hash(document)

        triples = []

        def emit(t):
            triples.append(t)

        if metadata:
            metadata.emit(
                lambda t: triples.append({
                    "s": from_value(t["s"]),
                    "p": from_value(t["p"]),
                    "o": from_value(t["o"]),
                })
            )

        input = {
            "id": id,
            "metadata": triples,
            "data": base64.b64encode(document).decode("utf-8"),
        }
        if collection:
            input["collection"] = collection

        return self.request(
            "service/document-load",
            input
        )

    def load_text(
            self, text, id=None, metadata=None, charset="utf-8",
            collection=None,
    ):
        """
        Load text content for processing.

        Uploads text content for extraction and processing through the flow's
        text pipeline.

        Args:
            text: Text content as bytes
            id: Optional document identifier (auto-generated if None)
            metadata: Optional metadata (list of Triples or object with emit method)
            charset: Character encoding (default: "utf-8")
            collection: Collection identifier (optional)

        Returns:
            dict: Processing response

        Raises:
            RuntimeError: If metadata is provided without id

        Example:
            ```python
            flow = api.flow().id("default")

            # Load text content
            text_content = b"This is the document content..."
            result = flow.load_text(
                text=text_content,
                id="text-001",
                charset="utf-8",collection="documents"
            )
            ```
        """

        if id is None:

            if metadata is not None:

                # Situation makes no sense.  What can the metadata possibly
                # mean if the caller doesn't know the document ID.
                # Metadata should relate to the document by ID
                raise RuntimeError("Can't specify metadata without id")

            id = hash(text)

        triples = []

        if metadata:
            metadata.emit(
                lambda t: triples.append({
                    "s": from_value(t["s"]),
                    "p": from_value(t["p"]),
                    "o": from_value(t["o"]),
                })
            )

        input = {
            "id": id,
            "metadata": triples,
            "charset": charset,
            "text": base64.b64encode(text).decode("utf-8"),
        }
        if collection:
            input["collection"] = collection

        return self.request(
            "service/text-load",
            input
        )

    def rows_query(
            self, query,collection="default",
            variables=None, operation_name=None
    ):
        """
        Execute a GraphQL query against structured rows in the knowledge graph.

        Queries structured data using GraphQL syntax, allowing complex queries
        with filtering, aggregation, and relationship traversal.

        Args:
            query: GraphQL query string
            collection: Collection identifier (default: "default")
            variables: Optional query variables dictionary
            operation_name: Optional operation name for multi-operation documents

        Returns:
            dict: GraphQL response with 'data', 'errors', and/or 'extensions' fields

        Raises:
            ProtocolException: If system-level error occurs

        Example:
            ```python
            flow = api.flow().id("default")

            # Simple query
            query = '''
            {
              scientists(limit: 10) {
                name
                field
                discoveries
              }
            }
            '''
            result = flow.rows_query(
                query=query,collection="scientists"
            )

            # Query with variables
            query = '''
            query GetScientist($name: String!) {
              scientists(name: $name) {
                name
                nobelPrizes
              }
            }
            '''
            result = flow.rows_query(
                query=query,
                variables={"name": "Marie Curie"}
            )
            ```
        """

        # The input consists of a GraphQL query and optional variables
        input = {
            "query": query,
            "collection": collection,
        }

        if variables:
            input["variables"] = variables

        if operation_name:
            input["operation_name"] = operation_name

        response = self.request(
            "service/rows",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        # Return the GraphQL response structure
        result = {}
        
        if "data" in response:
            result["data"] = response["data"]
            
        if "errors" in response and response["errors"]:
            result["errors"] = response["errors"]
            
        if "extensions" in response and response["extensions"]:
            result["extensions"] = response["extensions"]
            
        return result

    def sparql_query(
            self, query,collection="default",
            limit=10000,
            user_context=None,
    ):
        """
        Execute a SPARQL query against the knowledge graph.

        Args:
            query: SPARQL 1.1 query string
            collection: Collection identifier (default: "default")
            limit: Safety limit on results (default: 10000)

        Returns:
            dict with query results. Structure depends on query type:
            - SELECT: {"query-type": "select", "variables": [...], "bindings": [...]}
            - ASK: {"query-type": "ask", "ask-result": bool}
            - CONSTRUCT/DESCRIBE: {"query-type": "construct", "triples": [...]}

        Raises:
            ProtocolException: If an error occurs
        """

        input = {
            "query": query,
            "collection": collection,
            "limit": limit,
        }

        if user_context is not None:
            input["user-context"] = dataclass_to_dict(user_context)

        response = self.request("service/sparql", input)

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def nlp_query(self, question, max_results=100):
        """
        Convert a natural language question to a GraphQL query.
        
        Args:
            question: Natural language question
            max_results: Maximum number of results to return (default: 100)
            
        Returns:
            dict with graphql_query, variables, detected_schemas, confidence
        """
        
        input = {
            "question": question,
            "max_results": max_results
        }
        
        response = self.request(
            "service/nlp-query",
            input
        )
        
        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")
        
        return response

    def structured_query(self, question,collection="default"):
        """
        Execute a natural language question against structured data.
        Combines NLP query conversion and GraphQL execution.
        
        Args:
            question: Natural language question
            collection: Data collection identifier (default: "default")
            
        Returns:
            dict with data and optional errors
        """
        
        input = {
            "question": question,
            "collection": collection
        }
        
        response = self.request(
            "service/structured-query",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def detect_type(self, sample):
        """
        Detect the data type of a structured data sample.

        Args:
            sample: Data sample to analyze (string content)

        Returns:
            dict with detected_type, confidence, and optional metadata
        """

        input = {
            "operation": "detect-type",
            "sample": sample
        }

        response = self.request(
            "service/structured-diag",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response["detected-type"]

    def generate_descriptor(self, sample, data_type, schema_name, options=None):
        """
        Generate a descriptor for structured data mapping to a specific schema.

        Args:
            sample: Data sample to analyze (string content)
            data_type: Data type (csv, json, xml)
            schema_name: Target schema name for descriptor generation
            options: Optional parameters (e.g., delimiter for CSV)

        Returns:
            dict with descriptor and metadata
        """

        input = {
            "operation": "generate-descriptor",
            "sample": sample,
            "type": data_type,
            "schema-name": schema_name
        }

        if options:
            input["options"] = options

        response = self.request(
            "service/structured-diag",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response["descriptor"]

    def diagnose_data(self, sample, schema_name=None, options=None):
        """
        Perform combined data diagnosis: detect type and generate descriptor.

        Args:
            sample: Data sample to analyze (string content)
            schema_name: Optional target schema name for descriptor generation
            options: Optional parameters (e.g., delimiter for CSV)

        Returns:
            dict with detected_type, confidence, descriptor, and metadata
        """

        input = {
            "operation": "diagnose",
            "sample": sample
        }

        if schema_name:
            input["schema-name"] = schema_name

        if options:
            input["options"] = options

        response = self.request(
            "service/structured-diag",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def schema_selection(self, sample, options=None):
        """
        Select matching schemas for a data sample using prompt analysis.

        Args:
            sample: Data sample to analyze (string content)
            options: Optional parameters

        Returns:
            dict with schema_matches array and metadata
        """

        input = {
            "operation": "schema-selection",
            "sample": sample
        }

        if options:
            input["options"] = options

        response = self.request(
            "service/structured-diag",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response["schema-matches"]

    def row_embeddings_query(
            self, text, schema_name, collection="default",
            index_name=None, attributes=None, limit=10,
    ):
        """
        Query row data using semantic similarity on indexed fields.

        Finds rows whose indexed field values are semantically similar to the
        input text, using vector embeddings. This enables fuzzy/semantic matching
        on structured data.

        Args:
            text: Query text for semantic search
            schema_name: Schema name to search within
            collection: Collection identifier (default: "default")
            index_name: Optional index name to filter search to specific index
            attributes: Optional dict of key-value attributes to filter results
            limit: Maximum number of results (default: 10)

        Returns:
            dict: Query results with matches containing index_name, index_value,
                  text, and score

        Example:
            ```python
            flow = api.flow().id("default")

            # Search for customers by name similarity
            results = flow.row_embeddings_query(
                text="John Smith",
                schema_name="customers", collection="sales",
                limit=5
            )

            # Filter to specific index
            results = flow.row_embeddings_query(
                text="machine learning engineer",
                schema_name="employees",
                index_name="job_title",
                limit=10
            )
            ```
        """

        # First convert text to embedding vector
        vector = self._embed_single(text)

        # Query row embeddings for semantic search
        input = {
            "vector": vector,
            "schema_name": schema_name,
            "collection": collection,
            "limit": limit
        }

        if index_name:
            input["index_name"] = index_name
        if attributes:
            input["attributes"] = attributes

        response = self.request(
            "service/row-embeddings",
            input
        )

        # Check for system-level error
        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def cloze(self, model, query):
        """
        Classify a query using a trained cloze model instance.

        Args:
            model: Name of the trained model instance
            query: Text to classify

        Returns:
            dict: Response with 'label' and 'confidence' keys

        Example:
            ```python
            flow = api.flow().id("default")
            result = flow.cloze(
                model="tool-router",
                query="What is the weather in Paris?"
            )
            print(f"{result['label']} ({result['confidence']:.1%})")
            ```
        """

        input = {
            "operation": "predict",
            "model": model,
            "query": query,
        }

        response = self.request(
            "service/cloze",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def cloze_list_models(self):
        """
        List cloze model instances in the current workspace.

        Returns:
            list[dict]: List of model info dicts with name, state,
                labels, accuracy, train_size, test_size
        """

        input = {
            "operation": "list-models",
        }

        response = self.request(
            "service/cloze",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response.get("models", [])

    def decision_scoring(self, state, questions):
        """
        Score decisions using a System 1 decision model.

        Args:
            state: Dict of state variables describing the current context
            questions: Dict of question specifications (choice/score/noul)

        Returns:
            dict: Response with 'answers' and 'model' keys

        Example:
            ```python
            flow = api.flow().id("default")
            result = flow.decision_scoring(
                state={"category": "billing", "message": "I was overcharged"},
                questions={
                    "department": {
                        "type": "choice",
                        "options": ["sales", "support", "billing"]
                    }
                }
            )
            print(result["answers"])
            ```
        """

        input = {
            "state": state,
            "questions": questions,
        }

        response = self.request(
            "service/decision-scoring",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def field_extraction(self, state, fields):
        """
        Extract fields from text using a span-extraction model.

        Args:
            state: Input text or dict of state data to extract from
            fields: Dict mapping field names to instruction strings

        Returns:
            dict: Response with 'answers' and 'model' keys
        """

        input = {
            "state": state,
            "fields": fields,
        }

        response = self.request(
            "service/field-extraction",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def ontology_subset(self, text, top_k=10, similarity_threshold=0.3,
                         ontology_ids=None):
        """
        Select relevant ontology subset for the given text.

        Args:
            text: Text to match against ontology elements
            top_k: Number of top elements to retrieve (default: 10)
            similarity_threshold: Minimum similarity (default: 0.3)
            ontology_ids: Optional list of ontology IDs to restrict to

        Returns:
            dict with ontology-id, classes, object-properties,
            datatype-properties, namespace
        """

        input = {
            "operation": "subset",
            "text": text,
            "top-k": top_k,
            "similarity-threshold": similarity_threshold,
            "ontology-ids": ontology_ids or [],
        }

        response = self.request(
            "service/ontology",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def ontology_list(self):
        """
        List loaded ontologies and their status.

        Returns:
            list[dict]: List of ontology info dicts with ontology-id,
            state, classes-total, properties-total, elements-embedded
        """

        input = {
            "operation": "list",
        }

        response = self.request(
            "service/ontology",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response.get("ontologies", [])

    def nl_to_sparql(self, question, collection="default", limit=10):
        """
        Translate a natural language question to a SPARQL query.

        Args:
            question: Natural language question
            collection: Collection identifier (default: "default")
            limit: Result limit hint for the generated query (default: 10)

        Returns:
            dict with sparql, resolved-entities
        """

        input = {
            "question": question,
            "collection": collection,
            "limit": limit,
        }

        response = self.request(
            "service/nl-sparql",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

    def sparql_nl_query(self, question, collection="default", limit=10):
        """
        Answer a natural language question via SPARQL.

        Chains NL-to-SPARQL translation with SPARQL execution.

        Args:
            question: Natural language question
            collection: Collection identifier (default: "default")
            limit: Result limit hint (default: 10)

        Returns:
            dict with sparql, resolved-entities, query-type,
            variables, bindings, ask-result
        """

        input = {
            "question": question,
            "collection": collection,
            "limit": limit,
        }

        response = self.request(
            "service/sparql-nl-query",
            input
        )

        if "error" in response and response["error"]:
            error_type = response["error"].get("type", "unknown")
            error_message = response["error"].get("message", "Unknown error")
            raise ProtocolException(f"{error_type}: {error_message}")

        return response

