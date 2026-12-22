"""
Unit tests for trustgraph.model.text_completion.vllm
Following the same successful pattern as previous tests
"""

import json

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

# Import the service under test
from trustgraph.model.text_completion.vllm.llm import Processor
from trustgraph.base import LlmResult
from trustgraph.exceptions import TooManyRequests


class TestVLLMProcessorSimple(IsolatedAsyncioTestCase):
    """Test vLLM processor functionality"""

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_basic(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test basic processor initialization"""
        # Arrange
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'TheBloke/Mistral-7B-v0.1-AWQ'
        assert processor.base_url == 'http://vllm-service:8899/v1'
        assert processor.temperature == 0.0
        assert processor.max_output == 2048
        assert hasattr(processor, 'session')
        mock_session_class.assert_called_once()

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_success(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test successful content generation"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Generated response from vLLM'
            }],
            'usage': {
                'prompt_tokens': 20,
                'completion_tokens': 12
            }
        })
        
        # Mock the async context manager
        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("System prompt", "User prompt")

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Generated response from vLLM"
        assert result.in_token == 20
        assert result.out_token == 12
        assert result.model == 'TheBloke/Mistral-7B-v0.1-AWQ'
        
        # Verify the vLLM API call
        mock_session.post.assert_called_once_with(
            'http://vllm-service:8899/v1/completions',
            headers={'Content-Type': 'application/json'},
            json={
                'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
                'prompt': 'System prompt\n\nUser prompt',
                'max_tokens': 2048,
                'temperature': 0.0
            }
        )

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_http_error(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test HTTP error handling"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 500
        
        # Mock the async context manager
        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act & Assert
        with pytest.raises(RuntimeError, match="Bad status: 500"):
            await processor.generate_content("System prompt", "User prompt")

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_generic_exception(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test handling of generic exceptions"""
        # Arrange
        mock_session = MagicMock()
        mock_session.post.side_effect = Exception("Connection error")
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act & Assert
        with pytest.raises(Exception, match="Connection error"):
            await processor.generate_content("System prompt", "User prompt")

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_with_custom_parameters(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test processor initialization with custom parameters"""
        # Arrange
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'custom-model',
            'url': 'http://custom-vllm:8080/v1',
            'temperature': 0.7,
            'max_output': 1024,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'custom-model'
        assert processor.base_url == 'http://custom-vllm:8080/v1'
        assert processor.temperature == 0.7
        assert processor.max_output == 1024
        mock_session_class.assert_called_once()

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_with_defaults(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test processor initialization with default values"""
        # Arrange
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        # Only provide required fields, should use defaults
        config = {
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'Qwen/Qwen2.5-7B-Instruct-AWQ'  # default_model
        assert processor.base_url == 'http://vllm-service:8899/v1'  # default_base_url
        assert processor.temperature == 0.0  # default_temperature
        assert processor.max_output == 2048  # default_max_output
        assert processor.api == 'chat'  # default_api
        mock_session_class.assert_called_once()

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_empty_prompts(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test content generation with empty prompts"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Default response'
            }],
            'usage': {
                'prompt_tokens': 2,
                'completion_tokens': 3
            }
        })
        
        # Mock the async context manager
        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("", "")

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Default response"
        assert result.in_token == 2
        assert result.out_token == 3
        assert result.model == 'TheBloke/Mistral-7B-v0.1-AWQ'
        
        # Verify the combined prompt is sent correctly
        call_args = mock_session.post.call_args
        expected_prompt = "\n\n"  # Empty system + "\n\n" + empty user
        assert call_args[1]['json']['prompt'] == expected_prompt

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_request_structure(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test that vLLM request is structured correctly"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Response with proper structure'
            }],
            'usage': {
                'prompt_tokens': 25,
                'completion_tokens': 15
            }
        })
        
        # Mock the async context manager
        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.5,
            'max_output': 1024,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("You are a helpful assistant", "What is AI?")

        # Assert
        assert result.text == "Response with proper structure"
        assert result.in_token == 25
        assert result.out_token == 15
        
        # Verify the request structure
        call_args = mock_session.post.call_args
        
        # Check URL
        assert call_args[0][0] == 'http://vllm-service:8899/v1/completions'
        
        # Check headers
        assert call_args[1]['headers']['Content-Type'] == 'application/json'
        
        # Check request body
        request_data = call_args[1]['json']
        assert request_data['model'] == 'TheBloke/Mistral-7B-v0.1-AWQ'
        assert request_data['prompt'] == "You are a helpful assistant\n\nWhat is AI?"
        assert request_data['temperature'] == 0.5
        assert request_data['max_tokens'] == 1024

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_vllm_session_initialization(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test that aiohttp session is initialized correctly"""
        # Arrange
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'test-model',
            'url': 'http://test-vllm:8899/v1',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        # Verify ClientSession was created
        mock_session_class.assert_called_once()
        
        # Verify processor has the session
        assert processor.session == mock_session

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_response_parsing(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test response parsing from vLLM API"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Parsed response text'
            }],
            'usage': {
                'prompt_tokens': 35,
                'completion_tokens': 25
            }
        })
        
        # Mock the async context manager
        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("System", "User query")

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Parsed response text"
        assert result.in_token == 35
        assert result.out_token == 25
        assert result.model == 'TheBloke/Mistral-7B-v0.1-AWQ'

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_prompt_construction(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test prompt construction with system and user prompts"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Response with system instructions'
            }],
            'usage': {
                'prompt_tokens': 40,
                'completion_tokens': 30
            }
        })
        
        # Mock the async context manager
        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("You are a helpful assistant", "What is machine learning?")

        # Assert
        assert result.text == "Response with system instructions"
        assert result.in_token == 40
        assert result.out_token == 30
        
        # Verify the combined prompt
        call_args = mock_session.post.call_args
        expected_prompt = "You are a helpful assistant\n\nWhat is machine learning?"
        assert call_args[1]['json']['prompt'] == expected_prompt


    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_with_model_override(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test generate_content with model parameter override"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Response from overridden model'
            }],
            'usage': {
                'prompt_tokens': 12,
                'completion_tokens': 8
            }
        })

        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override model
        result = await processor.generate_content("System", "Prompt", model="custom-vllm-model")

        # Assert
        assert result.model == "custom-vllm-model"  # Should use overridden model
        assert result.text == "Response from overridden model"

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_with_temperature_override(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test generate_content with temperature parameter override"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Response with temperature override'
            }],
            'usage': {
                'prompt_tokens': 15,
                'completion_tokens': 10
            }
        })

        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,  # Default temperature
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override temperature
        result = await processor.generate_content("System", "Prompt", temperature=0.7)

        # Assert
        assert result.text == "Response with temperature override"

        # Verify the request was made with overridden temperature
        call_args = mock_session.post.call_args
        assert call_args[1]['json']['temperature'] == 0.7

    @patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_with_both_parameters_override(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test generate_content with both model and temperature overrides"""
        # Arrange
        mock_session = MagicMock()
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={
            'choices': [{
                'text': 'Response with both parameters override'
            }],
            'usage': {
                'prompt_tokens': 18,
                'completion_tokens': 12
            }
        })

        mock_session.post.return_value.__aenter__.return_value = mock_response
        mock_session.post.return_value.__aexit__.return_value = None
        mock_session_class.return_value = mock_session

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'TheBloke/Mistral-7B-v0.1-AWQ',
            'url': 'http://vllm-service:8899/v1',
            'api': 'completions',
            'temperature': 0.0,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override both parameters
        result = await processor.generate_content("System", "Prompt", model="override-model", temperature=0.8)

        # Assert
        assert result.model == "override-model"
        assert result.text == "Response with both parameters override"

        # Verify the request was made with overridden temperature
        call_args = mock_session.post.call_args
        assert call_args[1]['json']['temperature'] == 0.8



def _make_processor(mock_session_class, **overrides):
    config = {
        'model': 'Qwen/Qwen2.5-7B-Instruct',
        'url': 'http://vllm-service:8899/v1',
        'temperature': 0.0,
        'max_output': 2048,
        'concurrency': 1,
        'taskgroup': AsyncMock(),
        'id': 'test-processor',
    }
    config.update(overrides)
    return Processor(**config)


def _mock_json_response(mock_session_class, body):
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value=body)
    mock_session.post.return_value.__aenter__.return_value = mock_response
    mock_session.post.return_value.__aexit__.return_value = None
    mock_session_class.return_value = mock_session
    return mock_session


def _mock_stream_response(mock_session_class, events):
    """Mock an SSE stream: each event is a dict, or the string '[DONE]'."""
    lines = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {data}\n".encode("utf-8"))
        lines.append(b"\n")

    async def content():
        for line in lines:
            yield line

    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.content = content()
    mock_session.post.return_value.__aenter__.return_value = mock_response
    mock_session.post.return_value.__aexit__.return_value = None
    mock_session_class.return_value = mock_session
    return mock_session


@patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
@patch('trustgraph.base.async_processor.AsyncProcessor.__init__', return_value=None)
@patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
class TestVLLMChatAPI(IsolatedAsyncioTestCase):
    """The default chat API sends messages, so vLLM applies the model's
    chat template; instruction-tuned models otherwise continue the text
    instead of answering."""

    async def test_chat_is_the_default(self, _llm, _async, mock_session_class):
        processor = _make_processor(mock_session_class)
        assert processor.api == 'chat'

    async def test_default_model_is_sent_to_chat_endpoint(
            self, _llm, _async, mock_session_class):
        # The default model must be instruction-tuned: the default chat
        # API needs a chat template, which base models do not have.
        mock_session = _mock_json_response(mock_session_class, {
            'choices': [{'message': {'content': 'ok'}}],
            'usage': {'prompt_tokens': 5, 'completion_tokens': 1},
        })
        processor = Processor(
            concurrency=1, taskgroup=AsyncMock(), id='test-processor'
        )

        await processor.generate_content("sys", "prompt")

        url = mock_session.post.call_args[0][0]
        request = mock_session.post.call_args[1]['json']
        assert url == 'http://vllm-service:8899/v1/chat/completions'
        assert request['model'] == 'Qwen/Qwen2.5-7B-Instruct-AWQ'

    async def test_unknown_api_is_rejected(self, _llm, _async, mock_session_class):
        with pytest.raises(ValueError):
            _make_processor(mock_session_class, api='responses')

    async def test_request_sends_messages_to_chat_endpoint(
            self, _llm, _async, mock_session_class):
        mock_session = _mock_json_response(mock_session_class, {
            'choices': [{'message': {'role': 'assistant', 'content': 'Paris'}}],
            'usage': {'prompt_tokens': 30, 'completion_tokens': 2},
        })
        processor = _make_processor(mock_session_class)

        result = await processor.generate_content(
            "You are a helpful assistant", "What is the capital of France?"
        )

        assert result.text == "Paris"
        assert result.in_token == 30
        assert result.out_token == 2
        assert result.model == 'Qwen/Qwen2.5-7B-Instruct'
        mock_session.post.assert_called_once_with(
            'http://vllm-service:8899/v1/chat/completions',
            headers={'Content-Type': 'application/json'},
            json={
                'model': 'Qwen/Qwen2.5-7B-Instruct',
                'messages': [
                    {'role': 'system', 'content': 'You are a helpful assistant'},
                    {'role': 'user', 'content': 'What is the capital of France?'},
                ],
                'max_tokens': 2048,
                'temperature': 0.0,
            }
        )

    async def test_empty_system_prompt_sends_only_user_message(
            self, _llm, _async, mock_session_class):
        mock_session = _mock_json_response(mock_session_class, {
            'choices': [{'message': {'content': 'ok'}}],
            'usage': {'prompt_tokens': 5, 'completion_tokens': 1},
        })
        processor = _make_processor(mock_session_class)

        await processor.generate_content("", "Hello")

        messages = mock_session.post.call_args[1]['json']['messages']
        assert messages == [{'role': 'user', 'content': 'Hello'}]

    async def test_null_content_gives_empty_text(
            self, _llm, _async, mock_session_class):
        _mock_json_response(mock_session_class, {
            'choices': [{'message': {'role': 'assistant', 'content': None}}],
            'usage': {'prompt_tokens': 5, 'completion_tokens': 0},
        })
        processor = _make_processor(mock_session_class)

        result = await processor.generate_content("sys", "prompt")

        assert result.text == ""

    async def test_structured_output_is_kept(
            self, _llm, _async, mock_session_class):
        mock_session = _mock_json_response(mock_session_class, {
            'choices': [{'message': {'content': '{"a": 1}'}}],
            'usage': {'prompt_tokens': 5, 'completion_tokens': 5},
        })
        processor = _make_processor(mock_session_class)
        schema = {'type': 'object', 'properties': {'a': {'type': 'integer'}}}

        await processor.generate_content(
            "sys", "prompt", response_format="json", schema=schema
        )

        request = mock_session.post.call_args[1]['json']
        assert request['response_format'] == {
            'type': 'json_schema',
            'json_schema': {'name': 'response', 'schema': schema},
        }
        assert 'messages' in request
        assert 'prompt' not in request

    async def test_streaming_reads_delta_content(
            self, _llm, _async, mock_session_class):
        mock_session = _mock_stream_response(mock_session_class, [
            {'choices': [{'delta': {'role': 'assistant'}}]},
            {'choices': [{'delta': {'content': 'Ber'}}]},
            {'choices': [{'delta': {'content': 'lin'}}]},
            {'choices': [{'delta': {}, 'finish_reason': 'stop'}]},
            {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 2}},
            '[DONE]',
        ])
        processor = _make_processor(mock_session_class)

        chunks = [
            chunk async for chunk in
            processor.generate_content_stream("sys", "prompt")
        ]

        assert [c.text for c in chunks if not c.is_final] == ['Ber', 'lin']
        final = chunks[-1]
        assert final.is_final
        assert final.in_token == 12
        assert final.out_token == 2

        url = mock_session.post.call_args[0][0]
        request = mock_session.post.call_args[1]['json']
        assert url == 'http://vllm-service:8899/v1/chat/completions'
        assert request['stream'] is True
        assert request['messages'][-1] == {'role': 'user', 'content': 'prompt'}


@patch('trustgraph.model.text_completion.vllm.llm.aiohttp.ClientSession')
@patch('trustgraph.base.async_processor.AsyncProcessor.__init__', return_value=None)
@patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
class TestVLLMCompletionsAPI(IsolatedAsyncioTestCase):
    """api=completions keeps the plain-text request for base models."""

    async def test_streaming_reads_text(self, _llm, _async, mock_session_class):
        mock_session = _mock_stream_response(mock_session_class, [
            {'choices': [{'text': 'Hello'}]},
            {'choices': [{'text': ' world'}]},
            {'choices': [], 'usage': {'prompt_tokens': 4, 'completion_tokens': 2}},
            '[DONE]',
        ])
        processor = _make_processor(mock_session_class, api='completions')

        chunks = [
            chunk async for chunk in
            processor.generate_content_stream("sys", "prompt")
        ]

        assert [c.text for c in chunks if not c.is_final] == ['Hello', ' world']
        url = mock_session.post.call_args[0][0]
        request = mock_session.post.call_args[1]['json']
        assert url == 'http://vllm-service:8899/v1/completions'
        assert request['prompt'] == 'sys\n\nprompt'
        assert 'messages' not in request

if __name__ == '__main__':
    pytest.main([__file__])