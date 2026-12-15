
import json
import logging
import time

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class PromptHandler(ActionHandler):

    inputs = {
        "id": {
            "artifact-type": "TextBlobArtifact",
        },
        "variables": {
            "artifact-type": "TextBlobArtifact",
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
        await self._invoke(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _invoke(self, invocation, inputs):

        if "id" not in inputs or not inputs["id"]:
            raise HandlerError(
                "prompt requires an 'id' input"
            )

        if "variables" not in inputs or not inputs["variables"]:
            raise HandlerError(
                "prompt requires a 'variables' input"
            )

        prompt_id = inputs["id"][0].get("text", "")

        variables_input = inputs["variables"][0]
        if isinstance(variables_input, dict) and "text" not in variables_input:
            variables = variables_input
        else:
            variables_raw = variables_input.get("text", "{}")
            try:
                variables = json.loads(variables_raw)
            except json.JSONDecodeError as e:
                raise HandlerError(
                    f"prompt 'variables' must be valid JSON: {e}"
                )

        if not isinstance(variables, dict):
            raise HandlerError(
                "prompt 'variables' must be a JSON object"
            )

        logger.info(
            f"Prompt invocation: id={prompt_id} "
            f"vars={list(variables.keys())}"
        )

        prompt_client = invocation.flow("prompt-request")

        async def on_chunk(text, end_of_stream):
            if text:
                await invocation.send("response", {
                    "text": text,
                }, is_final=False)

        t0 = time.monotonic()

        result = await prompt_client.prompt(
            id=prompt_id,
            variables=variables,
            streaming=True,
            chunk_callback=on_chunk,
            timeout=600,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        if result.response_type == "json":
            await invocation.send("response", {
                "text": json.dumps(result.object),
            }, is_final=False)
        elif result.response_type == "jsonl":
            await invocation.send("response", {
                "text": json.dumps(result.objects),
            }, is_final=False)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/prompt",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/Prompt",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Prompt"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/promptId": [
                {"@value": prompt_id},
            ],
            "https://trustgraph.ai/ns/variableKeys": [
                {"@value": ",".join(sorted(variables.keys()))},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        await invocation.close("response")
