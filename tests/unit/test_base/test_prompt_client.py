"""
Unit tests for non-streaming PromptClient.prompt response handling.
"""

import pytest
from unittest.mock import patch
from trustgraph.base.prompt_client import PromptClient, PromptResult
from trustgraph.schema import PromptResponse


class TestPromptClientNonStreaming:
    """Test non-streaming PromptClient.prompt response parsing."""

    @pytest.fixture
    def prompt_client(self):
        with patch.object(PromptClient, "__init__", lambda self: None):
            return PromptClient()

    @pytest.mark.asyncio
    async def test_empty_text_with_none_object_returns_empty_text_result(self, prompt_client):
        async def mock_request(request, timeout=None):
            return PromptResponse(
                text="",
                object=None,
                error=None,
                in_token=10,
                out_token=0,
                model="test-model",
            )

        prompt_client.request = mock_request

        result = await prompt_client.prompt(id="test-prompt", variables={"q": "hi"})

        assert result == PromptResult(
            response_type="text",
            text="",
            in_token=10,
            out_token=0,
            model="test-model",
        )

    @pytest.mark.asyncio
    async def test_empty_text_with_empty_object_returns_empty_text_result(self, prompt_client):
        async def mock_request(request, timeout=None):
            return PromptResponse(
                text="",
                object="",
                error=None,
                in_token=12,
                out_token=0,
                model="test-model",
            )

        prompt_client.request = mock_request

        result = await prompt_client.prompt(id="test-prompt", variables={"q": "hi"})

        assert result == PromptResult(
            response_type="text",
            text="",
            in_token=12,
            out_token=0,
            model="test-model",
        )

    @pytest.mark.asyncio
    async def test_none_text_and_none_object_returns_empty_text_result(self, prompt_client):
        async def mock_request(request, timeout=None):
            return PromptResponse(text=None, object=None, error=None)

        prompt_client.request = mock_request

        result = await prompt_client.prompt(id="test-prompt", variables={"q": "hi"})

        assert result == PromptResult(response_type="text", text="")

    @pytest.mark.asyncio
    async def test_non_empty_text_response(self, prompt_client):
        async def mock_request(request, timeout=None):
            return PromptResponse(
                text="Hello world",
                object=None,
                error=None,
                in_token=5,
                out_token=2,
                model="test-model",
            )

        prompt_client.request = mock_request

        result = await prompt_client.prompt(id="test-prompt", variables={"q": "hi"})

        assert result == PromptResult(
            response_type="text",
            text="Hello world",
            in_token=5,
            out_token=2,
            model="test-model",
        )

    @pytest.mark.asyncio
    async def test_json_object_response(self, prompt_client):
        async def mock_request(request, timeout=None):
            return PromptResponse(
                text="",
                object='{"answer": 42}',
                error=None,
                in_token=8,
                out_token=4,
                model="test-model",
            )

        prompt_client.request = mock_request

        result = await prompt_client.prompt(id="test-prompt", variables={"q": "hi"})

        assert result == PromptResult(
            response_type="json",
            object={"answer": 42},
            in_token=8,
            out_token=4,
            model="test-model",
        )

    @pytest.mark.asyncio
    async def test_jsonl_list_object_response(self, prompt_client):
        async def mock_request(request, timeout=None):
            return PromptResponse(
                text="",
                object='[{"a": 1}, {"b": 2}]',
                error=None,
                in_token=9,
                out_token=6,
                model="test-model",
            )

        prompt_client.request = mock_request

        result = await prompt_client.prompt(id="test-prompt", variables={"q": "hi"})

        assert result == PromptResult(
            response_type="jsonl",
            objects=[{"a": 1}, {"b": 2}],
            in_token=9,
            out_token=6,
            model="test-model",
        )
