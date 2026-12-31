"""
Unit tests for configurable dispatcher shutdown timeout and validation in
SocketEndpoint, EndpointManager, and gateway service.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from trustgraph.gateway.endpoint.manager import (
    EndpointManager,
    _RoutedSocketEndpoint,
)
from trustgraph.gateway.endpoint.socket import (
    SocketEndpoint,
    default_shutdown_timeout,
)
from trustgraph.gateway.service import Api, run


def test_default_shutdown_timeout_constant_and_socket_endpoint_storage():
    assert default_shutdown_timeout == 5.0

    ep_default = SocketEndpoint("/ws", MagicMock(), AsyncMock(), capability="graph:read")
    assert ep_default.shutdown_timeout == 5.0

    ep_custom = SocketEndpoint(
        "/ws", MagicMock(), AsyncMock(), capability="graph:read", shutdown_timeout=12.5,
    )
    assert ep_custom.shutdown_timeout == 12.5


@pytest.mark.asyncio
async def test_socket_endpoint_passes_configured_shutdown_timeout_on_exception_group():
    dispatcher = AsyncMock()
    dispatcher.run = AsyncMock(side_effect=RuntimeError("boom"))
    dispatcher.receive = AsyncMock()
    dispatcher.destroy = AsyncMock()

    async def dispatcher_factory(ws, running, params):
        return dispatcher

    ws = AsyncMock(spec=web.WebSocketResponse)
    ws.prepare = AsyncMock()
    ws.close = AsyncMock()
    ws.closed = False

    async def empty_iter(self):
        if False:
            yield None

    ws.__aiter__ = empty_iter

    request = MagicMock()
    request.query = {}
    request.match_info = {}

    ep = SocketEndpoint(
        "/ws",
        MagicMock(),
        dispatcher_factory,
        capability="graph:read",
        in_band_auth=True,
        shutdown_timeout=2.25,
    )

    seen_timeouts = []
    real_wait_for = asyncio.wait_for

    async def spy_wait_for(coro, timeout=None):
        seen_timeouts.append(timeout)
        return await real_wait_for(coro, timeout=timeout)

    with patch(
        "trustgraph.gateway.endpoint.socket.web.WebSocketResponse",
        return_value=ws,
    ), patch(
        "trustgraph.gateway.endpoint.socket.asyncio.wait_for",
        side_effect=spy_wait_for,
    ):
        await ep.handle(request)

    assert seen_timeouts == [2.25]


def test_endpoint_manager_threads_socket_shutdown_timeout():
    dm = MagicMock()
    auth = MagicMock()
    mgr = EndpointManager(
        dispatcher_manager=dm,
        auth=auth,
        prometheus_url="http://prometheus:9090/",
        socket_shutdown_timeout=8.5,
    )
    assert mgr.socket_shutdown_timeout == 8.5

    socket_eps = [ep for ep in mgr.endpoints if isinstance(ep, SocketEndpoint)]
    routed_eps = [ep for ep in mgr.endpoints if isinstance(ep, _RoutedSocketEndpoint)]
    assert len(socket_eps) == 1
    assert socket_eps[0].shutdown_timeout == 8.5
    assert len(routed_eps) == 2
    assert all(ep.shutdown_timeout == 8.5 for ep in routed_eps)


@patch("trustgraph.gateway.service.AuditPublisher")
@patch("trustgraph.gateway.service.EndpointManager")
@patch("trustgraph.gateway.service.DispatcherManager")
@patch("trustgraph.gateway.service.ConfigReceiver")
@patch("trustgraph.gateway.service.IamAuth")
@patch("trustgraph.gateway.service.get_async_pubsub")
def test_api_threads_socket_shutdown_timeout(
    mock_pubsub, mock_auth, mock_receiver, mock_dm, mock_em, mock_audit,
):
    Api(socket_shutdown_timeout=7.5)
    assert mock_em.call_args.kwargs["socket_shutdown_timeout"] == 7.5


def test_gateway_cli_parses_socket_shutdown_timeout():
    with patch("sys.argv", ["api-gateway", "--socket-shutdown-timeout", "9.5"]), \
         patch("trustgraph.gateway.service.setup_logging"), \
         patch("trustgraph.gateway.service.start_http_server"), \
         patch("trustgraph.gateway.service.Api") as mock_api:
        run()
    assert mock_api.call_args.kwargs["socket_shutdown_timeout"] == 9.5


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -2.5, False, True, float("inf"), float("-inf"), float("nan"), "5.0", None],
)
def test_socket_endpoint_rejects_invalid_shutdown_timeout(bad_timeout):
    with pytest.raises(ValueError, match="shutdown_timeout"):
        SocketEndpoint(
            "/ws", MagicMock(), AsyncMock(), capability="graph:read", shutdown_timeout=bad_timeout,
        )


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -2.5, False, True, float("inf"), float("-inf"), float("nan"), "5.0", None],
)
def test_endpoint_manager_rejects_invalid_socket_shutdown_timeout(bad_timeout):
    with pytest.raises(ValueError, match="shutdown_timeout"):
        EndpointManager(
            dispatcher_manager=MagicMock(),
            auth=MagicMock(),
            prometheus_url="http://prometheus:9090/",
            socket_shutdown_timeout=bad_timeout,
        )
