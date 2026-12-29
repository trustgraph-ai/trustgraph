"""
Tests for configurable aggregator timeout on the agent orchestrator Processor.
"""

import argparse
import time
from unittest.mock import patch

import pytest

from trustgraph.agent.orchestrator.aggregator import Aggregator, DEFAULT_TIMEOUT
from trustgraph.agent.orchestrator.service import Processor


def _make_processor(**params):
    """Instantiate orchestrator Processor with messaging/base setup stubbed."""
    with patch(
        "trustgraph.agent.orchestrator.service.AgentService.__init__",
        return_value=None,
    ), patch.object(
        Processor, "register_config_handler", return_value=None,
    ), patch.object(
        Processor, "register_specification", return_value=None,
    ):
        return Processor(id="test-agent-orchestrator", **params)


class TestOrchestratorAggregatorTimeout:

    def test_add_args_default_aggregator_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args([])
        assert args.aggregator_timeout == DEFAULT_TIMEOUT
        assert args.aggregator_timeout == 300

    def test_add_args_custom_aggregator_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args(["--aggregator-timeout", "450"])
        assert args.aggregator_timeout == 450

    def test_processor_default_aggregator_timeout(self):
        proc = _make_processor()

        assert proc.aggregator_timeout == DEFAULT_TIMEOUT
        assert proc.aggregator.timeout == DEFAULT_TIMEOUT

    def test_processor_custom_aggregator_timeout_wired_to_aggregator(self):
        proc = _make_processor(aggregator_timeout=120)

        assert proc.aggregator_timeout == 120
        assert proc.aggregator.timeout == 120

        proc.aggregator.register_fanout("corr-1", "parent-1", 2)
        proc.aggregator.correlations["corr-1"]["created_at"] = (
            time.time() - 130
        )

        stale = proc.aggregator.cleanup_stale()
        assert stale == ["corr-1"]

    def test_cli_arg_threads_into_processor_aggregator(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)
        args = vars(parser.parse_args(["--aggregator-timeout", "180"]))

        proc = _make_processor(aggregator_timeout=args["aggregator_timeout"])
        assert proc.aggregator_timeout == 180
        assert proc.aggregator.timeout == 180

    @pytest.mark.parametrize("bad_value", [0, -1, -30, False, True])
    def test_processor_rejects_non_positive_aggregator_timeout(self, bad_value):
        with pytest.raises(ValueError, match="aggregator_timeout"):
            _make_processor(aggregator_timeout=bad_value)

    @pytest.mark.parametrize("bad_value", [0, -1, -10, False, True])
    def test_aggregator_rejects_non_positive_timeout(self, bad_value):
        with pytest.raises(ValueError, match="timeout"):
            Aggregator(timeout=bad_value)
