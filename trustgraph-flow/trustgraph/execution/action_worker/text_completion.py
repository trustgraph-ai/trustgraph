
import logging

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class TextCompletionHandler(ActionHandler):

    inputs = {
        "prompt": {
            "artifact-type": "TextBlobArtifact",
        },
        "system": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "response-format": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "schema": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
    }
    outputs = {
        "response": {"artifact-type": "TextBlobArtifact"},
    }

    def __init__(self):
        self._buffers = {}

    async def on_input(self, invocation, port, artifact, is_final):
        key = (invocation.run_id, invocation.step_id)
        if key not in self._buffers:
            self._buffers[key] = {}
        buf = self._buffers[key]
        if port not in buf:
            buf[port] = []
        if artifact is not None:
            buf[port].append(artifact)

    async def on_inputs_complete(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        inputs = self._buffers.pop(key, {})
        await self._complete(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _complete(self, invocation, inputs):

        if "prompt" not in inputs or not inputs["prompt"]:
            raise HandlerError(
                "text-completion requires a 'prompt' input"
            )

        prompt = inputs["prompt"][0].get("text", "")
        system = ""
        if "system" in inputs and inputs["system"]:
            system = inputs["system"][0].get("text", "")

        response_format = None
        if "response-format" in inputs and inputs["response-format"]:
            response_format = (
                inputs["response-format"][0].get("text")
            )

        schema = None
        if "schema" in inputs and inputs["schema"]:
            import json
            schema = json.loads(inputs["schema"][0].get("text", "{}"))

        logger.info(
            f"Text completion: {len(prompt)} chars prompt"
        )

        completion = invocation.flow("text-completion-request")

        async def on_chunk(resp):
            text = resp.response or ""
            if text:
                await invocation.send("response", {
                    "text": text,
                }, is_final=False)

        await completion.text_completion_stream(
            system=system,
            prompt=prompt,
            handler=on_chunk,
            response_format=response_format,
            schema=schema,
            timeout=600,
        )

        await invocation.close("response")
