"""
SupervisorPattern — decomposes a query into subagent goals, fans out,
then synthesises results when all subagents complete.

Phase 1 (decompose): LLM breaks the query into independent sub-goals.
Fan-out: Each sub-goal is emitted as a new AgentRequest on the agent
         request topic, carrying a correlation_id and parent_session_id.
Phase 2 (synthesise): Triggered when the aggregator detects all
         subagents have completed. The supervisor fetches results and
         produces the final answer.
"""

import json
import logging
import uuid

from ... schema import AgentRequest, AgentResponse, AgentStep

from trustgraph.provenance import (
    agent_finding_uri,
    agent_decomposition_uri,
    agent_synthesis_uri,
)

from . pattern_base import PatternBase, UsageTracker

logger = logging.getLogger(__name__)

MAX_SUBAGENTS = 5


class SupervisorPattern(PatternBase):
    """
    Supervisor pattern: decompose, fan-out, synthesise.

    History tracks phase via AgentStep.step_type:
      - "decompose": the decomposition step (subagent goals in arguments)
      - "synthesise": triggered by aggregator with results in subagent_results
    """

    async def iterate(self, request, respond, next, flow, usage=None,
                      pattern_decision_uri=None):

        if usage is None:
            usage = UsageTracker()

        streaming = getattr(request, 'streaming', False)
        session_id = getattr(request, 'session_id', '') or str(uuid.uuid4())
        collection = getattr(request, 'collection', 'default')
        iteration_num = len(request.history) + 1
        session_uri = self.processor.provenance_session_uri(session_id)

        # Emit session provenance on first iteration
        if iteration_num == 1:
            await self.emit_session_triples(
                flow, session_uri, request.question,
                collection, respond, streaming,
            )

        logger.info(
            f"SupervisorPattern iteration {iteration_num}: {request.question}"
        )

        # Check if this is a synthesis request (has subagent_results)
        has_results = bool(
            request.history
            and any(
                getattr(h, 'step_type', '') == 'synthesise'
                and getattr(h, 'subagent_results', None)
                for h in request.history
            )
        )

        derive_from_uri = pattern_decision_uri or session_uri

        if has_results:
            await self._synthesise(
                request, respond, next, flow,
                session_id, collection, streaming,
                derive_from_uri, iteration_num,
                usage=usage,
            )
        else:
            await self._decompose_and_fanout(
                request, respond, next, flow,
                session_id, collection, streaming,
                derive_from_uri, iteration_num,
                usage=usage,
            )

    async def _decompose_and_fanout(self, request, respond, next, flow,
                                    session_id, collection, streaming,
                                    session_uri, iteration_num, usage=None):
        """Decompose the question into sub-goals and fan out subagents."""

        decompose_msg_id = agent_decomposition_uri(session_id)
        think = self.make_think_callback(
            respond, streaming, message_id=decompose_msg_id,
        )
        framing = getattr(request, 'framing', '')

        agent = self.processor.agents.get(flow.workspace)
        if agent is None:
            raise RuntimeError(
                f"No agent configuration for workspace {flow.workspace}"
            )

        tools = self.filter_tools(agent.tools, request)

        context = self.make_context(
            flow,
            respond=respond, streaming=streaming,
        )
        client = context("prompt-request")

        # Use the supervisor-decompose prompt template
        result = await client.prompt(
            id="supervisor-decompose",
            variables={
                "question": request.question,
                "framing": framing,
                "max_subagents": MAX_SUBAGENTS,
                "tools": [
                    {"name": t.name, "description": t.description}
                    for t in tools.values()
                ],
            },
        )
        if usage:
            usage.track(result)

        goals = result.objects
        # Validate result
        if not isinstance(goals, list):
            goals = []
        goals = [g for g in goals if isinstance(g, str)]
        goals = goals[:MAX_SUBAGENTS]

        if not goals:
            goals = [request.question]

        await think(
            f"Decomposed into {len(goals)} sub-goals: {goals}",
            is_final=True,
        )

        # Generate correlation ID for this fan-out
        correlation_id = str(uuid.uuid4())

        # Emit decomposition provenance
        await self.emit_decomposition_triples(
            flow, session_id, session_uri, goals,
            collection, respond, streaming,
        )

        # Register with aggregator before emitting any subagent requests so
        # fast completions arriving while the fan-out loop is yielding on
        # next(sub_request) are never dropped as unknown correlation IDs.
        self.processor.aggregator.register_fanout(
            correlation_id=correlation_id,
            parent_session_id=session_id,
            expected_siblings=len(goals),
            request_template=request,
        )

        # Fan out: emit a subagent request for each goal
        try:
            for i, goal in enumerate(goals):
                subagent_session = str(uuid.uuid4())
                sub_request = AgentRequest(
                    question=goal,
                    state="",
                    group=getattr(request, 'group', []),
                    history=[],
                    collection=collection,
                    streaming=False,  # Subagents don't stream
                    session_id=subagent_session,
                    conversation_id=getattr(request, 'conversation_id', ''),
                    pattern="react",  # Subagents use react by default
                    task_type=getattr(request, 'task_type', ''),
                    framing=getattr(request, 'framing', ''),
                    correlation_id=correlation_id,
                    parent_session_id=session_id,
                    subagent_goal=goal,
                    expected_siblings=len(goals),
                )
                await next(sub_request)
                logger.info(f"Fan-out: emitted subagent {i} for goal: {goal}")
        except BaseException:
            self.processor.aggregator.correlations.pop(correlation_id, None)
            raise

        logger.info(
            f"Supervisor fan-out complete: {len(goals)} subagents, "
            f"correlation_id={correlation_id}"
        )

    async def _synthesise(self, request, respond, next, flow,
                          session_id, collection, streaming,
                          session_uri, iteration_num, usage=None):
        """Synthesise final answer from subagent results."""

        synthesis_msg_id = agent_synthesis_uri(session_id)
        think = self.make_think_callback(
            respond, streaming, message_id=synthesis_msg_id,
        )
        framing = getattr(request, 'framing', '')

        # Collect subagent results from history
        subagent_results = {}
        for step in request.history:
            results = getattr(step, 'subagent_results', None)
            if results:
                subagent_results.update(results)

        if not subagent_results:
            logger.warning("Synthesis called with no subagent results")
            subagent_results = {"(no results)": "No subagent results available"}

        context = self.make_context(
            flow,
            respond=respond, streaming=streaming,
        )
        client = context("prompt-request")

        await think("Synthesising final answer from sub-agent results", is_final=True)

        response_text = await self.prompt_as_answer(
            client, "supervisor-synthesise",
            variables={
                "question": request.question,
                "framing": framing,
                "results": [
                    {"goal": goal, "result": result}
                    for goal, result in subagent_results.items()
                ],
            },
            respond=respond,
            streaming=streaming,
            message_id=synthesis_msg_id,
            usage=usage,
        )

        # Emit synthesis provenance (links back to all findings)
        finding_uris = [
            agent_finding_uri(session_id, i)
            for i in range(len(subagent_results))
        ]
        await self.emit_synthesis_triples(
            flow, session_id, finding_uris,
            response_text, collection, respond, streaming,
            termination_reason="subagents-complete",
        )

        await self.send_final_response(
            respond, streaming, response_text, already_streamed=streaming,
            message_id=synthesis_msg_id,
            usage=usage,
        )
