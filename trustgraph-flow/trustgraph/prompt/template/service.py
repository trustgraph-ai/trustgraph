
"""
Language service abstracts prompt engineering from LLM.
"""

import asyncio
import json
import re
import logging

from ...schema import Definition, Relationship, Triple
from ...schema import Topic
from ...schema import PromptRequest, PromptResponse, Error

from ...base import FlowProcessor
from ...base import ProducerSpec, ConsumerSpec, TextCompletionClientSpec

from ...template import PromptManager

# Module logger
logger = logging.getLogger(__name__)

default_ident = "prompt"
default_concurrency = 1
default_text_completion_timeout = 600

class Processor(FlowProcessor):

    text_completion_timeout = default_text_completion_timeout

    def __init__(self, **params):

        id = params.get("id")
        concurrency = params.get("concurrency", 1)

        # Config key for prompts
        self.config_key = params.get("config_type", "prompt")

        self.text_completion_timeout = int(params.get(
            "text_completion_timeout", default_text_completion_timeout,
        ))
        if self.text_completion_timeout <= 0:
            raise ValueError("text_completion_timeout must be positive")

        super(Processor, self).__init__(
            **params | {
                "id": id,
                "config_type": self.config_key,
                "concurrency": concurrency,
                "text_completion_timeout": self.text_completion_timeout,
            }
        )

        self.register_specification(
            ConsumerSpec(
                name = "request",
                schema = PromptRequest,
                handler = self.on_request,
                concurrency = concurrency,
            )
        )

        self.register_specification(
            TextCompletionClientSpec(
                request_name = "text-completion-request",
                response_name = "text-completion-response",
            )
        )

        self.register_specification(
            ProducerSpec(
                name = "response",
                schema = PromptResponse
            )
        )

        self.register_config_handler(self.on_prompt_config, types=["prompt"])

        # Per-workspace prompt managers. Populated lazily as config
        # arrives for each workspace.
        self.managers = {}

    async def on_prompt_config(self, workspace, config, version):

        logger.info(
            f"Loading prompt configuration version {version} "
            f"for workspace {workspace}"
        )

        if self.config_key not in config:
            logger.warning(
                f"No key {self.config_key} in config for {workspace}"
            )
            return

        prompt_config = config[self.config_key]

        try:

            manager = self.managers.get(workspace)
            if manager is None:
                manager = PromptManager()
                self.managers[workspace] = manager

            manager.load_config(prompt_config)

            logger.info(
                f"Prompt configuration reloaded for {workspace}"
            )

        except Exception as e:

            logger.error(f"Prompt configuration exception: {e}", exc_info=True)
            logger.error("Configuration reload failed")

    async def on_request(self, msg, consumer, flow):

        v = msg.value()

        # Sender-produced ID

        id = msg.properties()["id"]

        kind = v.id

        # Check if streaming is requested
        streaming = getattr(v, 'streaming', False)

        # Look up the prompt manager for this workspace. If none is
        # loaded yet, the request can't be handled.
        workspace = flow.workspace
        manager = self.managers.get(workspace)
        if manager is None:
            logger.error(
                f"No prompt configuration loaded for workspace {workspace}"
            )
            r = PromptResponse(
                error=Error(
                    type="no-configuration",
                    message=(
                        f"No prompt configuration for workspace "
                        f"{workspace}"
                    ),
                ),
                text=None,
                object=None,
                end_of_stream=True,
            )
            await flow("response").send(r, properties={"id": id})
            return

        try:

            logger.debug(f"Prompt terms: {v.terms}")

            input = {
                k: json.loads(v)
                for k, v in v.terms.items()
            }

            logger.debug(f"Handling prompt kind {kind}... (streaming={streaming})")

            resp_type = (
                manager.prompts[kind].response_type
                if kind in manager.prompts
                else "text"
            )

            # If streaming a text prompt, forward chunks as they arrive
            if streaming and resp_type == "text":
                # For streaming, we need to intercept LLM responses
                # and forward them as they arrive

                async def llm_streaming(
                    system, prompt,
                    response_format=None, schema=None,
                ):
                    logger.debug(f"System prompt: {system}")
                    logger.debug(f"User prompt: {prompt}")

                    async def forward_chunks(resp):
                        is_final = getattr(resp, 'end_of_stream', False)

                        # Always send a message if there's content OR if it's the final message
                        if resp.response or is_final:
                            r = PromptResponse(
                                text=resp.response if resp.response else "",
                                object=None,
                                error=None,
                                end_of_stream=is_final,
                                in_token=resp.in_token,
                                out_token=resp.out_token,
                                model=resp.model,
                            )
                            await flow("response").send(r, properties={"id": id})

                    await flow("text-completion-request").text_completion_stream(
                        system=system, prompt=prompt,
                        handler=forward_chunks,
                        timeout=self.text_completion_timeout,
                        response_format=response_format,
                        schema=schema,
                    )

                    # Return empty string since we already sent all chunks
                    return ""

                try:
                    await manager.invoke(kind, input, llm_streaming)
                except Exception as e:
                    logger.error(f"Prompt streaming exception: {e}", exc_info=True)
                    raise e

                return

            # Non-streaming path, or streaming with structured (json/jsonl)
            # output where chunks must be collected before parsing
            usage = {}

            if streaming:

                async def llm_streaming_structured(
                    system, prompt,
                    response_format=None, schema=None,
                ):
                    logger.debug(f"System prompt: {system}")
                    logger.debug(f"User prompt: {prompt}")

                    chunks = []

                    async def collect_chunks(resp):
                        if resp.response:
                            chunks.append(resp.response)
                        if getattr(resp, "in_token", None) is not None:
                            usage["in_token"] = resp.in_token
                        if getattr(resp, "out_token", None) is not None:
                            usage["out_token"] = resp.out_token
                        if getattr(resp, "model", None):
                            usage["model"] = resp.model

                    result = await flow("text-completion-request").text_completion_stream(
                        system=system, prompt=prompt,
                        handler=collect_chunks,
                        timeout=self.text_completion_timeout,
                        response_format=response_format,
                        schema=schema,
                    )

                    if result is not None:
                        if getattr(result, "in_token", None) is not None:
                            usage["in_token"] = result.in_token
                        if getattr(result, "out_token", None) is not None:
                            usage["out_token"] = result.out_token
                        if getattr(result, "model", None):
                            usage["model"] = result.model

                    return "".join(chunks)

                llm_fn = llm_streaming_structured

            else:

                async def llm(
                    system, prompt,
                    response_format=None, schema=None,
                ):

                    logger.debug(f"System prompt: {system}")
                    logger.debug(f"User prompt: {prompt}")

                    try:
                        result = await flow("text-completion-request").text_completion(
                            system=system, prompt=prompt,
                            timeout=self.text_completion_timeout,
                            response_format=response_format,
                            schema=schema,
                        )
                        usage["in_token"] = result.in_token
                        usage["out_token"] = result.out_token
                        usage["model"] = result.model
                        return result.text
                    except Exception as e:
                        logger.error(f"LLM Exception: {e}", exc_info=True)
                        return None

                llm_fn = llm

            try:
                resp = await manager.invoke(kind, input, llm_fn)
            except Exception as e:
                logger.error(f"Prompt invocation exception: {e}", exc_info=True)
                raise e

            logger.debug(f"Prompt response: {resp}")

            if isinstance(resp, str):

                logger.debug("Sending text response...")

                r = PromptResponse(
                    text=resp,
                    object=None,
                    error=None,
                    end_of_stream=True,
                    in_token=usage.get("in_token", 0),
                    out_token=usage.get("out_token", 0),
                    model=usage.get("model", ""),
                )

                await flow("response").send(r, properties={"id": id})

                return

            else:

                logger.debug("Sending object response...")
                logger.debug(f"Response object: {json.dumps(resp, indent=4)}")

                r = PromptResponse(
                    text=None,
                    object=json.dumps(resp),
                    error=None,
                    end_of_stream=True,
                    in_token=usage.get("in_token", 0),
                    out_token=usage.get("out_token", 0),
                    model=usage.get("model", ""),
                )

                await flow("response").send(r, properties={"id": id})

                return
            
        except Exception as e:

            logger.error(f"Prompt service exception: {e}", exc_info=True)

            logger.debug("Sending error response...")

            r = PromptResponse(
                error=Error(
                    type = "llm-error",
                    message = str(e),
                ),
                text=None,
                object=None,
                end_of_stream=True,
            )

            await flow("response").send(r, properties={"id": id})

    @staticmethod
    def add_args(parser):

        parser.add_argument(
            '--config-type',
            default="prompt",
            help=f'Configuration key for prompts (default: prompt)',
        )

        parser.add_argument(
            '--text-completion-timeout',
            type=int,
            default=default_text_completion_timeout,
            help=(
                'Text completion request timeout in seconds '
                f'(default: {default_text_completion_timeout})'
            ),
        )

        FlowProcessor.add_args(parser)

def run():

    Processor.launch(default_ident, __doc__)

