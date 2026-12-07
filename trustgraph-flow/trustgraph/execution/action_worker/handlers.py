"""
Capability handler registry for the action worker.

All handlers migrated to the streaming interface
(BufferingActionHandler or ActionHandler).
"""

from . common import HandlerError, ActionHandler, BufferingActionHandler

from . retrieval import (
    ConceptExtractionHandler,
    KnowledgeRetrievalHandler,
    GraphRagQueryHandler,
    GraphEmbeddingsQueryHandler,
    EntityTriplesQueryHandler,
    DocumentRagQueryHandler,
    TriplesQueryHandler,
    SparqlQueryHandler,
)

from . transform import (
    RerankHandler,
    TabularRedactHandler,
    TabularJoinHandler,
)

from . synthesis import LlmSynthesisHandler

from . system1 import (
    ClozeHandler,
    DecisionScoringHandler,
    FieldExtractionHandler,
)

from . decoding import DocumentDecodeHandler
from . chunking import ChunkHandler
from . extraction import ExtractionHandler
from . mcp_tool import McpToolHandler
from . query_formulation import QueryFormulationHandler
from . query_spec_join import QuerySpecJoinHandler
from . query_spec_summarise import QuerySpecSummariseHandler
from . text_completion import TextCompletionHandler
from . prompt_handler import PromptHandler
from . image_to_text import ImageToTextHandler


BUILTIN_HANDLERS = {
    "llm-synthesis": LlmSynthesisHandler(),
    "triples-query": TriplesQueryHandler(),
    "concept-extraction": ConceptExtractionHandler(),
    "knowledge-retrieval": KnowledgeRetrievalHandler(),
    "graph-rag-query": GraphRagQueryHandler(),
    "graph-embeddings-query": GraphEmbeddingsQueryHandler(),
    "entity-triples-query": EntityTriplesQueryHandler(),
    "rerank": RerankHandler(),
    "tabular-redact": TabularRedactHandler(),
    "tabular-join": TabularJoinHandler(),
    "document-rag-query": DocumentRagQueryHandler(),
    "sparql-query": SparqlQueryHandler(),
    "cloze": ClozeHandler(),
    "decision-scoring": DecisionScoringHandler(),
    "field-extraction": FieldExtractionHandler(),
    "document-decode": DocumentDecodeHandler(),
    "chunk": ChunkHandler(),
    "extract-definitions": ExtractionHandler("extract-definitions-request"),
    "extract-relationships": ExtractionHandler("extract-relationships-request"),
    "extract-ontology": ExtractionHandler("extract-ontology-request"),
    "mcp-tool": McpToolHandler(),
    "query-formulation": QueryFormulationHandler(),
    "query-spec-join": QuerySpecJoinHandler(),
    "query-spec-summarise": QuerySpecSummariseHandler(),
    "text-completion": TextCompletionHandler(),
    "prompt": PromptHandler(),
    "image-to-text": ImageToTextHandler(),
}
