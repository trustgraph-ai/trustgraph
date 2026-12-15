"""
Tests for system1 handlers — ClozeHandler, DecisionScoringHandler,
FieldExtractionHandler. All are BufferingActionHandler subclasses
with single service calls.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.system1 import (
    ClozeHandler,
    DecisionScoringHandler,
    FieldExtractionHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None, flow_name=None,
                    service_mock=None):
    def flow_fn(name):
        if service_mock and name == flow_name:
            return service_mock
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports={**handler.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )


def make_cloze_service(label="positive", confidence=0.95):
    svc = MagicMock()
    resp = MagicMock()
    resp.label = label
    resp.confidence = confidence
    svc.predict = AsyncMock(return_value=resp)
    return svc


def make_scoring_service(answers=None, model="test-model"):
    svc = MagicMock()
    resp = MagicMock()
    resp.answers = answers or {"q1": "yes"}
    resp.model = model
    svc.score = AsyncMock(return_value=resp)
    return svc


def make_extraction_service(answers=None, model="test-model"):
    svc = MagicMock()
    resp = MagicMock()
    resp.answers = answers or {"name": "Alice"}
    resp.model = model
    svc.extract = AsyncMock(return_value=resp)
    return svc


class TestClozeHandler:

    def test_has_expected_ports(self):
        h = ClozeHandler()
        assert "model" in h.inputs
        assert "query" in h.inputs
        assert "classification" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_classification(self):
        h = ClozeHandler()
        sender = AsyncMock()
        svc = make_cloze_service(label="positive", confidence=0.95)
        inv = make_invocation(
            h, sender=sender,
            flow_name="cloze-request", service_mock=svc,
        )

        await h.on_input(inv, "model", {"text": "bert-base"}, True)
        await h.on_input(inv, "query", {"text": "This is great"}, True)
        await h.on_inputs_complete(inv)

        svc.predict.assert_awaited_once()
        call_kwargs = svc.predict.call_args[1]
        assert call_kwargs["model"] == "bert-base"
        assert call_kwargs["query"] == "This is great"

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "classification" in arts:
                    artifact = arts["classification"]["artifact"]
                    assert artifact["label"] == "positive"
                    assert artifact["confidence"] == 0.95
                    return

        pytest.fail("No classification artifact found")

    @pytest.mark.asyncio
    async def test_missing_model_raises(self):
        h = ClozeHandler()
        svc = make_cloze_service()
        inv = make_invocation(
            h, flow_name="cloze-request", service_mock=svc,
        )

        await h.on_input(inv, "query", {"text": "test"}, True)

        with pytest.raises(HandlerError, match="model"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = ClozeHandler()
        svc = make_cloze_service()
        inv = make_invocation(
            h, flow_name="cloze-request", service_mock=svc,
        )

        await h.on_input(inv, "model", {"text": "bert"}, True)

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_empty_query_raises(self):
        h = ClozeHandler()
        svc = make_cloze_service()
        inv = make_invocation(
            h, flow_name="cloze-request", service_mock=svc,
        )

        await h.on_input(inv, "model", {"text": "bert"}, True)
        await h.on_input(inv, "query", {"text": ""}, True)

        with pytest.raises(HandlerError, match="non-empty"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = ClozeHandler()
        svc = make_cloze_service()
        inv = make_invocation(
            h, flow_name="cloze-request", service_mock=svc,
        )

        await h.on_input(inv, "model", {"text": "bert"}, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers


class TestDecisionScoringHandler:

    def test_has_expected_ports(self):
        h = DecisionScoringHandler()
        assert "state" in h.inputs
        assert "questions" in h.inputs
        assert "decision" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_scoring(self):
        h = DecisionScoringHandler()
        sender = AsyncMock()
        answers = {"eligible": "yes", "risk": "low"}
        svc = make_scoring_service(answers=answers, model="gpt-test")
        inv = make_invocation(
            h, sender=sender,
            flow_name="decision-scoring-request", service_mock=svc,
        )

        state_json = json.dumps({"age": 30, "income": 50000})
        questions_json = json.dumps({
            "eligible": "Is the applicant eligible?",
            "risk": "What is the risk level?",
        })

        await h.on_input(inv, "state", {"text": state_json}, True)
        await h.on_input(
            inv, "questions", {"text": questions_json}, True,
        )
        await h.on_inputs_complete(inv)

        svc.score.assert_awaited_once()
        call_kwargs = svc.score.call_args[1]
        assert call_kwargs["state"] == {"age": 30, "income": 50000}

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "decision" in arts:
                    artifact = arts["decision"]["artifact"]
                    assert artifact["answers"] == answers
                    assert artifact["model"] == "gpt-test"
                    return

        pytest.fail("No decision artifact found")

    @pytest.mark.asyncio
    async def test_state_fallback_to_text_dict(self):
        h = DecisionScoringHandler()
        sender = AsyncMock()
        svc = make_scoring_service()
        inv = make_invocation(
            h, sender=sender,
            flow_name="decision-scoring-request", service_mock=svc,
        )

        await h.on_input(
            inv, "state", {"text": "plain text state"}, True,
        )
        await h.on_input(
            inv, "questions", {"text": json.dumps({"q": "?"})}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = svc.score.call_args[1]
        assert call_kwargs["state"] == {"text": "plain text state"}

    @pytest.mark.asyncio
    async def test_missing_state_raises(self):
        h = DecisionScoringHandler()
        svc = make_scoring_service()
        inv = make_invocation(
            h, flow_name="decision-scoring-request", service_mock=svc,
        )

        await h.on_input(
            inv, "questions", {"text": json.dumps({"q": "?"})}, True,
        )

        with pytest.raises(HandlerError, match="state"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_questions_raises(self):
        h = DecisionScoringHandler()
        svc = make_scoring_service()
        inv = make_invocation(
            h, flow_name="decision-scoring-request", service_mock=svc,
        )

        await h.on_input(inv, "state", {"text": "x"}, True)

        with pytest.raises(HandlerError, match="questions"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = DecisionScoringHandler()
        svc = make_scoring_service()
        inv = make_invocation(
            h, flow_name="decision-scoring-request", service_mock=svc,
        )

        await h.on_input(inv, "state", {"text": "x"}, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers


class TestFieldExtractionHandler:

    def test_has_expected_ports(self):
        h = FieldExtractionHandler()
        assert "state" in h.inputs
        assert "fields" in h.inputs
        assert "extracted" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_extraction(self):
        h = FieldExtractionHandler()
        sender = AsyncMock()
        answers = {"name": "Alice", "age": "30"}
        svc = make_extraction_service(answers=answers, model="extract-v1")
        inv = make_invocation(
            h, sender=sender,
            flow_name="field-extraction-request", service_mock=svc,
        )

        state_json = json.dumps({"document": "Alice is 30 years old"})
        fields_json = json.dumps({
            "name": "The person's name",
            "age": "The person's age",
        })

        await h.on_input(inv, "state", {"text": state_json}, True)
        await h.on_input(inv, "fields", {"text": fields_json}, True)
        await h.on_inputs_complete(inv)

        svc.extract.assert_awaited_once()
        call_kwargs = svc.extract.call_args[1]
        assert call_kwargs["state"] == {
            "document": "Alice is 30 years old",
        }

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "extracted" in arts:
                    artifact = arts["extracted"]["artifact"]
                    assert artifact["answers"] == answers
                    assert artifact["model"] == "extract-v1"
                    return

        pytest.fail("No extracted artifact found")

    @pytest.mark.asyncio
    async def test_state_fallback_to_text_dict(self):
        h = FieldExtractionHandler()
        sender = AsyncMock()
        svc = make_extraction_service()
        inv = make_invocation(
            h, sender=sender,
            flow_name="field-extraction-request", service_mock=svc,
        )

        await h.on_input(
            inv, "state", {"text": "plain text"}, True,
        )
        await h.on_input(
            inv, "fields",
            {"text": json.dumps({"name": "?"})}, True,
        )
        await h.on_inputs_complete(inv)

        call_kwargs = svc.extract.call_args[1]
        assert call_kwargs["state"] == {"text": "plain text"}

    @pytest.mark.asyncio
    async def test_missing_state_raises(self):
        h = FieldExtractionHandler()
        svc = make_extraction_service()
        inv = make_invocation(
            h, flow_name="field-extraction-request", service_mock=svc,
        )

        await h.on_input(
            inv, "fields",
            {"text": json.dumps({"name": "?"})}, True,
        )

        with pytest.raises(HandlerError, match="state"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_fields_raises(self):
        h = FieldExtractionHandler()
        svc = make_extraction_service()
        inv = make_invocation(
            h, flow_name="field-extraction-request", service_mock=svc,
        )

        await h.on_input(inv, "state", {"text": "x"}, True)

        with pytest.raises(HandlerError, match="fields"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = FieldExtractionHandler()
        svc = make_extraction_service()
        inv = make_invocation(
            h, flow_name="field-extraction-request", service_mock=svc,
        )

        await h.on_input(inv, "state", {"text": "x"}, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers
