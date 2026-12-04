
import json
import logging

from .... schema import ActionResponse

logger = logging.getLogger(__name__)


class Invocation:

    def __init__(
        self, run_id, step_id, user_context,
        input_ports, output_ports, sender, flow,
    ):
        self.run_id = run_id
        self.step_id = step_id
        self.user_context = user_context
        self.flow = flow

        self._input_ports = input_ports
        self._output_ports = output_ports
        self._sender = sender

        self._input_finals = {}
        self._output_closed = {}

    def _mark_input(self, port, is_final):
        if is_final:
            self._input_finals[port] = True

    def input_complete(self, port=None):
        if port is not None:
            return self._input_finals.get(port, False)
        for name, decl in self._input_ports.items():
            if decl.get("optional"):
                continue
            if not self._input_finals.get(name, False):
                return False
        return True

    async def send(self, port, artifact, is_final=False):
        port_decl = self._output_ports.get(port)
        if port_decl is None:
            raise ValueError(f"Unknown output port: {port}")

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
            is_final=is_final,
        )
        await self._sender(response)

        if is_final:
            self._output_closed[port] = True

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
