"""
Unit tests for configurable idle timeout and validation on
RemoteActionService.
"""

import argparse
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from trustgraph.base.remote_action_invocation import RemoteActionInvocation
from trustgraph.base.remote_action_service import (
    DEFAULT_IDLE_TIMEOUT,
    RemoteActionService,
)


def _make_service(**params):
    """Instantiate RemoteActionService with AsyncProcessor.__init__ stubbed."""
    with patch(
        "trustgraph.base.remote_action_service.AsyncProcessor.__init__",
        return_value=None,
    ):
        return RemoteActionService(id="test-remote-action", **params)


class TestRemoteActionServiceIdleTimeout:

    def test_add_args_default_idle_timeout(self):
        parser = argparse.ArgumentParser()
        RemoteActionService.add_args(parser)

        args = parser.parse_args([])
        assert args.idle_timeout == DEFAULT_IDLE_TIMEOUT
        assert args.idle_timeout == 90

    def test_add_args_custom_idle_timeout(self):
        parser = argparse.ArgumentParser()
        RemoteActionService.add_args(parser)

        args = parser.parse_args(["--idle-timeout", "240"])
        assert args.idle_timeout == 240

    def test_service_default_idle_timeout(self):
        svc = _make_service()

        assert svc._idle_timeout == DEFAULT_IDLE_TIMEOUT
        assert svc._idle_timeout == 90

    def test_service_custom_idle_timeout_schedules_timer(self):
        svc = _make_service(idle_timeout=180)

        assert svc._idle_timeout == 180

        fake_loop = MagicMock()
        fake_handle = MagicMock()
        fake_loop.call_later.return_value = fake_handle

        with patch(
            "trustgraph.base.remote_action_service.asyncio.get_event_loop",
            return_value=fake_loop,
        ):
            svc._reset_timer(("run-1", "step-1"))

        fake_loop.call_later.assert_called_once()
        scheduled_delay = fake_loop.call_later.call_args[0][0]
        assert scheduled_delay == 180

    @pytest.mark.asyncio
    async def test_on_timeout_reports_configured_idle_timeout(self):
        svc = _make_service(idle_timeout=135)
        svc._producer_handle = AsyncMock()

        key = ("run-1", "step-1")
        svc._invocations[key] = RemoteActionInvocation(
            run_id="run-1",
            step_id="step-1",
            user_context=None,
            input_ports={},
            output_ports={"output": {"artifact-type": "TextBlobArtifact"}},
            sender=AsyncMock(),
        )

        await svc._on_timeout(key)

        svc._producer_handle.send.assert_awaited_once()
        response = svc._producer_handle.send.call_args[0][0]
        assert response.error is not None
        assert response.error.type == "timeout"
        assert "135s" in response.error.message
        assert response.is_final is True
        assert key not in svc._invocations

    def test_cli_arg_threads_into_service(self):
        parser = argparse.ArgumentParser()
        RemoteActionService.add_args(parser)
        args = vars(parser.parse_args(["--idle-timeout", "150"]))

        svc = _make_service(idle_timeout=args["idle_timeout"])
        assert svc._idle_timeout == 150

    @pytest.mark.parametrize(
        "bad_value",
        [
            0,
            -1,
            -15,
            False,
            True,
            1.5,
            float("inf"),
            float("-inf"),
            float("nan"),
            "90",
            None,
        ],
    )
    def test_service_rejects_invalid_idle_timeout_before_super_init(
        self, bad_value,
    ):
        with patch(
            "trustgraph.base.remote_action_service.AsyncProcessor.__init__",
            return_value=None,
        ) as mock_super_init:
            with pytest.raises(ValueError, match="idle_timeout"):
                RemoteActionService(
                    id="test-remote-action",
                    idle_timeout=bad_value,
                )

        mock_super_init.assert_not_called()

    @pytest.mark.parametrize(
        "module_path",
        [
            "trustgraph.action_service.erp_finance.service",
            "trustgraph.action_service.joke.service",
            "trustgraph.action_service.redact.service",
            "trustgraph.action_service.web.service",
        ],
    )
    def test_subclasses_inherit_idle_timeout_cli_arg(self, module_path):
        import importlib

        mod = importlib.import_module(module_path)
        parser = argparse.ArgumentParser()
        mod.Processor.add_args(parser)

        default_args = parser.parse_args([])
        assert default_args.idle_timeout == DEFAULT_IDLE_TIMEOUT

        custom_args = parser.parse_args(["--idle-timeout", "210"])
        assert custom_args.idle_timeout == 210

    def test_subclass_threads_and_validates_idle_timeout(self):
        from trustgraph.action_service.redact.service import Processor

        with patch(
            "trustgraph.base.remote_action_service.AsyncProcessor.__init__",
            return_value=None,
        ):
            proc = Processor(id="test-redact", idle_timeout=120)
            assert proc._idle_timeout == 120

            with pytest.raises(ValueError, match="idle_timeout"):
                Processor(id="test-redact", idle_timeout=0)
