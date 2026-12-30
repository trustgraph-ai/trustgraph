"""
Comparing and ordering xsd:dateTime values that have different time zones.

rdflib answers each query over the same graph and serves as the oracle.
"""

import pytest
from types import SimpleNamespace

import rdflib

from trustgraph.query.sparql.algebra import materialise, _term_key
from trustgraph.query.sparql.parser import (
    parse_sparql, rdflib_term_to_term, term_to_rdflib,
)

PREFIXES = """
PREFIX ex: <http://example.com/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
"""

# In time order: ex:c 05:00Z, ex:b 05:30:00Z, ex:a 05:30:00.5Z, ex:d 06:00Z
GRAPH = rdflib.Graph().parse(format="turtle", data="""
@prefix ex: <http://example.com/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
ex:a ex:at "2026-03-01T05:30:00.5Z"^^xsd:dateTime .
ex:b ex:at "2026-02-28T21:30:00-08:00"^^xsd:dateTime .
ex:c ex:at "2026-03-01T10:00:00+05:00"^^xsd:dateTime .
ex:d ex:at "2026-03-01T06:00:00Z"^^xsd:dateTime .
""")


class Store:
    """In-memory triples service holding the triples of an rdflib graph."""

    def __init__(self, graph):
        self.triples = [
            tuple(rdflib_term_to_term(x) for x in t) for t in graph
        ]

    async def query_gen(self, s=None, p=None, o=None, limit=20, **kwargs):
        sent = 0
        for t in self.triples:
            if sent >= limit:
                return
            if all(
                q is None or _term_key(q) == _term_key(v)
                for q, v in zip((s, p, o), t)
            ):
                sent += 1
                yield SimpleNamespace(s=t[0], p=t[1], o=t[2])


async def run(query, limit=10000):
    parsed = parse_sparql(PREFIXES + query)
    solutions = await materialise(
        parsed.algebra, Store(GRAPH), collection="default", limit=limit,
    )
    return [
        tuple(
            term_to_rdflib(sol[v]).n3() if sol.get(v) is not None else None
            for v in parsed.variables
        )
        for sol in solutions
    ]


def oracle(query):
    """The same query answered by rdflib over the same graph."""
    return [
        tuple(None if x is None else x.n3() for x in row)
        for row in GRAPH.query(PREFIXES + query)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", [
    f'?t {op} "2026-03-01T05:30:00Z"^^xsd:dateTime'
    for op in ("=", "!=", "<", "<=", ">", ">=")
])
async def test_filter_matches_rdflib(condition):
    query = f"SELECT ?s WHERE {{ ?s ex:at ?t FILTER({condition}) }}"
    expected = oracle(query)
    assert expected
    assert sorted(await run(query)) == sorted(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("operator, names", [("IN", "c"), ("NOT IN", "abd")])
async def test_in_uses_the_same_equality(operator, names):
    rows = await run(f"""
        SELECT ?s WHERE {{ ?s ex:at ?t
            FILTER(?t {operator} ("2026-03-01T05:00:00Z"^^xsd:dateTime)) }}
    """)
    assert sorted(rows) == [
        (f"<http://example.com/{name}>",) for name in names
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("order, names", [
    ("?t", "cbad"), ("DESC(?t)", "dabc"),
])
async def test_order_by_time(order, names):
    query = f"SELECT ?s WHERE {{ ?s ex:at ?t }} ORDER BY {order}"
    assert await run(query) == [
        (f"<http://example.com/{name}>",) for name in names
    ]


@pytest.mark.asyncio
async def test_min_max():
    query = "SELECT (MIN(?t) AS ?a) (MAX(?t) AS ?b) WHERE { ?s ex:at ?t }"
    first, last = (await run(query))[0]
    assert first.startswith('"2026-03-01T10:00:00+05:00"')
    assert last.startswith('"2026-03-01T06:00:00')


@pytest.mark.asyncio
async def test_plain_string_still_compares_as_text():
    query = """
        SELECT ?s WHERE { ?s ex:at ?t FILTER(?t < "2026-03-01") }
    """
    assert await run(query) == [("<http://example.com/b>",)]
