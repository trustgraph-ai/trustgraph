from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Final, TypeGuard

from trustgraph.provenance import (
    GRAPH_RETRIEVAL,
    docrag_chunk_selection_triples,
    docrag_exploration_triples,
    docrag_exploration_uri,
    docrag_focus_uri,
    docrag_grounding_uri,
    docrag_question_triples,
    docrag_question_uri,
    docrag_synthesis_triples,
    docrag_synthesis_uri,
    grounding_triples,
    set_graph,
)

from ..document_rag.document_rag import OVERFETCH_FACTOR, Query, rrf_fuse
from ..document_rag.rerank import RerankCandidate, mmr_select
from .reflection import (
    REFLECTION_PROMPT_ID,
    REFLECTION_STATUS_SUFFICIENT,
    ReflectionDecision,
    parse_reflection_response,
)

logger = logging.getLogger(__name__)

VALID_RETRIEVAL_MODES = ("vector", "keyword", "hybrid")
VALID_RERANK_DIVERSITY_MODES = ("none", "mmr")

DEFAULT_MAX_HOPS = 1
DEFAULT_TOTAL_DOC_LIMIT = 30

# Internal safety cap on executable follow-up queries returned by a single
# reflection response to prevent unbounded sequential retrieval loops in one hop.
_MAX_FOLLOW_UP_QUERIES_PER_HOP: Final[int] = 10

# Internal orchestration termination reasons.
_TERM_SUFFICIENT: Final[str] = "sufficient"
_TERM_MAX_HOPS_REACHED: Final[str] = "max_hops_reached"
_TERM_BUDGET_EXHAUSTED: Final[str] = "budget_exhausted"
_TERM_NO_NEW_DOCUMENTS: Final[str] = "no_new_documents"
_TERM_NO_NEW_QUERIES: Final[str] = "no_new_queries"


def _normalize_query(query: str) -> str:
    """Normalize query text for duplicate comparison only."""
    return " ".join(query.strip().split()).casefold()


def _is_valid_chunk_id(chunk_id: Any) -> TypeGuard[str]:
    """Return True when chunk_id is a non-blank string (without mutating it)."""
    return isinstance(chunk_id, str) and bool(chunk_id.strip())


@dataclass
class _AccumulatedContext:
    """Insertion-ordered unique chunk accumulator bounded by total_doc_limit."""

    total_doc_limit: int
    chunks: dict[str, str] = field(default_factory=dict)

    @property
    def docs(self) -> list[str]:
        return list(self.chunks.values())

    @property
    def chunk_ids(self) -> list[str]:
        return list(self.chunks.keys())

    @property
    def remaining_budget(self) -> int:
        return max(0, self.total_doc_limit - len(self.chunks))

    def add(self, chunk_id: Any, content: str) -> bool:
        if not _is_valid_chunk_id(chunk_id):
            return False
        if chunk_id in self.chunks:
            return False
        if self.remaining_budget <= 0:
            return False
        self.chunks[chunk_id] = content
        return True

    def add_many(
        self,
        chunk_ids: Sequence[Any],
        docs: Sequence[str],
    ) -> int:
        added = 0
        for chunk_id, content in zip(chunk_ids, docs):
            if self.add(chunk_id, content):
                added += 1
        return added


@dataclass(frozen=True)
class _OrchestrationResult:
    """Internal result of iterative MultiHop retrieval orchestration."""

    docs: list[str]
    chunk_ids: list[str]
    initial_reranked: bool
    hops_executed: int
    termination_reason: str
    executed_queries: tuple[str, ...]


async def _gather_strict(*coroutines: Awaitable[Any]) -> list[Any]:
    """Run coroutines concurrently; cancel remaining tasks cleanly on first failure or cancellation."""
    if not coroutines:
        return []

    tasks = [asyncio.create_task(coro) for coro in coroutines]
    pending: set[asyncio.Task[Any]] = set(tasks)
    first_exc: BaseException | None = None
    any_cancelled = False

    try:
        while pending:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED,
            )
            for task in tasks:
                if task not in done:
                    continue
                if task.cancelled():
                    any_cancelled = True
                else:
                    exc = task.exception()
                    if exc is not None and first_exc is None:
                        first_exc = exc

            if first_exc is not None or any_cancelled:
                break
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    if first_exc is not None or any_cancelled:
        for p in pending:
            p.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in tasks:
            if task.done() and not task.cancelled():
                task.exception()
        if first_exc is not None:
            raise first_exc
        raise asyncio.CancelledError()

    return [task.result() for task in tasks]


def validate_collection(value: Any) -> str:
    """Normalize None/blank collections to 'default' and reject non-strings."""
    if value is None:
        return "default"
    if not isinstance(value, str):
        raise ValueError(f"collection must be a string, got {value!r}")
    return value.strip() or "default"


def _validate_reranker_results(
    results: Any, doc_count: int,
) -> list[tuple[int, float]]:
    """Validate and deduplicate reranker results against the candidate pool."""
    if results is None:
        raise ValueError("Reranker returned None instead of a result list")

    validated: list[tuple[int, float]] = []
    seen: set[int] = set()
    for r in results:
        raw_id = getattr(r, "document_id", None)
        if isinstance(raw_id, bool) or not isinstance(raw_id, (int, str)):
            raise ValueError(f"Invalid reranker document_id: {raw_id!r}")
        if isinstance(raw_id, str):
            raw_id = raw_id.strip()
        try:
            idx = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid reranker document_id: {raw_id!r}"
            ) from exc
        if idx < 0 or idx >= doc_count:
            raise ValueError(
                f"Reranker document_id {idx} out of range [0, {doc_count - 1}]"
            )
        if idx in seen:
            continue
        seen.add(idx)
        validated.append((idx, r.score))
    return validated


def validate_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def validate_max_hops(value: Any) -> int:
    return validate_positive_int("max_hops", value)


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
    total_doc_limit: int,
    retrieval_mode: str,
    vector_weight: float,
    keyword_weight: float,
    rerank_diversity_mode: str,
    rerank_diversity_lambda: float,
) -> None:
    validate_max_hops(max_hops)
    validate_positive_int("total_doc_limit", total_doc_limit)

    if retrieval_mode not in VALID_RETRIEVAL_MODES:
        raise ValueError(
            f"retrieval_mode must be one of {VALID_RETRIEVAL_MODES}, "
            f"got {retrieval_mode!r}"
        )

    vw = validate_non_negative_number("vector_weight", vector_weight)
    kw = validate_non_negative_number("keyword_weight", keyword_weight)
    if retrieval_mode == "hybrid" and (vw + kw) <= 0.0:
        raise ValueError(
            "hybrid retrieval_mode requires vector_weight + keyword_weight > 0"
        )

    if rerank_diversity_mode not in VALID_RERANK_DIVERSITY_MODES:
        raise ValueError(
            f"rerank_diversity_mode must be one of "
            f"{VALID_RERANK_DIVERSITY_MODES}, got {rerank_diversity_mode!r}"
        )

    if (
        isinstance(rerank_diversity_lambda, bool)
        or not isinstance(rerank_diversity_lambda, (int, float))
        or not math.isfinite(rerank_diversity_lambda)
        or not (0.0 <= rerank_diversity_lambda <= 1.0)
    ):
        raise ValueError(
            "rerank_diversity_lambda must be a finite number between 0.0 and 1.0, "
            f"got {rerank_diversity_lambda!r}"
        )


class MultiHopRag:
    """
    Document RAG engine with iterative multi-hop retrieval orchestration.

    Supports single-hop retrieval (``max_hops=1``, default) and reflection-driven
    multi-hop retrieval (``max_hops >= 2``) with sequential follow-up execution,
    pre-selection duplicate exclusion, strict unique-document budgeting, and
    strict error propagation.

    Limit semantics and precedence:
      - ``doc_limit``: target number of chunks selected per retrieval operation,
        bounded by the remaining overall budget (``min(doc_limit, remaining_budget)``).
      - ``total_doc_limit``: strict request-wide cap on accumulated unique chunks
        passed to synthesis.
      - ``fetch_limit``: candidate pool fetched before reranking (or hybrid RRF
        fusion). When ``0`` and a reranker is wired, derives
        ``OVERFETCH_FACTOR * effective_doc_limit``; always raised to at least
        ``effective_doc_limit``. Without a reranker, candidates are truncated to
        ``effective_doc_limit`` after deduplication.
      - ``max_hops``: maximum total retrieval hops (initial retrieval = Hop 1;
        each reflection follow-up batch counts as 1 logical hop; default ``1``).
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
        total_doc_limit: int = DEFAULT_TOTAL_DOC_LIMIT,
        rerank_diversity_mode: str = "none",
        rerank_diversity_lambda: float = 0.7,
        kw_index_client: Any = None,
        retrieval_mode: str = "vector",
        vector_weight: float = 1.0,
        keyword_weight: float = 1.0,
        reflection_prompt_id: str = REFLECTION_PROMPT_ID,
    ) -> None:
        if prompt_client is None:
            raise ValueError("prompt_client is required")
        if embeddings_client is None:
            raise ValueError("embeddings_client is required")
        if doc_embeddings_client is None:
            raise ValueError("doc_embeddings_client is required")
        if fetch_chunk is None or not callable(fetch_chunk):
            raise ValueError("fetch_chunk must be a callable")
        if (
            not isinstance(reflection_prompt_id, str)
            or not reflection_prompt_id.strip()
        ):
            raise ValueError(
                "reflection_prompt_id must be a non-empty string"
            )

        validate_retrieval_config(
            max_hops=max_hops,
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
        self.total_doc_limit = total_doc_limit
        self.rerank_diversity_mode = rerank_diversity_mode
        self.rerank_diversity_lambda = float(rerank_diversity_lambda)
        self.retrieval_mode = retrieval_mode
        self.vector_weight = float(vector_weight)
        self.keyword_weight = float(keyword_weight)
        self.reflection_prompt_id = reflection_prompt_id.strip()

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

    async def _get_vector_matches_strict(
        self,
        q: Query,
        concepts: list[str],
        *,
        base_fetch_limit: int | None = None,
        exclude_count: int = 0,
    ) -> list[Any]:
        """Dense retrieval with strict error propagation and task cleanup."""
        vectors = await q.get_vectors(concepts)
        if not vectors:
            return []

        effective_base_limit = (
            q.fetch_limit if base_fetch_limit is None else base_fetch_limit
        )
        per_concept_limit = (
            max(1, effective_base_limit // len(vectors)) + exclude_count
        )

        async def query_concept(vec: Any) -> list[Any]:
            return await self.doc_embeddings_client.query(
                vector=vec,
                limit=per_concept_limit,
                collection=q.collection,
            )

        results = await _gather_strict(*(query_concept(v) for v in vectors))

        seen: set[str] = set()
        chunk_matches: list[Any] = []
        for matches in results:
            for match in matches:
                chunk_id = getattr(match, "chunk_id", None)
                if _is_valid_chunk_id(chunk_id) and chunk_id not in seen:
                    seen.add(chunk_id)
                    chunk_matches.append(match)
        return chunk_matches

    @staticmethod
    def _deduplicate_matches(
        matches: list[Any],
        limit: int,
        exclude_chunk_ids: set[str] | frozenset[str] | None = None,
    ) -> list[Any]:
        seen: set[str] = set()
        excluded = exclude_chunk_ids or ()
        deduped: list[Any] = []
        for match in matches:
            chunk_id = getattr(match, "chunk_id", None)
            if (
                _is_valid_chunk_id(chunk_id)
                and chunk_id not in seen
                and chunk_id not in excluded
            ):
                seen.add(chunk_id)
                deduped.append(match)
                if len(deduped) >= limit:
                    break
        return deduped

    async def _retrieve_context(
        self,
        query: str,
        workspace: str,
        collection: str,
        doc_limit: int,
        fetch_limit: int,
        track_usage: Callable[[Any], None],
        explain_callback: Callable[[Any, str], Awaitable[None]] | None = None,
        *,
        session_id: str | None = None,
        q_uri: str | None = None,
        gnd_uri: str | None = None,
        exp_uri: str | None = None,
        foc_uri: str | None = None,
        exclude_chunk_ids: set[str] | frozenset[str] | None = None,
    ) -> tuple[list[str], list[str], bool]:
        """
        Execute a single document retrieval operation with strict error propagation.

        Reuses ``Query`` lower-level methods (``extract_concepts``,
        ``get_vectors``, ``get_keyword_matches``), ``rrf_fuse``, and
        ``mmr_select`` from ``document_rag`` without swallowing retrieval or
        chunk-fetch exceptions. When ``exclude_chunk_ids`` is supplied, already
        accumulated chunks are filtered out prior to candidate truncation,
        Librarian chunk fetching, reranking, and MMR selection.

        Returns:
            tuple: ``(docs, chunk_ids, reranked)`` where ``reranked`` is True
                when the reranker executed and emitted a Focus provenance node.
        """
        reranked = False

        effective_doc_limit = min(doc_limit, self.total_doc_limit)
        if self.reranker_client is not None:
            fl = fetch_limit or (OVERFETCH_FACTOR * effective_doc_limit)
            fetch_count = max(fl, effective_doc_limit)
        elif self.retrieval_mode == "hybrid":
            fetch_count = (
                max(fetch_limit, effective_doc_limit)
                if fetch_limit > 0
                else effective_doc_limit
            )
        else:
            fetch_count = effective_doc_limit

        excluded_ids = (
            frozenset(
                cid for cid in exclude_chunk_ids if _is_valid_chunk_id(cid)
            )
            if exclude_chunk_ids
            else frozenset()
        )
        excluded_count = len(excluded_ids)
        # Neither vector stores nor the keyword index support native chunk-ID
        # exclusion or pagination, so pad backend query limits by excluded_count
        # (naturally bounded by < total_doc_limit during orchestration) so
        # previously accumulated chunks cannot starve new candidates.
        backend_fetch_limit = fetch_count + excluded_count

        q = self._create_query(
            workspace=workspace,
            collection=collection,
            fetch_limit=backend_fetch_limit,
            track_usage=track_usage,
        )

        # Grounding: skip concept extraction LLM call in keyword-only mode
        if self.retrieval_mode == "keyword":
            concepts = [query]
        else:
            concepts = await q.extract_concepts(query)

        if explain_callback and q_uri and gnd_uri:
            cu = getattr(q, "concepts_usage", None)
            gnd_triples = set_graph(
                grounding_triples(
                    gnd_uri,
                    q_uri,
                    concepts,
                    in_token=cu.in_token if cu else None,
                    out_token=cu.out_token if cu else None,
                    model=cu.model if cu else None,
                ),
                GRAPH_RETRIEVAL,
            )
            await explain_callback(gnd_triples, gnd_uri)

        # Candidate retrieval (strict: any vector or keyword error fails request)
        if self.retrieval_mode == "keyword":
            raw_matches = await q.get_keyword_matches(query)
        elif self.retrieval_mode == "hybrid":
            vector_matches, keyword_matches = await _gather_strict(
                self._get_vector_matches_strict(
                    q,
                    concepts,
                    base_fetch_limit=fetch_count,
                    exclude_count=excluded_count,
                ),
                q.get_keyword_matches(query),
            )
            raw_matches = rrf_fuse(
                [vector_matches, keyword_matches],
                [self.vector_weight, self.keyword_weight],
                fetch_count,
                exclude_chunk_ids=excluded_ids or None,
            )
        else:
            raw_matches = await self._get_vector_matches_strict(
                q,
                concepts,
                base_fetch_limit=fetch_count,
                exclude_count=excluded_count,
            )

        candidate_limit = (
            fetch_count
            if self.reranker_client is not None
            else effective_doc_limit
        )
        chunk_matches = self._deduplicate_matches(
            raw_matches,
            candidate_limit,
            exclude_chunk_ids=excluded_ids or None,
        )

        # Strict sequential chunk content fetch matching Document RAG.
        # Propagates any librarian error without swallowing failures.
        docs: list[str] = []
        chunk_ids: list[str] = []
        for match in chunk_matches:
            content = await self.fetch_chunk(match.chunk_id)
            docs.append(content)
            chunk_ids.append(match.chunk_id)

        if explain_callback and gnd_uri and exp_uri:
            exp_triples = set_graph(
                docrag_exploration_triples(
                    exp_uri, gnd_uri, len(chunk_ids), chunk_ids,
                ),
                GRAPH_RETRIEVAL,
            )
            await explain_callback(exp_triples, exp_uri)

        # Optional cross-encoder reranking and MMR diversity selection
        if self.reranker_client is not None and docs:
            use_diversity = self.rerank_diversity_mode == "mmr"
            rerank_limit = len(docs) if use_diversity else effective_doc_limit

            results = await self.reranker_client.rerank(
                queries=[{"id": "0", "text": query}],
                documents=[
                    {"id": str(i), "text": d} for i, d in enumerate(docs)
                ],
                limit=rerank_limit,
            )

            source_docs = docs
            source_chunk_ids = chunk_ids
            validated_results = _validate_reranker_results(
                results, len(source_docs),
            )

            if not validated_results:
                # Empty reranker results are valid under RerankerResponse schema;
                # fall back to the top retrieved documents rather than synthesizing
                # with empty context, and do not emit a Focus node.
                logger.warning(
                    "Reranker returned no results for %d candidate documents; "
                    "preserving original top-%d retrieved documents",
                    len(source_docs),
                    effective_doc_limit,
                )
                docs = source_docs[:effective_doc_limit]
                chunk_ids = source_chunk_ids[:effective_doc_limit]
            else:
                if use_diversity:
                    candidates = [
                        RerankCandidate(
                            index=idx,
                            chunk_id=source_chunk_ids[idx],
                            text=source_docs[idx],
                            reranker_score=score,
                        )
                        for idx, score in validated_results
                    ]
                    selected_candidates = mmr_select(
                        candidates,
                        limit=effective_doc_limit,
                        lambda_mult=self.rerank_diversity_lambda,
                    )
                    docs = [c.text for c in selected_candidates]
                    chunk_ids = [c.chunk_id for c in selected_candidates]
                    selected_chunks_with_scores = [
                        {"chunk_id": c.chunk_id, "score": c.reranker_score}
                        for c in selected_candidates
                    ]
                else:
                    selected = validated_results[:effective_doc_limit]
                    docs = [source_docs[idx] for idx, _ in selected]
                    chunk_ids = [source_chunk_ids[idx] for idx, _ in selected]
                    selected_chunks_with_scores = [
                        {"chunk_id": source_chunk_ids[idx], "score": score}
                        for idx, score in selected
                    ]

                reranked = True

                if explain_callback and exp_uri and foc_uri and session_id:
                    foc_triples = set_graph(
                        docrag_chunk_selection_triples(
                            foc_uri,
                            exp_uri,
                            selected_chunks_with_scores,
                            session_id,
                        ),
                        GRAPH_RETRIEVAL,
                    )
                    await explain_callback(foc_triples, foc_uri)

        return docs, chunk_ids, reranked

    async def _reflect(
        self,
        query: str,
        documents: Sequence[str],
        previous_queries: Sequence[str] | None = None,
        track_usage: Callable[[Any], None] | None = None,
    ) -> ReflectionDecision:
        """
        Invoke the configured reflection prompt to decide whether the
        accumulated documents are sufficient or require follow-up queries.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if isinstance(documents, (str, bytes)) or not isinstance(
            documents, Sequence
        ):
            raise ValueError("documents must be a sequence of strings")

        doc_list = list(documents)
        for idx, doc in enumerate(doc_list):
            if not isinstance(doc, str):
                raise ValueError(
                    f"documents[{idx}] must be a string, "
                    f"got {type(doc).__name__}"
                )

        if previous_queries is None:
            prev_query_list: list[str] = []
        else:
            if isinstance(previous_queries, (str, bytes)) or not isinstance(
                previous_queries, Sequence
            ):
                raise ValueError(
                    "previous_queries must be a sequence of strings"
                )
            prev_query_list = list(previous_queries)
            for idx, prev_q in enumerate(prev_query_list):
                if not isinstance(prev_q, str):
                    raise ValueError(
                        f"previous_queries[{idx}] must be a string, "
                        f"got {type(prev_q).__name__}"
                    )

        result = await self.prompt_client.prompt(
            id=self.reflection_prompt_id,
            variables={
                "query": query,
                "documents": doc_list,
                "previous_queries": prev_query_list,
            },
        )
        if track_usage is not None and result is not None:
            track_usage(result)

        return parse_reflection_response(result)

    async def _synthesize(
        self,
        query: str,
        documents: list[str],
        track_usage: Callable[[Any], None],
        streaming: bool = False,
        chunk_callback: Callable[[str, bool], Awaitable[None]] | None = None,
    ) -> tuple[str, Any]:
        """Synthesize an answer from the retrieved documents."""
        if streaming and chunk_callback:
            accumulated_chunks: list[str] = []

            async def accumulating_callback(
                chunk: str, end_of_stream: bool,
            ) -> None:
                if chunk:
                    accumulated_chunks.append(chunk)
                await chunk_callback(chunk, end_of_stream)

            synthesis_result = await self.prompt_client.document_prompt(
                query=query,
                documents=documents,
                streaming=True,
                chunk_callback=accumulating_callback,
            )
            track_usage(synthesis_result)
            return "".join(accumulated_chunks), synthesis_result

        synthesis_result = await self.prompt_client.document_prompt(
            query=query,
            documents=documents,
        )
        track_usage(synthesis_result)
        text = synthesis_result.text if synthesis_result and synthesis_result.text else ""
        return text, synthesis_result

    async def _orchestrate_retrieval(
        self,
        query: str,
        workspace: str,
        collection: str,
        doc_limit: int,
        fetch_limit: int,
        track_usage: Callable[[Any], None],
        explain_callback: Callable[[Any, str], Awaitable[None]] | None = None,
        *,
        session_id: str | None = None,
        q_uri: str | None = None,
        gnd_uri: str | None = None,
        exp_uri: str | None = None,
        foc_uri: str | None = None,
    ) -> _OrchestrationResult:
        """
        Execute bounded iterative retrieval orchestration.

        Hop 1 runs the initial retrieval for the original user query. When
        ``max_hops > 1`` and document budget remains, invokes ``_reflect()``
        to decide whether to synthesize immediately or execute a sequential
        batch of follow-up queries belonging to the next logical hop.

        Multi-hop provenance is intentionally deferred to a future design;
        follow-up retrievals omit ``explain_callback`` and session-level URIs
        to avoid emitting misleading provenance or colliding with Hop 1 nodes.
        """
        acc = _AccumulatedContext(total_doc_limit=self.total_doc_limit)
        executed_query_keys: set[str] = {_normalize_query(query)}
        previous_queries: list[str] = []

        initial_doc_limit = min(doc_limit, acc.remaining_budget)
        hop1_docs, hop1_ids, initial_reranked = await self._retrieve_context(
            query=query,
            workspace=workspace,
            collection=collection,
            doc_limit=initial_doc_limit,
            fetch_limit=fetch_limit,
            track_usage=track_usage,
            explain_callback=explain_callback,
            session_id=session_id,
            q_uri=q_uri,
            gnd_uri=gnd_uri,
            exp_uri=exp_uri,
            foc_uri=foc_uri,
        )
        acc.add_many(hop1_ids, hop1_docs)
        hops_executed = 1

        if acc.remaining_budget <= 0:
            return _OrchestrationResult(
                docs=acc.docs,
                chunk_ids=acc.chunk_ids,
                initial_reranked=initial_reranked,
                hops_executed=hops_executed,
                termination_reason=_TERM_BUDGET_EXHAUSTED,
                executed_queries=(),
            )

        if self.max_hops == 1:
            return _OrchestrationResult(
                docs=acc.docs,
                chunk_ids=acc.chunk_ids,
                initial_reranked=initial_reranked,
                hops_executed=hops_executed,
                termination_reason=_TERM_MAX_HOPS_REACHED,
                executed_queries=(),
            )

        termination_reason = _TERM_MAX_HOPS_REACHED

        while hops_executed < self.max_hops:
            if acc.remaining_budget <= 0:
                termination_reason = _TERM_BUDGET_EXHAUSTED
                break

            decision = await self._reflect(
                query=query,
                documents=acc.docs,
                previous_queries=previous_queries,
                track_usage=track_usage,
            )

            if decision.status == REFLECTION_STATUS_SUFFICIENT:
                termination_reason = _TERM_SUFFICIENT
                break

            executable_queries: list[str] = []
            batch_keys: set[str] = set()
            for raw_fq in decision.follow_up_queries:
                fq = raw_fq.strip()
                if not fq:
                    continue
                norm_fq = _normalize_query(fq)
                if norm_fq in executed_query_keys or norm_fq in batch_keys:
                    continue
                batch_keys.add(norm_fq)
                executable_queries.append(fq)

            if not executable_queries:
                termination_reason = _TERM_NO_NEW_QUERIES
                break

            if len(executable_queries) > _MAX_FOLLOW_UP_QUERIES_PER_HOP:
                raise ValueError(
                    f"Reflection returned {len(executable_queries)} executable "
                    f"follow-up queries, exceeding the maximum allowed per hop "
                    f"({_MAX_FOLLOW_UP_QUERIES_PER_HOP})"
                )

            hops_executed += 1
            added_in_batch = 0

            for fq in executable_queries:
                remaining = acc.remaining_budget
                if remaining <= 0:
                    break

                executed_query_keys.add(_normalize_query(fq))
                previous_queries.append(fq)

                target_doc_limit = min(doc_limit, remaining)
                fq_docs, fq_ids, _ = await self._retrieve_context(
                    query=fq,
                    workspace=workspace,
                    collection=collection,
                    doc_limit=target_doc_limit,
                    fetch_limit=fetch_limit,
                    track_usage=track_usage,
                    explain_callback=None,
                    exclude_chunk_ids=frozenset(acc.chunks.keys()),
                )
                added_in_batch += acc.add_many(fq_ids, fq_docs)

            if acc.remaining_budget <= 0:
                termination_reason = _TERM_BUDGET_EXHAUSTED
                break

            if added_in_batch == 0:
                termination_reason = _TERM_NO_NEW_DOCUMENTS
                break

        return _OrchestrationResult(
            docs=acc.docs,
            chunk_ids=acc.chunk_ids,
            initial_reranked=initial_reranked,
            hops_executed=hops_executed,
            termination_reason=termination_reason,
            executed_queries=tuple(previous_queries),
        )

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

        When ``max_hops == 1``, executes initial retrieval and synthesis only
        without invoking reflection. When ``max_hops > 1``, iteratively reflects
        on accumulated documents and executes sequential follow-up queries until
        a stopping condition is reached, then synthesizes once from all
        accumulated unique documents.

        Returns:
            tuple: (answer_text, usage) where usage is a dict with
                   in_token, out_token, and model.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        collection = validate_collection(collection)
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

        session_id = str(uuid.uuid4())
        q_uri = docrag_question_uri(session_id)
        gnd_uri = docrag_grounding_uri(session_id)
        exp_uri = docrag_exploration_uri(session_id)
        foc_uri = docrag_focus_uri(session_id)
        syn_uri = docrag_synthesis_uri(session_id)
        timestamp = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )

        if explain_callback:
            q_triples = set_graph(
                docrag_question_triples(q_uri, query, timestamp),
                GRAPH_RETRIEVAL,
            )
            await explain_callback(q_triples, q_uri)

        orchestration = await self._orchestrate_retrieval(
            query=query,
            workspace=workspace,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            track_usage=track_usage,
            explain_callback=explain_callback,
            session_id=session_id,
            q_uri=q_uri,
            gnd_uri=gnd_uri,
            exp_uri=exp_uri,
            foc_uri=foc_uri,
        )

        resp, synthesis_result = await self._synthesize(
            query=query,
            documents=orchestration.docs,
            track_usage=track_usage,
            streaming=streaming,
            chunk_callback=chunk_callback,
        )

        synthesis_doc_id: str | None = None
        if save_answer_callback and resp:
            synthesis_doc_id = f"urn:trustgraph:multihop:{session_id}/answer"
            try:
                await save_answer_callback(synthesis_doc_id, resp)
                if self.verbose:
                    logger.debug(
                        f"Saved answer to librarian: {synthesis_doc_id}"
                    )
            except Exception as e:
                logger.warning(f"Failed to save answer to librarian: {e}")
                synthesis_doc_id = None

        if explain_callback:
            syn_parent = foc_uri if orchestration.initial_reranked else exp_uri
            syn_triples = set_graph(
                docrag_synthesis_triples(
                    syn_uri,
                    syn_parent,
                    document_id=synthesis_doc_id,
                    in_token=(
                        synthesis_result.in_token if synthesis_result else None
                    ),
                    out_token=(
                        synthesis_result.out_token if synthesis_result else None
                    ),
                    model=synthesis_result.model if synthesis_result else None,
                ),
                GRAPH_RETRIEVAL,
            )
            await explain_callback(syn_triples, syn_uri)

        usage = {
            "in_token": total_in if has_in else None,
            "out_token": total_out if has_out else None,
            "model": last_model,
        }

        return resp, usage
