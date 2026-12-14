"""
Unit tests for trustgraph.cli.load_retry: which errors are retried, and the
retry loop shared by the bulk loaders.
"""

import asyncio
from unittest.mock import MagicMock, call

import pytest
from rdflib.plugins.parsers.notation3 import BadSyntax
from websockets.datastructures import Headers
from websockets.exceptions import (
    ConnectionClosedError, ConnectionClosedOK, InvalidStatus, InvalidURI,
)
from websockets.frames import Close
from websockets.http11 import Response

from trustgraph.cli.load_retry import is_transient, run_with_retries


def http_status(code):
    return InvalidStatus(Response(code, "", Headers()))


def keepalive_timeout():
    return ConnectionClosedError(
        Close(1011, "keepalive ping timeout"), None,
    )


class TestIsTransient:

    @pytest.mark.parametrize("error", [
        ConnectionRefusedError("refused"),
        ConnectionResetError("reset"),
        TimeoutError("timed out"),
        asyncio.TimeoutError(),
        keepalive_timeout(),
        ConnectionClosedOK(Close(1000, ""), None),
        http_status(500),
        http_status(503),
    ])
    def test_retried(self, error):
        assert is_transient(error)

    @pytest.mark.parametrize("error", [
        FileNotFoundError("no such file"),
        IsADirectoryError("is a directory"),
        PermissionError("permission denied"),
        BadSyntax("", 0, "", 0, "bad"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        http_status(401),
        http_status(403),
        http_status(404),
        InvalidURI("nope", "not a ws URI"),
        ValueError("bad value"),
        Exception("anything else"),
    ])
    def test_not_retried(self, error):
        assert not is_transient(error)


def make_loader(outcomes, progress=None):
    """A loader whose run() returns or raises each outcome in turn.

    progress, if given, is the value of loader.completed after each call.
    """
    loader = MagicMock()
    loader.completed = 0
    calls = iter(zip(outcomes, progress or [0] * len(outcomes)))

    def run():
        outcome, done = next(calls)
        loader.completed = done
        if isinstance(outcome, BaseException):
            raise outcome

    loader.run.side_effect = run
    return loader


class TestRunWithRetries:

    def test_success_first_time_does_not_sleep(self):
        loader = make_loader([None])
        sleep = MagicMock()

        run_with_retries(loader, max_retries=3, retry_delay=10, sleep=sleep)

        assert loader.run.call_count == 1
        sleep.assert_not_called()

    def test_transient_error_is_retried_after_the_delay(self):
        loader = make_loader([ConnectionRefusedError("refused"), None])
        sleep = MagicMock()

        run_with_retries(loader, max_retries=3, retry_delay=7, sleep=sleep)

        assert loader.run.call_count == 2
        sleep.assert_called_once_with(7)

    def test_permanent_error_is_raised_without_retrying(self):
        loader = make_loader([FileNotFoundError("missing.ttl")])
        sleep = MagicMock()

        with pytest.raises(FileNotFoundError):
            run_with_retries(loader, max_retries=3, retry_delay=10,
                             sleep=sleep)

        assert loader.run.call_count == 1
        sleep.assert_not_called()

    def test_gives_up_after_max_retries(self):
        loader = make_loader([keepalive_timeout()] * 10)
        sleep = MagicMock()

        with pytest.raises(ConnectionClosedError):
            run_with_retries(loader, max_retries=3, retry_delay=10,
                             sleep=sleep)

        # The first attempt and three retries.
        assert loader.run.call_count == 4
        assert sleep.call_args_list == [call(10)] * 3

    def test_zero_retries_fails_on_first_error(self):
        loader = make_loader([ConnectionResetError("reset")])

        with pytest.raises(ConnectionResetError):
            run_with_retries(loader, max_retries=0, retry_delay=10,
                             sleep=MagicMock())

        assert loader.run.call_count == 1

    def test_retry_count_restarts_when_a_retry_gets_further(self):
        # Each failure happens one file further on than the previous one,
        # so the loader keeps going even though there are more failures in
        # total than max_retries.
        failures = [ConnectionResetError("reset")] * 4
        loader = make_loader(failures + [None], progress=[1, 2, 3, 4, 5])

        run_with_retries(loader, max_retries=1, retry_delay=10,
                         sleep=MagicMock())

        assert loader.run.call_count == 5

    def test_failures_without_progress_use_up_the_retries(self):
        loader = make_loader([ConnectionResetError("reset")] * 3,
                             progress=[2, 2, 2])

        with pytest.raises(ConnectionResetError):
            run_with_retries(loader, max_retries=1, retry_delay=10,
                             sleep=MagicMock())

        # The first attempt finishes two files before failing; its one
        # retry finishes nothing more, so the loader gives up there.
        assert loader.run.call_count == 2
