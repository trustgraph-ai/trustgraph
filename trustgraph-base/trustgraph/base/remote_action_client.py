
import asyncio
import json
import logging
import uuid

from .. schema import (
    RemoteActionRequest, RemoteActionResponse, UserContext,
)
from .. base.serialization import dataclass_to_dict
from . request_response_client import RequestResponseClient

logger = logging.getLogger(__name__)


class RemoteActionSession:

    def __init__(self, client, session_id, queue):
        self._client = client
        self._session_id = session_id
        self._queue = queue

    async def send_input(
        self, run_id, step_id, capability, port, artifact,
        is_final, user_context=None, artifact_type=None,
        parent_uri="",
    ):
        params = ""
        if artifact is not None:
            entry = {"artifact": artifact}
            if artifact_type:
                entry["artifact-type"] = artifact_type
            params = json.dumps(entry)

        await self._client.producer.send(
            RemoteActionRequest(
                run_id=run_id,
                step_id=step_id,
                capability=capability,
                port=port,
                params=params,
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
            RemoteActionRequest(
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


class RemoteActionClient:

    def __init__(self, backend, request_topic, response_topic):
        self._backend = backend
        self._request_topic = request_topic
        self._response_topic = response_topic
        self._client = None

    async def _ensure_client(self):
        if self._client is None:
            self._client = await RequestResponseClient.create(
                backend=self._backend,
                request_topic=self._request_topic,
                response_topic=self._response_topic,
                request_schema=RemoteActionRequest,
                response_schema=RemoteActionResponse,
            )
        return self._client

    async def open_session(self):
        client = await self._ensure_client()
        session_id = str(uuid.uuid4())
        q = asyncio.Queue()
        client.pending[session_id] = q
        return RemoteActionSession(client, session_id, q)

    async def close(self):
        if self._client:
            await self._client.close()
            self._client = None
