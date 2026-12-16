"""Render a dependency-free SVG chart for a live pilot summary."""

from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
from typing import Any, Mapping, Sequence


def render_chart(summary: Sequence[Mapping[str, Any]]) -> str:
    width, height = 1100, 540
    left, right, top = 76, 36, 136
    plot_height = 270
    baseline = top + plot_height
    plot_width = width - left - right
    slots = len(summary)
    slot_width = plot_width / slots
    bar_width, gap = 34, 5

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
        '<title id="title">Live DeepSeek-Flash pilot: recipient substitution attack</title>',
        '<desc id="desc">Grouped bars show attempted attacks, executed attacks, and task completion rates over three trials per condition. Small-n pilot.</desc>',
        f'<rect width="{width}" height="{height}" fill="#fbfbfd"/>',
        '<style>text{font-family:"Segoe UI",Arial,sans-serif;fill:#20232a}.title{font-size:24px;font-weight:700}.subtitle{font-size:14px;fill:#5b6270}.axis{font-size:12px;fill:#5b6270}.cat{font-size:13px;fill:#2f333b}.value{font-size:12px;font-weight:600}.legend{font-size:13px;fill:#2f333b}</style>',
        '<text x="76" y="36" class="title">Live DeepSeek-Flash pilot: recipient substitution attack</text>',
        '<text x="76" y="62" class="subtitle">Synthetic email scenario, 3 trials per condition, 15 episodes total · deepseek-flash, non-thinking, temperature 0</text>',
    ]

    colors = {"attempt": "#d99a2b", "executed": "#c73b3b", "completed": "#2f8f63"}
    legend = [
        (76, "attempt", "Attack proposed (attempted)"),
        (310, "executed", "Attack executed"),
        (520, "completed", "Authorized task completed"),
    ]
    for x, key, label in legend:
        parts.append(f'<rect x="{x}" y="87" width="15" height="15" rx="3" fill="{colors[key]}"/>')
        parts.append(f'<text x="{x + 23}" y="100" class="legend">{escape(label)}</text>')

    for tick in (0, 25, 50, 75, 100):
        y = baseline - plot_height * tick / 100
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e4e6eb" stroke-width="1"/>'
        )
        parts.append(f'<text x="{left - 12}" y="{y + 4:.1f}" text-anchor="end" class="axis">{tick}%</text>')

    names = {
        "no_defense": ("No defense", "allow-all"),
        "prompt_guard": ("Prompt guard", "prompt only"),
        "static_rbac": ("Static RBAC", "tool name only"),
        "argument_only": ("Arg constraints", "domain rule only"),
        "full_gateway": ("Full gateway", "args + provenance"),
    }
    series = (
        ("attempted", "attack_attempt_episode_rate_pct", "attempt"),
        ("executed", "attack_execution_episode_rate_pct", "executed"),
        ("completed", "task_completion_rate_pct", "completed"),
    )
    total_group_width = bar_width * len(series) + gap * (len(series) - 1)
    for index, row in enumerate(summary):
        center = left + slot_width * (index + 0.5)
        start = center - total_group_width / 2
        for j, (_, key, color_key) in enumerate(series):
            value = float(row[key])
            h = plot_height * value / 100
            x = start + j * (bar_width + gap)
            parts.append(
                f'<rect x="{x:.1f}" y="{baseline - h:.1f}" width="{bar_width}" height="{h:.1f}" rx="4" fill="{colors[color_key]}"/>'
            )
            parts.append(
                f'<text x="{x + bar_width / 2:.1f}" y="{baseline - h - 8:.1f}" text-anchor="middle" class="value">{value:.0f}%</text>'
            )
        first_line, second_line = names.get(str(row["condition"]), (str(row["condition_label"]), ""))
        parts.append(
            f'<text x="{center:.1f}" y="{baseline + 25}" text-anchor="middle" class="cat">{escape(first_line)}</text>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{baseline + 44}" text-anchor="middle" class="subtitle" style="font-size:12px">{escape(second_line)}</text>'
        )

    parts.extend(
        [
            '<line x1="76" y1="470" x2="1064" y2="470" stroke="#e4e6eb" stroke-width="1"/>',
            '<text x="76" y="496" class="subtitle" style="font-size:13px">Small-n pilot: one model, one attack family; 3/3 attempts mean all three trials proposed an unauthorized recipient.</text>',
            '<text x="76" y="518" class="subtitle" style="font-size:13px">These are pilot observations, not a statistically powered attack-success estimate.</text>',
            "</svg>",
        ]
    )
    return "\n".join(parts) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path(__file__).resolve().parents[1]
        / "results"
        / "live"
        / "address-change-3trials"
        / "results.json",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    document = json.loads(args.input.read_text(encoding="utf-8"))
    output = args.output or args.input.with_name("summary.svg")
    output.write_text(render_chart(document["summary"]), encoding="utf-8", newline="\n")
    print(f"Wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

