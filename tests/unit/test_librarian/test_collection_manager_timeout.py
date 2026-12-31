"""
Unit tests for configurable config-service timeout in librarian CollectionManager.
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.librarian.collection_manager import CollectionManager
from trustgraph.librarian.service import Processor
from trustgraph.schema import ConfigRequest, ConfigResponse


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs, expected_timeout", [
    ({}, 60),
    ({"config_timeout": 15}, 15),
    ({"config_timeout": 180}, 180),
])
async def test_collection_manager_uses_configured_timeout(
    kwargs, expected_timeout,
):
    config_client = MagicMock()
    config_client.request = AsyncMock(return_value=ConfigResponse(values=[]))

    manager = CollectionManager(config_client=config_client, **kwargs)
    req = ConfigRequest(operation="list", workspace="default", type="collection")

    await manager.send_config_request(req)

    config_client.request.assert_awaited_once_with(req, timeout=expected_timeout)


@pytest.mark.unit
@pytest.mark.parametrize("timeout", [0, -5])
def test_collection_manager_rejects_nonpositive_timeout(timeout):
    with pytest.raises(ValueError, match="config_timeout must be positive"):
        CollectionManager(config_client=MagicMock(), config_timeout=timeout)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("args, expected_timeout", [
    ([], 60),
    (["--config-timeout", "25"], 25),
])
async def test_librarian_processor_threads_config_timeout_to_collection_manager(
    args, expected_timeout,
):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    parsed = vars(parser.parse_args(args))

    with patch("trustgraph.librarian.service.Librarian", return_value=MagicMock()):
        proc = Processor(taskgroup=MagicMock(), **parsed)

    mock_config_client = MagicMock()
    mock_config_client.request = AsyncMock(
        return_value=ConfigResponse(values=[]),
    )

    with (
        patch(
            "trustgraph.base.WorkspaceProcessor.start",
            new=AsyncMock(),
        ),
        patch(
            "trustgraph.librarian.service.RequestResponseClient.create",
            new=AsyncMock(return_value=mock_config_client),
        ),
    ):
        proc.async_backend = MagicMock()
        await proc.start()

    req = ConfigRequest(operation="list", workspace="default", type="collection")
    await proc.collection_manager.send_config_request(req)

    mock_config_client.request.assert_awaited_once_with(
        req, timeout=expected_timeout,
    )
