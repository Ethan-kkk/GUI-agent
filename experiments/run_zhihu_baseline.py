from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.evaluator import Evaluator, ExperimentLogger, StepLogger
from manual_agent.logger import setup_logger
from manual_agent.zhihu_workflow import (
    DEFAULT_COMMENT_TEXT,
    ZhihuWorkflow,
    ZhihuWorkflowConfig,
)
from manual_agent.zhihu_writer import DEFAULT_ARTICLE_BODY, DEFAULT_ARTICLE_TITLE

try:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
except ImportError:
    PlaywrightTimeoutError = TimeoutError


LOGIN_SELECTORS = [
    'button:has-text("登录")',
    'text=登录',
    'text=注册',
    'input[placeholder*="手机号"]',
    'input[placeholder*="邮箱"]',
    'input[name="username"]',
]

WRITE_ENTRY_SELECTORS = [
    'a:has-text("写文章")',
    'button:has-text("写文章")',
    'text=写文章',
    'a[href*="write"]',
    'a[href*="creator"]',
    'text=创作中心',
]

WRITE_PAGE_HINT_SELECTORS = [
    'input[placeholder*="标题"]',
    'textarea[placeholder*="标题"]',
    'textarea[placeholder*="请输入"]',
    '[contenteditable="true"]',
    'text=发布',
    'text=请输入标题',
]


async def first_visible(page: Any, selectors: list[str], timeout_ms: int = 1200) -> str | None:
    for selector in selectors:
        try:
            await page.locator(selector).first.wait_for(state="visible", timeout=timeout_ms)
            return selector
        except Exception:
            continue
    return None


async def detect_zhihu_state(browser: BrowserTool) -> dict[str, Any]:
    page = browser.page
    await page.wait_for_timeout(2500)

    write_selector = await first_visible(page, WRITE_ENTRY_SELECTORS, timeout_ms=1500)
    login_selector = await first_visible(page, LOGIN_SELECTORS, timeout_ms=1000)
    if write_selector:
        state = "logged_in"
    elif login_selector:
        state = "login_required"
    else:
        state = "unknown"

    return {
        "state": state,
        "login_selector": login_selector,
        "write_selector": write_selector,
        "url": page.url,
    }


def is_write_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.netloc.endswith("zhihu.com") and parsed.path.rstrip("/") == "/write"


async def detect_write_page(page: Any) -> dict[str, Any]:
    hint_selector = await first_visible(page, WRITE_PAGE_HINT_SELECTORS, timeout_ms=1500)
    reached = bool(hint_selector or is_write_url(page.url))
    return {
        "reached_write_page": reached,
        "hint_selector": hint_selector,
        "url": page.url,
    }


async def open_page_resilient(
    browser: BrowserTool,
    url: str,
    args: argparse.Namespace,
    logger: Any,
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    total_attempts = max(args.goto_retries, 0) + 1

    for attempt in range(1, total_attempts + 1):
        try:
            opened_url = await browser.open_page(
                url,
                wait_until=args.wait_until,
                timeout_ms=args.timeout_ms,
            )
            attempts.append({"attempt": attempt, "success": True, "url": opened_url})
            return {"success": True, "url": opened_url, "attempts": attempts}
        except PlaywrightTimeoutError as exc:
            current_url = browser.page.url if browser.page else None
            attempts.append(
                {
                    "attempt": attempt,
                    "success": False,
                    "error": str(exc),
                    "current_url": current_url,
                }
            )
            logger.warning(
                "Navigation timeout on attempt %s/%s for %s. Current page url: %s",
                attempt,
                total_attempts,
                url,
                current_url,
            )
            if attempt < total_attempts:
                await browser.page.wait_for_timeout(args.retry_delay_seconds * 1000)

    if args.strict_navigation:
        raise TimeoutError(f"Failed to open {url} after {total_attempts} attempt(s).")

    logger.warning(
        "Continuing after navigation timeout so the baseline can inspect the current page state."
    )
    return {
        "success": False,
        "url": browser.page.url if browser.page else None,
        "attempts": attempts,
    }


async def try_enter_write_page(
    browser: BrowserTool,
    write_selector: str | None,
    args: argparse.Namespace,
    logger: Any,
) -> dict[str, Any]:
    page = browser.page
    used_selector = None
    click_error = None
    opened_new_page = False
    navigation_error = None
    fallback_navigation = None
    if write_selector:
        try:
            pages_before = set(browser.context.pages)
            await page.locator(write_selector).first.click(timeout=5000)
            used_selector = write_selector
            await page.wait_for_timeout(3000)
            new_pages = [candidate for candidate in browser.context.pages if candidate not in pages_before]
            if new_pages:
                browser.page = new_pages[-1]
                page = browser.page
                opened_new_page = True
        except Exception as exc:
            click_error = str(exc)
            used_selector = None

    write_state = await detect_write_page(page)

    if not write_state["reached_write_page"]:
        fallback_navigation = await open_page_resilient(
            browser,
            "https://zhuanlan.zhihu.com/write",
            args,
            logger,
        )
        page = browser.page
        if not fallback_navigation["success"]:
            navigation_error = fallback_navigation

    if args.wait_until != "commit":
        try:
            await page.wait_for_load_state(args.wait_until, timeout=args.timeout_ms)
        except PlaywrightTimeoutError:
            navigation_error = navigation_error or f"Timed out waiting for {args.wait_until}."
    await page.wait_for_timeout(3000)
    write_state = await detect_write_page(page)
    return {
        "reached_write_page": write_state["reached_write_page"],
        "used_selector": used_selector,
        "click_error": click_error,
        "opened_new_page": opened_new_page,
        "fallback_navigation": fallback_navigation,
        "hint_selector": write_state["hint_selector"],
        "navigation_error": navigation_error,
        "url": write_state["url"],
    }


def load_body_from_args(args: argparse.Namespace) -> str:
    if args.body_file:
        return Path(args.body_file).read_text(encoding="utf-8")
    return args.body


async def run(args: argparse.Namespace) -> int:
    logger = setup_logger("zhihu_baseline")
    evaluator = Evaluator(PROJECT_ROOT / "logs" / "evaluator_runs.jsonl")
    experiment_logger = ExperimentLogger(PROJECT_ROOT / "logs" / "experiment_results.jsonl")
    record = evaluator.start_run(
        "zhihu_baseline",
        metadata={
            "user_data_dir": str(args.user_data_dir),
            "headless": args.headless,
            "workflow": args.workflow,
        },
    )
    experiment_record = None
    if args.experiment_run_id is not None:
        experiment_record = experiment_logger.start_run(
            mode="baseline",
            run_id=args.experiment_run_id,
            task_name=f"zhihu_{args.workflow}",
            metadata={"workflow": args.workflow, "dry_run": args.dry_run},
        )

    browser = BrowserTool(
        BrowserToolConfig(
            headless=args.headless,
            user_data_dir=args.user_data_dir,
            slow_mo_ms=args.slow_mo_ms,
            default_timeout_ms=args.timeout_ms,
        )
    )

    metadata: dict[str, Any] = {}
    error_message: str | None = None
    failed_step: str | None = None
    success = False
    try:
        await browser.start()
        if args.workflow in {"publish_mvp", "full_chain"}:
            workflow_config = ZhihuWorkflowConfig(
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
                image_insert_position=args.image_insert_position,
                timeout_ms=args.timeout_ms,
                draft_ready_wait_ms=args.draft_ready_wait_ms,
                image_upload_wait_ms=args.image_upload_wait_ms,
                screenshot_dir=PROJECT_ROOT / "logs" / "screenshots",
                artifact_dir=PROJECT_ROOT / "logs" / "artifacts",
                step_log_path=PROJECT_ROOT / "logs" / "zhihu_baseline_steps.jsonl",
                wait_until=args.wait_until,
            )
            workflow = ZhihuWorkflow(
                browser=browser,
                config=workflow_config,
                step_logger=StepLogger(workflow_config.step_log_path),
            )
            if args.workflow == "publish_mvp":
                publish_result = await workflow.publish_article()
                metadata["workflow_result"] = {
                    "success": True,
                    "dry_run": args.dry_run,
                    "steps": workflow.steps,
                    "selectors_used": workflow.selectors_used,
                    "publish_result": publish_result,
                    "skipped_steps": workflow.skipped_steps,
                }
                success = True
            else:
                workflow_result = await workflow.run_full_chain()
                metadata["workflow_result"] = workflow_result.to_dict()
                success = workflow_result.success
                failed_step = workflow_result.failed_step
                error_message = workflow_result.error_message
        else:
            home_navigation = await open_page_resilient(
                browser,
                "https://www.zhihu.com/",
                args,
                logger,
            )
            metadata["home_navigation"] = home_navigation
            state = await detect_zhihu_state(browser)
            metadata["initial_state"] = state
            logger.info("Zhihu state: %s", state)

            if state["state"] == "login_required" and args.login_wait_seconds > 0:
                logger.info(
                    "Login is required. Waiting %s seconds for manual login in the browser window.",
                    args.login_wait_seconds,
                )
                await browser.page.wait_for_timeout(args.login_wait_seconds * 1000)
                state = await detect_zhihu_state(browser)
                metadata["state_after_login_wait"] = state
                logger.info("Zhihu state after wait: %s", state)

            if state["state"] == "logged_in":
                write_result = await try_enter_write_page(
                    browser,
                    state.get("write_selector"),
                    args,
                    logger,
                )
                metadata["write_result"] = write_result
                success = write_result["reached_write_page"]
                if not success:
                    failed_step = "open_write_page"
                    error_message = "Logged in, but failed to detect the write article page."
            else:
                failed_step = "detect_login_state"
                error_message = "Zhihu login required or login state could not be detected."
    except Exception as exc:
        error_message = str(exc)
        logger.exception("Zhihu baseline failed")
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

    logger.info("Baseline success=%s error=%s", success, error_message)
    return 0 if success else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Zhihu phase-1 Playwright baseline.")
    parser.add_argument(
        "--workflow",
        choices=["open_write", "publish_mvp", "full_chain"],
        default="open_write",
        help="Baseline workflow to run. open_write preserves the phase-1 behavior.",
    )
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true", help="Run Chromium in headless mode.")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    parser.add_argument("--slow-mo-ms", type=int, default=50)
    parser.add_argument("--goto-retries", type=int, default=1)
    parser.add_argument("--retry-delay-seconds", type=int, default=3)
    parser.add_argument(
        "--wait-until",
        choices=["commit", "domcontentloaded", "load", "networkidle"],
        default="domcontentloaded",
    )
    parser.add_argument(
        "--strict-navigation",
        action="store_true",
        help="Fail after the last navigation timeout instead of inspecting the current page.",
    )
    parser.add_argument(
        "--login-wait-seconds",
        type=int,
        default=30,
        help="When login is required, keep the browser open for manual login before re-checking.",
    )
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--keep-open-seconds", type=int, default=60)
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
    parser.add_argument(
        "--image-insert-position",
        choices=["after_body", "before_body", "current_cursor"],
        default="after_body",
    )
    parser.add_argument("--draft-ready-wait-ms", type=int, default=5000)
    parser.add_argument("--image-upload-wait-ms", type=int, default=30000)
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--explicit-publish", action="store_true")
    parser.add_argument("--confirm-comment", action="store_true")
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--experiment-run-id", type=int)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
