"""
Unit tests for trustgraph.model.text_completion.openai
Following the same successful pattern as VertexAI and Ollama tests
"""

import argparse

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

# Import the service under test
from trustgraph.model.text_completion.openai.llm import Processor, default_model
from trustgraph.model.text_completion.openai.variants import get_variant
from trustgraph.base import LlmResult
from trustgraph.exceptions import TooManyRequests


class TestOpenAIProcessorSimple(IsolatedAsyncioTestCase):
    """Test OpenAI processor functionality"""

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_basic(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test basic processor initialization"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'gpt-3.5-turbo'
        assert processor.temperature == 0.0
        assert processor.max_output == 4096
        assert hasattr(processor, 'openai')
        mock_openai_class.assert_called_once_with(base_url='https://api.openai.com/v1', api_key='test-api-key')

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_success(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test successful content generation"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Generated response from OpenAI"
        mock_response.usage.prompt_tokens = 20
        mock_response.usage.completion_tokens = 12
        
        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("System prompt", "User prompt")

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Generated response from OpenAI"
        assert result.in_token == 20
        assert result.out_token == 12
        assert result.model == 'gpt-3.5-turbo'
        
        # Verify the OpenAI API call
        mock_openai_client.chat.completions.create.assert_called_once_with(
            model='gpt-3.5-turbo',
            messages=[{
                "role": "user",
                "content": [{
                    "type": "text",
                    "text": "System prompt\n\nUser prompt"
                }]
            }],
            temperature=0.0,
            max_completion_tokens=4096
        )

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_rate_limit_error(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test rate limit error handling"""
        # Arrange
        from openai import RateLimitError
        
        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create.side_effect = RateLimitError("Rate limit exceeded", response=MagicMock(), body=None)
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act & Assert
        with pytest.raises(TooManyRequests):
            await processor.generate_content("System prompt", "User prompt")

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_generic_exception(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test handling of generic exceptions"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create.side_effect = Exception("API connection error")
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act & Assert
        with pytest.raises(Exception, match="API connection error"):
            await processor.generate_content("System prompt", "User prompt")

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_without_api_key(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test processor initialization without API key uses placeholder"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_openai_class.return_value = mock_openai_client
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': None,
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)
        mock_openai_class.assert_called_once_with(
            base_url='https://api.openai.com/v1', api_key='not-set'
        )

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_with_custom_parameters(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test processor initialization with custom parameters"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-4',
            'api_key': 'custom-api-key',
            'url': 'https://custom-openai-url.com/v1',
            'temperature': 0.7,
            'max_output': 2048,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'gpt-4'
        assert processor.temperature == 0.7
        assert processor.max_output == 2048
        mock_openai_class.assert_called_once_with(base_url='https://custom-openai-url.com/v1', api_key='custom-api-key')

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_with_defaults(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test processor initialization with default values"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        # Only provide required fields, should use defaults
        config = {
            'api_key': 'test-api-key',
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'gpt-5.6-terra'  # default_model
        assert processor.temperature == 0.0  # default_temperature
        assert processor.max_output == 4096  # default_max_output
        mock_openai_class.assert_called_once_with(base_url='https://api.openai.com/v1', api_key='test-api-key')

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_empty_prompts(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test content generation with empty prompts"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Default response"
        mock_response.usage.prompt_tokens = 2
        mock_response.usage.completion_tokens = 3
        
        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,
            'max_output': 4096,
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
        assert result.model == 'gpt-3.5-turbo'
        
        # Verify the combined prompt is sent correctly
        call_args = mock_openai_client.chat.completions.create.call_args
        expected_prompt = "\n\n"  # Empty system + "\n\n" + empty user
        assert call_args[1]['messages'][0]['content'][0]['text'] == expected_prompt

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_openai_client_initialization_without_base_url(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test OpenAI client initialization without base_url"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': None,  # No base URL
            'temperature': 0.0,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert - should be called without base_url when it's None
        mock_openai_class.assert_called_once_with(api_key='test-api-key')

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_message_structure(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test that OpenAI messages are structured correctly"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Response with proper structure"
        mock_response.usage.prompt_tokens = 25
        mock_response.usage.completion_tokens = 15
        
        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client
        
        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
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
        
        # Verify the message structure matches OpenAI Chat API format
        call_args = mock_openai_client.chat.completions.create.call_args
        messages = call_args[1]['messages']
        
        assert len(messages) == 1
        assert messages[0]['role'] == 'user'
        assert messages[0]['content'][0]['type'] == 'text'
        assert messages[0]['content'][0]['text'] == "You are a helpful assistant\n\nWhat is AI?"
        
        # Verify other parameters
        assert call_args[1]['model'] == 'gpt-3.5-turbo'
        assert call_args[1]['temperature'] == 0.5
        assert call_args[1]['max_completion_tokens'] == 1024


    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_temperature_override(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test temperature parameter override functionality"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Response with custom temperature"
        mock_response.usage.prompt_tokens = 15
        mock_response.usage.completion_tokens = 10

        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,  # Default temperature
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override temperature at runtime
        result = await processor.generate_content(
            "System prompt",
            "User prompt",
            model=None,      # Use default model
            temperature=0.9  # Override temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with custom temperature"

        # Verify the OpenAI API was called with overridden temperature
        mock_openai_client.chat.completions.create.assert_called_once()
        call_kwargs = mock_openai_client.chat.completions.create.call_args.kwargs

        assert call_kwargs['temperature'] == 0.9      # Should use runtime override
        assert call_kwargs['model'] == 'gpt-3.5-turbo'  # Should use processor default

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_model_override(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test model parameter override functionality"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Response with custom model"
        mock_response.usage.prompt_tokens = 15
        mock_response.usage.completion_tokens = 10

        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',  # Default model
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.2,
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override model at runtime
        result = await processor.generate_content(
            "System prompt",
            "User prompt",
            model="gpt-4",      # Override model
            temperature=None    # Use default temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with custom model"

        # Verify the OpenAI API was called with overridden model
        mock_openai_client.chat.completions.create.assert_called_once()
        call_kwargs = mock_openai_client.chat.completions.create.call_args.kwargs

        assert call_kwargs['model'] == 'gpt-4'        # Should use runtime override
        assert call_kwargs['temperature'] == 0.2      # Should use processor default

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_both_parameters_override(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test overriding both model and temperature parameters simultaneously"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Response with both overrides"
        mock_response.usage.prompt_tokens = 15
        mock_response.usage.completion_tokens = 10

        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-3.5-turbo',  # Default model
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.0,        # Default temperature
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override both parameters at runtime
        result = await processor.generate_content(
            "System prompt",
            "User prompt",
            model="gpt-4",      # Override model
            temperature=0.7     # Override temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with both overrides"

        # Verify the OpenAI API was called with both overrides
        mock_openai_client.chat.completions.create.assert_called_once()
        call_kwargs = mock_openai_client.chat.completions.create.call_args.kwargs

        assert call_kwargs['model'] == 'gpt-4'        # Should use runtime override
        assert call_kwargs['temperature'] == 0.7      # Should use runtime override

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_no_override_uses_defaults(self, mock_llm_init, mock_async_init, mock_openai_class):
        """Test that when no parameters are overridden, processor defaults are used"""
        # Arrange
        mock_openai_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "Response with defaults"
        mock_response.usage.prompt_tokens = 15
        mock_response.usage.completion_tokens = 10

        mock_openai_client.chat.completions.create.return_value = mock_response
        mock_openai_class.return_value = mock_openai_client

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'gpt-4',      # Default model
            'api_key': 'test-api-key',
            'url': 'https://api.openai.com/v1',
            'temperature': 0.5,    # Default temperature
            'max_output': 4096,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Don't override any parameters (pass None)
        result = await processor.generate_content(
            "System prompt",
            "User prompt",
            model=None,       # Use default model
            temperature=None  # Use default temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with defaults"

        # Verify the OpenAI API was called with processor defaults
        mock_openai_client.chat.completions.create.assert_called_once()
        call_kwargs = mock_openai_client.chat.completions.create.call_args.kwargs

        assert call_kwargs['model'] == 'gpt-4'        # Should use processor default
        assert call_kwargs['temperature'] == 0.5      # Should use processor default


def test_command_line_default_model_matches_processor_default():
    parser = argparse.ArgumentParser()
    with patch('trustgraph.base.llm_service.LlmService.add_args'):
        Processor.add_args(parser)
    assert parser.parse_args([]).model == default_model


@pytest.mark.parametrize("model,effort", [
    ("gpt-5.6-terra", "none"),
    ("gpt-5.1", "none"),
    # Do not all accept the "none" effort
    ("gpt-5.4-pro", None),
    ("gpt-5.1-codex", None),
    ("gpt-5.1-chat-latest", None),
    ("gpt-5", None),
    ("gpt-5-mini", None),
    ("o3", None),
    # Do not reason
    ("gpt-4o", None),
    # Served by another provider through the same variant
    ("claude-sonnet-4-5", None),
])
def test_thinking_off_sends_none_effort_only_where_accepted(model, effort):
    processor = Processor.__new__(Processor)
    processor.variant = get_variant("openai")
    processor.max_output = 100
    processor.thinking = "off"

    kwargs = processor._build_kwargs(model, 0.0)

    assert kwargs.get("reasoning_effort") == effort
    assert kwargs["temperature"] == 0.0


def test_thinking_level_is_kept_when_thinking_is_on():
    processor = Processor.__new__(Processor)
    processor.variant = get_variant("openai")
    processor.max_output = 100
    processor.thinking = "low"

    kwargs = processor._build_kwargs("gpt-5.6-terra", 0.0)

    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["temperature"] == 1.0


def test_other_variants_do_not_send_none_effort():
    for name in ("deepseek", "qwen", "mistral", "glm", "llama", "vllm"):
        assert get_variant(name).thinking_off_kwargs("gpt-5.6-terra") == {}


if __name__ == '__main__':
    pytest.main([__file__])