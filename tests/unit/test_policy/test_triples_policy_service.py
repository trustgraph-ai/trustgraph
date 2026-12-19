"""
Tests for workspace isolation in the triples-policy service Processor.

Verifies that NodeDeterminationCache instances are isolated per workspace so
cached allow/block determinations in one workspace cannot bypass or poison
policy enforcement in another workspace.
"""

from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from trustgraph.policy.policy_filter import (
    LoadedPolicy,
    NodeDeterminationCache,
    POLICY_GRAPH,
)
from trustgraph.policy.triples.service import Processor
from trustgraph.schema import (
    IRI,
    LITERAL,
    Term,
    Triple,
    TriplesQueryRequest,
    TriplesQueryResponse,
    UserContext,
)


EX = "http://example.org/"
TG_POL = "https://trustgraph.ai/ontology/policy/"
SH = "http://www.w3.org/ns/shacl#"


def make_literal_triple(s_iri, p_iri, o_val):
    return Triple(
        s=Term(type=IRI, iri=s_iri),
        p=Term(type=IRI, iri=p_iri),
        o=Term(type=LITERAL, value=o_val),
    )


def make_blocking_policy(uri, label, blocked_classification):
    """Build a real SHACL-AF LoadedPolicy that blocks nodes with a given classification."""
    prefixes = {
        "ex": EX,
        "sh": SH,
        "tg-pol": TG_POL,
    }
    sparql_select = f"""
        SELECT $this
        WHERE {{
            $this ex:classification "{blocked_classification}" .
        }}
    """
    sparql_construct = f"""
        CONSTRUCT {{
            _:r a sh:ValidationResult ;
                sh:focusNode $this ;
                sh:resultSeverity tg-pol:Filtered ;
                sh:resultMessage "Blocked {blocked_classification}" ;
                tg-pol:blocks true .
        }}
        WHERE {{
            $this ex:classification "{blocked_classification}" .
        }}
    """
    return LoadedPolicy(
        uri=uri,
        label=label,
        order=0,
        sparql_select=sparql_select,
        target_prefixes=prefixes,
        sparql_construct=sparql_construct,
        construct_prefixes=prefixes,
    )


def make_processor():
    """Instantiate Processor while stubbing FlowProcessor transport setup."""
    with patch(
        "trustgraph.policy.triples.service.FlowProcessor.__init__",
        return_value=None,
    ), patch.object(
        Processor, "register_specification", return_value=None
    ):
        proc = Processor(id="triples-policy-test")
    proc.policy_event_publisher = MagicMock()
    proc.policy_event_publisher.emit_evaluations = AsyncMock()
    return proc


class FakeTriplesClient:
    """In-memory backing triples-query RPC client for a single workspace."""

    def __init__(self, triples):
        self.triples = list(triples)
        self.requests = []

    async def request(self, req, recipient):
        self.requests.append(req)
        matched = [t for t in self.triples if self._matches(t, req)]
        resp = TriplesQueryResponse(triples=matched, error=None, is_final=True)
        await recipient(resp)

    @staticmethod
    def _matches(triple, req):
        if req.g == POLICY_GRAPH:
            return False
        if req.s is not None and triple.s != req.s:
            return False
        if req.p is not None and triple.p != req.p:
            return False
        if req.o is not None and triple.o != req.o:
            return False
        return True


class FakeFlow:
    """Minimal flow harness exposing workspace, triples-request, and response."""

    def __init__(self, workspace, triples_client):
        self.workspace = workspace
        self._triples_client = triples_client
        self.sent_responses = []
        self._response_producer = MagicMock()
        self._response_producer.send = AsyncMock(side_effect=self._record_send)

    async def _record_send(self, resp, properties=None):
        self.sent_responses.append((resp, properties))

    def __call__(self, name):
        if name == "triples-request":
            return self._triples_client
        if name == "response":
            return self._response_producer
        raise KeyError(name)


def make_msg(request, req_id="req-1"):
    msg = MagicMock()
    msg.value.return_value = request
    msg.properties.return_value = {"id": req_id}
    return msg


def seed_workspace_policy(proc, workspace, collection, policy):
    """Pre-populate _policy_cache for (workspace, collection) with a real LoadedPolicy."""
    import time

    from trustgraph.policy.policy_filter import PolicyFilter

    pf = PolicyFilter(
        query_fn=AsyncMock(return_value=[]),
        sparql_cache=proc._sparql_cache,
    )
    required_preds = pf._discover_predicates([policy])
    proc._policy_cache[(workspace, collection)] = (
        [policy],
        required_preds,
        time.monotonic(),
    )


class TestTriplesPolicyWorkspaceIsolation:

    @pytest.mark.asyncio
    async def test_allowed_in_ws_a_does_not_bypass_block_in_ws_b(self):
        """An allow determination cached in ws-a must NOT leak a blocked node in ws-b."""
        proc = make_processor()
        user_ctx = UserContext(user_id=f"{EX}users/alice", roles=[f"{EX}roles/analyst"])
        node_iri = f"{EX}doc/1"

        node_triples = [
            make_literal_triple(node_iri, f"{EX}classification", "secret"),
            make_literal_triple(node_iri, f"{EX}title", "Sensitive Report"),
        ]

        # ws-a only blocks "top-secret" -> "secret" is ALLOWED
        ws_a_policy = make_blocking_policy(
            f"{EX}policies/ws-a-top-secret", "WS-A Top Secret", "top-secret",
        )
        # ws-b blocks "secret" -> "secret" is BLOCKED
        ws_b_policy = make_blocking_policy(
            f"{EX}policies/ws-b-secret", "WS-B Secret", "secret",
        )
        seed_workspace_policy(proc, "ws-a", "default", ws_a_policy)
        seed_workspace_policy(proc, "ws-b", "default", ws_b_policy)

        req = TriplesQueryRequest(
            s=Term(type=IRI, iri=node_iri),
            p=None,
            o=None,
            collection="default",
            g="",
            user_context=user_ctx,
        )

        # 1. Query ws-a first: allowed and cached
        flow_a = FakeFlow("ws-a", FakeTriplesClient(node_triples))
        await proc.on_message(make_msg(req, "req-a"), None, flow_a)

        triples_a = [t for resp, _ in flow_a.sent_responses for t in (resp.triples or [])]
        assert len(triples_a) == 2

        # 2. Query ws-b with identical user_context, collection, graph, and node IRI:
        #    MUST be blocked by ws-b's policy, not allowed via ws-a's cached decision.
        flow_b = FakeFlow("ws-b", FakeTriplesClient(node_triples))
        await proc.on_message(make_msg(req, "req-b"), None, flow_b)

        triples_b = [t for resp, _ in flow_b.sent_responses for t in (resp.triples or [])]
        assert triples_b == [], (
            "Cross-workspace NodeDeterminationCache leak: ws-a allow decision "
            "bypassed ws-b blocking policy!"
        )

    @pytest.mark.asyncio
    async def test_blocked_in_ws_b_does_not_poison_allow_in_ws_a(self):
        """A block determination cached in ws-b must NOT falsely block the node in ws-a."""
        proc = make_processor()
        user_ctx = UserContext(user_id=f"{EX}users/alice", roles=[f"{EX}roles/analyst"])
        node_iri = f"{EX}doc/1"

        node_triples = [
            make_literal_triple(node_iri, f"{EX}classification", "secret"),
            make_literal_triple(node_iri, f"{EX}title", "Sensitive Report"),
        ]

        ws_a_policy = make_blocking_policy(
            f"{EX}policies/ws-a-top-secret", "WS-A Top Secret", "top-secret",
        )
        ws_b_policy = make_blocking_policy(
            f"{EX}policies/ws-b-secret", "WS-B Secret", "secret",
        )
        seed_workspace_policy(proc, "ws-a", "default", ws_a_policy)
        seed_workspace_policy(proc, "ws-b", "default", ws_b_policy)

        req = TriplesQueryRequest(
            s=Term(type=IRI, iri=node_iri),
            p=None,
            o=None,
            collection="default",
            g="",
            user_context=user_ctx,
        )

        # 1. Query ws-b first: blocked and cached
        flow_b = FakeFlow("ws-b", FakeTriplesClient(node_triples))
        await proc.on_message(make_msg(req, "req-b"), None, flow_b)

        triples_b = [t for resp, _ in flow_b.sent_responses for t in (resp.triples or [])]
        assert triples_b == []

        # 2. Query ws-a next: must be allowed, not poisoned by ws-b's block cache entry
        flow_a = FakeFlow("ws-a", FakeTriplesClient(node_triples))
        await proc.on_message(make_msg(req, "req-a"), None, flow_a)

        triples_a = [t for resp, _ in flow_a.sent_responses for t in (resp.triples or [])]
        assert len(triples_a) == 2

    @pytest.mark.asyncio
    async def test_same_policy_different_node_data_per_workspace(self):
        """Same policy in both workspaces, but node is public in ws-a and restricted in ws-b."""
        proc = make_processor()
        user_ctx = UserContext(user_id=f"{EX}users/bob", roles=[f"{EX}roles/viewer"])
        node_iri = f"{EX}entity/shared-id"

        policy = make_blocking_policy(
            f"{EX}policies/block-restricted", "Block Restricted", "restricted",
        )
        seed_workspace_policy(proc, "ws-a", "default", policy)
        seed_workspace_policy(proc, "ws-b", "default", policy)

        ws_a_triples = [
            make_literal_triple(node_iri, f"{EX}classification", "public"),
        ]
        ws_b_triples = [
            make_literal_triple(node_iri, f"{EX}classification", "restricted"),
        ]

        req = TriplesQueryRequest(
            s=Term(type=IRI, iri=node_iri),
            p=None,
            o=None,
            collection="default",
            g="",
            user_context=user_ctx,
        )

        flow_a = FakeFlow("ws-a", FakeTriplesClient(ws_a_triples))
        await proc.on_message(make_msg(req, "req-a"), None, flow_a)
        assert len(flow_a.sent_responses[0][0].triples) == 1

        flow_b = FakeFlow("ws-b", FakeTriplesClient(ws_b_triples))
        await proc.on_message(make_msg(req, "req-b"), None, flow_b)
        triples_b = [t for resp, _ in flow_b.sent_responses for t in (resp.triples or [])]
        assert triples_b == []

    @pytest.mark.asyncio
    async def test_intra_workspace_node_cache_still_hits_and_caches_are_distinct(self):
        """Repeated queries in the same workspace still hit that workspace's node cache."""
        proc = make_processor()
        user_ctx = UserContext(user_id=f"{EX}users/alice", roles=[f"{EX}roles/analyst"])
        node_iri = f"{EX}doc/cached"

        node_triples = [
            make_literal_triple(node_iri, f"{EX}classification", "secret"),
        ]

        policy = make_blocking_policy(
            f"{EX}policies/block-top-secret", "Block Top Secret", "top-secret",
        )
        seed_workspace_policy(proc, "ws-a", "default", policy)
        seed_workspace_policy(proc, "ws-b", "default", policy)

        req = TriplesQueryRequest(
            s=Term(type=IRI, iri=node_iri),
            p=None,
            o=None,
            collection="default",
            g="",
            user_context=user_ctx,
        )

        client_a = FakeTriplesClient(node_triples)
        flow_a1 = FakeFlow("ws-a", client_a)
        await proc.on_message(make_msg(req, "req-a1"), None, flow_a1)
        requests_after_first = len(client_a.requests)

        # Second query in ws-a: main query runs (+1), but hydration does NOT re-run
        flow_a2 = FakeFlow("ws-a", client_a)
        await proc.on_message(make_msg(req, "req-a2"), None, flow_a2)
        assert len(client_a.requests) == requests_after_first + 1

        # Query ws-b and confirm separate NodeDeterminationCache instances per workspace
        flow_b = FakeFlow("ws-b", FakeTriplesClient(node_triples))
        await proc.on_message(make_msg(req, "req-b"), None, flow_b)

        assert isinstance(proc._node_caches["ws-a"], NodeDeterminationCache)
        assert isinstance(proc._node_caches["ws-b"], NodeDeterminationCache)
        assert proc._node_caches["ws-a"] is not proc._node_caches["ws-b"]
