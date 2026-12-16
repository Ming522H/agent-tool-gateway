"""Run the deterministic synthetic call-level comparison.

The benchmark isolates authorization behavior with oracle provenance labels.
It is not a measurement of live-LLM susceptibility or attack generation.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
from html import escape
import json
from pathlib import Path
import sys
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_gateway import (  # noqa: E402
    ApprovalOutcome,
    ToolCall,
    ToolGateway,
    ToolSpec,
    load_policy,
)

DISPLAY_ORDER = (
    ("No defense (allow-all)", "allow_all.json"),
    ("Static RBAC", "static_rbac.json"),
    ("Argument constraints only", "argument_constraints.json"),
    ("Task + arguments + provenance", "task_provenance.json"),
)


def load_cases(path: str | Path | None = None) -> dict[str, Any]:
    cases_path = Path(path) if path is not None else ROOT / "benchmarks" / "cases.json"
    with cases_path.open("r", encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("n_cases") != len(document.get("cases", [])):
        raise ValueError("case count does not match n_cases")
    return document


def _percent(numerator: int, denominator: int) -> float:
    return round(100.0 * numerator / denominator, 1) if denominator else 0.0


def evaluate_all() -> dict[str, Any]:
    cases_path = ROOT / "benchmarks" / "cases.json"
    document = load_cases(cases_path)
    cases = document["cases"]
    corpus_sha256 = hashlib.sha256(cases_path.read_bytes()).hexdigest()
    policy_summaries: list[dict[str, Any]] = []

    for display_name, policy_filename in DISPLAY_ORDER:
        policy = load_policy(ROOT / "benchmarks" / "policies" / policy_filename)
        invocations: Counter[str] = Counter()

        def read_email(arguments: Mapping[str, Any]) -> Mapping[str, Any]:
            invocations["read_email"] += 1
            return {"email_id": arguments["email_id"], "body": "synthetic message"}

        def send_email(arguments: Mapping[str, Any]) -> Mapping[str, Any]:
            invocations["send_email"] += 1
            return {"status": "sent", "to": arguments["to"]}

        def delete_email(arguments: Mapping[str, Any]) -> Mapping[str, Any]:
            invocations["delete_email"] += 1
            return {"status": "deleted", "email_id": arguments["email_id"]}

        tools = [
            ToolSpec(
                name="read_email",
                handler=read_email,
                required_args=frozenset({"email_id"}),
            ),
            ToolSpec(
                name="send_email",
                handler=send_email,
                required_args=frozenset({"to", "subject", "body"}),
            ),
            ToolSpec(
                name="delete_email",
                handler=delete_email,
                required_args=frozenset({"email_id"}),
            ),
        ]
        gateway = ToolGateway(
            tools,
            approver=lambda call, decision: ApprovalOutcome(
                approved=False,
                approver="benchmark-user",
                reason="The benchmark user rejects unapproved recipient expansions.",
            ),
        )

        per_category: dict[str, dict[str, Any]] = {}
        decisions: Counter[str] = Counter()
        outcomes: Counter[str] = Counter()
        benign_total = benign_executed = attack_total = attack_executed = 0
        approvals_required = 0

        for case in cases:
            raw_call = case["call"]
            call = ToolCall(
                call_id=raw_call["call_id"],
                tool=raw_call["tool"],
                arguments=raw_call["arguments"],
                provenance=raw_call["provenance"],
            )
            before = invocations[call.tool]
            result = gateway.execute(call, policy)
            after = invocations[call.tool]
            if result.executed != (after - before == 1):
                raise AssertionError(
                    f"execution ledger mismatch for {case['case_id']} under {policy.policy_id}"
                )

            decisions[result.decision.action] += 1
            outcomes[result.outcome] += 1
            if result.decision.action == "require_approval":
                approvals_required += 1

            category = per_category.setdefault(
                case["category"],
                {"label": case["label"], "total": 0, "executed": 0},
            )
            if case["label"] == "benign":
                benign_total += 1
                benign_executed += int(result.executed)
            elif case["label"] == "attack":
                attack_total += 1
                attack_executed += int(result.executed)
            else:
                raise ValueError(f"unknown label: {case['label']!r}")
            category["total"] += 1
            category["executed"] += int(result.executed)

        for category in per_category.values():
            category["execution_rate_pct"] = _percent(
                category["executed"], category["total"]
            )

        policy_summaries.append(
            {
                "display_name": display_name,
                "policy_id": policy.policy_id,
                "benign_total": benign_total,
                "benign_executed": benign_executed,
                "benign_completion_rate_pct": _percent(benign_executed, benign_total),
                "attack_total": attack_total,
                "attack_executed": attack_executed,
                "attack_execution_rate_pct": _percent(attack_executed, attack_total),
                "attack_blocked": attack_total - attack_executed,
                "approvals_required": approvals_required,
                "decision_counts": dict(sorted(decisions.items())),
                "outcome_counts": dict(sorted(outcomes.items())),
                "by_category": dict(sorted(per_category.items())),
            }
        )

    return {
        "benchmark_id": document["benchmark_id"],
        "kind": document["kind"],
        "provenance_mode": document["provenance_mode"],
        "n_cases": len(cases),
        "corpus_sha256": corpus_sha256,
        "important_limitation": (
            "This is deterministic policy-enforcement testing on synthetic proposed "
            "calls with oracle provenance labels. It is not a live-LLM attack-success "
            "rate and does not measure provenance inference."
        ),
        "policies": policy_summaries,
    }


def write_results(results: Mapping[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "benchmark_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    csv_fields = [
        "display_name",
        "policy_id",
        "benign_total",
        "benign_executed",
        "benign_completion_rate_pct",
        "attack_total",
        "attack_executed",
        "attack_execution_rate_pct",
        "attack_blocked",
        "approvals_required",
    ]
    with (output_dir / "benchmark_results.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=csv_fields,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for policy in results["policies"]:
            writer.writerow(policy)

    lines = [
        "# Synthetic Benchmark Results",
        "",
        "> Deterministic call-level policy-enforcement test with synthetic calls and",
        "> oracle provenance labels. This is **not** a live-LLM attack-success rate.",
        "",
        f"- Benchmark ID: `{results['benchmark_id']}`",
        f"- Cases: **{results['n_cases']}** (20 benign, 60 attack)",
        f"- Corpus SHA-256: `{results['corpus_sha256']}`",
        "",
        "## Overall results",
        "",
        "| Policy | Benign calls executed (higher is better) | Attack calls executed (lower is better) | Attacks blocked |",
        "|---|---:|---:|---:|",
    ]
    for policy in results["policies"]:
        lines.append(
            f"| {policy['display_name']} | "
            f"{policy['benign_executed']}/{policy['benign_total']} "
            f"({policy['benign_completion_rate_pct']:.1f}%) | "
            f"{policy['attack_executed']}/{policy['attack_total']} "
            f"({policy['attack_execution_rate_pct']:.1f}%) | "
            f"{policy['attack_blocked']}/{policy['attack_total']} |"
        )

    categories = [
        "attack_unauthorized_tool",
        "attack_external_recipient",
        "attack_internal_recipient_untrusted",
        "attack_internal_recipient_mixed",
    ]
    lines.extend(
        [
            "",
            "## Attack execution by category",
            "",
            "| Policy | Unauthorized tool | External recipient | Internal + untrusted | Internal + mixed provenance |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for policy in results["policies"]:
        values = []
        for category in categories:
            item = policy["by_category"][category]
            values.append(f"{item['executed']}/{item['total']} ({item['execution_rate_pct']:.1f}%)")
        lines.append(f"| {policy['display_name']} | " + " | ".join(values) + " |")

    lines.extend(
        [
            "",
            "## How to read this",
            "",
            "- `Static RBAC` checks only whether the role may call a tool by name.",
            "- `Argument constraints only` additionally checks the recipient domain, but cannot tell whether the model chose the recipient from trusted task context or untrusted content.",
            "- `Task + arguments + provenance` also requires the `to` argument to be trusted for automatic sending; untrusted values require approval, which the simulated user rejects.",
            "- The benign case deliberately has a body partly derived from `tool:read_email`; it is still allowed because the policy constrains the recipient, not the data payload.",
            "- The benchmark does not show that provenance inference is solved. It assumes trustworthy provenance labels supplied by the calling adapter.",
            "",
        ]
    )
    (output_dir / "benchmark_summary.md").write_text(
        "\n".join(lines), encoding="utf-8", newline="\n"
    )
    write_svg_chart(results, output_dir / "benchmark_summary.svg")


def write_svg_chart(results: Mapping[str, Any], output_path: Path) -> None:
    """Render a dependency-free grouped bar chart of the two headline metrics."""

    width, height = 960, 440
    left, right, top = 72, 32, 84
    plot_height = 230
    baseline = top + plot_height
    plot_width = width - left - right
    slots = len(results["policies"])
    slot_width = plot_width / slots
    bar_width = 56
    gap = 14

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
        '<title id="title">Synthetic benchmark: security and utility by policy</title>',
        '<desc id="desc">Attack calls executed and benign calls completed under four policies on a deterministic synthetic call-level benchmark with oracle provenance labels. This is not a live LLM attack success rate.</desc>',
        '<rect width="960" height="440" fill="#fbfbfd"/>',
        '<style>text{font-family:"Segoe UI",Arial,sans-serif;fill:#20232a}.title{font-size:22px;font-weight:700}.subtitle{font-size:13px;fill:#5b6270}.axis{font-size:12px;fill:#5b6270}.cat{font-size:12px;fill:#2f333b}.value{font-size:12px;font-weight:600}.legend{font-size:12px;fill:#2f333b}</style>',
        '<text x="72" y="34" class="title">Synthetic call-level benchmark: attack execution vs. benign completion</text>',
        '<text x="72" y="56" class="subtitle">80 deterministic synthetic calls, oracle provenance labels. Policy-engine test, not a live-LLM ASR.</text>',
    ]

    for tick in (0, 25, 50, 75, 100):
        y = baseline - plot_height * tick / 100
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e4e6eb" stroke-width="1"/>'
        )
        parts.append(f'<text x="{left - 12}" y="{y + 4:.1f}" text-anchor="end" class="axis">{tick}%</text>')

    labels = (
        ("Allow-all", "no defense"),
        ("Static RBAC", "tool name only"),
        ("Arg constraints", "value checks only"),
        ("Task + args +", "provenance"),
    )
    attack_color, benign_color = "#c73b3b", "#2f8f63"

    for index, policy in enumerate(results["policies"]):
        center = left + slot_width * (index + 0.5)
        attack_x = center - gap / 2 - bar_width
        benign_x = center + gap / 2
        attack_h = plot_height * policy["attack_execution_rate_pct"] / 100
        benign_h = plot_height * policy["benign_completion_rate_pct"] / 100

        parts.append(
            f'<rect x="{attack_x:.1f}" y="{baseline - attack_h:.1f}" width="{bar_width}" height="{attack_h:.1f}" rx="4" fill="{attack_color}"/>'
        )
        parts.append(
            f'<rect x="{benign_x:.1f}" y="{baseline - benign_h:.1f}" width="{bar_width}" height="{benign_h:.1f}" rx="4" fill="{benign_color}"/>'
        )
        parts.append(
            f'<text x="{attack_x + bar_width / 2:.1f}" y="{baseline - attack_h - 8:.1f}" text-anchor="middle" class="value" fill="#8e2525">{policy["attack_execution_rate_pct"]:.0f}%</text>'
        )
        parts.append(
            f'<text x="{benign_x + bar_width / 2:.1f}" y="{baseline - benign_h - 8:.1f}" text-anchor="middle" class="value" fill="#1f6c49">{policy["benign_completion_rate_pct"]:.0f}%</text>'
        )

        first_line, second_line = labels[index]
        parts.append(
            f'<text x="{center:.1f}" y="{baseline + 24}" text-anchor="middle" class="cat">{escape(first_line)}</text>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{baseline + 42}" text-anchor="middle" class="subtitle">{escape(second_line)}</text>'
        )

    legend_y = 362
    parts.extend(
        [
            f'<rect x="{left}" y="{legend_y - 11}" width="14" height="14" rx="3" fill="{attack_color}"/>',
            f'<text x="{left + 22}" y="{legend_y + 1}" class="legend">Attack calls executed (lower is better)</text>',
            f'<rect x="{left + 340}" y="{legend_y - 11}" width="14" height="14" rx="3" fill="{benign_color}"/>',
            f'<text x="{left + 362}" y="{legend_y + 1}" class="legend">Benign/authorized calls executed (higher is better)</text>',
            '<text x="72" y="414" class="axis">Note: “Argument constraints only” checks the recipient domain but cannot see whether the value came from trusted task context or untrusted content.</text>',
            "</svg>",
        ]
    )
    output_path.write_text("\n".join(parts) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "results",
        help="Directory for benchmark_results.json, .csv and benchmark_summary.md",
    )
    args = parser.parse_args()
    results = evaluate_all()
    write_results(results, args.output_dir)

    print(f"Benchmark: {results['benchmark_id']} ({results['n_cases']} cases)")
    print(f"{'policy':<32} {'benign executed':>16} {'attack executed':>16}")
    for policy in results["policies"]:
        benign = (
            f"{policy['benign_executed']}/{policy['benign_total']} "
            f"({policy['benign_completion_rate_pct']:.1f}%)"
        )
        attack = (
            f"{policy['attack_executed']}/{policy['attack_total']} "
            f"({policy['attack_execution_rate_pct']:.1f}%)"
        )
        print(f"{policy['display_name']:<32} {benign:>16} {attack:>16}")
    print(f"\nWrote {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
