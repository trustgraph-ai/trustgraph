"""
Tests for structured output in the Cohere processor: a JSON schema is turned
into a Cohere json_object response_format on both the blocking and the
streaming call, and free-text requests still send no response_format.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

from cohere import JsonObjectResponseFormat

from trustgraph.model.text_completion.cohere.llm import Processor


SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}},
    "required": ["name"],
}


def _make_processor():
    with patch('trustgraph.base.async_processor.AsyncProcessor.__init__',
               return_value=None), \
         patch('trustgraph.base.llm_service.LlmService.__init__',
               return_value=None):
        return Processor(
            model='c4ai-aya-23-8b',
            api_key='test-api-key',
            temperature=0.0,
            concurrency=1,
            taskgroup=AsyncMock(),
            id='test-processor',
        )


def _make_chat_response():
    output = MagicMock()
    output.text = "{}"
    output.meta.billed_units.input_tokens = 1
    output.meta.billed_units.output_tokens = 1
    return output


class TestCohereResponseSchema(IsolatedAsyncioTestCase):

    @patch('trustgraph.model.text_completion.cohere.llm.cohere.Client')
    async def test_applies_json_schema(self, mock_cohere_class):
        mock_client = MagicMock()
        mock_client.chat.return_value = _make_chat_response()
        mock_cohere_class.return_value = mock_client

        proc = _make_processor()

        await proc.generate_content(
            "sys", "user", response_format="json", schema=SCHEMA,
        )

        call_kwargs = mock_client.chat.call_args[1]
        assert call_kwargs["response_format"] == JsonObjectResponseFormat(
            schema_=SCHEMA,
        )

    @patch('trustgraph.model.text_completion.cohere.llm.cohere.Client')
    async def test_text_request_has_no_response_format(self, mock_cohere_class):
        mock_client = MagicMock()
        mock_client.chat.return_value = _make_chat_response()
        mock_cohere_class.return_value = mock_client

        proc = _make_processor()

        await proc.generate_content("sys", "user")

        assert "response_format" not in mock_client.chat.call_args[1]

    @patch('trustgraph.model.text_completion.cohere.llm.cohere.Client')
    async def test_json_without_schema_has_no_response_format(
        self, mock_cohere_class,
    ):
        mock_client = MagicMock()
        mock_client.chat.return_value = _make_chat_response()
        mock_cohere_class.return_value = mock_client

        proc = _make_processor()

        await proc.generate_content("sys", "user", response_format="json")

        assert "response_format" not in mock_client.chat.call_args[1]

    @patch('trustgraph.model.text_completion.cohere.llm.cohere.Client')
    async def test_streaming_applies_json_schema(self, mock_cohere_class):
        mock_client = MagicMock()
        mock_client.chat_stream.return_value = iter([])
        mock_cohere_class.return_value = mock_client

        proc = _make_processor()

        async for _ in proc.generate_content_stream(
            "sys", "user", response_format="json", schema=SCHEMA,
        ):
            pass

        call_kwargs = mock_client.chat_stream.call_args[1]
        assert call_kwargs["response_format"] == JsonObjectResponseFormat(
            schema_=SCHEMA,
        )

    @patch('trustgraph.model.text_completion.cohere.llm.cohere.Client')
    async def test_streaming_text_has_no_response_format(
        self, mock_cohere_class,
    ):
        mock_client = MagicMock()
        mock_client.chat_stream.return_value = iter([])
        mock_cohere_class.return_value = mock_client

        proc = _make_processor()

        async for _ in proc.generate_content_stream("sys", "user"):
            pass

        assert "response_format" not in mock_client.chat_stream.call_args[1]

    @patch('trustgraph.model.text_completion.cohere.llm.cohere.Client')
    async def test_streaming_json_without_schema_has_no_response_format(
        self, mock_cohere_class,
    ):
        mock_client = MagicMock()
        mock_client.chat_stream.return_value = iter([])
        mock_cohere_class.return_value = mock_client

        proc = _make_processor()

        async for _ in proc.generate_content_stream(
            "sys", "user", response_format="json",
        ):
            pass

        assert "response_format" not in mock_client.chat_stream.call_args[1]
