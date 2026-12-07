from .registry import TranslatorRegistry
from .translators import *

# Auto-register all translators
from .translators.agent import AgentRequestTranslator, AgentResponseTranslator
from .translators.embeddings import EmbeddingsRequestTranslator, EmbeddingsResponseTranslator
from .translators.text_completion import TextCompletionRequestTranslator, TextCompletionResponseTranslator
from .translators.image_to_text import ImageToTextRequestTranslator, ImageToTextResponseTranslator
from .translators.retrieval import (
    DocumentRagRequestTranslator, DocumentRagResponseTranslator,
    MultiHopRagRequestTranslator, MultiHopRagResponseTranslator,
    GraphRagRequestTranslator, GraphRagResponseTranslator,
    GraphDiffRagRequestTranslator, GraphDiffRagResponseTranslator
)
from .translators.triples import TriplesQueryRequestTranslator, TriplesQueryResponseTranslator
from .translators.knowledge import KnowledgeRequestTranslator, KnowledgeResponseTranslator
from .translators.library import LibraryRequestTranslator, LibraryResponseTranslator
from .translators.document_loading import DocumentTranslator, TextDocumentTranslator
from .translators.config import ConfigRequestTranslator, ConfigResponseTranslator
from .translators.flow import FlowRequestTranslator, FlowResponseTranslator
from .translators.iam import IamRequestTranslator, IamResponseTranslator
from .translators.prompt import PromptRequestTranslator, PromptResponseTranslator
from .translators.tool import ToolRequestTranslator, ToolResponseTranslator
from .translators.embeddings_query import (
    DocumentEmbeddingsRequestTranslator, DocumentEmbeddingsResponseTranslator,
    GraphEmbeddingsRequestTranslator, GraphEmbeddingsResponseTranslator,
    RowEmbeddingsRequestTranslator, RowEmbeddingsResponseTranslator
)
from .translators.rows_query import RowsQueryRequestTranslator, RowsQueryResponseTranslator
from .translators.nlp_query import QuestionToStructuredQueryRequestTranslator, QuestionToStructuredQueryResponseTranslator
from .translators.structured_query import StructuredQueryRequestTranslator, StructuredQueryResponseTranslator
from .translators.diagnosis import StructuredDataDiagnosisRequestTranslator, StructuredDataDiagnosisResponseTranslator
from .translators.reranker import RerankerRequestTranslator, RerankerResponseTranslator
from .translators.cloze import ClozeRequestTranslator, ClozeResponseTranslator
from .translators.decision_scoring import DecisionScoringRequestTranslator, DecisionScoringResponseTranslator
from .translators.field_extraction import FieldExtractionRequestTranslator, FieldExtractionResponseTranslator
from .translators.collection import CollectionManagementRequestTranslator, CollectionManagementResponseTranslator
from .translators.sparql_query import SparqlQueryRequestTranslator, SparqlQueryResponseTranslator
from .translators.ontology import OntologyRequestTranslator, OntologyResponseTranslator
from .translators.nl_sparql import QuestionToSparqlRequestTranslator, QuestionToSparqlResponseTranslator
from .translators.sparql_nl_query import SparqlNLQueryRequestTranslator, SparqlNLQueryResponseTranslator
from .translators.concept_extraction import ConceptExtractionRequestTranslator, ConceptExtractionResponseTranslator
from .translators.knowledge_retrieval import KnowledgeRetrievalRequestTranslator, KnowledgeRetrievalResponseTranslator
from .translators.planner import PlannerRequestTranslator, PlannerResponseTranslator
from .translators.verification import VerificationRequestTranslator, VerificationResponseTranslator
from .translators.policy_engine import PolicyEngineRequestTranslator, PolicyEngineResponseTranslator
from .translators.action import ActionRequestTranslator, ActionResponseTranslator
from .translators.orchestrator import OrchestratorRequestTranslator, OrchestratorResponseTranslator
from .translators.document_decoder import DocumentDecoderRequestTranslator, DocumentDecoderResponseTranslator
from .translators.chunker import ChunkerRequestTranslator, ChunkerResponseTranslator
from .translators.extraction import ExtractionRequestTranslator, ExtractionResponseTranslator
from .translators.query_formulation import QueryFormulationRequestTranslator, QueryFormulationResponseTranslator

# Register all service translators
TranslatorRegistry.register_service(
    "agent", 
    AgentRequestTranslator(), 
    AgentResponseTranslator()
)

TranslatorRegistry.register_service(
    "embeddings", 
    EmbeddingsRequestTranslator(), 
    EmbeddingsResponseTranslator()
)

TranslatorRegistry.register_service(
    "text-completion", 
    TextCompletionRequestTranslator(), 
    TextCompletionResponseTranslator()
)

TranslatorRegistry.register_service(
    "image-to-text",
    ImageToTextRequestTranslator(),
    ImageToTextResponseTranslator()
)

TranslatorRegistry.register_service(
    "document-rag", 
    DocumentRagRequestTranslator(), 
    DocumentRagResponseTranslator()
)

TranslatorRegistry.register_service(
    "multihop-rag",
    MultiHopRagRequestTranslator(),
    MultiHopRagResponseTranslator()
)

TranslatorRegistry.register_service(
    "graph-rag",
    GraphRagRequestTranslator(),
    GraphRagResponseTranslator()
)

TranslatorRegistry.register_service(
    "graph-diff-rag",
    GraphDiffRagRequestTranslator(),
    GraphDiffRagResponseTranslator()
)

TranslatorRegistry.register_service(
    "triples-query",
    TriplesQueryRequestTranslator(), 
    TriplesQueryResponseTranslator()
)

TranslatorRegistry.register_service(
    "knowledge", 
    KnowledgeRequestTranslator(), 
    KnowledgeResponseTranslator()
)

TranslatorRegistry.register_service(
    "librarian", 
    LibraryRequestTranslator(), 
    LibraryResponseTranslator()
)

TranslatorRegistry.register_service(
    "config", 
    ConfigRequestTranslator(), 
    ConfigResponseTranslator()
)

TranslatorRegistry.register_service(
    "flow",
    FlowRequestTranslator(),
    FlowResponseTranslator()
)

TranslatorRegistry.register_service(
    "iam",
    IamRequestTranslator(),
    IamResponseTranslator()
)

TranslatorRegistry.register_service(
    "prompt", 
    PromptRequestTranslator(), 
    PromptResponseTranslator()
)

TranslatorRegistry.register_service(
    "tool", 
    ToolRequestTranslator(), 
    ToolResponseTranslator()
)

TranslatorRegistry.register_service(
    "document-embeddings-query", 
    DocumentEmbeddingsRequestTranslator(), 
    DocumentEmbeddingsResponseTranslator()
)

TranslatorRegistry.register_service(
    "graph-embeddings-query",
    GraphEmbeddingsRequestTranslator(),
    GraphEmbeddingsResponseTranslator()
)

TranslatorRegistry.register_service(
    "row-embeddings-query",
    RowEmbeddingsRequestTranslator(),
    RowEmbeddingsResponseTranslator()
)

TranslatorRegistry.register_service(
    "rows-query",
    RowsQueryRequestTranslator(),
    RowsQueryResponseTranslator()
)

TranslatorRegistry.register_service(
    "nlp-query", 
    QuestionToStructuredQueryRequestTranslator(), 
    QuestionToStructuredQueryResponseTranslator()
)

TranslatorRegistry.register_service(
    "structured-query",
    StructuredQueryRequestTranslator(),
    StructuredQueryResponseTranslator()
)

TranslatorRegistry.register_service(
    "structured-diag",
    StructuredDataDiagnosisRequestTranslator(),
    StructuredDataDiagnosisResponseTranslator()
)

TranslatorRegistry.register_service(
    "collection-management",
    CollectionManagementRequestTranslator(),
    CollectionManagementResponseTranslator()
)

TranslatorRegistry.register_service(
    "sparql-query",
    SparqlQueryRequestTranslator(),
    SparqlQueryResponseTranslator()
)

TranslatorRegistry.register_service(
    "reranker",
    RerankerRequestTranslator(),
    RerankerResponseTranslator()
)

TranslatorRegistry.register_service(
    "cloze",
    ClozeRequestTranslator(),
    ClozeResponseTranslator()
)

TranslatorRegistry.register_service(
    "decision-scoring",
    DecisionScoringRequestTranslator(),
    DecisionScoringResponseTranslator()
)

TranslatorRegistry.register_service(
    "field-extraction",
    FieldExtractionRequestTranslator(),
    FieldExtractionResponseTranslator()
)

TranslatorRegistry.register_service(
    "ontology",
    OntologyRequestTranslator(),
    OntologyResponseTranslator()
)

TranslatorRegistry.register_service(
    "nl-sparql",
    QuestionToSparqlRequestTranslator(),
    QuestionToSparqlResponseTranslator()
)

TranslatorRegistry.register_service(
    "sparql-nl-query",
    SparqlNLQueryRequestTranslator(),
    SparqlNLQueryResponseTranslator()
)

TranslatorRegistry.register_service(
    "concept-extraction",
    ConceptExtractionRequestTranslator(),
    ConceptExtractionResponseTranslator()
)

TranslatorRegistry.register_service(
    "knowledge-retrieval",
    KnowledgeRetrievalRequestTranslator(),
    KnowledgeRetrievalResponseTranslator()
)

TranslatorRegistry.register_service(
    "planner",
    PlannerRequestTranslator(),
    PlannerResponseTranslator()
)

TranslatorRegistry.register_service(
    "verification",
    VerificationRequestTranslator(),
    VerificationResponseTranslator()
)

TranslatorRegistry.register_service(
    "policy",
    PolicyEngineRequestTranslator(),
    PolicyEngineResponseTranslator()
)

TranslatorRegistry.register_service(
    "action",
    ActionRequestTranslator(),
    ActionResponseTranslator()
)

TranslatorRegistry.register_service(
    "document-decode",
    DocumentDecoderRequestTranslator(),
    DocumentDecoderResponseTranslator()
)

TranslatorRegistry.register_service(
    "chunker",
    ChunkerRequestTranslator(),
    ChunkerResponseTranslator()
)

TranslatorRegistry.register_service(
    "extraction",
    ExtractionRequestTranslator(),
    ExtractionResponseTranslator()
)

TranslatorRegistry.register_service(
    "orchestrator",
    OrchestratorRequestTranslator(),
    OrchestratorResponseTranslator()
)

TranslatorRegistry.register_service(
    "query-formulation",
    QueryFormulationRequestTranslator(),
    QueryFormulationResponseTranslator()
)

# Register single-direction translators for document loading
TranslatorRegistry.register_request("document", DocumentTranslator())
TranslatorRegistry.register_request("text-document", TextDocumentTranslator())
