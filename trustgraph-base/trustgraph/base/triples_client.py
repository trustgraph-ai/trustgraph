from __future__ import annotations

import asyncio
from typing import Any

from . request_response_spec import RequestResponseSpec
from .. schema import TriplesQueryRequest, TriplesQueryResponse, Term, IRI, LITERAL, TRIPLE
from .. knowledge import Uri, Literal


class Triple:
    def __init__(self, s, p, o, g=None):
        self.s = s
        self.p = p
        self.o = o
        self.g = g


def to_value(x: Any) -> Any:
    """Convert schema Term to Uri or Literal."""
    if x.type == IRI:
        return Uri(x.iri)
    elif x.type == LITERAL:
        return Literal(x.value, language=x.language or None)
    # Fallback
    return Literal(x.value or x.iri)


def from_value(x: Any) -> Any:
    """Convert Uri, Literal, string, or Term to schema Term."""
    if x is None:
        return None
    if isinstance(x, Term):
        return x
    if isinstance(x, Uri):
        return Term(type=IRI, iri=str(x))
    elif isinstance(x, Literal):
        return Term(type=LITERAL, value=str(x), language=getattr(x, "language", None) or "")
    elif isinstance(x, str):
        # Detect IRIs by common prefixes
        if x.startswith("http://") or x.startswith("https://") or x.startswith("urn:"):
            return Term(type=IRI, iri=x)
        else:
            return Term(type=LITERAL, value=x)
    else:
        return Term(type=LITERAL, value=str(x))

class TriplesClient:

    async def query_gen(self, s=None, p=None, o=None, limit=20,
                        collection="default",
                        batch_size=20, timeout=30, g=None,
                        version=None, user_context=None):
        """Async generator yielding Triple objects as batches arrive."""
        queue = asyncio.Queue()
        done = False

        async def recipient(resp):
            if resp.error:
                raise RuntimeError(resp.error.message)

            batch = [
                Triple(v.s, v.p, v.o, v.g)
                for v in resp.triples
            ]
            await queue.put(batch)

            if resp.is_final:
                await queue.put(None)

            return resp.is_final

        async def run_request():
            # Forward request failures (error responses, timeouts) to the
            # consumer; otherwise it would wait on the queue forever.
            try:
                await self.request(
                    TriplesQueryRequest(
                        s=from_value(s),
                        p=from_value(p),
                        o=from_value(o),
                        limit=limit,
                        collection=collection,
                        streaming=True,
                        batch_size=batch_size,
                        g=g,
                        version=version or "",
                        user_context=user_context,
                    ),
                    timeout=timeout,
                    recipient=recipient,
                )
            except Exception as e:
                queue.put_nowait(e)
            finally:
                queue.put_nowait(None)

        # Launch the streaming request as a background task
        task = asyncio.ensure_future(run_request())

        try:
            while True:
                batch = await queue.get()
                if batch is None:
                    break
                if isinstance(batch, Exception):
                    raise batch
                for triple in batch:
                    yield triple
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    async def query(self, s=None, p=None, o=None, limit=20,
                    collection="default",
                    timeout=30, g=None,
                    user_context=None, version=None):

        resp = await self.request(
            TriplesQueryRequest(
                s = from_value(s),
                p = from_value(p),
                o = from_value(o),
                limit = limit,
                collection = collection,
                g = g,
                user_context = user_context,
                version = version or "",
            ),
            timeout=timeout
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        triples = [
            Triple(to_value(v.s), to_value(v.p), to_value(v.o), v.g)
            for v in resp.triples
        ]

        return triples

    async def query_terms(self, s=None, p=None, o=None, limit=20,
                    collection="default",
                    timeout=30, g=None,
                    user_context=None):

        resp = await self.request(
            TriplesQueryRequest(
                s = from_value(s),
                p = from_value(p),
                o = from_value(o),
                limit = limit,
                collection = collection,
                g = g,
                user_context = user_context,
            ),
            timeout=timeout
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.triples

    async def query_stream(self, s=None, p=None, o=None, limit=20,
                           collection="default",
                           batch_size=20, timeout=30,
                           batch_callback=None, g=None,
                           user_context=None, version=None):
        """
        Streaming triple query - calls callback for each batch as it arrives.

        Args:
            s, p, o: Triple pattern (None for wildcard)
            limit: Maximum total triples to return
            collection: Collection name
            batch_size: Triples per batch
            timeout: Request timeout in seconds
            batch_callback: Async callback(batch, is_final) called for each batch
            g: Graph filter. ""=default graph only, None=all graphs,
               or a specific graph IRI.

        Returns:
            List[Triple]: All triples (flattened) if no callback provided
        """
        all_triples = []

        async def recipient(resp):
            if resp.error:
                raise RuntimeError(resp.error.message)

            batch = [
                Triple(to_value(v.s), to_value(v.p), to_value(v.o), v.g)
                for v in resp.triples
            ]

            if batch_callback:
                await batch_callback(batch, resp.is_final)
            else:
                all_triples.extend(batch)

            return resp.is_final

        await self.request(
            TriplesQueryRequest(
                s=from_value(s),
                p=from_value(p),
                o=from_value(o),
                limit=limit,
                collection=collection,
                streaming=True,
                batch_size=batch_size,
                g=g,
                user_context=user_context,
                version=version or "",
            ),
            timeout=timeout,
            recipient=recipient,
        )

        if not batch_callback:
            return all_triples

    async def version_bump(self, collection, named_graph, description="",
                           timeout=30):

        resp = await self.request(
            TriplesQueryRequest(
                operation="version-bump",
                collection=collection,
                named_graph=named_graph,
                description=description,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.version

    async def version_map(self, collection, timeout=30):

        resp = await self.request(
            TriplesQueryRequest(
                operation="version-map",
                collection=collection,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.version_map

    async def version_list(self, collection, named_graph, timeout=30):

        resp = await self.request(
            TriplesQueryRequest(
                operation="version-list",
                collection=collection,
                named_graph=named_graph,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.version_log

    async def version_label(self, collection, named_graph, version, name,
                            timeout=30):

        resp = await self.request(
            TriplesQueryRequest(
                operation="version-label",
                collection=collection,
                named_graph=named_graph,
                version=version,
                name=name,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

    async def version_describe(self, collection, named_graph, version,
                               description, timeout=30):

        resp = await self.request(
            TriplesQueryRequest(
                operation="version-describe",
                collection=collection,
                named_graph=named_graph,
                version=version,
                description=description,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

    async def diff(self, collection, named_graph, v1, v2, timeout=60):

        resp = await self.request(
            TriplesQueryRequest(
                operation="diff",
                collection=collection,
                named_graph=named_graph,
                v1=v1,
                v2=v2,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.added, resp.removed

    async def revert(self, collection, named_graph, version, timeout=60):

        resp = await self.request(
            TriplesQueryRequest(
                operation="revert",
                collection=collection,
                named_graph=named_graph,
                version=version,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.version

    async def purge(self, collection, named_graph, version, timeout=120):

        resp = await self.request(
            TriplesQueryRequest(
                operation="purge",
                collection=collection,
                named_graph=named_graph,
                version=str(version),
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

    async def delete_triples(self, collection, named_graph, triples,
                             timeout=60):
        from .. schema import Triple as SchemaTriple

        resp = await self.request(
            TriplesQueryRequest(
                operation="delete",
                collection=collection,
                named_graph=named_graph,
                triples=[
                    SchemaTriple(
                        s=from_value(t.s), p=from_value(t.p), o=from_value(t.o),
                    )
                    for t in triples
                ],
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

    async def sync_triples(self, collection, named_graph, triples,
                           s_start=None, s_end=None, sync=True,
                           timeout=120):
        from .. schema import Triple as SchemaTriple

        resp = await self.request(
            TriplesQueryRequest(
                operation="sync-triples",
                collection=collection,
                named_graph=named_graph,
                triples=[
                    SchemaTriple(
                        s=from_value(t["s"]), p=from_value(t["p"]),
                        o=from_value(t["o"]),
                    )
                    for t in triples
                ],
                s_start=s_start,
                s_end=s_end,
                sync=sync,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp.version

    async def delete_by_pattern(self, collection, named_graph,
                                s=None, p=None, o=None, g=None,
                                timeout=60):

        resp = await self.request(
            TriplesQueryRequest(
                operation="delete",
                collection=collection,
                named_graph=named_graph,
                s=from_value(s),
                p=from_value(p),
                o=from_value(o),
                g=g,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)


class TriplesClientSpec(RequestResponseSpec):
    def __init__(
            self, request_name, response_name, optional=False,
    ):
        super(TriplesClientSpec, self).__init__(
            request_name = request_name,
            request_schema = TriplesQueryRequest,
            response_name = response_name,
            response_schema = TriplesQueryResponse,
            impl = TriplesClient,
            optional = optional,
        )

