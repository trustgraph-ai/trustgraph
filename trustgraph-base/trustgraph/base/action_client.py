
import asyncio
import json
import uuid

from . request_response_spec import RequestResponseSpec
from .. schema import ActionRequest, ActionResponse


class ActionSession:

    def __init__(self, client, session_id, queue):
        self._client = client
        self._session_id = session_id
        self._queue = queue

    async def send_input(
        self, run_id, step_id, capability, port, artifact,
        is_final, user_context=None, artifact_type=None,
        parent_uri="",
    ):
        inputs = ""
        if artifact is not None:
            entry = {"artifact": artifact}
            if artifact_type:
                entry["artifact-type"] = artifact_type
            inputs = json.dumps(entry)

        await self._client.producer.send(
            ActionRequest(
                run_id=run_id,
                step_id=step_id,
                capability=capability,
                port=port,
                inputs=inputs,
                is_final=is_final,
                user_context=user_context,
                parent_uri=parent_uri,
            ),
            properties={"id": self._session_id},
        )

    async def send_inputs_complete(
        self, run_id, step_id, capability,
    ):
        await self._client.producer.send(
            ActionRequest(
                run_id=run_id,
                step_id=step_id,
                capability=capability,
                inputs_complete=True,
            ),
            properties={"id": self._session_id},
        )

    async def receive(self, timeout=300):
        while True:
            resp = await asyncio.wait_for(
                self._queue.get(), timeout=timeout,
            )
            if isinstance(resp, BaseException):
                raise resp
            yield resp
            if resp.is_final:
                break

    def close(self):
        self._client.pending.pop(self._session_id, None)


class ActionClient:

    async def execute(
        self, run_id, step_id, capability, inputs,
        user_context=None, timeout=300,
    ):

        resp = await self.request(
            ActionRequest(
                run_id=run_id,
                step_id=step_id,
                capability=capability,
                inputs=inputs,
                user_context=user_context,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp

    async def open_session(self):
        session_id = str(uuid.uuid4())
        q = asyncio.Queue()
        self._rr_client.pending[session_id] = q
        return ActionSession(self._rr_client, session_id, q)


class ActionClientSpec(RequestResponseSpec):
    def __init__(
            self, request_name, response_name, optional=False,
    ):
        super(ActionClientSpec, self).__init__(
            request_name=request_name,
            request_schema=ActionRequest,
            response_name=response_name,
            response_schema=ActionResponse,
            impl=ActionClient,
            optional=optional,
        )
