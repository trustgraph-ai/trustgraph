"""
A failed message must be redelivered, and must not be committed past.

Kafka stores one position per partition, not one acknowledgement per message.
ReceiverPool has usually received later messages by the time one fails, so the
consumer has to hold the committed position at the oldest unfinished message.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiokafka.structs import TopicPartition

from trustgraph.base import async_kafka_backend
from trustgraph.base.async_kafka_backend import AsyncKafkaConsumer
from trustgraph.base.receiver_pool import ReceiverPool


TP = TopicPartition("tg.flow.input", 0)


@pytest.fixture(autouse=True)
def short_delay(monkeypatch):
    monkeypatch.setattr(
        async_kafka_backend, "REDELIVERY_DELAY", 0.005, raising=False,
    )


class FakeKafka:
    """The parts of AIOKafkaConsumer in use, over an in-memory log."""

    def __init__(self, count):
        self.log = [
            SimpleNamespace(
                topic=TP.topic, partition=TP.partition, offset=i,
                value=b"{}", headers=[],
            )
            for i in range(count)
        ]
        self.position = 0
        self.commits = []
        self.appended = asyncio.Event()
        self.stop = AsyncMock()

    async def __anext__(self):
        while self.position >= len(self.log):
            self.appended.clear()
            await self.appended.wait()
        msg = self.log[self.position]
        self.position += 1
        return msg

    def seek(self, tp, offset):
        self.position = offset
        self.appended.set()

    async def commit(self, offsets):
        self.commits.append(offsets[TP].offset)


def offset(message):
    return message._msg.offset


async def receive(consumer, count):
    return [
        await asyncio.wait_for(consumer.receive(), 1) for _ in range(count)
    ]


@pytest.mark.asyncio
async def test_position_is_held_at_oldest_unfinished_message():
    kafka = FakeKafka(3)
    consumer = AsyncKafkaConsumer(kafka, dict)
    first, second, third = await receive(consumer, 3)

    await consumer.acknowledge(second)
    await consumer.acknowledge(third)
    assert kafka.commits == []

    await consumer.acknowledge(first)
    assert kafka.commits == [3]


@pytest.mark.asyncio
async def test_failed_message_is_redelivered_and_not_committed_past():
    kafka = FakeKafka(3)
    consumer = AsyncKafkaConsumer(kafka, dict)
    first, second, third = await receive(consumer, 3)

    await consumer.acknowledge(first)
    await consumer.negative_acknowledge(second)
    await consumer.acknowledge(third)
    assert kafka.commits == [1]

    retried = await asyncio.wait_for(consumer.receive(), 1)
    assert offset(retried) == 1

    await consumer.acknowledge(retried)
    assert kafka.commits == [1, 3]


@pytest.mark.asyncio
async def test_every_failed_message_is_redelivered():
    kafka = FakeKafka(3)
    consumer = AsyncKafkaConsumer(kafka, dict)

    for message in await receive(consumer, 3):
        await consumer.negative_acknowledge(message)

    assert [offset(m) for m in await receive(consumer, 3)] == [0, 1, 2]


@pytest.mark.asyncio
async def test_redelivery_wakes_a_receive_that_is_already_waiting():
    kafka = FakeKafka(1)
    consumer = AsyncKafkaConsumer(kafka, dict)
    message = await consumer.receive()

    waiting = asyncio.create_task(consumer.receive())
    await asyncio.sleep(0)
    await consumer.negative_acknowledge(message)

    assert offset(await asyncio.wait_for(waiting, 1)) == 0


@pytest.mark.asyncio
async def test_other_messages_are_received_while_one_waits(monkeypatch):
    monkeypatch.setattr(
        async_kafka_backend, "REDELIVERY_DELAY", 0.05, raising=False,
    )
    kafka = FakeKafka(3)
    consumer = AsyncKafkaConsumer(kafka, dict)

    await consumer.negative_acknowledge(await consumer.receive())

    assert [offset(m) for m in await receive(consumer, 3)] == [1, 2, 0]


@pytest.mark.asyncio
async def test_new_messages_are_held_back_while_many_wait(monkeypatch):
    monkeypatch.setattr(
        async_kafka_backend, "MAX_WAITING_REDELIVERY", 2, raising=False,
    )
    kafka = FakeKafka(5)
    consumer = AsyncKafkaConsumer(kafka, dict)

    for message in await receive(consumer, 2):
        await consumer.negative_acknowledge(message)

    assert [offset(m) for m in await receive(consumer, 3)] == [0, 1, 2]


@pytest.mark.asyncio
async def test_cancelled_receive_does_not_lose_a_message():
    kafka = FakeKafka(0)
    consumer = AsyncKafkaConsumer(kafka, dict)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(consumer.receive(), 0.01)

    kafka.log = FakeKafka(1).log
    kafka.appended.set()
    await asyncio.sleep(0.01)

    assert offset(await asyncio.wait_for(consumer.receive(), 1)) == 0


@pytest.mark.asyncio
async def test_failed_commit_is_covered_by_the_next_one():
    kafka = FakeKafka(2)
    consumer = AsyncKafkaConsumer(kafka, dict)
    first, second = await receive(consumer, 2)

    commit, kafka.commit = kafka.commit, AsyncMock(
        side_effect=RuntimeError("broker unavailable"),
    )
    await consumer.acknowledge(first)
    kafka.commit = commit

    await consumer.acknowledge(second)
    assert kafka.commits == [2]


@pytest.mark.asyncio
async def test_revoked_partition_is_forgotten():
    kafka = FakeKafka(3)
    consumer = AsyncKafkaConsumer(kafka, dict)
    first, second, third = await receive(consumer, 3)
    await consumer.negative_acknowledge(first)

    consumer.on_partitions_revoked([TP])

    # Another consumer may own these now: neither retry nor commit them.
    await consumer.negative_acknowledge(second)
    await consumer.acknowledge(third)
    assert kafka.commits == []
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(consumer.receive(), 0.01)

    # Assigned again: Kafka redelivers from the committed position.
    kafka.seek(TP, 0)
    for message in await receive(consumer, 3):
        await consumer.acknowledge(message)
    assert kafka.commits == [1, 2, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 4])
async def test_nothing_is_lost_when_processing_fails_for_a_while(concurrency):
    count = 50
    kafka = FakeKafka(count)
    backend = MagicMock()
    backend.create_consumer = AsyncMock(
        return_value=AsyncKafkaConsumer(kafka, dict),
    )
    processed = []
    attempts = 0

    async def handler(message):
        nonlocal attempts
        attempts += 1
        attempt = attempts
        await asyncio.sleep(0.001)
        if 10 <= attempt < 40:
            raise RuntimeError("store unavailable")
        processed.append(offset(message))

    pool = ReceiverPool(backend=backend, concurrency=concurrency)
    await pool.start()
    await pool.add_consumer("flow:tg:input", "svc", dict, handler)
    for _ in range(100):
        if kafka.commits and kafka.commits[-1] == count:
            break
        await asyncio.sleep(0.01)
    await pool.stop()

    assert sorted(processed) == list(range(count))
    assert kafka.commits[-1] == count
    assert kafka.commits == sorted(kafka.commits)
