"""
Unit tests for configurable Loki push timeout in centralized logging
(trustgraph-base/trustgraph/base/logging.py).
"""

import argparse
import logging
from unittest.mock import MagicMock

import pytest

from trustgraph.base.logging import (
    _LokiHandler,
    add_logging_args,
    setup_logging,
)


def test_add_logging_args_default_loki_timeout():
    parser = argparse.ArgumentParser()
    add_logging_args(parser)

    args = parser.parse_args([])
    assert args.loki_timeout == 5


def test_add_logging_args_custom_loki_timeout():
    parser = argparse.ArgumentParser()
    add_logging_args(parser)

    args = parser.parse_args(["--loki-timeout", "12.5"])
    assert args.loki_timeout == 12.5


def test_loki_handler_default_and_custom_timeout():
    default_handler = _LokiHandler(url="http://loki.test/push")
    assert default_handler.timeout == 5

    custom_handler = _LokiHandler(url="http://loki.test/push", timeout=15)
    assert custom_handler.timeout == 15

    float_handler = _LokiHandler(url="http://loki.test/push", timeout=2.5)
    assert float_handler.timeout == 2.5


def test_loki_handler_push_forwards_configured_timeout():
    handler = _LokiHandler(url="http://loki.test/push", timeout=12.5)
    handler.setFormatter(logging.Formatter("%(message)s"))
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    handler.session.post = MagicMock(return_value=mock_response)

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="hello",
        args=(),
        exc_info=None,
    )

    handler.emit(record)

    handler.session.post.assert_called_once()
    _, kwargs = handler.session.post.call_args
    assert kwargs["timeout"] == 12.5


def test_setup_logging_threads_loki_timeout_into_handler(monkeypatch):
    basic_config = MagicMock()
    root_logger = MagicMock()
    module_logger = MagicMock()
    noisy_logger = MagicMock()
    queue_handler = MagicMock()
    queue_listener = MagicMock()
    captured_handlers = []

    logger_map = {
        None: root_logger,
        "trustgraph.base.logging": module_logger,
        "urllib3": noisy_logger,
        "urllib3.connectionpool": noisy_logger,
        "pika": noisy_logger,
        "cassandra": noisy_logger,
    }

    def fake_queue_listener(queue, handler, **kwargs):
        captured_handlers.append(handler)
        return queue_listener

    monkeypatch.setattr(logging, "basicConfig", basic_config)
    monkeypatch.setattr(logging, "getLogger", lambda name=None: logger_map[name])
    monkeypatch.setattr(
        logging.handlers, "QueueHandler", MagicMock(return_value=queue_handler)
    )
    monkeypatch.setattr(logging.handlers, "QueueListener", fake_queue_listener)

    setup_logging(
        {
            "log_level": "INFO",
            "loki_enabled": True,
            "loki_url": "http://loki.test/push",
            "loki_timeout": 15,
        }
    )

    assert len(captured_handlers) == 1
    assert captured_handlers[0].timeout == 15


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -2.5, False, True, float("inf"), float("-inf"), float("nan"), "5"],
)
def test_loki_handler_rejects_invalid_timeout(bad_timeout):
    with pytest.raises(ValueError, match="loki_timeout"):
        _LokiHandler(url="http://loki.test/push", timeout=bad_timeout)


@pytest.mark.parametrize(
    "bad_timeout",
    [0, -1, False, True, float("inf"), float("nan")],
)
def test_setup_logging_rejects_invalid_loki_timeout(bad_timeout):
    with pytest.raises(ValueError, match="loki_timeout"):
        setup_logging(
            {
                "log_level": "INFO",
                "loki_enabled": True,
                "loki_url": "http://loki.test/push",
                "loki_timeout": bad_timeout,
            }
        )
