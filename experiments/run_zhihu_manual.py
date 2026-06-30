from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.evaluator import Evaluator, ExperimentLogger, StepLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_executor import ManualExecutionConfig, ManualExecutor
from manual_agent.manual_manager import ManualManager
from manual_agent.zhihu_workflow import DEFAULT_COMMENT_TEXT
from manual_agent.zhihu_writer import DEFAULT_ARTICLE_BODY, DEFAULT_ARTICLE_TITLE


def load_body_from_args(args: argparse.Namespace) -> str:
    if args.body_file:
        return Path(args.body_file).read_text(encoding="utf-8")
    return args.body


async def run(args: argparse.Namespace) -> int:
    logger = setup_logger("zhihu_manual")
    evaluator = Evaluator(PROJECT_ROOT / "logs" / "evaluator_runs.jsonl")
    experiment_logger = ExperimentLogger(PROJECT_ROOT / "logs" / "experiment_results.jsonl")
    record = evaluator.start_run(
        "zhihu_manual",
        metadata={
            "manual": args.manual,
            "section": args.section,
            "dry_run": args.dry_run,
            "user_data_dir": str(args.user_data_dir),
            "headless": args.headless,
        },
    )
    experiment_record = None
    if args.experiment_run_id is not None:
        experiment_record = experiment_logger.start_run(
            mode="manual",
            run_id=args.experiment_run_id,
            task_name="zhihu_full_chain",
            metadata={"manual": args.manual, "section": args.section, "dry_run": args.dry_run},
        )

    browser = BrowserTool(
        BrowserToolConfig(
            headless=args.headless,
            user_data_dir=args.user_data_dir,
            slow_mo_ms=args.slow_mo_ms,
            default_timeout_ms=args.timeout_ms,
        )
    )

    metadata: dict[str, object] = {}
    error_message: str | None = None
    failed_step: str | None = None
    success = False
    try:
        await browser.start()
        config = ManualExecutionConfig(
            manual_name=args.manual,
            section_name=args.section,
            title=args.title,
            body=load_body_from_args(args),
            comment_text=args.comment_text,
            dry_run=args.dry_run,
            explicit_publish=args.explicit_publish,
            confirm_comment=args.confirm_comment,
            confirm_social=args.confirm_social,
            target_title=args.target_title,
            target_url=args.target_url,
            skip_publish=args.skip_publish,
            timeout_ms=args.timeout_ms,
            wait_until=args.wait_until,
            screenshot_dir=PROJECT_ROOT / "logs" / "screenshots",
            artifact_dir=PROJECT_ROOT / "logs" / "artifacts",
            step_log_path=PROJECT_ROOT / "logs" / "zhihu_manual_steps.jsonl",
        )
        executor = ManualExecutor(
            browser=browser,
            manual_manager=ManualManager(PROJECT_ROOT / "manuals"),
            step_logger=StepLogger(config.step_log_path),
            config=config,
        )
        result = await executor.run_zhihu_full_chain()
        metadata["manual_result"] = result.to_dict()
        success = result.success
        failed_step = result.failed_step
        error_message = result.error_message
    except Exception as exc:
        error_message = str(exc)
        logger.exception("Zhihu manual workflow failed")
    finally:
        if args.keep_open and browser.page:
            logger.info("Keeping browser open for %s seconds.", args.keep_open_seconds)
            await browser.page.wait_for_timeout(args.keep_open_seconds * 1000)
        await browser.close()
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

    logger.info("Manual workflow success=%s error=%s", success, error_message)
    return 0 if success else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Zhihu workflow in manual mode.")
    parser.add_argument("--manual", default="zhihu")
    parser.add_argument("--section", default="full_chain")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    parser.add_argument("--slow-mo-ms", type=int, default=50)
    parser.add_argument(
        "--wait-until",
        choices=["commit", "domcontentloaded", "load", "networkidle"],
        default="domcontentloaded",
    )
    parser.add_argument("--title", default=DEFAULT_ARTICLE_TITLE)
    parser.add_argument("--body", default=DEFAULT_ARTICLE_BODY)
    parser.add_argument("--body-file")
    parser.add_argument("--comment-text", default=DEFAULT_COMMENT_TEXT)
    parser.add_argument("--target-title")
    parser.add_argument("--target-url")
    parser.add_argument(
        "--skip-publish",
        action="store_true",
        help="Skip article creation and start downstream checks from --target-title/--target-url.",
    )
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--explicit-publish", action="store_true")
    parser.add_argument("--confirm-comment", action="store_true")
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--experiment-run-id", type=int)
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--keep-open-seconds", type=int, default=60)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
