"""
Text completion LLM service using OpenDesign Router (OpenAI-compatible unified
gateway providing access to 100+ text, reasoning, and multimodal models with a
single API key).
"""

import os
import logging

from .... base import LlmService
from .. openai.llm import Processor as OpenAIProcessor
from .. openai.variants import DEFAULT_VARIANT, VARIANTS

logger = logging.getLogger(__name__)

default_ident = "text-completion"

default_model = os.getenv("OPENDESIGN_MODEL") or "claude-sonnet-4-5"
default_temperature = 0.0
default_max_output = 4096
default_api_key = os.getenv("OPENDESIGN_API_KEY")
default_base_url = os.getenv("OPENDESIGN_BASE_URL") or "https://router.open-design.ai/v1"
default_thinking = "off"


class Processor(OpenAIProcessor):
    """OpenDesign Router text completion processor."""

    def __init__(self, **params):
        merged = {
            "model": default_model,
            "api_key": default_api_key,
            "url": default_base_url,
            "temperature": default_temperature,
            "max_output": default_max_output,
            "thinking": default_thinking,
            "variant": DEFAULT_VARIANT,
            **params,
        }
        if not merged.get("url"):
            merged["url"] = default_base_url
        if not merged.get("model"):
            merged["model"] = default_model

        super().__init__(**merged)
        logger.info(
            f"OpenDesign Router LLM service initialized "
            f"(model={self.default_model}, base_url={merged['url']}, "
            f"variant={self.variant.name}, thinking={self.thinking})"
        )

    @staticmethod
    def add_args(parser):
        LlmService.add_args(parser)

        parser.add_argument(
            '-m', '--model',
            default=default_model,
            help=f'OpenDesign Router model ID (default: {default_model})'
        )

        parser.add_argument(
            '-k', '--api-key',
            default=default_api_key,
            help='OpenDesign Router API key (env: OPENDESIGN_API_KEY)'
        )

        parser.add_argument(
            '-u', '--url',
            default=default_base_url,
            help=f'OpenDesign Router base URL (default: {default_base_url})'
        )

        parser.add_argument(
            '-t', '--temperature',
            type=float,
            default=default_temperature,
            help=f'LLM temperature parameter (default: {default_temperature})'
        )

        parser.add_argument(
            '-x', '--max-output',
            type=int,
            default=default_max_output,
            help=f'LLM max output tokens (default: {default_max_output})'
        )

        parser.add_argument(
            '--thinking',
            choices=["off", "low", "medium", "high"],
            default=default_thinking,
            help=f'Thinking/reasoning effort level (default: {default_thinking})'
        )

        parser.add_argument(
            '--variant',
            choices=sorted(VARIANTS.keys()),
            default=DEFAULT_VARIANT,
            help=f'API variant for parameter handling (default: {DEFAULT_VARIANT})'
        )


def run():
    Processor.launch(default_ident, __doc__)
