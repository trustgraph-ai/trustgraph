
import logging
import time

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

    @staticmethod
    def _merge_tabular(entries):
        """Merge all streamed tabular artifact chunks into one dict."""
        columns = []
        rows = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if not columns and entry.get("columns"):
                columns = entry["columns"]
            entry_rows = entry.get("rows")
            if entry_rows:
                rows.extend(entry_rows)
        return {"columns": columns, "rows": rows}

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
                "Data:\n" + format_tabular(
                    self._merge_tabular(inputs["data"])
                )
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

        t0 = time.monotonic()

        result = await completion.text_completion_stream(
            system=system,
            prompt=full_prompt,
            handler=on_chunk,
            response_format=response_format,
            timeout=600,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        await self._emit_explain_detail(
            invocation, inputs, system, full_prompt,
            result, duration_ms,
        )

        await invocation.close("report")

    async def _emit_explain_detail(
        self, invocation, inputs, system, full_prompt,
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
            "@id": base_uri + "/llm-synthesis",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/Synthesis",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "LLM Synthesis"},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        node["https://trustgraph.ai/ns/durationMs"] = [
            {"@value": str(duration_ms)},
        ]

        if system:
            node["https://trustgraph.ai/ns/systemPrompt"] = [
                {"@value": _cap(system)},
            ]

        if "context" in inputs and inputs["context"]:
            node["https://trustgraph.ai/ns/context"] = [
                {"@value": _cap(
                    self._collect_text(inputs["context"]),
                )},
            ]

        if "goal" in inputs and inputs["goal"]:
            node["https://trustgraph.ai/ns/goal"] = [
                {"@value": _cap(
                    self._collect_text(inputs["goal"]),
                )},
            ]

        if "prompt" in inputs and inputs["prompt"]:
            node["https://trustgraph.ai/ns/prompt"] = [
                {"@value": _cap(
                    self._collect_text(inputs["prompt"]),
                )},
            ]

        node["https://trustgraph.ai/ns/promptLength"] = [
            {"@value": str(len(full_prompt))},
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

        active_ports = [
            p for p in ("data", "context", "goal", "prompt", "system")
            if p in inputs and inputs[p]
        ]
        if active_ports:
            node["https://trustgraph.ai/ns/inputPorts"] = [
                {"@value": ", ".join(active_ports)},
            ]

        await invocation.send("explain", {"graph": [node]})
