"""
Tests for the execution policy evaluator — the evaluation graph built from
a user context, and rule evaluation against it.
"""

from trustgraph.schema import (
    UserContext, Assignment, Entitlement, OverrideAuthority,
    ExecutionPlanStep,
)
import json

from trustgraph.execution.policy.evaluator import (
    TG_UC, TG_EXEC, CONTEXT_IRI, SUBJECT_IRI,
    build_eval_graph, parse_rules, evaluate_rules,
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


def _text_artifact(text):
    return {"artifact-type": "TextBlobArtifact", "artifact": {"text": text}}


PARAM_RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec: <https://trustgraph.ai/ontology/exec/> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix ex: <http://example.org/> .

ex:deny-hr-payroll-schema a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Deny ;
              sh:resultMessage "access to hr_payroll schema denied" ]
        }
        WHERE {
            eval:subject tg-exec:invokesCapability ?cap .
            ?cap tg-exec:capabilityId "duckdb-query" .
            eval:subject tg-exec:input ?p .
            ?p tg-exec:inputKey "schema" ;
               tg-exec:artifact ?a .
            ?a a tg-exec:TextBlobArtifact ;
               tg-exec:text "hr_payroll" .
        }
    ''' ] .
"""


class TestStepIngressWithParams:

    def test_deny_by_schema_param(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            inputs={"schema": _text_artifact("hr_payroll")},
        )
        result = evaluate_rules(
            parse_rules(PARAM_RULES), "step-ingress",
            None, step, None,
        )
        assert result["verdict"] == "DENY"
        assert "hr_payroll" in result["message"]

    def test_allow_other_schema(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            inputs={"schema": _text_artifact("public")},
        )
        result = evaluate_rules(
            parse_rules(PARAM_RULES), "step-ingress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"

    def test_allow_no_schema_param(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
        )
        result = evaluate_rules(
            parse_rules(PARAM_RULES), "step-ingress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"

    def test_allow_different_capability(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="text-gen",
            inputs={"schema": _text_artifact("hr_payroll")},
        )
        result = evaluate_rules(
            parse_rules(PARAM_RULES), "step-ingress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"

    def test_bare_string_param_rejected(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="x",
            inputs={"schema": "hr_payroll"},
        )
        import pytest
        with pytest.raises(ValueError, match="Bare string input"):
            build_eval_graph("step-ingress", None, step, None)

    def test_ref_param_in_graph(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="x",
            inputs={"query": "ref:step-0:query-spec"},
        )
        g = build_eval_graph("step-ingress", None, step, None)
        param_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.input))
        assert len(param_nodes) == 1
        node = param_nodes[0]
        assert str(g.value(node, TG_EXEC.inputKey)) == "query"
        assert str(g.value(node, TG_EXEC.inputRef)) == "step-0:query-spec"

    def test_input_param_in_graph(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="x",
            inputs={"question": "input:user-question"},
        )
        g = build_eval_graph("step-ingress", None, step, None)
        param_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.input))
        assert len(param_nodes) == 1
        node = param_nodes[0]
        assert str(g.value(node, TG_EXEC.inputKey)) == "question"
        assert str(g.value(node, TG_EXEC.inputBinding)) == "user-question"

    def test_artifact_param_in_graph(self):
        from rdflib import RDF
        step = ExecutionPlanStep(
            step_id="s1", capability="x",
            inputs={
                "schema": _text_artifact("hr_payroll"),
                "question": _text_artifact("show employees"),
            },
        )
        g = build_eval_graph("step-ingress", None, step, None)
        param_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.input))
        assert len(param_nodes) == 2
        keys = set()
        for node in param_nodes:
            key = str(g.value(node, TG_EXEC.inputKey))
            keys.add(key)
            art = g.value(node, TG_EXEC.artifact)
            assert art is not None
            assert (art, RDF.type, TG_EXEC.TextBlobArtifact) in g
            text = str(g.value(art, TG_EXEC.text))
            if key == "schema":
                assert text == "hr_payroll"
            elif key == "question":
                assert text == "show employees"
        assert keys == {"schema", "question"}


EGRESS_RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec: <https://trustgraph.ai/ontology/exec/> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix ex: <http://example.org/> .

ex:deny-tabular-from-duckdb a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Deny ;
              sh:resultMessage "duckdb tabular output blocked" ]
        }
        WHERE {
            eval:subject tg-exec:invokesCapability ?cap .
            ?cap tg-exec:capabilityId "duckdb-query" .
            eval:subject tg-exec:outputArtifactType tg-exec:TabularArtifact .
        }
    ''' ] .
"""


class TestStepEgressGraph:

    def test_output_port_added_to_graph(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            output_port="data", output_artifact_type="TabularArtifact",
        )
        g = build_eval_graph("step-egress", None, step, None)
        ports = list(g.objects(SUBJECT_IRI, TG_EXEC.outputPort))
        assert len(ports) == 1
        assert str(ports[0]) == "data"

    def test_artifact_type_mapped_to_iri(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            output_port="data", output_artifact_type="TabularArtifact",
        )
        g = build_eval_graph("step-egress", None, step, None)
        types = list(g.objects(SUBJECT_IRI, TG_EXEC.outputArtifactType))
        assert len(types) == 1
        assert types[0] == TG_EXEC.TabularArtifact

    def test_unknown_artifact_type_stored_as_literal(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="x",
            output_port="out", output_artifact_type="CustomThing",
        )
        g = build_eval_graph("step-egress", None, step, None)
        types = list(g.objects(SUBJECT_IRI, TG_EXEC.outputArtifactType))
        assert len(types) == 1
        assert str(types[0]) == "CustomThing"

    def test_no_output_fields_when_empty(self):
        step = ExecutionPlanStep(step_id="s1", capability="x")
        g = build_eval_graph("step-egress", None, step, None)
        assert len(list(g.objects(SUBJECT_IRI, TG_EXEC.outputPort))) == 0
        assert len(list(
            g.objects(SUBJECT_IRI, TG_EXEC.outputArtifactType),
        )) == 0


class TestStepEgressRules:

    def test_deny_duckdb_tabular_output(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            output_port="data", output_artifact_type="TabularArtifact",
        )
        result = evaluate_rules(
            parse_rules(EGRESS_RULES), "step-egress",
            None, step, None,
        )
        assert result["verdict"] == "DENY"
        assert result["message"] == "duckdb tabular output blocked"

    def test_allow_different_capability(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="text-gen",
            output_port="data", output_artifact_type="TabularArtifact",
        )
        result = evaluate_rules(
            parse_rules(EGRESS_RULES), "step-egress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"

    def test_allow_different_artifact_type(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            output_port="text", output_artifact_type="TextBlobArtifact",
        )
        result = evaluate_rules(
            parse_rules(EGRESS_RULES), "step-egress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"


FILTER_EGRESS_RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec: <https://trustgraph.ai/ontology/exec/> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix ex: <http://example.org/> .

ex:strip-ssn-from-duckdb a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Filter ;
              tg-exec-pol:affectedField "ssn" ;
              tg-exec-pol:redactionMethod tg-exec-pol:Strip ;
              sh:resultMessage "strip ssn column" ]
        }
        WHERE {
            eval:subject tg-exec:invokesCapability ?cap .
            ?cap tg-exec:capabilityId "duckdb-query" .
            eval:subject tg-exec:outputArtifactType tg-exec:TabularArtifact .
        }
    ''' ] .
"""


class TestFilterEgressRules:

    def test_filter_returns_verdict_and_directives(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
            output_port="data", output_artifact_type="TabularArtifact",
        )
        result = evaluate_rules(
            parse_rules(FILTER_EGRESS_RULES), "step-egress",
            None, step, None,
        )
        assert result["verdict"] == "FILTER"
        assert result["message"] == "strip ssn column"
        assert len(result["redaction_fields"]) == 1
        assert result["redaction_fields"][0]["field"] == "ssn"
        assert result["redaction_fields"][0]["method"] == "strip"

    def test_filter_does_not_match_other_capability(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="text-gen",
            output_port="data", output_artifact_type="TabularArtifact",
        )
        result = evaluate_rules(
            parse_rules(FILTER_EGRESS_RULES), "step-egress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"


INLINE_INGRESS_RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec: <https://trustgraph.ai/ontology/exec/> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix ex: <http://example.org/> .

ex:inspect-duckdb-query-input a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:InlinePolicy ;
              tg-exec-pol:inlinePort "query" ;
              sh:resultMessage "inspect query input" ]
        }
        WHERE {
            eval:subject tg-exec:invokesCapability ?cap .
            ?cap tg-exec:capabilityId "duckdb-query" .
        }
    ''' ] .
"""

ARTIFACT_INGRESS_RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec: <https://trustgraph.ai/ontology/exec/> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix ex: <http://example.org/> .

ex:deny-ssn-in-query a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Deny ;
              sh:resultMessage "query references sensitive column: ssn" ]
        }
        WHERE {
            eval:subject tg-exec:outputArtifact ?art .
            ?art tg-exec:columnName "ssn" .
        }
    ''' ] .
"""


class TestInlineIngressRules:

    def test_inline_policy_with_port(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="duckdb-query",
        )
        result = evaluate_rules(
            parse_rules(INLINE_INGRESS_RULES), "step-ingress",
            None, step, None,
        )
        assert result["verdict"] == "INLINE_POLICY"
        assert result["inline_ports"] == ["query"]
        assert result["message"] == "inspect query input"

    def test_inline_policy_no_match(self):
        step = ExecutionPlanStep(
            step_id="s1", capability="text-gen",
        )
        result = evaluate_rules(
            parse_rules(INLINE_INGRESS_RULES), "step-ingress",
            None, step, None,
        )
        assert result["verdict"] == "ALLOW"
        assert result["inline_ports"] == []


class TestArtifactIngressRules:

    def _make_artifacts(self, port, chunks):
        return json.dumps({port: chunks})

    def test_deny_ssn_in_query_input(self):
        artifacts = self._make_artifacts("query", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "id"}, {"name": "ssn"}],
                    "rows": [],
                },
            },
        ])
        step = ExecutionPlanStep(step_id="s1", capability="duckdb-query")
        result = evaluate_rules(
            parse_rules(ARTIFACT_INGRESS_RULES), "artifact-ingress",
            None, step, None, artifacts=artifacts,
        )
        assert result["verdict"] == "DENY"
        assert "ssn" in result["message"]

    def test_allow_clean_query_input(self):
        artifacts = self._make_artifacts("query", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "id"}, {"name": "name"}],
                    "rows": [],
                },
            },
        ])
        step = ExecutionPlanStep(step_id="s1", capability="duckdb-query")
        result = evaluate_rules(
            parse_rules(ARTIFACT_INGRESS_RULES), "artifact-ingress",
            None, step, None, artifacts=artifacts,
        )
        assert result["verdict"] == "ALLOW"


ARTIFACT_EGRESS_RULES = """
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix tg-exec: <https://trustgraph.ai/ontology/exec/> .
@prefix tg-exec-pol: <https://trustgraph.ai/ontology/exec-pol/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <http://example.org/> .

ex:deny-ssn-column a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Deny ;
              sh:resultMessage "output contains sensitive column: ssn" ]
        }
        WHERE {
            eval:subject tg-exec:outputArtifact ?art .
            ?art tg-exec:columnName "ssn" .
        }
    ''' ] .

ex:deny-large-output a sh:NodeShape ;
    sh:target [ a sh:SPARQLTarget ; sh:select "SELECT $this WHERE { }" ] ;
    sh:rule [ a sh:SPARQLRule ; sh:construct '''
        CONSTRUCT {
            [ a sh:ValidationResult ;
              tg-exec-pol:verdict tg-exec-pol:Deny ;
              sh:resultMessage "output exceeds row limit" ]
        }
        WHERE {
            eval:subject tg-exec:outputArtifact ?art .
            ?art tg-exec:rowCount ?count .
            FILTER (?count > 100)
        }
    ''' ] .
"""


class TestArtifactEgressGraph:

    def _make_artifacts(self, port, chunks):
        return json.dumps({port: chunks})

    def test_tabular_column_names_in_graph(self):
        artifacts = self._make_artifacts("data", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [
                        {"name": "id", "type": "integer"},
                        {"name": "name", "type": "string"},
                        {"name": "ssn", "type": "string"},
                    ],
                    "rows": [{"id": 1, "name": "Alice", "ssn": "123"}],
                },
            },
        ])
        g = build_eval_graph(
            "artifact-egress", None, ExecutionPlanStep(), None,
            artifacts=artifacts,
        )
        art_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.outputArtifact))
        assert len(art_nodes) == 1
        col_names = sorted(
            str(n) for n in g.objects(art_nodes[0], TG_EXEC.columnName)
        )
        assert col_names == ["id", "name", "ssn"]

    def test_tabular_row_count_across_chunks(self):
        artifacts = self._make_artifacts("data", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "x"}],
                    "rows": [{"x": 1}, {"x": 2}],
                },
            },
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "x"}],
                    "rows": [{"x": 3}],
                },
            },
        ])
        g = build_eval_graph(
            "artifact-egress", None, ExecutionPlanStep(), None,
            artifacts=artifacts,
        )
        art_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.outputArtifact))
        row_counts = list(g.objects(art_nodes[0], TG_EXEC.rowCount))
        assert len(row_counts) == 1
        assert row_counts[0].toPython() == 3

    def test_artifact_type_as_iri(self):
        artifacts = self._make_artifacts("data", [
            {"artifact-type": "TabularArtifact", "artifact": {
                "columns": [], "rows": [],
            }},
        ])
        g = build_eval_graph(
            "artifact-egress", None, ExecutionPlanStep(), None,
            artifacts=artifacts,
        )
        from rdflib import RDF
        art_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.outputArtifact))
        types = list(g.objects(art_nodes[0], RDF.type))
        assert TG_EXEC.TabularArtifact in types

    def test_unknown_type_as_literal(self):
        artifacts = self._make_artifacts("out", [
            {"artifact-type": "CustomThing", "artifact": {}},
        ])
        g = build_eval_graph(
            "artifact-egress", None, ExecutionPlanStep(), None,
            artifacts=artifacts,
        )
        art_nodes = list(g.objects(SUBJECT_IRI, TG_EXEC.outputArtifact))
        types = list(
            g.objects(art_nodes[0], TG_EXEC.outputArtifactType),
        )
        assert len(types) == 1
        assert str(types[0]) == "CustomThing"

    def test_empty_artifacts_adds_nothing(self):
        g = build_eval_graph(
            "artifact-egress", None, ExecutionPlanStep(), None,
            artifacts="",
        )
        assert len(list(
            g.objects(SUBJECT_IRI, TG_EXEC.outputArtifact),
        )) == 0


class TestArtifactEgressRules:

    def _make_artifacts(self, port, chunks):
        return json.dumps({port: chunks})

    def test_deny_ssn_column(self):
        artifacts = self._make_artifacts("data", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [
                        {"name": "id"}, {"name": "ssn"},
                    ],
                    "rows": [{"id": 1, "ssn": "123-45-6789"}],
                },
            },
        ])
        step = ExecutionPlanStep(step_id="s1", capability="duckdb-query")
        result = evaluate_rules(
            parse_rules(ARTIFACT_EGRESS_RULES), "artifact-egress",
            None, step, None, artifacts=artifacts,
        )
        assert result["verdict"] == "DENY"
        assert "ssn" in result["message"]

    def test_allow_no_ssn_column(self):
        artifacts = self._make_artifacts("data", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "id"}, {"name": "name"}],
                    "rows": [{"id": 1, "name": "Alice"}],
                },
            },
        ])
        step = ExecutionPlanStep(step_id="s1", capability="duckdb-query")
        result = evaluate_rules(
            parse_rules(ARTIFACT_EGRESS_RULES), "artifact-egress",
            None, step, None, artifacts=artifacts,
        )
        assert result["verdict"] == "ALLOW"

    def test_deny_large_output(self):
        rows = [{"x": i} for i in range(150)]
        artifacts = self._make_artifacts("data", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "x"}],
                    "rows": rows,
                },
            },
        ])
        step = ExecutionPlanStep(step_id="s1", capability="duckdb-query")
        result = evaluate_rules(
            parse_rules(ARTIFACT_EGRESS_RULES), "artifact-egress",
            None, step, None, artifacts=artifacts,
        )
        assert result["verdict"] == "DENY"
        assert "row limit" in result["message"]

    def test_allow_small_output(self):
        rows = [{"x": i} for i in range(50)]
        artifacts = self._make_artifacts("data", [
            {
                "artifact-type": "TabularArtifact",
                "artifact": {
                    "columns": [{"name": "x"}],
                    "rows": rows,
                },
            },
        ])
        step = ExecutionPlanStep(step_id="s1", capability="duckdb-query")
        result = evaluate_rules(
            parse_rules(ARTIFACT_EGRESS_RULES), "artifact-egress",
            None, step, None, artifacts=artifacts,
        )
        assert result["verdict"] == "ALLOW"
