"""
Tests for LlmSynthesisHandler — input assembly, LLM call,
and output formatting under the BufferingActionHandler interface.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from dataclasses import dataclass

from trustgraph.execution.action_worker.synthesis import LlmSynthesisHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


@dataclass
class FakeCompletion:
    text: str


def make_invocation(handler, sender=None):
    completion_client = AsyncMock()
    completion_client.text_completion = AsyncMock(
        return_value=FakeCompletion(text="LLM says hello"),
    )

    def flow_fn(name):
        if name == "text-completion-request":
            return completion_client
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports=handler.outputs,
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )


class TestLlmSynthesisHandler:

    def test_has_expected_ports(self):
        h = LlmSynthesisHandler()
        assert "goal" in h.inputs
        assert "data" in h.inputs
        assert "prompt" in h.inputs
        assert "report" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_goal_input(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        result = await h.process(inv, {
            "goal": [{"text": "Summarise revenue"}],
        })

        assert result is not None
        assert "report" in result
        assert result["report"]["format"] == "markdown"
        assert "LLM says hello" in result["report"]["narrative"]

        completion = inv.flow("text-completion-request")
        completion.text_completion.assert_called_once()
        call_kwargs = completion.text_completion.call_args[1]
        assert "Summarise revenue" in call_kwargs["prompt"]

    @pytest.mark.asyncio
    async def test_custom_system_prompt(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.process(inv, {
            "system": [{"text": "You are a pirate"}],
            "goal": [{"text": "Tell me about gold"}],
        })

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion.call_args[1]
        assert call_kwargs["system"] == "You are a pirate"

    @pytest.mark.asyncio
    async def test_data_included_in_prompt(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        tabular = {
            "columns": [{"name": "year"}, {"name": "revenue"}],
            "rows": [{"year": "2024", "revenue": "100"}],
        }

        await h.process(inv, {
            "data": [tabular],
            "goal": [{"text": "Analyse"}],
        })

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion.call_args[1]
        assert "Data:" in call_kwargs["prompt"]
        assert "year" in call_kwargs["prompt"]

    @pytest.mark.asyncio
    async def test_response_format_passed_through(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.process(inv, {
            "goal": [{"text": "x"}],
            "response-format": [{"text": "json"}],
        })

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion.call_args[1]
        assert call_kwargs["response_format"] == "json"

    @pytest.mark.asyncio
    async def test_no_inputs_raises(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="at least one"):
            await h.process(inv, {})

    @pytest.mark.asyncio
    async def test_multiple_inputs_combined(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.process(inv, {
            "goal": [{"text": "Summarise"}],
            "context": [{"text": "Some background info"}],
            "prompt": [{"text": "Be detailed"}],
        })

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion.call_args[1]
        assert "Some background info" in call_kwargs["prompt"]
        assert "Be detailed" in call_kwargs["prompt"]
        assert "Summarise" in call_kwargs["prompt"]
