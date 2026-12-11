"""
Retry handling shared by the bulk loaders (tg-load-turtle, tg-load-knowledge).

A load is retried only when the failure is transient: the connection could
not be made, was dropped (including a keepalive timeout) or timed out, or the
gateway answered the WebSocket handshake with a 5xx status. Anything else
(a missing file, a syntax error in the data, a rejected token, an unknown
flow) fails the same way on every attempt, so the loader stops at once.

The loader is expected to remember which files it has finished (its
``completed`` attribute), so that a retry continues where the failure
happened instead of sending everything again. The retry count starts again
whenever a retry gets further than the previous attempt.
"""

import asyncio
import time

from websockets.exceptions import ConnectionClosed, InvalidStatus

DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_DELAY = 10

_TRANSIENT = (ConnectionError, TimeoutError, asyncio.TimeoutError,
              ConnectionClosed)


def is_transient(error):
    """True if retrying the load may succeed."""
    if isinstance(error, _TRANSIENT):
        return True
    if isinstance(error, InvalidStatus):
        return error.response.status_code >= 500
    return False


def run_with_retries(loader, max_retries=DEFAULT_MAX_RETRIES,
                     retry_delay=DEFAULT_RETRY_DELAY, sleep=None):
    """Call loader.run() until it succeeds.

    Retries transient failures up to max_retries times in a row, waiting
    retry_delay seconds before each retry. Re-raises the last error when it
    is not transient or the retries are used up. sleep defaults to
    time.sleep, looked up at call time so that tests can patch it.
    """
    if sleep is None:
        sleep = time.sleep

    failures = 0
    progress = getattr(loader, "completed", None)

    while True:
        try:
            loader.run()
            return
        except Exception as e:
            now = getattr(loader, "completed", None)
            if now != progress:
                # This attempt finished at least one more file.
                failures = 0
                progress = now

            if not is_transient(e) or failures >= max_retries:
                raise

            failures += 1
            print(f"Exception: {e}", flush=True)
            print(f"Will retry in {retry_delay} s "
                  f"({failures}/{max_retries})...", flush=True)

        sleep(retry_delay)
