"""
Tests for configurable idle timeout on the action worker Processor.
"""

import argparse
from unittest.mock import MagicMock, patch

import pytest

from trustgraph.execution.action_worker.service import (
    DEFAULT_IDLE_TIMEOUT,
    Processor,
)


def _make_processor(**params):
    """Instantiate action worker Processor with messaging/base setup stubbed."""
    with patch(
        "trustgraph.execution.action_worker.service.ActionService.__init__",
        return_value=None,
    ), patch.object(
        Processor, "register_specification", return_value=None,
    ), patch.object(
        Processor, "register_config_handler", return_value=None,
    ):
        return Processor(id="test-action-worker", **params)


class TestActionWorkerIdleTimeout:

    def test_add_args_default_idle_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args([])
        assert args.idle_timeout == DEFAULT_IDLE_TIMEOUT
        assert args.idle_timeout == 90

    def test_add_args_custom_idle_timeout(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)

        args = parser.parse_args(["--idle-timeout", "240"])
        assert args.idle_timeout == 240

    def test_processor_default_idle_timeout(self):
        proc = _make_processor()

        assert proc._idle_timeout == DEFAULT_IDLE_TIMEOUT
        assert proc._idle_timeout == 90

    def test_processor_custom_idle_timeout_schedules_timer(self):
        proc = _make_processor(idle_timeout=180)

        assert proc._idle_timeout == 180

        fake_loop = MagicMock()
        fake_handle = MagicMock()
        fake_loop.call_later.return_value = fake_handle

        with patch(
            "trustgraph.execution.action_worker.service.asyncio.get_event_loop",
            return_value=fake_loop,
        ):
            proc._reset_timer(("run-1", "step-1"), MagicMock())

        fake_loop.call_later.assert_called_once()
        scheduled_delay = fake_loop.call_later.call_args[0][0]
        assert scheduled_delay == 180

    def test_cli_arg_threads_into_processor(self):
        parser = argparse.ArgumentParser()
        Processor.add_args(parser)
        args = vars(parser.parse_args(["--idle-timeout", "150"]))

        proc = _make_processor(idle_timeout=args["idle_timeout"])
        assert proc._idle_timeout == 150

    @pytest.mark.parametrize("bad_value", [0, -1, -15, False, True])
    def test_processor_rejects_non_positive_idle_timeout(self, bad_value):
        with pytest.raises(ValueError, match="idle_timeout"):
            _make_processor(idle_timeout=bad_value)
