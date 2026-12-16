"""
Tests for LlmSynthesisHandler — input buffering via on_input,
streaming LLM output via on_inputs_complete, and error handling.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock
from dataclasses import dataclass

from trustgraph.execution.action_worker.synthesis import LlmSynthesisHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


@dataclass
class FakeStreamResponse:
    response: str = ""
    end_of_stream: bool = False
    in_token: int | None = None
    out_token: int | None = None
    model: str | None = None


@dataclass
class FakeStreamResult:
    text: str | None = None
    in_token: int | None = None
    out_token: int | None = None
    model: str | None = None


def make_invocation(handler, sender=None, chunks=None):
    if chunks is None:
        chunks = [
            FakeStreamResponse(response="Hello "),
            FakeStreamResponse(response="world"),
        ]

    async def fake_text_completion_stream(
        system, prompt, handler, timeout=600,
        response_format=None, schema=None,
    ):
        for chunk in chunks:
            await handler(chunk)
        return FakeStreamResult(
            text=None, in_token=10, out_token=5, model="test",
        )

    completion_client = MagicMock()
    completion_client.text_completion_stream = AsyncMock(
        side_effect=fake_text_completion_stream,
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
        output_ports={**handler.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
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
    async def test_streams_chunks_through_report_port(self):
        h = LlmSynthesisHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(inv, "goal", {"text": "Summarise"}, True)
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        assert len(calls) >= 3

        data_sends = [
            c for c in calls
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]

        assert len(data_sends) == 2
        assert inv._output_closed.get("report", False) is True

        first_artifacts = json.loads(data_sends[0][0][0].artifacts)
        assert first_artifacts["report"]["artifact"]["narrative"] == "Hello "

        second_artifacts = json.loads(data_sends[1][0][0].artifacts)
        assert second_artifacts["report"]["artifact"]["narrative"] == "world"

    @pytest.mark.asyncio
    async def test_uses_streaming_api(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.on_input(inv, "goal", {"text": "test"}, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        completion.text_completion_stream.assert_called_once()

    @pytest.mark.asyncio
    async def test_custom_system_prompt(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "system", {"text": "You are a pirate"}, True,
        )
        await h.on_input(inv, "goal", {"text": "Tell me"}, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion_stream.call_args[1]
        assert call_kwargs["system"] == "You are a pirate"

    @pytest.mark.asyncio
    async def test_data_included_in_prompt(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        tabular = {
            "columns": [{"name": "year"}, {"name": "revenue"}],
            "rows": [{"year": "2024", "revenue": "100"}],
        }

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "goal", {"text": "Analyse"}, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion_stream.call_args[1]
        assert "Data:" in call_kwargs["prompt"]
        assert "year" in call_kwargs["prompt"]

    @pytest.mark.asyncio
    async def test_multiple_data_chunks_merged_in_prompt(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        chunk1 = {
            "columns": [{"name": "year"}, {"name": "revenue"}],
            "rows": [{"year": "2023", "revenue": "90"}],
        }
        chunk2 = {
            "columns": [{"name": "year"}, {"name": "revenue"}],
            "rows": [{"year": "2024", "revenue": "100"}],
        }
        chunk3 = {
            "columns": [{"name": "year"}, {"name": "revenue"}],
            "rows": [{"year": "2025", "revenue": "115"}],
        }

        await h.on_input(inv, "data", chunk1, False)
        await h.on_input(inv, "data", chunk2, False)
        await h.on_input(inv, "data", chunk3, True)
        await h.on_input(inv, "goal", {"text": "Analyse"}, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        prompt = completion.text_completion_stream.call_args[1]["prompt"]
        assert "2023 | 90" in prompt
        assert "2024 | 100" in prompt
        assert "2025 | 115" in prompt
        assert prompt.count("year | revenue") == 1

    @pytest.mark.asyncio
    async def test_multiple_data_chunks_edge_cases(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.on_input(inv, "data", {}, False)
        await h.on_input(inv, "data", {
            "columns": [{"name": "id"}, {"name": "label"}],
            "rows": [],
        }, False)
        await h.on_input(inv, "data", {
            "rows": [{"id": "1", "label": "alpha"}],
        }, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        prompt = completion.text_completion_stream.call_args[1]["prompt"]
        assert "id | label" in prompt
        assert "1 | alpha" in prompt

    @pytest.mark.asyncio
    async def test_response_format_passed_through(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.on_input(
            inv, "response-format", {"text": "json"}, True,
        )
        await h.on_input(inv, "goal", {"text": "x"}, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion_stream.call_args[1]
        assert call_kwargs["response_format"] == "json"

    @pytest.mark.asyncio
    async def test_no_inputs_raises(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="at least one"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_on_input_does_not_trigger_processing(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(inv, "goal", {"text": "part1"}, False)
        await h.on_input(inv, "goal", {"text": "part2"}, True)

        completion = inv.flow("text-completion-request")
        completion.text_completion_stream.assert_not_called()

    @pytest.mark.asyncio
    async def test_multiple_inputs_combined(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.on_input(inv, "goal", {"text": "Summarise"}, True)
        await h.on_input(
            inv, "context", {"text": "Some background"}, True,
        )
        await h.on_input(inv, "prompt", {"text": "Be detailed"}, True)
        await h.on_inputs_complete(inv)

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion_stream.call_args[1]
        assert "Some background" in call_kwargs["prompt"]
        assert "Be detailed" in call_kwargs["prompt"]
        assert "Summarise" in call_kwargs["prompt"]

    @pytest.mark.asyncio
    async def test_empty_chunks_not_sent(self):
        h = LlmSynthesisHandler()
        sender = AsyncMock()
        inv = make_invocation(
            h, sender=sender,
            chunks=[
                FakeStreamResponse(response=""),
                FakeStreamResponse(response="text"),
                FakeStreamResponse(response=""),
            ],
        )

        await h.on_input(inv, "goal", {"text": "go"}, True)
        await h.on_inputs_complete(inv)

        data_non_final = [
            c for c in sender.call_args_list
            if not c[0][0].is_final
            and c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]
        assert len(data_non_final) == 1
        artifacts = json.loads(data_non_final[0][0][0].artifacts)
        assert artifacts["report"]["artifact"]["narrative"] == "text"

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        await h.on_input(inv, "goal", {"text": "partial"}, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed_after_streaming(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(inv, "goal", {"text": "go"}, True)
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("report", False) is True
