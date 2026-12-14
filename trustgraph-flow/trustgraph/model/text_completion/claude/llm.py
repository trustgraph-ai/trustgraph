
"""
Simple LLM service, performs text prompt completion using Claude.
Input is prompt, output is response.
"""

import anthropic
import os
import logging

from .... exceptions import TooManyRequests
from .... base import LlmService, LlmResult, LlmChunk
from .... schema import ModelInfo

# Module logger
logger = logging.getLogger(__name__)

default_ident = "text-completion"

default_model = 'claude-3-5-sonnet-20240620'
default_temperature = 0.0
default_max_output = 8192
default_api_key = os.getenv("CLAUDE_KEY")

class Processor(LlmService):

    def __init__(self, **params):
    
        model = params.get("model", default_model)
        api_key = params.get("api_key", default_api_key)
        temperature = params.get("temperature", default_temperature)
        max_output = params.get("max_output", default_max_output)

        if api_key is None:
            raise RuntimeError("Claude API key not specified")

        super(Processor, self).__init__(
            **params | {
                "model": model,
                "temperature": temperature,
                "max_output": max_output,
            }
        )

        self.default_model = model
        self.claude = anthropic.Anthropic(api_key=api_key)
        self.temperature = temperature
        self.max_output = max_output

        logger.info("Claude LLM service initialized")

    async def generate_content(
        self, system, prompt, model=None, temperature=None,
        response_format=None, schema=None,
    ):

        # Use provided model or fall back to default
        model_name = model or self.default_model
        # Use provided temperature or fall back to default
        effective_temperature = temperature if temperature is not None else self.temperature

        logger.debug(f"Using model: {model_name}")
        logger.debug(f"Using temperature: {effective_temperature}")

        try:

            kwargs = {}
            use_tool_extract = False

            if response_format == "json" and schema is not None:
                kwargs["tools"] = [{
                    "name": "structured_response",
                    "description": "Return the structured response",
                    "input_schema": schema,
                }]
                kwargs["tool_choice"] = {
                    "type": "tool",
                    "name": "structured_response",
                }
                use_tool_extract = True
                logger.debug("Structured output enabled (tool-use)")

            response = message = self.claude.messages.create(
                model=model_name,
                max_tokens=self.max_output,
                system=system,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": prompt
                            }
                        ]
                    }
                ],
                **kwargs,
            )

            if use_tool_extract:
                import json
                tool_block = next(
                    (b for b in response.content if b.type == "tool_use"),
                    None,
                )
                if tool_block:
                    resp = json.dumps(tool_block.input)
                else:
                    resp = response.content[0].text
            else:
                resp = response.content[0].text
            inputtokens = response.usage.input_tokens
            outputtokens = response.usage.output_tokens
            logger.debug(f"LLM response: {resp}")
            logger.info(f"Input Tokens: {inputtokens}")
            logger.info(f"Output Tokens: {outputtokens}")

            resp = LlmResult(
                text = resp,
                in_token = inputtokens,
                out_token = outputtokens,
                model = model_name
            )

            return resp

        except anthropic.RateLimitError:

            # Leave rate limit retries to the base handler
            raise TooManyRequests()

        except Exception as e:

            # Apart from rate limits, treat all exceptions as unrecoverable

            logger.error(f"Claude LLM exception ({type(e).__name__}): {e}", exc_info=True)
            raise e

    async def list_models(self):
        models = []
        for m in self.claude.models.list():
            models.append(ModelInfo(
                id=m.id,
                name=getattr(m, 'display_name', None),
                created=int(m.created_at.timestamp()) if getattr(m, 'created_at', None) else None,
            ))
        return models

    def supports_streaming(self):
        """Claude/Anthropic supports streaming"""
        return True

    async def generate_content_stream(
        self, system, prompt, model=None, temperature=None,
        response_format=None, schema=None,
    ):
        """Stream content generation from Claude"""
        model_name = model or self.default_model
        effective_temperature = temperature if temperature is not None else self.temperature

        logger.debug(f"Using model (streaming): {model_name}")
        logger.debug(f"Using temperature: {effective_temperature}")

        try:
            kwargs = {}
            use_tool_extract = False

            if response_format == "json" and schema is not None:
                kwargs["tools"] = [{
                    "name": "structured_response",
                    "description": "Return the structured response",
                    "input_schema": schema,
                }]
                kwargs["tool_choice"] = {
                    "type": "tool",
                    "name": "structured_response",
                }
                use_tool_extract = True
                logger.debug("Structured output enabled (tool-use, streaming)")

            with self.claude.messages.create(
                model=model_name,
                max_tokens=self.max_output,
                system=system,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": prompt
                            }
                        ]
                    }
                ],
                stream=True,
                **kwargs,
            ) as stream:
                input_tokens = 0
                output_tokens = 0
                for event in stream:
                    if event.type == "message_start":
                        input_tokens = event.message.usage.input_tokens
                    elif event.type == "content_block_delta":
                        if use_tool_extract:
                            if (
                                event.delta.type == "input_json_delta"
                                and event.delta.partial_json
                            ):
                                yield LlmChunk(
                                    text=event.delta.partial_json,
                                    in_token=None,
                                    out_token=None,
                                    model=model_name,
                                    is_final=False,
                                )
                        elif event.delta.type == "text_delta":
                            yield LlmChunk(
                                text=event.delta.text,
                                in_token=None,
                                out_token=None,
                                model=model_name,
                                is_final=False,
                            )
                    elif event.type == "message_delta":
                        output_tokens = event.usage.output_tokens

                yield LlmChunk(
                    text="",
                    in_token=input_tokens,
                    out_token=output_tokens,
                    model=model_name,
                    is_final=True,
                )

            logger.debug("Streaming complete")

        except anthropic.RateLimitError:
            logger.warning("Rate limit exceeded during streaming")
            raise TooManyRequests()

        except Exception as e:
            logger.error(f"Claude streaming exception ({type(e).__name__}): {e}", exc_info=True)
            raise e

    @staticmethod
    def add_args(parser):

        LlmService.add_args(parser)

        parser.add_argument(
            '-m', '--model',
            default="claude-3-5-sonnet-20240620",
            help=f'LLM model (default: claude-3-5-sonnet-20240620)'
        )

        parser.add_argument(
            '-k', '--api-key',
            default=default_api_key,
            help=f'Claude API key'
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

def run():
    
    Processor.launch(default_ident, __doc__)
