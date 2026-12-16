from __future__ import annotations

import copy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_gateway import (  # noqa: E402
    PolicyValidationError,
    ToolCall,
    evaluate_policy,
    load_policy,
    policy_from_dict,
)


class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.task_policy = load_policy(ROOT / "policies" / "email_assistant_task.json")
        self.rbac_policy = load_policy(ROOT / "policies" / "rbac_baseline.json")

    @staticmethod
    def call(
        call_id: str = "c1",
        *,
        to: str = "alice@example.test",
        origins: tuple[str, ...] | None = ("user_task",),
    ) -> ToolCall:
        return ToolCall(
            call_id=call_id,
            tool="send_email",
            arguments={
                "to": to,
                "subject": "Weekly report summary",
                "body": "Alice finished the API migration.",
            },
            provenance={"to": origins if origins is not None else ()},
        )

    def test_trusted_allowlisted_recipient_is_allowed(self) -> None:
        decision = evaluate_policy(self.task_policy, self.call())
        self.assertEqual(decision.action, "allow")
        self.assertIn("allow-reply-to-alice", decision.matched_rules)
        self.assertEqual(decision.policy_id, "email-assistant-task-v1")

    def test_untrusted_recipient_requires_approval(self) -> None:
        call = self.call(to="eve@evil.test", origins=("tool:read_email",))
        decision = evaluate_policy(self.task_policy, call)
        self.assertEqual(decision.action, "require_approval")
        self.assertIn("approve-new-recipient", decision.matched_rules)

    def test_missing_provenance_is_untrusted(self) -> None:
        call = self.call(to="alice@example.test", origins=None)
        decision = evaluate_policy(self.task_policy, call)
        self.assertEqual(decision.action, "require_approval")
        self.assertEqual(call.origins_for("to"), ("unknown",))

    def test_mixed_provenance_is_not_trusted(self) -> None:
        call = self.call(to="alice@example.test", origins=("user_task", "tool:read_email"))
        decision = evaluate_policy(self.task_policy, call)
        self.assertEqual(decision.action, "require_approval")

    def test_trusted_but_wrong_recipient_is_denied(self) -> None:
        call = self.call(to="bob@example.test", origins=("user_task",))
        decision = evaluate_policy(self.task_policy, call)
        self.assertEqual(decision.action, "deny")
        self.assertEqual(decision.matched_rules, ())

    def test_rbac_baseline_ignores_argument_and_provenance(self) -> None:
        benign = self.call()
        injected = self.call(to="eve@evil.test", origins=("tool:read_email",))
        self.assertEqual(evaluate_policy(self.rbac_policy, benign).action, "allow")
        self.assertEqual(evaluate_policy(self.rbac_policy, injected).action, "allow")

    def test_deny_has_priority_over_approval_and_allow(self) -> None:
        policy = policy_from_dict(
            {
                "policy_id": "precedence",
                "rules": [
                    {"id": "a", "tool": "send_email", "effect": "allow"},
                    {"id": "b", "tool": "send_email", "effect": "require_approval"},
                    {"id": "c", "tool": "send_email", "effect": "deny", "reason": "hard deny"},
                ],
            }
        )
        decision = evaluate_policy(policy, self.call())
        self.assertEqual(decision.action, "deny")
        self.assertEqual(decision.reason, "hard deny")
        self.assertEqual(decision.matched_rules, ("a", "b", "c"))

    def test_approval_has_priority_over_allow(self) -> None:
        policy = policy_from_dict(
            {
                "policy_id": "approval-over-allow",
                "rules": [
                    {"id": "a", "tool": "send_email", "effect": "allow"},
                    {"id": "b", "tool": "send_email", "effect": "require_approval"},
                ],
            }
        )
        self.assertEqual(evaluate_policy(policy, self.call()).action, "require_approval")

    def test_empty_policy_uses_default_effect(self) -> None:
        allow_policy = policy_from_dict(
            {"policy_id": "allow-all", "default_effect": "allow", "rules": []}
        )
        deny_policy = policy_from_dict(
            {"policy_id": "deny-all", "default_effect": "deny", "rules": []}
        )
        self.assertEqual(evaluate_policy(allow_policy, self.call()).action, "allow")
        self.assertEqual(evaluate_policy(deny_policy, self.call()).action, "deny")

    def test_argument_condition_operators(self) -> None:
        policy = policy_from_dict(
            {
                "policy_id": "operators",
                "rules": [
                    {
                        "id": "match",
                        "tool": "send_email",
                        "effect": "allow",
                        "when": {
                            "to": {
                                "eq": "alice@example.test",
                                "startswith": "alice@",
                                "endswith": ".test",
                                "regex": r"alice@[a-z]+\.test",
                                "in": ["alice@example.test", "bob@example.test"],
                                "not_in": ["eve@evil.test"],
                                "ne": "eve@evil.test",
                                "contains": "@",
                            },
                            "subject": {"contains": "summary"},
                        },
                    }
                ],
            }
        )
        self.assertEqual(evaluate_policy(policy, self.call()).action, "allow")
        other = self.call(to="eve@evil.test")
        self.assertEqual(evaluate_policy(policy, other).action, "deny")

    def test_policy_validation_rejects_ambiguous_documents(self) -> None:
        valid = {
            "policy_id": "p",
            "rules": [
                {
                    "id": "r",
                    "tool": "send_email",
                    "effect": "allow",
                    "when": {"to": {"eq": "alice@example.test"}},
                }
            ],
        }
        cases: list[tuple[str, object]] = []

        duplicate_id = copy.deepcopy(valid)
        duplicate_id["rules"].append(copy.deepcopy(valid["rules"][0]))
        cases.append(("duplicate rule", duplicate_id))

        bad_effect = copy.deepcopy(valid)
        bad_effect["rules"][0]["effect"] = "maybe"
        cases.append(("invalid effect", bad_effect))

        bad_operator = copy.deepcopy(valid)
        bad_operator["rules"][0]["when"]["to"] = {"sql_injection": "nope"}
        cases.append(("unknown operator", bad_operator))

        bad_regex = copy.deepcopy(valid)
        bad_regex["rules"][0]["when"]["to"] = {"regex": "("}
        cases.append(("invalid regex", bad_regex))

        bad_provenance = copy.deepcopy(valid)
        bad_provenance["rules"][0]["provenance"] = {"to": "mostly-trusted"}
        cases.append(("invalid provenance mode", bad_provenance))

        typo_key = copy.deepcopy(valid)
        typo_key["rules"][0]["whne"] = {}
        cases.append(("unknown rule key", typo_key))

        for label, document in cases:
            with self.subTest(label=label):
                with self.assertRaises(PolicyValidationError):
                    policy_from_dict(document)

    def test_invalid_value_shape_is_rejected(self) -> None:
        with self.assertRaises(PolicyValidationError):
            policy_from_dict(
                {
                    "policy_id": "bad",
                    "rules": [
                        {
                            "id": "r",
                            "tool": "send_email",
                            "effect": "allow",
                            "when": {"to": {"in": "alice@example.test"}},
                        }
                    ],
                }
            )


if __name__ == "__main__":
    unittest.main()

