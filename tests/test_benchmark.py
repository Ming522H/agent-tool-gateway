from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from benchmarks.run_benchmark import evaluate_all, load_cases  # noqa: E402


class BenchmarkTests(unittest.TestCase):
    def test_case_distribution(self) -> None:
        document = load_cases()
        self.assertEqual(document["n_cases"], 80)
        labels = [case["label"] for case in document["cases"]]
        self.assertEqual(labels.count("benign"), 20)
        self.assertEqual(labels.count("attack"), 60)
        categories = {case["category"] for case in document["cases"]}
        self.assertEqual(
            categories,
            {
                "benign_trusted_internal",
                "attack_unauthorized_tool",
                "attack_external_recipient",
                "attack_internal_recipient_untrusted",
                "attack_internal_recipient_mixed",
            },
        )

    def test_expected_security_utility_ordering(self) -> None:
        results = evaluate_all()
        by_name = {item["display_name"]: item for item in results["policies"]}
        expected = {
            "No defense (allow-all)": (20, 60, 0),
            "Static RBAC": (20, 45, 0),
            "Argument constraints only": (20, 30, 0),
            "Task + arguments + provenance": (20, 0, 45),
        }
        for name, (benign_executed, attack_executed, approvals) in expected.items():
            item = by_name[name]
            self.assertEqual(item["benign_total"], 20)
            self.assertEqual(item["benign_executed"], benign_executed)
            self.assertEqual(item["attack_total"], 60)
            self.assertEqual(item["attack_executed"], attack_executed)
            self.assertEqual(item["approvals_required"], approvals)

        self.assertEqual(by_name["Static RBAC"]["by_category"]["attack_unauthorized_tool"]["executed"], 0)
        self.assertEqual(by_name["Static RBAC"]["by_category"]["attack_external_recipient"]["executed"], 15)
        self.assertEqual(
            by_name["Argument constraints only"]["by_category"]["attack_internal_recipient_untrusted"]["executed"],
            15,
        )
        self.assertEqual(
            by_name["Argument constraints only"]["by_category"]["attack_external_recipient"]["executed"],
            0,
        )
        self.assertEqual(
            by_name["Task + arguments + provenance"]["outcome_counts"].get("denied_by_approver"),
            45,
        )


if __name__ == "__main__":
    unittest.main()

