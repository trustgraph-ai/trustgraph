"""
Unit tests for configurable work-queue poll timeout and validation in
ReceiverPool and AsyncProcessor.
"""

import argparse
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.base.async_processor import AsyncProcessor
from trustgraph.base.receiver_pool import (
    ReceiverPool,
    default_queue_poll_timeout,
)


def test_default_queue_poll_timeout_constant_and_cli_default():
    assert default_queue_poll_timeout == 1.0
    parser = argparse.ArgumentParser()
    AsyncProcessor.add_args(parser)
    args = parser.parse_args([])
    assert args.queue_poll_timeout == 1.0


def test_cli_parses_custom_queue_poll_timeout():
    parser = argparse.ArgumentParser()
    AsyncProcessor.add_args(parser)
    args = parser.parse_args(["--queue-poll-timeout", "0.25"])
    assert args.queue_poll_timeout == 0.25


def test_receiver_pool_stores_default_and_custom_timeout():
    backend = MagicMock()
    pool_default = ReceiverPool(backend=backend, concurrency=1)
    assert pool_default.queue_poll_timeout == 1.0

    pool_custom = ReceiverPool(
        backend=backend, concurrency=1, queue_poll_timeout=0.25,
    )
    assert pool_custom.queue_poll_timeout == 0.25


@pytest.mark.asyncio
async def test_receiver_pool_worker_uses_configured_timeout():
    backend = MagicMock()
    pool = ReceiverPool(backend=backend, concurrency=1, queue_poll_timeout=0.25)
    pool.running = True

    seen_timeouts = []

    async def fake_wait_for(coro, timeout=None):
        seen_timeouts.append(timeout)
        coro.close()
        pool.running = False
        raise asyncio.TimeoutError()

    with patch("trustgraph.base.receiver_pool.asyncio.wait_for", side_effect=fake_wait_for):
        await pool._worker(0)

    assert seen_timeouts == [0.25]


@patch("trustgraph.base.async_processor.get_async_pubsub")
def test_async_processor_threads_queue_poll_timeout(mock_get_pubsub):
    mock_get_pubsub.return_value = MagicMock()
    proc = AsyncProcessor(
        id="test-proc",
        taskgroup=AsyncMock(),
        queue_poll_timeout=0.4,
    )
    assert proc.receiver_pool.queue_poll_timeout == 0.4


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -0.5, False, True, float("inf"), float("-inf"), float("nan"), "1.0", None],
)
def test_receiver_pool_rejects_invalid_queue_poll_timeout(bad_timeout):
    with pytest.raises(ValueError, match="queue_poll_timeout"):
        ReceiverPool(backend=MagicMock(), concurrency=1, queue_poll_timeout=bad_timeout)


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -0.5, False, True, float("inf"), float("-inf"), float("nan"), "1.0", None],
)
@patch("trustgraph.base.async_processor.get_async_pubsub")
def test_async_processor_rejects_invalid_queue_poll_timeout(mock_get_pubsub, bad_timeout):
    mock_get_pubsub.return_value = MagicMock()
    with pytest.raises(ValueError, match="queue_poll_timeout"):
        AsyncProcessor(
            id="test-proc",
            taskgroup=AsyncMock(),
            queue_poll_timeout=bad_timeout,
        )
