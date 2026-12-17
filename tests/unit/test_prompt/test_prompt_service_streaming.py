"""
Unit tests for prompt service Processor.on_request streaming behavior across
text, json, and jsonl response types.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.base.text_completion_client import TextCompletionResult
from trustgraph.prompt.template.service import Processor
from trustgraph.schema import PromptRequest, TextCompletionResponse
from trustgraph.template.prompt_manager import PromptManager


def _make_processor():
    """Create a Processor instance with a configured workspace PromptManager."""
    with patch.object(Processor, "__init__", lambda self: None):
        proc = Processor()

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
                "properties": {
                    "name": {"type": "string"},
                    "score": {"type": "integer"},
                },
                "required": ["name", "score"],
                "additionalProperties": False,
            },
        }),
        "template.jsonl-prompt": json.dumps({
            "prompt": "Return JSONL for {{ topic }}",
            "response-type": "jsonl",
        }),
    })
    proc.managers = {"default": manager}
    return proc


def _make_message(prompt_id, terms, streaming=True, req_id="req-1"):
    msg = MagicMock()
    msg.value.return_value = PromptRequest(
        id=prompt_id,
        terms={k: json.dumps(v) for k, v in terms.items()},
        streaming=streaming,
    )
    msg.properties.return_value = {"id": req_id}
    return msg


def _make_flow(chunks, stream_result="auto"):
    """Create a mock flow with text-completion-request and response endpoints."""
    response_producer = MagicMock()
    response_producer.send = AsyncMock()

    llm_client = MagicMock()

    async def fake_stream(
        system, prompt, handler, timeout=600,
        response_format=None, schema=None,
    ):
        for chunk in chunks:
            await handler(chunk)
        if stream_result == "auto":
            final = chunks[-1]
            return TextCompletionResult(
                text=None,
                in_token=final.in_token,
                out_token=final.out_token,
                model=final.model,
            )
        return stream_result

    llm_client.text_completion_stream = AsyncMock(side_effect=fake_stream)

    endpoints = {
        "response": response_producer,
        "text-completion-request": llm_client,
    }

    flow = MagicMock(side_effect=lambda name: endpoints[name])
    flow.workspace = "default"
    return flow, response_producer, llm_client


@pytest.mark.unit
@pytest.mark.asyncio
async def test_streaming_json_template_accumulates_and_parses_object():
    proc = _make_processor()
    msg = _make_message("json-prompt", {"topic": "AI"}, streaming=True)
    chunks = [
        TextCompletionResponse(response='{"name": ', end_of_stream=False),
        TextCompletionResponse(response='"TrustGraph", "score": 99}', end_of_stream=False),
        TextCompletionResponse(
            response="",
            end_of_stream=True,
            in_token=120,
            out_token=35,
            model="test-model",
        ),
    ]
    flow, response_producer, llm_client = _make_flow(chunks)

    await proc.on_request(msg, MagicMock(), flow)

    llm_client.text_completion_stream.assert_awaited_once()
    call_kwargs = llm_client.text_completion_stream.call_args.kwargs
    assert call_kwargs["response_format"] == "json"
    assert call_kwargs["schema"] is not None

    response_producer.send.assert_awaited_once()
    sent_resp = response_producer.send.call_args.args[0]
    sent_props = response_producer.send.call_args.kwargs["properties"]
    assert sent_props == {"id": "req-1"}
    assert sent_resp.error is None
    assert sent_resp.text is None
    assert json.loads(sent_resp.object) == {"name": "TrustGraph", "score": 99}
    assert sent_resp.end_of_stream is True
    assert sent_resp.in_token == 120
    assert sent_resp.out_token == 35
    assert sent_resp.model == "test-model"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_streaming_jsonl_template_accumulates_and_parses_objects():
    proc = _make_processor()
    msg = _make_message("jsonl-prompt", {"topic": "AI"}, streaming=True)
    chunks = [
        TextCompletionResponse(
            response='{"entity": "Alice"}\n{"ent',
            end_of_stream=False,
        ),
        TextCompletionResponse(
            response='ity": "Bob"}\n',
            end_of_stream=True,
            in_token=80,
            out_token=20,
            model="test-model",
        ),
    ]
    flow, response_producer, llm_client = _make_flow(chunks)

    await proc.on_request(msg, MagicMock(), flow)

    llm_client.text_completion_stream.assert_awaited_once()
    response_producer.send.assert_awaited_once()
    sent_resp = response_producer.send.call_args.args[0]
    assert sent_resp.error is None
    assert sent_resp.text is None
    assert json.loads(sent_resp.object) == [
        {"entity": "Alice"},
        {"entity": "Bob"},
    ]
    assert sent_resp.end_of_stream is True
    assert sent_resp.in_token == 80
    assert sent_resp.out_token == 20
    assert sent_resp.model == "test-model"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_streaming_text_template_forwards_chunks():
    proc = _make_processor()
    msg = _make_message("text-prompt", {"name": "Alice"}, streaming=True)
    chunks = [
        TextCompletionResponse(
            response="Hello ",
            end_of_stream=False,
            in_token=0,
            out_token=0,
            model="test-model",
        ),
        TextCompletionResponse(
            response="Alice!",
            end_of_stream=False,
            in_token=0,
            out_token=0,
            model="test-model",
        ),
        TextCompletionResponse(
            response="",
            end_of_stream=True,
            in_token=50,
            out_token=10,
            model="test-model",
        ),
    ]
    flow, response_producer, llm_client = _make_flow(chunks)

    await proc.on_request(msg, MagicMock(), flow)

    llm_client.text_completion_stream.assert_awaited_once()
    assert response_producer.send.await_count == 3

    sent = [c.args[0] for c in response_producer.send.call_args_list]
    assert [r.text for r in sent] == ["Hello ", "Alice!", ""]
    assert [r.end_of_stream for r in sent] == [False, False, True]
    assert all(r.object is None and r.error is None for r in sent)
    assert sent[-1].in_token == 50
    assert sent[-1].out_token == 10
    assert sent[-1].model == "test-model"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_streaming_json_invalid_output_sends_error():
    proc = _make_processor()
    msg = _make_message("json-prompt", {"topic": "AI"}, streaming=True)
    chunks = [
        TextCompletionResponse(response="not valid json", end_of_stream=True),
    ]
    flow, response_producer, _ = _make_flow(chunks)

    await proc.on_request(msg, MagicMock(), flow)

    response_producer.send.assert_awaited_once()
    sent_resp = response_producer.send.call_args.args[0]
    assert sent_resp.error is not None
    assert sent_resp.error.type == "llm-error"
    assert sent_resp.object is None
    assert sent_resp.end_of_stream is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_streaming_json_captures_usage_from_chunks_when_stream_returns_none():
    proc = _make_processor()
    msg = _make_message("json-prompt", {"topic": "AI"}, streaming=True)
    chunks = [
        TextCompletionResponse(response='{"name": "TG", "score": 1}', end_of_stream=False),
        TextCompletionResponse(
            response="",
            end_of_stream=True,
            in_token=42,
            out_token=11,
            model="chunk-model",
        ),
    ]
    flow, response_producer, _ = _make_flow(chunks, stream_result=None)

    await proc.on_request(msg, MagicMock(), flow)

    response_producer.send.assert_awaited_once()
    sent_resp = response_producer.send.call_args.args[0]
    assert sent_resp.error is None
    assert json.loads(sent_resp.object) == {"name": "TG", "score": 1}
    assert sent_resp.in_token == 42
    assert sent_resp.out_token == 11
    assert sent_resp.model == "chunk-model"
