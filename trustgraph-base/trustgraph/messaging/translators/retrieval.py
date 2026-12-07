from typing import Dict, Any, List, Tuple
from ...schema import GraphDiffRagQuery, GraphDiffRagResponse
from ...schema import (
    DocumentRagQuery, DocumentRagResponse,
    MultiHopRagQuery, MultiHopRagResponse,
    GraphRagQuery, GraphRagResponse,
)
from ...schema import TraversalStep, UserContext
from ...base.serialization import dict_to_dataclass, dataclass_to_dict
from .base import MessageTranslator
from .primitives import TripleTranslator


class DocumentRagRequestTranslator(MessageTranslator):
    """Translator for DocumentRagQuery schema objects"""

    def decode(self, data: Dict[str, Any]) -> DocumentRagQuery:
        return DocumentRagQuery(
            query=data["query"],
            collection=data.get("collection", "default"),
            doc_limit=int(data.get("doc-limit", 20)),
            fetch_limit=int(data.get("fetch-limit", 0)),
            streaming=data.get("streaming", False)
        )

    def encode(self, obj: DocumentRagQuery) -> Dict[str, Any]:
        return {
            "query": obj.query,
            "collection": obj.collection,
            "doc-limit": obj.doc_limit,
            "fetch-limit": obj.fetch_limit,
            "streaming": getattr(obj, "streaming", False)
        }


class DocumentRagResponseTranslator(MessageTranslator):
    """Translator for DocumentRagResponse schema objects"""

    def __init__(self):
        self.triple_translator = TripleTranslator()

    def decode(self, data: Dict[str, Any]) -> DocumentRagResponse:
        raise NotImplementedError("Response translation to Pulsar not typically needed")

    def encode(self, obj: DocumentRagResponse) -> Dict[str, Any]:
        result = {}

        # Include message_type for distinguishing chunk vs explain messages
        message_type = getattr(obj, "message_type", "")
        if message_type:
            result["message_type"] = message_type

        # Include response content for chunk messages
        if obj.response is not None:
            result["response"] = obj.response

        # Include explain_id for explain messages
        explain_id = getattr(obj, "explain_id", None)
        if explain_id:
            result["explain_id"] = explain_id

        # Include explain_graph for explain messages (named graph filter)
        explain_graph = getattr(obj, "explain_graph", None)
        if explain_graph is not None:
            result["explain_graph"] = explain_graph

        # Include explain_triples for explain messages
        explain_triples = getattr(obj, "explain_triples", [])
        if explain_triples:
            result["explain_triples"] = [
                self.triple_translator.encode(t) for t in explain_triples
            ]

        # Include end_of_stream flag (LLM stream complete)
        result["end_of_stream"] = getattr(obj, "end_of_stream", False)

        # Include end_of_session flag (entire session complete)
        result["end_of_session"] = getattr(obj, "end_of_session", False)

        # Always include error if present
        if hasattr(obj, 'error') and obj.error and obj.error.message:
            result["error"] = {"message": obj.error.message, "type": obj.error.type}

        if obj.in_token is not None:
            result["in_token"] = obj.in_token
        if obj.out_token is not None:
            result["out_token"] = obj.out_token
        if obj.model is not None:
            result["model"] = obj.model

        return result

    def encode_with_completion(self, obj: DocumentRagResponse) -> Tuple[Dict[str, Any], bool]:
        """Returns (response_dict, is_final)"""
        # Session is complete when end_of_session is True
        is_final = getattr(obj, 'end_of_session', False)
        return self.encode(obj), is_final


def _decode_non_negative_int(data: Dict[str, Any], key: str, default: int = 0) -> int:
    raw = data.get(key, default)
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"{key} must be an integer >= 0, got {raw!r}")
    return raw


class MultiHopRagRequestTranslator(MessageTranslator):
    """Translator for MultiHopRagQuery schema objects"""

    def decode(self, data: Dict[str, Any]) -> MultiHopRagQuery:
        if not isinstance(data, dict):
            raise ValueError("Request payload must be a JSON object")

        query = data.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")

        collection = data.get("collection")
        if collection is None:
            collection = "default"
        elif not isinstance(collection, str):
            raise ValueError("collection must be a string")
        else:
            collection = collection.strip() or "default"

        streaming = data.get("streaming", False)
        if not isinstance(streaming, bool):
            raise ValueError(f"streaming must be a boolean, got {streaming!r}")

        max_hops = _decode_non_negative_int(data, "max-hops", 0)
        if max_hops > 1:
            raise ValueError(
                f"max-hops={max_hops} is not supported yet: Part 1 implements "
                "single-hop retrieval only (max-hops must be 0 or 1)"
            )

        return MultiHopRagQuery(
            query=query,
            collection=collection,
            doc_limit=_decode_non_negative_int(data, "doc-limit", 0),
            fetch_limit=_decode_non_negative_int(data, "fetch-limit", 0),
            max_hops=max_hops,
            total_doc_limit=_decode_non_negative_int(data, "total-doc-limit", 0),
            streaming=streaming,
        )

    def encode(self, obj: MultiHopRagQuery) -> Dict[str, Any]:
        return {
            "query": obj.query,
            "collection": obj.collection,
            "doc-limit": obj.doc_limit,
            "fetch-limit": obj.fetch_limit,
            "max-hops": obj.max_hops,
            "total-doc-limit": obj.total_doc_limit,
            "streaming": getattr(obj, "streaming", False),
        }


class MultiHopRagResponseTranslator(MessageTranslator):
    """Translator for MultiHopRagResponse schema objects"""

    def __init__(self):
        self.triple_translator = TripleTranslator()

    def decode(self, data: Dict[str, Any]) -> MultiHopRagResponse:
        raise NotImplementedError("Response translation to Pulsar not typically needed")

    def encode(self, obj: MultiHopRagResponse) -> Dict[str, Any]:
        result: Dict[str, Any] = {}

        message_type = getattr(obj, "message_type", "")
        if message_type:
            result["message_type"] = message_type

        if obj.response is not None:
            result["response"] = obj.response

        explain_id = getattr(obj, "explain_id", None)
        if explain_id:
            result["explain_id"] = explain_id

        explain_graph = getattr(obj, "explain_graph", None)
        if explain_graph is not None:
            result["explain_graph"] = explain_graph

        explain_triples = getattr(obj, "explain_triples", [])
        if explain_triples:
            result["explain_triples"] = [
                self.triple_translator.encode(t) for t in explain_triples
            ]

        result["end_of_stream"] = getattr(obj, "end_of_stream", False)
        result["end_of_session"] = getattr(obj, "end_of_session", False)

        if hasattr(obj, "error") and obj.error:
            err_type = obj.error.type or "multihop-rag-error"
            err_msg = obj.error.message or err_type
            result["error"] = {"message": err_msg, "type": err_type}

        if obj.in_token is not None:
            result["in_token"] = obj.in_token
        if obj.out_token is not None:
            result["out_token"] = obj.out_token
        if obj.model is not None:
            result["model"] = obj.model

        return result

    def encode_with_completion(
        self, obj: MultiHopRagResponse
    ) -> Tuple[Dict[str, Any], bool]:
        """Returns (response_dict, is_final)"""
        is_final = bool(
            getattr(obj, "end_of_session", False)
            or getattr(obj, "error", None) is not None
        )
        return self.encode(obj), is_final


class GraphRagRequestTranslator(MessageTranslator):
    """Translator for GraphRagQuery schema objects"""

    @staticmethod
    def _decode_traversal_instructions(
        data: List[Dict[str, Any]],
    ) -> list[TraversalStep]:
        steps = []
        for item in data:
            steps.append(TraversalStep(
                types=item.get("types", []),
                relationships=item.get("relationships", []),
                graphs=item.get("graphs", []),
            ))
        return steps

    @staticmethod
    def _encode_traversal_instructions(
        steps: list[TraversalStep],
    ) -> List[Dict[str, Any]]:
        result = []
        for step in steps:
            item: Dict[str, Any] = {}
            if step.types:
                item["types"] = step.types
            if step.relationships:
                item["relationships"] = step.relationships
            if step.graphs:
                item["graphs"] = step.graphs
            result.append(item)
        return result

    def decode(self, data: Dict[str, Any]) -> GraphRagQuery:
        uc = data.get("user-context")
        raw_ti = data.get("traversal-instructions", [])
        return GraphRagQuery(
            query=data["query"],
            collection=data.get("collection", "default"),
            entity_limit=int(data.get("entity-limit", 50)),
            triple_limit=int(data.get("triple-limit", 30)),
            max_subgraph_size=int(data.get("max-subgraph-size", 1000)),
            max_path_length=int(data.get("max-path-length", 2)),
            edge_score_limit=int(data.get("edge-score-limit", 30)),
            edge_limit=int(data.get("edge-limit", 25)),
            max_reranker_input=int(data.get("max-reranker-input", 350)),
            streaming=data.get("streaming", False),
            user_context=dict_to_dataclass(uc, UserContext) if uc else None,
            grounding_seeds=data.get("grounding-seeds", []),
            graph_seeds=data.get("graph-seeds", []),
            languages=data.get("languages", []),
            traversal_instructions=self._decode_traversal_instructions(raw_ti),
            graph=data.get("graph", None),
            version=data.get("version", None),
        )

    def encode(self, obj: GraphRagQuery) -> Dict[str, Any]:
        result = {
            "query": obj.query,
            "collection": obj.collection,
            "entity-limit": obj.entity_limit,
            "triple-limit": obj.triple_limit,
            "max-subgraph-size": obj.max_subgraph_size,
            "max-path-length": obj.max_path_length,
            "edge-score-limit": obj.edge_score_limit,
            "edge-limit": obj.edge_limit,
            "max-reranker-input": obj.max_reranker_input,
            "streaming": getattr(obj, "streaming", False),
        }
        if obj.user_context is not None:
            result["user-context"] = dataclass_to_dict(obj.user_context)
        if obj.grounding_seeds:
            result["grounding-seeds"] = obj.grounding_seeds
        if obj.graph_seeds:
            result["graph-seeds"] = obj.graph_seeds
        if obj.languages:
            result["languages"] = obj.languages
        if obj.traversal_instructions:
            result["traversal-instructions"] = self._encode_traversal_instructions(obj.traversal_instructions)
        if obj.graph is not None:
            result["graph"] = obj.graph
        if obj.version is not None:
            result["version"] = obj.version
        return result


class GraphRagResponseTranslator(MessageTranslator):
    """Translator for GraphRagResponse schema objects"""

    def __init__(self):
        self.triple_translator = TripleTranslator()

    def decode(self, data: Dict[str, Any]) -> GraphRagResponse:
        raise NotImplementedError("Response translation to Pulsar not typically needed")

    def encode(self, obj: GraphRagResponse) -> Dict[str, Any]:
        result = {}

        # Include message_type
        message_type = getattr(obj, "message_type", "")
        if message_type:
            result["message_type"] = message_type

        # Include response content for chunk messages
        if obj.response is not None:
            result["response"] = obj.response

        # Include explain_id for explain messages
        explain_id = getattr(obj, "explain_id", None)
        if explain_id:
            result["explain_id"] = explain_id

        # Include explain_graph for explain messages (named graph filter)
        explain_graph = getattr(obj, "explain_graph", None)
        if explain_graph is not None:
            result["explain_graph"] = explain_graph

        # Include explain_triples for explain messages
        explain_triples = getattr(obj, "explain_triples", [])
        if explain_triples:
            result["explain_triples"] = [
                self.triple_translator.encode(t) for t in explain_triples
            ]

        # Include source document references (final message only)
        sources = getattr(obj, "sources", [])
        if sources:
            result["sources"] = [
                {"uri": s.uri, "title": s.title} for s in sources
            ]

        # Include end_of_stream flag (LLM stream complete)
        result["end_of_stream"] = getattr(obj, "end_of_stream", False)

        # Include end_of_session flag (entire session complete)
        result["end_of_session"] = getattr(obj, "end_of_session", False)

        # Always include error if present
        if hasattr(obj, 'error') and obj.error and obj.error.message:
            result["error"] = {"message": obj.error.message, "type": obj.error.type}

        if obj.in_token is not None:
            result["in_token"] = obj.in_token
        if obj.out_token is not None:
            result["out_token"] = obj.out_token
        if obj.model is not None:
            result["model"] = obj.model

        return result

    def encode_with_completion(self, obj: GraphRagResponse) -> Tuple[Dict[str, Any], bool]:
        """Returns (response_dict, is_final)"""
        # Session is complete when end_of_session is True
        is_final = getattr(obj, 'end_of_session', False)
        return self.encode(obj), is_final


class GraphDiffRagRequestTranslator(MessageTranslator):
    """Translator for GraphDiffRagQuery schema objects"""

    def decode(self, data: Dict[str, Any]) -> GraphDiffRagQuery:
        return GraphDiffRagQuery(
            query=data.get("query", ""),
            collection=data.get("collection", "default"),
            named_graph=data.get("named-graph", ""),
            v1=str(data.get("v1", "")),
            v2=str(data.get("v2", "")),
            triple_limit=int(data.get("triple-limit", 0)),
            streaming=data.get("streaming", False),
        )

    def encode(self, obj: GraphDiffRagQuery) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "collection": obj.collection,
            "named-graph": obj.named_graph,
            "v1": obj.v1,
            "v2": obj.v2,
            "streaming": obj.streaming,
        }
        if obj.query:
            result["query"] = obj.query
        if obj.triple_limit:
            result["triple-limit"] = obj.triple_limit
        return result


class GraphDiffRagResponseTranslator(MessageTranslator):
    """Translator for GraphDiffRagResponse schema objects"""

    def decode(self, data: Dict[str, Any]) -> GraphDiffRagResponse:
        raise NotImplementedError("Response translation to Pulsar not typically needed")

    def encode(self, obj: GraphDiffRagResponse) -> Dict[str, Any]:
        result: Dict[str, Any] = {}

        message_type = getattr(obj, "message_type", "")
        if message_type:
            result["message_type"] = message_type

        if obj.response is not None:
            result["response"] = obj.response

        if obj.added_count:
            result["added-count"] = obj.added_count
        if obj.removed_count:
            result["removed-count"] = obj.removed_count

        result["end_of_stream"] = getattr(obj, "end_of_stream", False)
        result["end_of_session"] = getattr(obj, "end_of_session", False)

        if hasattr(obj, 'error') and obj.error and obj.error.message:
            result["error"] = {"message": obj.error.message, "type": obj.error.type}

        if obj.in_token is not None:
            result["in_token"] = obj.in_token
        if obj.out_token is not None:
            result["out_token"] = obj.out_token
        if obj.model is not None:
            result["model"] = obj.model

        return result

    def encode_with_completion(self, obj: GraphDiffRagResponse) -> Tuple[Dict[str, Any], bool]:
        """Returns (response_dict, is_final)"""
        is_final = getattr(obj, 'end_of_session', False)
        return self.encode(obj), is_final