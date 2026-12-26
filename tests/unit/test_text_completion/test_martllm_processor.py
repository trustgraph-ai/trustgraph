"""
Unit tests for the MartLLM text completion processor.
"""

import argparse
from unittest.mock import MagicMock, patch

from trustgraph.model.text_completion.martllm.llm import (
    Processor,
    default_base_url,
    default_model,
)


class TestMartLLMProcessor:
    """Verify defaults, CLI arguments, and OpenAI client initialization."""

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
    def test_defaults_point_to_martllm(self, mock_super, mock_openai):
        mock_openai.return_value = MagicMock()
        proc = Processor(api_key='test-martllm-key')

        assert proc.default_model == default_model
        mock_openai.assert_called_once_with(
            base_url='https://api.martllm.com/v1',
            api_key='test-martllm-key',
        )

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
    def test_custom_model_and_base_url(self, mock_super, mock_openai):
        mock_openai.return_value = MagicMock()
        proc = Processor(
            model='qwen/qwen3.6-plus',
            api_key='test-martllm-key',
            url='https://proxy.example.com/v1',
            variant='qwen',
        )

        assert proc.default_model == 'qwen/qwen3.6-plus'
        assert proc.variant.name == 'qwen'
        mock_openai.assert_called_once_with(
            base_url='https://proxy.example.com/v1',
            api_key='test-martllm-key',
        )

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
    def test_empty_url_and_model_fall_back_to_defaults(self, mock_super, mock_openai):
        mock_openai.return_value = MagicMock()
        proc = Processor(api_key='test-martllm-key', url='', model='')

        assert proc.default_model == default_model
        mock_openai.assert_called_once_with(
            base_url=default_base_url,
            api_key='test-martllm-key',
        )

    def test_add_args_defaults(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)
        args = parser.parse_args([])

        assert args.url == default_base_url
        assert args.model == default_model
        assert args.variant == 'openai'
        assert args.thinking == 'off'
