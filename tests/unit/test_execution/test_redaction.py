"""
Tests for apply_redaction — per-chunk redaction of artifact entries
based on policy directives (strip, mask).
"""

from trustgraph.schema import RedactionDirective
from trustgraph.execution.orchestrator.service import apply_redaction


class TestStripRedaction:

    def test_strip_removes_column_and_row_values(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [
                    {"name": "id", "type": "integer"},
                    {"name": "ssn", "type": "string"},
                    {"name": "name", "type": "string"},
                ],
                "rows": [
                    {"id": 1, "ssn": "123-45-6789", "name": "Alice"},
                    {"id": 2, "ssn": "987-65-4321", "name": "Bob"},
                ],
            },
        }
        directives = [RedactionDirective(field="ssn", method="strip")]
        result = apply_redaction(entry, directives)

        cols = result["artifact"]["columns"]
        assert [c["name"] for c in cols] == ["id", "name"]

        for row in result["artifact"]["rows"]:
            assert "ssn" not in row

    def test_strip_multiple_columns(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [
                    {"name": "id"}, {"name": "ssn"}, {"name": "dob"},
                ],
                "rows": [{"id": 1, "ssn": "x", "dob": "2000-01-01"}],
            },
        }
        directives = [
            RedactionDirective(field="ssn", method="strip"),
            RedactionDirective(field="dob", method="strip"),
        ]
        result = apply_redaction(entry, directives)
        assert [c["name"] for c in result["artifact"]["columns"]] == ["id"]
        assert result["artifact"]["rows"] == [{"id": 1}]

    def test_strip_nonexistent_column_is_no_op(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [{"name": "id"}],
                "rows": [{"id": 1}],
            },
        }
        directives = [RedactionDirective(field="nope", method="strip")]
        result = apply_redaction(entry, directives)
        assert result["artifact"]["columns"] == [{"name": "id"}]
        assert result["artifact"]["rows"] == [{"id": 1}]


class TestMaskRedaction:

    def test_mask_replaces_values(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [{"name": "id"}, {"name": "ssn"}],
                "rows": [
                    {"id": 1, "ssn": "123-45-6789"},
                    {"id": 2, "ssn": "987-65-4321"},
                ],
            },
        }
        directives = [RedactionDirective(field="ssn", method="mask")]
        result = apply_redaction(entry, directives)

        assert [c["name"] for c in result["artifact"]["columns"]] == [
            "id", "ssn",
        ]
        for row in result["artifact"]["rows"]:
            assert row["ssn"] == "***"
            assert isinstance(row["id"], int)

    def test_mask_nonexistent_column_is_no_op(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [{"name": "id"}],
                "rows": [{"id": 1}],
            },
        }
        directives = [RedactionDirective(field="nope", method="mask")]
        result = apply_redaction(entry, directives)
        assert result["artifact"]["rows"] == [{"id": 1}]


class TestMixedRedaction:

    def test_strip_and_mask_together(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [
                    {"name": "id"}, {"name": "ssn"}, {"name": "email"},
                ],
                "rows": [
                    {"id": 1, "ssn": "x", "email": "a@b.com"},
                ],
            },
        }
        directives = [
            RedactionDirective(field="ssn", method="strip"),
            RedactionDirective(field="email", method="mask"),
        ]
        result = apply_redaction(entry, directives)
        assert [c["name"] for c in result["artifact"]["columns"]] == [
            "id", "email",
        ]
        assert result["artifact"]["rows"] == [
            {"id": 1, "email": "***"},
        ]


class TestNonTabularRedaction:

    def test_non_tabular_returned_unchanged(self):
        entry = {
            "artifact-type": "TextBlobArtifact",
            "artifact": {"text": "sensitive data"},
        }
        directives = [RedactionDirective(field="text", method="strip")]
        result = apply_redaction(entry, directives)
        assert result == entry

    def test_empty_directives_is_no_op(self):
        entry = {
            "artifact-type": "TabularArtifact",
            "artifact": {
                "columns": [{"name": "id"}],
                "rows": [{"id": 1}],
            },
        }
        result = apply_redaction(entry, [])
        assert result["artifact"]["rows"] == [{"id": 1}]
