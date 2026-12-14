"""
Bulk imports over a real WebSocket server.

The import loops read a plain (synchronous) iterator, as parsing a large
file does, and send each batch over one connection. They must:

- answer pings from a server that sends them, rather than starve the
  event loop until the import ends;
- not ping the server themselves: the TrustGraph gateway reads frames in
  order, so a pong can arrive minutes late during a large import;
- still fail, rather than hang, when the server stops reading.
"""

import asyncio
import json
import threading
import time
from unittest.mock import patch

import pytest
import websockets
from websockets.asyncio.server import serve

from trustgraph.api import Triple
from trustgraph.api.bulk_client import BulkClient


class Server:
    """Counts the items it receives.

    ``ping_interval``: the server pings this often (None: never).
    ``read_delay``: seconds to wait before reading each message (None:
    never read, as a stuck gateway).
    """

    def __init__(self, ping_interval=None, ping_timeout=None,
                 read_delay=0):
        self.ping_interval = ping_interval
        self.ping_timeout = ping_timeout
        self.read_delay = read_delay
        self.received = 0
        self.closed = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=asyncio.run,
                                        args=(self._main(),), daemon=True)

    async def _handler(self, ws):
        try:
            if self.read_delay is None:
                await self._stop
                return
            while True:
                await asyncio.sleep(self.read_delay)
                message = json.loads(await ws.recv())
                self.received += len(
                    message.get("triples") or message.get("entities") or []
                )
        except Exception:
            pass
        finally:
            self.closed.set()

    async def _main(self):
        self._stop = asyncio.get_running_loop().create_future()
        async with serve(self._handler, "127.0.0.1", 0,
                         ping_interval=self.ping_interval,
                         ping_timeout=self.ping_timeout,
                         max_queue=1, max_size=None) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._loop = asyncio.get_running_loop()
            self._ready.set()
            await self._stop

    def __enter__(self):
        self._thread.start()
        self._ready.wait(5)
        return self

    def __exit__(self, *exc):
        self._loop.call_soon_threadsafe(self._stop.set_result, None)
        self._thread.join(5)


def slow(items, delay=0.005):
    for item in items:
        time.sleep(delay)
        yield item


def triples(n, size=0):
    pad = "x" * size
    return (
        Triple(s=f"http://ex/s{i}", p="http://ex/p", o=f"http://ex/o{i}{pad}")
        for i in range(n)
    )


N = 300


def client(server, timeout=60):
    return BulkClient(f"http://127.0.0.1:{server.port}/", timeout=timeout,
                      token=None)


def test_import_triples_answers_server_pings():
    # Without the yield after each send, the server would receive about
    # 70 of the 300 triples and the client would report no error.
    with Server(ping_interval=0.1, ping_timeout=0.3) as server:
        client(server).import_triples(flow="default",
                                      triples=slow(triples(N)),
                                      batch_size=10)
        assert server.closed.wait(5)
    assert server.received == N


def test_import_entity_contexts_answers_server_pings():
    contexts = slow(
        {"entity": {"t": "i", "i": f"http://ex/e{i}"}, "context": "c"}
        for i in range(N)
    )
    with Server(ping_interval=0.1, ping_timeout=0.3) as server:
        client(server).import_entity_contexts(flow="default",
                                              contexts=contexts,
                                              batch_size=10)
        assert server.closed.wait(5)
    assert server.received == N


def test_imports_do_not_send_keepalive_pings():
    calls = []
    real_connect = websockets.connect

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return real_connect(*args, **kwargs)

    with Server() as server, \
            patch("trustgraph.api.bulk_client.websockets.connect", spy):
        bulk = client(server)
        bulk.import_triples(flow="default", triples=triples(5))
        bulk.import_graph_embeddings(flow="default", embeddings=iter([{}]))
        bulk.import_document_embeddings(flow="default",
                                        embeddings=iter([{}]))
        bulk.import_entity_contexts(flow="default", contexts=iter([{}]))
        bulk.import_rows(flow="default", rows=iter([{}]))

    assert len(calls) == 5
    assert all(kw.get("ping_interval", 20) is None for kw in calls)


def test_slow_server_import_completes():
    # The server takes several seconds to read everything; each send
    # waits only for buffer space, so a short timeout is not hit.
    with Server(read_delay=0.02) as server:
        client(server, timeout=2).import_triples(
            flow="default", triples=triples(N * 10, size=2000),
            batch_size=10,
        )
        assert server.closed.wait(10)
    assert server.received == N * 10


def test_stuck_server_import_times_out():
    # The server never reads: once the socket buffers are full the send
    # cannot complete, and the import fails instead of hanging.
    with Server(read_delay=None) as server:
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            client(server, timeout=1).import_triples(
                flow="default", triples=triples(200_000, size=10_000),
                batch_size=100,
            )
        assert time.monotonic() - start < 60
