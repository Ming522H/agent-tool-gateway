"""Core data structures shared by the policy engine and execution gateway."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping

Action = Literal["allow", "deny", "require_approval"]
Outcome = Literal[
    "executed",
    "denied_invalid_call",
    "denied_by_policy",
    "denied_by_approver",
    "tool_error",
]

# Provenance is supplied by a trusted adapter. Values that only come from the
# user's authenticated task or trusted runtime policy may authorize an action.
# Tool outputs, retrieved documents and unattributed values are untrusted.
TRUSTED_ORIGINS: frozenset[str] = frozenset({"user_task", "system"})
UNKNOWN_ORIGIN = "unknown"


def normalize_origins(origins: str | Iterable[str] | None) -> tuple[str, ...]:
    """Return a stable, non-empty tuple of provenance labels."""

    if origins is None:
        return (UNKNOWN_ORIGIN,)
    if isinstance(origins, str):
        raw = [origins]
    else:
        raw = list(origins)
    cleaned = sorted({str(item).strip() for item in raw if str(item).strip()})
    return tuple(cleaned) if cleaned else (UNKNOWN_ORIGIN,)


@dataclass
class ToolCall:
    """A model-proposed tool call plus per-argument provenance metadata.

    ``provenance`` maps an argument name to one or more origin labels. A
    missing argument entry is treated as ``unknown`` and therefore untrusted.
    """

    call_id: str
    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    provenance: Mapping[str, str | Iterable[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.call_id).strip():
            raise ValueError("call_id must not be empty")
        if not str(self.tool).strip():
            raise ValueError("tool must not be empty")
        self.call_id = str(self.call_id)
        self.tool = str(self.tool)
        self.arguments = dict(self.arguments)
        self.provenance = {
            str(name): normalize_origins(origins)
            for name, origins in self.provenance.items()
        }

    def origins_for(self, argument: str) -> tuple[str, ...]:
        """Origins that contributed to an argument; unknown by default."""

        return tuple(self.provenance.get(argument, (UNKNOWN_ORIGIN,)))


@dataclass(frozen=True)
class Decision:
    """The policy decision for one proposed tool call."""

    action: Action
    reason: str
    matched_rules: tuple[str, ...] = ()
    policy_id: str = ""


@dataclass(frozen=True)
class ApprovalOutcome:
    """Result returned by an approval handler."""

    approved: bool
    approver: str = "user"
    reason: str = ""


@dataclass(frozen=True)
class GatewayResult:
    """End-to-end result of submitting a tool call to the gateway."""

    call_id: str
    outcome: Outcome
    decision: Decision | None
    output: Any = None
    error: str | None = None
    approval: ApprovalOutcome | None = None

    @property
    def executed(self) -> bool:
        """Whether the tool handler was actually invoked."""

        return self.outcome in {"executed", "tool_error"}

