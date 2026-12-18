
import json
import logging
import time

from ... base.serialization import dataclass_to_dict
from ... schema import ActionResponse, Error
from . common import ActionHandler, HandlerError

logger = logging.getLogger(__name__)


class RemoteActionHandler(ActionHandler):

    def __init__(self, client, capability, inputs=None, outputs=None):
        self._client = client
        self._capability = capability
        self._sessions = {}
        self.inputs = inputs or {}
        self.outputs = outputs or {}

    async def on_input(self, invocation, port, artifact, is_final):
        key = (invocation.run_id, invocation.step_id)

        if key not in self._sessions:
            session = await self._client.open_session()
            self._sessions[key] = session

        session = self._sessions[key]

        user_context = invocation.user_context
        if user_context is not None and not isinstance(user_context, str):
            user_context = json.dumps(dataclass_to_dict(user_context))
        else:
            user_context = user_context or ""

        await session.send_input(
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            capability=self._capability,
            port=port,
            artifact=artifact,
            is_final=is_final,
            user_context=user_context,
            parent_uri=invocation.parent_uri,
        )

    async def on_inputs_complete(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        session = self._sessions.get(key)
        if session is None:
            raise HandlerError(
                f"No session for remote action "
                f"{self._capability}"
            )

        await session.send_inputs_complete(
            run_id=invocation.run_id,
            step_id=invocation.step_id,
            capability=self._capability,
        )

        t0 = time.monotonic()

        try:
            async for resp in session.receive():
                if resp.error:
                    raise HandlerError(resp.error.message)

                action_resp = ActionResponse(
                    run_id=invocation.run_id,
                    step_id=invocation.step_id,
                    artifacts=resp.artifacts,
                    is_final=resp.is_final,
                )
                await invocation._sender(action_resp)

            for port_name in self.outputs:
                invocation._output_closed[port_name] = True

            duration_ms = int((time.monotonic() - t0) * 1000)

            base_uri = (
                invocation.parent_uri
                or f"urn:tg:action:{invocation.run_id}"
                   f":{invocation.step_id}"
            )

            node = {
                "@id": base_uri + "/remote-action",
                "@type": [
                    "http://www.w3.org/ns/prov#Entity",
                    "https://trustgraph.ai/ns/RemoteAction",
                ],
                "http://www.w3.org/2000/01/rdf-schema#label": [
                    {"@value": f"Remote Action: {self._capability}"},
                ],
                "https://trustgraph.ai/ns/durationMs": [
                    {"@value": str(duration_ms)},
                ],
                "https://trustgraph.ai/ns/capability": [
                    {"@value": self._capability},
                ],
                "https://trustgraph.ai/ns/isRemote": [
                    {"@value": "true"},
                ],
            }

            if invocation.parent_uri:
                node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                    {"@id": invocation.parent_uri},
                ]

            await invocation.send(
                "explain", {"graph": [node]}, is_final=True,
            )

        finally:
            session.close()
            self._sessions.pop(key, None)

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        session = self._sessions.pop(key, None)
        if session:
            session.close()
