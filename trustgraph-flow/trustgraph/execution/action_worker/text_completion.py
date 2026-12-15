
import logging
import time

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

        t0 = time.monotonic()

        result = await completion.text_completion_stream(
            system=system,
            prompt=prompt,
            handler=on_chunk,
            response_format=response_format,
            schema=schema,
            timeout=600,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        await self._emit_explain_detail(
            invocation, prompt, system, result, duration_ms,
        )

        await invocation.close("response")

    async def _emit_explain_detail(
        self, invocation, prompt, system, result, duration_ms,
    ):
        cap = invocation.explain_text_limit

        def _cap(text):
            if len(text) <= cap:
                return text
            return text[:cap] + f"... [{len(text)} chars]"

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/text-completion",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/TextCompletion",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Text Completion"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/promptLength": [
                {"@value": str(len(prompt))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        if system:
            node["https://trustgraph.ai/ns/systemPrompt"] = [
                {"@value": _cap(system)},
            ]

        if prompt:
            node["https://trustgraph.ai/ns/prompt"] = [
                {"@value": _cap(prompt)},
            ]

        if result.in_token is not None:
            node["https://trustgraph.ai/ns/inToken"] = [
                {"@value": str(result.in_token)},
            ]

        if result.out_token is not None:
            node["https://trustgraph.ai/ns/outToken"] = [
                {"@value": str(result.out_token)},
            ]

        if result.model:
            node["https://trustgraph.ai/ns/llmModel"] = [
                {"@value": result.model},
            ]

        await invocation.send("explain", {"graph": [node]})
