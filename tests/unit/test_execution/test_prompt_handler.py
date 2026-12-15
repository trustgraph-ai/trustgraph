"""
Tests for the prompt action handler — variable parsing from both
TextBlobArtifact (JSON string) and SimpleRecordArtifact (plain dict).
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.prompt_handler import PromptHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None):
    prompt_client = MagicMock()
    result = MagicMock()
    result.response_type = "text"
    result.text = "response text"
    result.object = None
    result.objects = None
    prompt_client.prompt = AsyncMock(return_value=result)

    def flow_fn(name):
        if name == "prompt-request":
            return prompt_client
        raise ValueError(f"Unknown flow: {name}")

    inv = Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports={**handler.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )
    inv._prompt_client = prompt_client
    return inv


class TestPromptHandlerVariables:

    @pytest.mark.asyncio
    async def test_simple_record_artifact_accepted(self):
        handler = PromptHandler()
        sender = AsyncMock()
        inv = make_invocation(handler, sender=sender)

        inputs = {
            "id": [{"text": "describe-person"}],
            "variables": [{"name": "Alan Turing", "nationality": "British"}],
        }

        await handler._invoke(inv, inputs)

        inv._prompt_client.prompt.assert_called_once()
        call_kwargs = inv._prompt_client.prompt.call_args
        assert call_kwargs.kwargs["variables"] == {
            "name": "Alan Turing",
            "nationality": "British",
        }
        assert call_kwargs.kwargs["id"] == "describe-person"

    @pytest.mark.asyncio
    async def test_text_blob_json_string_accepted(self):
        handler = PromptHandler()
        sender = AsyncMock()
        inv = make_invocation(handler, sender=sender)

        variables = {"city": "London", "country": "UK"}
        inputs = {
            "id": [{"text": "describe-place"}],
            "variables": [{"text": json.dumps(variables)}],
        }

        await handler._invoke(inv, inputs)

        call_kwargs = inv._prompt_client.prompt.call_args
        assert call_kwargs.kwargs["variables"] == variables

    @pytest.mark.asyncio
    async def test_text_blob_invalid_json_raises(self):
        handler = PromptHandler()
        inv = make_invocation(handler)

        inputs = {
            "id": [{"text": "template-1"}],
            "variables": [{"text": "not valid json{"}],
        }

        with pytest.raises(HandlerError, match="valid JSON"):
            await handler._invoke(inv, inputs)

    @pytest.mark.asyncio
    async def test_text_blob_non_object_raises(self):
        handler = PromptHandler()
        inv = make_invocation(handler)

        inputs = {
            "id": [{"text": "template-1"}],
            "variables": [{"text": '"just a string"'}],
        }

        with pytest.raises(HandlerError, match="JSON object"):
            await handler._invoke(inv, inputs)

    @pytest.mark.asyncio
    async def test_missing_id_raises(self):
        handler = PromptHandler()
        inv = make_invocation(handler)

        inputs = {
            "variables": [{"name": "Alice"}],
        }

        with pytest.raises(HandlerError, match="'id' input"):
            await handler._invoke(inv, inputs)

    @pytest.mark.asyncio
    async def test_missing_variables_raises(self):
        handler = PromptHandler()
        inv = make_invocation(handler)

        inputs = {
            "id": [{"text": "template-1"}],
        }

        with pytest.raises(HandlerError, match="'variables' input"):
            await handler._invoke(inv, inputs)

    @pytest.mark.asyncio
    async def test_empty_simple_record_accepted(self):
        handler = PromptHandler()
        inv = make_invocation(handler)

        inputs = {
            "id": [{"text": "template-1"}],
            "variables": [{}],
        }

        await handler._invoke(inv, inputs)

        call_kwargs = inv._prompt_client.prompt.call_args
        assert call_kwargs.kwargs["variables"] == {}

    @pytest.mark.asyncio
    async def test_text_blob_empty_defaults_to_empty_dict(self):
        handler = PromptHandler()
        inv = make_invocation(handler)

        inputs = {
            "id": [{"text": "template-1"}],
            "variables": [{"text": "{}"}],
        }

        await handler._invoke(inv, inputs)

        call_kwargs = inv._prompt_client.prompt.call_args
        assert call_kwargs.kwargs["variables"] == {}


# ---------------------------------------------------------------------------
# Validator ref type checking with transforms
# ---------------------------------------------------------------------------

class TestValidatorRefTypeChecking:
    """
    Regression tests for the planner validator — a ref from a step with
    an output transform should be validated against the post-transform
    type, not the raw output type.
    """

    def setup_method(self):
        from trustgraph.execution.planner.service import Processor
        self.processor = Processor.__new__(Processor)

    def test_ref_valid_through_transform(self):
        """ref from ExtractedFields→SimpleRecord via transform should pass."""
        from trustgraph.schema import ExecutionPlanStep

        caps = {
            "extract": {
                "name": "extract",
                "inputs": [
                    {"port": "state", "artifact_type": "TextBlobArtifact"},
                ],
                "outputs": [
                    {"port": "extracted", "artifact_type": "ExtractedFieldsArtifact"},
                ],
            },
            "prompt": {
                "name": "prompt",
                "inputs": [
                    {"port": "variables", "artifact_type": "SimpleRecordArtifact"},
                ],
                "outputs": [
                    {"port": "response", "artifact_type": "TextBlobArtifact"},
                ],
            },
        }

        steps = [
            ExecutionPlanStep(
                step_id="1",
                capability="extract",
                action="field-extraction",
                params={"state": {"artifact-type": "TextBlobArtifact", "artifact": {"text": "data"}}},
                output_transforms={
                    "extracted": {"mapping": {"name": "$.answers.name.[0]"}},
                },
            ),
            ExecutionPlanStep(
                step_id="2",
                capability="prompt",
                action="prompt",
                depends_on=["1"],
                params={"variables": "ref:1:extracted"},
            ),
        ]

        # Should not raise — post-transform type is SimpleRecordArtifact
        self.processor.validate_plan(steps, caps)

    def test_ref_invalid_type_mismatch_raises(self):
        """ref with genuine type mismatch should still fail."""
        from trustgraph.schema import ExecutionPlanStep

        caps = {
            "source": {
                "name": "source",
                "inputs": [],
                "outputs": [
                    {"port": "out", "artifact_type": "TextBlobArtifact"},
                ],
            },
            "sink": {
                "name": "sink",
                "inputs": [
                    {"port": "data", "artifact_type": "TabularArtifact"},
                ],
                "outputs": [],
            },
        }

        steps = [
            ExecutionPlanStep(
                step_id="1",
                capability="source",
                params={},
            ),
            ExecutionPlanStep(
                step_id="2",
                capability="sink",
                params={"data": "ref:1:out"},
            ),
        ]

        with pytest.raises(ValueError, match="TextBlobArtifact.*TabularArtifact"):
            self.processor.validate_plan(steps, caps)
