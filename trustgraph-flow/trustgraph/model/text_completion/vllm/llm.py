
"""
Simple LLM service, performs text prompt completion using vLLM
Input is prompt, output is response.
"""

import os
import aiohttp
import logging

# Module logger
logger = logging.getLogger(__name__)

from .... exceptions import TooManyRequests, LlmError
from .... base import LlmService, LlmResult, LlmChunk
from .... schema import ModelInfo

default_ident = "text-completion"

default_temperature = 0.0
default_max_output = 2048
default_base_url = os.getenv("VLLM_BASE_URL")
# An instruction-tuned model with a chat template, as the default chat API
# needs. For a base model, also pass --api completions.
default_model = "Qwen/Qwen2.5-7B-Instruct-AWQ"
default_api = "chat"

if default_base_url == "" or default_base_url is None:
    default_base_url = "http://vllm-service:8899/v1"

class Processor(LlmService):

    def __init__(self, **params):
    
        base_url = params.get("url", default_base_url)
        temperature = params.get("temperature", default_temperature)
        max_output = params.get("max_output", default_max_output)
        model = params.get("model", default_model)
        api = params.get("api", default_api)

        if api not in ("chat", "completions"):
            raise ValueError(f"Unknown vLLM API: {api}")

        super(Processor, self).__init__(
            **params | {
                "temperature": temperature,
                "max_output": max_output,
                "url": base_url,
                "model": model,
                "api": api,
            }
        )

        self.base_url = base_url
        self.temperature = temperature
        self.max_output = max_output
        self.default_model = model
        self.api = api

        self.session = aiohttp.ClientSession()

        logger.info(f"Using vLLM service at {base_url}, {api} API")
        logger.info("vLLM LLM service initialized")

    def _endpoint(self):
        # The chat API applies the model's chat template, which
        # instruction-tuned models need to answer rather than continue the
        # text. The completions API sends the text as is, for base models
        # that have no chat template.
        if self.api == "chat":
            return f"{self.base_url.rstrip('/')}/chat/completions"
        return f"{self.base_url.rstrip('/')}/completions"

    def _input(self, system, prompt):
        if self.api == "chat":
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})
            return {"messages": messages}
        return {"prompt": system + "\n\n" + prompt}

    def _text(self, choice):
        # A chat reply carries its text in message.content (delta.content
        # when streaming); a completion carries it in text.
        if self.api == "chat":
            part = choice.get("message") or choice.get("delta") or {}
            return part.get("content") or ""
        return choice.get("text") or ""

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

        headers = {
            "Content-Type": "application/json",
        }

        request = {
            "model": model_name,
            **self._input(system, prompt),
            "max_tokens": self.max_output,
            "temperature": effective_temperature,
        }

        if response_format == "json" and schema is not None:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "schema": schema,
                },
            }
            logger.debug("Structured output enabled")

        try:

            url = self._endpoint()

            async with self.session.post(
                    url,
                    headers=headers,
                    json=request,
            ) as response:

                if response.status == 429:
                    raise TooManyRequests()
                if response.status == 503:
                    raise LlmError()
                if response.status != 200:
                    raise RuntimeError("Bad status: " + str(response.status))

                resp = await response.json()
            
            inputtokens = resp["usage"]["prompt_tokens"]
            outputtokens = resp["usage"]["completion_tokens"]
            ans = self._text(resp["choices"][0])
            logger.info(f"Input Tokens: {inputtokens}")
            logger.info(f"Output Tokens: {outputtokens}")
            logger.debug(f"LLM response: {ans}")

            resp = LlmResult(
                text = ans,
                in_token = inputtokens,
                out_token = outputtokens,
                model = model_name,
            )

            return resp

        except TooManyRequests:
            # Leave rate limit retries to the base handler
            raise TooManyRequests()

        except LlmError:
            # Treat 503 as a retryable LlmError
            raise LlmError()

        except Exception as e:

            # Apart from rate limits, treat all exceptions as unrecoverable

            logger.error(f"vLLM LLM exception ({type(e).__name__}): {e}", exc_info=True)
            raise e

    async def list_models(self):
        url = self.base_url.rstrip('/') + '/models'
        async with self.session.get(url) as resp:
            resp.raise_for_status()
            data = await resp.json()
        models = []
        for m in data.get('data', []):
            models.append(ModelInfo(
                id=m.get('id', ''),
                owned_by=m.get('owned_by', None),
                created=m.get('created', None),
            ))
        return models

    def supports_streaming(self):
        """vLLM supports streaming"""
        return True

    async def generate_content_stream(
        self, system, prompt, model=None, temperature=None,
        response_format=None, schema=None,
    ):
        """Stream content generation from vLLM"""
        model_name = model or self.default_model
        effective_temperature = temperature if temperature is not None else self.temperature

        logger.debug(f"Using model (streaming): {model_name}")
        logger.debug(f"Using temperature: {effective_temperature}")

        headers = {
            "Content-Type": "application/json",
        }

        request = {
            "model": model_name,
            **self._input(system, prompt),
            "max_tokens": self.max_output,
            "temperature": effective_temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        if response_format == "json" and schema is not None:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "schema": schema,
                },
            }
            logger.debug("Structured output enabled (streaming)")

        try:
            url = self._endpoint()

            total_input_tokens = 0
            total_output_tokens = 0

            async with self.session.post(
                    url,
                    headers=headers,
                    json=request,
            ) as response:

                if response.status == 429:
                    raise TooManyRequests()
                if response.status == 503:
                    raise LlmError()
                if response.status != 200:
                    raise RuntimeError("Bad status: " + str(response.status))

                # Parse SSE stream
                async for line in response.content:
                    line = line.decode('utf-8').strip()

                    if not line:
                        continue

                    if line.startswith('data: '):
                        data = line[6:]  # Remove 'data: ' prefix

                        if data == '[DONE]':
                            break

                        try:
                            import json
                            chunk_data = json.loads(data)

                            # Extract text from chunk
                            if 'choices' in chunk_data and len(chunk_data['choices']) > 0:
                                text = self._text(chunk_data['choices'][0])
                                if text:
                                    yield LlmChunk(
                                        text=text,
                                        in_token=None,
                                        out_token=None,
                                        model=model_name,
                                        is_final=False
                                    )

                            # Capture usage from final chunk
                            if 'usage' in chunk_data and chunk_data['usage']:
                                total_input_tokens = chunk_data['usage'].get('prompt_tokens', 0)
                                total_output_tokens = chunk_data['usage'].get('completion_tokens', 0)

                        except json.JSONDecodeError:
                            logger.warning(f"Failed to parse chunk: {data}")
                            continue

                # Send final chunk with token counts
                yield LlmChunk(
                    text="",
                    in_token=total_input_tokens,
                    out_token=total_output_tokens,
                    model=model_name,
                    is_final=True
                )

                logger.debug("Streaming complete")

        except Exception as e:
            logger.error(f"vLLM streaming exception ({type(e).__name__}): {e}", exc_info=True)
            raise e

    @staticmethod
    def add_args(parser):

        LlmService.add_args(parser)

        parser.add_argument(
            '-u', '--url',
            default=default_base_url,
            help=f'vLLM service base URL (default: {default_base_url})'
        )

        parser.add_argument(
            '-m', '--model',
            default=default_model,
            help=f'LLM model (default: {default_model})'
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
            '--api',
            choices=["chat", "completions"],
            default=default_api,
            help='vLLM API to call: chat applies the model\'s chat template '
            '(for instruction-tuned models); completions sends the prompt '
            f'as plain text (for base models) (default: {default_api})'
        )

def run():
    
    Processor.launch(default_ident, __doc__)
