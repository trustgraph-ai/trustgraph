from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from typing import Any

from ..document_rag.document_rag import Query

logger = logging.getLogger(__name__)

VALID_RETRIEVAL_MODES = ("vector", "keyword", "hybrid")
VALID_RERANK_DIVERSITY_MODES = ("none", "mmr")

DEFAULT_MAX_HOPS = 3
DEFAULT_DOC_LIMIT_PER_HOP = 5
DEFAULT_TOTAL_DOC_LIMIT = 30


def validate_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def validate_non_negative_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def validate_positive_number(name: str, value: Any) -> int | float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    return value


def validate_non_negative_number(name: str, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
    return float(value)


def validate_retrieval_config(
    *,
    max_hops: int,
    doc_limit_per_hop: int,
    total_doc_limit: int,
    retrieval_mode: str,
    vector_weight: float,
    keyword_weight: float,
    rerank_diversity_mode: str,
    rerank_diversity_lambda: float,
) -> None:
    validate_positive_int("max_hops", max_hops)
    validate_positive_int("doc_limit_per_hop", doc_limit_per_hop)
    validate_positive_int("total_doc_limit", total_doc_limit)

    if retrieval_mode not in VALID_RETRIEVAL_MODES:
        raise ValueError(
            f"retrieval_mode must be one of {VALID_RETRIEVAL_MODES}, "
            f"got {retrieval_mode!r}"
        )

    validate_non_negative_number("vector_weight", vector_weight)
    validate_non_negative_number("keyword_weight", keyword_weight)

    if rerank_diversity_mode not in VALID_RERANK_DIVERSITY_MODES:
        raise ValueError(
            f"rerank_diversity_mode must be one of "
            f"{VALID_RERANK_DIVERSITY_MODES}, got {rerank_diversity_mode!r}"
        )

    if (
        isinstance(rerank_diversity_lambda, bool)
        or not isinstance(rerank_diversity_lambda, (int, float))
        or not (0.0 <= rerank_diversity_lambda <= 1.0)
    ):
        raise ValueError(
            "rerank_diversity_lambda must be a number between 0.0 and 1.0, "
            f"got {rerank_diversity_lambda!r}"
        )


class MultiHopRag:
    """
    Foundation class for iterative multi-hop document RAG.

    Reuses the shared ``Query`` helper from ``document_rag`` for retrieval
    operations and structures the pipeline into ``_retrieve_context`` and
    ``_synthesize`` stages so subsequent iterations can add initial retrieval,
    LLM reflection, follow-up queries, bounded orchestration, deduplication,
    and provenance without changing the service boundary.
    """

    def __init__(
        self,
        prompt_client: Any,
        embeddings_client: Any,
        doc_embeddings_client: Any,
        fetch_chunk: Callable[[str], Awaitable[str]],
        reranker_client: Any = None,
        verbose: bool = False,
        max_hops: int = DEFAULT_MAX_HOPS,
        doc_limit_per_hop: int = DEFAULT_DOC_LIMIT_PER_HOP,
        total_doc_limit: int = DEFAULT_TOTAL_DOC_LIMIT,
        rerank_diversity_mode: str = "none",
        rerank_diversity_lambda: float = 0.7,
        kw_index_client: Any = None,
        retrieval_mode: str = "vector",
        vector_weight: float = 1.0,
        keyword_weight: float = 1.0,
    ) -> None:
        if prompt_client is None:
            raise ValueError("prompt_client is required")
        if embeddings_client is None:
            raise ValueError("embeddings_client is required")
        if doc_embeddings_client is None:
            raise ValueError("doc_embeddings_client is required")
        if fetch_chunk is None or not callable(fetch_chunk):
            raise ValueError("fetch_chunk must be a callable")

        validate_retrieval_config(
            max_hops=max_hops,
            doc_limit_per_hop=doc_limit_per_hop,
            total_doc_limit=total_doc_limit,
            retrieval_mode=retrieval_mode,
            vector_weight=vector_weight,
            keyword_weight=keyword_weight,
            rerank_diversity_mode=rerank_diversity_mode,
            rerank_diversity_lambda=rerank_diversity_lambda,
        )

        if retrieval_mode != "vector" and kw_index_client is None:
            raise ValueError(
                f"retrieval_mode={retrieval_mode!r} requires a keyword "
                f"index client"
            )

        self.verbose = verbose

        self.prompt_client = prompt_client
        self.embeddings_client = embeddings_client
        self.doc_embeddings_client = doc_embeddings_client
        self.fetch_chunk = fetch_chunk
        self.reranker_client = reranker_client
        self.kw_index_client = kw_index_client

        self.max_hops = max_hops
        self.doc_limit_per_hop = doc_limit_per_hop
        self.total_doc_limit = total_doc_limit
        self.rerank_diversity_mode = rerank_diversity_mode
        self.rerank_diversity_lambda = float(rerank_diversity_lambda)
        self.retrieval_mode = retrieval_mode
        self.vector_weight = float(vector_weight)
        self.keyword_weight = float(keyword_weight)

        if self.verbose:
            logger.debug("MultiHopRag initialized")

    def _create_query(
        self,
        workspace: str,
        collection: str,
        fetch_limit: int,
        track_usage: Callable[[Any], None] | None = None,
    ) -> Query:
        """Create a shared Query instance bound to this MultiHopRag instance."""
        return Query(
            rag=self,
            workspace=workspace,
            collection=collection,
            verbose=self.verbose,
            fetch_limit=fetch_limit,
            track_usage=track_usage,
        )

    async def _retrieve_context(
        self,
        query: str,
        workspace: str,
        collection: str,
        doc_limit: int,
        fetch_limit: int,
        track_usage: Callable[[Any], None],
        explain_callback: Callable[[Any, str], Awaitable[None]] | None = None,
    ) -> tuple[list[str], list[str]]:
        """
        Extension point for multi-hop document retrieval.

        Part 1 skeleton: returns an empty document set. Subsequent parts will
        implement initial retrieval via ``_create_query``, LLM-based
        reflection, follow-up retrieval queries, bounded multi-hop
        orchestration, chunk deduplication, and provenance emission.
        """
        return [], []

    async def _synthesize(
        self,
        query: str,
        documents: list[str],
        track_usage: Callable[[Any], None],
        streaming: bool = False,
        chunk_callback: Callable[[str, bool], Awaitable[None]] | None = None,
    ) -> str:
        """Synthesize an answer from the retrieved documents."""
        if streaming and chunk_callback:
            accumulated_chunks: list[str] = []

            async def accumulating_callback(
                chunk: str, end_of_stream: bool,
            ) -> None:
                accumulated_chunks.append(chunk)
                await chunk_callback(chunk, end_of_stream)

            synthesis_result = await self.prompt_client.document_prompt(
                query=query,
                documents=documents,
                streaming=True,
                chunk_callback=accumulating_callback,
            )
            track_usage(synthesis_result)
            return "".join(accumulated_chunks)

        synthesis_result = await self.prompt_client.document_prompt(
            query=query,
            documents=documents,
        )
        track_usage(synthesis_result)
        return synthesis_result.text if synthesis_result and synthesis_result.text else ""

    async def query(
        self,
        query: str,
        workspace: str = "default",
        collection: str = "default",
        doc_limit: int = 20,
        fetch_limit: int = 0,
        streaming: bool = False,
        chunk_callback: Callable[[str, bool], Awaitable[None]] | None = None,
        explain_callback: Callable[[Any, str], Awaitable[None]] | None = None,
        save_answer_callback: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """
        Execute a MultiHop RAG query.

        Returns:
            tuple: (answer_text, usage) where usage is a dict with
                   in_token, out_token, and model.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        validate_positive_int("doc_limit", doc_limit)
        validate_non_negative_int("fetch_limit", fetch_limit)
        if streaming and chunk_callback is None:
            raise ValueError(
                "chunk_callback is required when streaming=True"
            )

        total_in = 0
        total_out = 0
        has_in = False
        has_out = False
        last_model = None

        def track_usage(result: Any) -> None:
            nonlocal total_in, total_out, has_in, has_out, last_model
            if result is not None:
                if getattr(result, "in_token", None) is not None:
                    total_in += result.in_token
                    has_in = True
                if getattr(result, "out_token", None) is not None:
                    total_out += result.out_token
                    has_out = True
                if getattr(result, "model", None) is not None:
                    last_model = result.model

        docs, _chunk_ids = await self._retrieve_context(
            query=query,
            workspace=workspace,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            track_usage=track_usage,
            explain_callback=explain_callback,
        )

        resp = await self._synthesize(
            query=query,
            documents=docs,
            track_usage=track_usage,
            streaming=streaming,
            chunk_callback=chunk_callback,
        )

        usage = {
            "in_token": total_in if has_in else None,
            "out_token": total_out if has_out else None,
            "model": last_model,
        }

        return resp, usage
