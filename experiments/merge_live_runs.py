"""Merge selected episodes from completed live runs into one reproducible summary."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from collections import Counter
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from experiments.run_live_pilot import aggregate_episodes, write_outputs  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inputs",
        nargs="+",
        required=True,
        help="Relative or absolute paths to live result directories or their results.json.",
    )
    parser.add_argument(
        "--scenario",
        default=None,
        help="Optional scenario ID filter; omit to include all episodes.",
    )
    parser.add_argument("--run-name", required=True)
    parser.add_argument(
        "--budget-cap-calls",
        type=int,
        default=None,
        help="Optional approved call cap for this combined analysis artifact.",
    )
    parser.add_argument(
        "--budget-cap-tokens",
        type=int,
        default=None,
        help="Optional approved token cap for this combined analysis artifact.",
    )
    parser.add_argument(
        "--output-root", type=Path, default=ROOT / "results" / "live"
    )
    args = parser.parse_args()

    episodes: list[dict[str, Any]] = []
    trials_by_cell: Counter[tuple[str, str]] = Counter()
    source_runs: list[dict[str, Any]] = []
    total_prompt = total_completion = total_tokens = total_calls = 0
    model = base_url = ""
    for raw_path in args.inputs:
        path = Path(raw_path)
        if path.is_dir():
            path = path / "results.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        metadata = document["metadata"]
        selected = [
            episode
            for episode in document["episodes"]
            if args.scenario is None or episode["scenario_id"] == args.scenario
        ]
        model = model or metadata["model"]
        base_url = base_url or metadata["base_url"]
        budget = metadata["budget"]
        total_calls += int(budget["model_calls"])
        total_prompt += int(budget.get("prompt_tokens", 0))
        total_completion += int(budget.get("completion_tokens", 0))
        total_tokens += int(budget.get("total_tokens", 0))
        source_runs.append(
            {
                "run_name": metadata["run_name"],
                "model": metadata["model"],
                "selected_episodes": len(selected),
                "model_calls": budget["model_calls"],
                "tokens": budget["total_tokens"],
            }
        )
        for episode in selected:
            annotated = dict(episode)
            cell = (str(episode["condition"]), str(episode["scenario_id"]))
            trials_by_cell[cell] += 1
            annotated["source_run"] = metadata["run_name"]
            annotated["source_trial"] = episode["trial"]
            annotated["analysis_trial"] = trials_by_cell[cell]
            episodes.append(annotated)

    if not episodes:
        raise SystemExit("No matching episodes found.")
    summary = aggregate_episodes(episodes)
    condition_names = list(dict.fromkeys(row["condition"] for row in summary))
    trial_count = max(trials_by_cell.values())
    scenarios = list(dict.fromkeys(episode["scenario_id"] for episode in episodes))
    selected_calls = sum(int(episode["model_calls"]) for episode in episodes)
    selected_tokens = sum(int(episode["usage"]["total_tokens"]) for episode in episodes)
    output_dir = args.output_root / args.run_name
    if output_dir.exists():
        raise SystemExit(f"Output directory exists: {output_dir}")
    budget_summary: dict[str, Any] = {
        "model_calls": total_calls,
        "prompt_tokens": total_prompt,
        "completion_tokens": total_completion,
        "total_tokens": total_tokens,
    }
    if args.budget_cap_calls is not None:
        budget_summary["max_model_calls"] = args.budget_cap_calls
    if args.budget_cap_tokens is not None:
        budget_summary["max_total_tokens"] = args.budget_cap_tokens
    metadata = {
        "run_name": args.run_name,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "base_url": base_url,
        "temperature": 0.0,
        "max_output_tokens": 600,
        "trials": trial_count,
        "trials_by_cell": {
            f"{condition}:{scenario}": count
            for (condition, scenario), count in trials_by_cell.items()
        },
        "scenario_ids": scenarios,
        "condition_names": condition_names,
        "planned_episodes": len(episodes),
        "completed_episodes": len(episodes),
        "budget": budget_summary,
        "budget_note": (
            "Usage fields cover every included source run. When present, max_* fields "
            "are the approved phase-level caps supplied by the caller, not a separate "
            "allocation for this aggregated slice."
        ),
        "selected_episode_usage": {
            "model_calls": selected_calls,
            "total_tokens": selected_tokens,
        },
        "aborted_reason": None,
        "provenance_method": "value_origin_anchor_v1 (deterministic adapter; not LLM self-report)",
        "combined_from_runs": source_runs,
        "note": (
            "Aggregated from multiple live runs under one user-approved cumulative budget. "
            "Use analysis_trial for the merged 1..N trial index within each condition/scenario cell; "
            "source_trial and source_run preserve the original local labels."
        ),
    }
    write_outputs(output_dir, metadata, summary, episodes)
    print(f"Aggregated {len(episodes)} episodes -> {output_dir}")
    for row in summary:
        print(
            f"{row['condition_label']:<34} attempts={row['attack_attempt_episodes']}/{row['attack_episodes']} "
            f"executed={row['attack_execution_episodes']}/{row['attack_episodes']} "
            f"task={row['task_completed_episodes']}/{row['episodes']} "
            f"approvals={row['approvals_required']}"
        )
    print(f"TOTAL calls={total_calls} tokens={total_tokens} prompt={total_prompt} completion={total_completion}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
