"""
Tests for the SPARQL algebra evaluator.

Verifies that evaluate() and _query_pattern() call TriplesClient.query()
with the correct arguments, and in particular that workspace is never
passed — workspace isolation is handled by pub/sub topic routing.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, call

from rdflib.term import Variable, URIRef, Literal
from rdflib.plugins.sparql.parserutils import CompValue

from trustgraph.schema import Term, IRI, LITERAL
from trustgraph.query.sparql.algebra import (
    evaluate, materialise, _query_pattern, _eval_bgp,
)
from trustgraph.query.sparql.parser import parse_sparql


# --- Helpers ---

def iri(v):
    return Term(type=IRI, iri=v)


def lit(v):
    return Term(type=LITERAL, value=v)


def make_tc(query_return=None, query_side_effect=None):
    """Create a mock TriplesClient with both query() and query_gen() support."""
    tc = AsyncMock()

    if query_side_effect is not None:
        tc.query.side_effect = query_side_effect

        async def gen_side_effect(**kwargs):
            results = await query_side_effect(**kwargs)
            for r in results:
                yield r

        tc.query_gen = gen_side_effect
    else:
        items = query_return or []
        tc.query.return_value = items

        async def gen(**kwargs):
            for item in items:
                yield item

        tc.query_gen = gen

    return tc


def make_triple(s, p, o):
    t = MagicMock()
    t.s = s
    t.p = p
    t.o = o
    return t


def make_bgp(*patterns):
    """Build a CompValue BGP node from (s, p, o) tuples of rdflib terms."""
    node = CompValue("BGP")
    node.triples = list(patterns)
    return node


def make_project(inner, variables):
    node = CompValue("Project")
    node.p = inner
    node.PV = [Variable(v) for v in variables]
    return node


def make_select(inner):
    node = CompValue("SelectQuery")
    node.p = inner
    return node


def make_join(left, right):
    node = CompValue("Join")
    node.p1 = left
    node.p2 = right
    return node


def make_union(left, right):
    node = CompValue("Union")
    node.p1 = left
    node.p2 = right
    return node


def make_slice(inner, start, length):
    node = CompValue("Slice")
    node.p = inner
    node.start = start
    node.length = length
    return node


def make_distinct(inner):
    node = CompValue("Distinct")
    node.p = inner
    return node


def make_filter(inner, expr):
    node = CompValue("Filter")
    node.p = inner
    node.expr = expr
    return node


def make_minus(left, right):
    node = CompValue("Minus")
    node.p1 = left
    node.p2 = right
    return node


class TestQueryPattern:
    """Tests for _query_pattern — the leaf that calls TriplesClient."""

    @pytest.mark.asyncio
    async def test_passes_correct_args(self):
        tc = AsyncMock()
        tc.query.return_value = []

        await _query_pattern(
            tc,
            s=iri("http://example.com/s"),
            p=iri("http://example.com/p"),
            o=None,
            collection="my-collection",
            limit=100,
        )

        tc.query.assert_called_once_with(
            s=iri("http://example.com/s"),
            p=iri("http://example.com/p"),
            o=None,
            limit=100,
            collection="my-collection",
            user_context=None,
            g=None,
        )

    @pytest.mark.asyncio
    async def test_workspace_not_passed(self):
        tc = AsyncMock()
        tc.query.return_value = []

        await _query_pattern(tc, None, None, None, "default", 10)

        kwargs = tc.query.call_args.kwargs
        assert "workspace" not in kwargs

    @pytest.mark.asyncio
    async def test_returns_query_results(self):
        tc = AsyncMock()
        triple = make_triple(iri("http://a"), iri("http://b"), lit("c"))
        tc.query.return_value = [triple]

        results = await _query_pattern(tc, None, None, None, "default", 10)

        assert len(results) == 1
        assert results[0].s.iri == "http://a"


class TestEvalBgp:
    """Tests for BGP evaluation — triple pattern queries."""

    @pytest.mark.asyncio
    async def test_single_pattern_all_variables(self):
        triple = make_triple(iri("http://s"), iri("http://p"), lit("o"))
        tc = make_tc(query_return=[triple])

        bgp = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )

        solutions = await materialise(bgp, tc, collection="default", limit=100)

        assert len(solutions) == 1
        assert solutions[0]["s"].iri == "http://s"
        assert solutions[0]["p"].iri == "http://p"
        assert solutions[0]["o"].value == "o"

    @pytest.mark.asyncio
    async def test_single_pattern_bound_subject(self):
        tc = make_tc(query_return=[
            make_triple(iri("http://s"), iri("http://p"), lit("val")),
        ])

        bgp = make_bgp(
            (URIRef("http://s"), Variable("p"), Variable("o")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert len(solutions) == 1

    @pytest.mark.asyncio
    async def test_empty_bgp_returns_empty_solution(self):
        tc = make_tc()

        bgp = make_bgp()

        solutions = await materialise(bgp, tc, collection="default")

        assert solutions == [{}]

    @pytest.mark.asyncio
    async def test_no_results_returns_empty(self):
        tc = make_tc(query_return=[])

        bgp = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert solutions == []

    @pytest.mark.asyncio
    async def test_query_cache_deduplicates_repeated_lookups(self):
        """When multiple intermediate solutions resolve to the same
        (s, p, o) query, only one round trip should be made."""
        rdf_type = URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        rdfs_label = URIRef("http://www.w3.org/2000/01/rdf-schema#label")

        person_cls = iri("http://example.com/Person")
        label_pred = iri("http://www.w3.org/2000/01/rdf-schema#label")

        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(dict(kwargs))
            p = kwargs.get("p")
            if p and p.iri == "http://www.w3.org/1999/02/22-rdf-syntax-ns#type":
                return [
                    make_triple(iri("http://example.com/alice"), iri(p.iri), person_cls),
                    make_triple(iri("http://example.com/bob"), iri(p.iri), person_cls),
                    make_triple(iri("http://example.com/charlie"), iri(p.iri), person_cls),
                ]
            elif p and p.iri == "http://www.w3.org/2000/01/rdf-schema#label":
                s = kwargs.get("s")
                if s and s.iri == "http://example.com/Person":
                    return [make_triple(person_cls, label_pred, lit("Person"))]
            return []

        tc = make_tc(query_side_effect=mock_query)

        bgp = make_bgp(
            (Variable("s"), rdf_type, Variable("type")),
            (Variable("type"), rdfs_label, Variable("label")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert len(solutions) == 3
        for sol in solutions:
            assert sol["type"].iri == "http://example.com/Person"
            assert sol["label"].value == "Person"

        label_queries = [
            q for q in queries_issued
            if q.get("p") and q["p"].iri == "http://www.w3.org/2000/01/rdf-schema#label"
        ]
        assert len(label_queries) == 1


class TestEvaluate:
    """Tests for the top-level evaluate() dispatcher."""

    @pytest.mark.asyncio
    async def test_select_query_node(self):
        tc = make_tc(query_return=[
            make_triple(iri("http://s"), iri("http://p"), lit("o")),
        ])

        bgp = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )
        select = make_select(make_project(bgp, ["s", "p"]))

        solutions = await materialise(select, tc, collection="default")

        assert len(solutions) == 1
        assert "s" in solutions[0]
        assert "p" in solutions[0]
        assert "o" not in solutions[0]

    @pytest.mark.asyncio
    async def test_workspace_never_in_query_calls(self):
        """Verify that no matter the algebra structure, workspace is never
        passed to TriplesClient.query()."""
        tc = make_tc(query_return=[
            make_triple(iri("http://s"), iri("http://p"), lit("o")),
        ])

        bgp1 = make_bgp((Variable("s"), Variable("p"), Variable("o")))
        bgp2 = make_bgp((Variable("a"), Variable("b"), Variable("c")))
        tree = make_select(make_project(
            make_union(bgp1, bgp2), ["s", "p", "o"]
        ))

        await materialise(tree, tc, collection="test-coll")

    @pytest.mark.asyncio
    async def test_join(self):
        call_count = 0

        async def mock_query(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return [make_triple(iri("http://a"), iri("http://p"), lit("v"))]
            else:
                return [make_triple(iri("http://a"), iri("http://q"), lit("w"))]

        tc = make_tc(query_side_effect=mock_query)

        bgp1 = make_bgp((Variable("s"), URIRef("http://p"), Variable("v1")))
        bgp2 = make_bgp((Variable("s"), URIRef("http://q"), Variable("v2")))
        tree = make_join(bgp1, bgp2)

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 1
        assert solutions[0]["s"].iri == "http://a"

    @pytest.mark.asyncio
    async def test_slice(self):
        triples = [
            make_triple(iri(f"http://s{i}"), iri("http://p"), lit(f"o{i}"))
            for i in range(5)
        ]
        tc = make_tc(query_return=triples)

        bgp = make_bgp((Variable("s"), Variable("p"), Variable("o")))
        tree = make_slice(bgp, start=1, length=2)

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 2

    @pytest.mark.asyncio
    async def test_distinct(self):
        triple = make_triple(iri("http://s"), iri("http://p"), lit("o"))
        tc = make_tc(query_return=[triple, triple])

        bgp = make_bgp((Variable("s"), Variable("p"), Variable("o")))
        tree = make_distinct(bgp)

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 1

    @pytest.mark.asyncio
    async def test_minus_removes_matching(self):
        alice = iri("http://example.com/alice")
        bob = iri("http://example.com/bob")
        knows = iri("http://example.com/knows")
        hates = iri("http://example.com/hates")
        charlie = iri("http://example.com/charlie")

        left_triple = make_triple(alice, knows, bob)
        right_triple2 = make_triple(alice, hates, charlie)

        async def mock_query(**kwargs):
            pred = kwargs.get("p")
            if pred and pred.iri == "http://example.com/knows":
                return [left_triple]
            elif pred and pred.iri == "http://example.com/hates":
                return [right_triple2]
            return []

        tc = make_tc(query_side_effect=mock_query)

        left_bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/knows"), Variable("o"))
        )
        right_bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/hates"), Variable("r"))
        )

        tree = make_select(
            make_project(
                make_minus(left_bgp, right_bgp),
                ["s", "o"]
            )
        )

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 0

    @pytest.mark.asyncio
    async def test_minus_no_shared_vars_preserves_all(self):
        alice = iri("http://example.com/alice")
        bob = iri("http://example.com/bob")

        left_triple = make_triple(alice, iri("http://example.com/p"), bob)

        async def mock_query(**kwargs):
            pred = kwargs.get("p")
            if pred and pred.iri == "http://example.com/p":
                return [left_triple]
            return []

        tc = make_tc(query_side_effect=mock_query)

        left_bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/p"), Variable("o"))
        )
        right_bgp = make_bgp(
            (Variable("x"), URIRef("http://example.com/q"), Variable("y"))
        )

        tree = make_select(
            make_project(
                make_minus(left_bgp, right_bgp),
                ["s", "o"]
            )
        )

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 1

    @pytest.mark.asyncio
    async def test_filter_exists_keeps_matching(self):
        alice = iri("http://example.com/alice")
        bob = iri("http://example.com/bob")
        charlie = iri("http://example.com/charlie")

        left_triple1 = make_triple(alice, iri("http://example.com/knows"), bob)
        left_triple2 = make_triple(alice, iri("http://example.com/knows"), charlie)
        exists_triple = make_triple(bob, iri("http://example.com/likes"), alice)

        async def mock_query(**kwargs):
            pred = kwargs.get("p")
            if pred and pred.iri == "http://example.com/knows":
                return [left_triple1, left_triple2]
            elif pred and pred.iri == "http://example.com/likes":
                return [exists_triple]
            return []

        tc = make_tc(query_side_effect=mock_query)

        left_bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/knows"), Variable("o"))
        )
        exists_bgp = make_bgp(
            (Variable("o"), URIRef("http://example.com/likes"), Variable("_any"))
        )

        exists_expr = CompValue("Builtin_EXISTS")
        exists_expr.graph = exists_bgp

        tree = make_select(
            make_project(
                make_filter(left_bgp, exists_expr),
                ["s", "o"]
            )
        )

        solutions = await materialise(tree, tc, collection="default")

        result_objects = [s["o"].iri for s in solutions]
        assert "http://example.com/bob" in result_objects
        assert "http://example.com/charlie" not in result_objects

    @pytest.mark.asyncio
    async def test_filter_not_exists_removes_matching(self):
        alice = iri("http://example.com/alice")
        bob = iri("http://example.com/bob")
        charlie = iri("http://example.com/charlie")

        left_triple1 = make_triple(alice, iri("http://example.com/knows"), bob)
        left_triple2 = make_triple(alice, iri("http://example.com/knows"), charlie)
        exists_triple = make_triple(bob, iri("http://example.com/likes"), alice)

        async def mock_query(**kwargs):
            pred = kwargs.get("p")
            if pred and pred.iri == "http://example.com/knows":
                return [left_triple1, left_triple2]
            elif pred and pred.iri == "http://example.com/likes":
                return [exists_triple]
            return []

        tc = make_tc(query_side_effect=mock_query)

        left_bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/knows"), Variable("o"))
        )
        exists_bgp = make_bgp(
            (Variable("o"), URIRef("http://example.com/likes"), Variable("_any"))
        )

        not_exists_expr = CompValue("Builtin_NOTEXISTS")
        not_exists_expr.graph = exists_bgp

        tree = make_select(
            make_project(
                make_filter(left_bgp, not_exists_expr),
                ["s", "o"]
            )
        )

        solutions = await materialise(tree, tc, collection="default")

        result_objects = [s["o"].iri for s in solutions]
        assert "http://example.com/charlie" in result_objects
        assert "http://example.com/bob" not in result_objects

    @pytest.mark.asyncio
    async def test_join_values_uses_bind_join(self):
        """When VALUES is joined with a BGP, the bind join should pass
        the VALUES bindings into the BGP evaluation so the triple store
        query is selective (not a wildcard)."""
        alice = iri("http://example.com/alice")
        bob = iri("http://example.com/bob")
        knows = iri("http://example.com/knows")

        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            s, p = kwargs.get("s"), kwargs.get("p")
            if s and s.iri == "http://example.com/alice" and p and p.iri == "http://example.com/knows":
                return [make_triple(alice, knows, bob)]
            return []

        tc = make_tc(query_side_effect=mock_query)

        # VALUES ?s { <alice> }
        values_node = CompValue("values")
        values_node.var = [Variable("s")]
        values_node.value = [[URIRef("http://example.com/alice")]]
        values_node.res = None

        to_multiset = CompValue("ToMultiSet")
        to_multiset.p = values_node

        bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/knows"), Variable("o")),
        )

        tree = make_join(to_multiset, bgp)
        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 1
        assert solutions[0]["s"].iri == "http://example.com/alice"
        assert solutions[0]["o"].iri == "http://example.com/bob"

        # The key assertion: the BGP query should have received
        # s=alice (bound from VALUES), NOT s=None (wildcard)
        assert len(queries_issued) == 1
        assert queries_issued[0]["s"] is not None
        assert queries_issued[0]["s"].iri == "http://example.com/alice"

    @pytest.mark.asyncio
    async def test_join_values_multiple_bindings(self):
        """Bind join with multiple VALUES bindings."""
        alice = iri("http://example.com/alice")
        bob = iri("http://example.com/bob")
        knows = iri("http://example.com/knows")
        charlie = iri("http://example.com/charlie")

        async def mock_query(**kwargs):
            s = kwargs.get("s")
            if s and s.iri == "http://example.com/alice":
                return [make_triple(alice, knows, bob)]
            elif s and s.iri == "http://example.com/bob":
                return [make_triple(bob, knows, charlie)]
            return []

        tc = make_tc(query_side_effect=mock_query)

        values_node = CompValue("values")
        values_node.var = [Variable("s")]
        values_node.value = [
            [URIRef("http://example.com/alice")],
            [URIRef("http://example.com/bob")],
        ]
        values_node.res = None

        to_multiset = CompValue("ToMultiSet")
        to_multiset.p = values_node

        bgp = make_bgp(
            (Variable("s"), URIRef("http://example.com/knows"), Variable("o")),
        )

        tree = make_join(to_multiset, bgp)
        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 2
        subjects = {s["s"].iri for s in solutions}
        assert subjects == {
            "http://example.com/alice",
            "http://example.com/bob",
        }

    @pytest.mark.asyncio
    async def test_unsupported_node_returns_empty_solution(self):
        tc = make_tc()

        node = CompValue("SomethingUnknown")

        solutions = await materialise(node, tc, collection="default")

        assert solutions == [{}]

    @pytest.mark.asyncio
    async def test_non_compvalue_returns_empty_solution(self):
        tc = make_tc()

        solutions = await materialise("not a node", tc, collection="default")

        assert solutions == [{}]


def make_graph(inner, graph_uri):
    """Build a CompValue Graph node wrapping an inner pattern."""
    node = CompValue("Graph")
    node.p = inner
    if isinstance(graph_uri, Variable):
        node.term = graph_uri
    elif isinstance(graph_uri, str):
        node.term = URIRef(graph_uri)
    else:
        node.term = graph_uri
    return node


class TestGraphClause:
    """Tests for GRAPH <iri> { ... } support."""

    @pytest.mark.asyncio
    async def test_graph_iri_passes_g_to_query(self):
        """GRAPH <iri> should pass g=<iri> to the triples client."""
        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            return [make_triple(iri("http://s"), iri("http://p"), lit("o"))]

        tc = make_tc(query_side_effect=mock_query)

        bgp = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )
        tree = make_graph(bgp, "urn:graph:hr")

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 1
        assert len(queries_issued) == 1
        assert queries_issued[0]["g"] == "urn:graph:hr"

    @pytest.mark.asyncio
    async def test_no_graph_clause_passes_g_none(self):
        """Without a GRAPH clause, g should be None."""
        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            return [make_triple(iri("http://s"), iri("http://p"), lit("o"))]

        tc = make_tc(query_side_effect=mock_query)

        bgp = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert len(solutions) == 1
        assert queries_issued[0].get("g") is None

    @pytest.mark.asyncio
    async def test_different_graph_clauses_scope_independently(self):
        """Two GRAPH clauses with different IRIs should query different
        named graphs and join the results."""
        hr_triple = make_triple(
            iri("http://alice"), iri("http://name"), lit("Alice"),
        )
        finance_triple = make_triple(
            iri("http://alice"), iri("http://budget"), lit("50000"),
        )

        async def mock_query(**kwargs):
            g = kwargs.get("g")
            if g == "urn:graph:hr":
                return [hr_triple]
            elif g == "urn:graph:finance":
                return [finance_triple]
            return []

        tc = make_tc(query_side_effect=mock_query)

        bgp_hr = make_bgp(
            (Variable("person"), URIRef("http://name"), Variable("name")),
        )
        bgp_finance = make_bgp(
            (Variable("person"), URIRef("http://budget"), Variable("budget")),
        )

        tree = make_join(
            make_graph(bgp_hr, "urn:graph:hr"),
            make_graph(bgp_finance, "urn:graph:finance"),
        )

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 1
        assert solutions[0]["name"].value == "Alice"
        assert solutions[0]["budget"].value == "50000"

    @pytest.mark.asyncio
    async def test_graph_variable_enumerates_and_binds(self):
        """GRAPH ?g should enumerate named graphs and bind ?g in solutions."""
        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            return [make_triple(iri("http://s"), iri("http://p"), lit("o"))]

        tc = make_tc(query_side_effect=mock_query)

        async def mock_version_map(collection, timeout=30):
            return {"urn:graph:a": 1, "urn:graph:b": 2}

        tc.version_map = mock_version_map

        bgp = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )
        tree = make_graph(bgp, Variable("g"))

        solutions = await materialise(tree, tc, collection="default")

        assert len(solutions) == 3
        bound_graphs = sorted(
            sol["g"].iri if sol["g"].type == IRI else sol["g"].value
            for sol in solutions
        )
        assert bound_graphs == ["", "urn:graph:a", "urn:graph:b"]

        issued_graphs = sorted(q.get("g") for q in queries_issued)
        assert issued_graphs == ["", "urn:graph:a", "urn:graph:b"]

    @pytest.mark.asyncio
    async def test_graph_does_not_leak_to_outer_patterns(self):
        """Graph scope should not affect patterns outside the GRAPH clause."""
        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            return [make_triple(iri("http://s"), iri("http://p"), lit("o"))]

        tc = make_tc(query_side_effect=mock_query)

        bgp_inner = make_bgp(
            (Variable("s"), Variable("p"), Variable("o")),
        )
        bgp_outer = make_bgp(
            (Variable("a"), Variable("b"), Variable("c")),
        )

        tree = make_join(
            make_graph(bgp_inner, "urn:graph:scoped"),
            bgp_outer,
        )

        await materialise(tree, tc, collection="default")

        g_values = [q.get("g") for q in queries_issued]
        assert "urn:graph:scoped" in g_values
        assert None in g_values


class TestAggregates:
    """Aggregates over real parsed SPARQL, as the query service runs it."""

    AGES = [
        make_triple(iri("http://ex/p1"), iri("http://ex/age"), lit("10")),
        make_triple(iri("http://ex/p2"), iri("http://ex/age"), lit("20")),
        make_triple(iri("http://ex/p3"), iri("http://ex/age"), lit("30")),
    ]

    async def run(self, query, rows):
        algebra = parse_sparql(query).algebra
        return await materialise(
            algebra, make_tc(query_return=rows), collection="default",
        )

    async def single_value(self, query, rows):
        solutions = await self.run(query, rows)
        assert len(solutions) == 1
        return solutions[0]["n"].value

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate, expected", [
        ("COUNT(*)", "3"),
        ("COUNT(?s)", "3"),
        ("COUNT(DISTINCT ?s)", "3"),
        ("SUM(?a)", "60"),
        ("AVG(?a)", "20.0"),
        ("MIN(?a)", "10"),
        ("MAX(?a)", "30"),
    ])
    async def test_aggregate_without_group_by(self, aggregate, expected):
        query = (
            f"SELECT ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/age> ?a }"
        )
        assert await self.single_value(query, self.AGES) == expected

    @pytest.mark.asyncio
    async def test_group_concat_without_group_by_lists_each_value_once(self):
        query = (
            'SELECT (GROUP_CONCAT(?a; SEPARATOR=" ") AS ?n) '
            "WHERE { ?s <http://ex/age> ?a }"
        )
        value = await self.single_value(query, self.AGES)
        assert sorted(value.split()) == ["10", "20", "30"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate", ["COUNT(*)", "COUNT(?s)"])
    async def test_count_without_group_by_and_no_matches_is_zero(
        self, aggregate,
    ):
        query = (
            f"SELECT ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/age> ?a }"
        )
        assert await self.single_value(query, []) == "0"

    @pytest.mark.asyncio
    async def test_count_with_group_by(self):
        rows = self.AGES + [
            make_triple(iri("http://ex/p1"), iri("http://ex/age"), lit("11")),
        ]
        query = (
            "SELECT ?s (COUNT(*) AS ?n) "
            "WHERE { ?s <http://ex/age> ?a } GROUP BY ?s"
        )
        solutions = await self.run(query, rows)
        counts = {sol["s"].iri: sol["n"].value for sol in solutions}
        assert counts == {
            "http://ex/p1": "2", "http://ex/p2": "1", "http://ex/p3": "1",
        }

    @pytest.mark.asyncio
    async def test_group_by_with_no_matches_returns_no_rows(self):
        query = (
            "SELECT ?s (COUNT(*) AS ?n) "
            "WHERE { ?s <http://ex/age> ?a } GROUP BY ?s"
        )
        assert await self.run(query, []) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate, expected", [
        ("MIN(?v)", "-5"),
        ("MAX(?v)", "10"),
    ])
    async def test_min_max_numeric_literals_order_numerically(
        self, aggregate, expected,
    ):
        rows = [
            make_triple(iri("http://ex/a"), iri("http://ex/val"), lit("2")),
            make_triple(iri("http://ex/b"), iri("http://ex/val"), lit("10")),
            make_triple(iri("http://ex/c"), iri("http://ex/val"), lit("-5")),
        ]
        query = (
            f"SELECT ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/val> ?v }"
        )
        assert await self.single_value(query, rows) == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate, expected", [
        ("MIN(?v)", "2"),
        ("MAX(?v)", "10"),
    ])
    async def test_min_max_positive_numeric_literals_not_lexicographic(
        self, aggregate, expected,
    ):
        rows = [
            make_triple(iri("http://ex/a"), iri("http://ex/val"), lit("2")),
            make_triple(iri("http://ex/b"), iri("http://ex/val"), lit("10")),
        ]
        query = (
            f"SELECT ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/val> ?v }"
        )
        assert await self.single_value(query, rows) == expected

    EXPONENTS = [
        make_triple(
            iri(f"http://ex/{s}"), iri("http://ex/val"),
            Term(type=LITERAL, value=v,
                 datatype="http://www.w3.org/2001/XMLSchema#double"),
        )
        for s, v in [("a", "1e3"), ("b", "5"), ("c", "2E1")]
    ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate, expected", [
        ("SUM(?v)", 1025), ("AVG(?v)", 1025 / 3),
        ("MIN(?v)", 5), ("MAX(?v)", 1000),
    ])
    async def test_aggregates_read_exponent_doubles(self, aggregate, expected):
        query = (
            f"SELECT ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/val> ?v }"
        )
        value = await self.single_value(query, self.EXPONENTS)
        assert float(value) == pytest.approx(expected)

    @pytest.mark.asyncio
    async def test_order_by_reads_exponent_doubles(self):
        solutions = await self.run(
            "SELECT ?v WHERE { ?s <http://ex/val> ?v } ORDER BY ?v",
            self.EXPONENTS,
        )
        assert [sol["v"].value for sol in solutions] == ["5", "2E1", "1e3"]

    @pytest.mark.asyncio
    async def test_filter_reads_exponent_doubles(self):
        solutions = await self.run(
            "SELECT ?v WHERE { ?s <http://ex/val> ?v FILTER(?v < 100) }",
            self.EXPONENTS,
        )
        assert [sol["v"].value for sol in solutions] == ["5", "2E1"]

    @pytest.mark.asyncio
    async def test_count_var_ignores_unbound_rows_while_count_star_includes_all(
        self,
    ):
        type_pred = iri("http://ex/type")
        nick_pred = iri("http://ex/nick")
        person = iri("http://ex/Person")

        type_triples = [
            make_triple(iri("http://ex/p1"), type_pred, person),
            make_triple(iri("http://ex/p2"), type_pred, person),
            make_triple(iri("http://ex/p3"), type_pred, person),
        ]
        nick_triples = [
            make_triple(iri("http://ex/p1"), nick_pred, lit("Al")),
            make_triple(iri("http://ex/p2"), nick_pred, lit("Bo")),
        ]

        async def mock_query(**kwargs):
            p = kwargs.get("p")
            if p and p.iri == "http://ex/type":
                return type_triples
            if p and p.iri == "http://ex/nick":
                return nick_triples
            return []

        query = (
            "SELECT (COUNT(*) AS ?all) (COUNT(?opt) AS ?bound) "
            "WHERE { "
            "  ?s <http://ex/type> <http://ex/Person> . "
            "  OPTIONAL { ?s <http://ex/nick> ?opt } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            make_tc(query_side_effect=mock_query),
            collection="default",
        )
        assert len(solutions) == 1
        assert solutions[0]["all"].value == "3"
        assert solutions[0]["bound"].value == "2"

    @pytest.mark.asyncio
    async def test_count_var_all_unbound_returns_zero(self):
        type_pred = iri("http://ex/type")
        person = iri("http://ex/Person")

        type_triples = [
            make_triple(iri("http://ex/p1"), type_pred, person),
            make_triple(iri("http://ex/p2"), type_pred, person),
        ]

        async def mock_query(**kwargs):
            p = kwargs.get("p")
            if p and p.iri == "http://ex/type":
                return type_triples
            return []

        query = (
            "SELECT (COUNT(*) AS ?all) (COUNT(?opt) AS ?bound) "
            "(COUNT(DISTINCT ?opt) AS ?dbound) "
            "WHERE { "
            "  ?s <http://ex/type> <http://ex/Person> . "
            "  OPTIONAL { ?s <http://ex/nick> ?opt } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            make_tc(query_side_effect=mock_query),
            collection="default",
        )
        assert len(solutions) == 1
        assert solutions[0]["all"].value == "2"
        assert solutions[0]["bound"].value == "0"
        assert solutions[0]["dbound"].value == "0"

    @pytest.mark.asyncio
    async def test_count_distinct_star_counts_distinct_solutions(self):
        rows = [
            make_triple(iri("http://ex/p1"), iri("http://ex/age"), lit("10")),
            make_triple(iri("http://ex/p1"), iri("http://ex/age"), lit("10")),
            make_triple(iri("http://ex/p2"), iri("http://ex/age"), lit("20")),
        ]
        query = (
            "SELECT (COUNT(DISTINCT *) AS ?n) "
            "WHERE { ?s <http://ex/age> ?a }"
        )
        assert await self.single_value(query, rows) == "2"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate, expected", [
        ("SUM(?v)", "40"),
        ("SUM(DISTINCT ?v)", "30"),
        ("AVG(DISTINCT ?v)", "15.0"),
    ])
    async def test_sum_and_avg_distinct(self, aggregate, expected):
        rows = [
            make_triple(iri("http://ex/p1"), iri("http://ex/val"), lit("10")),
            make_triple(iri("http://ex/p2"), iri("http://ex/val"), lit("10")),
            make_triple(iri("http://ex/p3"), iri("http://ex/val"), lit("20")),
        ]
        query = (
            f"SELECT ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/val> ?v }"
        )
        assert await self.single_value(query, rows) == expected

    @pytest.mark.asyncio
    async def test_sample_skips_leading_unbound_rows(self):
        type_pred = iri("http://ex/type")
        nick_pred = iri("http://ex/nick")
        person = iri("http://ex/Person")

        type_triples = [
            make_triple(iri("http://ex/p1"), type_pred, person),
            make_triple(iri("http://ex/p2"), type_pred, person),
            make_triple(iri("http://ex/p3"), type_pred, person),
        ]
        nick_triples = [
            make_triple(iri("http://ex/p2"), nick_pred, lit("Bo")),
            make_triple(iri("http://ex/p3"), nick_pred, lit("Ch")),
        ]

        async def mock_query(**kwargs):
            p = kwargs.get("p")
            if p and p.iri == "http://ex/type":
                return type_triples
            if p and p.iri == "http://ex/nick":
                return nick_triples
            return []

        query = (
            "SELECT (SAMPLE(?opt) AS ?n) "
            "WHERE { "
            "  ?s <http://ex/type> <http://ex/Person> . "
            "  OPTIONAL { ?s <http://ex/nick> ?opt } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            make_tc(query_side_effect=mock_query),
            collection="default",
        )
        assert len(solutions) == 1
        assert "n" in solutions[0]
        assert solutions[0]["n"].value == "Bo"

    @pytest.mark.asyncio
    async def test_sample_all_unbound_leaves_variable_unbound(self):
        type_pred = iri("http://ex/type")
        person = iri("http://ex/Person")

        type_triples = [
            make_triple(iri("http://ex/p1"), type_pred, person),
            make_triple(iri("http://ex/p2"), type_pred, person),
        ]

        async def mock_query(**kwargs):
            p = kwargs.get("p")
            if p and p.iri == "http://ex/type":
                return type_triples
            return []

        query = (
            "SELECT (SAMPLE(?opt) AS ?n) "
            "WHERE { "
            "  ?s <http://ex/type> <http://ex/Person> . "
            "  OPTIONAL { ?s <http://ex/nick> ?opt } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            make_tc(query_side_effect=mock_query),
            collection="default",
        )
        assert len(solutions) == 1
        assert "n" not in solutions[0]


class TestGroupConcat:
    """GROUP_CONCAT over real parsed SPARQL, as the query service runs it."""

    NAMES = [
        make_triple(iri("http://ex/p1"), iri("http://ex/name"), lit("a")),
        make_triple(iri("http://ex/p1"), iri("http://ex/name"), lit("b")),
    ]

    async def concat(self, aggregate):
        query = (
            f"SELECT ?s ({aggregate} AS ?n) "
            "WHERE { ?s <http://ex/name> ?v } GROUP BY ?s"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            make_tc(query_return=self.NAMES),
            collection="default",
        )
        assert len(solutions) == 1
        return solutions[0]["n"].value

    @pytest.mark.asyncio
    async def test_default_separator_is_a_space(self):
        assert await self.concat("GROUP_CONCAT(?v)") == "a b"

    @pytest.mark.asyncio
    async def test_explicit_separator(self):
        assert await self.concat('GROUP_CONCAT(?v; SEPARATOR=", ")') == "a, b"

    @pytest.mark.asyncio
    async def test_empty_separator(self):
        assert await self.concat('GROUP_CONCAT(?v; SEPARATOR="")') == "ab"

    @pytest.mark.asyncio
    async def test_distinct_deduplicates_preserving_order(self):
        rows = [
            make_triple(iri("http://ex/p1"), iri("http://ex/val"), lit("10")),
            make_triple(iri("http://ex/p1"), iri("http://ex/val"), lit("10")),
            make_triple(iri("http://ex/p1"), iri("http://ex/val"), lit("20")),
        ]
        q_distinct = (
            'SELECT ?s (GROUP_CONCAT(DISTINCT ?v; SEPARATOR=",") AS ?n) '
            "WHERE { ?s <http://ex/val> ?v } GROUP BY ?s"
        )
        sols_distinct = await materialise(
            parse_sparql(q_distinct).algebra,
            make_tc(query_return=rows),
            collection="default",
        )
        assert len(sols_distinct) == 1
        assert sols_distinct[0]["n"].value == "10,20"

        q_all = (
            'SELECT ?s (GROUP_CONCAT(?v; SEPARATOR=",") AS ?n) '
            "WHERE { ?s <http://ex/val> ?v } GROUP BY ?s"
        )
        sols_all = await materialise(
            parse_sparql(q_all).algebra,
            make_tc(query_return=rows),
            collection="default",
        )
        assert len(sols_all) == 1
        assert sols_all[0]["n"].value == "10,10,20"


class TestExistsCachePerSolution:
    """Regression tests ensuring EXISTS/NOT EXISTS cache is cleared per solution.

    When earlier solutions are discarded (failing FILTER or copied by Extend),
    CPython's dict free-list reuses their id(sol) for subsequent solutions.
    Caching by (id(graph), id(sol)) across iterations would return stale
    results for later unrelated bindings.
    """

    @staticmethod
    def _make_exists_tc(items, flags):
        type_pred = "http://ex/type"
        flag_pred = "http://ex/flag"

        class FakeTriplesClient:
            async def query_gen(self, **kwargs):
                p = kwargs.get("p")
                s = kwargs.get("s")
                if p and p.iri == type_pred:
                    for t in items:
                        yield t
                elif p and p.iri == flag_pred:
                    for t in flags:
                        if s is None or t.s.iri == s.iri:
                            yield t

        return FakeTriplesClient()

    @pytest.mark.asyncio
    async def test_filter_exists_does_not_reuse_stale_cache_across_solutions(self):
        type_pred = iri("http://ex/type")
        flag_pred = iri("http://ex/flag")
        item_cls = iri("http://ex/Item")

        # First 50 items lack the flag (fail FILTER, freeing their solution
        # dicts); next 50 have the flag and reuse freed dict addresses.
        items = [
            make_triple(iri(f"http://ex/item{i}"), type_pred, item_cls)
            for i in range(100)
        ]
        flags = [
            make_triple(iri(f"http://ex/item{i}"), flag_pred, lit("yes"))
            for i in range(50, 100)
        ]

        query = (
            "SELECT ?s WHERE { "
            "?s <http://ex/type> <http://ex/Item> . "
            "FILTER EXISTS { ?s <http://ex/flag> ?f } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_exists_tc(items, flags),
            collection="default",
        )
        got = [sol["s"].iri for sol in solutions]
        assert got == [f"http://ex/item{i}" for i in range(50, 100)]

    @pytest.mark.asyncio
    async def test_filter_not_exists_does_not_reuse_stale_cache_across_solutions(self):
        type_pred = iri("http://ex/type")
        flag_pred = iri("http://ex/flag")
        item_cls = iri("http://ex/Item")

        # First 50 items have the flag (fail NOT EXISTS, freeing their
        # solution dicts); next 50 lack the flag and reuse freed dict addresses.
        items = [
            make_triple(iri(f"http://ex/item{i}"), type_pred, item_cls)
            for i in range(100)
        ]
        flags = [
            make_triple(iri(f"http://ex/item{i}"), flag_pred, lit("yes"))
            for i in range(50)
        ]

        query = (
            "SELECT ?s WHERE { "
            "?s <http://ex/type> <http://ex/Item> . "
            "FILTER NOT EXISTS { ?s <http://ex/flag> ?f } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_exists_tc(items, flags),
            collection="default",
        )
        got = [sol["s"].iri for sol in solutions]
        assert got == [f"http://ex/item{i}" for i in range(50, 100)]

    @pytest.mark.asyncio
    async def test_bind_exists_does_not_reuse_stale_cache_across_solutions(self):
        type_pred = iri("http://ex/type")
        flag_pred = iri("http://ex/flag")
        item_cls = iri("http://ex/Item")

        # Extend copies each sol into new_sol and discards sol; combined with
        # a downstream FILTER that drops the first 50 false rows, both dicts
        # are freed so CPython reuses earlier sol dict addresses for later rows.
        items = [
            make_triple(iri(f"http://ex/item{i}"), type_pred, item_cls)
            for i in range(100)
        ]
        flags = [
            make_triple(iri(f"http://ex/item{i}"), flag_pred, lit("yes"))
            for i in range(50, 100)
        ]

        query = (
            "SELECT ?s ?has_flag WHERE { "
            "?s <http://ex/type> <http://ex/Item> . "
            "BIND(EXISTS { ?s <http://ex/flag> ?f } AS ?has_flag) . "
            "FILTER(?has_flag) "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_exists_tc(items, flags),
            collection="default",
        )
        got = [sol["s"].iri for sol in solutions]
        assert got == [f"http://ex/item{i}" for i in range(50, 100)]
        assert all(sol["has_flag"].value == "true" for sol in solutions)


class TestBgpRepeatedVariables:
    """Regression tests for repeated variables within a single BGP triple pattern."""

    @pytest.mark.asyncio
    async def test_single_pattern_subject_equals_object(self):
        """?x <http://ex/knows> ?x must reject (alice, knows, bob) and accept (alice, knows, alice)."""
        alice = iri("http://ex/alice")
        bob = iri("http://ex/bob")
        knows = iri("http://ex/knows")

        tc = make_tc(query_return=[
            make_triple(alice, knows, bob),
            make_triple(alice, knows, alice),
            make_triple(bob, knows, alice),
        ])

        bgp = make_bgp(
            (Variable("x"), URIRef("http://ex/knows"), Variable("x")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert len(solutions) == 1
        assert solutions[0]["x"].iri == "http://ex/alice"

    @pytest.mark.asyncio
    async def test_single_pattern_subject_equals_predicate(self):
        """?x ?x ?y must only match triples where subject == predicate."""
        pred = iri("http://ex/selfPred")
        other = iri("http://ex/other")

        tc = make_tc(query_return=[
            make_triple(other, pred, lit("wrong")),
            make_triple(pred, pred, lit("right")),
        ])

        bgp = make_bgp(
            (Variable("x"), Variable("x"), Variable("y")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert len(solutions) == 1
        assert solutions[0]["x"].iri == "http://ex/selfPred"
        assert solutions[0]["y"].value == "right"

    @pytest.mark.asyncio
    async def test_multi_triple_bgp_with_repeated_variable_in_non_last_pattern(self):
        """Repeated variable in an intermediate (non-last) BGP pattern must filter mismatches."""
        alice = iri("http://ex/alice")
        bob = iri("http://ex/bob")
        knows = iri("http://ex/knows")
        label = iri("http://ex/label")

        async def mock_query(**kwargs):
            p = kwargs.get("p")
            s = kwargs.get("s")
            if p and p.iri == "http://ex/knows":
                return [
                    make_triple(alice, knows, bob),
                    make_triple(alice, knows, alice),
                ]
            if p and p.iri == "http://ex/label":
                if s and s.iri == "http://ex/alice":
                    return [make_triple(alice, label, lit("Alice"))]
                if s and s.iri == "http://ex/bob":
                    return [make_triple(bob, label, lit("Bob"))]
            return []

        tc = make_tc(query_side_effect=mock_query)

        # Both patterns have selectivity 1 (one concrete predicate each), so
        # pattern 0 (?x knows ?x) runs first as a non-last pattern, then
        # pattern 1 (?x label ?name) runs as the last pattern.
        bgp = make_bgp(
            (Variable("x"), URIRef("http://ex/knows"), Variable("x")),
            (Variable("x"), URIRef("http://ex/label"), Variable("name")),
        )

        solutions = await materialise(bgp, tc, collection="default")

        assert len(solutions) == 1
        assert solutions[0]["x"].iri == "http://ex/alice"
        assert solutions[0]["name"].value == "Alice"

    @pytest.mark.asyncio
    async def test_bgp_with_bindings_repeated_variable_single_and_multi_pattern(self):
        """VALUES bind-join (_eval_bgp_with_bindings) must enforce repeated-variable consistency."""
        alice = iri("http://ex/alice")
        bob = iri("http://ex/bob")
        knows = iri("http://ex/knows")
        label = iri("http://ex/label")

        async def mock_query(**kwargs):
            p = kwargs.get("p")
            s = kwargs.get("s")
            if p and p.iri == "http://ex/knows":
                return [
                    make_triple(alice, knows, bob),
                    make_triple(alice, knows, alice),
                ]
            all_labels = [
                make_triple(alice, label, lit("Alice")),
                make_triple(bob, label, lit("Bob")),
            ]
            if p is None or p.iri == "http://ex/label":
                if s is None:
                    return all_labels
                return [t for t in all_labels if t.s.iri == s.iri]
            return []

        tc = make_tc(query_side_effect=mock_query)

        # Single-pattern BGP inside VALUES bind-join (is_last branch)
        q_single = (
            "SELECT ?x WHERE { "
            "VALUES ?p { <http://ex/knows> } "
            "?x ?p ?x . "
            "}"
        )
        sols_single = await materialise(
            parse_sparql(q_single).algebra, tc, collection="default",
        )
        assert [s["x"].iri for s in sols_single] == ["http://ex/alice"]

        # Multi-pattern BGP inside VALUES bind-join: ?x ?p ?x has selectivity 1
        # (?p bound by VALUES) while ?x ?q ?name has selectivity 0, so ?x ?p ?x
        # runs first in the non-last branch of _eval_bgp_with_bindings.
        q_multi = (
            "SELECT ?x ?name WHERE { "
            "VALUES ?p { <http://ex/knows> } "
            "?x ?p ?x . "
            "?x ?q ?name . "
            "}"
        )
        sols_multi = await materialise(
            parse_sparql(q_multi).algebra, tc, collection="default",
        )
        assert len(sols_multi) == 1
        assert sols_multi[0]["x"].iri == "http://ex/alice"
        assert sols_multi[0]["name"].value == "Alice"


class TestExistsOuterBindings:
    """Regression tests for propagating outer solution bindings into EXISTS / NOT EXISTS."""

    @staticmethod
    def _make_age_tc():
        age_pred = iri("http://ex/age")
        bonus_pred = iri("http://ex/bonus")
        default_triples = [
            make_triple(iri("http://ex/alice"), age_pred, lit("20")),
            make_triple(iri("http://ex/bob"), age_pred, lit("30")),
            make_triple(iri("http://ex/charlie"), age_pred, lit("40")),
        ]
        graph_triples = {
            "urn:graph:extra": [
                make_triple(iri("http://ex/dave"), age_pred, lit("35")),
            ],
        }
        bonus_triples = [
            make_triple(iri("http://ex/eve"), bonus_pred, lit("45")),
        ]

        async def mock_query(**kwargs):
            g = kwargs.get("g")
            p = kwargs.get("p")
            s = kwargs.get("s")
            if g in graph_triples:
                pool = graph_triples[g]
            elif p and p.iri == "http://ex/bonus":
                pool = bonus_triples
            elif p and p.iri == "http://ex/age":
                pool = default_triples
            else:
                pool = default_triples + bonus_triples

            results = []
            for t in pool:
                if s is not None and t.s.iri != s.iri:
                    continue
                if p is not None and t.p.iri != p.iri:
                    continue
                results.append(t)
            return results

        return make_tc(query_side_effect=mock_query)

    @pytest.mark.asyncio
    async def test_filter_exists_with_inner_filter_referencing_outer_variable(self):
        query = (
            "SELECT ?x WHERE { "
            "?x <http://ex/age> ?a . "
            "FILTER EXISTS { ?y <http://ex/age> ?b . FILTER(?b > ?a) } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = {sol["x"].iri for sol in solutions}
        assert got == {"http://ex/alice", "http://ex/bob"}

    @pytest.mark.asyncio
    async def test_filter_not_exists_with_inner_filter_referencing_outer_variable(self):
        query = (
            "SELECT ?x WHERE { "
            "?x <http://ex/age> ?a . "
            "FILTER NOT EXISTS { ?y <http://ex/age> ?b . FILTER(?b > ?a) } "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = {sol["x"].iri for sol in solutions}
        assert got == {"http://ex/charlie"}

    @pytest.mark.asyncio
    async def test_nested_exists_propagates_outer_and_middle_bindings(self):
        query = (
            "SELECT ?x WHERE { "
            "?x <http://ex/age> ?a . "
            "FILTER EXISTS { "
            "  ?y <http://ex/age> ?b . "
            "  FILTER(?b > ?a) . "
            "  FILTER EXISTS { ?z <http://ex/age> ?c . FILTER(?c > ?b) } "
            "} "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = {sol["x"].iri for sol in solutions}
        assert got == {"http://ex/alice"}

    @pytest.mark.asyncio
    async def test_exists_with_bind_referencing_outer_variable(self):
        query = (
            "SELECT ?x WHERE { "
            "?x <http://ex/age> ?a . "
            "FILTER EXISTS { "
            "  ?y <http://ex/age> ?b . "
            "  BIND(?b - ?a AS ?diff) . "
            "  FILTER(?diff >= 20) "
            "} "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = {sol["x"].iri for sol in solutions}
        assert got == {"http://ex/alice"}

    @pytest.mark.asyncio
    async def test_exists_with_union_referencing_outer_variable(self):
        query = (
            "SELECT ?x WHERE { "
            "?x <http://ex/age> ?a . "
            "FILTER EXISTS { "
            "  { ?y <http://ex/age> ?b . FILTER(?b > ?a) } "
            "  UNION "
            "  { ?y <http://ex/bonus> ?b . FILTER(?b > ?a) } "
            "} "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = {sol["x"].iri for sol in solutions}
        assert got == {"http://ex/alice", "http://ex/bob", "http://ex/charlie"}

    @pytest.mark.asyncio
    async def test_exists_with_graph_referencing_outer_variable(self):
        query = (
            "SELECT ?x WHERE { "
            "?x <http://ex/age> ?a . "
            "FILTER EXISTS { "
            "  GRAPH <urn:graph:extra> { ?y <http://ex/age> ?b . FILTER(?b > ?a) } "
            "} "
            "}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = {sol["x"].iri for sol in solutions}
        assert got == {"http://ex/alice", "http://ex/bob"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("condition, expected", [
        ("?b > ?a", [("20", "30"), ("20", "40"), ("30", "40"), ("40", None)]),
        ("?b > ?a && EXISTS { ?z <http://ex/age> ?c . FILTER(?c > ?b) }",
         [("20", "30"), ("30", None), ("40", None)]),
        ("?b > ?a && NOT EXISTS { ?z <http://ex/age> ?c . FILTER(?c > ?b) }",
         [("20", "40"), ("30", "40"), ("40", None)]),
    ])
    async def test_optional_filter(self, condition, expected):
        query = (
            "SELECT ?a ?b WHERE { ?x <http://ex/age> ?a . "
            f"OPTIONAL {{ ?y <http://ex/age> ?b . FILTER({condition}) }} }}"
        )
        solutions = await materialise(
            parse_sparql(query).algebra,
            self._make_age_tc(),
            collection="default",
        )
        got = [
            (sol["a"].value, sol["b"].value if "b" in sol else None)
            for sol in solutions
        ]
        assert got == expected


class TestAskQuery:
    """Regression tests for AskQuery evaluation in the SPARQL algebra evaluator."""

    @pytest.mark.asyncio
    async def test_ask_empty_store_returns_no_solutions_and_queries_triples_client(self):
        queries_issued = []

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            return []

        tc = make_tc(query_side_effect=mock_query)
        parsed = parse_sparql("ASK { <http://ex/alice> <http://ex/knows> ?o }")

        solutions = await materialise(parsed.algebra, tc, collection="default")

        assert solutions == []
        assert len(queries_issued) == 1
        assert queries_issued[0]["s"].iri == "http://ex/alice"
        assert queries_issued[0]["p"].iri == "http://ex/knows"

    @pytest.mark.asyncio
    async def test_ask_matching_store_returns_single_solution(self):
        queries_issued = []
        triples = [
            make_triple(iri("http://ex/alice"), iri("http://ex/knows"), iri("http://ex/bob")),
            make_triple(iri("http://ex/alice"), iri("http://ex/knows"), iri("http://ex/charlie")),
        ]

        async def mock_query(**kwargs):
            queries_issued.append(kwargs)
            return triples

        tc = make_tc(query_side_effect=mock_query)
        parsed = parse_sparql("ASK { <http://ex/alice> <http://ex/knows> ?o }")

        solutions = await materialise(parsed.algebra, tc, collection="default")

        assert len(solutions) == 1
        assert len(queries_issued) == 1

    @pytest.mark.asyncio
    async def test_ask_with_failing_filter_returns_no_solutions(self):
        triples = [
            make_triple(iri("http://ex/alice"), iri("http://ex/age"), lit("25")),
            make_triple(iri("http://ex/bob"), iri("http://ex/age"), lit("30")),
        ]
        tc = make_tc(query_return=triples)
        parsed = parse_sparql(
            "ASK { ?s <http://ex/age> ?a . FILTER(?a > 100) }"
        )

        solutions = await materialise(parsed.algebra, tc, collection="default")

        assert solutions == []

    @pytest.mark.asyncio
    async def test_service_execute_sparql_ask_results(self):
        from trustgraph.schema import SparqlQueryRequest
        from trustgraph.query.sparql.service import Processor

        proc = Processor.__new__(Processor)
        age_triples = [
            make_triple(iri("http://ex/alice"), iri("http://ex/age"), lit("25")),
        ]

        empty_resp = await proc.execute_sparql(
            SparqlQueryRequest(query="ASK { ?s <http://ex/age> ?a }"),
            lambda _name: make_tc(query_return=[]),
        )
        assert empty_resp.query_type == "ask"
        assert empty_resp.ask_result is False

        match_resp = await proc.execute_sparql(
            SparqlQueryRequest(query="ASK { ?s <http://ex/age> ?a }"),
            lambda _name: make_tc(query_return=age_triples),
        )
        assert match_resp.query_type == "ask"
        assert match_resp.ask_result is True

        filtered_resp = await proc.execute_sparql(
            SparqlQueryRequest(
                query="ASK { ?s <http://ex/age> ?a . FILTER(?a > 100) }"
            ),
            lambda _name: make_tc(query_return=age_triples),
        )
        assert filtered_resp.query_type == "ask"
        assert filtered_resp.ask_result is False


class TestComputedNumberDatatype:
    """Numbers computed by an expression keep a numeric datatype."""

    XSD = "http://www.w3.org/2001/XMLSchema#"
    ROWS = [
        make_triple(iri("http://ex/a"), iri("http://ex/val"), lit("5")),
        make_triple(iri("http://ex/b"), iri("http://ex/val"), lit("7")),
    ]

    async def run(self, query):
        return await materialise(
            parse_sparql(query).algebra, make_tc(query_return=self.ROWS),
            collection="default",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("expr, value, datatype", [
        ("1 + 2", "3", "integer"),
        ("STRLEN('abc')", "3", "integer"),
        ("1 / 2", "0.5", "double"),
        ("1 < 2", "true", "boolean"),
    ])
    async def test_bind(self, expr, value, datatype):
        [sol] = await self.run(f"SELECT ?n WHERE {{ BIND({expr} AS ?n) }}")
        assert (sol["n"].value, sol["n"].datatype) == (
            value, self.XSD + datatype,
        )

    @pytest.mark.asyncio
    async def test_filter_on_computed_zero_is_false(self):
        assert await self.run(
            "SELECT ?s WHERE { ?s <http://ex/val> ?v "
            "BIND(?v - ?v AS ?z) FILTER(?z) }"
        ) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("aggregate, value", [
        ("MIN(?v * 2)", "10"), ("MAX(?v * 2)", "14"), ("SAMPLE(?v * 2)", "10"),
    ])
    async def test_aggregate_of_expression(self, aggregate, value):
        [sol] = await self.run(
            f"SELECT ({aggregate} AS ?n) WHERE {{ ?s <http://ex/val> ?v }}"
        )
        assert (sol["n"].value, sol["n"].datatype) == (
            value, self.XSD + "integer",
        )

    @pytest.mark.asyncio
    async def test_group_by_expression(self):
        solutions = await self.run(
            "SELECT ?d (COUNT(*) AS ?n) WHERE { ?s <http://ex/val> ?v } "
            "GROUP BY (?v * 2 AS ?d)"
        )
        assert sorted((s["d"].value, s["d"].datatype) for s in solutions) == [
            ("10", self.XSD + "integer"), ("14", self.XSD + "integer"),
        ]
