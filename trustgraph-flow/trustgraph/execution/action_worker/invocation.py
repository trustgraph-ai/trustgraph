
import json
import logging

from ... schema import ActionResponse

logger = logging.getLogger(__name__)


DEFAULT_RAG_TIMEOUT = 300


class Invocation:

    def __init__(
        self, run_id, step_id, user_context,
        input_ports, output_ports, sender, flow,
        parent_uri="", explain_text_limit=1000,
        rag_timeout=DEFAULT_RAG_TIMEOUT,
    ):
        self.run_id = run_id
        self.step_id = step_id
        self.user_context = user_context
        self.parent_uri = parent_uri
        self.explain_text_limit = explain_text_limit
        self.rag_timeout = rag_timeout
        self.flow = flow

        self._input_ports = input_ports
        self._output_ports = output_ports
        self._sender = sender

        self._input_finals = {}
        self._output_closed = {}
        self._inputs_complete = False
        self.state = {}

    def _mark_input(self, port, is_final):
        if is_final:
            self._input_finals[port] = True

    def _mark_inputs_complete(self):
        self._inputs_complete = True

    @property
    def inputs_complete(self):
        return self._inputs_complete

    def input_final(self, port):
        return self._input_finals.get(port, False)

    async def send(self, port, artifact, is_final=False):
        port_decl = self._output_ports.get(port)
        if port_decl is None:
            raise ValueError(f"Unknown output port: {port}")

        if is_final:
            self._output_closed[port] = True

        wrapped = {}
        if artifact is not None:
            artifact_type = port_decl["artifact-type"]
            wrapped[port] = {
                "artifact-type": artifact_type,
                "artifact": artifact,
            }

        response = ActionResponse(
            run_id=self.run_id,
            step_id=self.step_id,
            artifacts=json.dumps(wrapped) if wrapped else "",
            is_final=self.all_outputs_closed,
        )
        await self._sender(response)

    async def send_explain(self, detail):
        artifact = {"signal": "explain"}
        artifact.update(detail)
        wrapped = {
            "explain": {
                "artifact-type": "ExplainArtifact",
                "artifact": artifact,
            },
        }
        response = ActionResponse(
            run_id=self.run_id,
            step_id=self.step_id,
            artifacts=json.dumps(wrapped),
            is_final=False,
        )
        await self._sender(response)

    async def send_progress(self, signal, count=1):
        wrapped = {
            "explain": {
                "artifact-type": "ExplainArtifact",
                "artifact": {"signal": signal, "count": count},
            },
        }
        response = ActionResponse(
            run_id=self.run_id,
            step_id=self.step_id,
            artifacts=json.dumps(wrapped),
            is_final=False,
        )
        await self._sender(response)

    async def close(self, port=None):
        if port is None:
            for name in self._output_ports:
                if not self._output_closed.get(name):
                    await self.send(name, None, is_final=True)
        else:
            if not self._output_closed.get(port):
                await self.send(port, None, is_final=True)

    @property
    def all_outputs_closed(self):
        return all(
            self._output_closed.get(name, False)
            for name in self._output_ports
        )
