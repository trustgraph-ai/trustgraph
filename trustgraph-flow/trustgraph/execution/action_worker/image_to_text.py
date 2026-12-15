
import logging
import time

from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class ImageToTextHandler(ActionHandler):

    inputs = {
        "image": {
            "artifact-type": "TextBlobArtifact",
        },
        "mime-type": {
            "artifact-type": "TextBlobArtifact",
        },
        "prompt": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "system": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
    }
    outputs = {
        "description": {"artifact-type": "TextBlobArtifact"},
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
        await self._describe(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def _describe(self, invocation, inputs):

        if "image" not in inputs or not inputs["image"]:
            raise HandlerError(
                "image-to-text requires an 'image' input"
            )

        if "mime-type" not in inputs or not inputs["mime-type"]:
            raise HandlerError(
                "image-to-text requires a 'mime-type' input"
            )

        image = inputs["image"][0].get("text", "")
        mime_type = inputs["mime-type"][0].get("text", "")

        prompt = ""
        if "prompt" in inputs and inputs["prompt"]:
            prompt = inputs["prompt"][0].get("text", "")

        system = ""
        if "system" in inputs and inputs["system"]:
            system = inputs["system"][0].get("text", "")

        logger.info(
            f"Image-to-text: mime={mime_type} "
            f"image_len={len(image)}"
        )

        client = invocation.flow("image-to-text-request")

        t0 = time.monotonic()

        result = await client.describe_image(
            image=image,
            mime_type=mime_type,
            prompt=prompt,
            system=system,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        await invocation.send("description", {
            "text": result.description,
        }, is_final=True)

        await self._emit_explain_detail(
            invocation, image, mime_type, prompt, system,
            result, duration_ms,
        )

    async def _emit_explain_detail(
        self, invocation, image, mime_type, prompt, system,
        result, duration_ms,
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
            "@id": base_uri + "/image-to-text",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/ImageToText",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Image to Text"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/mimeType": [
                {"@value": mime_type},
            ],
            "https://trustgraph.ai/ns/imageLength": [
                {"@value": str(len(image))},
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
