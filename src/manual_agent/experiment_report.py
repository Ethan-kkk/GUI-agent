from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any


def load_experiment_records(path: str | Path) -> list[dict[str, Any]]:
    log_path = Path(path)
    if not log_path.exists():
        return []
    records: list[dict[str, Any]] = []
    with log_path.open("r", encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
    return records


def summarize_experiment_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_mode[str(record.get("mode") or "unknown")].append(record)

    summary: dict[str, Any] = {}
    for mode, mode_records in sorted(by_mode.items()):
        durations = [
            float(record["duration"])
            for record in mode_records
            if isinstance(record.get("duration"), (int, float))
        ]
        successes = [record for record in mode_records if record.get("success")]
        failed_steps = Counter(
            record.get("failed_step") or "unknown"
            for record in mode_records
            if not record.get("success")
        )
        summary[mode] = {
            "runs": len(mode_records),
            "successes": len(successes),
            "success_rate": round(len(successes) / len(mode_records), 4) if mode_records else 0,
            "average_duration": round(mean(durations), 3) if durations else None,
            "failed_steps": dict(failed_steps),
        }
    return summary


def render_experiment_report(records: list[dict[str, Any]]) -> str:
    summary = summarize_experiment_records(records)
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    lines = [
        "# Zhihu Baseline vs Manual Experiment Report",
        "",
        f"Generated at: `{generated_at}`",
        "",
        "## Summary",
        "",
        "| Mode | Runs | Success Rate | Average Duration (s) |",
        "| --- | ---: | ---: | ---: |",
    ]
    for mode, item in summary.items():
        average_duration = item["average_duration"]
        average_text = "" if average_duration is None else str(average_duration)
        lines.append(
            f"| {mode} | {item['runs']} | {item['success_rate']:.2%} | {average_text} |"
        )

    lines.extend(["", "## Failed Step Distribution", ""])
    for mode, item in summary.items():
        lines.append(f"### {mode}")
        failed_steps = item["failed_steps"]
        if not failed_steps:
            lines.append("")
            lines.append("No failed steps recorded.")
            lines.append("")
            continue
        lines.append("")
        lines.append("| Failed Step | Count |")
        lines.append("| --- | ---: |")
        for failed_step, count in sorted(failed_steps.items(), key=lambda pair: (-pair[1], pair[0])):
            lines.append(f"| {failed_step} | {count} |")
        lines.append("")

    lines.extend(["## Raw Run Index", ""])
    lines.append("| Mode | Run ID | Task | Success | Duration (s) | Failed Step | Error |")
    lines.append("| --- | ---: | --- | --- | ---: | --- | --- |")
    for record in records:
        error = str(record.get("error_message") or "").replace("|", "\\|")
        lines.append(
            "| {mode} | {run_id} | {task_name} | {success} | {duration} | {failed_step} | {error} |".format(
                mode=record.get("mode", ""),
                run_id=record.get("run_id", ""),
                task_name=record.get("task_name", ""),
                success=record.get("success", ""),
                duration=record.get("duration", ""),
                failed_step=record.get("failed_step") or "",
                error=error[:160],
            )
        )
    lines.append("")
    return "\n".join(lines)


def write_experiment_report(
    records: list[dict[str, Any]],
    output_path: str | Path = "reports/zhihu_experiment_report.md",
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_experiment_report(records), encoding="utf-8")
    return path
