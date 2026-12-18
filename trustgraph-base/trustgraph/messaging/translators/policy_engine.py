from typing import Dict, Any, Tuple
from ...schema import (
    PolicyEngineRequest, PolicyEngineResponse, RedactionDirective,
    UserContext, ExecutionPlan, ExecutionPlanStep,
)
from ...base.serialization import dict_to_dataclass, dataclass_to_dict
from .base import MessageTranslator


class PolicyEngineRequestTranslator(MessageTranslator):

    def decode(self, data: Dict[str, Any]) -> PolicyEngineRequest:
        uc = data.get("user-context")
        plan_data = data.get("plan")
        step_data = data.get("step")
        return PolicyEngineRequest(
            run_id=data.get("run-id", ""),
            step_id=data.get("step-id", ""),
            evaluation_type=data.get("evaluation-type", ""),
            plan=dict_to_dataclass(plan_data, ExecutionPlan) if plan_data else None,
            step=dict_to_dataclass(step_data, ExecutionPlanStep) if step_data else None,
            user_context=dict_to_dataclass(uc, UserContext) if uc else None,
        )

    def encode(self, obj: PolicyEngineRequest) -> Dict[str, Any]:
        result = {
            "run-id": obj.run_id,
            "step-id": obj.step_id,
            "evaluation-type": obj.evaluation_type,
        }
        if obj.plan:
            result["plan"] = dataclass_to_dict(obj.plan)
        if obj.step:
            result["step"] = dataclass_to_dict(obj.step)
        if obj.user_context:
            result["user-context"] = dataclass_to_dict(obj.user_context)
        return result


class PolicyEngineResponseTranslator(MessageTranslator):

    def decode(self, data: Dict[str, Any]) -> PolicyEngineResponse:
        raise NotImplementedError(
            "Response translation to internal not typically needed"
        )

    def encode(self, obj: PolicyEngineResponse) -> Dict[str, Any]:
        result = {
            "run-id": obj.run_id,
            "step-id": obj.step_id,
            "verdict": obj.verdict,
            "disclosure": obj.disclosure,
            "boundary-failure": obj.boundary_failure,
            "matched-rules": obj.matched_rules,
            "message": obj.message,
        }

        if obj.error:
            result["error"] = {
                "type": obj.error.type,
                "message": obj.error.message,
            }

        result["redaction-directives"] = [
            {
                "field": d.field,
                "method": d.method,
                "rule-id": d.rule_id,
                "message": d.message,
            }
            for d in obj.redaction_directives
        ]

        return result

    def encode_with_completion(
        self, obj: PolicyEngineResponse
    ) -> Tuple[Dict[str, Any], bool]:
        return self.encode(obj), True
