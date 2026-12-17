"""
MultiHop RAG service for single-hop and iterative reflection-driven
multi-hop document retrieval and synthesis.
Input is query, output is response.

Limit precedence & overrides:
- Processor defaults (configured via CLI flags): ``doc_limit`` (default 20),
  ``fetch_limit`` (default 0 -> derived from mode/reranker), ``max_hops``
  (default 1), and ``total_doc_limit`` (default 30).
- Per-request numeric overrides equal to ``0`` defer to the processor's
  configured defaults; positive values override the corresponding default for
  that request.
- Per-retrieval selection is bounded by ``min(doc_limit, remaining_budget)``,
  and accumulated unique chunks across all hops never exceed ``total_doc_limit``.
"""

from __future__ import annotations

import logging
from argparse import ArgumentParser
from typing import Any

from ... schema import MultiHopRagQuery, MultiHopRagResponse, Error
from ... schema import Triples, Metadata
from ... provenance import GRAPH_RETRIEVAL
from ... base import FlowProcessor, ConsumerSpec, ProducerSpec
from ... base import PromptClientSpec, EmbeddingsClientSpec
from ... base import DocumentEmbeddingsClientSpec
from ... base import RerankerClientSpec
from ... base import KeywordIndexClientSpec
from ... base import LibrarianSpec

from . multihop_rag import (
    MultiHopRag,
    DEFAULT_MAX_HOPS,
    DEFAULT_TOTAL_DOC_LIMIT,
    validate_collection,
    validate_max_hops,
    validate_positive_int,
    validate_non_negative_int,
    validate_positive_number,
    validate_retrieval_config,
)

# Module logger
logger = logging.getLogger(__name__)

default_ident = "multihop-rag"
default_concurrency = 1
default_doc_limit = 20
default_fetch_limit = 0
default_rerank_diversity_mode = "none"
default_rerank_diversity_lambda = 0.7
default_fetch_chunk_timeout = 120
default_retrieval_mode = "vector"
default_vector_weight = 1.0
default_keyword_weight = 1.0


class Processor(FlowProcessor):

    def __init__(self, **params: Any) -> None:

        id = params.get("id", default_ident)
        concurrency = params.get("concurrency", default_concurrency)
        doc_limit = params.get("doc_limit", default_doc_limit)
        fetch_limit = params.get("fetch_limit", default_fetch_limit)
        max_hops = params.get("max_hops", DEFAULT_MAX_HOPS)
        total_doc_limit = params.get(
            "total_doc_limit", DEFAULT_TOTAL_DOC_LIMIT,
        )
        rerank_diversity_mode = params.get(
            "rerank_diversity_mode", default_rerank_diversity_mode,
        )
        rerank_diversity_lambda = params.get(
            "rerank_diversity_lambda", default_rerank_diversity_lambda,
        )
        fetch_chunk_timeout = params.get(
            "fetch_chunk_timeout", default_fetch_chunk_timeout,
        )
        retrieval_mode = params.get(
            "retrieval_mode", default_retrieval_mode,
        )
        vector_weight = params.get("vector_weight", default_vector_weight)
        keyword_weight = params.get("keyword_weight", default_keyword_weight)

        # Validate configuration before initializing pub/sub resources
        validate_positive_int("concurrency", concurrency)
        validate_positive_int("doc_limit", doc_limit)
        validate_non_negative_int("fetch_limit", fetch_limit)
        validate_positive_number("fetch_chunk_timeout", fetch_chunk_timeout)
        validate_retrieval_config(
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
            retrieval_mode=retrieval_mode,
            vector_weight=vector_weight,
            keyword_weight=keyword_weight,
            rerank_diversity_mode=rerank_diversity_mode,
            rerank_diversity_lambda=rerank_diversity_lambda,
        )

        if doc_limit > total_doc_limit:
            logger.warning(
                "Configured doc_limit (%d) exceeds total_doc_limit (%d); "
                "effective prompt document count will be capped at "
                "total_doc_limit unless overridden per request",
                doc_limit,
                total_doc_limit,
            )

        super(Processor, self).__init__(
            **params | {
                "id": id,
                "concurrency": concurrency,
                "doc_limit": doc_limit,
                "fetch_limit": fetch_limit,
                "max_hops": max_hops,
                "total_doc_limit": total_doc_limit,
                "rerank_diversity_mode": rerank_diversity_mode,
                "rerank_diversity_lambda": rerank_diversity_lambda,
                "fetch_chunk_timeout": fetch_chunk_timeout,
                "retrieval_mode": retrieval_mode,
                "vector_weight": vector_weight,
                "keyword_weight": keyword_weight,
            }
        )

        self.doc_limit = doc_limit
        self.fetch_limit = fetch_limit
        self.max_hops = max_hops
        self.total_doc_limit = total_doc_limit
        self.rerank_diversity_mode = rerank_diversity_mode
        self.rerank_diversity_lambda = float(rerank_diversity_lambda)
        self.fetch_chunk_timeout = fetch_chunk_timeout
        self.retrieval_mode = retrieval_mode
        self.vector_weight = float(vector_weight)
        self.keyword_weight = float(keyword_weight)

        self.register_specification(
            ConsumerSpec(
                name="request",
                schema=MultiHopRagQuery,
                handler=self.on_request,
                concurrency=concurrency,
            )
        )

        self.register_specification(
            EmbeddingsClientSpec(
                request_name="embeddings-request",
                response_name="embeddings-response",
            )
        )

        self.register_specification(
            DocumentEmbeddingsClientSpec(
                request_name="document-embeddings-request",
                response_name="document-embeddings-response",
            )
        )

        self.register_specification(
            PromptClientSpec(
                request_name="prompt-request",
                response_name="prompt-response",
            )
        )

        self.register_specification(
            RerankerClientSpec(
                request_name="reranker-request",
                response_name="reranker-response",
                optional=True,
            )
        )

        if retrieval_mode != "vector":
            self.register_specification(
                KeywordIndexClientSpec(
                    request_name="keyword-index-request",
                    response_name="keyword-index-response",
                )
            )

        self.register_specification(
            ProducerSpec(
                name="response",
                schema=MultiHopRagResponse,
            )
        )

        self.register_specification(
            ProducerSpec(
                name="explainability",
                schema=Triples,
            )
        )

        self.register_specification(
            LibrarianSpec()
        )

        logger.info("MultiHop RAG service initialized")

    async def on_request(self, msg: Any, consumer: Any, flow: Any) -> None:

        request_id: str | None = None

        try:
            props = msg.properties() or {}
            raw_id = props.get("id")
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise ValueError("Request message missing 'id' property")
            request_id = raw_id

            v = msg.value()
            if v is None:
                raise ValueError("Empty request payload")

            logger.info(f"Handling input {request_id}...")

            validate_non_negative_int("doc_limit", v.doc_limit)
            doc_limit = v.doc_limit if v.doc_limit > 0 else self.doc_limit

            validate_non_negative_int("fetch_limit", v.fetch_limit)
            fetch_limit = (
                v.fetch_limit if v.fetch_limit > 0 else self.fetch_limit
            )

            validate_non_negative_int("max_hops", v.max_hops)
            max_hops = v.max_hops if v.max_hops > 0 else self.max_hops
            validate_max_hops(max_hops)

            validate_non_negative_int("total_doc_limit", v.total_doc_limit)
            total_doc_limit = (
                v.total_doc_limit
                if v.total_doc_limit > 0
                else self.total_doc_limit
            )

            collection = validate_collection(v.collection)

            if not isinstance(v.streaming, bool):
                raise ValueError("streaming must be a boolean")

            async def fetch_chunk(
                chunk_id: str, timeout: int | float = self.fetch_chunk_timeout,
            ) -> str:
                return await flow.librarian.fetch_document_text(
                    document_id=chunk_id, timeout=timeout,
                )

            rag = MultiHopRag(
                embeddings_client=flow("embeddings-request"),
                doc_embeddings_client=flow("document-embeddings-request"),
                prompt_client=flow("prompt-request"),
                fetch_chunk=fetch_chunk,
                reranker_client=flow("reranker-request"),
                verbose=True,
                max_hops=max_hops,
                total_doc_limit=total_doc_limit,
                rerank_diversity_mode=self.rerank_diversity_mode,
                rerank_diversity_lambda=self.rerank_diversity_lambda,
                kw_index_client=flow("keyword-index-request"),
                retrieval_mode=self.retrieval_mode,
                vector_weight=self.vector_weight,
                keyword_weight=self.keyword_weight,
            )

            async def send_explainability(
                triples: Any, explain_id: str,
            ) -> None:
                await flow("explainability").send(Triples(
                    metadata=Metadata(
                        id=explain_id,
                        collection=collection,
                    ),
                    triples=triples,
                ))

                await flow("response").send(
                    MultiHopRagResponse(
                        response=None,
                        explain_id=explain_id,
                        explain_graph=GRAPH_RETRIEVAL,
                        explain_triples=triples,
                        message_type="explain",
                    ),
                    properties={"id": request_id},
                )

            async def save_answer(doc_id: str, answer_text: str) -> None:
                await flow.librarian.save_document(
                    doc_id=doc_id,
                    content=answer_text,
                    title=f"MultiHopRAG Answer: {v.query[:50]}...",
                    document_type="answer",
                )

            if v.streaming:
                async def send_chunk(
                    chunk: str, end_of_stream: bool,
                ) -> None:
                    await flow("response").send(
                        MultiHopRagResponse(
                            response=chunk,
                            end_of_stream=end_of_stream,
                            message_type="chunk",
                            error=None,
                        ),
                        properties={"id": request_id},
                    )

                response, usage = await rag.query(
                    v.query,
                    workspace=flow.workspace,
                    collection=collection,
                    doc_limit=doc_limit,
                    fetch_limit=fetch_limit,
                    streaming=True,
                    chunk_callback=send_chunk,
                    explain_callback=send_explainability,
                    save_answer_callback=save_answer,
                )

                await flow("response").send(
                    MultiHopRagResponse(
                        response=None,
                        end_of_session=True,
                        message_type="end",
                        in_token=usage.get("in_token"),
                        out_token=usage.get("out_token"),
                        model=usage.get("model"),
                    ),
                    properties={"id": request_id},
                )
            else:
                response, usage = await rag.query(
                    v.query,
                    workspace=flow.workspace,
                    collection=collection,
                    doc_limit=doc_limit,
                    fetch_limit=fetch_limit,
                    explain_callback=send_explainability,
                    save_answer_callback=save_answer,
                )

                await flow("response").send(
                    MultiHopRagResponse(
                        response=response,
                        end_of_stream=True,
                        end_of_session=True,
                        message_type="chunk",
                        error=None,
                        in_token=usage.get("in_token"),
                        out_token=usage.get("out_token"),
                        model=usage.get("model"),
                    ),
                    properties={"id": request_id},
                )

            logger.info("Request processing complete")

        except Exception as e:

            logger.error(
                f"MultiHop RAG service exception: {e}", exc_info=True,
            )

            if not request_id:
                logger.error(
                    "Cannot send error response: request message lacked a "
                    "valid correlation 'id' property; dropping uncorrelated "
                    "error response"
                )
                return

            logger.debug("Sending error response...")

            error_response = MultiHopRagResponse(
                response=None,
                error=Error(
                    type="multihop-rag-error",
                    message=str(e) or type(e).__name__,
                ),
                end_of_stream=True,
                end_of_session=True,
            )

            response_producer = flow("response")
            if response_producer is None:
                logger.error(
                    "Cannot send error response: 'response' producer is not configured"
                )
                return

            try:
                await response_producer.send(
                    error_response,
                    properties={"id": request_id},
                )
            except Exception as send_err:
                logger.error(
                    f"Failed to send error response: {send_err}",
                    exc_info=True,
                )

    @staticmethod
    def add_args(parser: ArgumentParser) -> None:

        FlowProcessor.add_args(parser)

        parser.add_argument(
            '-d', '--doc-limit',
            type=int,
            default=default_doc_limit,
            help=f'Default document limit selected into the prompt; capped by '
                 f'--total-doc-limit unless overridden per request '
                 f'(default: {default_doc_limit})',
        )

        parser.add_argument(
            '--fetch-limit',
            type=int,
            default=default_fetch_limit,
            help='Candidate chunks to fetch before reranking (or hybrid RRF '
                 'fusion) before keeping the top doc-limit for the LLM '
                 '(default: 0, derive from doc-limit)',
        )

        parser.add_argument(
            '--max-hops',
            type=int,
            default=DEFAULT_MAX_HOPS,
            help=f'Maximum retrieval hops (initial retrieval is Hop 1; '
                 f'values >= 2 enable iterative reflection and follow-up '
                 f'retrieval; default: {DEFAULT_MAX_HOPS})',
        )

        parser.add_argument(
            '--total-doc-limit',
            type=int,
            default=DEFAULT_TOTAL_DOC_LIMIT,
            help=f'Overall safety cap on accumulated unique chunks; bounds '
                 f'effective --doc-limit (default: {DEFAULT_TOTAL_DOC_LIMIT})',
        )

        parser.add_argument(
            '--rerank-diversity-mode',
            choices=['none', 'mmr'],
            default=default_rerank_diversity_mode,
            help='Optional diversity-aware selection after reranking '
                 '(default: none)',
        )

        parser.add_argument(
            '--rerank-diversity-lambda',
            type=float,
            default=default_rerank_diversity_lambda,
            help='MMR relevance/diversity tradeoff, higher values prefer '
                 'relevance',
        )

        parser.add_argument(
            '--fetch-chunk-timeout',
            type=int,
            default=default_fetch_chunk_timeout,
            help='Timeout in seconds for fetching a document chunk from the '
                 'librarian, overrides --librarian-timeout for that call '
                 '(default: 120)',
        )

        parser.add_argument(
            '--retrieval-mode',
            choices=['vector', 'keyword', 'hybrid'],
            default=default_retrieval_mode,
            help='Chunk retrieval strategy: dense vector search (default), '
                 'BM25 keyword search, or both fused by reciprocal rank '
                 'fusion. keyword/hybrid need keyword-index queues in the '
                 'flow definition',
        )

        parser.add_argument(
            '--vector-weight',
            type=float,
            default=default_vector_weight,
            help='Vector path weight in hybrid rank fusion (default: 1.0)',
        )

        parser.add_argument(
            '--keyword-weight',
            type=float,
            default=default_keyword_weight,
            help='Keyword path weight in hybrid rank fusion (default: 1.0)',
        )


def run() -> None:

    Processor.launch(default_ident, __doc__)
