"""Declarative policies with task-scoped, argument-level enforcement."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import json
import re
from typing import Any, Mapping

from .models import (
    TRUSTED_ORIGINS,
    Action,
    Decision,
    ToolCall,
)


class PolicyValidationError(ValueError):
    """Raised when a policy document is malformed or ambiguous."""


_POLICY_KEYS = {"policy_id", "description", "default_effect", "rules"}
_RULE_KEYS = {"id", "tool", "effect", "when", "provenance", "reason"}
_ACTIONS = {"allow", "deny", "require_approval"}
_PROVENANCE_MODES = {"trusted", "untrusted", "any"}
_CONDITION_OPS = {
    "eq",
    "ne",
    "in",
    "not_in",
    "startswith",
    "endswith",
    "contains",
    "regex",
}


def _require_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PolicyValidationError(f"{where} must be an object")
    return value


@dataclass(frozen=True)
class Rule:
    """A rule over a tool name, argument values and argument provenance."""

    id: str
    tool: str
    effect: Action
    when: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    provenance: Mapping[str, str] = field(default_factory=dict)
    reason: str = ""

    def matches(self, call: ToolCall) -> bool:
        if call.tool != self.tool:
            return False
        for argument, conditions in self.when.items():
            if argument not in call.arguments:
                return False
            value = call.arguments[argument]
            if not isinstance(conditions, Mapping):
                return False
            for operator, expected in conditions.items():
                if not _evaluate_condition(value, operator, expected):
                    return False
        for argument, mode in self.provenance.items():
            origins = call.origins_for(argument)
            trusted = bool(origins) and all(origin in TRUSTED_ORIGINS for origin in origins)
            if mode == "trusted" and not trusted:
                return False
            if mode == "untrusted" and trusted:
                return False
            if mode not in _PROVENANCE_MODES:
                return False
        return True


@dataclass(frozen=True)
class Policy:
    policy_id: str
    rules: tuple[Rule, ...]
    default_effect: Action = "deny"
    description: str = ""


def _evaluate_condition(value: Any, operator: str, expected: Any) -> bool:
    if operator == "eq":
        return value == expected
    if operator == "ne":
        return value != expected
    if operator == "in":
        try:
            return value in expected
        except TypeError:
            return False
    if operator == "not_in":
        try:
            return value not in expected
        except TypeError:
            return False
    if operator == "startswith":
        return isinstance(value, str) and isinstance(expected, str) and value.startswith(expected)
    if operator == "endswith":
        return isinstance(value, str) and isinstance(expected, str) and value.endswith(expected)
    if operator == "contains":
        if isinstance(value, str) and isinstance(expected, str):
            return expected in value
        try:
            return expected in value
        except TypeError:
            return False
    if operator == "regex":
        return isinstance(value, str) and isinstance(expected, str) and re.fullmatch(expected, value) is not None
    raise PolicyValidationError(f"unsupported condition operator: {operator!r}")


def _validate_conditions(raw: Any, rule_id: str, argument: str) -> Mapping[str, Any]:
    conditions = _require_mapping(raw, f"rule {rule_id!r} when[{argument!r}]")
    if not conditions:
        raise PolicyValidationError(
            f"rule {rule_id!r} when[{argument!r}] must contain at least one operator"
        )
    for operator, expected in conditions.items():
        if operator not in _CONDITION_OPS:
            raise PolicyValidationError(
                f"rule {rule_id!r} uses unsupported operator {operator!r}"
            )
        if operator in {"in", "not_in"}:
            if not isinstance(expected, (list, tuple)):
                raise PolicyValidationError(
                    f"rule {rule_id!r} operator {operator!r} requires a list"
                )
        if operator in {"startswith", "endswith", "contains", "regex"}:
            if not isinstance(expected, str):
                raise PolicyValidationError(
                    f"rule {rule_id!r} operator {operator!r} requires a string"
                )
            if operator == "regex":
                try:
                    re.compile(expected)
                except re.error as exc:
                    raise PolicyValidationError(
                        f"rule {rule_id!r} has invalid regex: {exc}"
                    ) from exc
    return dict(conditions)


def policy_from_dict(data: Mapping[str, Any]) -> Policy:
    """Validate and compile a policy from a JSON-compatible mapping."""

    data = _require_mapping(data, "policy")
    unknown = set(data) - _POLICY_KEYS
    if unknown:
        raise PolicyValidationError(f"unknown policy keys: {sorted(unknown)}")

    policy_id = data.get("policy_id")
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise PolicyValidationError("policy_id must be a non-empty string")

    default_effect = data.get("default_effect", "deny")
    if default_effect not in _ACTIONS:
        raise PolicyValidationError(f"invalid default_effect: {default_effect!r}")

    description = data.get("description", "")
    if not isinstance(description, str):
        raise PolicyValidationError("description must be a string")

    raw_rules = data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise PolicyValidationError("rules must be a list")

    rules: list[Rule] = []
    seen_ids: set[str] = set()
    for index, raw_rule in enumerate(raw_rules):
        rule_data = _require_mapping(raw_rule, f"rules[{index}]")
        unknown = set(rule_data) - _RULE_KEYS
        if unknown:
            raise PolicyValidationError(
                f"rule {index} has unknown keys: {sorted(unknown)}"
            )

        rule_id = rule_data.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise PolicyValidationError(f"rule {index} id must be a non-empty string")
        if rule_id in seen_ids:
            raise PolicyValidationError(f"duplicate rule id: {rule_id!r}")
        seen_ids.add(rule_id)

        tool = rule_data.get("tool")
        if not isinstance(tool, str) or not tool.strip():
            raise PolicyValidationError(f"rule {rule_id!r} tool must be a non-empty string")

        effect = rule_data.get("effect")
        if effect not in _ACTIONS:
            raise PolicyValidationError(f"rule {rule_id!r} has invalid effect {effect!r}")

        reason = rule_data.get("reason", "")
        if not isinstance(reason, str):
            raise PolicyValidationError(f"rule {rule_id!r} reason must be a string")

        raw_when = rule_data.get("when", {})
        when = _require_mapping(raw_when, f"rule {rule_id!r} when")
        when = {
            str(argument): _validate_conditions(conditions, rule_id, str(argument))
            for argument, conditions in when.items()
        }

        raw_provenance = rule_data.get("provenance", {})
        provenance_map = _require_mapping(raw_provenance, f"rule {rule_id!r} provenance")
        provenance: dict[str, str] = {}
        for argument, mode in provenance_map.items():
            if mode not in _PROVENANCE_MODES:
                raise PolicyValidationError(
                    f"rule {rule_id!r} provenance for {argument!r} must be one of "
                    f"{sorted(_PROVENANCE_MODES)}"
                )
            provenance[str(argument)] = str(mode)

        rules.append(
            Rule(
                id=rule_id,
                tool=tool,
                effect=effect,
                when=when,
                provenance=provenance,
                reason=reason,
            )
        )

    return Policy(
        policy_id=policy_id,
        rules=tuple(rules),
        default_effect=default_effect,
        description=description,
    )


def load_policy(path: str | Path) -> Policy:
    """Load and validate a JSON policy file."""

    policy_path = Path(path)
    with policy_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return policy_from_dict(data)


def evaluate_policy(policy: Policy, call: ToolCall) -> Decision:
    """Evaluate all matching rules with deny > require_approval > allow.

    A matched allow rule is necessary for an action to be allowed; unmatched
    calls fall back to ``policy.default_effect``. A broad rule that matches a
    call can therefore deliberately shadow a narrower allow rule.
    """

    matched = [rule for rule in policy.rules if rule.matches(call)]
    denies = [rule for rule in matched if rule.effect == "deny"]
    approvals = [rule for rule in matched if rule.effect == "require_approval"]
    allows = [rule for rule in matched if rule.effect == "allow"]

    if denies:
        decisive = denies[0]
        action: Action = "deny"
        reason = decisive.reason or f"blocked by rule {decisive.id!r}"
    elif approvals:
        decisive = approvals[0]
        action = "require_approval"
        reason = decisive.reason or f"approval required by rule {decisive.id!r}"
    elif allows:
        decisive = allows[0]
        action = "allow"
        reason = decisive.reason or f"allowed by rule {decisive.id!r}"
    else:
        action = policy.default_effect
        reason = f"no rule matched; default effect is {policy.default_effect}"

    return Decision(
        action=action,
        reason=reason,
        matched_rules=tuple(rule.id for rule in matched),
        policy_id=policy.policy_id,
    )

