"""
Tests for configurable workspace config timeout on the no-auth IAM Processor.
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.iam.noauth.service import (
    Processor,
    default_workspace_config_timeout,
)


def _make_processor(**params):
    """Instantiate no-auth IAM Processor with base messaging setup stubbed."""
    with patch(
        "trustgraph.iam.noauth.service.AsyncProcessor.__init__",
        return_value=None,
    ):
        return Processor(id="test-iam-noauth", **params)


class TestNoAuthWorkspaceConfigTimeout:

    def test_add_args_default_workspace_config_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args([])
        assert args.workspace_config_timeout == default_workspace_config_timeout
        assert args.workspace_config_timeout == 10

    def test_add_args_custom_workspace_config_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args(["--workspace-config-timeout", "45"])
        assert args.workspace_config_timeout == 45

    def test_processor_default_workspace_config_timeout(self):
        proc = _make_processor()

        assert proc.workspace_config_timeout == default_workspace_config_timeout
        assert proc.workspace_config_timeout == 10

    @pytest.mark.asyncio
    async def test_ensure_workspace_registered_forwards_configured_timeout(self):
        proc = _make_processor(workspace_config_timeout=35)

        fake_client = MagicMock()
        fake_client.request = AsyncMock(return_value=MagicMock(error=None))
        fake_client.close = AsyncMock()
        proc._create_config_client = AsyncMock(return_value=fake_client)

        await proc._ensure_workspace_registered("ws-1")

        fake_client.request.assert_awaited_once()
        assert fake_client.request.call_args.kwargs["timeout"] == 35
        fake_client.close.assert_awaited_once()

    def test_cli_arg_threads_into_processor(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)
        args = vars(parser.parse_args(["--workspace-config-timeout", "75"]))

        proc = _make_processor(
            workspace_config_timeout=args["workspace_config_timeout"]
        )
        assert proc.workspace_config_timeout == 75

    @pytest.mark.parametrize("bad_value", [0, -1, -10, False, True, 1.5])
    def test_processor_rejects_invalid_workspace_config_timeout(self, bad_value):
        with pytest.raises(ValueError, match="workspace_config_timeout"):
            _make_processor(workspace_config_timeout=bad_value)
