"""
Async Kafka backend implementation.

Uses aiokafka for fully async Kafka operations. Each logical topic
maps to a Kafka topic, matching the sync Kafka backend's topology:

    class:topicspace:topic  →  topicspace.class.topic

Producers publish to the topic directly.
Consumers use consumer groups for competing-consumer semantics:

  - flow / request: named consumer group (competing consumers)
  - response / notify: unique consumer group per instance, filtering
    messages by correlation ID (all subscribers see all messages)
"""

import asyncio
import json
import logging
import time
import uuid
from collections import deque
from typing import Any

from aiokafka import AIOKafkaProducer, AIOKafkaConsumer
from aiokafka import ConsumerRebalanceListener
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError, UnknownTopicOrPartitionError
from aiokafka.structs import OffsetAndMetadata, TopicPartition

from .async_backend import AsyncPubSubBackend, AsyncBackendProducer
from .async_backend import AsyncBackendConsumer, Message
from .serialization import dataclass_to_dict, dict_to_dataclass

logger = logging.getLogger(__name__)

LONG_RETENTION_MS = 7 * 24 * 60 * 60 * 1000   # 7 days
SHORT_RETENTION_MS = 300 * 1000                 # 5 minutes

# How long a failed message waits before it is tried again
REDELIVERY_DELAY = 1.0                          # seconds

# Stop taking new messages while this many failed ones are waiting, so
# that an outage doesn't pull the whole topic into memory
MAX_WAITING_REDELIVERY = 10

DEFAULT_SESSION_TIMEOUT_MS = 10000
DEFAULT_HEARTBEAT_INTERVAL_MS = 3000


def _validate_consumer_timeouts(session_timeout_ms, heartbeat_interval_ms):
    if (
        isinstance(session_timeout_ms, bool)
        or not isinstance(session_timeout_ms, int)
        or session_timeout_ms <= 0
    ):
        raise ValueError(
            "session_timeout_ms must be a positive integer, "
            f"got {session_timeout_ms!r}"
        )
    if (
        isinstance(heartbeat_interval_ms, bool)
        or not isinstance(heartbeat_interval_ms, int)
        or heartbeat_interval_ms <= 0
    ):
        raise ValueError(
            "heartbeat_interval_ms must be a positive integer, "
            f"got {heartbeat_interval_ms!r}"
        )
    if heartbeat_interval_ms >= session_timeout_ms:
        raise ValueError(
            f"heartbeat_interval_ms ({heartbeat_interval_ms}) must be less "
            f"than session_timeout_ms ({session_timeout_ms})"
        )
    return session_timeout_ms, heartbeat_interval_ms


class AsyncKafkaMessage:
    """Wrapper for aiokafka messages to match Message protocol."""

    def __init__(self, msg, schema_cls):
        self._msg = msg
        self._schema_cls = schema_cls
        self._value = None

    def value(self) -> Any:
        if self._value is None:
            data_dict = json.loads(self._msg.value.decode('utf-8'))
            self._value = dict_to_dataclass(data_dict, self._schema_cls)
        return self._value

    def properties(self) -> dict:
        headers = self._msg.headers or []
        return {
            k: v.decode('utf-8') if isinstance(v, bytes) else v
            for k, v in headers
        }


class AsyncKafkaProducer:
    """Async Kafka producer using aiokafka."""

    def __init__(self, producer, topic_name):
        self._producer = producer
        self._topic_name = topic_name

    async def send(self, message: Any, properties: dict = {}) -> None:
        data_dict = dataclass_to_dict(message)
        json_data = json.dumps(data_dict).encode('utf-8')

        headers = [
            (k, str(v).encode('utf-8'))
            for k, v in properties.items()
        ] if properties else None

        await self._producer.send_and_wait(
            self._topic_name,
            value=json_data,
            headers=headers,
        )

    async def close(self) -> None:
        try:
            await self._producer.stop()
        except BaseException:
            pass


class AsyncKafkaConsumer(ConsumerRebalanceListener):
    """Async Kafka consumer using aiokafka.

    Kafka stores one position per partition, and has no per-message
    acknowledgement. Callers may hold several messages at once and finish
    them in any order, so this tracks the unfinished ones: the position is
    only committed up to the oldest of them, and a failed message is
    redelivered from here rather than by moving the position back.
    """

    def __init__(self, consumer, schema_cls):
        self._consumer = consumer
        self._schema_cls = schema_cls
        self._unfinished: dict[TopicPartition, set[int]] = {}
        self._next: dict[TopicPartition, int] = {}
        self._committed: dict[TopicPartition, int] = {}
        # Failed messages, each with the time it is due to be tried again
        self._redeliver: deque[tuple[float, AsyncKafkaMessage]] = deque()
        self._redeliver_ready = asyncio.Event()
        self._fetch: asyncio.Task | None = None
        self._commit_lock = asyncio.Lock()

    async def receive(self) -> Message:
        while True:
            timeout = None
            if self._redeliver:
                timeout = self._redeliver[0][0] - time.monotonic()
                if timeout <= 0:
                    return self._redeliver.popleft()[1]

            # Kept if this call is cancelled, or if a redelivery comes
            # first, so that a fetched message is never dropped.
            if (
                self._fetch is None
                and len(self._redeliver) < MAX_WAITING_REDELIVERY
            ):
                self._fetch = asyncio.create_task(
                    self._consumer.__anext__()
                )

            self._redeliver_ready.clear()
            ready = asyncio.create_task(self._redeliver_ready.wait())
            try:
                await asyncio.wait(
                    {ready, self._fetch} if self._fetch else {ready},
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                ready.cancel()

            if self._fetch and self._fetch.done():
                fetch, self._fetch = self._fetch, None
                msg = fetch.result()
                tp = TopicPartition(msg.topic, msg.partition)
                self._unfinished.setdefault(tp, set()).add(msg.offset)
                self._next[tp] = msg.offset + 1
                return AsyncKafkaMessage(msg, self._schema_cls)

    async def acknowledge(self, message: Message) -> None:
        tp, offset = self._locate(message)
        unfinished = self._unfinished.get(tp, set())
        if offset not in unfinished:
            return
        unfinished.remove(offset)

        # One commit at a time, so that the position never moves back.
        async with self._commit_lock:
            if tp not in self._next:
                return
            position = min(self._unfinished[tp], default=self._next[tp])
            if position <= self._committed.get(tp, 0):
                return
            try:
                await self._consumer.commit(
                    {tp: OffsetAndMetadata(position, "")}
                )
            except Exception as e:
                # The message was processed, so don't redeliver it. The
                # next commit covers it.
                logger.warning(f"Commit failed for {tp} at {position}: {e}")
                return
            if tp in self._next:
                self._committed[tp] = position

    async def negative_acknowledge(self, message: Message) -> None:
        tp, offset = self._locate(message)
        if offset in self._unfinished.get(tp, set()):
            due = time.monotonic() + REDELIVERY_DELAY
            self._redeliver.append((due, message))
            self._redeliver_ready.set()

    @staticmethod
    def _locate(message):
        msg = message._msg
        return TopicPartition(msg.topic, msg.partition), msg.offset

    def on_partitions_revoked(self, revoked):
        # Another consumer may take these over. Whoever is assigned them
        # starts from the committed position, so nothing is lost.
        for tp in revoked:
            self._unfinished.pop(tp, None)
            self._next.pop(tp, None)
            self._committed.pop(tp, None)
        self._redeliver = deque(
            (due, m) for due, m in self._redeliver
            if self._locate(m)[0] not in revoked
        )

    def on_partitions_assigned(self, assigned):
        pass

    async def close(self) -> None:
        if self._fetch is not None:
            self._fetch.cancel()
            await asyncio.gather(self._fetch, return_exceptions=True)
            self._fetch = None
        try:
            await self._consumer.stop()
        except BaseException:
            pass


class AsyncKafkaBackend:
    """Async Kafka pub/sub backend using aiokafka.

    Fully async — zero OS threads for receiving, sending, and
    consumer/producer lifecycle.
    """

    def __init__(
        self, bootstrap_servers='localhost:9092',
        security_protocol='PLAINTEXT',
        sasl_mechanism=None,
        sasl_username=None,
        sasl_password=None,
        session_timeout_ms=DEFAULT_SESSION_TIMEOUT_MS,
        heartbeat_interval_ms=DEFAULT_HEARTBEAT_INTERVAL_MS,
    ):
        session_timeout_ms, heartbeat_interval_ms = _validate_consumer_timeouts(
            session_timeout_ms, heartbeat_interval_ms,
        )

        self._bootstrap_servers = bootstrap_servers
        self._security_protocol = security_protocol
        self._sasl_mechanism = sasl_mechanism
        self._sasl_username = sasl_username
        self._sasl_password = sasl_password
        self.session_timeout_ms = session_timeout_ms
        self.heartbeat_interval_ms = heartbeat_interval_ms

        self.max_consumer_concurrency = 1

        logger.info(
            f"Async Kafka backend: {bootstrap_servers} "
            f"protocol={security_protocol}"
        )

    def _client_kwargs(self):
        kwargs = {
            'bootstrap_servers': self._bootstrap_servers,
            'security_protocol': self._security_protocol,
        }
        if self._sasl_mechanism:
            kwargs['sasl_mechanism'] = self._sasl_mechanism
        if self._sasl_username:
            kwargs['sasl_plain_username'] = self._sasl_username
        if self._sasl_password:
            kwargs['sasl_plain_password'] = self._sasl_password
        return kwargs

    def _parse_topic(self, topic_id: str) -> tuple[str, str, bool]:
        """Parse topic identifier into Kafka topic name, class, durability.

        Format: class:topicspace:topic
        Returns: (topic_name, class, durable)
        """
        if ':' not in topic_id:
            return f'tg.flow.{topic_id}', 'flow', True

        parts = topic_id.split(':', 2)
        if len(parts) != 3:
            raise ValueError(
                f"Invalid topic format: {topic_id}, "
                f"expected class:topicspace:topic"
            )

        cls, topicspace, topic = parts

        if cls == 'flow':
            durable = True
        elif cls in ('request', 'response', 'notify'):
            durable = False
        else:
            raise ValueError(
                f"Invalid topic class: {cls}, "
                f"expected flow, request, response, or notify"
            )

        topic_name = f"{topicspace}.{cls}.{topic}".replace(':', '.')

        return topic_name, cls, durable

    def _retention_ms(self, cls):
        if cls == 'flow':
            return LONG_RETENTION_MS
        return SHORT_RETENTION_MS

    async def create_producer(
        self, topic: str, schema: type, **options,
    ) -> AsyncBackendProducer:
        topic_name, cls, durable = self._parse_topic(topic)

        await self.ensure_topic(topic)

        producer = AIOKafkaProducer(
            **self._client_kwargs(),
            acks='all' if durable else 1,
            max_request_size=10485760,
        )
        await producer.start()

        logger.debug(f"Created async producer: topic={topic_name}")

        return AsyncKafkaProducer(producer, topic_name)

    async def create_consumer(
        self, topic: str, subscription: str, schema: type,
        initial_position: str = 'latest', **options,
    ) -> AsyncBackendConsumer:
        topic_name, cls, durable = self._parse_topic(topic)

        await self.ensure_topic(topic)

        if cls == 'response':
            group_id = f"{subscription}-{uuid.uuid4()}"
            auto_offset_reset = 'earliest'
        elif cls == 'notify':
            group_id = f"{subscription}-{uuid.uuid4()}"
            auto_offset_reset = (
                'earliest' if initial_position == 'earliest'
                else 'latest'
            )
        else:
            group_id = subscription
            auto_offset_reset = 'earliest'

        consumer = AIOKafkaConsumer(
            **self._client_kwargs(),
            group_id=group_id,
            auto_offset_reset=auto_offset_reset,
            enable_auto_commit=False,
            max_partition_fetch_bytes=10485760,
            session_timeout_ms=self.session_timeout_ms,
            heartbeat_interval_ms=self.heartbeat_interval_ms,
        )
        wrapped = AsyncKafkaConsumer(consumer, schema)
        consumer.subscribe([topic_name], listener=wrapped)
        await consumer.start()

        assignment_fn = getattr(consumer, 'assignment', None)
        if callable(assignment_fn):
            for _ in range(100):
                assigned = assignment_fn()
                if not isinstance(assigned, (set, frozenset, list, tuple)) or len(assigned) > 0:
                    break
                await asyncio.sleep(0.05)

        logger.debug(
            f"Created async consumer: topic={topic_name}, "
            f"group={group_id}, cls={cls}"
        )

        return wrapped

    async def create_topic(self, topic: str) -> None:
        topic_name, cls, durable = self._parse_topic(topic)
        retention_ms = self._retention_ms(cls)

        admin = AIOKafkaAdminClient(**self._client_kwargs())
        try:
            await admin.start()
            new_topic = NewTopic(
                topic_name,
                num_partitions=1,
                replication_factor=1,
                topic_configs={
                    'retention.ms': str(retention_ms),
                },
            )
            await admin.create_topics([new_topic])
            logger.info(f"Created topic: {topic_name}")
        except TopicAlreadyExistsError:
            logger.debug(f"Topic already exists: {topic_name}")
        finally:
            await admin.close()

    async def delete_topic(self, topic: str) -> None:
        topic_name, cls, durable = self._parse_topic(topic)

        admin = AIOKafkaAdminClient(**self._client_kwargs())
        try:
            await admin.start()
            await admin.delete_topics([topic_name])
            logger.info(f"Deleted topic: {topic_name}")
        except UnknownTopicOrPartitionError:
            logger.debug(f"Topic not found: {topic_name}")
        except BaseException as e:
            logger.debug(f"Topic delete for {topic_name}: {e}")
        finally:
            try:
                await admin.close()
            except BaseException:
                pass

    async def topic_exists(self, topic: str) -> bool:
        topic_name, cls, durable = self._parse_topic(topic)

        admin = AIOKafkaAdminClient(**self._client_kwargs())
        try:
            await admin.start()
            metadata = await admin.describe_topics([topic_name])
            if not metadata:
                return False
            return all(
                not isinstance(t, dict) or t.get("error_code", 0) == 0
                for t in metadata
            )
        except UnknownTopicOrPartitionError:
            return False
        except BaseException:
            return False
        finally:
            try:
                await admin.close()
            except BaseException:
                pass

    async def ensure_topic(self, topic: str) -> None:
        if not await self.topic_exists(topic):
            await self.create_topic(topic)

    async def close(self) -> None:
        logger.info("Async Kafka backend closed")
