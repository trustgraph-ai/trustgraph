"""
SPARQL algebra evaluator.

Recursively evaluates an rdflib SPARQL algebra tree by issuing triple
pattern queries via TriplesClient (streaming) and performing in-memory
joins, filters, and projections.

Handlers are async generators that yield solutions incrementally.
Blocking operators (joins, sort, group, distinct) materialise their
upstream into a list at the boundary, then yield results.
"""

import logging
import sys
from collections import defaultdict

from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

from rdflib.paths import (
    Path, InvPath, SequencePath, AlternativePath, MulPath, NegatedPath,
)
from rdflib.term import Variable, URIRef, Literal, BNode
from rdflib.plugins.sparql.parserutils import CompValue

from ... schema import Term, Triple, IRI, LITERAL, BLANK
from ... knowledge import Uri
from ... knowledge import Literal as KgLiteral
from . parser import rdflib_term_to_term
from . solutions import (
    hash_join, left_join, left_join_matches, minus, union, project, distinct,
    order_by, slice_solutions, _term_key, _sort_comparable,
)
from . expressions import (
    evaluate_expression, _effective_boolean, _to_numeric,
)

logger = logging.getLogger(__name__)

XSD = "http://www.w3.org/2001/XMLSchema#"

# Most rows one triple pattern lookup may read when its complete result is
# needed (joins, filters, aggregation...).  A pattern with more matches
# fails the query rather than giving an answer that is silently partial.
MAX_PATTERN_ROWS = 100000

# ``limit`` for a sub-plan whose every solution is needed.
UNBOUNDED = sys.maxsize


def _parse_graph_version(iri):
    """Parse ?version= suffix from a graph IRI.

    Returns (base_iri, version_str) where version_str is None if no
    version suffix is present.
    """
    parsed = urlparse(iri)
    params = parse_qs(parsed.query)
    version_values = params.pop("version", None)
    if not version_values:
        return iri, None
    remaining_query = urlencode(
        {k: v[0] for k, v in params.items()}
    ) if params else ""
    base = urlunparse(parsed._replace(query=remaining_query))
    return base, version_values[0]


class _GraphScopedClient:
    """Wrapper around TriplesClient that injects graph and version into queries."""

    def __init__(self, tc, graph=None, version=None):
        self._tc = tc
        self._graph = graph
        self._version = version

    async def query_gen(self, **kwargs):
        if self._graph is not None:
            kwargs.setdefault("g", self._graph)
        if self._version is not None:
            kwargs.setdefault("version", self._version)
        async for result in self._tc.query_gen(**kwargs):
            yield result

    def __getattr__(self, name):
        return getattr(self._tc, name)


class EvaluationError(Exception):
    """Raised when SPARQL evaluation fails."""
    pass


async def evaluate(node, triples_client, collection, limit=10000,
                   user_context=None, graph=None):
    """
    Evaluate a SPARQL algebra node.

    Yields solutions (dicts mapping variable names to Term values)
    incrementally as an async generator.

    ``limit`` is how many solutions the caller will read from this node.  It
    is only passed down to a child whose solutions map one-to-one onto this
    node's; any other child is evaluated with UNBOUNDED, since cutting its
    input would change the answer and not just shorten it.
    """
    if not isinstance(node, CompValue):
        logger.warning(f"Expected CompValue, got {type(node)}: {node}")
        yield {}
        return

    name = node.name
    handler = _HANDLERS.get(name)

    if handler is None:
        logger.warning(f"Unsupported algebra node: {name}")
        yield {}
        return

    async for sol in handler(node, triples_client, collection, limit,
                             user_context, graph):
        yield sol


async def materialise(node, triples_client, collection, limit=10000,
                      user_context=None, graph=None):
    """Collect all solutions from evaluate() into a list."""
    return [
        sol async for sol in evaluate(
            node, triples_client, collection, limit, user_context, graph
        )
    ]


# --- Node handlers (async generators) ---

async def _eval_select_query(node, tc, collection, limit, user_context,
                             graph):
    if limit <= 0:
        return
    count = 0
    async for sol in evaluate(node.p, tc, collection, limit, user_context,
                              graph):
        yield sol
        count += 1
        if count >= limit:
            return


async def _eval_ask_query(node, tc, collection, limit, user_context, graph):
    async for sol in evaluate(node.p, tc, collection, limit, user_context,
                              graph):
        yield sol
        return


async def _eval_construct_query(node, tc, collection, limit, user_context,
                                graph):
    async for sol in evaluate(node.p, tc, collection, limit, user_context,
                              graph):
        yield sol


async def _eval_project(node, tc, collection, limit, user_context, graph):
    variables = [str(v) for v in node.PV]
    async for sol in evaluate(node.p, tc, collection, limit, user_context,
                              graph):
        yield {v: sol[v] for v in variables if v in sol}


def _query_cache_key(s_val, p_val, o_val, graph=None):
    p_key = p_val if isinstance(p_val, Path) else _term_key(p_val)
    return (_term_key(s_val), p_key, _term_key(o_val), graph)


async def _cached_query(cache, tc, s_val, p_val, o_val, limit, collection,
                        user_context, graph=None):
    key = _query_cache_key(s_val, p_val, o_val, graph)
    if key in cache:
        return cache[key]

    results = [
        triple async for triple in _lookup(
            tc, s_val, p_val, o_val, limit, collection, user_context, graph
        )
    ]
    cache[key] = results
    return results


async def _lookup(tc, s_val, p_val, o_val, limit, collection, user_context,
                  graph=None):
    """
    Stream the matches of one triple pattern, at most ``limit`` of them.

    When the store has more than MAX_PATTERN_ROWS matches and the caller
    reads past that point, raise: the caller needed them all.
    """
    if limit <= MAX_PATTERN_ROWS:
        fetch = limit
    else:
        # One extra row tells "exactly at the cap" from "cut at the cap".
        fetch = MAX_PATTERN_ROWS + 1

    if isinstance(p_val, Path):
        source = _lookup_path(
            tc, s_val, p_val, o_val, collection, user_context, graph
        )
    else:
        source = tc.query_gen(
            s=s_val, p=p_val, o=o_val,
            limit=fetch, collection=collection,
            user_context=user_context,
            g=graph,
        )

    count = 0
    async for triple in source:
        count += 1
        if count > MAX_PATTERN_ROWS:
            raise EvaluationError(
                f"A triple pattern matches more than {MAX_PATTERN_ROWS} "
                f"triples, so the answer would be incomplete. Make the "
                f"query more selective."
            )
        yield triple


# --- Property paths ---

async def _lookup_path(tc, s_val, path, o_val, collection, user_context,
                       graph):
    """
    Matches of a pattern whose predicate is a property path, such as
    ``rdfs:subClassOf*``.  They have a subject and an object, no predicate.
    """
    async def step(path, s, o):
        """Yield the (subject, object) pairs that ``path`` connects."""
        if isinstance(path, URIRef):
            async for t in scan(s, rdflib_term_to_term(path), o):
                yield _to_term(t.s), _to_term(t.o)

        elif isinstance(path, InvPath):
            async for x, y in step(path.arg, o, s):
                yield y, x

        elif isinstance(path, SequencePath):
            async for pair in sequence(path.args, s, o):
                yield pair

        elif isinstance(path, AlternativePath):
            for arg in path.args:
                async for pair in step(arg, s, o):
                    yield pair

        elif isinstance(path, NegatedPath):
            async for pair in negated(path.args, s, o):
                yield pair

        elif isinstance(path, MulPath):
            async for pair in repeated(path, s, o):
                yield pair

        else:
            raise EvaluationError(f"Unsupported property path: {path}")

    async def scan(s, p, o):
        # A literal is never the subject of a triple
        if s is not None and s.type == LITERAL:
            return
        async for t in _lookup(
            tc, s, p, o, UNBOUNDED, collection, user_context, graph
        ):
            yield t

    async def sequence(args, s, o):
        if len(args) == 1:
            async for pair in step(args[0], s, o):
                yield pair
        elif s is None and o is not None:
            # Only the end is known: walk back from it
            async for mid, y in step(args[-1], None, o):
                async for x, _ in sequence(args[:-1], None, mid):
                    yield x, y
        else:
            async for x, mid in step(args[0], s, None):
                async for _, y in sequence(args[1:], mid, o):
                    yield x, y

    async def negated(args, s, o):
        # rdflib's parser drops the IRI of an inverse in !(^p), so there is
        # no way to tell which edges to leave out
        if not all(isinstance(a, URIRef) for a in args):
            raise EvaluationError(
                "An inverse (^) inside a negated property set is not supported"
            )
        excluded = {str(a) for a in args}
        async for t in scan(s, None, o):
            if _to_term(t.p).iri not in excluded:
                yield _to_term(t.s), _to_term(t.o)

    async def repeated(path, s, o):
        """``?``, ``*`` and ``+``: each pair once, however it is reached."""
        if s is not None or o is not None:
            forward = s is not None
            start, goal = (s, o) if forward else (o, s)

            async def neighbours(node):
                if forward:
                    async for _, y in step(path.path, node, None):
                        yield y
                else:
                    async for x, _ in step(path.path, None, node):
                        yield x

            async for end in reachable(path, start, neighbours):
                if goal is None or _term_key(end) == _term_key(goal):
                    yield (start, end) if forward else (end, start)
                    if goal is not None:
                        return
            return

        # Neither end is known: read the edges once and walk them in memory
        edges = defaultdict(list)
        nodes = {}
        async for x, y in step(path.path, None, None):
            edges[_term_key(x)].append(y)
            nodes.setdefault(_term_key(x), x)
        if path.zero:
            # Every node of the graph is connected to itself
            async for t in scan(None, None, None):
                for node in (_to_term(t.s), _to_term(t.o)):
                    nodes.setdefault(_term_key(node), node)

        async def known(node):
            for y in edges.get(_term_key(node), ()):
                yield y

        for start in nodes.values():
            async for end in reachable(path, start, known):
                yield start, end

    async def reachable(path, start, neighbours):
        seen = set()
        if path.zero:
            seen.add(_term_key(start))
            yield start
        frontier = [start]
        while frontier:
            found = []
            for node in frontier:
                async for end in neighbours(node):
                    if _term_key(end) not in seen:
                        seen.add(_term_key(end))
                        found.append(end)
                        yield end
            frontier = found if path.more else []

    async for s, o in step(path, s_val, o_val):
        yield Triple(s=s, p=None, o=o)


def _pattern_can_drop_rows(sol, *tmpl):
    """True if a variable not bound in ``sol`` is used twice in the pattern,
    so some triples the store returns will not bind (``?x <p> ?x``)."""
    unbound = [
        str(t) for t in tmpl if isinstance(t, Variable) and str(t) not in sol
    ]
    return len(unbound) != len(set(unbound))


async def _last_pattern(cache, tc, sol, tmpl, limit, collection,
                        user_context, graph):
    """
    Triples for the last pattern of a BGP.  Streamed, so that a caller that
    has enough solutions stops the scan; a lookup read to its end is cached
    for the other solutions that resolve to it.
    """
    s_val, p_val, o_val = (_resolve_term(t, sol) for t in tmpl)
    key = _query_cache_key(s_val, p_val, o_val, graph)
    if key in cache:
        for triple in cache[key]:
            yield triple
        return

    if _pattern_can_drop_rows(sol, *tmpl):
        limit = UNBOUNDED

    results = []
    async for triple in _lookup(
        tc, s_val, p_val, o_val, limit, collection, user_context, graph
    ):
        results.append(triple)
        yield triple
    cache[key] = results


def _bind_triple_pattern(sol, s_tmpl, p_tmpl, o_tmpl, triple):
    """Bind variables from a triple pattern against a matched triple.

    Enforces consistency when the same variable appears in multiple positions
    of a triple pattern (e.g. ``?x <p> ?x``) or is already bound in ``sol``.
    Returns the extended solution dict, or None if any variable conflicts.
    """
    binding = dict(sol)
    for tmpl, raw in ((s_tmpl, triple.s), (p_tmpl, triple.p), (o_tmpl, triple.o)):
        if isinstance(tmpl, Variable):
            var_name = str(tmpl)
            term = _to_term(raw)
            if var_name in binding:
                if _term_key(binding[var_name]) != _term_key(term):
                    return None
            else:
                binding[var_name] = term
    return binding


async def _eval_bgp(node, tc, collection, limit, user_context, graph):
    """
    Evaluate a Basic Graph Pattern.

    Patterns are ordered by selectivity and evaluated sequentially.
    For the final pattern, results stream directly from the triple store.

    A per-BGP query cache deduplicates triple-store round trips when
    multiple intermediate solutions resolve to the same (s, p, o) query.
    """
    triples = node.triples
    if not triples:
        yield {}
        return

    def selectivity(pattern):
        return sum(1 for t in pattern if not isinstance(t, Variable))

    sorted_patterns = sorted(
        enumerate(triples), key=lambda x: -selectivity(x[1])
    )

    solutions = [{}]
    cache = {}

    for pattern_idx, (_, pattern) in enumerate(sorted_patterns):
        s_tmpl, p_tmpl, o_tmpl = pattern
        is_last = (pattern_idx == len(sorted_patterns) - 1)

        if is_last:
            count = 0
            for sol in solutions:
                async for triple in _last_pattern(
                    cache, tc, sol, pattern, limit, collection,
                    user_context, graph,
                ):
                    binding = _bind_triple_pattern(
                        sol, s_tmpl, p_tmpl, o_tmpl, triple
                    )
                    if binding is None:
                        continue
                    yield binding
                    count += 1
                    if count >= limit:
                        return
        else:
            new_solutions = []
            for sol in solutions:
                s_val = _resolve_term(s_tmpl, sol)
                p_val = _resolve_term(p_tmpl, sol)
                o_val = _resolve_term(o_tmpl, sol)

                for triple in await _cached_query(
                    cache, tc, s_val, p_val, o_val,
                    UNBOUNDED, collection, user_context, graph,
                ):
                    binding = _bind_triple_pattern(
                        sol, s_tmpl, p_tmpl, o_tmpl, triple
                    )
                    if binding is not None:
                        new_solutions.append(binding)

            solutions = new_solutions
            if not solutions:
                return


# --- Blocking operators: materialise upstream, then yield ---

def _is_small_node(node):
    """Check if a node is likely to produce a small number of solutions."""
    if not isinstance(node, CompValue):
        return False
    if node.name in ("values", "ToMultiSet"):
        return True
    if node.name == "Extend" and hasattr(node, "p"):
        return _is_small_node(node.p)
    return False


async def _eval_join(node, tc, collection, limit, user_context, graph):
    # Bind join: if one side is small (e.g. VALUES), materialise it and
    # substitute its bindings into the other side's evaluation.  This
    # turns wildcard BGP queries into selective ones.
    if _is_small_node(node.p1):
        yield_from = _bind_join(
            node.p1, node.p2, tc, collection, limit, user_context, graph
        )
    elif _is_small_node(node.p2):
        yield_from = _bind_join(
            node.p2, node.p1, tc, collection, limit, user_context, graph
        )
    else:
        yield_from = _hash_join(
            node, tc, collection, limit, user_context, graph
        )

    async for sol in yield_from:
        yield sol


async def _hash_join(node, tc, collection, limit, user_context, graph):
    left = await materialise(
        node.p1, tc, collection, UNBOUNDED, user_context, graph
    )
    right = await materialise(
        node.p2, tc, collection, UNBOUNDED, user_context, graph
    )
    for sol in hash_join(left, right)[:limit]:
        yield sol


async def _bind_join(small_node, big_node, tc, collection, limit,
                     user_context, graph):
    """Iterate over the small side and inject bindings into the big side."""
    small_sols = await materialise(
        small_node, tc, collection, UNBOUNDED, user_context, graph
    )

    count = 0
    for binding in small_sols:
        async for sol in _evaluate_with_bindings(
            big_node, binding, tc, collection, limit, user_context, graph
        ):
            yield sol
            count += 1
            if count >= limit:
                return


def _merge_compatible(left, right):
    """Merge two solutions if compatible (shared vars have equal values)."""
    merged = dict(left)
    for k, v in right.items():
        if k in merged:
            if _term_key(merged[k]) != _term_key(v):
                return None
        else:
            merged[k] = v
    return merged


async def _evaluate_with_bindings(node, bindings, tc, collection, limit,
                                  user_context, graph):
    """Evaluate a node with pre-seeded variable bindings.

    Pushes bindings down through BGP, Filter, Join, Union, Project, Graph,
    and Extend so outer variables are visible inside nested patterns (such as
    EXISTS / NOT EXISTS) and BGP lookups become selective.  For other node
    types, evaluate normally and merge/filter against the bindings.
    """
    if isinstance(node, CompValue):
        name = node.name
        if name == "BGP":
            async for sol in _eval_bgp_with_bindings(
                node, bindings, tc, collection, limit, user_context, graph
            ):
                yield sol
            return
        if name == "Filter":
            async for sol in _eval_filter(
                node, tc, collection, limit, user_context, graph,
                bindings=bindings,
            ):
                yield sol
            return
        if name == "Extend":
            async for sol in _eval_extend(
                node, tc, collection, limit, user_context, graph,
                bindings=bindings,
            ):
                yield sol
            return
        if name == "Join":
            count = 0
            async for sol1 in _evaluate_with_bindings(
                node.p1, bindings, tc, collection, UNBOUNDED, user_context,
                graph
            ):
                async for sol2 in _evaluate_with_bindings(
                    node.p2, sol1, tc, collection, limit, user_context, graph
                ):
                    yield sol2
                    count += 1
                    if count >= limit:
                        return
            return
        if name == "Union":
            async for sol in _evaluate_with_bindings(
                node.p1, bindings, tc, collection, limit, user_context, graph
            ):
                yield sol
            async for sol in _evaluate_with_bindings(
                node.p2, bindings, tc, collection, limit, user_context, graph
            ):
                yield sol
            return
        if name == "Project":
            variables = [str(v) for v in node.PV]
            async for sol in _evaluate_with_bindings(
                node.p, bindings, tc, collection, UNBOUNDED, user_context,
                graph
            ):
                projected = {v: sol[v] for v in variables if v in sol}
                merged = _merge_compatible(bindings, projected)
                if merged is not None:
                    yield merged
            return
        if name == "Graph":
            async for sol in _eval_graph(
                node, tc, collection, limit, user_context, graph,
                bindings=bindings,
            ):
                yield sol
            return

    async for sol in evaluate(
        node, tc, collection, UNBOUNDED, user_context, graph
    ):
        merged = _merge_compatible(bindings, sol)
        if merged is not None:
            yield merged


async def _eval_bgp_with_bindings(node, bindings, tc, collection, limit,
                                  user_context, graph):
    """Evaluate a BGP with pre-seeded bindings so variables resolve to terms."""
    triples = node.triples
    if not triples:
        yield dict(bindings)
        return

    def selectivity(pattern):
        score = 0
        for t in pattern:
            if not isinstance(t, Variable):
                score += 1
            elif str(t) in bindings:
                score += 1
        return score

    sorted_patterns = sorted(
        enumerate(triples), key=lambda x: -selectivity(x[1])
    )

    solutions = [dict(bindings)]
    cache = {}

    for pattern_idx, (_, pattern) in enumerate(sorted_patterns):
        s_tmpl, p_tmpl, o_tmpl = pattern
        is_last = (pattern_idx == len(sorted_patterns) - 1)

        if is_last:
            count = 0
            for sol in solutions:
                async for triple in _last_pattern(
                    cache, tc, sol, pattern, limit, collection,
                    user_context, graph,
                ):
                    binding = _bind_triple_pattern(
                        sol, s_tmpl, p_tmpl, o_tmpl, triple
                    )
                    if binding is None:
                        continue
                    yield binding
                    count += 1
                    if count >= limit:
                        return
        else:
            new_solutions = []
            for sol in solutions:
                s_val = _resolve_term(s_tmpl, sol)
                p_val = _resolve_term(p_tmpl, sol)
                o_val = _resolve_term(o_tmpl, sol)

                for triple in await _cached_query(
                    cache, tc, s_val, p_val, o_val,
                    UNBOUNDED, collection, user_context, graph,
                ):
                    binding = _bind_triple_pattern(
                        sol, s_tmpl, p_tmpl, o_tmpl, triple
                    )
                    if binding is not None:
                        new_solutions.append(binding)

            solutions = new_solutions
            if not solutions:
                return


async def _eval_left_join(node, tc, collection, limit, user_context, graph):
    # Buffer right side for hash index; stream left through probe
    left_sols = await materialise(
        node.p1, tc, collection, UNBOUNDED, user_context, graph
    )
    right_sols = await materialise(
        node.p2, tc, collection, UNBOUNDED, user_context, graph
    )

    expr = getattr(node, "expr", None)
    if expr is None or (
        isinstance(expr, CompValue) and expr.name == "TrueFilter"
    ):
        for sol in left_join(left_sols, right_sols)[:limit]:
            yield sol
        return

    # Stop at the limit: each EXISTS costs a query per candidate row
    count = 0
    for left_sol, matches in left_join_matches(left_sols, right_sols):
        if count >= limit:
            return
        passed = [
            sol for sol in matches
            if await _passes_filter(expr, sol, tc, collection, user_context,
                                    graph)
        ]
        for sol in (passed or [left_sol])[:limit - count]:
            yield sol
            count += 1


async def _eval_minus(node, tc, collection, limit, user_context, graph):
    left = await materialise(
        node.p1, tc, collection, UNBOUNDED, user_context, graph
    )
    right = await materialise(
        node.p2, tc, collection, UNBOUNDED, user_context, graph
    )
    for sol in minus(left, right):
        yield sol


async def _eval_distinct(node, tc, collection, limit, user_context, graph):
    seen = set()
    async for sol in evaluate(node.p, tc, collection, UNBOUNDED,
                              user_context, graph):
        key = tuple(sorted(
            (k, _term_key(v)) for k, v in sol.items()
        ))
        if key not in seen:
            seen.add(key)
            yield sol


async def _eval_reduced(node, tc, collection, limit, user_context, graph):
    async for sol in _eval_distinct(node, tc, collection, limit, user_context,
                                    graph):
        yield sol


async def _eval_order_by(node, tc, collection, limit, user_context, graph):
    solutions = await materialise(
        node.p, tc, collection, UNBOUNDED, user_context, graph
    )

    key_fns = []
    for cond in node.expr:
        if isinstance(cond, CompValue) and cond.name == "OrderCondition":
            ascending = cond.order != "DESC"
            expr = cond.expr
            key_fns.append((
                lambda sol, e=expr: evaluate_expression(e, sol),
                ascending,
            ))
        else:
            key_fns.append((
                lambda sol, e=cond: evaluate_expression(e, sol),
                True,
            ))

    for sol in order_by(solutions, key_fns):
        yield sol


# --- Streamable operators ---

async def _eval_slice(node, tc, collection, limit, user_context, graph):
    offset = node.start or 0
    length = node.length
    skipped = 0
    emitted = 0

    if length == 0:
        return
    wanted = limit if length is None else min(limit, length)
    if wanted < UNBOUNDED:
        wanted += offset

    async for sol in evaluate(node.p, tc, collection, wanted, user_context,
                              graph):
        if skipped < offset:
            skipped += 1
            continue
        yield sol
        emitted += 1
        if length is not None and emitted >= length:
            return


async def _eval_union(node, tc, collection, limit, user_context, graph):
    async for sol in evaluate(node.p1, tc, collection, limit, user_context,
                              graph):
        yield sol
    async for sol in evaluate(node.p2, tc, collection, limit, user_context,
                              graph):
        yield sol


async def _check_exists(graph_node, sol, tc, collection, limit,
                        user_context, graph):
    """Evaluate an EXISTS graph pattern against a solution."""
    seeded = {k: v for k, v in sol.items() if v is not None}
    async for r in _evaluate_with_bindings(
        graph_node, seeded, tc, collection, limit, user_context, graph
    ):
        shared = set(seeded.keys()) & set(r.keys())
        if all(
            _term_key(seeded[v]) == _term_key(r[v])
            for v in shared
            if r.get(v) is not None
        ):
            return True
    return False


async def _pre_eval_exists(expr, sol, tc, collection, limit, user_context,
                           cache, graph):
    """Walk an expression tree, pre-evaluate EXISTS/NOT EXISTS, cache results."""
    if not isinstance(expr, CompValue):
        return
    if expr.name in ("Builtin_EXISTS", "Builtin_NOTEXISTS"):
        key = id(expr.graph), id(sol)
        if key not in cache:
            cache[key] = await _check_exists(
                expr.graph, sol, tc, collection, limit, user_context, graph
            )
        return
    for attr in ("expr", "other", "arg", "arg1", "arg2", "arg3"):
        child = getattr(expr, attr, None)
        if child is None:
            continue
        if isinstance(child, CompValue):
            await _pre_eval_exists(
                child, sol, tc, collection, limit, user_context, cache,
                graph
            )
        elif isinstance(child, (list, tuple)):
            for item in child:
                if isinstance(item, CompValue):
                    await _pre_eval_exists(
                        item, sol, tc, collection, limit, user_context,
                        cache, graph
                    )


async def _passes_filter(expr, sol, tc, collection, user_context, graph):
    """Test a FILTER condition, including any EXISTS in it."""
    exists_cache = {}

    def exists_cb(graph_node, sol):
        key = id(graph_node), id(sol)
        return exists_cache.get(key, False)

    await _pre_eval_exists(
        expr, sol, tc, collection, UNBOUNDED, user_context, exists_cache,
        graph
    )
    return _effective_boolean(
        evaluate_expression(expr, sol, exists_cb=exists_cb)
    )


async def _eval_filter(node, tc, collection, limit, user_context, graph,
                       bindings=None):
    source = (
        _evaluate_with_bindings(
            node.p, bindings, tc, collection, UNBOUNDED, user_context, graph
        )
        if bindings is not None
        else evaluate(
            node.p, tc, collection, UNBOUNDED, user_context, graph
        )
    )
    async for sol in source:
        if await _passes_filter(node.expr, sol, tc, collection, user_context,
                                graph):
            yield sol


async def _eval_extend(node, tc, collection, limit, user_context, graph,
                       bindings=None):
    var_name = str(node.var)
    expr = node.expr
    exists_cache = {}

    def exists_cb(graph_node, sol):
        key = id(graph_node), id(sol)
        return exists_cache.get(key, False)

    source = (
        _evaluate_with_bindings(
            node.p, bindings, tc, collection, UNBOUNDED, user_context, graph
        )
        if bindings is not None
        else evaluate(node.p, tc, collection, limit, user_context, graph)
    )
    async for sol in source:
        exists_cache.clear()
        await _pre_eval_exists(
            expr, sol, tc, collection, UNBOUNDED, user_context, exists_cache,
            graph
        )
        val = evaluate_expression(expr, sol, exists_cb=exists_cb)
        new_sol = dict(sol)
        bound_val = _value_to_term(val)
        if bound_val is not None:
            if (
                bindings is not None
                and var_name in bindings
                and _term_key(bindings[var_name]) != _term_key(bound_val)
            ):
                continue
            new_sol[var_name] = bound_val
        yield new_sol


# --- Aggregation (blocking) ---

async def _eval_group(node, tc, collection, limit, user_context, graph):
    solutions = await materialise(
        node.p, tc, collection, UNBOUNDED, user_context, graph
    )

    group_exprs = []
    if hasattr(node, "expr") and node.expr:
        for expr in node.expr:
            if isinstance(expr, CompValue) and expr.name == "GroupAs":
                group_exprs.append((expr.expr, str(expr.var) if hasattr(expr, "var") and expr.var else None))
            elif isinstance(expr, Variable):
                group_exprs.append((expr, str(expr)))
            else:
                group_exprs.append((expr, None))

    groups = defaultdict(list)
    for sol in solutions:
        key_parts = []
        for expr, _ in group_exprs:
            val = evaluate_expression(expr, sol)
            key_parts.append(_term_key(val) if isinstance(val, Term) else val)
        groups[tuple(key_parts)].append(sol)

    # Without GROUP BY, the loop above has already put every solution in
    # the single group (). When there are no solutions, that group must
    # still exist, so that e.g. COUNT(*) returns 0 rather than no row.
    if not group_exprs and not groups:
        groups[()] = []

    for key, group_sols in groups.items():
        sol = {}
        if group_sols:
            for (expr, var_name), k in zip(group_exprs, key):
                if var_name and group_sols:
                    sol[var_name] = evaluate_expression(expr, group_sols[0])
        sol["__group__"] = group_sols
        yield sol


async def _eval_aggregate_join(node, tc, collection, limit, user_context,
                               graph):
    async for sol in evaluate(node.p, tc, collection, UNBOUNDED,
                              user_context, graph):
        group = sol.get("__group__", [sol])
        new_sol = {k: v for k, v in sol.items() if k != "__group__"}

        if hasattr(node, "A") and node.A:
            for agg in node.A:
                var_name = str(agg.res)
                agg_val = _compute_aggregate(agg, group)
                new_sol[var_name] = agg_val

        yield new_sol


async def _eval_graph(node, tc, collection, limit, user_context, graph,
                      bindings=None):
    term = node.term

    if isinstance(term, URIRef):
        base_iri, version_str = _parse_graph_version(str(term))

        scoped_tc = _GraphScopedClient(tc, graph=base_iri, version=version_str)
        source = (
            _evaluate_with_bindings(
                node.p, bindings, scoped_tc, collection, limit,
                user_context, base_iri
            )
            if bindings is not None
            else evaluate(
                node.p, scoped_tc, collection, limit, user_context, base_iri
            )
        )
        async for sol in source:
            yield sol

    elif isinstance(term, Variable):
        var_name = str(term)

        if bindings is not None and var_name in bindings:
            g_term = bindings[var_name]
            g_val = g_term.iri if g_term.type == IRI else g_term.value
            scoped_tc = _GraphScopedClient(tc, graph=g_val)
            async for sol in _evaluate_with_bindings(
                node.p, bindings, scoped_tc, collection, limit,
                user_context, g_val
            ):
                sol[var_name] = g_term
                yield sol
            return

        version_map = await tc.version_map(collection)
        graphs = set(version_map.keys())
        graphs.add("")

        for g_val in sorted(graphs):
            g_term = Term(type=IRI, iri=g_val) if g_val else Term(
                type=LITERAL, value=""
            )
            scoped_tc = _GraphScopedClient(tc, graph=g_val)
            if bindings is not None:
                g_bindings = dict(bindings)
                g_bindings[var_name] = g_term
                source = _evaluate_with_bindings(
                    node.p, g_bindings, scoped_tc, collection, limit,
                    user_context, g_val
                )
            else:
                source = evaluate(
                    node.p, scoped_tc, collection, limit, user_context, g_val
                )
            async for sol in source:
                sol[var_name] = g_term
                yield sol

    else:
        source = (
            _evaluate_with_bindings(
                node.p, bindings, tc, collection, limit, user_context, graph
            )
            if bindings is not None
            else evaluate(node.p, tc, collection, limit, user_context, graph)
        )
        async for sol in source:
            yield sol


async def _eval_values(node, tc, collection, limit, user_context, graph):
    # rdflib has two representations for VALUES:
    # 1. var=[Variable...], value=[[val, ...], ...] — positional
    # 2. var=None, res=[{Variable: val, ...}, ...] — dict-based
    if hasattr(node, "res") and node.res:
        for row in node.res:
            sol = {}
            for var, val in row.items():
                if val is not None and str(val) != "UNDEF":
                    sol[str(var)] = rdflib_term_to_term(val)
            yield sol
        return

    if not node.var or not node.value:
        yield {}
        return
    variables = [str(v) for v in node.var]
    for row in node.value:
        sol = {}
        for var_name, val in zip(variables, row):
            if val is not None and str(val) != "UNDEF":
                sol[var_name] = rdflib_term_to_term(val)
        yield sol


async def _eval_to_multiset(node, tc, collection, limit, user_context,
                            graph):
    async for sol in evaluate(node.p, tc, collection, limit, user_context,
                              graph):
        yield sol


# --- Aggregate computation ---

def _compute_aggregate(agg, group):
    """Compute a single aggregate function over a group of solutions."""
    agg_name = agg.name if hasattr(agg, "name") else ""

    expr = agg.vars if hasattr(agg, "vars") else None

    if agg_name == "Aggregate_Count":
        is_wildcard = expr is None or expr == "*"
        if hasattr(agg, "distinct") and agg.distinct:
            vals = set()
            for sol in group:
                if not is_wildcard:
                    val = evaluate_expression(expr, sol)
                    if val is not None:
                        vals.add(_term_key(val) if isinstance(val, Term) else val)
                else:
                    vals.add(tuple(sorted(
                        (k, _term_key(v)) for k, v in sol.items()
                    )))
            count = len(vals)
        elif is_wildcard:
            count = len(group)
        else:
            count = sum(
                1 for sol in group
                if evaluate_expression(expr, sol) is not None
            )
        return Term(type=LITERAL, value=str(count),
                   datatype="http://www.w3.org/2001/XMLSchema#integer")

    if agg_name == "Aggregate_Sum":
        is_distinct = bool(getattr(agg, "distinct", False))
        seen = set()
        total = 0
        for sol in group:
            val = evaluate_expression(expr, sol) if expr else None
            num = _to_numeric(val)
            if num is not None:
                if is_distinct:
                    key = _term_key(val) if isinstance(val, Term) else val
                    if key in seen:
                        continue
                    seen.add(key)
                total += num
        return Term(type=LITERAL, value=str(total),
                   datatype="http://www.w3.org/2001/XMLSchema#decimal")

    if agg_name == "Aggregate_Avg":
        is_distinct = bool(getattr(agg, "distinct", False))
        seen = set()
        total = 0
        count = 0
        for sol in group:
            val = evaluate_expression(expr, sol) if expr else None
            num = _to_numeric(val)
            if num is not None:
                if is_distinct:
                    key = _term_key(val) if isinstance(val, Term) else val
                    if key in seen:
                        continue
                    seen.add(key)
                total += num
                count += 1
        avg = total / count if count > 0 else 0
        return Term(type=LITERAL, value=str(avg),
                   datatype="http://www.w3.org/2001/XMLSchema#decimal")

    if agg_name == "Aggregate_Min":
        min_val = None
        for sol in group:
            val = evaluate_expression(expr, sol) if expr else None
            if val is not None:
                cmp = _sort_comparable(val)
                if min_val is None or cmp < min_val[0]:
                    min_val = (cmp, val)
        if min_val:
            return _value_to_term(min_val[1])
        return None

    if agg_name == "Aggregate_Max":
        max_val = None
        for sol in group:
            val = evaluate_expression(expr, sol) if expr else None
            if val is not None:
                cmp = _sort_comparable(val)
                if max_val is None or cmp > max_val[0]:
                    max_val = (cmp, val)
        if max_val:
            return _value_to_term(max_val[1])
        return None

    if agg_name == "Aggregate_GroupConcat":
        # CompValue answers attribute access for keys it does not have
        # (with None), so hasattr() cannot tell whether SEPARATOR was
        # given. SPARQL's default is a single space; SEPARATOR="" stays
        # empty.
        separator = agg["separator"] if "separator" in agg else " "
        is_distinct = bool(getattr(agg, "distinct", False))
        seen = set()
        vals = []
        for sol in group:
            val = evaluate_expression(expr, sol) if expr else None
            if val is not None:
                if is_distinct:
                    key = _term_key(val) if isinstance(val, Term) else val
                    if key in seen:
                        continue
                    seen.add(key)
                if isinstance(val, Term):
                    vals.append(val.value if val.type == LITERAL else val.iri)
                else:
                    vals.append(str(val))
        return Term(type=LITERAL, value=separator.join(vals))

    if agg_name == "Aggregate_Sample":
        for sol in group:
            val = evaluate_expression(expr, sol) if expr else None
            if val is not None:
                return _value_to_term(val)
        return None

    logger.warning(f"Unsupported aggregate: {agg_name}")
    return None


# --- Helper functions ---

def _value_to_term(val):
    """Convert an evaluate_expression() result to a Term, or None if unbound."""
    if val is None or isinstance(val, Term):
        return val
    if isinstance(val, bool):
        return Term(type=LITERAL, value=str(val).lower(),
                    datatype=XSD + "boolean")
    if isinstance(val, int):
        return Term(type=LITERAL, value=str(val), datatype=XSD + "integer")
    if isinstance(val, float):
        return Term(type=LITERAL, value=str(val), datatype=XSD + "double")
    return Term(type=LITERAL, value=str(val))


def _to_term(val):
    """
    Convert a value to a schema Term. Handles Uri and Literal from the
    knowledge module (returned by TriplesClient) as well as plain strings.
    """
    if val is None:
        return None
    if isinstance(val, Term):
        return val
    if isinstance(val, Uri):
        return Term(type=IRI, iri=str(val))
    if isinstance(val, KgLiteral):
        return Term(type=LITERAL, value=str(val))
    if isinstance(val, str):
        if val.startswith("http://") or val.startswith("https://") or val.startswith("urn:"):
            return Term(type=IRI, iri=val)
        return Term(type=LITERAL, value=val)
    return Term(type=LITERAL, value=str(val))


def _resolve_term(tmpl, solution):
    """
    Resolve a triple pattern term. If it's a variable and bound in the
    solution, return the bound Term. Otherwise return None (wildcard)
    for variables, or convert concrete terms. A property path is returned
    as it is, for _lookup to follow.
    """
    if isinstance(tmpl, Variable):
        name = str(tmpl)
        if name in solution:
            return solution[name]
        return None
    elif isinstance(tmpl, Path):
        return tmpl
    else:
        return rdflib_term_to_term(tmpl)


async def _query_pattern(tc, s, p, o, collection, limit, user_context=None,
                         graph=None):
    """
    Issue a streaming triple pattern query via TriplesClient.

    Returns a list of Triple-like objects with s, p, o attributes.
    """
    results = await tc.query(
        s=s, p=p, o=o,
        limit=limit,
        collection=collection,
        user_context=user_context,
        g=graph,
    )
    return results


# --- Handler registry ---

_HANDLERS = {
    "SelectQuery": _eval_select_query,
    "AskQuery": _eval_ask_query,
    "ConstructQuery": _eval_construct_query,
    "Project": _eval_project,
    "BGP": _eval_bgp,
    "Join": _eval_join,
    "LeftJoin": _eval_left_join,
    "Union": _eval_union,
    "Minus": _eval_minus,
    "Filter": _eval_filter,
    "Distinct": _eval_distinct,
    "Reduced": _eval_reduced,
    "OrderBy": _eval_order_by,
    "Slice": _eval_slice,
    "Extend": _eval_extend,
    "Group": _eval_group,
    "AggregateJoin": _eval_aggregate_join,
    "Graph": _eval_graph,
    "values": _eval_values,
    "ToMultiSet": _eval_to_multiset,
}
