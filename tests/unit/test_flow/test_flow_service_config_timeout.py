"""
Tests for configurable config service timeout in the flow service Processor
and AsyncConfigClient.
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.flow.service.service import (
    AsyncConfigClient,
    CONFIG_TIMEOUT,
    Processor,
)


def _make_processor(**params):
    """Instantiate flow service Processor with base messaging setup stubbed."""
    with patch(
        "trustgraph.flow.service.service.WorkspaceProcessor.__init__",
        return_value=None,
    ):
        proc = Processor(id="test-flow-svc", **params)
    proc.config_timeout = params.get("config_timeout", 60)
    proc.async_backend = MagicMock()
    proc.config_request_queue = "request:tg:config"
    proc.config_response_queue = "response:tg:config"
    return proc


class TestFlowServiceConfigTimeout:

    def test_add_args_default_config_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args([])
        assert args.config_timeout == 60

    def test_add_args_custom_config_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args(["--config-timeout", "120"])
        assert args.config_timeout == 120

    @pytest.mark.asyncio
    async def test_async_config_client_default_timeout(self):
        rr = MagicMock()
        rr.request = AsyncMock(
            return_value=MagicMock(error=None, values=[], directory=[], config={})
        )
        client = AsyncConfigClient(rr)

        assert client.timeout == CONFIG_TIMEOUT
        assert client.timeout == 10

        await client.get("default", "flow", "k")
        assert rr.request.call_args.kwargs["timeout"] == 10

    @pytest.mark.asyncio
    async def test_async_config_client_custom_timeout_and_override(self):
        rr = MagicMock()
        rr.request = AsyncMock(
            return_value=MagicMock(error=None, values=[], directory=[], config={})
        )
        client = AsyncConfigClient(rr, timeout=45)

        assert client.timeout == 45

        await client.get("default", "flow", "k")
        assert rr.request.call_args.kwargs["timeout"] == 45

        await client.workspaces_for_type("flow")
        assert rr.request.call_args.kwargs["timeout"] == 45

        await client.put("default", "flow", "k", "v", timeout=25)
        assert rr.request.call_args.kwargs["timeout"] == 25

    @pytest.mark.parametrize("bad_value", [0, -1, -10, False, True, 1.5])
    def test_async_config_client_rejects_invalid_timeout(self, bad_value):
        with pytest.raises(ValueError, match="timeout"):
            AsyncConfigClient(MagicMock(), timeout=bad_value)

    @pytest.mark.parametrize("bad_value", [0, -1, -10, False, True])
    def test_processor_rejects_invalid_config_timeout(self, bad_value):
        with pytest.raises(ValueError, match="config_timeout"):
            _make_processor(config_timeout=bad_value)

    @pytest.mark.asyncio
    async def test_processor_start_threads_config_timeout(self):
        proc = _make_processor(config_timeout=90)

        fake_rr = MagicMock()
        fake_rr.request = AsyncMock(
            return_value=MagicMock(error=None, values=[])
        )
        fake_flow = MagicMock()
        fake_flow.ensure_existing_flow_topics = AsyncMock()

        with patch(
            "trustgraph.flow.service.service.RequestResponseClient.create",
            new=AsyncMock(return_value=fake_rr),
        ) as mock_create, patch(
            "trustgraph.flow.service.service.FlowConfig",
            return_value=fake_flow,
        ), patch(
            "trustgraph.flow.service.service.WorkspaceProcessor.start",
            new=AsyncMock(),
        ):
            await proc.start()

        assert mock_create.call_args.kwargs["default_timeout"] == 90
        assert proc.config_client.timeout == 90
        assert fake_rr.request.call_args.kwargs["timeout"] == 90
