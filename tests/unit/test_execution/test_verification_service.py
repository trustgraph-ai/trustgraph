"""
Tests for the verification service — tier 1 structural validators
for each artifact type.
"""

import pytest

from trustgraph.schema import VerificationRequest, VerificationResponse, Violation
from trustgraph.execution.verification.service import Processor


@pytest.fixture
def proc():
    p = object.__new__(Processor)
    p.validators = {
        "TabularArtifact": p.validate_tabular,
        "TextBlobArtifact": p.validate_text_blob,
        "SubgraphArtifact": p.validate_subgraph,
        "ExternalReferenceArtifact": p.validate_external_ref,
        "CompositeArtifact": p.validate_composite,
        "ReportArtifact": p.validate_report,
        "QuerySpecArtifact": p.validate_query_spec,
    }
    return p


def make_request(expected_type, artifact=None):
    return VerificationRequest(
        run_id="r1",
        step_id="s1",
        expected_type=expected_type,
        artifact=artifact or {},
    )


class TestVerifyDispatch:

    @pytest.mark.asyncio
    async def test_missing_expected_type(self, proc):
        req = VerificationRequest(run_id="r1", step_id="s1")
        resp = await proc.verify("ws", req, None)
        assert not resp.valid
        assert any(v.field == "expected-type" for v in resp.violations)

    @pytest.mark.asyncio
    async def test_unknown_type(self, proc):
        req = make_request("BogusArtifact")
        resp = await proc.verify("ws", req, None)
        assert not resp.valid
        assert "Unknown artifact type" in resp.violations[0].message

    @pytest.mark.asyncio
    async def test_missing_artifact(self, proc):
        req = VerificationRequest(
            run_id="r1", step_id="s1",
            expected_type="TabularArtifact",
        )
        resp = await proc.verify("ws", req, None)
        assert not resp.valid
        assert any(v.field == "artifact" for v in resp.violations)

    @pytest.mark.asyncio
    async def test_tier_is_1(self, proc):
        req = make_request("TextBlobArtifact", {"text": "hello"})
        resp = await proc.verify("ws", req, None)
        assert resp.tier == 1


class TestTabularValidator:

    def test_valid_tabular(self, proc):
        violations = []
        proc.validate_tabular(
            {"columns": [{"name": "a"}], "rows": [{"a": 1}]},
            violations,
        )
        assert violations == []

    def test_missing_columns(self, proc):
        violations = []
        proc.validate_tabular({"rows": []}, violations)
        assert any(v.field == "columns" for v in violations)

    def test_missing_rows(self, proc):
        violations = []
        proc.validate_tabular({"columns": [{"name": "a"}]}, violations)
        assert any(v.field == "rows" for v in violations)

    def test_columns_not_list(self, proc):
        violations = []
        proc.validate_tabular({"columns": "bad", "rows": []}, violations)
        assert any("must be a list" in v.message for v in violations)

    def test_column_missing_name(self, proc):
        violations = []
        proc.validate_tabular(
            {"columns": [{"type": "int"}], "rows": []},
            violations,
        )
        assert any("missing 'name'" in v.message for v in violations)

    def test_undeclared_column_warning(self, proc):
        violations = []
        proc.validate_tabular(
            {"columns": [{"name": "a"}], "rows": [{"a": 1, "b": 2}]},
            violations,
        )
        warnings = [v for v in violations if v.severity == "warning"]
        assert len(warnings) == 1
        assert "undeclared" in warnings[0].message

    def test_row_not_dict(self, proc):
        violations = []
        proc.validate_tabular(
            {"columns": [{"name": "a"}], "rows": ["bad"]},
            violations,
        )
        assert any("Row must be an object" in v.message for v in violations)


class TestTextBlobValidator:

    def test_valid(self, proc):
        violations = []
        proc.validate_text_blob({"text": "hello"}, violations)
        assert violations == []

    def test_missing_text(self, proc):
        violations = []
        proc.validate_text_blob({}, violations)
        assert any(v.field == "text" for v in violations)

    def test_text_not_string(self, proc):
        violations = []
        proc.validate_text_blob({"text": 123}, violations)
        assert any("must be a string" in v.message for v in violations)

    def test_empty_text_warning(self, proc):
        violations = []
        proc.validate_text_blob({"text": ""}, violations)
        warnings = [v for v in violations if v.severity == "warning"]
        assert len(warnings) == 1


class TestSubgraphValidator:

    def test_valid(self, proc):
        violations = []
        proc.validate_subgraph(
            {"graph": [{"@id": "urn:x", "@type": ["T"]}]},
            violations,
        )
        assert violations == []

    def test_missing_graph(self, proc):
        violations = []
        proc.validate_subgraph({}, violations)
        assert any(v.field == "graph" for v in violations)

    def test_graph_not_list(self, proc):
        violations = []
        proc.validate_subgraph({"graph": "bad"}, violations)
        assert any("must be a list" in v.message for v in violations)

    def test_node_not_dict(self, proc):
        violations = []
        proc.validate_subgraph({"graph": ["bad"]}, violations)
        assert any("must be an object" in v.message for v in violations)


class TestExternalRefValidator:

    def test_valid(self, proc):
        violations = []
        proc.validate_external_ref(
            {"uri": "https://example.com/doc.pdf"},
            violations,
        )
        assert violations == []

    def test_missing_uri(self, proc):
        violations = []
        proc.validate_external_ref({}, violations)
        assert any(v.field == "uri" for v in violations)

    def test_empty_uri(self, proc):
        violations = []
        proc.validate_external_ref({"uri": ""}, violations)
        assert any("empty" in v.message for v in violations)


class TestCompositeValidator:

    def test_valid(self, proc):
        violations = []
        proc.validate_composite(
            {"components": [{"role": "main", "artifact": {}}]},
            violations,
        )
        assert violations == []

    def test_missing_components(self, proc):
        violations = []
        proc.validate_composite({}, violations)
        assert any(v.field == "components" for v in violations)

    def test_empty_components_warning(self, proc):
        violations = []
        proc.validate_composite({"components": []}, violations)
        warnings = [v for v in violations if v.severity == "warning"]
        assert len(warnings) == 1

    def test_missing_role(self, proc):
        violations = []
        proc.validate_composite(
            {"components": [{"artifact": {}}]},
            violations,
        )
        assert any("missing 'role'" in v.message for v in violations)

    def test_missing_artifact_in_component(self, proc):
        violations = []
        proc.validate_composite(
            {"components": [{"role": "main"}]},
            violations,
        )
        assert any("missing 'artifact'" in v.message for v in violations)


class TestReportValidator:

    def test_valid(self, proc):
        violations = []
        proc.validate_report(
            {"format": "markdown", "narrative": "Some text"},
            violations,
        )
        assert violations == []

    def test_missing_format(self, proc):
        violations = []
        proc.validate_report({"narrative": "text"}, violations)
        assert any(v.field == "format" for v in violations)

    def test_unknown_format_warning(self, proc):
        violations = []
        proc.validate_report(
            {"format": "rtf", "narrative": "text"},
            violations,
        )
        warnings = [v for v in violations if v.severity == "warning"]
        assert len(warnings) == 1

    def test_missing_narrative(self, proc):
        violations = []
        proc.validate_report({"format": "markdown"}, violations)
        assert any(v.field == "narrative" for v in violations)

    def test_empty_narrative_warning(self, proc):
        violations = []
        proc.validate_report(
            {"format": "markdown", "narrative": ""},
            violations,
        )
        warnings = [v for v in violations if v.severity == "warning"]
        assert len(warnings) == 1


class TestQuerySpecValidator:

    def test_valid_select(self, proc):
        violations = []
        proc.validate_query_spec(
            {"version": "1", "type": "select",
             "table": "users", "columns": ["name"]},
            violations,
        )
        assert violations == []

    def test_wrong_version(self, proc):
        violations = []
        proc.validate_query_spec(
            {"version": "2", "type": "select",
             "table": "t", "columns": ["c"]},
            violations,
        )
        assert any("version" in v.field for v in violations)

    def test_unknown_query_type(self, proc):
        violations = []
        proc.validate_query_spec(
            {"version": "1", "type": "aggregate"},
            violations,
        )
        assert any("Unknown query type" in v.message for v in violations)

    def test_select_missing_table(self, proc):
        violations = []
        proc.validate_query_spec_select(
            {"columns": ["c"]},
            violations,
        )
        assert any(v.field == "table" for v in violations)

    def test_select_missing_columns(self, proc):
        violations = []
        proc.validate_query_spec_select(
            {"table": "t"},
            violations,
        )
        assert any(v.field == "columns" for v in violations)

    def test_valid_join(self, proc):
        violations = []
        proc.validate_query_spec(
            {
                "version": "1", "type": "join",
                "left": {
                    "version": "1", "type": "select",
                    "table": "a", "columns": ["x"],
                },
                "right": {
                    "version": "1", "type": "select",
                    "table": "b", "columns": ["y"],
                },
                "on": [{"left_column": "x", "right_column": "y"}],
            },
            violations,
        )
        assert violations == []

    def test_join_missing_on(self, proc):
        violations = []
        proc.validate_query_spec_join(
            {
                "left": {
                    "version": "1", "type": "select",
                    "table": "a", "columns": ["x"],
                },
                "right": {
                    "version": "1", "type": "select",
                    "table": "b", "columns": ["y"],
                },
            },
            violations,
        )
        assert any(v.field == "on" for v in violations)


class TestBuildResponse:

    def test_valid_when_no_errors(self, proc):
        req = make_request("TabularArtifact")
        violations = [
            Violation(field="rows[0]", message="extra col", severity="warning"),
        ]
        resp = proc.build_response(req, violations)
        assert resp.valid is True
        assert resp.tier == 1
        assert len(resp.violations) == 1

    def test_invalid_when_errors(self, proc):
        req = make_request("TabularArtifact")
        violations = [
            Violation(field="columns", message="missing", severity="error"),
        ]
        resp = proc.build_response(req, violations)
        assert resp.valid is False
