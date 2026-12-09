"""
Tests for artifact type propagation in ActionSession.send_input
and RemoteActionSession.send_input — the type must appear in
the params JSON when provided, and be absent when not.
"""

import asyncio
import json
import pytest

from trustgraph.base.action_client import ActionSession
from trustgraph.base.remote_action_client import RemoteActionSession
from trustgraph.schema import ActionRequest, RemoteActionRequest


class FakeProducer:
    def __init__(self):
        self.sent = []

    async def send(self, request, properties=None):
        self.sent.append((request, properties))


class FakeClient:
    def __init__(self):
        self.producer = FakeProducer()
        self.pending = {}


def make_local_session(client=None):
    return ActionSession(
        client=client or FakeClient(),
        session_id="sess-1",
        queue=asyncio.Queue(),
    )


def make_remote_session(client=None):
    return RemoteActionSession(
        client=client or FakeClient(),
        session_id="sess-1",
        queue=asyncio.Queue(),
    )


# ---------------------------------------------------------------------------
# Local ActionSession
# ---------------------------------------------------------------------------

class TestActionSessionArtifactType:

    @pytest.mark.asyncio
    async def test_artifact_type_included_when_provided(self):
        client = FakeClient()
        session = make_local_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="variables", artifact={"name": "Alice"},
            is_final=True, artifact_type="SimpleRecordArtifact",
        )

        req, _ = client.producer.sent[0]
        params = json.loads(req.params)

        assert params["artifact-type"] == "SimpleRecordArtifact"
        assert params["artifact"] == {"name": "Alice"}

    @pytest.mark.asyncio
    async def test_artifact_type_omitted_when_none(self):
        client = FakeClient()
        session = make_local_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact={"text": "hello"},
            is_final=True,
        )

        req, _ = client.producer.sent[0]
        params = json.loads(req.params)

        assert "artifact-type" not in params
        assert params["artifact"]["text"] == "hello"

    @pytest.mark.asyncio
    async def test_artifact_type_omitted_when_empty_string(self):
        client = FakeClient()
        session = make_local_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact={"text": "hello"},
            is_final=True, artifact_type="",
        )

        req, _ = client.producer.sent[0]
        params = json.loads(req.params)

        assert "artifact-type" not in params

    @pytest.mark.asyncio
    async def test_none_artifact_gives_empty_params(self):
        client = FakeClient()
        session = make_local_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact=None,
            is_final=True, artifact_type="SimpleRecordArtifact",
        )

        req, _ = client.producer.sent[0]
        assert req.params == ""


# ---------------------------------------------------------------------------
# Remote RemoteActionSession
# ---------------------------------------------------------------------------

class TestRemoteActionSessionArtifactType:

    @pytest.mark.asyncio
    async def test_artifact_type_included_when_provided(self):
        client = FakeClient()
        session = make_remote_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="variables", artifact={"name": "Alice"},
            is_final=True, artifact_type="SimpleRecordArtifact",
        )

        req, _ = client.producer.sent[0]
        params = json.loads(req.params)

        assert params["artifact-type"] == "SimpleRecordArtifact"
        assert params["artifact"] == {"name": "Alice"}

    @pytest.mark.asyncio
    async def test_artifact_type_omitted_when_none(self):
        client = FakeClient()
        session = make_remote_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact={"text": "hello"},
            is_final=True,
        )

        req, _ = client.producer.sent[0]
        params = json.loads(req.params)

        assert "artifact-type" not in params

    @pytest.mark.asyncio
    async def test_none_artifact_gives_empty_params(self):
        client = FakeClient()
        session = make_remote_session(client)

        await session.send_input(
            run_id="r1", step_id="s1", capability="cap",
            port="query", artifact=None,
            is_final=True, artifact_type="SimpleRecordArtifact",
        )

        req, _ = client.producer.sent[0]
        assert req.params == ""
