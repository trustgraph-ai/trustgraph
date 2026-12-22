"""
Tests for RemoteActionService — streaming lifecycle with default
buffering, process(), on_input/on_inputs_complete override, timeout,
and _deliver_inputs for both port-based and flat formats.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from dataclasses import dataclass

from trustgraph.base.remote_action_service import RemoteActionService
from trustgraph.base.remote_action_invocation import RemoteActionInvocation
from trustgraph.base.serialization import (
    dataclass_to_dict, dict_to_dataclass,
)
from trustgraph.schema import (
    RemoteActionRequest, RemoteActionResponse, UserContext,
)


def make_message(request, msg_id="msg-1"):
    msg = MagicMock()
    msg.value.return_value = request
    msg.properties.return_value = {"id": msg_id}
    return msg


class SimpleService(RemoteActionService):
    """Service using default buffering + process()."""

    inputs = {"query": {"artifact-type": "TextBlobArtifact"}}
    outputs = {"output": {"artifact-type": "TextBlobArtifact"}}

    def __init__(self):
        self._buffers = {}
        self._invocations = {}
        self._timers = {}
        self._idle_timeout = 90
        self._producer_handle = AsyncMock()
        self.id = "test-service"
        self.process_calls = []

    async def process(self, invocation, inputs):
        self.process_calls.append(inputs)
        query = inputs.get("query", [{}])[0].get("text", "")
        return {"output": {"text": f"result: {query}"}}


class StreamingService(RemoteActionService):
    """Service that overrides on_inputs_complete for streaming."""

    inputs = {"data": {"artifact-type": "TabularArtifact"}}
    outputs = {"results": {"artifact-type": "TabularArtifact"}}

    BATCH_SIZE = 2

    def __init__(self):
        self._buffers = {}
        self._invocations = {}
        self._timers = {}
        self._idle_timeout = 90
        self._producer_handle = AsyncMock()
        self.id = "streaming-service"

    async def on_input(self, invocation, port, artifact, is_final):
        key = (invocation.run_id, invocation.step_id)
        if key not in self._buffers:
            self._buffers[key] = {}
        buf = self._buffers[key]
        if port not in buf:
            buf[port] = []
        if artifact is not None:
            buf[port].append(artifact)

    async def on_inputs_complete(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        inputs = self._buffers.pop(key, {})

        all_rows = []
        columns = []
        for chunk in inputs.get("data", []):
            if not columns and chunk.get("columns"):
                columns = chunk["columns"]
            all_rows.extend(chunk.get("rows", []))

        for i in range(0, len(all_rows), self.BATCH_SIZE):
            batch = all_rows[i:i + self.BATCH_SIZE]
            is_final = (i + self.BATCH_SIZE >= len(all_rows))
            await invocation.send(
                "results",
                {"columns": columns, "rows": batch},
                is_final=is_final,
            )

        if not invocation.all_outputs_closed:
            await invocation.close()


class TestDeliverInputsPortBased:

    @pytest.mark.asyncio
    async def test_port_based_input(self):
        svc = SimpleService()

        request = RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "hello"}}),
            is_final=True,
        )

        msg = make_message(request)
        await svc.on_request(msg)

        assert ("r1", "s1") in svc._invocations
        assert ("r1", "s1") in svc._buffers
        assert svc._buffers[("r1", "s1")]["query"] == [{"text": "hello"}]

    @pytest.mark.asyncio
    async def test_port_based_with_inputs_complete(self):
        svc = SimpleService()

        msg1 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "hello"}}),
            is_final=True,
        ))
        await svc.on_request(msg1)

        msg2 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            inputs_complete=True,
        ))
        await svc.on_request(msg2)

        assert len(svc.process_calls) == 1
        assert svc.process_calls[0]["query"] == [{"text": "hello"}]


class TestDeliverInputsFlatFormat:

    @pytest.mark.asyncio
    async def test_flat_params_triggers_process(self):
        svc = SimpleService()

        request = RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            params=json.dumps({
                "query": {
                    "artifact": {"text": "flat input"},
                },
            }),
        )

        msg = make_message(request)
        await svc.on_request(msg)

        assert len(svc.process_calls) == 1
        assert svc.process_calls[0]["query"] == [{"text": "flat input"}]


class TestDefaultBufferingProcess:

    @pytest.mark.asyncio
    async def test_process_result_sent_as_response(self):
        svc = SimpleService()

        msg1 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "test"}}),
            is_final=True,
        ))
        await svc.on_request(msg1)

        msg2 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            inputs_complete=True,
        ))
        await svc.on_request(msg2)

        responses = [
            call[0][0]
            for call in svc._producer_handle.send.call_args_list
        ]

        data_responses = [
            r for r in responses
            if r.artifacts and not r.error
        ]
        assert len(data_responses) >= 1

        resp = data_responses[0]
        arts = json.loads(resp.artifacts)
        assert "output" in arts
        assert arts["output"]["artifact"]["text"] == "result: test"
        assert resp.is_final is True

    @pytest.mark.asyncio
    async def test_invocation_torn_down_after_process(self):
        svc = SimpleService()

        msg1 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "x"}}),
            is_final=True,
        ))
        await svc.on_request(msg1)

        msg2 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            inputs_complete=True,
        ))
        await svc.on_request(msg2)

        assert ("r1", "s1") not in svc._invocations
        assert ("r1", "s1") not in svc._buffers


class TestStreamingOverride:

    @pytest.mark.asyncio
    async def test_streams_rows_in_batches(self):
        svc = StreamingService()

        rows = [{"id": str(i)} for i in range(5)]
        columns = [{"name": "id", "type": "string"}]

        msg1 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="data",
            params=json.dumps({
                "artifact": {"columns": columns, "rows": rows},
            }),
            is_final=True,
        ))
        await svc.on_request(msg1)

        msg2 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            inputs_complete=True,
        ))
        await svc.on_request(msg2)

        responses = [
            call[0][0]
            for call in svc._producer_handle.send.call_args_list
        ]

        data_responses = [
            r for r in responses if r.artifacts
        ]

        all_rows = []
        for resp in data_responses:
            arts = json.loads(resp.artifacts)
            if "results" in arts:
                all_rows.extend(
                    arts["results"]["artifact"]["rows"]
                )

        assert len(all_rows) == 5

        non_final = [r for r in data_responses if not r.is_final]
        final = [r for r in data_responses if r.is_final]
        assert len(non_final) >= 1
        assert len(final) >= 1


class TestMultipleInvocations:

    @pytest.mark.asyncio
    async def test_separate_invocations(self):
        svc = SimpleService()

        for rid in ("r1", "r2"):
            msg1 = make_message(RemoteActionRequest(
                run_id=rid, step_id="s1",
                capability="test",
                port="query",
                params=json.dumps({"artifact": {"text": rid}}),
                is_final=True,
            ))
            await svc.on_request(msg1)

            msg2 = make_message(RemoteActionRequest(
                run_id=rid, step_id="s1",
                capability="test",
                inputs_complete=True,
            ))
            await svc.on_request(msg2)

        assert len(svc.process_calls) == 2
        texts = [
            c["query"][0]["text"] for c in svc.process_calls
        ]
        assert "r1" in texts
        assert "r2" in texts


class TestErrorHandling:

    @pytest.mark.asyncio
    async def test_process_error_sends_error_response(self):

        class FailingService(SimpleService):
            async def process(self, invocation, inputs):
                raise ValueError("boom")

        svc = FailingService()

        msg1 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "x"}}),
            is_final=True,
        ))
        await svc.on_request(msg1)

        msg2 = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            inputs_complete=True,
        ))
        await svc.on_request(msg2)

        responses = [
            call[0][0]
            for call in svc._producer_handle.send.call_args_list
        ]

        error_responses = [r for r in responses if r.error]
        assert len(error_responses) == 1
        assert "boom" in error_responses[0].error.message
        assert error_responses[0].is_final is True

        assert ("r1", "s1") not in svc._invocations


class TestUserContext:

    @pytest.mark.asyncio
    async def test_user_context_reaches_invocation_after_wire_round_trip(self):
        svc = SimpleService()
        uc = UserContext(
            user_id="alice",
            roles=["analyst"],
            organisational_units=["research"],
            purpose="audit",
        )

        request = RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "hello"}}),
            user_context=uc,
            is_final=True,
        )
        wire = json.loads(json.dumps(dataclass_to_dict(request)))
        received = dict_to_dataclass(wire, RemoteActionRequest)

        await svc.on_request(make_message(received))

        assert svc._invocations[("r1", "s1")].user_context == uc

    @pytest.mark.asyncio
    async def test_missing_user_context_is_none(self):
        svc = SimpleService()

        await svc.on_request(make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "hello"}}),
            is_final=True,
        )))

        assert svc._invocations[("r1", "s1")].user_context is None


class TestTimeout:

    @pytest.mark.asyncio
    async def test_on_timeout_cleans_buffer(self):
        svc = SimpleService()

        msg = make_message(RemoteActionRequest(
            run_id="r1", step_id="s1",
            capability="test",
            port="query",
            params=json.dumps({"artifact": {"text": "x"}}),
            is_final=True,
        ))
        await svc.on_request(msg)

        assert ("r1", "s1") in svc._buffers

        inv = svc._invocations[("r1", "s1")]
        await svc.on_timeout(inv)

        assert ("r1", "s1") not in svc._buffers
