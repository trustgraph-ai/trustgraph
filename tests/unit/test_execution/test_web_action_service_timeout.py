"""
Unit tests for configurable HTTP timeout in Web Remote Action Service
(trustgraph-flow/trustgraph/action_service/web/service.py).
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.action_service.web.service import Processor


def _make_processor(**overrides):
    params = {"id": "test-web-action"}
    params.update(overrides)
    with patch(
        "trustgraph.action_service.web.service.RemoteActionService.__init__",
        return_value=None,
    ):
        return Processor(**params)


def test_add_args_default_http_timeout():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    args = parser.parse_args([])
    assert args.http_timeout == 30.0


def test_add_args_custom_http_timeout():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    args = parser.parse_args(["--http-timeout", "12.5"])
    assert args.http_timeout == 12.5


def test_processor_stores_default_and_custom_http_timeout():
    default_proc = _make_processor()
    assert default_proc.http_timeout == 30.0

    custom_float = _make_processor(http_timeout=15.5)
    assert custom_float.http_timeout == 15.5

    custom_int = _make_processor(http_timeout=45)
    assert custom_int.http_timeout == 45.0


@pytest.mark.asyncio
async def test_search_forwards_configured_http_timeout():
    proc = _make_processor(http_timeout=12.5)
    proc.search_limiter.acquire = AsyncMock()

    mock_response = MagicMock()
    mock_response.text = "<html><body></body></html>"
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)

    with patch(
        "trustgraph.action_service.web.service.httpx.AsyncClient",
        return_value=mock_client,
    ):
        await proc._search({"query": [{"text": "trustgraph"}]})

    mock_client.post.assert_awaited_once()
    _, kwargs = mock_client.post.call_args
    assert kwargs["timeout"] == 12.5


@pytest.mark.asyncio
async def test_fetch_forwards_configured_http_timeout():
    proc = _make_processor(http_timeout=18.0)
    proc.fetch_limiter.acquire = AsyncMock()

    mock_response = MagicMock()
    mock_response.text = "<html><body><p>Hello</p></body></html>"
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)

    with patch.object(Processor, "_validate_fetch_url"), patch(
        "trustgraph.action_service.web.service.httpx.AsyncClient",
        return_value=mock_client,
    ):
        await proc._fetch({"url": [{"text": "https://example.com"}]})

    mock_client.get.assert_awaited_once()
    _, kwargs = mock_client.get.call_args
    assert kwargs["timeout"] == 18.0


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -5.5, False, True, float("inf"), float("-inf"), float("nan"), "30"],
)
def test_processor_rejects_invalid_http_timeout(bad_timeout):
    with pytest.raises(ValueError, match="http_timeout"):
        _make_processor(http_timeout=bad_timeout)
