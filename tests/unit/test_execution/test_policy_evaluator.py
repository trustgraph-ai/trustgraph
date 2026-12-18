"""
Tests for the execution policy evaluator — the evaluation graph built from
a user context, and rule evaluation against it.
"""

from trustgraph.schema import (
    UserContext, Assignment, Entitlement, OverrideAuthority,
    ExecutionPlanStep,
)
from trustgraph.execution.policy.evaluator import (
    TG_UC, CONTEXT_IRI, build_eval_graph, parse_rules, evaluate_rules,
)


RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix tg-uc: <https://trustgraph.ai/ns/user-context/> .
@prefix ex: <http://example.org/> .

ex:deny-revoked-write a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Deny ;
              sh:resultMessage "revoked write" ]
        }
        WHERE {
            eval:context tg-uc:assignment ?a .
            ?a tg-uc:scope "write" ; tg-uc:status "revoked" .
        }
    ''' ] .
"""


def make_context(assignments):
    return UserContext(user_id="alice", assignments=assignments)


class TestUserContextGraph:

    def test_assignments_with_same_resource_stay_separate(self):
        ctx = make_context([
            Assignment(resource="repo", scope="read", status="active"),
            Assignment(resource="repo", scope="write", status="revoked"),
        ])
        g = build_eval_graph(
            "step-ingress", None, ExecutionPlanStep(), ctx,
        )

        nodes = list(g.objects(CONTEXT_IRI, TG_UC.assignment))
        assert len(nodes) == 2

        for node in nodes:
            assert len(list(g.objects(node, TG_UC.scope))) == 1
            assert len(list(g.objects(node, TG_UC.status))) == 1

    def test_entitlements_with_same_scope_stay_separate(self):
        ctx = UserContext(user_id="alice", entitlements=[
            Entitlement(resource_scope="docs", access_level="read"),
            Entitlement(resource_scope="docs", access_level="write"),
        ])
        g = build_eval_graph(
            "step-ingress", None, ExecutionPlanStep(), ctx,
        )

        nodes = list(g.objects(CONTEXT_IRI, TG_UC.entitlement))
        assert len(nodes) == 2
        for node in nodes:
            assert len(list(g.objects(node, TG_UC.accessLevel))) == 1

    def test_override_authorities_with_same_area_stay_separate(self):
        ctx = UserContext(user_id="alice", override_authorities=[
            OverrideAuthority(policy_area="export", condition="audited"),
            OverrideAuthority(policy_area="export", condition="emergency"),
        ])
        g = build_eval_graph(
            "step-ingress", None, ExecutionPlanStep(), ctx,
        )

        nodes = list(g.objects(CONTEXT_IRI, TG_UC.overrideAuthority))
        assert len(nodes) == 2
        for node in nodes:
            assert len(list(g.objects(node, TG_UC.condition))) == 1


class TestEvaluateRules:

    def test_rule_does_not_match_attributes_of_different_assignments(self):
        # "write" is active and "read" is revoked; no single assignment is
        # both "write" and "revoked", so the rule must not fire.
        ctx = make_context([
            Assignment(resource="repo", scope="write", status="active"),
            Assignment(resource="repo", scope="read", status="revoked"),
        ])
        result = evaluate_rules(
            parse_rules(RULES), "step-ingress",
            None, ExecutionPlanStep(), ctx,
        )
        assert result["verdict"] == "ALLOW"
        assert result["matched_rule"] is None

    def test_rule_matches_single_assignment(self):
        ctx = make_context([
            Assignment(resource="repo", scope="write", status="revoked"),
        ])
        result = evaluate_rules(
            parse_rules(RULES), "step-ingress",
            None, ExecutionPlanStep(), ctx,
        )
        assert result["verdict"] == "DENY"
        assert result["message"] == "revoked write"
