"""
Tests for TGI streaming: structured output (response_format / schema) is
sent on streaming requests, matching generate_content.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

from trustgraph.model.text_completion.tgi.llm import Processor


async def _sse_lines(*lines):
    for line in lines:
        yield line


def _make_processor(mock_session_class):
    """Create a Processor whose session.post returns an SSE stream."""
    mock_session = MagicMock()
    mock_session_class.return_value = mock_session

    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.content = _sse_lines(
        b'data: {"choices": [{"delta": {"content": "{}"}}]}\n',
        b'data: [DONE]\n',
    )
    mock_session.post.return_value.__aenter__.return_value = mock_response
    mock_session.post.return_value.__aexit__.return_value = None

    with patch('trustgraph.base.async_processor.AsyncProcessor.__init__',
               return_value=None), \
         patch('trustgraph.base.llm_service.LlmService.__init__',
               return_value=None):
        proc = Processor(
            model="tgi",
            url="http://tgi-service:8899/v1",
            temperature=0.0,
            max_output=2048,
            concurrency=1,
            taskgroup=AsyncMock(),
            id="test-processor",
        )
    return proc, mock_session


class TestTGIStreaming(IsolatedAsyncioTestCase):

    @patch('trustgraph.model.text_completion.tgi.llm.aiohttp.ClientSession')
    async def test_streaming_applies_json_schema(self, mock_session_class):
        proc, mock_session = _make_processor(mock_session_class)
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}

        async for _ in proc.generate_content_stream(
            "sys", "user", response_format="json", schema=schema,
        ):
            pass

        request = mock_session.post.call_args.kwargs["json"]
        assert request["stream"] is True
        assert request["response_format"] == {
            "type": "json_schema",
            "json_schema": {
                "name": "response",
                "schema": schema,
            },
        }

    @patch('trustgraph.model.text_completion.tgi.llm.aiohttp.ClientSession')
    async def test_streaming_text_has_no_response_format(
            self, mock_session_class,
    ):
        proc, mock_session = _make_processor(mock_session_class)

        async for _ in proc.generate_content_stream("sys", "user"):
            pass

        request = mock_session.post.call_args.kwargs["json"]
        assert "response_format" not in request
