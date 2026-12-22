"""
Unit tests for the OpenDesign Router text completion processor.
"""

import argparse
from unittest.mock import MagicMock, patch

from trustgraph.model.text_completion.opendesign.llm import (
    Processor,
    default_base_url,
    default_model,
)


class TestOpenDesignProcessor:
    """Verify defaults, CLI arguments, and OpenAI client initialization."""

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
    def test_defaults_point_to_opendesign_router(self, mock_super, mock_openai):
        mock_openai.return_value = MagicMock()
        proc = Processor(api_key='test-od-key')

        assert proc.default_model == default_model
        mock_openai.assert_called_once_with(
            base_url='https://router.open-design.ai/v1',
            api_key='test-od-key',
        )

    @patch('trustgraph.model.text_completion.openai.llm.OpenAI')
    @patch('trustgraph.base.llm_service.LlmService.__init__', return_value=None)
    def test_custom_model_and_base_url(self, mock_super, mock_openai):
        mock_openai.return_value = MagicMock()
        proc = Processor(
            model='deepseek-v4-pro',
            api_key='test-od-key',
            url='https://custom.open-design.ai/v1',
            variant='deepseek',
        )

        assert proc.default_model == 'deepseek-v4-pro'
        assert proc.variant.name == 'deepseek'
        mock_openai.assert_called_once_with(
            base_url='https://custom.open-design.ai/v1',
            api_key='test-od-key',
        )

    def test_add_args_defaults(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)
        args = parser.parse_args([])

        assert args.url == default_base_url
        assert args.model == default_model
        assert args.variant == 'openai'
        assert args.thinking == 'off'
