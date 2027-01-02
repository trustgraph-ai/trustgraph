"""
Unit tests for configurable config request timeout in ReverseGateway
(trustgraph-flow/trustgraph/rev_gateway/service.py).
"""

import sys
from unittest.mock import Mock, patch

import pytest

from trustgraph.gateway.config.receiver import default_config_timeout
from trustgraph.rev_gateway.service import ReverseGateway


def test_reverse_gateway_threads_config_timeout_into_config_receiver():
    assert default_config_timeout == 10

    with patch(
        "trustgraph.rev_gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        default_gw = ReverseGateway(websocket_uri="ws://localhost:7650/out")
        assert default_gw.config_receiver.config_timeout == 10

        custom_gw = ReverseGateway(
            websocket_uri="ws://localhost:7650/out",
            config_timeout=29,
        )
        assert custom_gw.config_receiver.config_timeout == 29


@pytest.mark.parametrize("flags, expected", [
    ([], 10),
    (["--config-timeout", "41"], 41),
])
def test_reverse_gateway_cli_keeps_timeouts_independent(monkeypatch, flags, expected):
    from trustgraph.rev_gateway import service as rev_gateway_service

    monkeypatch.setattr(
        sys, "argv",
        ["reverse-gateway", "--timeout", "90", "--iam-timeout", "15", *flags],
    )
    with patch.object(rev_gateway_service, "get_async_pubsub"), patch.object(
        rev_gateway_service, "setup_logging"
    ), patch.object(ReverseGateway, "run", autospec=True) as start:
        rev_gateway_service.run()

    gateway = start.call_args.args[0]
    assert gateway.config_receiver.config_timeout == expected
    assert gateway.auth.iam_timeout == 15
    assert gateway.dispatcher.dispatcher_manager.timeout == 90


@pytest.mark.parametrize(
    "bad_timeout", [0, -1, -10, False, True, 1.5, "10", None]
)
def test_reverse_gateway_rejects_invalid_config_timeout(bad_timeout):
    with patch(
        "trustgraph.rev_gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        with pytest.raises(ValueError, match="config_timeout"):
            ReverseGateway(
                websocket_uri="ws://localhost:7650/out",
                config_timeout=bad_timeout,
            )
