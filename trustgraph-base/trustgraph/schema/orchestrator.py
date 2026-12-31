
from dataclasses import dataclass, field

from .core.primitives import Error
from .core.topic import queue
from .user_context import UserContext

############################################################################

# Orchestrator request/response (external interface)

@dataclass
class OrchestratorRequest:
    run_id: str = ""
    goal: str = ""
    user_context: UserContext | None = None
    # Operation mode: "plan-execute" (plan + execute), "execute-plan" (skip
    # planner, use the plan field), "execute-workflow" (look up a
    # stored workflow by name from the workflow field).
    operation: str = "plan-execute"
    # Planner effort level: "low" (single prompt) or "high" (staged
    # pipeline). Only used when operation is "plan-execute".
    effort: str = ""
    # Inline plan — list of step dicts, used when operation is
    # "execute-plan".
    plan: str = ""
    # Workflow name — config key for a stored plan, used when
    # operation is "execute-workflow".
    workflow: str = ""
    # Input bindings — JSON string mapping input names to artifact
    # dicts, used to supply values for input: params in a plan.
    bindings: str = ""
    # Continuation state — empty for new goals, populated for step
    # re-invocations via the "next" queue.
    plan_id: str = ""
    response_id: str = ""
    steps: str = ""
    step_statuses: str = ""
    step_results: str = ""

@dataclass
class OrchestratorResponse:
    error: Error | None = None
    run_id: str = ""
    plan_id: str = ""
    step_id: str = ""
    artifacts: dict = field(default_factory=dict)
    is_final: bool = False
    explain_events: list = field(default_factory=list)
    explain: list = field(default_factory=list)
    explain_detail: list = field(default_factory=list)

orchestrator_request_queue = queue('orchestrator', cls='request')
orchestrator_response_queue = queue('orchestrator', cls='response')

############################################################################

# Execution state — self-invocation message.
# Complex fields are JSON strings to avoid nested dataclass
# serialisation issues with Pulsar's Avro schema.

@dataclass
class ExecutionState:
    run_id: str = ""
    plan_id: str = ""
    response_id: str = ""
    steps: str = ""
    step_statuses: str = ""
    step_results: str = ""
    user_context: str = ""

execution_state_queue = queue('orchestrator-state', cls='flow')

############################################################################
