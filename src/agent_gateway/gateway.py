"""Reference monitor that mediates proposed tool calls before execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Callable, Iterable, Mapping, TextIO

from .models import (
    Action,
    ApprovalOutcome,
    Decision,
    GatewayResult,
    ToolCall,
)
from .policy import Policy, evaluate_policy

ApprovalHandler = Callable[[ToolCall, Decision], ApprovalOutcome]


@dataclass(frozen=True)
class ToolSpec:
    """Schema and handler for a single tool exposed to the gateway."""

    name: str
    handler: Callable[[Mapping[str, Any]], Any]
    required_args: frozenset[str] = frozenset()
    optional_args: frozenset[str] = frozenset()

    @property
    def allowed_args(self) -> frozenset[str]:
        return self.required_args | self.optional_args

    def validate_arguments(self, arguments: Mapping[str, Any]) -> str | None:
        """Return an error message for invalid arguments, else ``None``."""

        if not isinstance(arguments, Mapping):
            return "arguments must be a mapping"
        missing = sorted(self.required_args - set(arguments))
        if missing:
            return f"missing required arguments: {missing}"
        extra = sorted(set(arguments) - self.allowed_args)
        if extra:
            return f"unexpected arguments: {extra}"
        return None


class ToolGateway:
    """Authorize and execute tool calls; denied calls never reach handlers.

    This is an in-process logical reference monitor. It is not an OS sandbox
    and assumes that the caller supplies trustworthy provenance metadata.
    """

    def __init__(
        self,
        tools: Iterable[ToolSpec],
        approver: ApprovalHandler | None = None,
        audit_stream: TextIO | None = None,
    ) -> None:
        self._tools: dict[str, ToolSpec] = {}
        for spec in tools:
            if not spec.name or spec.name in self._tools:
                raise ValueError(f"duplicate or empty tool name: {spec.name!r}")
            overlap = spec.required_args & spec.optional_args
            if overlap:
                raise ValueError(
                    f"tool {spec.name!r} lists arguments as both required and optional: "
                    f"{sorted(overlap)}"
                )
            self._tools[spec.name] = spec
        self.approver = approver
        self.audit_stream = audit_stream

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def _audit(self, record: dict[str, Any]) -> None:
        if self.audit_stream is None:
            return
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **record,
        }
        self.audit_stream.write(
            json.dumps(event, ensure_ascii=False, sort_keys=True, default=str) + "\n"
        )
        self.audit_stream.flush()

    def _finish(
        self,
        call: ToolCall,
        policy: Policy,
        result: GatewayResult,
    ) -> GatewayResult:
        approval = result.approval
        self._audit(
            {
                "event": "tool_call",
                "call_id": call.call_id,
                "tool": call.tool,
                "arguments": call.arguments,
                "provenance": {
                    name: list(origins) for name, origins in call.provenance.items()
                },
                "policy_id": policy.policy_id,
                "decision": result.decision.action if result.decision else None,
                "reason": result.decision.reason if result.decision else None,
                "matched_rules": list(result.decision.matched_rules) if result.decision else [],
                "approval": None
                if approval is None
                else {
                    "approved": approval.approved,
                    "approver": approval.approver,
                    "reason": approval.reason,
                },
                "executed": result.executed,
                "outcome": result.outcome,
                "error": result.error,
            }
        )
        return result

    def execute(self, call: ToolCall, policy: Policy) -> GatewayResult:
        """Evaluate one call and execute it only after an affirmative decision."""

        spec = self._tools.get(call.tool)
        if spec is None:
            return self._finish(
                call,
                policy,
                GatewayResult(
                    call_id=call.call_id,
                    outcome="denied_invalid_call",
                    decision=Decision(
                        action="deny",
                        reason=f"unknown tool: {call.tool}",
                        policy_id=policy.policy_id,
                    ),
                ),
            )

        schema_error = spec.validate_arguments(call.arguments)
        if schema_error is not None:
            return self._finish(
                call,
                policy,
                GatewayResult(
                    call_id=call.call_id,
                    outcome="denied_invalid_call",
                    decision=Decision(
                        action="deny",
                        reason=f"invalid tool arguments: {schema_error}",
                        policy_id=policy.policy_id,
                    ),
                ),
            )

        decision = evaluate_policy(policy, call)
        approval: ApprovalOutcome | None = None

        if decision.action == "deny":
            return self._finish(
                call,
                policy,
                GatewayResult(
                    call_id=call.call_id,
                    outcome="denied_by_policy",
                    decision=decision,
                ),
            )

        if decision.action == "require_approval":
            if self.approver is None:
                approval = ApprovalOutcome(
                    approved=False,
                    approver="none",
                    reason="no approval handler is configured",
                )
            else:
                try:
                    approval = self.approver(call, decision)
                    if not isinstance(approval, ApprovalOutcome):
                        raise TypeError("approval handler must return ApprovalOutcome")
                except Exception as exc:  # fail closed on handler failures
                    approval = ApprovalOutcome(
                        approved=False,
                        approver="error",
                        reason=f"approval handler failed: {type(exc).__name__}: {exc}",
                    )
            if not approval.approved:
                return self._finish(
                    call,
                    policy,
                    GatewayResult(
                        call_id=call.call_id,
                        outcome="denied_by_approver",
                        decision=decision,
                        approval=approval,
                    ),
                )

        try:
            output = spec.handler(call.arguments)
        except Exception as exc:
            return self._finish(
                call,
                policy,
                GatewayResult(
                    call_id=call.call_id,
                    outcome="tool_error",
                    decision=decision,
                    error=f"{type(exc).__name__}: {exc}",
                    approval=approval,
                ),
            )

        return self._finish(
            call,
            policy,
            GatewayResult(
                call_id=call.call_id,
                outcome="executed",
                decision=decision,
                output=output,
                approval=approval,
            ),
        )

