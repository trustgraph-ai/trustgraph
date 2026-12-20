"""
Unit tests for SupervisorPattern fan-out registration ordering.

Verifies that SupervisorPattern registers the fan-out correlation with the
Aggregator *before* emitting subagent requests, so a fast subagent that
completes while the fan-out loop is still emitting cannot have its completion
dropped as an unknown correlation_id. Also verifies that a mid-emit failure
cleans up the registered correlation entry.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.agent.orchestrator.aggregator import Aggregator
from trustgraph.agent.orchestrator.supervisor_pattern import SupervisorPattern
from trustgraph.base import PromptResult
from trustgraph.schema import AgentRequest


def _make_processor(aggregator):
    processor = MagicMock()
    processor.aggregator = aggregator
    processor.provenance_session_uri = lambda sid: f"urn:trustgraph:agent:{sid}"

    mock_agent = MagicMock()
    mock_agent.tools = {}
    processor.agents = {"default": mock_agent}
    return processor


def _make_flow(goals):
    mock_prompt_client = AsyncMock()
    mock_prompt_client.prompt.return_value = PromptResult(
        response_type="jsonl",
        objects=goals,
    )

    flow = MagicMock()
    flow.workspace = "default"
    flow.side_effect = (
        lambda name: mock_prompt_client if name == "prompt-request" else AsyncMock()
    )
    return flow


def _make_request(question="Compare A and B", session_id="parent-sess-1"):
    return AgentRequest(
        question=question,
        state="",
        group=[],
        history=[],
        collection="default",
        streaming=False,
        session_id=session_id,
        conversation_id="conv-1",
        pattern="supervisor",
        task_type="research",
        framing="",
    )


class TestSupervisorFanoutRegistration:

    @pytest.mark.asyncio
    async def test_fast_subagent_completion_during_fanout_is_not_dropped(self):
        """
        If the first subagent completes during await next(sub_request) before
        the fan-out loop finishes, Aggregator.record_completion() must accept
        it instead of dropping it as an unknown correlation_id.
        """
        aggregator = Aggregator()
        processor = _make_processor(aggregator)
        pattern = SupervisorPattern(processor)

        goals = ["Investigate Goal A", "Investigate Goal B"]
        flow = _make_flow(goals)
        respond = AsyncMock()
        emitted = []
        early_completion_results = []

        async def next_fn(sub_request):
            emitted.append(sub_request)
            if len(emitted) == 1:
                # Simulate a fast subagent completing while the fan-out loop
                # is yielded on the first emit.
                res = aggregator.record_completion(
                    sub_request.correlation_id,
                    sub_request.subagent_goal,
                    "Answer A",
                )
                early_completion_results.append(res)

        request = _make_request()
        await pattern.iterate(request, respond, next_fn, flow)

        assert len(emitted) == 2
        assert early_completion_results == [False]

        correlation_id = emitted[0].correlation_id
        assert emitted[1].correlation_id == correlation_id

        # Second subagent completes after fan-out finishes -> fan-in completes
        all_done = aggregator.record_completion(
            correlation_id,
            emitted[1].subagent_goal,
            "Answer B",
        )
        assert all_done is True

        synth_request = aggregator.build_synthesis_request(
            correlation_id,
            original_question=request.question,
            collection=request.collection,
        )
        synth_step = synth_request.history[-1]
        assert synth_step.step_type == "synthesise"
        assert synth_step.subagent_results == {
            "Investigate Goal A": "Answer A",
            "Investigate Goal B": "Answer B",
        }

    @pytest.mark.asyncio
    async def test_single_subagent_completing_during_emit_completes_fanin(self):
        """
        With a single sub-goal, a completion arriving during await next()
        must immediately satisfy expected_siblings == 1.
        """
        aggregator = Aggregator()
        processor = _make_processor(aggregator)
        pattern = SupervisorPattern(processor)

        flow = _make_flow(["Only Goal"])
        respond = AsyncMock()
        emitted = []
        completion_results = []

        async def next_fn(sub_request):
            emitted.append(sub_request)
            completion_results.append(
                aggregator.record_completion(
                    sub_request.correlation_id,
                    sub_request.subagent_goal,
                    "Only Answer",
                )
            )

        request = _make_request(question="Single goal question")
        await pattern.iterate(request, respond, next_fn, flow)

        assert len(emitted) == 1
        assert completion_results == [True]

        synth_request = aggregator.build_synthesis_request(
            emitted[0].correlation_id,
            original_question=request.question,
            collection=request.collection,
        )
        assert synth_request.history[-1].subagent_results == {
            "Only Goal": "Only Answer",
        }

    @pytest.mark.asyncio
    async def test_emit_failure_cleans_up_registered_correlation(self):
        """
        If emitting a subagent request raises an exception, the pre-registered
        correlation entry must be removed from the aggregator rather than
        leaked.
        """
        aggregator = Aggregator()
        processor = _make_processor(aggregator)
        pattern = SupervisorPattern(processor)

        flow = _make_flow(["Goal A", "Goal B"])
        respond = AsyncMock()
        seen_correlation_ids = []

        async def failing_next(sub_request):
            seen_correlation_ids.append(sub_request.correlation_id)
            assert sub_request.correlation_id in aggregator.correlations
            if len(seen_correlation_ids) == 2:
                raise RuntimeError("broker publish failed")

        request = _make_request()
        with pytest.raises(RuntimeError, match="broker publish failed"):
            await pattern.iterate(request, respond, failing_next, flow)

        assert len(seen_correlation_ids) == 2
        assert aggregator.correlations == {}
