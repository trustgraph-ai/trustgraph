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


def test_reverse_gateway_cli_parses_config_timeout(monkeypatch):
    from trustgraph.rev_gateway import service as rev_gateway_service

    captured = {}

    class FakeReverseGateway:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.url = "ws://localhost:7650/out"
            self.max_workers = 10

        def run(self):
            return None

    monkeypatch.setattr(sys, "argv", ["reverse-gateway"])
    with patch.object(rev_gateway_service, "setup_logging"), patch.object(
        rev_gateway_service, "ReverseGateway", FakeReverseGateway
    ), patch.object(rev_gateway_service.asyncio, "run"):
        rev_gateway_service.run()

    assert captured["config_timeout"] == 10

    captured.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        ["reverse-gateway", "--config-timeout", "41"],
    )
    with patch.object(rev_gateway_service, "setup_logging"), patch.object(
        rev_gateway_service, "ReverseGateway", FakeReverseGateway
    ), patch.object(rev_gateway_service.asyncio, "run"):
        rev_gateway_service.run()

    assert captured["config_timeout"] == 41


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
