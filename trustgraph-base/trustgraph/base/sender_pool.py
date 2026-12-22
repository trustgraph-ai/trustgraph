"""
SenderPool — async producer runtime for the producer/consumer
message pattern.

Manages broker producers, send queues, and a sender task that
dispatches messages to backend producers. Decouples application
send calls from broker I/O.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from .async_backend import AsyncPubSubBackend, AsyncBackendProducer

logger = logging.getLogger(__name__)


@dataclass
class SendItem:
    """Item placed on the send queue for dispatch."""
    message: Any
    properties: dict
    future: asyncio.Future | None


class CloseableQueue(asyncio.Queue):
    """Queue that rejects and wakes blocked putters when closed."""

    def __init__(self, maxsize=0):
        super().__init__(maxsize=maxsize)
        self.closed = False
        self._slot_available = asyncio.Event()

    async def put(self, item):
        while self.full():
            if self.closed:
                raise RuntimeError("producer is closing")
            self._slot_available.clear()
            await self._slot_available.wait()

        if self.closed:
            raise RuntimeError("producer is closing")
        self.put_nowait(item)

    def get_nowait(self):
        item = super().get_nowait()
        self._slot_available.set()
        return item

    def close(self):
        self.closed = True
        self._slot_available.set()


class ProducerHandle:
    """Handle returned by add_producer, used to send messages."""

    def __init__(
        self, topic: str, backend_producer: AsyncBackendProducer,
        send_queue: CloseableQueue, pool: 'SenderPool',
        metrics=None,
    ):
        self.topic = topic
        self.backend_producer = backend_producer
        self.send_queue = send_queue
        self.pool = pool
        self.metrics = metrics
        self.closing = False
        self.closed = False

    async def send(
        self, message: Any, properties: dict = {}, wait: bool = False,
    ):
        if self.closing or self.closed or self.pool.closing:
            raise RuntimeError(f"Producer {self.topic} is closing")
        if self.pool._sender_dead():
            raise RuntimeError("SenderPool sender task is not running")

        if wait:
            future = asyncio.get_running_loop().create_future()
        else:
            future = None

        await self.send_queue.put(
            SendItem(message=message, properties=properties, future=future)
        )
        self.pool._notify()

        if self.metrics:
            self.metrics.inc()

        if future is not None:
            await future

    async def unregister(self, drain_timeout: float = 5.0):
        await self.pool.remove_producer(
            self, drain_timeout=drain_timeout,
        )


class SenderPool:
    """Manages async producer send dispatch.

    Usage:
        pool = SenderPool(backend=backend)
        await pool.start()

        handle = await pool.add_producer(
            topic="flow:tg:text-completion-response:ws1:default",
            schema=TextCompletionResponse,
        )
        await handle.send(message, properties={"id": req_id})

        await handle.unregister()
        await pool.stop()
    """

    def __init__(
        self, backend: AsyncPubSubBackend, send_queue_size: int = 64,
        processor_id: str | None = None,
    ):
        self.backend = backend
        self.send_queue_size = send_queue_size
        self.processor_id = processor_id
        self.handles: list[ProducerHandle] = []
        self.sender_task: asyncio.Task | None = None
        self.running = False
        self.closing = False
        self._wakeup = asyncio.Event()
        self._inflight: dict[ProducerHandle, SendItem] = {}
        self._inflight_tasks: dict[ProducerHandle, asyncio.Task] = {}
        self._sender_cancel_requested = False

    def _notify(self):
        self._wakeup.set()

    def _has_pending(self) -> bool:
        return any(not h.send_queue.empty() for h in self.handles)

    def _sender_dead(self) -> bool:
        return (
            self.running
            and self.sender_task is not None
            and self.sender_task.done()
        )

    def _close_handle_admission(self, handle: ProducerHandle):
        handle.closing = True
        handle.send_queue.close()

    @staticmethod
    def _cancel_item_future(item: SendItem):
        if item.future is not None and not item.future.done():
            item.future.cancel()

    def _complete_inflight(self, handle: ProducerHandle, item: SendItem):
        if self._inflight.get(handle) is not item:
            return
        del self._inflight[handle]
        handle.send_queue.task_done()

    def _settle_unsent(self, handle: ProducerHandle):
        while not handle.send_queue.empty():
            try:
                item = handle.send_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._cancel_item_future(item)
            handle.send_queue.task_done()

        item = self._inflight.pop(handle, None)
        if item is not None:
            self._cancel_item_future(item)
            handle.send_queue.task_done()

    def _settle_all_unsent(self):
        handles = list(self.handles)
        for handle in self._inflight:
            if handle not in handles:
                handles.append(handle)
        for handle in handles:
            self._settle_unsent(handle)

    def _sender_cancellation_requested(self) -> bool:
        if self._sender_cancel_requested:
            return True
        task = asyncio.current_task()
        cancelling = getattr(task, "cancelling", None)
        if cancelling is None:
            return True
        return cancelling() > 0

    async def start(self):
        self.running = True
        self.closing = False
        self._wakeup.clear()
        self.sender_task = asyncio.create_task(
            self._sender_loop(), name="sender-pool",
        )
        logger.info("SenderPool started")

    async def stop(self, drain_timeout: float = 5.0):
        self.running = False
        self.closing = True
        for handle in list(self.handles):
            self._close_handle_admission(handle)
        self._notify()

        sender_task = self.sender_task
        if sender_task is not None:
            if not sender_task.done():
                done, _ = await asyncio.wait(
                    {sender_task}, timeout=drain_timeout,
                )
                if not done:
                    logger.warning("Drain timeout, some messages not sent")
                    self._sender_cancel_requested = True
                    for inflight_task in list(self._inflight_tasks.values()):
                        inflight_task.cancel()
                    sender_task.cancel()

            try:
                await sender_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.error(f"Sender loop error: {e}", exc_info=True)
            finally:
                self._sender_cancel_requested = False
                self.sender_task = None

        for handle in list(self.handles):
            self._settle_unsent(handle)
            try:
                await handle.backend_producer.close()
            except BaseException as e:
                logger.warning(f"Error closing producer: {e}")
            handle.closed = True
        self.handles.clear()

        logger.info("SenderPool stopped")

    async def add_producer(
        self, topic: str, schema: type, **options,
    ) -> ProducerHandle:
        backend_producer = await self.backend.create_producer(
            topic=topic, schema=schema, **options,
        )

        send_queue = CloseableQueue(maxsize=self.send_queue_size)

        metrics = None
        if self.processor_id:
            from .metrics import ProducerMetrics
            metrics = ProducerMetrics(
                processor=self.processor_id, producer=topic,
            )

        handle = ProducerHandle(
            topic=topic,
            backend_producer=backend_producer,
            send_queue=send_queue,
            pool=self,
            metrics=metrics,
        )
        self.handles.append(handle)

        logger.info(f"Added producer: {topic}")
        return handle

    async def remove_producer(
        self, handle: ProducerHandle, drain_timeout: float = 5.0,
    ):
        if handle.closed:
            return

        self._close_handle_admission(handle)
        self._notify()

        send_task = None
        if (
            handle in self.handles
            and self.sender_task is not None
            and not self.sender_task.done()
        ):
            try:
                await asyncio.wait_for(
                    handle.send_queue.join(), timeout=drain_timeout,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    f"Drain timeout removing producer {handle.topic}; "
                    f"cancelling unsent messages"
                )
                send_task = self._inflight_tasks.get(handle)
                if send_task is not None and not send_task.done():
                    send_task.cancel()

        if handle in self.handles:
            self.handles.remove(handle)

        if send_task is not None:
            await asyncio.wait({send_task})

        self._settle_unsent(handle)

        try:
            await handle.backend_producer.close()
        except BaseException as e:
            logger.warning(
                f"Error closing producer for {handle.topic}: {e}"
            )
        handle.closed = True

        logger.info(f"Removed producer: {handle.topic}")

    async def _sender_loop(self):
        try:
            while (
                (self.running or self._has_pending())
                and not self._sender_cancel_requested
            ):
                dispatched = False

                for handle in list(self.handles):
                    if self._sender_cancel_requested:
                        break
                    if handle.send_queue.empty():
                        continue

                    try:
                        item: SendItem = handle.send_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        continue

                    dispatched = True
                    self._inflight[handle] = item
                    send_task = None
                    try:
                        send_task = asyncio.create_task(
                            handle.backend_producer.send(
                                item.message, item.properties,
                            )
                        )
                        self._inflight_tasks[handle] = send_task
                        await send_task
                        if item.future is not None and not item.future.done():
                            item.future.set_result(None)
                    except asyncio.CancelledError:
                        if item.future is not None and not item.future.done():
                            item.future.cancel()
                        if self._sender_cancellation_requested():
                            raise
                        logger.warning(
                            f"Send cancelled for {handle.topic}; continuing"
                        )
                    except BaseException as e:
                        logger.error(
                            f"Send error for {handle.topic}: {e}",
                            exc_info=True,
                        )
                        if item.future is not None and not item.future.done():
                            item.future.set_exception(e)
                    finally:
                        if (
                            send_task is not None
                            and self._inflight_tasks.get(handle) is send_task
                        ):
                            del self._inflight_tasks[handle]
                        self._complete_inflight(handle, item)

                if not dispatched:
                    if not self.running:
                        break
                    self._wakeup.clear()
                    if not self._has_pending() and self.running:
                        await self._wakeup.wait()
                        await asyncio.sleep(0)
        finally:
            self.closing = True
            for handle in list(self.handles):
                self._close_handle_admission(handle)
            self._settle_all_unsent()
