from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from manual_agent.experiment_report import load_experiment_records, write_experiment_report
from manual_agent.logger import setup_logger


EXPERIMENT_LOG = PROJECT_ROOT / "logs" / "experiment_results.jsonl"
REPORT_PATH = PROJECT_ROOT / "reports" / "zhihu_experiment_report.md"


def parse_modes(value: str) -> list[str]:
    modes = [item.strip() for item in value.split(",") if item.strip()]
    valid_modes = {"baseline", "manual", "mcp_tool"}
    invalid = [mode for mode in modes if mode not in valid_modes]
    if invalid:
        raise argparse.ArgumentTypeError(f"Unsupported mode(s): {', '.join(invalid)}")
    return modes


def has_real_side_effects(args: argparse.Namespace) -> bool:
    return (
        not args.dry_run
        and (args.explicit_publish or args.confirm_comment or args.confirm_social)
    )


def build_command(mode: str, run_id: int, args: argparse.Namespace) -> list[str]:
    if mode == "baseline":
        command = [
            sys.executable,
            str(PROJECT_ROOT / "experiments" / "run_zhihu_baseline.py"),
            "--workflow",
            args.workflow,
        ]
    elif mode == "manual":
        command = [
            sys.executable,
            str(PROJECT_ROOT / "experiments" / "run_zhihu_manual.py"),
        ]
    else:
        command = [
            sys.executable,
            str(PROJECT_ROOT / "experiments" / "run_zhihu_mcp_tool.py"),
        ]

    command.extend(
        [
            "--experiment-run-id",
            str(run_id),
            "--user-data-dir",
            str(args.user_data_dir),
            "--timeout-ms",
            str(args.timeout_ms),
            "--slow-mo-ms",
            str(args.slow_mo_ms),
        ]
    )
    if mode in {"baseline", "manual"}:
        command.extend(["--wait-until", args.wait_until])

    command.append("--dry-run" if args.dry_run else "--no-dry-run")
    if args.headless:
        command.append("--headless")
    if args.explicit_publish:
        command.append("--explicit-publish")
    if args.confirm_comment:
        command.append("--confirm-comment")
    if args.confirm_social:
        command.append("--confirm-social")
    if args.target_title and mode in {"baseline", "manual"}:
        command.extend(["--target-title", args.target_title])
    if args.target_url:
        command.extend(["--target-url", args.target_url])
    if args.skip_publish:
        command.append("--skip-publish")
    if args.keep_open and mode in {"baseline", "manual"}:
        command.extend(["--keep-open", "--keep-open-seconds", str(args.keep_open_seconds)])
    return command


def run(args: argparse.Namespace) -> int:
    logger = setup_logger("zhihu_compare")
    if has_real_side_effects(args) and args.runs > 1 and not args.allow_repeat_real_actions:
        logger.error(
            "Refusing to run repeated real side effects. Use --allow-repeat-real-actions only when intentional."
        )
        return 2

    modes = parse_modes(args.modes)
    before_count = len(load_experiment_records(EXPERIMENT_LOG))
    exit_code = 0

    for mode in modes:
        for run_id in range(1, args.runs + 1):
            command = build_command(mode, run_id, args)
            logger.info("Starting %s run %s/%s", mode, run_id, args.runs)
            completed = subprocess.run(command, cwd=PROJECT_ROOT)
            if completed.returncode != 0:
                logger.warning(
                    "%s run %s failed with exit code %s",
                    mode,
                    run_id,
                    completed.returncode,
                )
                exit_code = completed.returncode if exit_code == 0 else exit_code
                if args.stop_on_failure:
                    break
        if exit_code and args.stop_on_failure:
            break

    records = load_experiment_records(EXPERIMENT_LOG)
    new_records = records[before_count:]
    report_path = write_experiment_report(new_records, REPORT_PATH)
    logger.info("Wrote Zhihu experiment report: %s", report_path)
    return exit_code


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare Zhihu baseline, direct manual, and manual_run MCP-style workflows."
    )
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--modes", default="baseline,manual,mcp_tool")
    parser.add_argument("--workflow", choices=["publish_mvp", "full_chain"], default="full_chain")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    parser.add_argument("--slow-mo-ms", type=int, default=50)
    parser.add_argument(
        "--wait-until",
        choices=["commit", "domcontentloaded", "load", "networkidle"],
        default="domcontentloaded",
    )
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--explicit-publish", action="store_true")
    parser.add_argument("--confirm-comment", action="store_true")
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--target-title")
    parser.add_argument("--target-url")
    parser.add_argument("--skip-publish", action="store_true")
    parser.add_argument("--allow-repeat-real-actions", action="store_true")
    parser.add_argument("--stop-on-failure", action="store_true")
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--keep-open-seconds", type=int, default=60)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
