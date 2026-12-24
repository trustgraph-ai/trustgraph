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

from jsonpath_ng import parse as jsonpath_parse

from prometheus_client import Counter, Histogram

from ... schema import (
    OrchestratorRequest, OrchestratorResponse,
    ExecutionPlan, ExecutionPlanStep,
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

from . explain import (
    build_run_triples,
    build_plan_triples,
    build_step_started_triples,
    build_step_progress_triples,
    build_step_completed_triples,
    build_step_failed_triples,
    build_policy_action_triples,
    build_verification_triples,
)

logger = logging.getLogger(__name__)


def _deny_message(disclosure, rule_message, subject):
    if disclosure == "SILENT":
        return f"{subject} could not be completed"
    if disclosure == "TRANSPARENT":
        return f"{subject} denied by policy: {rule_message}"
    return f"{subject} denied by policy"


def apply_redaction(entry, directives):
    """Apply redaction directives to an artifact entry.

    Supports TabularArtifact: strip removes a column entirely,
    mask replaces its values with '***'.
    """
    art_type = entry.get("artifact-type", "") if isinstance(entry, dict) else ""
    if art_type != "TabularArtifact":
        return entry

    artifact = entry.get("artifact", entry)
    if not isinstance(artifact, dict):
        return entry

    columns = artifact.get("columns", [])
    rows = artifact.get("rows", [])

    for directive in directives:
        field_name = directive.field
        method = directive.method or "strip"

        if method == "strip":
            columns = [c for c in columns if c.get("name") != field_name]
            rows = [
                {k: v for k, v in row.items() if k != field_name}
                for row in rows
            ]
        elif method == "mask":
            rows = [
                {
                    k: ("***" if k == field_name else v)
                    for k, v in row.items()
                }
                for row in rows
            ]

    return {
        "artifact-type": art_type,
        "artifact": {**artifact, "columns": columns, "rows": rows},
    }


def apply_output_transform(artifact_entry, transform):
    """Apply an output transform to an artifact entry.

    The transform maps JSONPath expressions to output field names,
    producing a new artifact with the target type.  When the target
    type is TextBlobArtifact, the mapped fields are JSON-serialised
    into a text field so that downstream text-consuming handlers
    can parse them.
    """
    source = artifact_entry.get("artifact", artifact_entry)
    mapping = transform.get("mapping", {})
    target_type = transform.get("to", "SimpleRecordArtifact")

    result = {}
    for field_name, path_expr in mapping.items():
        matches = jsonpath_parse(path_expr).find(source)
        if matches:
            result[field_name] = matches[0].value

    return {
        "artifact-type": target_type,
        "artifact": result,
    }


def apply_input_transform(transform, buffers):
    """Assemble a merged artifact from buffered virtual port data.

    Each field in the transform pulls a value from a virtual port's
    buffered artifact, optionally via a JSONPath expression.  The
    result is a SimpleRecordArtifact.
    """
    fields = transform.get("fields", {})
    result = {}

    for field_name, field_def in fields.items():
        from_port = field_def["from-port"]
        artifact = buffers.get(from_port)
        if artifact is None:
            continue

        path = field_def.get("path")
        if path:
            matches = jsonpath_parse(path).find(artifact)
            result[field_name] = matches[0].value if matches else None
        elif isinstance(artifact, dict):
            result[field_name] = artifact.get(field_name, artifact)
        else:
            result[field_name] = artifact

    return {
        "artifact-type": "SimpleRecordArtifact",
        "artifact": result,
    }


default_ident = "orchestrator"
default_concurrency = 5


class Processor(FlowProcessor):

    def __init__(self, **params):

        concurrency = params.get("concurrency", default_concurrency)

        super(Processor, self).__init__(**params)

        self.workflows = {}

        self.register_config_handler(
            self.on_workflow_config,
            types=["workflow"],
        )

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

    async def on_workflow_config(self, workspace, config, version):

        logger.info(
            f"Loading workflows for workspace {workspace} "
            f"(version {version})"
        )

        wf_config = config.get("workflow", {})

        workflows = {}
        for key, value in wf_config.items():
            try:
                wf = json.loads(value)
                workflows[key] = wf
                logger.info(f"Loaded workflow '{key}'")
            except (json.JSONDecodeError, TypeError) as e:
                logger.error(
                    f"Failed to load workflow '{key}': {e}"
                )

        self.workflows[workspace] = workflows

        logger.info(
            f"Orchestrator has {len(workflows)} workflows "
            f"for workspace {workspace}"
        )

    async def on_request(self, msg, consumer, flow):

        t0 = time.monotonic()

        try:

            request = msg.value()
            response_id = msg.properties()["id"]

            operation = request.operation or "plan-execute"

            if operation == "execute-plan":
                await self._on_execute_plan(
                    request, response_id, flow, t0,
                )
            elif operation == "execute-workflow":
                await self._on_execute_workflow(
                    request, response_id, flow, t0,
                )
            else:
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

    async def _on_execute_plan(self, request, response_id, flow, t0):

        run_id = request.run_id or str(uuid.uuid4())

        if not request.plan:
            await self._send_error(
                flow, response_id, run_id, "",
                "invalid-request",
                "execute-plan requires a 'plan' field",
            )
            return

        try:
            parsed = json.loads(request.plan)
        except (json.JSONDecodeError, TypeError) as e:
            await self._send_error(
                flow, response_id, run_id, "",
                "invalid-request", f"Invalid plan JSON: {e}",
            )
            return

        steps = parsed.get("steps", [])
        plan_inputs = parsed.get("inputs", {})
        plan_outputs = parsed.get("outputs", {})
        bindings = parsed.get("bindings", {})

        if request.bindings:
            try:
                bindings.update(json.loads(request.bindings))
            except (json.JSONDecodeError, TypeError) as e:
                await self._send_error(
                    flow, response_id, run_id, "",
                    "invalid-request",
                    f"Invalid bindings JSON: {e}",
                )
                return

        plan_id = parsed.get("plan-id", "") or str(uuid.uuid4())

        logger.info(
            f"Executing inline plan {plan_id}: {len(steps)} steps"
        )

        policy = flow("policy-request")
        if policy:
            plan_obj = ExecutionPlan(
                plan_id=plan_id,
                goal=parsed.get("goal", ""),
                steps=[
                    ExecutionPlanStep(
                        step_id=s.get("step-id", ""),
                        capability=s.get("capability", ""),
                        action=s.get("action", ""),
                        depends_on=s.get("depends-on", []),
                        inputs=s.get("inputs", {}),
                    )
                    for s in steps
                ],
            )

            policy_resp = await policy.evaluate(
                run_id=run_id,
                step_id="",
                evaluation_type="plan-preflight",
                plan=plan_obj,
                user_context=request.user_context,
            )

            if policy_resp.verdict == "DENY":
                __class__.plan_fail_metric.labels(
                    processor=self.id, reason="policy-denied",
                ).inc()
                msg = _deny_message(
                    policy_resp.disclosure, policy_resp.message,
                    "Plan",
                )
                await self._send_error(
                    flow, response_id, run_id, plan_id,
                    "policy-denied", msg,
                )
                return

        await self._execute_plan(
            run_id, plan_id, response_id, steps, flow,
            request.user_context, bindings=bindings,
            plan_outputs=plan_outputs,
        )

        duration = time.monotonic() - t0
        __class__.orchestrator_duration_metric.labels(
            processor=self.id,
        ).observe(duration)

    async def _on_execute_workflow(self, request, response_id, flow, t0):

        run_id = request.run_id or str(uuid.uuid4())

        if not request.workflow:
            await self._send_error(
                flow, response_id, run_id, "",
                "invalid-request",
                "execute-workflow requires a 'workflow' field",
            )
            return

        workspace = flow.workspace
        ws_workflows = self.workflows.get(workspace, {})
        workflow = ws_workflows.get(request.workflow)

        if workflow is None:
            await self._send_error(
                flow, response_id, run_id, "",
                "workflow-not-found",
                f"Workflow '{request.workflow}' not found "
                f"in workspace '{workspace}'",
            )
            return

        steps = workflow.get("steps", [])

        if not steps:
            await self._send_error(
                flow, response_id, run_id, "",
                "workflow-error",
                f"Workflow '{request.workflow}' has no steps",
            )
            return

        bindings = {}
        if request.bindings:
            try:
                bindings = json.loads(request.bindings)
            except (json.JSONDecodeError, TypeError) as e:
                await self._send_error(
                    flow, response_id, run_id, "",
                    "invalid-request",
                    f"Invalid bindings JSON: {e}",
                )
                return

        plan_id = str(uuid.uuid4())

        logger.info(
            f"Executing workflow '{request.workflow}' as plan "
            f"{plan_id}: {len(steps)} steps"
        )

        policy = flow("policy-request")
        if policy:
            plan_obj = ExecutionPlan(
                plan_id=plan_id,
                goal=f"workflow:{request.workflow}",
                steps=[
                    ExecutionPlanStep(
                        step_id=s.get("step-id", ""),
                        capability=s.get("capability", ""),
                        action=s.get("action", ""),
                        depends_on=s.get("depends-on", []),
                        inputs=s.get("inputs", {}),
                    )
                    for s in steps
                ],
            )

            policy_resp = await policy.evaluate(
                run_id=run_id,
                step_id="",
                evaluation_type="plan-preflight",
                plan=plan_obj,
                user_context=request.user_context,
            )

            if policy_resp.verdict == "DENY":
                __class__.plan_fail_metric.labels(
                    processor=self.id, reason="policy-denied",
                ).inc()
                msg = _deny_message(
                    policy_resp.disclosure, policy_resp.message,
                    "Plan",
                )
                await self._send_error(
                    flow, response_id, run_id, plan_id,
                    "policy-denied", msg,
                )
                return

        plan_outputs = workflow.get("outputs", {})

        await self._execute_plan(
            run_id, plan_id, response_id, steps, flow,
            request.user_context, bindings=bindings,
            plan_outputs=plan_outputs,
        )

        duration = time.monotonic() - t0
        __class__.orchestrator_duration_metric.labels(
            processor=self.id,
        ).observe(duration)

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

        plan = planner_resp.plan

        if not plan or not plan.steps:
            await self._send_error(
                flow, response_id, run_id, "",
                "planner-error", "Planner returned no steps",
            )
            return

        plan_id = plan.plan_id or str(uuid.uuid4())

        logger.info(
            f"Plan {plan_id} has {len(plan.steps)} steps"
        )

        policy = flow("policy-request")
        if policy:
            policy_resp = await policy.evaluate(
                run_id=run_id,
                step_id="",
                evaluation_type="plan-preflight",
                plan=plan,
                user_context=request.user_context,
            )

            if policy_resp.verdict == "DENY":
                __class__.plan_fail_metric.labels(
                    processor=self.id, reason="policy-denied",
                ).inc()
                msg = _deny_message(
                    policy_resp.disclosure, policy_resp.message,
                    "Plan",
                )
                await self._send_error(
                    flow, response_id, run_id, plan_id,
                    "policy-denied", msg,
                )
                return

        steps = []
        for s in plan.steps:
            step = {
                "step-id": s.step_id,
                "capability": s.capability,
                "action": s.action,
                "depends-on": s.depends_on,
                "inputs": s.inputs,
                "outputs": s.outputs,
            }
            if s.output_transforms:
                step["output-transforms"] = s.output_transforms
            if s.input_transforms:
                step["input-transforms"] = s.input_transforms
            steps.append(step)

        plan_inputs = plan.inputs or {}
        plan_outputs = plan.outputs or {}

        bindings = {}
        if plan_inputs and request.goal:
            first_input = next(iter(plan_inputs))
            bindings[first_input] = request.goal

        await self._execute_plan(
            run_id, plan_id, response_id, steps, flow,
            request.user_context, bindings=bindings,
            plan_outputs=plan_outputs, goal=request.goal,
            reasoning=plan.reasoning,
        )

        duration = time.monotonic() - t0
        __class__.orchestrator_duration_metric.labels(
            processor=self.id,
        ).observe(duration)

    async def _execute_plan(
        self, run_id, plan_id, response_id, steps, flow,
        user_context, bindings=None, plan_outputs=None, goal="",
        reasoning="",
    ):

        step_map = {s["step-id"]: s for s in steps}
        plan_outputs = plan_outputs or {}

        output_routes = defaultdict(set)
        for step in steps:
            for port, target in step.get("outputs", {}).items():
                if isinstance(target, str) and target.startswith("output:"):
                    output_routes[(step["step-id"], port)].add(
                        target[7:]
                    )

        delivering_steps = {
            sid for sid, _ in output_routes
        }

        output_expected = defaultdict(int)
        for (sid, port), names in output_routes.items():
            for name in names:
                output_expected[name] += 1

        ref_edges = defaultdict(list)
        step_ref_sources = defaultdict(dict)
        literal_params = defaultdict(dict)
        step_capabilities = {}
        output_transforms = {}
        input_transforms = {}
        virtual_ports = {}
        merge_buffers = defaultdict(dict)

        for step in steps:
            sid = step["step-id"]
            step_capabilities[sid] = step.get("action", step["capability"])

            for port, transform in step.get(
                "output-transforms", {},
            ).items():
                output_transforms[(sid, port)] = transform

            for real_port, transform in step.get(
                "input-transforms", {},
            ).items():
                input_transforms[(sid, real_port)] = transform
                for field_name, field_def in transform.get(
                    "fields", {},
                ).items():
                    from_port = field_def["from-port"]
                    virtual_ports[(sid, from_port)] = (
                        sid, real_port, field_name,
                    )

            for port, value in step.get("inputs", {}).items():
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
                elif isinstance(value, str) and value.startswith("input:"):
                    input_name = value[6:]
                    if bindings and input_name in bindings:
                        binding_value = bindings[input_name]
                        if isinstance(binding_value, str):
                            binding_value = {
                                "artifact-type": "TextBlobArtifact",
                                "artifact": {"text": binding_value},
                            }
                        literal_params[sid][port] = binding_value
                    else:
                        raise RuntimeError(
                            f"No binding for input '{input_name}' "
                            f"referenced by step '{sid}' port '{port}'"
                        )
                elif isinstance(value, dict):
                    literal_params[sid][port] = value
                else:
                    raise RuntimeError(
                        f"Unexpected param value for '{port}': "
                        f"expected artifact dict, ref: or "
                        f"input: string, "
                        f"got {type(value).__name__}"
                    )

        finalized = set()
        seen_outputs = defaultdict(set)
        egress_verdicts = {}
        egress_directives = {}
        egress_buffers = defaultdict(list)
        ingress_inline_ports = {}
        ingress_buffers = defaultdict(list)
        ingress_port_done = defaultdict(set)
        output_completed = defaultdict(int)
        sessions = {}
        policy = flow("policy-request")
        action = flow("action-request")
        verification = flow("verification-request")

        step_dispatched = defaultdict(int)
        step_processed = defaultdict(int)
        step_total_final = {}
        verified_ports = set()
        step_exec_uris = {}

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

        async def send_explain(triples, events=None):
            await flow("response").send(
                OrchestratorResponse(
                    run_id=run_id,
                    plan_id=plan_id,
                    explain_events=events or [],
                    explain=triples,
                ),
                properties={"id": response_id},
            )

        async def deliver_to_port(
            target_sid, target_port, artifact_data, is_final,
            artifact_type=None,
        ):
            """Send artifact to a port, buffering virtual ports for
            input transforms and delivering the assembled artifact
            when all fields are ready."""
            step_dispatched[target_sid] += 1

            exec_uri = step_exec_uris.get(target_sid, "")

            inline_ports = ingress_inline_ports.get(target_sid)
            if inline_ports and target_port in inline_ports:
                entry = {
                    "artifact-type": artifact_type or "",
                    "artifact": artifact_data,
                }
                ingress_buffers[(target_sid, target_port)].append(entry)
                if is_final:
                    ingress_port_done[target_sid].add(target_port)
                if ingress_port_done[target_sid] >= inline_ports:
                    await _run_ingress_phase2(target_sid)
                return

            vp = virtual_ports.get((target_sid, target_port))
            if vp is None:
                target_session = sessions.get(target_sid)
                if target_session:
                    await target_session.send_input(
                        run_id=run_id,
                        step_id=target_sid,
                        capability=step_capabilities[target_sid],
                        port=target_port,
                        artifact=artifact_data,
                        artifact_type=artifact_type,
                        is_final=is_final,
                        user_context=user_context,
                        parent_uri=exec_uri,
                    )
                return

            _, real_port, _ = vp
            merge_buffers[(target_sid, real_port)][target_port] = (
                artifact_data
            )

            transform = input_transforms[(target_sid, real_port)]
            needed = {
                fd["from-port"]
                for fd in transform.get("fields", {}).values()
            }
            have = set(merge_buffers[(target_sid, real_port)].keys())

            if needed == have:
                assembled = apply_input_transform(
                    transform,
                    merge_buffers[(target_sid, real_port)],
                )
                target_session = sessions.get(target_sid)
                if target_session:
                    await target_session.send_input(
                        run_id=run_id,
                        step_id=target_sid,
                        capability=step_capabilities[target_sid],
                        port=real_port,
                        artifact=assembled.get("artifact", assembled),
                        artifact_type=assembled.get("artifact-type"),
                        is_final=True,
                        user_context=user_context,
                        parent_uri=exec_uri,
                    )

        async def _run_ingress_phase2(target_sid):
            """Evaluate artifact-ingress policy on buffered inputs,
            then deliver or block."""
            inline_ports = ingress_inline_ports[target_sid]
            buffered = {
                port: ingress_buffers[(target_sid, port)]
                for port in inline_ports
            }
            capability = step_capabilities[target_sid]

            art_ingress = await policy.evaluate(
                run_id=run_id,
                step_id=target_sid,
                evaluation_type="artifact-ingress",
                step=ExecutionPlanStep(
                    step_id=target_sid,
                    capability=capability,
                ),
                user_context=user_context,
                artifacts=json.dumps(buffered),
            )

            exec_uri = step_exec_uris.get(target_sid, "")

            if art_ingress.verdict == "DENY":
                await send_explain(
                    build_policy_action_triples(
                        exec_uri, target_sid,
                        "artifact-ingress",
                        art_ingress.verdict,
                        art_ingress.disclosure,
                        matched_rule=(
                            art_ingress.matched_rules[0]
                            if art_ingress.matched_rules
                            else None
                        ),
                        message=art_ingress.message,
                    ),
                )
                raise RuntimeError(
                    _deny_message(
                        art_ingress.disclosure,
                        art_ingress.message, "Step input",
                    )
                )

            art_directives = (
                art_ingress.redaction_directives
                if art_ingress.verdict == "FILTER"
                else []
            )
            if art_directives:
                await send_explain(
                    build_policy_action_triples(
                        exec_uri, target_sid,
                        "artifact-ingress",
                        art_ingress.verdict,
                        art_ingress.disclosure,
                        matched_rule=(
                            art_ingress.matched_rules[0]
                            if art_ingress.matched_rules
                            else None
                        ),
                        message=art_ingress.message,
                        redaction_directives=art_directives,
                    ),
                )
            target_session = sessions.get(target_sid)
            if not target_session:
                return

            for port in inline_ports:
                chunks = ingress_buffers[(target_sid, port)]
                last_idx = len(chunks) - 1
                for i, entry in enumerate(chunks):
                    if art_directives:
                        entry = apply_redaction(entry, art_directives)
                    await target_session.send_input(
                        run_id=run_id,
                        step_id=target_sid,
                        capability=capability,
                        port=port,
                        artifact=entry.get("artifact", entry),
                        artifact_type=entry.get("artifact-type"),
                        is_final=(i == last_idx),
                        user_context=user_context,
                        parent_uri=exec_uri,
                    )
                del ingress_buffers[(target_sid, port)]

            del ingress_inline_ports[target_sid]

            all_done = all(
                (src, out) in finalized
                for _, (src, out)
                in step_ref_sources[target_sid].items()
            )
            if all_done and not step_total_final.get(target_sid):
                step_total_final[target_sid] = True
                await target_session.send_inputs_complete(
                    run_id=run_id,
                    step_id=target_sid,
                    capability=capability,
                )

        async def run_step(step_id):
            capability = step_capabilities[step_id]
            t0 = time.monotonic()

            ingress_resp = None
            if policy:
                ingress_resp = await policy.evaluate(
                    run_id=run_id,
                    step_id=step_id,
                    evaluation_type="step-ingress",
                    step=ExecutionPlanStep(
                        step_id=step_id,
                        capability=capability,
                        inputs=dict(literal_params[step_id]),
                    ),
                    user_context=user_context,
                )

            exec_uri, started_triples = build_step_started_triples(
                plan_uri, step_id, capability,
            )
            step_exec_uris[step_id] = exec_uri
            await send_explain(started_triples, events=[exec_uri])

            if ingress_resp is not None:
                if ingress_resp.verdict == "DENY":
                    await send_explain(
                        build_policy_action_triples(
                            exec_uri, step_id, "step-ingress",
                            ingress_resp.verdict,
                            ingress_resp.disclosure,
                            matched_rule=ingress_resp.matched_rules[0]
                            if ingress_resp.matched_rules else None,
                            message=ingress_resp.message,
                        ),
                    )
                    raise RuntimeError(
                        _deny_message(
                            ingress_resp.disclosure,
                            ingress_resp.message, "Step",
                        )
                    )
                if (
                    ingress_resp.verdict == "INLINE_POLICY"
                    and ingress_resp.inline_ports
                ):
                    ingress_inline_ports[step_id] = set(
                        ingress_resp.inline_ports,
                    )

            session = await action.open_session()
            sessions[step_id] = session

            try:
                for port, entry in literal_params[step_id].items():
                    artifact_data = (
                        entry.get("artifact", entry)
                        if isinstance(entry, dict) else entry
                    )
                    artifact_type = (
                        entry.get("artifact-type")
                        if isinstance(entry, dict) else None
                    )
                    await deliver_to_port(
                        step_id, port, artifact_data, True,
                        artifact_type=artifact_type,
                    )

                if (
                    not step_ref_sources[step_id]
                    and not step_total_final.get(step_id)
                ):
                    step_total_final[step_id] = True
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

                    explain_detail_triples = []
                    explain_entry = artifacts.pop("explain", None)

                    if explain_entry is not None:
                        detail = explain_entry.get(
                            "artifact", explain_entry,
                        )

                        if (
                            isinstance(detail, dict)
                            and detail.get("signal") == "input-consumed"
                        ):
                            count = detail.get("count", 1)
                            step_processed[step_id] += count

                            total = step_dispatched.get(step_id)
                            is_total_final = step_total_final.get(
                                step_id, False,
                            )
                            progress_triples = (
                                build_step_progress_triples(
                                    exec_uri, step_id,
                                    step_processed[step_id],
                                    total, is_total_final,
                                )
                            )
                            await send_explain(
                                progress_triples,
                                events=[exec_uri],
                            )

                        elif isinstance(detail, dict):
                            graph = detail.get("graph", [])
                            if graph:
                                explain_detail_triples.extend(
                                    graph
                                )

                    for output_name, entry in artifacts.items():

                        seen_outputs[step_id].add(output_name)

                        if policy:
                            egress_key = (step_id, output_name)
                            if egress_key not in egress_verdicts:
                                artifact_type = (
                                    entry.get("artifact-type", "")
                                    if isinstance(entry, dict) else ""
                                )
                                egress = await policy.evaluate(
                                    run_id=run_id,
                                    step_id=step_id,
                                    evaluation_type="step-egress",
                                    step=ExecutionPlanStep(
                                        step_id=step_id,
                                        capability=capability,
                                        output_port=output_name,
                                        output_artifact_type=artifact_type,
                                    ),
                                    user_context=user_context,
                                )
                                egress_verdicts[egress_key] = egress.verdict
                                if egress.verdict == "DENY":
                                    await send_explain(
                                        build_policy_action_triples(
                                            exec_uri, step_id,
                                            "step-egress",
                                            egress.verdict,
                                            egress.disclosure,
                                            matched_rule=(
                                                egress.matched_rules[0]
                                                if egress.matched_rules
                                                else None
                                            ),
                                            message=egress.message,
                                            port=output_name,
                                        ),
                                    )
                                    raise RuntimeError(
                                        _deny_message(
                                            egress.disclosure,
                                            egress.message,
                                            "Step output",
                                        )
                                    )
                                if (
                                    egress.verdict == "FILTER"
                                    and egress.redaction_directives
                                ):
                                    egress_directives[egress_key] = (
                                        egress.redaction_directives
                                    )
                                    await send_explain(
                                        build_policy_action_triples(
                                            exec_uri, step_id,
                                            "step-egress",
                                            egress.verdict,
                                            egress.disclosure,
                                            matched_rule=(
                                                egress.matched_rules[0]
                                                if egress.matched_rules
                                                else None
                                            ),
                                            message=egress.message,
                                            port=output_name,
                                            redaction_directives=(
                                                egress.redaction_directives
                                            ),
                                        ),
                                    )
                            elif egress_verdicts[egress_key] == "DENY":
                                raise RuntimeError(
                                    "Step output denied by egress policy"
                                )

                        egress_key = (step_id, output_name)

                        if egress_key not in verified_ports:
                            verified_ports.add(egress_key)
                            artifact_type = (
                                entry.get("artifact-type", "")
                                if isinstance(entry, dict) else ""
                            )
                            if artifact_type:
                                artifact_payload = (
                                    entry.get("artifact", entry)
                                    if isinstance(entry, dict) else {}
                                )
                                vr = await verification.verify(
                                    run_id=run_id,
                                    step_id=step_id,
                                    expected_type=artifact_type,
                                    artifact=artifact_payload,
                                )
                                if vr.violations:
                                    await send_explain(
                                        build_verification_triples(
                                            exec_uri, step_id,
                                            artifact_type,
                                            output_name,
                                            vr.valid, vr.tier,
                                            vr.violations,
                                        ),
                                    )
                                if not vr.valid:
                                    messages = [
                                        v.message
                                        for v in vr.violations
                                        if v.severity == "error"
                                    ]
                                    raise RuntimeError(
                                        f"Step output failed structural "
                                        f"verification: "
                                        f"{'; '.join(messages)}"
                                    )

                        if egress_verdicts.get(egress_key) == "INLINE_POLICY":
                            egress_buffers[egress_key].append(entry)
                            continue

                        if egress_key in egress_directives:
                            entry = apply_redaction(
                                entry, egress_directives[egress_key],
                            )

                        transform = output_transforms.get(
                            (step_id, output_name),
                        )
                        if transform:
                            entry = apply_output_transform(
                                entry, transform,
                            )
                            artifacts[output_name] = entry

                        targets = ref_edges.get(
                            (step_id, output_name), [],
                        )
                        for target_sid, target_port in targets:
                            artifact_data = entry.get(
                                "artifact", entry,
                            )
                            await deliver_to_port(
                                target_sid, target_port,
                                artifact_data, resp.is_final,
                                artifact_type=entry.get(
                                    "artifact-type",
                                ),
                            )

                    if explain_detail_triples:
                        await flow("response").send(
                            OrchestratorResponse(
                                run_id=run_id,
                                plan_id=plan_id,
                                step_id=step_id,
                                explain_detail=explain_detail_triples,
                            ),
                            properties={"id": response_id},
                        )

                    if step_id in delivering_steps:
                        routed = {}
                        for port, art in artifacts.items():
                            if (step_id, port) in output_routes:
                                routed[port] = art
                        if resp.is_final:
                            for port in output_routes:
                                if port[0] == step_id:
                                    for name in output_routes[port]:
                                        output_completed[name] += 1
                            duration = time.monotonic() - t0
                            completed = build_step_completed_triples(
                                exec_uri, step_id,
                                duration * 1000,
                            )
                            await send_explain(
                                completed, events=[exec_uri],
                            )
                        if routed or resp.is_final:
                            is_plan_final = (
                                all(
                                    output_completed[name]
                                    >= output_expected[name]
                                    for name in plan_outputs
                                )
                            ) if plan_outputs else resp.is_final
                            await send_orch_response(
                                step_id, routed, is_plan_final,
                            )

                    if resp.is_final and policy:
                        buffered_ports = {
                            k: v for k, v in egress_buffers.items()
                            if k[0] == step_id and v
                        }
                        for egress_key, chunks in buffered_ports.items():
                            _, port_name = egress_key
                            art_egress = await policy.evaluate(
                                run_id=run_id,
                                step_id=step_id,
                                evaluation_type="artifact-egress",
                                step=ExecutionPlanStep(
                                    step_id=step_id,
                                    capability=capability,
                                    output_port=port_name,
                                ),
                                user_context=user_context,
                                artifacts=json.dumps(
                                    {port_name: chunks},
                                ),
                            )
                            if art_egress.verdict == "DENY":
                                await send_explain(
                                    build_policy_action_triples(
                                        exec_uri, step_id,
                                        "artifact-egress",
                                        art_egress.verdict,
                                        art_egress.disclosure,
                                        matched_rule=(
                                            art_egress.matched_rules[0]
                                            if art_egress.matched_rules
                                            else None
                                        ),
                                        message=art_egress.message,
                                        port=port_name,
                                    ),
                                )
                                raise RuntimeError(
                                    _deny_message(
                                        art_egress.disclosure,
                                        art_egress.message,
                                        "Step output",
                                    )
                                )
                            art_directives = (
                                art_egress.redaction_directives
                                if art_egress.verdict == "FILTER"
                                else []
                            )
                            if art_directives:
                                await send_explain(
                                    build_policy_action_triples(
                                        exec_uri, step_id,
                                        "artifact-egress",
                                        art_egress.verdict,
                                        art_egress.disclosure,
                                        matched_rule=(
                                            art_egress.matched_rules[0]
                                            if art_egress.matched_rules
                                            else None
                                        ),
                                        message=art_egress.message,
                                        port=port_name,
                                        redaction_directives=(
                                            art_directives
                                        ),
                                    ),
                                )
                            first_chunk = chunks[0]
                            artifact_type = (
                                first_chunk.get("artifact-type", "")
                                if isinstance(first_chunk, dict)
                                else ""
                            )
                            if artifact_type:
                                artifact_payload = (
                                    first_chunk.get(
                                        "artifact", first_chunk,
                                    )
                                    if isinstance(first_chunk, dict)
                                    else {}
                                )
                                vr = await verification.verify(
                                    run_id=run_id,
                                    step_id=step_id,
                                    expected_type=artifact_type,
                                    artifact=artifact_payload,
                                )
                                if vr.violations:
                                    await send_explain(
                                        build_verification_triples(
                                            exec_uri, step_id,
                                            artifact_type,
                                            port_name,
                                            vr.valid, vr.tier,
                                            vr.violations,
                                        ),
                                    )
                                if not vr.valid:
                                    messages = [
                                        v.message
                                        for v in vr.violations
                                        if v.severity == "error"
                                    ]
                                    raise RuntimeError(
                                        f"Step output failed structural "
                                        f"verification: "
                                        f"{'; '.join(messages)}"
                                    )

                            last_idx = len(chunks) - 1
                            for i, entry in enumerate(chunks):
                                if art_directives:
                                    entry = apply_redaction(
                                        entry, art_directives,
                                    )
                                transform = output_transforms.get(
                                    egress_key,
                                )
                                if transform:
                                    entry = apply_output_transform(
                                        entry, transform,
                                    )
                                is_last = (i == last_idx)
                                targets = ref_edges.get(
                                    egress_key, [],
                                )
                                for target_sid, target_port in targets:
                                    artifact_data = entry.get(
                                        "artifact", entry,
                                    )
                                    await deliver_to_port(
                                        target_sid, target_port,
                                        artifact_data, is_last,
                                        artifact_type=entry.get(
                                            "artifact-type",
                                        ),
                                    )
                            del egress_buffers[egress_key]

                    if resp.is_final:
                        outputs_to_finalize = (
                            set(artifacts.keys())
                            | seen_outputs[step_id]
                        )

                        for output_name in outputs_to_finalize:
                            finalized.add((step_id, output_name))

                        for output_name in outputs_to_finalize:
                            targets = ref_edges.get(
                                (step_id, output_name), [],
                            )
                            for target_sid, _ in targets:
                                if step_total_final.get(target_sid):
                                    continue
                                all_done = all(
                                    (src, out) in finalized
                                    for _, (src, out)
                                    in step_ref_sources[
                                        target_sid
                                    ].items()
                                )
                                if all_done and (
                                    target_sid
                                    not in ingress_inline_ports
                                ):
                                    step_total_final[
                                        target_sid
                                    ] = True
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

                if step_id not in delivering_steps:
                    completed_triples = build_step_completed_triples(
                        exec_uri, step_id, duration * 1000,
                    )
                    await send_explain(
                        completed_triples, events=[exec_uri],
                    )

                logger.info(
                    f"Step {step_id} ({capability}) completed "
                    f"in {duration:.1f}s"
                )

            except Exception as e:
                __class__.step_count_metric.labels(
                    processor=self.id, status="failed",
                ).inc()

                failed_triples = build_step_failed_triples(
                    exec_uri, step_id, str(e),
                )
                await send_explain(
                    failed_triples, events=[exec_uri],
                )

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
            f"{len(delivering_steps)} delivering, "
            f"{len(plan_outputs)} plan outputs"
        )

        run_uri, run_triples = build_run_triples(run_id, goal)
        plan_uri, planned_step_uris, plan_triples = (
            build_plan_triples(run_uri, plan_id, steps, reasoning)
        )
        await send_explain(
            run_triples + plan_triples,
            events=[plan_uri],
        )

        try:
            async with asyncio.TaskGroup() as tg:
                for step in steps:
                    tg.create_task(run_step(step["step-id"]))

            if not delivering_steps:
                await flow("response").send(
                    OrchestratorResponse(
                        run_id=run_id,
                        plan_id=plan_id,
                        is_final=True,
                    ),
                    properties={"id": response_id},
                )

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
