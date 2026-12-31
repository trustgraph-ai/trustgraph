from typing import Dict, Any, Tuple
from ...schema import OrchestratorRequest, OrchestratorResponse, UserContext
from ...base.serialization import dict_to_dataclass, dataclass_to_dict
from .base import MessageTranslator


class OrchestratorRequestTranslator(MessageTranslator):

    def decode(self, data: Dict[str, Any]) -> OrchestratorRequest:
        uc = data.get("user-context")
        return OrchestratorRequest(
            run_id=data.get("run-id", ""),
            goal=data.get("goal", ""),
            user_context=dict_to_dataclass(uc, UserContext) if uc else None,
            operation=data.get("operation", "plan-execute"),
            effort=data.get("effort", ""),
            plan=data.get("plan", ""),
            workflow=data.get("workflow", ""),
            bindings=data.get("bindings", ""),
        )

    def encode(self, obj: OrchestratorRequest) -> Dict[str, Any]:
        result = {
            "run-id": obj.run_id,
            "goal": obj.goal,
        }
        if obj.user_context:
            result["user-context"] = dataclass_to_dict(obj.user_context)
        if obj.operation and obj.operation != "plan-execute":
            result["operation"] = obj.operation
        if obj.effort:
            result["effort"] = obj.effort
        if obj.plan:
            result["plan"] = obj.plan
        if obj.workflow:
            result["workflow"] = obj.workflow
        if obj.bindings:
            result["bindings"] = obj.bindings
        return result


class OrchestratorResponseTranslator(MessageTranslator):

    def decode(self, data: Dict[str, Any]) -> OrchestratorResponse:
        raise NotImplementedError(
            "Response translation to internal not typically needed"
        )

    def encode(self, obj: OrchestratorResponse) -> Dict[str, Any]:
        result = {
            "run-id": obj.run_id,
            "plan-id": obj.plan_id,
            "artifacts": obj.artifacts,
            "is-final": obj.is_final,
        }

        if obj.step_id:
            result["step-id"] = obj.step_id

        if obj.error:
            result["error"] = {
                "type": obj.error.type,
                "message": obj.error.message,
            }

        if obj.explain_events:
            result["explain-events"] = obj.explain_events

        if obj.explain:
            result["explain"] = obj.explain

        if obj.explain_detail:
            result["explain-detail"] = obj.explain_detail

        return result

    def encode_with_completion(
        self, obj: OrchestratorResponse
    ) -> Tuple[Dict[str, Any], bool]:
        return self.encode(obj), obj.is_final
