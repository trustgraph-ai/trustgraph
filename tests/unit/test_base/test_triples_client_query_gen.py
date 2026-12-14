"""
Unit tests for TriplesClient.query_gen error propagation.

query_gen runs the streaming request as a background task and yields
triples from a queue. If the request fails (error response, timeout),
the failure must surface to the consumer instead of leaving it waiting
on the queue forever.
"""

import asyncio

import pytest

from trustgraph.base.triples_client import TriplesClient
from trustgraph.schema import (
    TriplesQueryResponse, Triple, Term, Error, IRI, LITERAL,
)


def _triple(s, o):
    return Triple(
        s=Term(type=IRI, iri=s),
        p=Term(type=IRI, iri="http://example.com/p"),
        o=Term(type=LITERAL, value=o),
    )


def _client_with_responses(responses):
    """TriplesClient whose request() feeds responses to the recipient
    the way the request/response wrapper does."""

    client = TriplesClient()

    async def request(req, timeout=None, recipient=None):
        for resp in responses:
            if await recipient(resp):
                return resp

    client.request = request
    return client


async def _collect(gen):
    return [t async for t in gen]


async def _run(coro, timeout=2):
    """Await coro, failing the test (rather than raising TimeoutError,
    which would be indistinguishable from a propagated timeout) if it
    does not finish in time."""
    task = asyncio.ensure_future(coro)
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done:
        task.cancel()
        pytest.fail("query_gen consumer hung waiting for results")
    return task.result()


class TestTriplesClientQueryGen:

    async def test_yields_triples_across_batches(self):
        client = _client_with_responses([
            TriplesQueryResponse(
                triples=[_triple("http://example.com/a", "1")],
                is_final=False,
            ),
            TriplesQueryResponse(
                triples=[_triple("http://example.com/b", "2")],
                is_final=True,
            ),
        ])

        triples = await _run(_collect(client.query_gen(collection="c")))

        assert [t.s.iri for t in triples] == [
            "http://example.com/a", "http://example.com/b",
        ]

    async def test_error_response_raises_instead_of_hanging(self):
        client = _client_with_responses([
            TriplesQueryResponse(
                error=Error(type="triples-query-error", message="boom"),
                is_final=True,
            ),
        ])

        with pytest.raises(RuntimeError, match="boom"):
            await _run(_collect(client.query_gen(collection="c")))

    async def test_error_after_partial_batch_raises(self):
        client = _client_with_responses([
            TriplesQueryResponse(
                triples=[_triple("http://example.com/a", "1")],
                is_final=False,
            ),
            TriplesQueryResponse(
                error=Error(type="triples-query-error", message="boom"),
                is_final=True,
            ),
        ])

        seen = []

        async def consume():
            async for t in client.query_gen(collection="c"):
                seen.append(t)

        with pytest.raises(RuntimeError, match="boom"):
            await _run(consume())

        assert [t.s.iri for t in seen] == ["http://example.com/a"]

    async def test_request_timeout_propagates(self):
        client = TriplesClient()

        async def request(req, timeout=None, recipient=None):
            raise asyncio.TimeoutError()

        client.request = request

        with pytest.raises(asyncio.TimeoutError):
            await _run(_collect(client.query_gen(collection="c")))
