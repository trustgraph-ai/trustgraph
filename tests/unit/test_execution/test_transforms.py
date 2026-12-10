"""
Tests for artifact transform functions used by the orchestrator —
apply_output_transform and apply_input_transform.
"""

import pytest

from trustgraph.execution.orchestrator.service import (
    apply_output_transform,
    apply_input_transform,
)


# ---------------------------------------------------------------------------
# apply_output_transform
# ---------------------------------------------------------------------------

class TestApplyOutputTransform:

    def test_basic_mapping(self):
        entry = {
            "artifact-type": "ExtractedFieldsArtifact",
            "artifact": {
                "answers": {"name": ["Alan Turing"], "nationality": ["British"]},
                "model": "test-model",
            },
        }
        transform = {
            "mapping": {
                "name": "$.answers.name.[0]",
                "nationality": "$.answers.nationality.[0]",
            },
        }
        result = apply_output_transform(entry, transform)

        assert result["artifact-type"] == "SimpleRecordArtifact"
        assert result["artifact"]["name"] == "Alan Turing"
        assert result["artifact"]["nationality"] == "British"

    def test_custom_target_type(self):
        entry = {
            "artifact-type": "SomeArtifact",
            "artifact": {"value": 42},
        }
        transform = {
            "to": "CustomArtifact",
            "mapping": {"v": "$.value"},
        }
        result = apply_output_transform(entry, transform)

        assert result["artifact-type"] == "CustomArtifact"
        assert result["artifact"]["v"] == 42

    def test_default_target_type_is_simple_record(self):
        entry = {"artifact": {"x": 1}}
        transform = {"mapping": {"x": "$.x"}}
        result = apply_output_transform(entry, transform)

        assert result["artifact-type"] == "SimpleRecordArtifact"

    def test_missing_path_produces_empty_field(self):
        entry = {"artifact": {"a": 1}}
        transform = {"mapping": {"b": "$.nonexistent"}}
        result = apply_output_transform(entry, transform)

        assert "b" not in result["artifact"]

    def test_empty_mapping(self):
        entry = {"artifact": {"a": 1}}
        transform = {"mapping": {}}
        result = apply_output_transform(entry, transform)

        assert result["artifact"] == {}
        assert result["artifact-type"] == "SimpleRecordArtifact"

    def test_nested_path(self):
        entry = {
            "artifact": {
                "data": {"inner": {"deep": "found"}},
            },
        }
        transform = {"mapping": {"val": "$.data.inner.deep"}}
        result = apply_output_transform(entry, transform)

        assert result["artifact"]["val"] == "found"

    def test_array_index(self):
        entry = {"artifact": {"items": ["a", "b", "c"]}}
        transform = {"mapping": {"second": "$.items.[1]"}}
        result = apply_output_transform(entry, transform)

        assert result["artifact"]["second"] == "b"

    def test_bare_artifact_without_wrapper(self):
        entry = {"name": "Alice", "age": 30}
        transform = {"mapping": {"n": "$.name"}}
        result = apply_output_transform(entry, transform)

        assert result["artifact"]["n"] == "Alice"

    def test_multiple_fields_mixed_hits_and_misses(self):
        entry = {"artifact": {"a": 1, "b": 2}}
        transform = {
            "mapping": {
                "found": "$.a",
                "missing": "$.z",
                "also_found": "$.b",
            },
        }
        result = apply_output_transform(entry, transform)

        assert result["artifact"]["found"] == 1
        assert result["artifact"]["also_found"] == 2
        assert "missing" not in result["artifact"]


# ---------------------------------------------------------------------------
# apply_input_transform
# ---------------------------------------------------------------------------

class TestApplyInputTransform:

    def test_basic_merge(self):
        transform = {
            "fields": {
                "name": {"from-port": "vp-name"},
                "age": {"from-port": "vp-age"},
            },
        }
        buffers = {
            "vp-name": {"name": "Alice"},
            "vp-age": {"age": 30},
        }
        result = apply_input_transform(transform, buffers)

        assert result["artifact-type"] == "SimpleRecordArtifact"
        assert result["artifact"]["name"] == "Alice"
        assert result["artifact"]["age"] == 30

    def test_with_jsonpath(self):
        transform = {
            "fields": {
                "city": {
                    "from-port": "vp-loc",
                    "path": "$.address.city",
                },
            },
        }
        buffers = {
            "vp-loc": {"address": {"city": "London"}},
        }
        result = apply_input_transform(transform, buffers)

        assert result["artifact"]["city"] == "London"

    def test_missing_buffer_skips_field(self):
        transform = {
            "fields": {
                "a": {"from-port": "vp-a"},
                "b": {"from-port": "vp-b"},
            },
        }
        buffers = {
            "vp-a": {"a": 1},
        }
        result = apply_input_transform(transform, buffers)

        assert result["artifact"]["a"] == 1
        assert "b" not in result["artifact"]

    def test_jsonpath_no_match_gives_none(self):
        transform = {
            "fields": {
                "x": {
                    "from-port": "vp-x",
                    "path": "$.nonexistent",
                },
            },
        }
        buffers = {"vp-x": {"other": 1}}
        result = apply_input_transform(transform, buffers)

        assert result["artifact"]["x"] is None

    def test_scalar_buffer_value(self):
        transform = {
            "fields": {
                "val": {"from-port": "vp-val"},
            },
        }
        buffers = {"vp-val": "just a string"}
        result = apply_input_transform(transform, buffers)

        assert result["artifact"]["val"] == "just a string"

    def test_empty_fields(self):
        transform = {"fields": {}}
        buffers = {"vp-a": {"a": 1}}
        result = apply_input_transform(transform, buffers)

        assert result["artifact"] == {}
        assert result["artifact-type"] == "SimpleRecordArtifact"

    def test_dict_buffer_extracts_matching_field_name(self):
        transform = {
            "fields": {
                "name": {"from-port": "vp-data"},
            },
        }
        buffers = {
            "vp-data": {"name": "Bob", "age": 25},
        }
        result = apply_input_transform(transform, buffers)

        assert result["artifact"]["name"] == "Bob"

    def test_dict_buffer_no_matching_field_returns_whole_artifact(self):
        transform = {
            "fields": {
                "info": {"from-port": "vp-data"},
            },
        }
        buffers = {
            "vp-data": {"name": "Bob", "age": 25},
        }
        result = apply_input_transform(transform, buffers)

        assert result["artifact"]["info"] == {"name": "Bob", "age": 25}

    def test_all_buffers_present(self):
        transform = {
            "fields": {
                "x": {"from-port": "vp-x"},
                "y": {"from-port": "vp-y"},
                "z": {"from-port": "vp-z"},
            },
        }
        buffers = {
            "vp-x": {"x": 1},
            "vp-y": {"y": 2},
            "vp-z": {"z": 3},
        }
        result = apply_input_transform(transform, buffers)

        assert result["artifact"] == {"x": 1, "y": 2, "z": 3}
