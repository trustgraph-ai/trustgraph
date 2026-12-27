
from dataclasses import dataclass, field

from .core.primitives import Error
from .core.topic import queue
from .user_context import UserContext

############################################################################

# Execution plan

@dataclass
class ExecutionPlanStep:
    step_id: str = ""
    capability: str = ""
    action: str = ""
    depends_on: list[str] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    output_transforms: dict = field(default_factory=dict)
    input_transforms: dict = field(default_factory=dict)
    # Populated only for step-egress policy evaluation
    output_port: str = ""
    output_artifact_type: str = ""

@dataclass
class ExecutionPlan:
    plan_id: str = ""
    goal: str = ""
    steps: list[ExecutionPlanStep] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    reasoning: str = ""

############################################################################

# Planner request/response

@dataclass
class PlannerRequest:
    run_id: str = ""
    goal: str = ""
    effort: str = ""
    user_context: UserContext | None = None

@dataclass
class PlannerResponse:
    error: Error | None = None
    run_id: str = ""
    plan: ExecutionPlan | None = None
    bindings: dict = field(default_factory=dict)

planner_request_queue = queue('planner', cls='request')
planner_response_queue = queue('planner', cls='response')

############################################################################
