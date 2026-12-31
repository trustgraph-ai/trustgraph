"""
Row limits in the SPARQL evaluator.

The result limit must only shorten the final answer.  It must never cut a
pattern that feeds a join, filter or aggregate, and a scan that cannot be
completed must fail rather than return a partial answer.
"""

import pytest
from types import SimpleNamespace

import rdflib

from trustgraph.schema import Term, IRI, LITERAL
from trustgraph.query.sparql import algebra
from trustgraph.query.sparql.algebra import EvaluationError, materialise
from trustgraph.query.sparql.parser import parse_sparql

EX = "http://example.com/"


def term(value):
    if isinstance(value, int):
        return Term(type=LITERAL, value=str(value),
                    datatype="http://www.w3.org/2001/XMLSchema#integer")
    return Term(type=IRI, iri=EX + value)


def key(t):
    return None if t is None else t.iri if t.type == IRI else t.value


class Store:
    """In-memory triples service: obeys ``limit``, records what was read."""

    def __init__(self, triples):
        self.triples = [tuple(term(v) for v in t) for t in triples]
        self.limits = []
        self.read = 0

    async def query_gen(self, s=None, p=None, o=None, limit=20, **kwargs):
        self.limits.append(limit)
        sent = 0
        for t in self.triples:
            if sent >= limit:
                return
            if all(q is None or key(q) == key(v) for q, v in zip((s, p, o), t)):
                sent += 1
                self.read += 1
                yield SimpleNamespace(s=t[0], p=t[1], o=t[2])


async def run(store, query, limit=10000):
    parsed = parse_sparql(f"PREFIX ex: <{EX}> {query}")
    solutions = await materialise(
        parsed.algebra, store, collection="default", limit=limit,
    )
    return [
        tuple(key(sol.get(v)) for v in parsed.variables) for sol in solutions
    ]


def oracle(triples, query):
    """The same query answered by rdflib over the same triples."""
    g = rdflib.Graph()
    for t in triples:
        g.add(tuple(
            rdflib.Literal(v) if isinstance(v, int) else rdflib.URIRef(EX + v)
            for v in t
        ))
    return [
        tuple(None if v is None else str(v) for v in row)
        for row in g.query(f"PREFIX ex: <{EX}> {query}")
    ]


# 50 nodes, each with a type and a score; only the last three are flagged.
GRAPH = (
    [(f"n{i}", "type", "Thing") for i in range(50)]
    + [(f"n{i}", "score", i) for i in range(50)]
    + [(f"n{i}", "flag", "on") for i in (47, 48, 49)]
    + [(f"n{i}", "next", f"n{i + 1}") for i in range(49)]
    + [("n49", "next", "n49")]
)

COMPLETE = [
    "SELECT (COUNT(*) AS ?n) WHERE { ?s ex:score ?v }",
    "SELECT ?t (COUNT(?s) AS ?n) WHERE { ?s ex:type ?t } GROUP BY ?t",
    "SELECT (MAX(?v) AS ?m) WHERE { ?s ex:type ex:Thing . ?s ex:score ?v }",
    "SELECT ?s WHERE { ?s ex:type ex:Thing . ?s ex:flag ?f }",
    "SELECT ?s WHERE { ?s ex:score ?v FILTER(?v > 46) }",
    "SELECT ?s WHERE { ?s ex:score ?v FILTER EXISTS { ?s ex:flag ?f } }",
    "SELECT ?s WHERE { ?s ex:flag ?f MINUS { ?s ex:next ex:n49 } }",
    "SELECT ?s ?v WHERE { ?s ex:flag ?f OPTIONAL { ?s ex:score ?v } }",
    "SELECT ?s ?v WHERE { ?s ex:score ?v } ORDER BY DESC(?v) LIMIT 3",
    "SELECT DISTINCT ?t WHERE { ?s ex:type ?t }",
    "SELECT ?x WHERE { ?x ex:next ?x }",
    "SELECT ?s WHERE { { ?s ex:score ?v } { ?s ex:flag ?f } }",
]


class TestLimitDoesNotCutIntermediateRows:

    @pytest.mark.asyncio
    @pytest.mark.parametrize("query", COMPLETE)
    async def test_same_answer_as_rdflib(self, query):
        # The limit is below the size of the patterns, above the answers.
        got = await run(Store(GRAPH), query, limit=10)
        assert sorted(got, key=str) == sorted(oracle(GRAPH, query), key=str)

    @pytest.mark.asyncio
    async def test_limit_still_shortens_the_answer(self):
        got = await run(
            Store(GRAPH), "SELECT ?s ?v WHERE { ?s ex:score ?v }", limit=10,
        )
        assert len(got) == 10

    @pytest.mark.asyncio
    async def test_offset_is_not_taken_out_of_the_limit(self):
        got = await run(
            Store(GRAPH),
            "SELECT ?s WHERE { ?s ex:score ?v } LIMIT 5 OFFSET 8", limit=10,
        )
        assert len(got) == 5


class TestSmallQueriesStaySmall:

    @pytest.mark.asyncio
    async def test_limit_is_pushed_down_to_a_plain_scan(self):
        store = Store(GRAPH)
        await run(store, "SELECT ?s WHERE { ?s ex:score ?v } LIMIT 5")
        assert store.limits == [5]

    @pytest.mark.asyncio
    async def test_filter_stops_reading_when_it_has_enough(self):
        store = Store(GRAPH)
        got = await run(
            store, "SELECT ?s WHERE { ?s ex:score ?v FILTER(?v > 3) } LIMIT 2",
        )
        assert len(got) == 2
        assert store.read <= 7

    @pytest.mark.asyncio
    async def test_optional_filter_stops_querying_when_it_has_enough(self):
        store = Store(GRAPH)
        got = await run(
            store,
            "SELECT ?s ?v WHERE { ?s ex:type ?t OPTIONAL { ?s ex:score ?v "
            "FILTER NOT EXISTS { ?s ex:missing ?m } } } LIMIT 2",
        )
        assert len(got) == 2
        assert len(store.limits) <= 4

    @pytest.mark.asyncio
    async def test_construct_with_an_optional_filter_obeys_the_limit(self):
        parsed = parse_sparql(
            f"PREFIX ex: <{EX}> CONSTRUCT {{ ?s ex:is ?t }} WHERE {{ "
            "?s ex:type ?t OPTIONAL { ?s ex:score ?v FILTER(?v > 5) } }"
        )
        got = await materialise(
            parsed.algebra, Store(GRAPH), collection="default", limit=5,
        )
        assert len(got) == 5


class TestScanCap:

    @pytest.fixture(autouse=True)
    def small_cap(self, monkeypatch):
        monkeypatch.setattr(algebra, "MAX_PATTERN_ROWS", 20)

    @pytest.mark.asyncio
    async def test_incomplete_aggregate_is_an_error(self):
        with pytest.raises(EvaluationError, match="more than 20 triples"):
            await run(
                Store(GRAPH), "SELECT (COUNT(*) AS ?n) WHERE { ?s ex:score ?v }",
            )

    @pytest.mark.asyncio
    async def test_exactly_at_the_cap_is_complete(self):
        got = await run(
            Store(GRAPH[50:70]),
            "SELECT (COUNT(*) AS ?n) WHERE { ?s ex:score ?v }",
        )
        assert got == [("20",)]

    @pytest.mark.asyncio
    async def test_caller_with_enough_rows_is_not_refused(self):
        got = await run(
            Store(GRAPH), "SELECT ?s WHERE { ?s ex:score ?v } LIMIT 5",
        )
        assert len(got) == 5
