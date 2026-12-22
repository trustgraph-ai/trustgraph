"""
Unit and regression tests for trustgraph.base.sender_pool.SenderPool.
"""

import asyncio
import logging
import time
from contextlib import suppress
from unittest.mock import MagicMock

import pytest

from trustgraph.base.receiver_pool import ReceiverPool
from trustgraph.base.sender_pool import SenderPool


class FakeBackendProducer:
    """In-memory async producer recording sent items and close lifecycle."""

    def __init__(self, send_delay: float = 0.0, fail_predicate=None):
        self.send_delay = send_delay
        self.fail_predicate = fail_predicate
        self.sent: list[tuple] = []
        self.events: list[str] = []
        self.closed = False

    async def send(self, message, properties=None):
        self.events.append(f"send_start:{message}")
        if self.send_delay > 0:
            await asyncio.sleep(self.send_delay)
        if self.fail_predicate and self.fail_predicate(message):
            self.events.append(f"send_error:{message}")
            raise RuntimeError(f"boom:{message}")
        self.sent.append((message, dict(properties or {})))
        self.events.append(f"send_done:{message}")

    async def close(self):
        self.events.append("close")
        self.closed = True


class FakeBackend:
    """Minimal AsyncPubSubBackend stub returning FakeBackendProducer instances."""

    def __init__(self, producer_factory=None):
        self.producer_factory = producer_factory or (lambda topic: FakeBackendProducer())
        self.producers: dict[str, FakeBackendProducer] = {}

    async def create_producer(self, topic: str, schema: type, **options):
        prod = self.producer_factory(topic)
        self.producers[topic] = prod
        return prod


@pytest.mark.asyncio
async def test_single_handle_preserves_fifo_order():
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        handle = await pool.add_producer(topic="response:tg:fifo", schema=dict)
        for i in range(10):
            await handle.send(f"msg-{i}", properties={"id": str(i)}, wait=(i == 9))

        prod = backend.producers["response:tg:fifo"]
        assert prod.sent == [(f"msg-{i}", {"id": str(i)}) for i in range(10)]
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_multiple_handles_deliver_all_messages_in_per_handle_fifo():
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        h1 = await pool.add_producer(topic="response:tg:a", schema=dict)
        h2 = await pool.add_producer(topic="response:tg:b", schema=dict)

        for i in range(5):
            await h1.send(f"a-{i}", properties={"seq": i})
            await h2.send(f"b-{i}", properties={"seq": i})

        await h1.send("a-end", properties={"seq": 5}, wait=True)
        await h2.send("b-end", properties={"seq": 5}, wait=True)

        assert [m for m, _ in backend.producers["response:tg:a"].sent] == [
            "a-0", "a-1", "a-2", "a-3", "a-4", "a-end",
        ]
        assert [m for m, _ in backend.producers["response:tg:b"].sent] == [
            "b-0", "b-1", "b-2", "b-3", "b-4", "b-end",
        ]
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_wait_true_propagates_backend_exception_and_recovers():
    backend = FakeBackend(
        producer_factory=lambda _t: FakeBackendProducer(
            fail_predicate=lambda m: m == "bad",
        )
    )
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        handle = await pool.add_producer(topic="response:tg:err", schema=dict)

        with pytest.raises(RuntimeError, match="boom:bad"):
            await handle.send("bad", wait=True)

        await handle.send("good", wait=True)
        assert [m for m, _ in backend.producers["response:tg:err"].sent] == ["good"]
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_remove_producer_drains_in_flight_send_before_close():
    backend = FakeBackend(
        producer_factory=lambda _t: FakeBackendProducer(send_delay=0.015),
    )
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        handle = await pool.add_producer(topic="response:tg:drain-one", schema=dict)
        await handle.send("final-msg")
        await handle.unregister()

        prod = backend.producers["response:tg:drain-one"]
        assert prod.closed is True
        assert prod.sent == [("final-msg", {})]
        assert prod.events.index("send_done:final-msg") < prod.events.index("close")
        assert handle not in pool.handles
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_stop_drains_queued_messages_before_closing_producers():
    backend = FakeBackend(
        producer_factory=lambda _t: FakeBackendProducer(send_delay=0.005),
    )
    pool = SenderPool(backend=backend)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:stop-drain", schema=dict)
    for i in range(4):
        await handle.send(f"m-{i}")

    await pool.stop(drain_timeout=2.0)

    prod = backend.producers["response:tg:stop-drain"]
    assert prod.closed is True
    assert [m for m, _ in prod.sent] == ["m-0", "m-1", "m-2", "m-3"]


@pytest.mark.asyncio
async def test_metrics_incremented_on_send():
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        handle = await pool.add_producer(topic="response:tg:metrics", schema=dict)
        handle.metrics = MagicMock()
        await handle.send("hello", wait=True)
        handle.metrics.inc.assert_called_once()
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_idle_to_active_dispatch_has_no_polling_delay():
    """
    Regression check: sequential request/response sends where the queue
    empties between messages must wake _sender_loop immediately rather than
    waiting on a 10ms polling sleep per message.
    """
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        handle = await pool.add_producer(topic="response:tg:latency", schema=dict)
        # Let _sender_loop enter idle state
        await asyncio.sleep(0.015)

        t0 = time.perf_counter()
        for i in range(20):
            await handle.send(f"seq-{i}", properties={"id": str(i)}, wait=True)
            # Yield so _sender_loop returns to idle between consecutive messages
            await asyncio.sleep(0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert len(backend.producers["response:tg:latency"].sent) == 20
        assert elapsed_ms < 50.0, (
            f"20 idle-to-active sends took {elapsed_ms:.2f}ms (expected < 50ms; "
            f"10ms polling sleep causes >200ms)"
        )
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_first_send_after_adding_producer_wakes_immediately():
    """
    Regression check: adding the first producer to a started SenderPool must
    not wait on a 100ms no-handles polling sleep before dispatching.
    """
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        # Let _sender_loop observe empty handles list
        await asyncio.sleep(0.015)

        handle = await pool.add_producer(topic="response:tg:first", schema=dict)
        t0 = time.perf_counter()
        await handle.send("first-msg", wait=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert backend.producers["response:tg:first"].sent == [("first-msg", {})]
        assert elapsed_ms < 30.0, (
            f"First send after add_producer took {elapsed_ms:.2f}ms "
            f"(expected < 30ms; 100ms empty-handles sleep causes ~85-100ms)"
        )
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_stop_timeout_cancels_hung_send_and_closes_producers(caplog):
    started = asyncio.Event()

    class HungBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            started.set()
            await asyncio.sleep(10.0)

    backend = FakeBackend(producer_factory=lambda _t: HungBackendProducer())
    pool = SenderPool(backend=backend)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:hung", schema=dict)
    send_task = asyncio.create_task(handle.send("stuck", wait=True))
    await asyncio.wait_for(started.wait(), timeout=1.0)

    with caplog.at_level(logging.WARNING, logger="trustgraph.base.sender_pool"):
        await pool.stop(drain_timeout=0.05)

    assert "Drain timeout, some messages not sent" in caplog.text
    assert backend.producers["response:tg:hung"].closed is True
    assert pool.handles == []
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send_task, timeout=1.0)


@pytest.mark.asyncio
async def test_remove_producer_when_pool_not_started_does_not_hang():
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    handle = await pool.add_producer(topic="response:tg:unstarted", schema=dict)
    await handle.send("queued-before-start")

    await asyncio.wait_for(pool.remove_producer(handle), timeout=1.0)

    assert backend.producers["response:tg:unstarted"].closed is True
    assert handle not in pool.handles


@pytest.mark.asyncio
async def test_concurrent_add_and_remove_during_active_dispatch():
    backend = FakeBackend(
        producer_factory=lambda _t: FakeBackendProducer(send_delay=0.002),
    )
    pool = SenderPool(backend=backend)
    await pool.start()
    try:
        h1 = await pool.add_producer(topic="response:tg:dyn1", schema=dict)
        h2 = await pool.add_producer(topic="response:tg:dyn2", schema=dict)

        await h1.send("a1")
        await h2.send("b1")
        h3 = await pool.add_producer(topic="response:tg:dyn3", schema=dict)
        await h3.send("c1")
        await h1.unregister()
        await h2.send("b2", wait=True)
        await h3.send("c2", wait=True)

        assert [m for m, _ in backend.producers["response:tg:dyn1"].sent] == ["a1"]
        assert backend.producers["response:tg:dyn1"].closed is True
        assert [m for m, _ in backend.producers["response:tg:dyn2"].sent] == ["b1", "b2"]
        assert [m for m, _ in backend.producers["response:tg:dyn3"].sent] == ["c1", "c2"]
        # Duplicate unregister is safe and does not hang
        await asyncio.wait_for(h1.unregister(), timeout=1.0)
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_send_rejected_while_remove_producer_is_draining():
    started = asyncio.Event()

    class DelayedBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            started.set()
            await super().send(message, properties)

    backend = FakeBackend(
        producer_factory=lambda _t: DelayedBackendProducer(send_delay=0.03),
    )
    pool = SenderPool(backend=backend)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:close-admission", schema=dict)
    await handle.send("in-flight")
    await asyncio.wait_for(started.wait(), timeout=1.0)

    remove_task = asyncio.create_task(handle.unregister())
    await asyncio.sleep(0)

    try:
        with pytest.raises(RuntimeError, match="closing|closed"):
            await handle.send("too-late")
    finally:
        await asyncio.wait_for(remove_task, timeout=1.0)
        await pool.stop()


@pytest.mark.asyncio
async def test_send_rejected_after_unregister():
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:closed", schema=dict)
    await handle.send("final", wait=True)
    await handle.unregister()

    try:
        with pytest.raises(RuntimeError, match="closing|closed"):
            await handle.send("after-close")
        assert handle.send_queue.empty()
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_unregister_wakes_and_rejects_blocked_putter():
    backend = FakeBackend()
    pool = SenderPool(backend=backend, send_queue_size=1)
    handle = await pool.add_producer(topic="response:tg:blocked-unregister", schema=dict)

    await handle.send("first")
    blocked = asyncio.create_task(handle.send("second", wait=True))
    await asyncio.sleep(0)
    assert not blocked.done()

    try:
        await asyncio.wait_for(pool.remove_producer(handle), timeout=1.0)
        with pytest.raises(RuntimeError, match="closing|closed"):
            await asyncio.wait_for(blocked, timeout=1.0)
    finally:
        if not blocked.done():
            blocked.cancel()
            with suppress(asyncio.CancelledError):
                await blocked


@pytest.mark.asyncio
async def test_stop_wakes_and_rejects_blocked_putter():
    started = asyncio.Event()

    class HungBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            started.set()
            await asyncio.sleep(10.0)

    backend = FakeBackend(producer_factory=lambda _t: HungBackendProducer())
    pool = SenderPool(backend=backend, send_queue_size=1)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:blocked-stop", schema=dict)
    await handle.send("in-flight")
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await handle.send("queued")

    blocked = asyncio.create_task(handle.send("late", wait=True))
    await asyncio.sleep(0)
    assert not blocked.done()

    stop_task = asyncio.create_task(pool.stop(drain_timeout=0.05))
    try:
        with pytest.raises(RuntimeError, match="closing|closed"):
            await asyncio.wait_for(blocked, timeout=1.0)
    finally:
        if not blocked.done():
            blocked.cancel()
            with suppress(asyncio.CancelledError):
                await blocked
        await asyncio.wait_for(stop_task, timeout=1.0)

    assert "late" not in [
        message
        for message, _ in backend.producers["response:tg:blocked-stop"].sent
    ]


@pytest.mark.asyncio
async def test_remove_producer_drain_timeout_is_bounded_and_settles_unsent(caplog):
    started = asyncio.Event()

    class HungBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            started.set()
            await asyncio.sleep(10.0)

    backend = FakeBackend(producer_factory=lambda _t: HungBackendProducer())
    pool = SenderPool(backend=backend)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:remove-timeout", schema=dict)
    in_flight = asyncio.create_task(handle.send("stuck", wait=True))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    queued = asyncio.create_task(handle.send("queued", wait=True))
    await asyncio.sleep(0)

    try:
        with caplog.at_level(logging.WARNING, logger="trustgraph.base.sender_pool"):
            await asyncio.wait_for(
                handle.unregister(drain_timeout=0.05), timeout=1.0,
            )

        assert "drain timeout" in caplog.text.lower()
        assert backend.producers["response:tg:remove-timeout"].closed is True
        assert handle not in pool.handles
        for task in (in_flight, queued):
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1.0)
    finally:
        for task in (in_flight, queued):
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await pool.stop(drain_timeout=0.05)


@pytest.mark.asyncio
async def test_unregister_before_start_cancels_queued_wait_true():
    backend = FakeBackend()
    pool = SenderPool(backend=backend)
    handle = await pool.add_producer(topic="response:tg:unstarted-wait", schema=dict)

    send_task = asyncio.create_task(handle.send("queued-before-start", wait=True))
    await asyncio.sleep(0)
    assert not send_task.done()

    try:
        await asyncio.wait_for(pool.remove_producer(handle), timeout=1.0)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(send_task, timeout=1.0)
    finally:
        if not send_task.done():
            send_task.cancel()
            with suppress(asyncio.CancelledError):
                await send_task


@pytest.mark.asyncio
async def test_sender_loop_death_settles_waiters_and_rejects_blocked_putter():
    started = asyncio.Event()

    class HungBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            started.set()
            await asyncio.sleep(10.0)

    backend = FakeBackend(producer_factory=lambda _t: HungBackendProducer())
    pool = SenderPool(backend=backend, send_queue_size=1)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:sender-death", schema=dict)
    in_flight = asyncio.create_task(handle.send("in-flight", wait=True))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    queued = asyncio.create_task(handle.send("queued", wait=True))
    await asyncio.sleep(0)
    blocked = asyncio.create_task(handle.send("blocked", wait=True))
    await asyncio.sleep(0)
    assert not blocked.done()

    try:
        pool.sender_task.cancel()
        with suppress(asyncio.CancelledError):
            await pool.sender_task

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(in_flight, timeout=1.0)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(queued, timeout=1.0)
        with pytest.raises(RuntimeError, match="closing|closed"):
            await asyncio.wait_for(blocked, timeout=1.0)
        with pytest.raises(RuntimeError, match="closing|closed|not running"):
            await handle.send("after-death")
        await asyncio.wait_for(pool.remove_producer(handle), timeout=1.0)
        assert backend.producers["response:tg:sender-death"].closed is True
    finally:
        for task in (in_flight, queued, blocked):
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await pool.stop(drain_timeout=0.05)


@pytest.mark.asyncio
async def test_backend_cancelled_error_does_not_strand_followup_send():
    class CancellingBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            if message == "bad":
                self.events.append(f"send_cancelled:{message}")
                raise asyncio.CancelledError()
            await super().send(message, properties)

    backend = FakeBackend(producer_factory=lambda _t: CancellingBackendProducer())
    pool = SenderPool(backend=backend)
    await pool.start()

    try:
        handle = await pool.add_producer(topic="response:tg:backend-cancel", schema=dict)
        with pytest.raises(asyncio.CancelledError):
            await handle.send("bad", wait=True)

        completed = True
        try:
            await asyncio.wait_for(handle.send("good", wait=True), timeout=1.0)
        except (asyncio.CancelledError, RuntimeError):
            completed = False

        if hasattr(asyncio.Task, "cancelling"):
            assert completed is True
            assert [
                message
                for message, _ in backend.producers["response:tg:backend-cancel"].sent
            ] == ["good"]
    finally:
        await pool.stop(drain_timeout=0.05)


@pytest.mark.asyncio
async def test_remove_timeout_cancels_hung_send_and_surviving_producer_delivers():
    started = asyncio.Event()

    class HungBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            started.set()
            await asyncio.sleep(10.0)

    hung = HungBackendProducer()
    healthy = FakeBackendProducer()
    backend = FakeBackend(
        producer_factory=lambda topic: (
            hung if topic == "response:tg:remove-hung" else healthy
        )
    )
    pool = SenderPool(backend=backend)
    await pool.start()

    handle_a = await pool.add_producer(topic="response:tg:remove-hung", schema=dict)
    handle_b = await pool.add_producer(topic="response:tg:healthy", schema=dict)
    waiter_a = asyncio.create_task(handle_a.send("stuck", wait=True))
    await asyncio.wait_for(started.wait(), timeout=1.0)

    try:
        await asyncio.wait_for(handle_a.unregister(drain_timeout=0.01), timeout=0.5)

        assert hung.closed is True
        assert handle_a not in pool.handles
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiter_a, timeout=0.2)

        await asyncio.wait_for(handle_b.send(2, wait=True), timeout=0.5)
        assert healthy.sent == [(2, {})]
    finally:
        if not waiter_a.done():
            waiter_a.cancel()
            with suppress(asyncio.CancelledError):
                await waiter_a
        await pool.stop(drain_timeout=0.05)


@pytest.mark.asyncio
async def test_remove_timeout_cancels_hung_send_before_locked_close_and_survivor_delivers():
    started = asyncio.Event()
    lock = asyncio.Lock()

    class LockingHungBackendProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            async with lock:
                started.set()
                self.events.append(f"send_start:{message}")
                try:
                    await asyncio.sleep(10.0)
                except asyncio.CancelledError:
                    self.events.append(f"send_cancelled:{message}")
                    raise

        async def close(self):
            async with lock:
                self.events.append("close")
                self.closed = True

    hung = LockingHungBackendProducer()
    healthy = FakeBackendProducer()
    backend = FakeBackend(
        producer_factory=lambda topic: (
            hung if topic == "response:tg:remove-locking-hung" else healthy
        )
    )
    pool = SenderPool(backend=backend)
    await pool.start()

    handle_a = await pool.add_producer(
        topic="response:tg:remove-locking-hung", schema=dict,
    )
    handle_b = await pool.add_producer(topic="response:tg:healthy", schema=dict)
    waiter_a = asyncio.create_task(handle_a.send("stuck", wait=True))
    await asyncio.wait_for(started.wait(), timeout=1.0)

    try:
        await asyncio.wait_for(handle_a.unregister(drain_timeout=0.01), timeout=0.5)

        assert hung.closed is True
        assert handle_a not in pool.handles
        assert hung.events.index("send_cancelled:stuck") < hung.events.index("close")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiter_a, timeout=0.2)

        await asyncio.wait_for(handle_b.send(2, wait=True), timeout=0.5)
        assert healthy.sent == [(2, {})]
    finally:
        if not waiter_a.done():
            waiter_a.cancel()
            with suppress(asyncio.CancelledError):
                await waiter_a
        await pool.stop(drain_timeout=0.05)


@pytest.mark.asyncio
async def test_stop_timeout_does_not_dispatch_queued_item_when_backend_eats_cancel(caplog):
    first_started = asyncio.Event()

    class CancelEatingBackendProducer(FakeBackendProducer):
        def __init__(self):
            super().__init__()
            self.send_calls = []

        async def send(self, message, properties=None):
            self.send_calls.append(message)
            if message == 1:
                first_started.set()
                try:
                    await asyncio.sleep(10.0)
                except asyncio.CancelledError:
                    self.events.append("send_cancelled:1")
                    return
            else:
                await asyncio.sleep(10.0)

    producer = CancelEatingBackendProducer()
    backend = FakeBackend(producer_factory=lambda _t: producer)
    pool = SenderPool(backend=backend)
    await pool.start()

    handle = await pool.add_producer(topic="response:tg:stop-eats-cancel", schema=dict)
    first = asyncio.create_task(handle.send(1, wait=True))
    await asyncio.wait_for(first_started.wait(), timeout=1.0)
    second = asyncio.create_task(handle.send(2, wait=True))
    await asyncio.sleep(0)

    stop_task = None
    try:
        with caplog.at_level(logging.WARNING, logger="trustgraph.base.sender_pool"):
            stop_task = asyncio.create_task(pool.stop(drain_timeout=0.01))
            await asyncio.wait_for(stop_task, timeout=0.5)

        assert "Drain timeout, some messages not sent" in caplog.text
        assert producer.send_calls == [1]
        assert producer.closed is True
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(second, timeout=0.2)
    finally:
        if pool.sender_task is not None and not pool.sender_task.done():
            pool.sender_task.cancel()
            with suppress(asyncio.CancelledError):
                await pool.sender_task
        if stop_task is not None and not stop_task.done():
            stop_task.cancel()
            with suppress(asyncio.CancelledError):
                await stop_task
        for task in (first, second):
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


@pytest.mark.asyncio
async def test_receiver_ack_precedes_sender_publish_on_wakeup():
    events = []

    class SimpleMessage:
        def __init__(self, payload):
            self.payload = payload

        def value(self):
            return self.payload

        def properties(self):
            return {}

    class OrderingConsumer:
        def __init__(self):
            self.incoming = asyncio.Queue()

        async def receive(self):
            return await self.incoming.get()

        async def acknowledge(self, message):
            events.append("ack")

        async def negative_acknowledge(self, message):
            events.append("nack")

        async def close(self):
            pass

    class OrderingProducer(FakeBackendProducer):
        async def send(self, message, properties=None):
            events.append("publish")
            await super().send(message, properties)

    consumer = OrderingConsumer()

    class IntegratedBackend(FakeBackend):
        async def create_consumer(
            self, topic, subscription, schema, initial_position="latest", **options,
        ):
            return consumer

    backend = IntegratedBackend(producer_factory=lambda _t: OrderingProducer())
    sender_pool = SenderPool(backend=backend)
    receiver_pool = ReceiverPool(backend=backend, concurrency=1)

    await sender_pool.start()
    await receiver_pool.start()

    try:
        handle = await sender_pool.add_producer(
            topic="response:tg:ordering", schema=dict,
        )
        await asyncio.sleep(0.02)

        async def handler(message):
            await asyncio.sleep(0)
            await handle.send("response")

        await receiver_pool.add_consumer(
            topic="request:tg:ordering",
            subscription="ordering-test",
            schema=dict,
            handler=handler,
        )
        await consumer.incoming.put(SimpleMessage("request"))

        for _ in range(100):
            if "ack" in events and "publish" in events:
                break
            await asyncio.sleep(0.001)

        assert "ack" in events and "publish" in events
        assert events.index("ack") < events.index("publish")
    finally:
        await receiver_pool.stop()
        await sender_pool.stop()
