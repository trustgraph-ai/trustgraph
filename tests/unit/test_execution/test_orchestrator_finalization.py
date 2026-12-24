"""
Regression tests for orchestrator multi-output port finalization in _execute_plan.

When a step streams output port "a" in an earlier non-final chunk and emits
output port "b" in the final chunk (is_final=True), the orchestrator must
finalize BOTH "a" and "b" so downstream steps waiting on "a" receive
send_inputs_complete and do not hang indefinitely.
"""

import asyncio
import json
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from trustgraph.execution.orchestrator.service import Processor


@dataclass
class FakeActionResponse:
    artifacts: str = ""
    is_final: bool = False
    error: object = None


class FakeActionSession:
    """In-memory action session that records inputs and inputs_complete calls."""

    def __init__(self, responses_factory):
        self._responses_factory = responses_factory
        self.received_inputs = []
        self.inputs_complete_calls = []
        self.inputs_complete_event = asyncio.Event()
        self.closed = False

    async def send_input(self, **kwargs):
        self.received_inputs.append(kwargs)

    async def send_inputs_complete(self, **kwargs):
        self.inputs_complete_calls.append(kwargs)
        self.inputs_complete_event.set()

    async def receive(self):
        async for resp in self._responses_factory(self):
            yield resp

    def close(self):
        self.closed = True


def _make_processor(monkeypatch):
    proc = Processor.__new__(Processor)
    proc.id = "test-orchestrator"
    monkeypatch.setattr(Processor, "step_duration_metric", MagicMock(), raising=False)
    monkeypatch.setattr(Processor, "step_count_metric", MagicMock(), raising=False)
    monkeypatch.setattr(Processor, "plan_fail_metric", MagicMock(), raising=False)
    return proc


def _make_flow(sessions_in_order):
    session_iter = iter(sessions_in_order)

    action_client = MagicMock()

    async def open_session():
        return next(session_iter)

    action_client.open_session = AsyncMock(side_effect=open_session)

    response_producer = MagicMock()
    response_producer.send = AsyncMock()

    verification_client = AsyncMock()
    verification_client.verify = AsyncMock(return_value=MagicMock(
        valid=True, violations=[], tier=1,
    ))

    def flow(name):
        if name == "policy-request":
            return None
        if name == "action-request":
            return action_client
        if name == "verification-request":
            return verification_client
        if name == "response":
            return response_producer
        raise KeyError(name)

    return flow, response_producer


@pytest.mark.asyncio
async def test_multi_output_step_finalizes_all_seen_ports_to_separate_downstream_steps(
    monkeypatch,
):
    """Port 'a' emitted in chunk 1 (is_final=False) and port 'b' in chunk 2
    (is_final=True) must both be finalized for their respective consumers."""
    proc = _make_processor(monkeypatch)

    async def producer_stream(session):
        await session.inputs_complete_event.wait()
        # Allow downstream sessions to open before streaming chunks
        await asyncio.sleep(0)
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"a": {"artifact-type": "TextArtifact", "artifact": {"text": "alpha"}}}
            ),
            is_final=False,
        )
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"b": {"artifact-type": "TextArtifact", "artifact": {"text": "beta"}}}
            ),
            is_final=True,
        )

    async def consumer_stream(out_name):
        async def _stream(session):
            await session.inputs_complete_event.wait()
            yield FakeActionResponse(
                artifacts=json.dumps(
                    {
                        out_name: {
                            "artifact-type": "TextArtifact",
                            "artifact": {"text": f"done-{out_name}"},
                        }
                    }
                ),
                is_final=True,
            )

        return _stream

    s1 = FakeActionSession(producer_stream)
    s2 = FakeActionSession(await consumer_stream("out_a"))
    s3 = FakeActionSession(await consumer_stream("out_b"))

    flow, response_producer = _make_flow([s1, s2, s3])

    steps = [
        {"step-id": "1", "capability": "split", "action": "split", "inputs": {}},
        {
            "step-id": "2",
            "capability": "consume-a",
            "action": "consume-a",
            "depends-on": ["1"],
            "inputs": {"in_a": "ref:1:a"},
        },
        {
            "step-id": "3",
            "capability": "consume-b",
            "action": "consume-b",
            "depends-on": ["1"],
            "inputs": {"in_b": "ref:1:b"},
        },
    ]

    await asyncio.wait_for(
        proc._execute_plan(
            run_id="run-1",
            plan_id="plan-1",
            response_id="resp-1",
            steps=steps,
            flow=flow,
            user_context=None,
            goal="multi-output test",
        ),
        timeout=2.0,
    )

    assert len(s2.inputs_complete_calls) == 1
    assert s2.inputs_complete_calls[0]["step_id"] == "2"
    assert len(s3.inputs_complete_calls) == 1
    assert s3.inputs_complete_calls[0]["step_id"] == "3"

    # Verify both downstream steps received their respective artifacts
    assert [inp["port"] for inp in s2.received_inputs] == ["in_a"]
    assert [inp["port"] for inp in s3.received_inputs] == ["in_b"]

    # Verify no error response was emitted
    for call in response_producer.send.call_args_list:
        msg = call.args[0]
        assert msg.error is None


@pytest.mark.asyncio
async def test_multi_output_step_finalizes_all_seen_ports_to_shared_downstream_step(
    monkeypatch,
):
    """A single downstream step depending on both port 'a' (chunk 1) and port 'b'
    (final chunk) must receive send_inputs_complete exactly once."""
    proc = _make_processor(monkeypatch)

    async def producer_stream(session):
        await session.inputs_complete_event.wait()
        await asyncio.sleep(0)
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"a": {"artifact-type": "TextArtifact", "artifact": {"text": "alpha"}}}
            ),
            is_final=False,
        )
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"b": {"artifact-type": "TextArtifact", "artifact": {"text": "beta"}}}
            ),
            is_final=True,
        )

    async def join_stream(session):
        await session.inputs_complete_event.wait()
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"merged": {"artifact-type": "TextArtifact", "artifact": {"text": "ok"}}}
            ),
            is_final=True,
        )

    s1 = FakeActionSession(producer_stream)
    s2 = FakeActionSession(join_stream)

    flow, response_producer = _make_flow([s1, s2])

    steps = [
        {"step-id": "1", "capability": "split", "action": "split", "inputs": {}},
        {
            "step-id": "2",
            "capability": "join",
            "action": "join",
            "depends-on": ["1"],
            "inputs": {"in_a": "ref:1:a", "in_b": "ref:1:b"},
        },
    ]

    await asyncio.wait_for(
        proc._execute_plan(
            run_id="run-2",
            plan_id="plan-2",
            response_id="resp-2",
            steps=steps,
            flow=flow,
            user_context=None,
            goal="shared downstream multi-output test",
        ),
        timeout=2.0,
    )

    assert len(s2.inputs_complete_calls) == 1
    assert s2.inputs_complete_calls[0]["step_id"] == "2"
    assert {inp["port"] for inp in s2.received_inputs} == {"in_a", "in_b"}

    for call in response_producer.send.call_args_list:
        msg = call.args[0]
        assert msg.error is None


@pytest.mark.asyncio
async def test_empty_final_chunk_finalizes_all_previously_seen_ports(monkeypatch):
    """When the final chunk has no artifacts, all previously seen output ports
    must still be finalized."""
    proc = _make_processor(monkeypatch)

    async def producer_stream(session):
        await session.inputs_complete_event.wait()
        await asyncio.sleep(0)
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"a": {"artifact-type": "TextArtifact", "artifact": {"text": "alpha"}}}
            ),
            is_final=False,
        )
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"b": {"artifact-type": "TextArtifact", "artifact": {"text": "beta"}}}
            ),
            is_final=False,
        )
        yield FakeActionResponse(artifacts="", is_final=True)

    async def consumer_stream(session):
        await session.inputs_complete_event.wait()
        yield FakeActionResponse(
            artifacts=json.dumps(
                {"out": {"artifact-type": "TextArtifact", "artifact": {"text": "done"}}}
            ),
            is_final=True,
        )

    s1 = FakeActionSession(producer_stream)
    s2 = FakeActionSession(consumer_stream)
    s3 = FakeActionSession(consumer_stream)

    flow, _ = _make_flow([s1, s2, s3])

    steps = [
        {"step-id": "1", "capability": "split", "action": "split", "inputs": {}},
        {
            "step-id": "2",
            "capability": "consume-a",
            "action": "consume-a",
            "depends-on": ["1"],
            "inputs": {"in_a": "ref:1:a"},
        },
        {
            "step-id": "3",
            "capability": "consume-b",
            "action": "consume-b",
            "depends-on": ["1"],
            "inputs": {"in_b": "ref:1:b"},
        },
    ]

    await asyncio.wait_for(
        proc._execute_plan(
            run_id="run-3",
            plan_id="plan-3",
            response_id="resp-3",
            steps=steps,
            flow=flow,
            user_context=None,
            goal="empty final chunk test",
        ),
        timeout=2.0,
    )

    assert len(s2.inputs_complete_calls) == 1
    assert len(s3.inputs_complete_calls) == 1
