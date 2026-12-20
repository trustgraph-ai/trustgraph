"""
Tests for artifact transform functions used by the orchestrator —
apply_output_transform and apply_input_transform.
"""

import asyncio
import json
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from trustgraph.execution.orchestrator.service import (
    Processor,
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


# ---------------------------------------------------------------------------
# Orchestrator _execute_plan / deliver_to_port — virtual port buffering
# ---------------------------------------------------------------------------

@dataclass
class _FakeActionResponse:
    artifacts: str = ""
    is_final: bool = True
    error: object = None


class _FakeActionSession:
    """In-memory action session that records delivered inputs and emits
    configured outputs once inputs are complete."""

    def __init__(self, all_open_event, outputs_by_step):
        self.all_open_event = all_open_event
        self.outputs_by_step = outputs_by_step
        self.received_inputs = []
        self._inputs_complete = asyncio.Event()
        self.step_id = None

    async def send_input(
        self, run_id, step_id, capability, port, artifact,
        artifact_type=None, is_final=False, user_context=None, parent_uri="",
    ):
        self.step_id = step_id
        self.received_inputs.append({
            "step_id": step_id,
            "port": port,
            "artifact": artifact,
            "artifact_type": artifact_type,
            "is_final": is_final,
        })

    async def send_inputs_complete(self, run_id, step_id, capability):
        self.step_id = step_id
        self._inputs_complete.set()

    async def receive(self):
        await self.all_open_event.wait()
        await self._inputs_complete.wait()
        outputs = self.outputs_by_step.get(self.step_id, {})
        yield _FakeActionResponse(
            artifacts=json.dumps(outputs) if outputs else "",
            is_final=True,
        )

    def close(self):
        pass


class _FakeActionClient:

    def __init__(self, expected_sessions, outputs_by_step):
        self.expected_sessions = expected_sessions
        self.outputs_by_step = outputs_by_step
        self.all_open = asyncio.Event()
        self.sessions = []

    async def open_session(self):
        session = _FakeActionSession(self.all_open, self.outputs_by_step)
        self.sessions.append(session)
        if len(self.sessions) >= self.expected_sessions:
            self.all_open.set()
        return session


def _make_orchestrator():
    proc = Processor.__new__(Processor)
    proc.id = "test-orchestrator"
    if not hasattr(Processor, "step_duration_metric"):
        metric = MagicMock()
        metric.labels.return_value = metric
        Processor.orchestrator_duration_metric = metric
        Processor.step_duration_metric = metric
        Processor.step_count_metric = metric
        Processor.plan_fail_metric = metric
    return proc


def _make_flow(action_client):
    response_producer = MagicMock()
    response_producer.send = AsyncMock()

    verification_client = AsyncMock()
    verification_client.verify = AsyncMock(return_value=MagicMock(
        valid=True, violations=[], tier=1,
    ))

    def flow(name):
        if name == "policy-request":
            return None
        if name == "action-request":
            return action_client
        if name == "verification-request":
            return verification_client
        if name == "response":
            return response_producer
        raise KeyError(name)

    return flow


class TestOrchestratorInputTransformDelivery:
    """Verify deliver_to_port buffers virtual ports by from-port so
    apply_input_transform resolves mapped fields correctly."""

    @pytest.mark.asyncio
    async def test_virtual_port_name_differs_from_field_name(self):
        """When from-port != field_name (e.g. vp-name -> name), the merged
        artifact must contain the mapped values instead of an empty dict."""
        steps = [
            {
                "step-id": "s1",
                "capability": "get-name",
                "params": {},
            },
            {
                "step-id": "s2",
                "capability": "get-age",
                "params": {},
            },
            {
                "step-id": "s3",
                "capability": "merge-consumer",
                "depends-on": ["s1", "s2"],
                "params": {
                    "vp-name": "ref:s1:out",
                    "vp-age": "ref:s2:out",
                },
                "input-transforms": {
                    "record": {
                        "fields": {
                            "name": {"from-port": "vp-name"},
                            "age": {"from-port": "vp-age"},
                        },
                    },
                },
            },
        ]

        outputs = {
            "s1": {
                "out": {
                    "artifact-type": "SimpleRecordArtifact",
                    "artifact": {"name": "Alice"},
                },
            },
            "s2": {
                "out": {
                    "artifact-type": "SimpleRecordArtifact",
                    "artifact": {"age": 30},
                },
            },
            "s3": {},
        }

        action_client = _FakeActionClient(len(steps), outputs)
        proc = _make_orchestrator()
        flow = _make_flow(action_client)

        await proc._execute_plan(
            run_id="run-1",
            plan_id="plan-1",
            response_id="resp-1",
            steps=steps,
            flow=flow,
            user_context=None,
        )

        s3_inputs = [
            inp
            for sess in action_client.sessions
            for inp in sess.received_inputs
            if inp["step_id"] == "s3"
        ]
        assert len(s3_inputs) == 1
        assert s3_inputs[0]["port"] == "record"
        assert s3_inputs[0]["artifact_type"] == "SimpleRecordArtifact"
        assert s3_inputs[0]["artifact"] == {"name": "Alice", "age": 30}

    @pytest.mark.asyncio
    async def test_virtual_port_name_matches_field_name(self):
        """When from-port == field_name, delivery still produces the expected
        merged artifact."""
        steps = [
            {
                "step-id": "s1",
                "capability": "merge-consumer",
                "params": {
                    "name": {
                        "artifact-type": "SimpleRecordArtifact",
                        "artifact": {"name": "Alice"},
                    },
                },
                "input-transforms": {
                    "record": {
                        "fields": {
                            "name": {"from-port": "name"},
                        },
                    },
                },
            },
        ]

        action_client = _FakeActionClient(len(steps), {"s1": {}})
        proc = _make_orchestrator()
        flow = _make_flow(action_client)

        await proc._execute_plan(
            run_id="run-2",
            plan_id="plan-2",
            response_id="resp-2",
            steps=steps,
            flow=flow,
            user_context=None,
        )

        s1_inputs = [
            inp
            for sess in action_client.sessions
            for inp in sess.received_inputs
            if inp["step_id"] == "s1"
        ]
        assert len(s1_inputs) == 1
        assert s1_inputs[0]["port"] == "record"
        assert s1_inputs[0]["artifact"] == {"name": "Alice"}

    @pytest.mark.asyncio
    async def test_multiple_fields_from_same_virtual_port(self):
        """Multiple fields extracting different JSONPaths from the same
        from-port must trigger delivery once that port arrives."""
        steps = [
            {
                "step-id": "s1",
                "capability": "get-location",
                "params": {},
            },
            {
                "step-id": "s2",
                "capability": "location-consumer",
                "depends-on": ["s1"],
                "params": {
                    "vp-loc": "ref:s1:out",
                },
                "input-transforms": {
                    "record": {
                        "fields": {
                            "city": {
                                "from-port": "vp-loc",
                                "path": "$.address.city",
                            },
                            "country": {
                                "from-port": "vp-loc",
                                "path": "$.address.country",
                            },
                        },
                    },
                },
            },
        ]

        outputs = {
            "s1": {
                "out": {
                    "artifact-type": "SimpleRecordArtifact",
                    "artifact": {
                        "address": {"city": "London", "country": "UK"},
                    },
                },
            },
            "s2": {},
        }

        action_client = _FakeActionClient(len(steps), outputs)
        proc = _make_orchestrator()
        flow = _make_flow(action_client)

        await proc._execute_plan(
            run_id="run-3",
            plan_id="plan-3",
            response_id="resp-3",
            steps=steps,
            flow=flow,
            user_context=None,
        )

        s2_inputs = [
            inp
            for sess in action_client.sessions
            for inp in sess.received_inputs
            if inp["step_id"] == "s2"
        ]
        assert len(s2_inputs) == 1
        assert s2_inputs[0]["port"] == "record"
        assert s2_inputs[0]["artifact"] == {"city": "London", "country": "UK"}
