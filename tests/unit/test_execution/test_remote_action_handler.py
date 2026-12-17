"""
Tests for RemoteActionHandler — proxies the streaming protocol to
remote action services via RemoteActionClient sessions.
"""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.remote_handler import (
    RemoteActionHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError
from trustgraph.base.serialization import (
    dataclass_to_dict, dict_to_dataclass,
)
from trustgraph.schema import (
    ActionResponse, RemoteActionRequest, RemoteActionResponse,
    Error, UserContext,
)


class FakeSession:
    """Mimics RemoteActionSession for testing."""

    def __init__(self, responses=None):
        self.inputs_sent = []
        self.inputs_complete_sent = []
        self._responses = responses or []
        self.closed = False

    async def send_input(
        self, run_id, step_id, capability, port, artifact,
        is_final, user_context="", parent_uri="",
    ):
        self.inputs_sent.append({
            "run_id": run_id,
            "step_id": step_id,
            "capability": capability,
            "port": port,
            "artifact": artifact,
            "is_final": is_final,
            "user_context": user_context,
        })

    async def send_inputs_complete(self, run_id, step_id, capability):
        self.inputs_complete_sent.append({
            "run_id": run_id,
            "step_id": step_id,
            "capability": capability,
        })

    async def receive(self, timeout=300):
        for resp in self._responses:
            yield resp
            if resp.is_final:
                return

    def close(self):
        self.closed = True


class FakeClient:
    """Mimics RemoteActionClient for testing."""

    def __init__(self, session):
        self._session = session

    async def open_session(self):
        return self._session


EXPLAIN_PORT = {"explain": {"artifact-type": "SubgraphArtifact"}}


def make_invocation(
    sender=None, run_id="run-1", step_id="step-1",
    user_context="test-user",
):
    return Invocation(
        run_id=run_id,
        step_id=step_id,
        user_context=user_context,
        input_ports={},
        output_ports=EXPLAIN_PORT,
        sender=sender or AsyncMock(),
        flow=lambda name: None,
    )


class TestOnInput:

    @pytest.mark.asyncio
    async def test_opens_session_and_forwards(self):
        session = FakeSession()
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "test-cap")
        inv = make_invocation()

        await handler.on_input(
            inv, "query", {"text": "hello"}, True,
        )

        assert len(session.inputs_sent) == 1
        sent = session.inputs_sent[0]
        assert sent["port"] == "query"
        assert sent["artifact"] == {"text": "hello"}
        assert sent["is_final"] is True
        assert sent["capability"] == "test-cap"

    @pytest.mark.asyncio
    async def test_reuses_session_for_same_invocation(self):
        session = FakeSession()
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "test-cap")
        inv = make_invocation()

        await handler.on_input(inv, "a", {"v": 1}, False)
        await handler.on_input(inv, "a", {"v": 2}, True)

        assert len(session.inputs_sent) == 2

    @pytest.mark.asyncio
    async def test_separate_sessions_per_invocation(self):
        sessions = [FakeSession(), FakeSession()]
        call_count = 0

        class MultiClient:
            async def open_session(self_client):
                nonlocal call_count
                s = sessions[call_count]
                call_count += 1
                return s

        handler = RemoteActionHandler(MultiClient(), "cap")
        inv1 = make_invocation(run_id="r1")
        inv2 = make_invocation(run_id="r2")

        await handler.on_input(inv1, "q", {"v": 1}, True)
        await handler.on_input(inv2, "q", {"v": 2}, True)

        assert len(sessions[0].inputs_sent) == 1
        assert len(sessions[1].inputs_sent) == 1

    @pytest.mark.asyncio
    async def test_serializes_user_context_dataclass_to_json_string(self):
        session = FakeSession()
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "test-cap")
        uc = UserContext(
            user_id="alice",
            roles=["analyst", "reviewer"],
            organisational_units=["research"],
            purpose="audit",
        )
        inv = make_invocation(user_context=uc)

        await handler.on_input(inv, "query", {"text": "hello"}, True)

        sent = session.inputs_sent[0]
        assert isinstance(sent["user_context"], str)

        # Simulate wire round-trip (RemoteActionClient -> broker -> RemoteActionService)
        req = RemoteActionRequest(
            run_id=sent["run_id"],
            step_id=sent["step_id"],
            capability=sent["capability"],
            port=sent["port"],
            is_final=sent["is_final"],
            user_context=sent["user_context"],
        )
        wire = json.loads(json.dumps(dataclass_to_dict(req)))
        received = dict_to_dataclass(wire, RemoteActionRequest)

        parsed = json.loads(received.user_context)
        reconstructed = dict_to_dataclass(parsed, UserContext)
        assert reconstructed == uc

    @pytest.mark.asyncio
    async def test_none_user_context_serializes_to_empty_string(self):
        session = FakeSession()
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "test-cap")
        inv = make_invocation(user_context=None)

        await handler.on_input(inv, "query", {"text": "hello"}, True)

        assert session.inputs_sent[0]["user_context"] == ""

    @pytest.mark.asyncio
    async def test_preserialized_str_user_context_passed_through(self):
        session = FakeSession()
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "test-cap")
        raw = json.dumps({"user_id": "bob", "roles": ["viewer"]})
        inv = make_invocation(user_context=raw)

        await handler.on_input(inv, "query", {"text": "hello"}, True)

        assert session.inputs_sent[0]["user_context"] == raw


class TestOnInputsComplete:

    @pytest.mark.asyncio
    async def test_sends_complete_and_forwards_response(self):
        resp = RemoteActionResponse(
            run_id="run-1", step_id="step-1",
            artifacts=json.dumps({
                "output": {
                    "artifact-type": "TextBlobArtifact",
                    "artifact": {"text": "result"},
                },
            }),
            is_final=True,
        )
        session = FakeSession(responses=[resp])
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "test-cap")
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await handler.on_input(inv, "query", {"text": "q"}, True)
        await handler.on_inputs_complete(inv)

        assert len(session.inputs_complete_sent) == 1

        data_calls = [
            c for c in sender.call_args_list
            if not (c[0][0].artifacts and '"explain"' in c[0][0].artifacts)
        ]
        assert len(data_calls) == 1
        action_resp = data_calls[0][0][0]
        assert isinstance(action_resp, ActionResponse)
        assert action_resp.is_final is True

        arts = json.loads(action_resp.artifacts)
        assert arts["output"]["artifact"]["text"] == "result"

    @pytest.mark.asyncio
    async def test_forwards_streamed_responses(self):
        responses = [
            RemoteActionResponse(
                run_id="run-1", step_id="step-1",
                artifacts=json.dumps({
                    "data": {
                        "artifact-type": "TabularArtifact",
                        "artifact": {
                            "columns": [{"name": "id", "type": "string"}],
                            "rows": [{"id": "1"}, {"id": "2"}],
                        },
                    },
                }),
                is_final=False,
            ),
            RemoteActionResponse(
                run_id="run-1", step_id="step-1",
                artifacts=json.dumps({
                    "data": {
                        "artifact-type": "TabularArtifact",
                        "artifact": {
                            "columns": [{"name": "id", "type": "string"}],
                            "rows": [{"id": "3"}],
                        },
                    },
                }),
                is_final=True,
            ),
        ]
        session = FakeSession(responses=responses)
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "cap")
        sender = AsyncMock()
        inv = make_invocation(sender=sender)

        await handler.on_input(inv, "data", {"rows": []}, True)
        await handler.on_inputs_complete(inv)

        data_calls = [
            c for c in sender.call_args_list
            if not (c[0][0].artifacts and '"explain"' in c[0][0].artifacts)
        ]
        assert len(data_calls) == 2

        resp1 = data_calls[0][0][0]
        assert resp1.is_final is False

        resp2 = data_calls[1][0][0]
        assert resp2.is_final is True

    @pytest.mark.asyncio
    async def test_error_response_raises_handler_error(self):
        resp = RemoteActionResponse(
            run_id="run-1", step_id="step-1",
            error=Error(type="remote-action-error", message="db down"),
            is_final=True,
        )
        session = FakeSession(responses=[resp])
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "cap")
        inv = make_invocation()

        await handler.on_input(inv, "q", {"text": "x"}, True)

        with pytest.raises(HandlerError, match="db down"):
            await handler.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_session_cleaned_up_after_complete(self):
        resp = RemoteActionResponse(
            run_id="run-1", step_id="step-1",
            artifacts="",
            is_final=True,
        )
        session = FakeSession(responses=[resp])
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "cap")
        inv = make_invocation()

        await handler.on_input(inv, "q", {"text": "x"}, True)
        await handler.on_inputs_complete(inv)

        assert session.closed is True
        assert ("run-1", "step-1") not in handler._sessions

    @pytest.mark.asyncio
    async def test_session_cleaned_up_on_error(self):
        resp = RemoteActionResponse(
            run_id="run-1", step_id="step-1",
            error=Error(type="error", message="fail"),
            is_final=True,
        )
        session = FakeSession(responses=[resp])
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "cap")
        inv = make_invocation()

        await handler.on_input(inv, "q", {"text": "x"}, True)

        with pytest.raises(HandlerError):
            await handler.on_inputs_complete(inv)

        assert session.closed is True

    @pytest.mark.asyncio
    async def test_no_session_raises(self):
        handler = RemoteActionHandler(FakeClient(FakeSession()), "cap")
        inv = make_invocation()

        with pytest.raises(HandlerError, match="No session"):
            await handler.on_inputs_complete(inv)


class TestOnTimeout:

    @pytest.mark.asyncio
    async def test_timeout_cleans_session(self):
        session = FakeSession()
        client = FakeClient(session)
        handler = RemoteActionHandler(client, "cap")
        inv = make_invocation()

        await handler.on_input(inv, "q", {"text": "x"}, True)
        assert ("run-1", "step-1") in handler._sessions

        await handler.on_timeout(inv)
        assert ("run-1", "step-1") not in handler._sessions
        assert session.closed is True

    @pytest.mark.asyncio
    async def test_timeout_no_session_is_safe(self):
        handler = RemoteActionHandler(
            FakeClient(FakeSession()), "cap",
        )
        inv = make_invocation()

        await handler.on_timeout(inv)
