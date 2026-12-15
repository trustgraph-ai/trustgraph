"""
Unit tests for RequestResponseClient close() and _response_loop() error handling.

Verifies that:
- close() handles both asyncio.Future and asyncio.Queue waiters without raising
  AttributeError, clears pending waiters, and still closes the producer.
- Unexpected errors in _response_loop() unblock all pending Future and Queue
  waiters with the exception instead of stranding callers until timeout.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from trustgraph.base.request_response_client import RequestResponseClient


def _make_message(request_id, value):
    msg = MagicMock()
    msg.properties.return_value = {"id": request_id}
    msg.value.return_value = value
    return msg


async def _make_client(receive_impl):
    """Create a RequestResponseClient wired to mock producer/consumer."""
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

    client = await RequestResponseClient.create(
        backend=backend,
        request_topic="req-topic",
        response_topic="resp-topic",
        request_schema=object,
        response_schema=object,
        default_timeout=30,
    )
    return client, producer, consumer


async def _run(coro, timeout=2):
    """Await coro, failing the test if it hangs."""
    task = asyncio.ensure_future(coro)
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done:
        task.cancel()
        try:
            await task
        except BaseException:
            pass
        pytest.fail("caller hung waiting for response")
    return task.result()


class TestRequestResponseClientClose:

    async def test_close_with_active_stream_does_not_crash_and_closes_producer(self):
        block = asyncio.Event()

        async def never_receive():
            await block.wait()

        client, producer, consumer = await _make_client(never_receive)

        async def consume_stream():
            async for _ in client.request_stream("req", timeout=30):
                pass

        stream_task = asyncio.create_task(consume_stream())
        # Wait until request_stream has registered its Queue in client.pending
        while not client.pending:
            await asyncio.sleep(0)

        await _run(client.close())

        assert client.pending == {}
        consumer.close.assert_awaited_once()
        producer.close.assert_awaited_once()

        with pytest.raises(asyncio.CancelledError):
            await _run(stream_task)

    async def test_close_unblocks_mixed_future_and_queue_waiters(self):
        block = asyncio.Event()

        async def never_receive():
            await block.wait()

        client, producer, _ = await _make_client(never_receive)

        req_task = asyncio.create_task(client.request("req-1", timeout=30))

        async def consume_stream():
            async for _ in client.request_stream("req-2", timeout=30):
                pass

        stream_task = asyncio.create_task(consume_stream())
        while len(client.pending) < 2:
            await asyncio.sleep(0)

        await _run(client.close())

        assert client.pending == {}
        producer.close.assert_awaited_once()

        with pytest.raises(asyncio.CancelledError):
            await _run(req_task)
        with pytest.raises(asyncio.CancelledError):
            await _run(stream_task)


class TestRequestResponseClientResponseLoopErrors:

    async def test_response_loop_error_fails_pending_future_and_queue(self):
        trigger = asyncio.Event()

        async def fail_on_trigger():
            await trigger.wait()
            raise RuntimeError("broker disconnected")

        client, _, _ = await _make_client(fail_on_trigger)

        req_task = asyncio.create_task(client.request("req-1", timeout=30))

        async def consume_stream():
            async for _ in client.request_stream("req-2", timeout=30):
                pass

        stream_task = asyncio.create_task(consume_stream())
        while len(client.pending) < 2:
            await asyncio.sleep(0)

        trigger.set()

        with pytest.raises(RuntimeError, match="broker disconnected"):
            await _run(req_task)
        with pytest.raises(RuntimeError, match="broker disconnected"):
            await _run(stream_task)

        assert client.pending == {}
        await client.close()

    async def test_response_loop_error_after_partial_stream_raises(self):
        sent_id = asyncio.Future()
        fail_now = asyncio.Event()
        calls = 0

        async def deliver_one_then_fail():
            nonlocal calls
            calls += 1
            if calls == 1:
                req_id = await sent_id
                return _make_message(req_id, "chunk-1")
            await fail_now.wait()
            raise RuntimeError("connection reset")

        client, producer, _ = await _make_client(deliver_one_then_fail)

        async def capture_send(msg, props):
            if not sent_id.done():
                sent_id.set_result(props["id"])

        producer.send = AsyncMock(side_effect=capture_send)

        seen = []

        async def consume():
            async for item in client.request_stream("req", timeout=30):
                seen.append(item)
                fail_now.set()

        with pytest.raises(RuntimeError, match="connection reset"):
            await _run(consume())

        assert seen == ["chunk-1"]
        assert client.pending == {}
        await client.close()

    async def test_request_and_stream_happy_path(self):
        incoming = asyncio.Queue()

        async def receive_from_queue():
            return await incoming.get()

        client, producer, _ = await _make_client(receive_from_queue)

        async def reply_on_send(msg, props):
            req_id = props["id"]
            if msg == "single":
                await incoming.put(_make_message(req_id, "ok"))
            else:
                await incoming.put(_make_message(req_id, "part-1"))
                await incoming.put(_make_message(req_id, "part-2"))

        producer.send = AsyncMock(side_effect=reply_on_send)

        result = await _run(client.request("single", timeout=5))
        assert result == "ok"

        chunks = []
        async for chunk in client.request_stream("stream", timeout=5):
            chunks.append(chunk)
            if len(chunks) == 2:
                break

        assert chunks == ["part-1", "part-2"]
        await client.close()
