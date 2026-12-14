from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ... schema import IRI, LITERAL

logger = logging.getLogger(__name__)

DEFAULT_TRIPLE_LIMIT = 200
DEFAULT_MAX_RERANKER_INPUT = 500
DEFAULT_QUERY = "What changed?"


def term_to_str(t):
    """Convert a schema Term to a display string."""
    if t is None:
        return ""
    if t.type == IRI:
        return t.iri
    if t.type == LITERAL:
        s = t.value
        if t.language:
            s += f"@{t.language}"
        return s
    return t.value or t.iri or ""


def format_triple(t):
    """Render a schema Triple (Term s/p/o) as readable text."""
    return f"{term_to_str(t.s)} {term_to_str(t.p)} {term_to_str(t.o)}"


class GraphDiffRag:

    def __init__(
        self,
        triples_client: Any,
        prompt_client: Any,
        reranker_client: Any | None = None,
        verbose: bool = False,
        triple_limit: int = DEFAULT_TRIPLE_LIMIT,
        max_reranker_input: int = DEFAULT_MAX_RERANKER_INPUT,
    ) -> None:
        if triples_client is None:
            raise ValueError("triples_client is required")
        if prompt_client is None:
            raise ValueError("prompt_client is required")

        self.triples_client = triples_client
        self.prompt_client = prompt_client
        self.reranker_client = reranker_client
        self.verbose = verbose
        self.triple_limit = triple_limit
        self.max_reranker_input = max_reranker_input

    async def _fetch_diff(
        self,
        named_graph: str,
        v1: str,
        v2: str,
        collection: str,
    ) -> tuple[list, list]:
        added, removed = await self.triples_client.diff(
            collection=collection,
            named_graph=named_graph,
            v1=v1,
            v2=v2,
        )

        if self.verbose:
            logger.debug(
                f"Diff v{v1}->v{v2}: {len(added)} added, "
                f"{len(removed)} removed"
            )

        return added, removed

    def _apply_limit(self, triples, limit):
        if limit and limit > 0 and len(triples) > limit:
            return triples[:limit]
        return triples

    async def _rerank_triples(self, query, triples, limit):
        if not self.reranker_client or not triples:
            return self._apply_limit(triples, limit)

        cap = self.max_reranker_input
        candidates = triples[:cap] if cap > 0 and len(triples) > cap else triples

        documents = [
            {"id": str(i), "text": format_triple(t)}
            for i, t in enumerate(candidates)
        ]

        results = await self.reranker_client.rerank(
            queries=[{"id": "q", "text": query}],
            documents=documents,
            limit=limit if limit > 0 else len(candidates),
        )

        ranked = [candidates[int(r.document_id)] for r in results
                  if int(r.document_id) < len(candidates)]

        if self.verbose:
            logger.debug(
                f"Reranker: {len(candidates)} candidates -> "
                f"{len(ranked)} selected"
            )

        return ranked

    async def query(
        self,
        query: str,
        named_graph: str,
        v1: str,
        v2: str,
        collection: str = "default",
        triple_limit: int = 0,
        streaming: bool = False,
        chunk_callback: Callable[[str, bool], Awaitable[None]] | None = None,
    ) -> tuple[str, dict[str, Any], int, int]:
        """Execute a graph diff RAG query.

        Returns:
            (answer_text, usage, added_count, removed_count)
        """
        if not query or not query.strip():
            query = DEFAULT_QUERY

        limit = triple_limit if triple_limit > 0 else self.triple_limit

        added, removed = await self._fetch_diff(
            named_graph=named_graph,
            v1=v1,
            v2=v2,
            collection=collection,
        )

        added_count = len(added)
        removed_count = len(removed)

        added = await self._rerank_triples(query, added, limit)
        removed = await self._rerank_triples(query, removed, limit)

        total_in = 0
        total_out = 0
        last_model = None

        def track_usage(result):
            nonlocal total_in, total_out, last_model
            if result is not None:
                if getattr(result, "in_token", None) is not None:
                    total_in += result.in_token
                if getattr(result, "out_token", None) is not None:
                    total_out += result.out_token
                if getattr(result, "model", None) is not None:
                    last_model = result.model

        added_dicts = [
            {"s": term_to_str(t.s), "p": term_to_str(t.p),
             "o": term_to_str(t.o)}
            for t in added
        ]
        removed_dicts = [
            {"s": term_to_str(t.s), "p": term_to_str(t.p),
             "o": term_to_str(t.o)}
            for t in removed
        ]

        variables = {
            "query": query,
            "v1": v1,
            "v2": v2,
            "added": added_dicts,
            "removed": removed_dicts,
        }

        if streaming and chunk_callback:
            accumulated: list[str] = []

            async def accumulating_callback(chunk, end_of_stream):
                accumulated.append(chunk)
                await chunk_callback(chunk, end_of_stream)

            result = await self.prompt_client.prompt(
                "graph-diff-rag",
                variables=variables,
                streaming=True,
                chunk_callback=accumulating_callback,
            )
            track_usage(result)
            answer = "".join(accumulated)
        else:
            result = await self.prompt_client.prompt(
                "graph-diff-rag",
                variables=variables,
            )
            track_usage(result)
            answer = result.text if result and result.text else ""

        usage = {
            "in_token": total_in or None,
            "out_token": total_out or None,
            "model": last_model,
        }

        return answer, usage, added_count, removed_count
