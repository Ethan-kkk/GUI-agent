from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from manual_agent.evaluator import Evaluator, ExperimentLogger
from manual_agent.logger import setup_logger
from manual_agent.tool_runtime import ManualAgentTools, ToolRuntimeConfig
from manual_agent.zhihu_workflow import DEFAULT_COMMENT_TEXT
from manual_agent.zhihu_writer import DEFAULT_ARTICLE_BODY, DEFAULT_ARTICLE_TITLE


def load_body_from_args(args: argparse.Namespace) -> str:
    if args.body_file:
        return Path(args.body_file).read_text(encoding="utf-8")
    return args.body


async def run(args: argparse.Namespace) -> int:
    logger = setup_logger("zhihu_mcp_tool")
    evaluator = Evaluator(PROJECT_ROOT / "logs" / "evaluator_runs.jsonl")
    experiment_logger = ExperimentLogger(PROJECT_ROOT / "logs" / "experiment_results.jsonl")
    record = evaluator.start_run(
        "zhihu_mcp_tool",
        metadata={
            "dry_run": args.dry_run,
            "user_data_dir": str(args.user_data_dir),
            "headless": args.headless,
            "skip_publish": args.skip_publish,
        },
    )
    experiment_record = None
    if args.experiment_run_id is not None:
        experiment_record = experiment_logger.start_run(
            mode="mcp_tool",
            run_id=args.experiment_run_id,
            task_name="zhihu_full_chain",
            metadata={"dry_run": args.dry_run, "skip_publish": args.skip_publish},
        )

    tools = ManualAgentTools(
        ToolRuntimeConfig(
            user_data_dir=args.user_data_dir,
            headless=args.headless,
            slow_mo_ms=args.slow_mo_ms,
            timeout_ms=args.timeout_ms,
        )
    )

    metadata: dict[str, Any] = {}
    error_message: str | None = None
    failed_step: str | None = None
    success = False
    try:
        result = await tools.manual_run(
            "zhihu/full_benchmark",
            args={
                "title": args.title,
                "body": load_body_from_args(args),
                "comment_text": args.comment_text,
                "target_url": args.target_url or "",
                "skip_publish": args.skip_publish,
                "explicit_publish": args.explicit_publish,
                "confirm_comment": args.confirm_comment,
                "confirm_social": args.confirm_social,
            },
            dry_run=args.dry_run,
        )
        metadata["mcp_tool_result"] = result
        success = bool(result.get("success"))
        failed_steps = [
            step.get("step_name") or step.get("tool_name")
            for step in result.get("steps", [])
            if isinstance(step, dict) and step.get("success") is False
        ]
        failed_step = failed_steps[0] if failed_steps else None
    except Exception as exc:
        error_message = str(exc)
        logger.exception("Zhihu MCP tool workflow failed")
    finally:
        await tools.close()
        evaluator.finish_run(
            record,
            success=success,
            token_usage=0,
            error_message=error_message,
            metadata=metadata,
        )
        if experiment_record is not None:
            experiment_logger.finish_run(
                experiment_record,
                success=success,
                token_usage=0,
                failed_step=failed_step,
                error_message=error_message,
                metadata=metadata,
            )

    logger.info("MCP tool workflow success=%s error=%s", success, error_message)
    return 0 if success else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Zhihu benchmark via manual_run MCP-style tools.")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    parser.add_argument("--slow-mo-ms", type=int, default=50)
    parser.add_argument("--title", default=DEFAULT_ARTICLE_TITLE)
    parser.add_argument("--body", default=DEFAULT_ARTICLE_BODY)
    parser.add_argument("--body-file")
    parser.add_argument("--comment-text", default=DEFAULT_COMMENT_TEXT)
    parser.add_argument("--target-url")
    parser.add_argument("--skip-publish", action="store_true")
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--explicit-publish", action="store_true")
    parser.add_argument("--confirm-comment", action="store_true")
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--experiment-run-id", type=int)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
