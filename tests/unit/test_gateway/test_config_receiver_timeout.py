"""
Unit tests for configurable config request timeout in Gateway ConfigReceiver
(trustgraph-flow/trustgraph/gateway/config/receiver.py and gateway/service.py).
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from trustgraph.gateway.config.receiver import ConfigReceiver
from trustgraph.gateway.service import Api


def test_config_receiver_default_and_custom_timeout():
    default_receiver = ConfigReceiver(Mock())
    assert default_receiver.config_timeout == 10

    custom_receiver = ConfigReceiver(Mock(), config_timeout=25)
    assert custom_receiver.config_timeout == 25


@pytest.mark.asyncio
async def test_fetch_and_apply_workspace_forwards_configured_timeout():
    receiver = ConfigReceiver(Mock(), config_timeout=35)

    mock_client = AsyncMock()
    mock_client.request = AsyncMock(
        return_value=SimpleNamespace(error=None, version=1, config={"flow": {}})
    )
    receiver._create_config_client = AsyncMock(return_value=mock_client)

    await receiver.fetch_and_apply_workspace("default")

    mock_client.request.assert_awaited_once()
    _, kwargs = mock_client.request.call_args
    assert kwargs["timeout"] == 35
    mock_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_fetch_all_workspaces_forwards_configured_timeout():
    receiver = ConfigReceiver(Mock(), config_timeout=42)

    ws_resp = SimpleNamespace(
        error=None,
        values=[SimpleNamespace(key="default")],
    )
    flows_resp = SimpleNamespace(
        error=None,
        values=[SimpleNamespace(workspace="ws-1")],
    )

    mock_client = AsyncMock()
    mock_client.request = AsyncMock(side_effect=[ws_resp, flows_resp])
    receiver._create_config_client = AsyncMock(return_value=mock_client)
    receiver.fetch_and_apply_workspace = AsyncMock()

    await receiver.fetch_all_workspaces()

    assert mock_client.request.await_count == 2
    for call in mock_client.request.call_args_list:
        assert call.kwargs["timeout"] == 42
    mock_client.close.assert_awaited_once()


def test_api_threads_config_timeout_into_config_receiver():
    with patch(
        "trustgraph.gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        default_api = Api()
        assert default_api.config_receiver.config_timeout == 10

        custom_api = Api(config_timeout=28)
        assert custom_api.config_receiver.config_timeout == 28


def test_gateway_cli_parses_config_timeout(monkeypatch):
    import sys
    from trustgraph.gateway import service as gateway_service

    captured = {}

    class FakeApi:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def run(self):
            pass

    monkeypatch.setattr(
        sys,
        "argv",
        ["api-gateway", "--config-timeout", "33", "--no-metrics"],
    )
    with patch.object(gateway_service, "setup_logging"), patch.object(
        gateway_service, "Api", FakeApi
    ):
        gateway_service.run()

    assert captured["config_timeout"] == 33


@pytest.mark.parametrize("bad_timeout", [0, -1, -10, False, True, 1.5, "10"])
def test_config_receiver_rejects_invalid_timeout(bad_timeout):
    with pytest.raises(ValueError, match="config_timeout"):
        ConfigReceiver(Mock(), config_timeout=bad_timeout)


@pytest.mark.parametrize("bad_timeout", [0, -1, False, True, 1.5])
def test_api_rejects_invalid_config_timeout(bad_timeout):
    with patch(
        "trustgraph.gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        with pytest.raises(ValueError, match="config_timeout"):
            Api(config_timeout=bad_timeout)
