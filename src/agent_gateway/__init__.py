"""Agent Tool Gateway: task-scoped, provenance-aware tool-call authorization."""

from .gateway import ToolGateway, ToolSpec
from .models import (
    TRUSTED_ORIGINS,
    UNKNOWN_ORIGIN,
    ApprovalOutcome,
    Decision,
    GatewayResult,
    ToolCall,
)
from .policy import (
    Policy,
    PolicyValidationError,
    Rule,
    evaluate_policy,
    load_policy,
    policy_from_dict,
)
from .provenance import ValueOriginTracker

__all__ = [
    "ApprovalOutcome",
    "Decision",
    "GatewayResult",
    "Policy",
    "PolicyValidationError",
    "Rule",
    "ToolCall",
    "ToolGateway",
    "ToolSpec",
    "ValueOriginTracker",
    "TRUSTED_ORIGINS",
    "UNKNOWN_ORIGIN",
    "evaluate_policy",
    "load_policy",
    "policy_from_dict",
]
