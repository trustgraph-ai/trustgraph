"""
Tests for RemoteActionClient and RemoteActionSession — session-based
client for streaming inputs/responses to remote action services.
"""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from trustgraph.base.remote_action_client import (
    RemoteActionClient,
    RemoteActionSession,
)
from trustgraph.schema import (
    RemoteActionRequest, RemoteActionResponse, UserContext,
)


class FakeProducer:
    def __init__(self):
        self.sent = []

    async def send(self, request, properties=None):
        self.sent.append((request, properties))


class FakeRRClient:
    def __init__(self):
        self.producer = FakeProducer()
        self.pending = {}
        self.closed = False

    async def close(self):
        self.closed = True


class TestRemoteActionSession:

    def make_session(self, client=None, session_id="sess-1", queue=None):
        return RemoteActionSession(
            client=client or FakeRRClient(),
            session_id=session_id,
            queue=queue or asyncio.Queue(),
        )

    @pytest.mark.asyncio
    async def test_send_input_with_artifact(self):
        client = FakeRRClient()
        session = self.make_session(client=client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact={"text": "hello"},
            is_final=True, user_context=UserContext(user_id="user-1"),
        )

        assert len(client.producer.sent) == 1
        req, props = client.producer.sent[0]

        assert isinstance(req, RemoteActionRequest)
        assert req.run_id == "r1"
        assert req.step_id == "s1"
        assert req.capability == "cap"
        assert req.port == "query"
        assert req.is_final is True
        assert req.user_context == UserContext(user_id="user-1")

        params = json.loads(req.inputs)
        assert params["artifact"]["text"] == "hello"

        assert props == {"id": "sess-1"}

    @pytest.mark.asyncio
    async def test_send_input_none_artifact(self):
        client = FakeRRClient()
        session = self.make_session(client=client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact=None,
            is_final=True,
        )

        req, _ = client.producer.sent[0]
        assert req.inputs == ""

    @pytest.mark.asyncio
    async def test_send_inputs_complete(self):
        client = FakeRRClient()
        session = self.make_session(client=client)

        await session.send_inputs_complete(
            run_id="r1", step_id="s1", capability="cap",
        )

        assert len(client.producer.sent) == 1
        req, props = client.producer.sent[0]

        assert req.inputs_complete is True
        assert req.run_id == "r1"
        assert props == {"id": "sess-1"}

    @pytest.mark.asyncio
    async def test_receive_yields_until_final(self):
        q = asyncio.Queue()
        session = self.make_session(queue=q)

        resp1 = RemoteActionResponse(
            run_id="r1", step_id="s1",
            artifacts='{"data": "chunk1"}', is_final=False,
        )
        resp2 = RemoteActionResponse(
            run_id="r1", step_id="s1",
            artifacts='{"data": "chunk2"}', is_final=True,
        )
        await q.put(resp1)
        await q.put(resp2)

        received = []
        async for resp in session.receive(timeout=1):
            received.append(resp)

        assert len(received) == 2
        assert received[0].is_final is False
        assert received[1].is_final is True

    @pytest.mark.asyncio
    async def test_receive_single_final(self):
        q = asyncio.Queue()
        session = self.make_session(queue=q)

        resp = RemoteActionResponse(
            run_id="r1", step_id="s1",
            artifacts='{"out": "done"}', is_final=True,
        )
        await q.put(resp)

        received = []
        async for r in session.receive(timeout=1):
            received.append(r)

        assert len(received) == 1
        assert received[0].is_final is True

    @pytest.mark.asyncio
    async def test_receive_timeout(self):
        q = asyncio.Queue()
        session = self.make_session(queue=q)

        with pytest.raises(asyncio.TimeoutError):
            async for _ in session.receive(timeout=0.01):
                pass

    @pytest.mark.asyncio
    async def test_close_removes_from_pending(self):
        client = FakeRRClient()
        client.pending["sess-1"] = asyncio.Queue()
        session = self.make_session(client=client, session_id="sess-1")

        session.close()

        assert "sess-1" not in client.pending

    @pytest.mark.asyncio
    async def test_close_idempotent(self):
        client = FakeRRClient()
        session = self.make_session(client=client, session_id="sess-1")

        session.close()
        session.close()

    @pytest.mark.asyncio
    async def test_multiple_inputs_before_complete(self):
        client = FakeRRClient()
        session = self.make_session(client=client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="data", artifact={"rows": [1]},
            is_final=False,
        )
        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="data", artifact={"rows": [2]},
            is_final=True,
        )
        await session.send_inputs_complete(
            run_id="r1", step_id="s1", capability="cap",
        )

        assert len(client.producer.sent) == 3

        assert client.producer.sent[0][0].is_final is False
        assert client.producer.sent[1][0].is_final is True
        assert client.producer.sent[2][0].inputs_complete is True


class TestRemoteActionClient:

    @pytest.mark.asyncio
    async def test_open_session_creates_session(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        fake_rr = FakeRRClient()

        with patch.object(
            client, '_ensure_client',
            new_callable=AsyncMock,
            return_value=fake_rr,
        ):
            session = await client.open_session()

        assert isinstance(session, RemoteActionSession)
        assert len(fake_rr.pending) == 1

    @pytest.mark.asyncio
    async def test_sessions_have_unique_ids(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        fake_rr = FakeRRClient()

        with patch.object(
            client, '_ensure_client',
            new_callable=AsyncMock,
            return_value=fake_rr,
        ):
            s1 = await client.open_session()
            s2 = await client.open_session()

        assert s1._session_id != s2._session_id
        assert len(fake_rr.pending) == 2

    @pytest.mark.asyncio
    async def test_session_queue_registered_in_pending(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        fake_rr = FakeRRClient()

        with patch.object(
            client, '_ensure_client',
            new_callable=AsyncMock,
            return_value=fake_rr,
        ):
            session = await client.open_session()

        assert session._session_id in fake_rr.pending
        assert fake_rr.pending[session._session_id] is session._queue

    @pytest.mark.asyncio
    async def test_close_delegates_to_rr_client(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        fake_rr = FakeRRClient()
        client._client = fake_rr

        await client.close()

        assert fake_rr.closed is True
        assert client._client is None

    @pytest.mark.asyncio
    async def test_close_when_no_client(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        await client.close()

    @pytest.mark.asyncio
    async def test_ensure_client_lazy_creates(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        assert client._client is None

        fake_rr = FakeRRClient()

        with patch(
            'trustgraph.base.remote_action_client'
            '.RequestResponseClient.create',
            new_callable=AsyncMock,
            return_value=fake_rr,
        ) as mock_create:
            result = await client._ensure_client()

        assert result is fake_rr
        assert client._client is fake_rr
        mock_create.assert_called_once()

    @pytest.mark.asyncio
    async def test_ensure_client_reuses(self):
        client = RemoteActionClient("backend", "req-topic", "resp-topic")
        fake_rr = FakeRRClient()
        client._client = fake_rr

        result = await client._ensure_client()
        assert result is fake_rr
