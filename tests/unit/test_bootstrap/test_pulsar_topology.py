"""
Unit tests for trustgraph.bootstrap.initialisers.PulsarTopology

Verifies the Pulsar admin API request timeout is configurable, validated,
and forwarded to every requests.get/put call.
"""

from unittest.mock import MagicMock, patch

import pytest

from trustgraph.bootstrap.initialisers.pulsar_topology import (
    NAMESPACE_CONFIG,
    PulsarTopology,
    REQUEST_TIMEOUT,
)


def test_default_request_timeout():
    init = PulsarTopology()
    assert init.request_timeout == REQUEST_TIMEOUT
    assert init.request_timeout == 10


def test_request_timeout_override_is_stored():
    init = PulsarTopology(request_timeout=45)
    assert init.request_timeout == 45


@pytest.mark.parametrize("bad_value", [0, -1, -10, False, True, 1.5])
def test_rejects_invalid_request_timeout(bad_value):
    with pytest.raises(ValueError, match="request_timeout"):
        PulsarTopology(request_timeout=bad_value)


@pytest.mark.asyncio
async def test_run_forwards_configured_request_timeout():
    init = PulsarTopology(
        admin_url="http://pulsar:8080",
        tenant="tg",
        request_timeout=45,
    )

    def fake_get(url, **kwargs):
        resp = MagicMock()
        if url.endswith("/admin/v2/clusters"):
            resp.status_code = 200
            resp.json.return_value = ["standalone"]
            resp.raise_for_status = MagicMock()
        else:
            # Tenant and namespaces do not exist yet
            resp.status_code = 404
        return resp

    def fake_put(url, **kwargs):
        resp = MagicMock()
        resp.status_code = 204
        resp.text = ""
        return resp

    ctx = MagicMock()
    ctx.logger = MagicMock()

    with patch(
        "trustgraph.bootstrap.initialisers.pulsar_topology.requests.get",
        side_effect=fake_get,
    ) as mock_get, patch(
        "trustgraph.bootstrap.initialisers.pulsar_topology.requests.put",
        side_effect=fake_put,
    ) as mock_put:
        await init.run(ctx, None, "v1")

    # 1 tenant check + 1 cluster list + len(NAMESPACE_CONFIG) namespace checks
    assert mock_get.call_count == 2 + len(NAMESPACE_CONFIG)
    for call in mock_get.call_args_list:
        assert call.kwargs["timeout"] == 45

    # 1 tenant create + len(NAMESPACE_CONFIG) namespace creates
    assert mock_put.call_count == 1 + len(NAMESPACE_CONFIG)
    for call in mock_put.call_args_list:
        assert call.kwargs["timeout"] == 45
