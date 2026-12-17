"""
Unit tests for trustgraph.model.text_completion.bedrock
Following the same successful pattern as other processor tests
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase
import json

# Import the service under test
from trustgraph.model.text_completion.bedrock.llm import Processor, Mistral, Anthropic
from trustgraph.base import LlmResult


class TestBedrockProcessorSimple(IsolatedAsyncioTestCase):
    """Test Bedrock processor functionality"""

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_processor_initialization_basic(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test basic processor initialization"""
        # Arrange
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'mistral.mistral-large-2407-v1:0',
            'temperature': 0.1,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_model == 'mistral.mistral-large-2407-v1:0'
        assert processor.temperature == 0.1
        assert hasattr(processor, 'bedrock')
        mock_session_class.assert_called_once()

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_success_mistral(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test successful content generation with Mistral model"""
        # Arrange
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '15',
                    'x-amzn-bedrock-output-token-count': '8'
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'outputs': [{'text': 'Generated response from Bedrock'}]
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'mistral.mistral-large-2407-v1:0',
            'temperature': 0.0,
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act
        result = await processor.generate_content("System prompt", "User prompt")

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Generated response from Bedrock"
        assert result.in_token == 15
        assert result.out_token == 8
        assert result.model == 'mistral.mistral-large-2407-v1:0'
        mock_bedrock.invoke_model.assert_called_once()

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_temperature_override(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test temperature parameter override functionality"""
        # Arrange
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '20',
                    'x-amzn-bedrock-output-token-count': '12'
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'outputs': [{'text': 'Response with custom temperature'}]
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'mistral.mistral-large-2407-v1:0',
            'temperature': 0.0,  # Default temperature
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
            temperature=0.8  # Override temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with custom temperature"

        # Verify the model variant was created with overridden temperature
        # The cache key should include the temperature
        cache_key = f"mistral.mistral-large-2407-v1:0:0.8"
        assert cache_key in processor.model_variants
        variant = processor.model_variants[cache_key]
        assert variant.temperature == 0.8

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_model_override(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test model parameter override functionality"""
        # Arrange
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '18',
                    'x-amzn-bedrock-output-token-count': '14'
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'content': [{'text': 'Response with custom model'}]
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'mistral.mistral-large-2407-v1:0',  # Default model
            'temperature': 0.1,   # Default temperature
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override model at runtime
        result = await processor.generate_content(
            "System prompt",
            "User prompt",
            model="anthropic.claude-3-sonnet-20240229-v1:0",  # Override model
            temperature=None    # Use default temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with custom model"

        # Verify Bedrock API was called with overridden model
        mock_bedrock.invoke_model.assert_called_once()
        call_args = mock_bedrock.invoke_model.call_args
        assert call_args[1]['modelId'] == "anthropic.claude-3-sonnet-20240229-v1:0"

        # Verify the correct model variant (Anthropic) was used
        cache_key = f"anthropic.claude-3-sonnet-20240229-v1:0:0.1"
        assert cache_key in processor.model_variants
        variant = processor.model_variants[cache_key]
        assert isinstance(variant, Anthropic)

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_generate_content_both_parameters_override(self, mock_llm_init, mock_async_init, mock_session_class):
        """Test overriding both model and temperature parameters simultaneously"""
        # Arrange
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '22',
                    'x-amzn-bedrock-output-token-count': '16'
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'generation': 'Response with both overrides'
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        config = {
            'model': 'mistral.mistral-large-2407-v1:0',  # Default model
            'temperature': 0.0,   # Default temperature
            'concurrency': 1,
            'taskgroup': AsyncMock(),
            'id': 'test-processor'
        }

        processor = Processor(**config)

        # Act - Override both parameters at runtime
        result = await processor.generate_content(
            "System prompt",
            "User prompt",
            model="meta.llama3-70b-instruct-v1:0",  # Override model (Meta/Llama)
            temperature=0.9     # Override temperature
        )

        # Assert
        assert isinstance(result, LlmResult)
        assert result.text == "Response with both overrides"

        # Verify Bedrock API was called with both overrides
        mock_bedrock.invoke_model.assert_called_once()
        call_args = mock_bedrock.invoke_model.call_args
        assert call_args[1]['modelId'] == "meta.llama3-70b-instruct-v1:0"

        # Verify the correct model variant (Meta) was used with correct temperature
        cache_key = f"meta.llama3-70b-instruct-v1:0:0.9"
        assert cache_key in processor.model_variants
        variant = processor.model_variants[cache_key]
        assert variant.temperature == 0.9

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_anthropic_generate_content_with_json_schema(
        self, mock_llm_init, mock_async_init, mock_session_class,
    ):
        """Test Bedrock Anthropic generate_content applies response_format and schema via tool-use"""
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '25',
                    'x-amzn-bedrock-output-token-count': '10',
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'content': [{
                'type': 'tool_use',
                'id': 'toolu_123',
                'name': 'structured_response',
                'input': {'a': 'hello'},
            }]
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        processor = Processor(
            model='anthropic.claude-3-5-sonnet-20240620-v1:0',
            temperature=0.0,
            concurrency=1,
            taskgroup=AsyncMock(),
            id='test-processor',
        )

        schema = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
        result = await processor.generate_content(
            'System prompt',
            'User prompt',
            response_format='json',
            schema=schema,
        )

        call_kwargs = mock_bedrock.invoke_model.call_args.kwargs
        body = json.loads(call_kwargs['body'])
        assert body['tools'] == [{
            'name': 'structured_response',
            'description': 'Return the structured response',
            'input_schema': schema,
        }]
        assert body['tool_choice'] == {
            'type': 'tool',
            'name': 'structured_response',
        }
        assert isinstance(result, LlmResult)
        assert json.loads(result.text) == {'a': 'hello'}
        assert result.in_token == 25
        assert result.out_token == 10

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_anthropic_generate_content_json_without_schema_omits_tools(
        self, mock_llm_init, mock_async_init, mock_session_class,
    ):
        """Test Bedrock Anthropic omits tool-use when response_format is json but schema is None"""
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '10',
                    'x-amzn-bedrock-output-token-count': '5',
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'content': [{'type': 'text', 'text': 'plain response'}]
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        processor = Processor(
            model='anthropic.claude-3-5-sonnet-20240620-v1:0',
            temperature=0.0,
            concurrency=1,
            taskgroup=AsyncMock(),
            id='test-processor',
        )

        result = await processor.generate_content(
            'System prompt',
            'User prompt',
            response_format='json',
            schema=None,
        )

        body = json.loads(mock_bedrock.invoke_model.call_args.kwargs['body'])
        assert 'tools' not in body
        assert 'tool_choice' not in body
        assert result.text == 'plain response'

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_anthropic_generate_content_stream_with_json_schema(
        self, mock_llm_init, mock_async_init, mock_session_class,
    ):
        """Test Bedrock Anthropic streaming applies schema and yields input_json_delta chunks"""
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        events = [
            {
                'chunk': {
                    'bytes': json.dumps({
                        'type': 'content_block_delta',
                        'delta': {'type': 'input_json_delta', 'partial_json': ''},
                    }).encode()
                }
            },
            {
                'chunk': {
                    'bytes': json.dumps({
                        'type': 'content_block_delta',
                        'delta': {'type': 'input_json_delta', 'partial_json': '{"a": '},
                    }).encode()
                }
            },
            {
                'chunk': {
                    'bytes': json.dumps({
                        'type': 'content_block_delta',
                        'delta': {'type': 'input_json_delta', 'partial_json': '"hello"}'},
                    }).encode()
                }
            },
            {
                'metadata': {
                    'usage': {'inputTokens': 12, 'outputTokens': 7}
                }
            },
        ]
        mock_bedrock.invoke_model_with_response_stream.return_value = {'body': events}

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        processor = Processor(
            model='anthropic.claude-3-5-sonnet-20240620-v1:0',
            temperature=0.0,
            concurrency=1,
            taskgroup=AsyncMock(),
            id='test-processor',
        )

        schema = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
        chunks = [
            c async for c in processor.generate_content_stream(
                'System prompt',
                'User prompt',
                response_format='json',
                schema=schema,
            )
        ]

        body = json.loads(
            mock_bedrock.invoke_model_with_response_stream.call_args.kwargs['body']
        )
        assert body['tools'] == [{
            'name': 'structured_response',
            'description': 'Return the structured response',
            'input_schema': schema,
        }]
        assert body['tool_choice'] == {
            'type': 'tool',
            'name': 'structured_response',
        }

        content_chunks = [c for c in chunks if not c.is_final]
        assert ''.join(c.text for c in content_chunks) == '{"a": "hello"}'
        assert all(c.text != '' for c in content_chunks)
        assert chunks[-1].is_final is True
        assert chunks[-1].in_token == 12
        assert chunks[-1].out_token == 7

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_anthropic_generate_content_stream_plain_text(
        self, mock_llm_init, mock_async_init, mock_session_class,
    ):
        """Test Bedrock Anthropic plain text streaming omits tools and yields text deltas"""
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        events = [
            {
                'chunk': {
                    'bytes': json.dumps({
                        'type': 'content_block_delta',
                        'delta': {'type': 'text_delta', 'text': 'Hello'},
                    }).encode()
                }
            },
            {
                'chunk': {
                    'bytes': json.dumps({
                        'type': 'content_block_delta',
                        'delta': {'type': 'text_delta', 'text': ' world'},
                    }).encode()
                }
            },
            {
                'metadata': {
                    'usage': {'inputTokens': 10, 'outputTokens': 4}
                }
            },
        ]
        mock_bedrock.invoke_model_with_response_stream.return_value = {'body': events}

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        processor = Processor(
            model='anthropic.claude-3-5-sonnet-20240620-v1:0',
            temperature=0.0,
            concurrency=1,
            taskgroup=AsyncMock(),
            id='test-processor',
        )

        chunks = [
            c async for c in processor.generate_content_stream(
                'System prompt',
                'User prompt',
            )
        ]

        body = json.loads(
            mock_bedrock.invoke_model_with_response_stream.call_args.kwargs['body']
        )
        assert 'tools' not in body
        assert 'tool_choice' not in body
        assert [c.text for c in chunks if not c.is_final] == ['Hello', ' world']
        assert chunks[-1].is_final is True
        assert chunks[-1].in_token == 10
        assert chunks[-1].out_token == 4

    @patch('trustgraph.model.text_completion.bedrock.llm.boto3.Session')
    @patch('trustgraph.base.async_processor.AsyncProcessor.__init__')
    @patch('trustgraph.base.llm_service.LlmService.__init__')
    async def test_non_anthropic_variant_accepts_response_format_and_schema(
        self, mock_llm_init, mock_async_init, mock_session_class,
    ):
        """Test non-Anthropic variants do not break when response_format and schema are passed"""
        mock_session = MagicMock()
        mock_bedrock = MagicMock()
        mock_session.client.return_value = mock_bedrock
        mock_session_class.return_value = mock_session

        mock_response = {
            'body': MagicMock(),
            'ResponseMetadata': {
                'HTTPHeaders': {
                    'x-amzn-bedrock-input-token-count': '15',
                    'x-amzn-bedrock-output-token-count': '8',
                }
            }
        }
        mock_response['body'].read.return_value = json.dumps({
            'outputs': [{'text': '{"a": "ok"}'}]
        })
        mock_bedrock.invoke_model.return_value = mock_response

        mock_async_init.return_value = None
        mock_llm_init.return_value = None

        processor = Processor(
            model='mistral.mistral-large-2407-v1:0',
            temperature=0.0,
            concurrency=1,
            taskgroup=AsyncMock(),
            id='test-processor',
        )

        schema = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
        result = await processor.generate_content(
            'System prompt',
            'User prompt',
            response_format='json',
            schema=schema,
        )

        assert result.text == '{"a": "ok"}'


if __name__ == '__main__':
    pytest.main([__file__])