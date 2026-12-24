
from dataclasses import dataclass

from .core.primitives import Error
from .user_context import UserContext


@dataclass
class RemoteActionRequest:
    run_id: str = ""
    step_id: str = ""
    capability: str = ""
    inputs: str = ""
    user_context: UserContext | None = None
    is_final: bool = False
    port: str = ""
    inputs_complete: bool = False
    parent_uri: str = ""


@dataclass
class RemoteActionResponse:
    run_id: str = ""
    step_id: str = ""
    artifacts: str = ""
    error: Error | None = None
    is_final: bool = False
