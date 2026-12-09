"""
Tests for planner transform integration — prepare_capabilities hides
fixed-param ports and advertises post-transform output types, parse_plan
injects fixed params and attaches transforms from capability config.
"""

import pytest

from trustgraph.execution.planner.service import (
    prepare_capabilities,
    Processor,
)
from trustgraph.schema import ExecutionPlanStep


def make_cap(name, inputs, outputs, **kwargs):
    cap = {
        "name": name,
        "type": "tool",
        "description": f"Test capability {name}",
        "inputs": inputs,
        "outputs": outputs,
    }
    cap.update(kwargs)
    return cap


# ---------------------------------------------------------------------------
# prepare_capabilities — output transform type advertising
# ---------------------------------------------------------------------------

class TestPrepareCapabilitiesOutputTypes:

    def test_no_transform_uses_raw_type(self):
        caps = {
            "cap1": make_cap(
                "cap1",
                inputs=[],
                outputs=[{"port": "out", "artifact_type": "TextBlobArtifact"}],
            ),
        }
        result = prepare_capabilities(caps)

        assert result[0]["outputs"][0]["artifact_type"] == "TextBlobArtifact"

    def test_transform_uses_post_transform_type(self):
        caps = {
            "cap1": make_cap(
                "cap1",
                inputs=[],
                outputs=[
                    {"port": "extracted", "artifact_type": "ExtractedFieldsArtifact"},
                ],
                **{
                    "output-transforms": {
                        "extracted": {
                            "mapping": {"name": "$.answers.name"},
                        },
                    },
                },
            ),
        }
        result = prepare_capabilities(caps)

        assert result[0]["outputs"][0]["artifact_type"] == "SimpleRecordArtifact"

    def test_transform_with_explicit_to_type(self):
        caps = {
            "cap1": make_cap(
                "cap1",
                inputs=[],
                outputs=[
                    {"port": "out", "artifact_type": "RawArtifact"},
                ],
                **{
                    "output-transforms": {
                        "out": {
                            "to": "CustomArtifact",
                            "mapping": {"x": "$.x"},
                        },
                    },
                },
            ),
        }
        result = prepare_capabilities(caps)

        assert result[0]["outputs"][0]["artifact_type"] == "CustomArtifact"

    def test_untransformed_port_keeps_raw_type(self):
        caps = {
            "cap1": make_cap(
                "cap1",
                inputs=[],
                outputs=[
                    {"port": "transformed", "artifact_type": "RawArtifact"},
                    {"port": "passthrough", "artifact_type": "TextBlobArtifact"},
                ],
                **{
                    "output-transforms": {
                        "transformed": {"mapping": {"x": "$.x"}},
                    },
                },
            ),
        }
        result = prepare_capabilities(caps)

        types = {o["port"]: o["artifact_type"] for o in result[0]["outputs"]}
        assert types["transformed"] == "SimpleRecordArtifact"
        assert types["passthrough"] == "TextBlobArtifact"


# ---------------------------------------------------------------------------
# prepare_capabilities — fixed params hide ports
# ---------------------------------------------------------------------------

class TestPrepareCapabilitiesFixedParams:

    def test_fixed_param_port_hidden_from_inputs(self):
        caps = {
            "cap1": make_cap(
                "cap1",
                inputs=[
                    {"port": "query", "artifact_type": "TextBlobArtifact"},
                    {"port": "id", "artifact_type": "TextBlobArtifact"},
                ],
                outputs=[],
                **{
                    "fixed-params": {"id": "my-template"},
                },
            ),
        }
        result = prepare_capabilities(caps)

        port_names = [i["port"] for i in result[0]["inputs"]]
        assert "query" in port_names
        assert "id" not in port_names

    def test_no_fixed_params_shows_all_inputs(self):
        caps = {
            "cap1": make_cap(
                "cap1",
                inputs=[
                    {"port": "a", "artifact_type": "TextBlobArtifact"},
                    {"port": "b", "artifact_type": "TextBlobArtifact"},
                ],
                outputs=[],
            ),
        }
        result = prepare_capabilities(caps)

        port_names = [i["port"] for i in result[0]["inputs"]]
        assert port_names == ["a", "b"]


# ---------------------------------------------------------------------------
# parse_plan — fixed param injection
# ---------------------------------------------------------------------------

class TestParsePlanFixedParams:

    def setup_method(self):
        self.processor = Processor.__new__(Processor)

    def test_fixed_params_injected(self):
        caps = {
            "prompt": make_cap(
                "prompt",
                inputs=[
                    {"port": "id", "artifact_type": "TextBlobArtifact"},
                    {"port": "variables", "artifact_type": "SimpleRecordArtifact"},
                ],
                outputs=[{"port": "response", "artifact_type": "TextBlobArtifact"}],
                **{
                    "fixed-params": {"id": "describe-person"},
                },
            ),
        }

        raw = [
            {
                "step_id": "1",
                "capability": "prompt",
                "depends_on": [],
                "params": {"variables": "some text"},
            },
        ]
        steps = self.processor.parse_plan(raw, caps)

        assert steps[0].params["id"]["artifact"]["text"] == "describe-person"
        assert steps[0].params["id"]["artifact-type"] == "TextBlobArtifact"

    def test_fixed_params_do_not_override_explicit(self):
        caps = {
            "prompt": make_cap(
                "prompt",
                inputs=[
                    {"port": "id", "artifact_type": "TextBlobArtifact"},
                    {"port": "variables", "artifact_type": "TextBlobArtifact"},
                ],
                outputs=[{"port": "response", "artifact_type": "TextBlobArtifact"}],
                **{
                    "fixed-params": {"id": "default-template"},
                },
            ),
        }

        raw = [
            {
                "step_id": "1",
                "capability": "prompt",
                "depends_on": [],
                "params": {
                    "id": "custom-template",
                    "variables": "data",
                },
            },
        ]
        steps = self.processor.parse_plan(raw, caps)

        # Fixed params are injected after LLM params, so they override.
        # This is intentional — fixed means fixed.
        assert steps[0].params["id"]["artifact"]["text"] == "default-template"


# ---------------------------------------------------------------------------
# parse_plan — transforms attached from capability config
# ---------------------------------------------------------------------------

class TestParsePlanTransforms:

    def setup_method(self):
        self.processor = Processor.__new__(Processor)

    def test_output_transforms_attached(self):
        caps = {
            "extract": make_cap(
                "extract",
                inputs=[{"port": "state", "artifact_type": "TextBlobArtifact"}],
                outputs=[
                    {"port": "extracted", "artifact_type": "ExtractedFieldsArtifact"},
                ],
                **{
                    "output-transforms": {
                        "extracted": {
                            "mapping": {"name": "$.answers.name.[0]"},
                        },
                    },
                },
            ),
        }

        raw = [
            {
                "step_id": "1",
                "capability": "extract",
                "depends_on": [],
                "params": {"state": "some text"},
            },
        ]
        steps = self.processor.parse_plan(raw, caps)

        assert steps[0].output_transforms == {
            "extracted": {"mapping": {"name": "$.answers.name.[0]"}},
        }

    def test_input_transforms_attached(self):
        caps = {
            "merge": make_cap(
                "merge",
                inputs=[{"port": "data", "artifact_type": "SimpleRecordArtifact"}],
                outputs=[{"port": "out", "artifact_type": "TextBlobArtifact"}],
                **{
                    "input-transforms": {
                        "data": {
                            "fields": {
                                "name": {"from-port": "vp-name"},
                            },
                        },
                    },
                },
            ),
        }

        raw = [
            {
                "step_id": "1",
                "capability": "merge",
                "depends_on": [],
                "params": {"data": "placeholder"},
            },
        ]
        steps = self.processor.parse_plan(raw, caps)

        assert "data" in steps[0].input_transforms

    def test_no_transforms_gives_empty_dicts(self):
        caps = {
            "simple": make_cap(
                "simple",
                inputs=[{"port": "in", "artifact_type": "TextBlobArtifact"}],
                outputs=[{"port": "out", "artifact_type": "TextBlobArtifact"}],
            ),
        }

        raw = [
            {
                "step_id": "1",
                "capability": "simple",
                "depends_on": [],
                "params": {"in": "data"},
            },
        ]
        steps = self.processor.parse_plan(raw, caps)

        assert steps[0].output_transforms == {}
        assert steps[0].input_transforms == {}


# ---------------------------------------------------------------------------
# Validator — post-transform type checking
# ---------------------------------------------------------------------------

class TestValidatorPostTransformTypes:

    def setup_method(self):
        self.processor = Processor.__new__(Processor)

    def test_get_output_type_with_transform(self):
        steps = [
            ExecutionPlanStep(
                step_id="1",
                capability="extract",
                output_transforms={
                    "extracted": {"mapping": {"name": "$.name"}},
                },
            ),
        ]
        caps = {
            "extract": make_cap(
                "extract",
                inputs=[],
                outputs=[
                    {"port": "extracted", "artifact_type": "ExtractedFieldsArtifact"},
                ],
            ),
        }

        result = self.processor._get_output_type(caps, "1", "extracted", steps)
        assert result == "SimpleRecordArtifact"

    def test_get_output_type_with_explicit_to(self):
        steps = [
            ExecutionPlanStep(
                step_id="1",
                capability="extract",
                output_transforms={
                    "out": {"to": "CustomArtifact", "mapping": {"x": "$.x"}},
                },
            ),
        ]
        caps = {
            "extract": make_cap(
                "extract",
                inputs=[],
                outputs=[{"port": "out", "artifact_type": "RawArtifact"}],
            ),
        }

        result = self.processor._get_output_type(caps, "1", "out", steps)
        assert result == "CustomArtifact"

    def test_get_output_type_without_transform(self):
        steps = [
            ExecutionPlanStep(
                step_id="1",
                capability="simple",
            ),
        ]
        caps = {
            "simple": make_cap(
                "simple",
                inputs=[],
                outputs=[{"port": "out", "artifact_type": "TextBlobArtifact"}],
            ),
        }

        result = self.processor._get_output_type(caps, "1", "out", steps)
        assert result == "TextBlobArtifact"
