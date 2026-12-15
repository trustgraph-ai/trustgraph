"""
Tests for Claude streaming: structured output (response_format / schema) is
sent via tool-use on streaming requests and input_json_delta chunks are
yielded, matching generate_content.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

from trustgraph.model.text_completion.claude.llm import Processor


def _make_processor(mock_anthropic_class, model="claude-3-5-sonnet-20240620"):
    """Create a Claude Processor with mocked base classes."""
    mock_client = MagicMock()
    mock_anthropic_class.return_value = mock_client

    with patch('trustgraph.base.async_processor.AsyncProcessor.__init__',
               return_value=None), \
         patch('trustgraph.base.llm_service.LlmService.__init__',
               return_value=None):
        proc = Processor(
            model=model,
            api_key="test-api-key",
            temperature=0.0,
            max_output=8192,
            concurrency=1,
            taskgroup=AsyncMock(),
            id="test-processor",
        )
    return proc, mock_client


def _make_stream_cm(events):
    """Create a context manager yielding Anthropic streaming events."""
    cm = MagicMock()
    cm.__enter__.return_value = iter(events)
    cm.__exit__.return_value = False
    return cm


def _message_start(input_tokens):
    event = MagicMock()
    event.type = "message_start"
    event.message.usage.input_tokens = input_tokens
    return event


def _text_delta(text):
    event = MagicMock()
    event.type = "content_block_delta"
    event.delta.type = "text_delta"
    event.delta.text = text
    return event


def _input_json_delta(partial_json):
    event = MagicMock()
    event.type = "content_block_delta"
    event.delta.type = "input_json_delta"
    event.delta.partial_json = partial_json
    return event


def _message_delta(output_tokens):
    event = MagicMock()
    event.type = "message_delta"
    event.usage.output_tokens = output_tokens
    return event


class TestClaudeStreaming(IsolatedAsyncioTestCase):

    @patch('trustgraph.model.text_completion.claude.llm.anthropic.Anthropic')
    async def test_streaming_applies_json_schema_and_yields_input_json_deltas(
        self, mock_anthropic_class,
    ):
        proc, mock_client = _make_processor(mock_anthropic_class)
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}

        events = [
            _message_start(input_tokens=12),
            _input_json_delta(""),
            _input_json_delta('{"a": '),
            _input_json_delta('"hello"}'),
            _message_delta(output_tokens=7),
        ]
        mock_client.messages.create.return_value = _make_stream_cm(events)

        chunks = [
            c async for c in proc.generate_content_stream(
                "sys", "user", response_format="json", schema=schema,
            )
        ]

        call_kwargs = mock_client.messages.create.call_args.kwargs
        assert call_kwargs["stream"] is True
        assert call_kwargs["tools"] == [{
            "name": "structured_response",
            "description": "Return the structured response",
            "input_schema": schema,
        }]
        assert call_kwargs["tool_choice"] == {
            "type": "tool",
            "name": "structured_response",
        }

        content_chunks = [c for c in chunks if not c.is_final]
        assert "".join(c.text for c in content_chunks) == '{"a": "hello"}'
        assert all(c.text != "" for c in content_chunks)
        assert chunks[-1].is_final is True
        assert chunks[-1].in_token == 12
        assert chunks[-1].out_token == 7

    @patch('trustgraph.model.text_completion.claude.llm.anthropic.Anthropic')
    async def test_streaming_text_has_no_tools_and_yields_text_deltas(
        self, mock_anthropic_class,
    ):
        proc, mock_client = _make_processor(mock_anthropic_class)

        events = [
            _message_start(input_tokens=10),
            _text_delta("Hello"),
            _text_delta(" world"),
            _message_delta(output_tokens=4),
        ]
        mock_client.messages.create.return_value = _make_stream_cm(events)

        chunks = [
            c async for c in proc.generate_content_stream("sys", "user")
        ]

        call_kwargs = mock_client.messages.create.call_args.kwargs
        assert call_kwargs["stream"] is True
        assert "tools" not in call_kwargs
        assert "tool_choice" not in call_kwargs

        assert [c.text for c in chunks if not c.is_final] == ["Hello", " world"]
        assert chunks[-1].is_final is True
        assert chunks[-1].in_token == 10
        assert chunks[-1].out_token == 4

    @patch('trustgraph.model.text_completion.claude.llm.anthropic.Anthropic')
    async def test_streaming_json_without_schema_does_not_enable_tool_use(
        self, mock_anthropic_class,
    ):
        proc, mock_client = _make_processor(mock_anthropic_class)

        events = [
            _message_start(input_tokens=8),
            _text_delta("plain"),
            _message_delta(output_tokens=2),
        ]
        mock_client.messages.create.return_value = _make_stream_cm(events)

        chunks = [
            c async for c in proc.generate_content_stream(
                "sys", "user", response_format="json", schema=None,
            )
        ]

        call_kwargs = mock_client.messages.create.call_args.kwargs
        assert "tools" not in call_kwargs
        assert "tool_choice" not in call_kwargs
        assert [c.text for c in chunks if not c.is_final] == ["plain"]
