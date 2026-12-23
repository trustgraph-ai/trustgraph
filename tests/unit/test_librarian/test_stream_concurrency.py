import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

import pytest

from trustgraph.base.async_rabbitmq_backend import AsyncRabbitMQBackend
from trustgraph.base.receiver_pool import ReceiverPool
from trustgraph.librarian.service import Processor
from trustgraph.schema import DocumentMetadata, LibrarianRequest, LibrarianResponse

pytestmark = pytest.mark.asyncio
TOPIC = "request:tg:librarian:ws"


class Consumer:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.received = defaultdict(asyncio.Event)
        self.events = []
        self.gates = defaultdict(asyncio.Event)
        self.close = AsyncMock()

    async def receive(self):
        msg = await self.incoming.get()
        self.received[msg.key].set()
        return msg

    def submit(self, key, operation="stream-document", *, headers=True):
        msg = Mock()
        msg.key = key
        msg.properties.return_value = {"id": key} if headers else {}
        if operation is None:
            msg.value.side_effect = ValueError("malformed")
        else:
            msg.value.return_value = LibrarianRequest(
                operation=operation, document_id=key,
                document_metadata=DocumentMetadata(id=key, kind="text/plain"),
            )
        self.incoming.put_nowait(msg)

    async def acknowledge(self, msg):
        self.events.append(("ack", msg.properties()["id"]))

    async def negative_acknowledge(self, msg):
        self.events.append(("nack", msg.key))

    async def wait_for(self, event, key):
        async def poll():
            while (event, key) not in self.events:
                await asyncio.sleep(0)

        await asyncio.wait_for(poll(), timeout=2)

    async def handle(self, request, workspace):
        key = request.document_id
        self.events.append(("start", key))
        await self.gates[key].wait()
        self.events.append(("done", key))
        return LibrarianResponse(content=b"chunk")

    async def stream(self, request, workspace):
        yield await self.handle(request, workspace)


@asynccontextmanager
async def workspace(concurrency=2, rabbit=True):
    consumer = Consumer()
    backend = AsyncMock(spec=AsyncRabbitMQBackend) if rabbit else AsyncMock()
    consumer.collection = Consumer()
    backend.create_consumer.side_effect = [consumer, consumer.collection]
    librarian = Mock(stream_document=consumer.stream, add_document=consumer.handle)
    with patch("trustgraph.base.async_processor.get_async_pubsub", return_value=backend), \
         patch("trustgraph.librarian.service.Librarian", return_value=librarian):
        processor = Processor(id="test", taskgroup=None, concurrency=concurrency)
    processor.sender_pool = AsyncMock()
    consumer.pool = processor.receiver_pool
    await processor.receiver_pool.start()
    try:
        await processor.on_workspace_created("ws")
        yield consumer, backend.create_consumer.await_args_list
    finally:
        for gate in consumer.gates.values():
            gate.set()
        await processor.receiver_pool.stop()


@pytest.mark.parametrize("workers,rabbit,expected", [(4, True, 4), (1, True, 1), (4, False, 1)])
async def test_only_rabbit_librarian_requests_opt_in(workers, rabbit, expected):
    async with workspace(workers, rabbit) as (_, calls):
        lib, collection = calls
        assert lib.kwargs["topic"] == TOPIC
        assert lib.kwargs.get("prefetch_count", 1) == expected
        assert "prefetch_count" not in collection.kwargs
        assert all("overlap_predicate" not in call.kwargs for call in calls)


@pytest.mark.parametrize("options,expected", [({}, 1), ({"prefetch_count": 4}, 4)])
async def test_qos_is_set_before_subscribing(options, expected):
    backend = AsyncRabbitMQBackend()
    connection = AsyncMock()
    channel = connection.channel.return_value
    queue = channel.declare_queue.return_value
    events = []
    channel.set_qos.side_effect = lambda prefetch_count: events.append(prefetch_count)
    queue.consume.side_effect = lambda callback: events.append("consume")
    with patch.object(backend, "_ensure_connection", return_value=connection):
        await backend.create_consumer(TOPIC, "test", LibrarianRequest, **options)
    assert events == [expected, "consume"]


@pytest.mark.parametrize("count", [0, -1])
async def test_reject_unbounded_or_invalid_prefetch(count):
    backend = AsyncRabbitMQBackend()
    with patch.object(backend, "_ensure_connection") as connect:
        with pytest.raises(ValueError, match="prefetch_count"):
            await backend.create_consumer(
                TOPIC, "test", LibrarianRequest, prefetch_count=count,
            )
        connect.assert_not_called()


async def test_streams_overlap_up_to_worker_limit_and_ack_after_completion():
    async with workspace() as (consumer, _):
        for key in "abc":
            consumer.submit(key)
        await consumer.wait_for("start", "b")
        assert consumer.events == [("start", "a"), ("start", "b")]
        consumer.gates["b"].set()
        await consumer.wait_for("start", "c")
        await consumer.wait_for("ack", "b")
        assert consumer.events.index(("done", "b")) < consumer.events.index(("start", "c"))
        assert consumer.events.index(("done", "b")) < consumer.events.index(("ack", "b"))
        assert ("ack", "a") not in consumer.events
        for key in "ac":
            consumer.gates[key].set()
            await consumer.wait_for("ack", key)


async def test_write_waits_for_all_reads_and_blocks_following_reads():
    async with workspace(4) as (consumer, _):
        consumer.submit("a")
        consumer.submit("b")
        consumer.submit("w", "add-document")
        consumer.submit("c")
        await consumer.wait_for("start", "b")
        for key in "bawc":
            await consumer.wait_for("start", key)
            consumer.gates[key].set()
            await consumer.wait_for("ack", key)
        assert consumer.events == [
            ("start", "a"), ("start", "b"),
            ("done", "b"), ("ack", "b"), ("done", "a"), ("ack", "a"),
            ("start", "w"), ("done", "w"), ("ack", "w"),
            ("start", "c"), ("done", "c"), ("ack", "c"),
        ]


async def test_unknown_and_malformed_requests_are_exclusive_and_receiver_survives():
    async with workspace() as (consumer, _):
        consumer.submit("a")
        consumer.submit("unknown", "unknown")
        consumer.submit("bad", None)
        consumer.submit("b")
        await consumer.wait_for("start", "a")
        consumer.gates["a"].set()
        await consumer.wait_for("start", "b")
        consumer.gates["b"].set()
        await consumer.wait_for("ack", "b")
        assert consumer.events == [
            ("start", "a"), ("done", "a"), ("ack", "a"),
            ("ack", "unknown"), ("nack", "bad"),
            ("start", "b"), ("done", "b"), ("ack", "b"),
        ]


async def test_ordinary_subscription_still_dispatches_in_parallel():
    async with workspace(rabbit=False) as (consumer, _):
        for key in "ab":
            consumer.submit(key, "add-document")
        await consumer.wait_for("start", "b")
        assert consumer.events == [("start", "a"), ("start", "b")]


@pytest.mark.parametrize("fail", [False, True])
async def test_unregister_during_work_keeps_worker_available(fail):
    first, second = Consumer(), Consumer()
    backend = AsyncMock()
    backend.create_consumer.side_effect = [first, second]
    pool = ReceiverPool(backend, concurrency=1)

    async def handle(msg):
        await first.handle(msg.value(), "ws")
        if fail:
            raise ValueError("handler failed")

    await pool.start()
    try:
        reg = await pool.add_consumer(TOPIC, "test", LibrarianRequest, handle)
        await pool.add_consumer("other", "test", LibrarianRequest, AsyncMock())
        first.submit("a")
        await first.wait_for("start", "a")
        await reg.unregister()
        second.submit("b")
        first.gates["a"].set()
        await second.wait_for("ack", "b")
        assert first.events == [("start", "a"), ("done", "a")]
    finally:
        first.gates["a"].set()
        await pool.stop(drain_timeout=0.1)


async def test_unregister_skips_queued_work():
    first, second = Consumer(), Consumer()
    backend = AsyncMock()
    backend.create_consumer.side_effect = [first, second]
    pool = ReceiverPool(backend, concurrency=1)
    queued = asyncio.Event()

    async def receive():
        if first.incoming.empty():
            queued.set()
        return await first.incoming.get()

    first.receive = receive

    async def handle(msg):
        await first.handle(msg.value(), "ws")

    await pool.start()
    try:
        reg = await pool.add_consumer(TOPIC, "test", LibrarianRequest, handle)
        await pool.add_consumer("other", "test", LibrarianRequest, AsyncMock())
        first.submit("a")
        first.submit("queued")
        first.gates["queued"].set()
        await first.wait_for("start", "a")
        await asyncio.wait_for(queued.wait(), timeout=2)
        await reg.unregister()
        second.submit("b")
        first.gates["a"].set()
        await second.wait_for("ack", "b")
        assert first.events == [("start", "a"), ("done", "a")]
    finally:
        first.gates["a"].set()
        await pool.stop(drain_timeout=0.1)


async def test_missing_request_id_cannot_bypass_earlier_stream():
    async with workspace(3) as (consumer, _):
        consumer.submit("a")
        consumer.submit("bad", headers=False)
        consumer.submit("b")
        await consumer.wait_for("start", "a")
        await asyncio.wait_for(consumer.received["bad"].wait(), timeout=2)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(consumer.received["b"].wait(), timeout=0.1)
        consumer.gates["a"].set()
        await consumer.wait_for("start", "b")
        assert consumer.events == [
            ("start", "a"), ("done", "a"), ("ack", "a"),
            ("nack", "bad"), ("start", "b"),
        ]


@pytest.mark.parametrize("second", ["add-document", "stream-document"])
async def test_stop_leaves_no_pending_delivery_or_ack(second):
    before = asyncio.all_tasks()
    async with workspace() as (consumer, _):
        consumer.submit("a")
        consumer.submit("b", second)
        await consumer.wait_for("start", "a")
        await asyncio.wait_for(consumer.received["b"].wait(), timeout=2)
        if second == "stream-document":
            await consumer.wait_for("start", "b")

        # Complete a read while shutting down a workspace with a slow close.
        receiver = consumer.pool.registrations[0].receiver_task

        async def slow_close():
            consumer.gates["a"].set()
            await consumer.wait_for("done", "a")
            await asyncio.wait({receiver}, timeout=2)

        consumer.collection.close.side_effect = slow_close
        await consumer.pool.stop(drain_timeout=0.1)
        if second == "add-document":
            assert ("start", "b") not in consumer.events
        assert not asyncio.all_tasks() - before
