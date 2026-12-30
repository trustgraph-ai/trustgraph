"""
Unit tests for configurable IAM request timeout in Gateway IamAuth
(trustgraph-flow/trustgraph/gateway/auth.py, gateway/service.py, and
rev_gateway/service.py).
"""

import sys
from unittest.mock import AsyncMock, Mock, patch

import pytest

from trustgraph.gateway.auth import IamAuth, Identity, default_iam_timeout
from trustgraph.gateway.service import Api
from trustgraph.rev_gateway.service import ReverseGateway


def test_iam_auth_default_and_custom_timeout():
    assert default_iam_timeout == 10

    default_auth = IamAuth(Mock())
    assert default_auth.iam_timeout == 10

    custom_auth = IamAuth(Mock(), iam_timeout=25)
    assert custom_auth.iam_timeout == 25


@pytest.mark.asyncio
async def test_make_client_forwards_default_timeout():
    auth = IamAuth(Mock(), iam_timeout=27)

    with patch(
        "trustgraph.gateway.auth.RequestResponseClient.create",
        new=AsyncMock(return_value=Mock()),
    ) as mock_create, patch(
        "trustgraph.gateway.auth._make_impl_wrapper",
        return_value=Mock(),
    ):
        await auth._make_client()

    mock_create.assert_awaited_once()
    assert mock_create.call_args.kwargs["default_timeout"] == 27


@pytest.mark.asyncio
async def test_fetch_signing_key_forwards_configured_timeout():
    auth = IamAuth(Mock(), iam_timeout=31)
    mock_client = Mock(
        get_signing_key_public=AsyncMock(return_value="-----BEGIN PUBLIC KEY-----")
    )

    async def fake_with_client(op):
        return await op(mock_client)

    with patch.object(auth, "_with_client", side_effect=fake_with_client):
        ok = await auth._fetch_signing_key()

    assert ok is True
    mock_client.get_signing_key_public.assert_awaited_once_with(timeout=31)


@pytest.mark.asyncio
async def test_authenticate_anonymous_forwards_configured_timeout():
    auth = IamAuth(Mock(), iam_timeout=32)
    mock_client = Mock(
        authenticate_anonymous=AsyncMock(
            return_value=("anon", "default", ["reader"]),
        )
    )

    async def fake_with_client(op):
        return await op(mock_client)

    with patch.object(auth, "_with_client", side_effect=fake_with_client):
        identity = await auth._authenticate_anonymous(
            request_id="req-1", client_ip="127.0.0.1",
        )

    assert identity.handle == "anon"
    mock_client.authenticate_anonymous.assert_awaited_once_with(
        request_id="req-1", client_ip="127.0.0.1", timeout=32,
    )


@pytest.mark.asyncio
async def test_resolve_api_key_forwards_configured_timeout():
    auth = IamAuth(Mock(), iam_timeout=33)
    mock_client = Mock(
        resolve_api_key=AsyncMock(
            return_value=("user-1", "default", ["admin"]),
        )
    )

    async def fake_with_client(op):
        return await op(mock_client)

    with patch.object(auth, "_with_client", side_effect=fake_with_client):
        identity = await auth._resolve_api_key(
            "tg_secret", request_id="req-2", client_ip="127.0.0.1",
        )

    assert identity.handle == "user-1"
    mock_client.resolve_api_key.assert_awaited_once_with(
        "tg_secret", request_id="req-2", client_ip="127.0.0.1", timeout=33,
    )


@pytest.mark.asyncio
async def test_authorise_forwards_configured_timeout():
    auth = IamAuth(Mock(), iam_timeout=34)
    mock_client = Mock(
        authorise=AsyncMock(return_value=(True, 30)),
    )

    async def fake_with_client(op):
        return await op(mock_client)

    identity = Identity(
        handle="user-1",
        default_workspace="default",
        principal_id="user-1",
        source="api-key",
    )

    with patch.object(auth, "_with_client", side_effect=fake_with_client):
        await auth.authorise(
            identity, "flow.read", {"workspace": "default"}, {"id": "f1"},
            request_id="req-3", client_ip="127.0.0.1",
        )

    mock_client.authorise.assert_awaited_once_with(
        "user-1", "flow.read", {"workspace": "default"}, {"id": "f1"},
        request_id="req-3", client_ip="127.0.0.1", timeout=34,
    )


def test_api_threads_iam_timeout_into_iam_auth():
    with patch(
        "trustgraph.gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        default_api = Api()
        assert default_api.auth.iam_timeout == 10

        custom_api = Api(iam_timeout=28)
        assert custom_api.auth.iam_timeout == 28


def test_gateway_cli_parses_iam_timeout(monkeypatch):
    from trustgraph.gateway import service as gateway_service

    captured = {}

    class FakeApi:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def run(self):
            pass

    monkeypatch.setattr(sys, "argv", ["api-gateway", "--no-metrics"])
    with patch.object(gateway_service, "setup_logging"), patch.object(
        gateway_service, "Api", FakeApi
    ):
        gateway_service.run()

    assert captured["iam_timeout"] == 10

    captured.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        ["api-gateway", "--iam-timeout", "37", "--no-metrics"],
    )
    with patch.object(gateway_service, "setup_logging"), patch.object(
        gateway_service, "Api", FakeApi
    ):
        gateway_service.run()

    assert captured["iam_timeout"] == 37


def test_reverse_gateway_threads_iam_timeout_into_iam_auth():
    with patch(
        "trustgraph.rev_gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        default_gw = ReverseGateway(websocket_uri="ws://localhost:7650/out")
        assert default_gw.auth.iam_timeout == 10

        custom_gw = ReverseGateway(
            websocket_uri="ws://localhost:7650/out",
            iam_timeout=29,
        )
        assert custom_gw.auth.iam_timeout == 29


def test_reverse_gateway_cli_parses_iam_timeout(monkeypatch):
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

    assert captured["iam_timeout"] == 10

    captured.clear()
    monkeypatch.setattr(
        sys,
        "argv",
        ["reverse-gateway", "--iam-timeout", "41"],
    )
    with patch.object(rev_gateway_service, "setup_logging"), patch.object(
        rev_gateway_service, "ReverseGateway", FakeReverseGateway
    ), patch.object(rev_gateway_service.asyncio, "run"):
        rev_gateway_service.run()

    assert captured["iam_timeout"] == 41


@pytest.mark.parametrize(
    "bad_timeout", [0, -1, -10, False, True, 1.5, "10", None]
)
def test_iam_auth_rejects_invalid_timeout(bad_timeout):
    with pytest.raises(ValueError, match="iam_timeout"):
        IamAuth(Mock(), iam_timeout=bad_timeout)


@pytest.mark.parametrize(
    "bad_timeout", [0, -1, False, True, 1.5, "10", None]
)
def test_api_rejects_invalid_iam_timeout(bad_timeout):
    with patch(
        "trustgraph.gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        with pytest.raises(ValueError, match="iam_timeout"):
            Api(iam_timeout=bad_timeout)


@pytest.mark.parametrize(
    "bad_timeout", [0, -1, False, True, 1.5, "10", None]
)
def test_reverse_gateway_rejects_invalid_iam_timeout(bad_timeout):
    with patch(
        "trustgraph.rev_gateway.service.get_async_pubsub",
        return_value=Mock(),
    ):
        with pytest.raises(ValueError, match="iam_timeout"):
            ReverseGateway(
                websocket_uri="ws://localhost:7650/out",
                iam_timeout=bad_timeout,
            )
