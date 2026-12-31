"""
Unit tests for configurable timeout and validation in the AssetFeed
embeddings processor.
"""

import argparse
from unittest.mock import AsyncMock, patch

import pytest

from trustgraph.embeddings.assetfeed.processor import (
    Processor,
    default_timeout,
)


def _make_processor(**overrides):
    params = {
        "id": "test",
        "concurrency": 1,
        "api_key": "test-key",
        "taskgroup": AsyncMock(),
    }
    params.update(overrides)
    with patch(
        "trustgraph.base.async_processor.AsyncProcessor.__init__",
        return_value=None,
    ), patch(
        "trustgraph.base.embeddings_service.EmbeddingsService.__init__",
        return_value=None,
    ), patch(
        "trustgraph.embeddings.assetfeed.processor.httpx.AsyncClient"
    ) as mock_client:
        proc = Processor(**params)
    return proc, mock_client


def test_default_timeout_constant_and_cli_default():
    assert default_timeout == 60
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    args = parser.parse_args([])
    assert args.timeout == 60


def test_cli_parses_custom_timeout():
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    args = parser.parse_args(["--timeout", "12.5"])
    assert args.timeout == 12.5


def test_processor_default_and_custom_timeout_forwarded_to_httpx():
    proc_default, mock_default = _make_processor()
    assert proc_default.timeout == 60
    assert mock_default.call_args.kwargs["timeout"] == 60

    proc_custom, mock_custom = _make_processor(timeout=15.5)
    assert proc_custom.timeout == 15.5
    assert mock_custom.call_args.kwargs["timeout"] == 15.5


@pytest.mark.parametrize(
    "bad_timeout",
    [0, 0.0, -1, -5.5, False, True, float("inf"), float("-inf"), float("nan"), "60", None],
)
def test_processor_rejects_invalid_timeout(bad_timeout):
    with pytest.raises(ValueError, match="timeout"):
        _make_processor(timeout=bad_timeout)
