"""
Tests for LlmSynthesisHandler — input buffering, streaming LLM output
through the report port, and error handling.
"""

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
    async def test_streams_chunks_through_report_port(self):
        h = LlmSynthesisHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        inv._mark_input("goal", True)
        await h.on_message(
            inv, "goal", {"text": "Summarise revenue"}, True,
        )

        calls = sender.call_args_list
        assert len(calls) >= 3

        chunk_calls = [c for c in calls if not c[0][0].is_final]
        final_calls = [c for c in calls if c[0][0].is_final]

        assert len(chunk_calls) == 2
        assert len(final_calls) == 1

        import json
        first_artifacts = json.loads(chunk_calls[0][0][0].artifacts)
        assert first_artifacts["report"]["artifact"]["narrative"] == "Hello "

        second_artifacts = json.loads(chunk_calls[1][0][0].artifacts)
        assert second_artifacts["report"]["artifact"]["narrative"] == "world"

        final_resp = final_calls[0][0][0]
        assert final_resp.is_final is True

    @pytest.mark.asyncio
    async def test_uses_streaming_api(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "test"}, True)

        completion = inv.flow("text-completion-request")
        completion.text_completion_stream.assert_called_once()

    @pytest.mark.asyncio
    async def test_custom_system_prompt(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        inv._mark_input("system", True)
        await h.on_message(
            inv, "system", {"text": "You are a pirate"}, True,
        )
        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "Tell me"}, True)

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

        inv._mark_input("data", True)
        await h.on_message(inv, "data", tabular, True)
        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "Analyse"}, True)

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion_stream.call_args[1]
        assert "Data:" in call_kwargs["prompt"]
        assert "year" in call_kwargs["prompt"]

    @pytest.mark.asyncio
    async def test_response_format_passed_through(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        inv._mark_input("response-format", True)
        await h.on_message(
            inv, "response-format", {"text": "json"}, True,
        )
        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "x"}, True)

        completion = inv.flow("text-completion-request")
        call_kwargs = completion.text_completion_stream.call_args[1]
        assert call_kwargs["response_format"] == "json"

    @pytest.mark.asyncio
    async def test_no_inputs_raises(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        with pytest.raises(HandlerError, match="at least one"):
            await h._generate(inv, {})

    @pytest.mark.asyncio
    async def test_buffers_until_inputs_complete(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(
            h, sender=AsyncMock(),
            chunks=[FakeStreamResponse(response="ok")],
        )

        inv._mark_input("goal", False)
        await h.on_message(inv, "goal", {"text": "part1"}, False)

        completion = inv.flow("text-completion-request")
        completion.text_completion_stream.assert_not_called()

        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "part2"}, True)

        completion.text_completion_stream.assert_called_once()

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

        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "go"}, True)

        import json
        non_final = [
            c for c in sender.call_args_list
            if not c[0][0].is_final
        ]
        assert len(non_final) == 1
        artifacts = json.loads(non_final[0][0][0].artifacts)
        assert artifacts["report"]["artifact"]["narrative"] == "text"

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h)

        inv._mark_input("goal", False)
        await h.on_message(inv, "goal", {"text": "partial"}, False)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed_after_streaming(self):
        h = LlmSynthesisHandler()
        inv = make_invocation(h, sender=AsyncMock())

        inv._mark_input("goal", True)
        await h.on_message(inv, "goal", {"text": "go"}, True)

        assert inv.all_outputs_closed is True
