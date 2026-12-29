"""
Unit tests for configurable text-completion timeout in the prompt service.
"""

import argparse
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from trustgraph.base.text_completion_client import TextCompletionResult
from trustgraph.prompt.template.service import Processor
from trustgraph.schema import PromptRequest, TextCompletionResponse
from trustgraph.template.prompt_manager import PromptManager


def _attach_manager(proc):
    manager = PromptManager()
    manager.load_config({
        "system": json.dumps("You are a helpful assistant."),
        "template.text-prompt": json.dumps({
            "prompt": "Greet {{ name }}",
            "response-type": "text",
        }),
        "template.json-prompt": json.dumps({
            "prompt": "Return JSON for {{ topic }}",
            "response-type": "json",
            "schema": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        }),
    })
    proc.managers = {"default": manager}
    return proc


def _make_message(prompt_id, terms, streaming):
    msg = MagicMock()
    msg.value.return_value = PromptRequest(
        id=prompt_id,
        terms={k: json.dumps(v) for k, v in terms.items()},
        streaming=streaming,
    )
    msg.properties.return_value = {"id": "timeout-req"}
    return msg


def _make_flow(chunks=None, text_result="Hello!"):
    response_producer = MagicMock()
    response_producer.send = AsyncMock()

    llm_client = MagicMock()

    async def fake_stream(
        system, prompt, handler, timeout=600,
        response_format=None, schema=None,
    ):
        for chunk in (chunks or []):
            await handler(chunk)
        return TextCompletionResult(
            text=None, in_token=10, out_token=5, model="test-model",
        )

    llm_client.text_completion_stream = AsyncMock(side_effect=fake_stream)
    llm_client.text_completion = AsyncMock(
        return_value=TextCompletionResult(
            text=text_result, in_token=10, out_token=5, model="test-model",
        )
    )

    endpoints = {
        "response": response_producer,
        "text-completion-request": llm_client,
    }
    flow = MagicMock(side_effect=lambda name: endpoints[name])
    flow.workspace = "default"
    return flow, response_producer, llm_client


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("args, expected_timeout", [
    ([], 600),
    (["--text-completion-timeout", "90"], 90),
])
async def test_prompt_service_text_completion_timeout_streaming_text(
    args, expected_timeout,
):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    proc = _attach_manager(
        Processor(taskgroup=MagicMock(), **vars(parser.parse_args(args)))
    )

    msg = _make_message("text-prompt", {"name": "Alice"}, streaming=True)
    chunks = [
        TextCompletionResponse(response="Hi Alice", end_of_stream=True),
    ]
    flow, _, llm_client = _make_flow(chunks=chunks)

    await proc.on_request(msg, MagicMock(), flow)

    llm_client.text_completion_stream.assert_awaited_once()
    assert (
        llm_client.text_completion_stream.await_args.kwargs["timeout"]
        == expected_timeout
    )


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("args, expected_timeout", [
    ([], 600),
    (["--text-completion-timeout", "120"], 120),
])
async def test_prompt_service_text_completion_timeout_streaming_structured(
    args, expected_timeout,
):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    proc = _attach_manager(
        Processor(taskgroup=MagicMock(), **vars(parser.parse_args(args)))
    )

    msg = _make_message("json-prompt", {"topic": "AI"}, streaming=True)
    chunks = [
        TextCompletionResponse(
            response='{"name": "TrustGraph"}', end_of_stream=True,
        ),
    ]
    flow, _, llm_client = _make_flow(chunks=chunks)

    await proc.on_request(msg, MagicMock(), flow)

    llm_client.text_completion_stream.assert_awaited_once()
    assert (
        llm_client.text_completion_stream.await_args.kwargs["timeout"]
        == expected_timeout
    )


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("args, expected_timeout", [
    ([], 600),
    (["--text-completion-timeout", "45"], 45),
])
async def test_prompt_service_text_completion_timeout_non_streaming(
    args, expected_timeout,
):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    proc = _attach_manager(
        Processor(taskgroup=MagicMock(), **vars(parser.parse_args(args)))
    )

    msg = _make_message("text-prompt", {"name": "Alice"}, streaming=False)
    flow, _, llm_client = _make_flow(text_result="Hi Alice")

    await proc.on_request(msg, MagicMock(), flow)

    llm_client.text_completion.assert_awaited_once()
    assert (
        llm_client.text_completion.await_args.kwargs["timeout"]
        == expected_timeout
    )


@pytest.mark.unit
@pytest.mark.parametrize("timeout", [0, -10])
def test_prompt_service_rejects_nonpositive_timeout(timeout):
    with pytest.raises(ValueError, match="text_completion_timeout must be positive"):
        Processor(taskgroup=MagicMock(), text_completion_timeout=timeout)
