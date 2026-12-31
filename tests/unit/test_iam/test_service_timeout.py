"""
Unit tests for configurable workspace config timeout in IAM service
(trustgraph-flow/trustgraph/iam/service/service.py).
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.iam.service.service import Processor


def _make_processor(**overrides):
    params = {
        "id": "test-iam-svc",
        "bootstrap_mode": "bootstrap",
    }
    params.update(overrides)
    with patch(
        "trustgraph.iam.service.service.AsyncProcessor.__init__",
        return_value=None,
    ), patch(
        "trustgraph.iam.service.service.resolve_cassandra_config",
        return_value=(["localhost"], None, None, "iam", 1),
    ), patch(
        "trustgraph.iam.service.service.AuditPublisher",
        return_value=MagicMock(),
    ), patch(
        "trustgraph.iam.service.service.IamService",
        return_value=MagicMock(),
    ):
        return Processor(**params)


def test_add_args_default_workspace_config_timeout():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    args = parser.parse_args([])
    assert args.workspace_config_timeout == 10


def test_add_args_custom_workspace_config_timeout():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)

    args = parser.parse_args(["--workspace-config-timeout", "45"])
    assert args.workspace_config_timeout == 45


def test_processor_stores_default_and_custom_timeout():
    default_proc = _make_processor()
    assert default_proc.workspace_config_timeout == 10

    custom_proc = _make_processor(workspace_config_timeout=30)
    assert custom_proc.workspace_config_timeout == 30


@pytest.mark.asyncio
async def test_config_put_forwards_configured_timeout():
    proc = _make_processor(workspace_config_timeout=25)
    mock_client = AsyncMock()
    proc._create_config_client = AsyncMock(return_value=mock_client)

    await proc._ensure_workspace_registered("ws-alpha")

    mock_client.request.assert_awaited_once()
    _, kwargs = mock_client.request.call_args
    assert kwargs["timeout"] == 25
    mock_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_config_delete_forwards_configured_timeout():
    proc = _make_processor(workspace_config_timeout=40)
    mock_client = AsyncMock()
    proc._create_config_client = AsyncMock(return_value=mock_client)

    await proc._announce_workspace_deleted("ws-alpha")

    mock_client.request.assert_awaited_once()
    _, kwargs = mock_client.request.call_args
    assert kwargs["timeout"] == 40
    mock_client.close.assert_awaited_once()


@pytest.mark.parametrize("bad_timeout", [0, -1, -10, False, True, 1.5, "10"])
def test_processor_rejects_invalid_workspace_config_timeout(bad_timeout):
    with pytest.raises(ValueError, match="workspace_config_timeout"):
        _make_processor(workspace_config_timeout=bad_timeout)
