"""
Tests that AsyncSocketClient._reader hands every pending request an error when
the reader stops, so a consumer awaiting the queue fails instead of hanging.

Each wait is bounded by HANG_TIMEOUT, so a hang fails the test rather than
looking like a propagated error.
"""

import asyncio
import json

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from trustgraph.api.async_socket_client import AsyncSocketClient
from trustgraph.api.exceptions import TrustGraphException

HANG_TIMEOUT = 2.0


class FakeSocket:
    """Async-iterable stand-in for a websocket connection.

    Yields ``messages``, waits for ``gate`` when one is given, then raises
    ``raises`` or ends the stream cleanly.
    """

    def __init__(self, messages=None, raises=None, gate=None):
        self._messages = list(messages or [])
        self._raises = raises
        self._gate = gate
        self.sent = []

    async def send(self, message):
        self.sent.append(message)

    async def __aiter__(self):
        for message in self._messages:
            yield message
        if self._gate is not None:
            await self._gate.wait()
        if self._raises is not None:
            raise self._raises


def _make_client(socket):
    client = object.__new__(AsyncSocketClient)
    client._socket = socket
    client._pending = {}
    client._connected = True
    client._request_counter = 0
    client.workspace = "default"
    return client


def _closed():
    return ConnectionClosedError(Close(1006, "abnormal"), None)


async def _drain_once(queue):
    return await asyncio.wait_for(queue.get(), HANG_TIMEOUT)


class TestReaderDrainsPendingQueues:

    async def test_connection_closed_notifies_pending(self):
        client = _make_client(FakeSocket(raises=_closed()))
        queue = asyncio.Queue()
        client._pending["req-1"] = queue

        await asyncio.wait_for(client._reader(), HANG_TIMEOUT)

        response = await _drain_once(queue)
        assert response["error"]["type"] == "connection-closed"

    async def test_clean_close_notifies_pending(self):
        client = _make_client(FakeSocket())
        queue = asyncio.Queue()
        client._pending["req-1"] = queue

        await asyncio.wait_for(client._reader(), HANG_TIMEOUT)

        response = await _drain_once(queue)
        assert response["error"]["type"] == "connection-closed"

    async def test_other_exception_notifies_pending(self):
        client = _make_client(FakeSocket(raises=RuntimeError("socket blew up")))
        queue = asyncio.Queue()
        client._pending["req-1"] = queue

        await asyncio.wait_for(client._reader(), HANG_TIMEOUT)

        response = await _drain_once(queue)
        assert response["error"]["type"] == "client-error"
        assert "socket blew up" in response["error"]["message"]

    async def test_every_pending_request_is_notified(self):
        client = _make_client(FakeSocket(raises=_closed()))
        queues = {}
        for request_id in ("req-1", "req-2", "req-3"):
            queues[request_id] = asyncio.Queue()
            client._pending[request_id] = queues[request_id]

        await asyncio.wait_for(client._reader(), HANG_TIMEOUT)

        for queue in queues.values():
            response = await _drain_once(queue)
            assert response["error"]["type"] == "connection-closed"

    async def test_reader_marks_client_disconnected(self):
        client = _make_client(FakeSocket(raises=_closed()))

        await asyncio.wait_for(client._reader(), HANG_TIMEOUT)

        assert client._connected is False

    async def test_routed_responses_still_reach_their_queue(self):
        message = json.dumps({"id": "req-1", "response": {"value": 42}})
        client = _make_client(FakeSocket(messages=[message]))
        queue = asyncio.Queue()
        client._pending["req-1"] = queue

        await asyncio.wait_for(client._reader(), HANG_TIMEOUT)

        response = await _drain_once(queue)
        assert response["response"] == {"value": 42}


class TestConsumersRaiseOnClose:

    async def _run_until_registered(self, client, consumer):
        """Start the consumer, let it register, then drop the connection."""
        gate = client._socket._gate
        reader = asyncio.create_task(client._reader())
        task = asyncio.create_task(consumer())
        while not client._pending:
            await asyncio.sleep(0)
        gate.set()
        try:
            return await task
        finally:
            await reader

    async def test_send_request_raises_instead_of_hanging(self):
        gate = asyncio.Event()
        client = _make_client(FakeSocket(raises=_closed(), gate=gate))

        async def consumer():
            return await client._send_request("text-completion", None, {})

        with pytest.raises(TrustGraphException, match="Connection closed"):
            await asyncio.wait_for(
                self._run_until_registered(client, consumer), HANG_TIMEOUT,
            )

    async def test_streaming_request_raises_instead_of_hanging(self):
        gate = asyncio.Event()
        client = _make_client(FakeSocket(raises=_closed(), gate=gate))

        async def consumer():
            async for _ in client._send_request_streaming("graph-rag", None, {}):
                pass

        with pytest.raises(TrustGraphException, match="Connection closed"):
            await asyncio.wait_for(
                self._run_until_registered(client, consumer), HANG_TIMEOUT,
            )
