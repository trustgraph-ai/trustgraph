
import logging

from . common import ActionHandler, HandlerError, format_tabular

logger = logging.getLogger(__name__)


class LlmSynthesisHandler(ActionHandler):

    inputs = {
        "data": {
            "artifact-type": "TabularArtifact",
            "optional": True,
        },
        "context": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "goal": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "prompt": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "system": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
        "response-format": {
            "artifact-type": "TextBlobArtifact",
            "optional": True,
        },
    }
    outputs = {
        "report": {"artifact-type": "ReportArtifact"},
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
        await self._generate(invocation, inputs)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    @staticmethod
    def _collect_text(entries):
        """Concatenate text from all buffered artifact entries."""
        parts = []
        for e in entries:
            if isinstance(e, str):
                parts.append(e)
            elif isinstance(e, dict):
                parts.append(
                    e.get("text") or e.get("narrative") or ""
                )
        return "".join(parts)

    async def _generate(self, invocation, inputs):

        if "system" in inputs and inputs["system"]:
            system = self._collect_text(inputs["system"])
        else:
            system = (
                "You are an analyst. Synthesise a clear, structured "
                "report from the provided data and context."
            )

        prompt_parts = []

        if "data" in inputs and inputs["data"]:
            prompt_parts.append(
                "Data:\n" + format_tabular(inputs["data"][0])
            )

        if "context" in inputs and inputs["context"]:
            prompt_parts.append(
                "Context:\n" + self._collect_text(inputs["context"])
            )

        if "goal" in inputs and inputs["goal"]:
            prompt_parts.append(
                f"Goal: {self._collect_text(inputs['goal'])}"
            )

        if "prompt" in inputs and inputs["prompt"]:
            prompt_parts.append(
                self._collect_text(inputs["prompt"])
            )

        if not prompt_parts:
            raise HandlerError(
                "LLM synthesis requires at least one of: "
                "data, context, goal, or prompt"
            )

        full_prompt = "\n\n".join(prompt_parts)

        response_format = None
        if "response-format" in inputs and inputs["response-format"]:
            response_format = self._collect_text(
                inputs["response-format"]
            ) or None

        logger.info(f"LLM synthesis: {len(full_prompt)} chars input")

        completion = invocation.flow("text-completion-request")

        async def on_chunk(resp):
            text = resp.response or ""
            if text:
                await invocation.send("report", {
                    "format": "markdown",
                    "narrative": text,
                }, is_final=False)

        result = await completion.text_completion_stream(
            system=system,
            prompt=full_prompt,
            handler=on_chunk,
            response_format=response_format,
            timeout=600,
        )

        await invocation.close("report")
