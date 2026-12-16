"""
Unit tests for queued exception handling in ActionSession.receive() and
RemoteActionSession.receive().

Verifies that when RequestResponseClient._fail_pending() or close() enqueues
a BaseException (e.g. RuntimeError or asyncio.CancelledError) onto a session
queue registered in client.pending, receive() re-raises it instead of yielding
the exception object and crashing on resp.is_final.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from trustgraph.base.action_client import ActionSession
from trustgraph.base.remote_action_client import RemoteActionSession
from trustgraph.base.request_response_client import RequestResponseClient


async def _make_rr_client(receive_impl):
    producer = MagicMock()
    producer.send = AsyncMock()
    producer.close = AsyncMock()

    consumer = MagicMock()
    consumer.receive = AsyncMock(side_effect=receive_impl)
    consumer.acknowledge = AsyncMock()
    consumer.close = AsyncMock()

    backend = MagicMock()
    backend.create_producer = AsyncMock(return_value=producer)
    backend.create_consumer = AsyncMock(return_value=consumer)

    return await RequestResponseClient.create(
        backend=backend,
        request_topic="req-topic",
        response_topic="resp-topic",
        request_schema=object,
        response_schema=object,
        default_timeout=30,
    )


@pytest.mark.parametrize(
    "session_cls",
    [ActionSession, RemoteActionSession],
    ids=["ActionSession", "RemoteActionSession"],
)
class TestActionSessionReceive:

    @pytest.mark.asyncio
    async def test_receive_normal_flow(self, session_cls):
        q = asyncio.Queue()
        client = SimpleNamespace(pending={"sess-1": q})
        session = session_cls(client, "sess-1", q)

        resp1 = SimpleNamespace(is_final=False, artifacts='{"chunk": 1}')
        resp2 = SimpleNamespace(is_final=True, artifacts='{"chunk": 2}')
        await q.put(resp1)
        await q.put(resp2)

        received = []
        async for resp in session.receive(timeout=1):
            received.append(resp)

        assert received == [resp1, resp2]

    @pytest.mark.asyncio
    async def test_receive_raises_queued_runtime_error(self, session_cls):
        q = asyncio.Queue()
        client = SimpleNamespace(pending={"sess-1": q})
        session = session_cls(client, "sess-1", q)

        q.put_nowait(RuntimeError("broker disconnected"))

        with pytest.raises(RuntimeError, match="broker disconnected"):
            async for _ in session.receive(timeout=1):
                pytest.fail("exception should be raised, not yielded")

    @pytest.mark.asyncio
    async def test_receive_raises_queued_cancelled_error(self, session_cls):
        q = asyncio.Queue()
        client = SimpleNamespace(pending={"sess-1": q})
        session = session_cls(client, "sess-1", q)

        q.put_nowait(asyncio.CancelledError("RequestResponseClient closed"))

        with pytest.raises(asyncio.CancelledError):
            async for _ in session.receive(timeout=1):
                pytest.fail("CancelledError should be raised, not yielded")

    @pytest.mark.asyncio
    async def test_receive_yields_partial_then_raises_queued_exception(
        self, session_cls,
    ):
        q = asyncio.Queue()
        client = SimpleNamespace(pending={"sess-1": q})
        session = session_cls(client, "sess-1", q)

        resp1 = SimpleNamespace(is_final=False, artifacts='{"chunk": 1}')
        await q.put(resp1)
        q.put_nowait(RuntimeError("connection reset"))

        seen = []
        with pytest.raises(RuntimeError, match="connection reset"):
            async for resp in session.receive(timeout=1):
                seen.append(resp)

        assert seen == [resp1]

    @pytest.mark.asyncio
    async def test_rr_client_close_unblocks_session_with_cancelled_error(
        self, session_cls,
    ):
        block = asyncio.Event()

        async def never_receive():
            await block.wait()

        rr_client = await _make_rr_client(never_receive)
        q = asyncio.Queue()
        rr_client.pending["sess-1"] = q
        session = session_cls(rr_client, "sess-1", q)

        async def consume():
            async for _ in session.receive(timeout=5):
                pytest.fail("should not yield on client close")

        task = asyncio.create_task(consume())
        await asyncio.sleep(0)

        await rr_client.close()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

    @pytest.mark.asyncio
    async def test_rr_client_fail_pending_unblocks_session_with_runtime_error(
        self, session_cls,
    ):
        trigger = asyncio.Event()

        async def fail_on_trigger():
            await trigger.wait()
            raise RuntimeError("response loop died")

        rr_client = await _make_rr_client(fail_on_trigger)
        q = asyncio.Queue()
        rr_client.pending["sess-1"] = q
        session = session_cls(rr_client, "sess-1", q)

        async def consume():
            async for _ in session.receive(timeout=5):
                pytest.fail("should not yield on response loop error")

        task = asyncio.create_task(consume())
        await asyncio.sleep(0)

        trigger.set()

        with pytest.raises(RuntimeError, match="response loop died"):
            await asyncio.wait_for(task, timeout=2)

        await rr_client.close()
