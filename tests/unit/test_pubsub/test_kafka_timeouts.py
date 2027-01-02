"""
Unit tests for configurable Kafka consumer session and heartbeat timeouts
(trustgraph-base/trustgraph/base/async_kafka_backend.py and pubsub.py).
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.base.async_kafka_backend import (
    AsyncKafkaBackend,
    DEFAULT_HEARTBEAT_INTERVAL_MS,
    DEFAULT_SESSION_TIMEOUT_MS,
)
from trustgraph.base.pubsub import (
    DEFAULT_KAFKA_HEARTBEAT_INTERVAL_MS,
    DEFAULT_KAFKA_SESSION_TIMEOUT_MS,
    add_pubsub_args,
    get_async_pubsub,
)


def test_default_constants_and_backend_storage():
    assert DEFAULT_SESSION_TIMEOUT_MS == 10000
    assert DEFAULT_HEARTBEAT_INTERVAL_MS == 3000
    assert DEFAULT_KAFKA_SESSION_TIMEOUT_MS == 10000
    assert DEFAULT_KAFKA_HEARTBEAT_INTERVAL_MS == 3000

    default_backend = AsyncKafkaBackend()
    assert default_backend.session_timeout_ms == 10000
    assert default_backend.heartbeat_interval_ms == 3000

    custom_backend = AsyncKafkaBackend(
        session_timeout_ms=30000,
        heartbeat_interval_ms=5000,
    )
    assert custom_backend.session_timeout_ms == 30000
    assert custom_backend.heartbeat_interval_ms == 5000


@pytest.mark.asyncio
@patch("trustgraph.base.async_kafka_backend.AIOKafkaConsumer")
async def test_create_consumer_forwards_configured_timeouts(mock_consumer_cls):
    backend = AsyncKafkaBackend(
        bootstrap_servers="localhost:9092",
        session_timeout_ms=45000,
        heartbeat_interval_ms=10000,
    )
    backend.ensure_topic = AsyncMock()
    consumer_instance = AsyncMock()
    consumer_instance.subscribe = MagicMock()
    consumer_instance.assignment = MagicMock(return_value={("tg.request.config", 0)})
    mock_consumer_cls.return_value = consumer_instance

    await backend.create_consumer(
        topic="request:tg:config",
        subscription="config-svc",
        schema=dict,
    )

    _, kwargs = mock_consumer_cls.call_args
    assert kwargs["session_timeout_ms"] == 45000
    assert kwargs["heartbeat_interval_ms"] == 10000


@pytest.mark.parametrize(
    "bad_session", [0, -1, -1000, False, True, 10000.5, "10000", None]
)
def test_rejects_invalid_session_timeout_ms(bad_session):
    with pytest.raises(ValueError, match="session_timeout_ms"):
        AsyncKafkaBackend(session_timeout_ms=bad_session)


@pytest.mark.parametrize(
    "bad_heartbeat", [0, -1, -500, False, True, 3000.5, "3000", None]
)
def test_rejects_invalid_heartbeat_interval_ms(bad_heartbeat):
    with pytest.raises(ValueError, match="heartbeat_interval_ms"):
        AsyncKafkaBackend(heartbeat_interval_ms=bad_heartbeat)


@pytest.mark.parametrize(
    "session_ms,heartbeat_ms",
    [(10000, 10000), (5000, 6000), (3000, 3000)],
)
def test_rejects_heartbeat_not_less_than_session_timeout(
    session_ms, heartbeat_ms,
):
    with pytest.raises(ValueError, match="heartbeat_interval_ms"):
        AsyncKafkaBackend(
            session_timeout_ms=session_ms,
            heartbeat_interval_ms=heartbeat_ms,
        )


def test_get_async_pubsub_threads_kafka_timeouts():
    default_backend = get_async_pubsub(pubsub_backend="kafka")
    assert default_backend.session_timeout_ms == 10000
    assert default_backend.heartbeat_interval_ms == 3000

    custom_backend = get_async_pubsub(
        pubsub_backend="kafka",
        kafka_session_timeout_ms=25000,
        kafka_heartbeat_interval_ms=4000,
    )
    assert custom_backend.session_timeout_ms == 25000
    assert custom_backend.heartbeat_interval_ms == 4000


def test_get_async_pubsub_rejects_invalid_kafka_timeouts():
    with pytest.raises(ValueError, match="heartbeat_interval_ms"):
        get_async_pubsub(
            pubsub_backend="kafka",
            kafka_session_timeout_ms=5000,
            kafka_heartbeat_interval_ms=5000,
        )


def test_add_pubsub_args_parses_kafka_timeouts():
    parser = argparse.ArgumentParser()
    add_pubsub_args(parser)

    defaults = parser.parse_args([])
    assert defaults.kafka_session_timeout_ms == 10000
    assert defaults.kafka_heartbeat_interval_ms == 3000

    custom = parser.parse_args([
        "--kafka-session-timeout-ms", "20000",
        "--kafka-heartbeat-interval-ms", "4000",
    ])
    assert custom.kafka_session_timeout_ms == 20000
    assert custom.kafka_heartbeat_interval_ms == 4000
