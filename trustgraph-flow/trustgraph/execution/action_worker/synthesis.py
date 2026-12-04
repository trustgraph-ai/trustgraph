
import logging

from . common import BufferingActionHandler, HandlerError, format_tabular

logger = logging.getLogger(__name__)


class LlmSynthesisHandler(BufferingActionHandler):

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

    async def process(self, invocation, inputs):

        if "system" in inputs and inputs["system"]:
            system = inputs["system"][0].get("text", "")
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
                "Context:\n" + inputs["context"][0].get("text", "")
            )

        if "goal" in inputs and inputs["goal"]:
            prompt_parts.append(
                f"Goal: {inputs['goal'][0].get('text', '')}"
            )

        if "prompt" in inputs and inputs["prompt"]:
            prompt_parts.append(inputs["prompt"][0].get("text", ""))

        if not prompt_parts:
            raise HandlerError(
                "LLM synthesis requires at least one of: "
                "data, context, goal, or prompt"
            )

        full_prompt = "\n\n".join(prompt_parts)

        response_format = None
        if "response-format" in inputs and inputs["response-format"]:
            response_format = (
                inputs["response-format"][0].get("text")
            )

        logger.info(f"LLM synthesis: {len(full_prompt)} chars input")

        completion = invocation.flow("text-completion-request")

        result = await completion.text_completion(
            system=system,
            prompt=full_prompt,
            response_format=response_format,
            timeout=600,
        )

        return {
            "report": {
                "format": "markdown",
                "narrative": result.text or "",
            }
        }
