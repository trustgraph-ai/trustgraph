"""
Execution orchestrator.  Receives a goal, calls the planner to build a
DAG, then executes steps as a streaming pipeline — step outputs stream
directly into dependent step inputs as they're produced.  Terminal step
output is forwarded to the caller as it arrives.
"""

import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict

from prometheus_client import Counter, Histogram

from ... schema import (
    OrchestratorRequest, OrchestratorResponse,
    Error,
)
from ... base import (
    FlowProcessor,
    ConsumerSpec,
    ProducerSpec,
    PlannerClientSpec,
    PolicyEngineClientSpec,
    ActionClientSpec,
    VerificationClientSpec,
)

logger = logging.getLogger(__name__)

default_ident = "orchestrator"
default_concurrency = 5


class Processor(FlowProcessor):

    def __init__(self, **params):

        concurrency = params.get("concurrency", default_concurrency)

        super(Processor, self).__init__(**params)

        self.register_specification(
            ConsumerSpec(
                name="request",
                schema=OrchestratorRequest,
                handler=self.on_request,
                concurrency=concurrency,
            )
        )

        self.register_specification(
            ProducerSpec(
                name="response",
                schema=OrchestratorResponse,
            )
        )

        self.register_specification(
            PlannerClientSpec(
                request_name="planner-request",
                response_name="planner-response",
            )
        )

        self.register_specification(
            PolicyEngineClientSpec(
                request_name="policy-request",
                response_name="policy-response",
                optional=True,
            )
        )

        self.register_specification(
            ActionClientSpec(
                request_name="action-request",
                response_name="action-response",
            )
        )

        self.register_specification(
            VerificationClientSpec(
                request_name="verification-request",
                response_name="verification-response",
                optional=True,
            )
        )

        if not hasattr(__class__, "orchestrator_duration_metric"):
            from ... base.metrics import BUCKETS_LLM
            __class__.orchestrator_duration_metric = Histogram(
                'tg_orchestrator_duration_seconds',
                'Orchestrator total execution latency',
                ["processor"],
                buckets=BUCKETS_LLM,
            )
            __class__.step_duration_metric = Histogram(
                'tg_orchestrator_step_duration_seconds',
                'Orchestrator per-step latency',
                ["processor", "capability"],
                buckets=BUCKETS_LLM,
            )
            __class__.step_count_metric = Counter(
                'tg_orchestrator_step_total',
                'Steps executed',
                ["processor", "status"],
            )
            __class__.plan_fail_metric = Counter(
                'tg_orchestrator_plan_fail_total',
                'Plans that failed',
                ["processor", "reason"],
            )

    async def on_request(self, msg, consumer, flow):

        t0 = time.monotonic()

        try:

            request = msg.value()
            response_id = msg.properties()["id"]

            await self._on_new_goal(
                request, response_id, flow, t0,
            )

        except Exception as e:

            logger.error(
                f"Exception in orchestrator request handler: {e}",
                exc_info=True,
            )

            try:
                response_id = msg.properties().get("id", "")
                await self._send_error(
                    flow, response_id, "", "",
                    "orchestrator-error", str(e),
                )
            except Exception:
                logger.error("Failed to send error response", exc_info=True)

    async def _on_new_goal(self, request, response_id, flow, t0):

        run_id = request.run_id or str(uuid.uuid4())

        logger.info(
            f"Orchestrator request {run_id}: {request.goal[:80]}..."
        )

        planner = flow("planner-request")

        planner_resp = await planner.plan(
            run_id=run_id,
            goal=request.goal,
            user_context=request.user_context,
        )

        if not planner_resp.steps:
            await self._send_error(
                flow, response_id, run_id, "",
                "planner-error", "Planner returned no steps",
            )
            return

        plan_id = planner_resp.plan_id or str(uuid.uuid4())

        logger.info(
            f"Plan {plan_id} has {len(planner_resp.steps)} steps"
        )

        policy = flow("policy-request")
        if policy:
            policy_resp = await policy.evaluate(
                run_id=run_id,
                step_id="",
                evaluation_type="plan-preflight",
                subject={
                    "type": "ExecutionPlan",
                    "step-count": len(planner_resp.steps),
                    "goal": request.goal,
                },
                user_context=request.user_context,
            )

            if policy_resp.verdict == "DENY":
                __class__.plan_fail_metric.labels(
                    processor=self.id, reason="policy-denied",
                ).inc()
                await self._send_error(
                    flow, response_id, run_id, plan_id,
                    "policy-denied",
                    f"Plan denied by policy: {policy_resp.message}",
                )
                return

        steps = [
            {
                "step-id": s.step_id,
                "capability": s.capability,
                "action": s.action,
                "depends-on": s.depends_on,
                "params": s.params,
            }
            for s in planner_resp.steps
        ]

        await self._execute_plan(
            run_id, plan_id, response_id, steps, flow,
            request.user_context,
        )

        duration = time.monotonic() - t0
        __class__.orchestrator_duration_metric.labels(
            processor=self.id,
        ).observe(duration)

    async def _execute_plan(
        self, run_id, plan_id, response_id, steps, flow,
        user_context,
    ):

        step_map = {s["step-id"]: s for s in steps}
        terminal = self._find_terminal_steps(steps)

        ref_edges = defaultdict(list)
        step_ref_sources = defaultdict(dict)
        literal_params = defaultdict(dict)
        step_capabilities = {}

        for step in steps:
            sid = step["step-id"]
            step_capabilities[sid] = step.get("action", step["capability"])

            for port, value in step.get("params", {}).items():
                if isinstance(value, str) and value.startswith("ref:"):
                    parts = value[4:].split(":", 1)
                    if len(parts) != 2:
                        raise RuntimeError(
                            f"Invalid ref parameter '{value}': "
                            f"expected 'ref:STEP_ID:OUTPUT_NAME'"
                        )
                    src_step, src_output = parts
                    ref_edges[(src_step, src_output)].append((sid, port))
                    step_ref_sources[sid][port] = (src_step, src_output)
                elif isinstance(value, dict):
                    literal_params[sid][port] = value
                else:
                    raise RuntimeError(
                        f"Unexpected param value for '{port}': "
                        f"expected artifact dict or ref: string, "
                        f"got {type(value).__name__}"
                    )

        finalized = set()
        terminal_done = set()
        sessions = {}
        policy = flow("policy-request")
        action = flow("action-request")

        async def send_orch_response(step_id, artifacts, is_final):
            await flow("response").send(
                OrchestratorResponse(
                    run_id=run_id,
                    plan_id=plan_id,
                    step_id=step_id,
                    artifacts=artifacts,
                    is_final=is_final,
                ),
                properties={"id": response_id},
            )

        async def run_step(step_id):
            capability = step_capabilities[step_id]
            t0 = time.monotonic()

            if policy:
                ingress = await policy.evaluate(
                    run_id=run_id,
                    step_id=step_id,
                    evaluation_type="step-ingress",
                    subject={
                        "type": "Step",
                        "capability": capability,
                    },
                    user_context=user_context,
                )
                if ingress.verdict == "DENY":
                    raise RuntimeError(
                        f"Step denied by ingress policy: "
                        f"{ingress.message}"
                    )

            session = await action.open_session()
            sessions[step_id] = session

            try:
                for port, entry in literal_params[step_id].items():
                    artifact_data = (
                        entry.get("artifact", entry)
                        if isinstance(entry, dict) else entry
                    )
                    await session.send_input(
                        run_id=run_id,
                        step_id=step_id,
                        capability=capability,
                        port=port,
                        artifact=artifact_data,
                        is_final=True,
                        user_context=user_context,
                    )

                if not step_ref_sources[step_id]:
                    await session.send_inputs_complete(
                        run_id=run_id,
                        step_id=step_id,
                        capability=capability,
                    )

                async for resp in session.receive():
                    if resp.error:
                        raise RuntimeError(resp.error.message)

                    artifacts = (
                        json.loads(resp.artifacts)
                        if resp.artifacts else {}
                    )

                    for output_name, entry in artifacts.items():
                        targets = ref_edges.get(
                            (step_id, output_name), [],
                        )
                        for target_sid, target_port in targets:
                            target_session = sessions.get(target_sid)
                            if target_session:
                                artifact_data = entry.get(
                                    "artifact", entry,
                                )
                                await target_session.send_input(
                                    run_id=run_id,
                                    step_id=target_sid,
                                    capability=step_capabilities[
                                        target_sid
                                    ],
                                    port=target_port,
                                    artifact=artifact_data,
                                    is_final=resp.is_final,
                                    user_context=user_context,
                                )

                    if step_id in terminal:
                        if resp.is_final:
                            terminal_done.add(step_id)
                        is_plan_final = (terminal_done == terminal)
                        await send_orch_response(
                            step_id, artifacts, is_plan_final,
                        )

                    if resp.is_final:
                        for output_name in artifacts:
                            finalized.add((step_id, output_name))

                        for output_name in artifacts:
                            targets = ref_edges.get(
                                (step_id, output_name), [],
                            )
                            for target_sid, _ in targets:
                                all_done = all(
                                    (src, out) in finalized
                                    for _, (src, out)
                                    in step_ref_sources[
                                        target_sid
                                    ].items()
                                )
                                if all_done:
                                    await sessions[
                                        target_sid
                                    ].send_inputs_complete(
                                        run_id=run_id,
                                        step_id=target_sid,
                                        capability=step_capabilities[
                                            target_sid
                                        ],
                                    )

                duration = time.monotonic() - t0
                __class__.step_duration_metric.labels(
                    processor=self.id, capability=capability,
                ).observe(duration)
                __class__.step_count_metric.labels(
                    processor=self.id, status="completed",
                ).inc()

                logger.info(
                    f"Step {step_id} ({capability}) completed "
                    f"in {duration:.1f}s"
                )

            except Exception as e:
                __class__.step_count_metric.labels(
                    processor=self.id, status="failed",
                ).inc()
                logger.error(
                    f"Step {step_id} ({capability}) failed: {e}"
                )
                raise

            finally:
                session = sessions.pop(step_id, None)
                if session:
                    session.close()

        logger.info(
            f"Executing plan {plan_id}: {len(steps)} steps, "
            f"{len(terminal)} terminal"
        )

        try:
            async with asyncio.TaskGroup() as tg:
                for step in steps:
                    tg.create_task(run_step(step["step-id"]))

        except* Exception as eg:
            __class__.plan_fail_metric.labels(
                processor=self.id, reason="step-failed",
            ).inc()

            for session in sessions.values():
                session.close()
            sessions.clear()

            messages = []
            for exc in eg.exceptions:
                messages.append(str(exc))

            await self._send_error(
                flow, response_id, run_id, plan_id,
                "step-failed", "; ".join(messages),
            )

    def _find_terminal_steps(self, steps):
        referenced = set()
        for step in steps:
            for dep in step.get("depends-on", []):
                referenced.add(dep)
            for value in step.get("params", {}).values():
                if isinstance(value, str) and value.startswith("ref:"):
                    parts = value[4:].split(":", 1)
                    if len(parts) == 2:
                        referenced.add(parts[0])
        return {
            step["step-id"] for step in steps
            if step["step-id"] not in referenced
        }

    async def _send_error(
        self, flow, response_id, run_id, plan_id, error_type, message,
    ):

        logger.error(f"Plan failed [{error_type}]: {message}")

        response = OrchestratorResponse(
            run_id=run_id,
            plan_id=plan_id,
            error=Error(type=error_type, message=message),
            is_final=True,
        )

        await flow("response").send(
            response, properties={"id": response_id},
        )

    @staticmethod
    def add_args(parser):
        FlowProcessor.add_args(parser)


def run():
    Processor.launch(default_ident, __doc__)
