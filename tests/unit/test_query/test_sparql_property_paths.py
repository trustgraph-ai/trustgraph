"""
SPARQL property paths (/ | ^ * + ? !).

rdflib answers each query over the same graph and serves as the oracle.
"""

import pytest
from types import SimpleNamespace

import rdflib

from trustgraph.query.sparql.algebra import (
    EvaluationError, materialise, _term_key,
)
from trustgraph.query.sparql.parser import (
    parse_sparql, rdflib_term_to_term, term_to_rdflib,
)

PREFIXES = """
PREFIX ex: <http://example.com/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
"""

GRAPH = rdflib.Graph().parse(format="turtle", data="""
@prefix ex: <http://example.com/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:Dog rdfs:subClassOf ex:Mammal .
ex:Mammal rdfs:subClassOf ex:Animal .
ex:rex a ex:Dog ; rdfs:label "Rex" .
ex:a ex:knows ex:b, ex:c ; ex:name "Ann" .
ex:b ex:knows ex:c ; ex:name "Bob" ; ex:nick "Bobby" .
ex:c ex:knows ex:d ; ex:name "Cem" .
ex:d ex:knows ex:b .
ex:e ex:name "Eve" .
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
@pytest.mark.parametrize("query", [
    "SELECT ?c WHERE { ex:rex a/rdfs:subClassOf* ?c }",
    "SELECT ?x WHERE { ?x a/rdfs:subClassOf* ex:Animal }",
    "SELECT ?x ?t WHERE { ?x a ?t . ?t rdfs:subClassOf+ ex:Animal }",
    "SELECT ?x ?y WHERE { ?x ex:knows/ex:name ?y }",
    "SELECT ?x WHERE { ?x ex:knows/ex:knows/ex:name 'Cem' }",
    "SELECT ?x ?y WHERE { ?x ^ex:knows ?y }",
    "SELECT ?x ?y WHERE { ?x ex:name|ex:nick ?y }",
    "SELECT ?x ?y WHERE { ?x !(ex:knows|ex:name) ?y }",
    "SELECT ?x ?y WHERE { ?x ex:knows+ ?y }",
    "SELECT ?x ?y WHERE { ?x ex:knows* ?y }",
    "SELECT ?x ?y WHERE { ?x ex:knows? ?y }",
    "SELECT ?y WHERE { ex:a ex:knows+ ?y }",
    "SELECT ?x WHERE { ?x ex:knows+ ex:d }",
    "SELECT ?x ?y WHERE { ?x (ex:knows/ex:knows)+ ?y }",
    "SELECT ?x ?y WHERE { ?x (ex:knows|^ex:knows)+ ?y }",
    "SELECT ?x WHERE { ?x ex:knows+ ?x }",
    "SELECT ?x WHERE { ?x ex:name ?n "
    "FILTER NOT EXISTS { ?x ex:knows+ ex:b } }",
    "SELECT ?x ?y WHERE { VALUES ?x { ex:a ex:c } ?x ex:knows+ ?y }",
])
async def test_matches_rdflib(query):
    expected = oracle(query)
    assert expected
    assert sorted(await run(query)) == sorted(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("query, found", [
    ("ASK { ex:a ex:knows+ ex:d }", True),
    ("ASK { ex:d ex:knows+ ex:a }", False),
    ("ASK { ex:a ex:knows* ex:a }", True),
    ("ASK { ex:a ex:knows+ ex:a }", False),
])
async def test_both_ends_given(query, found):
    parsed = parse_sparql(PREFIXES + query)
    solutions = await materialise(
        parsed.algebra, Store(GRAPH), collection="default",
    )
    assert bool(solutions) is found


@pytest.mark.asyncio
async def test_negated_inverse_is_refused():
    """rdflib's parser loses the IRI, so an answer would be wrong."""
    with pytest.raises(EvaluationError, match="negated property set"):
        await run("SELECT ?y WHERE { ex:Mammal !^ex:knows ?y }")


@pytest.mark.asyncio
async def test_limit_shortens_the_answer():
    query = "SELECT ?x ?y WHERE { ?x ex:knows+ ?y }"
    rows = await run(query, limit=3)
    assert len(rows) == 3
    assert set(rows) <= set(oracle(query))
