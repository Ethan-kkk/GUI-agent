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

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.evaluator import Evaluator, StepLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_manager import ManualManager
from manual_agent.zhihu_writer import (
    DEFAULT_ARTICLE_BODY,
    DEFAULT_ARTICLE_TITLE,
    ZhihuArticleConfig,
    ZhihuArticleResult,
    ZhihuArticleWriter,
    build_zhihu_article_manual_flow,
)

try:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
except ImportError:
    PlaywrightTimeoutError = TimeoutError


async def element_visible(page: Any, selector: str, timeout_ms: int = 1000) -> bool:
    try:
        await page.locator(selector).first.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


async def open_write_page(browser: BrowserTool, args: argparse.Namespace, logger: Any) -> dict[str, Any]:
    navigation: dict[str, Any] = {"target_url": "https://zhuanlan.zhihu.com/write"}
    try:
        opened_url = await browser.open_page(
            navigation["target_url"],
            wait_until=args.wait_until,
            timeout_ms=args.timeout_ms,
        )
        navigation["success"] = True
        navigation["url"] = opened_url
    except PlaywrightTimeoutError as exc:
        navigation["success"] = False
        navigation["error"] = str(exc)
        navigation["url"] = browser.page.url if browser.page else None
        logger.warning("Opening Zhihu write page timed out; continuing with current page inspection.")

    await browser.page.wait_for_timeout(3000)

    login_required = (
        "signin" in browser.page.url
        or await element_visible(browser.page, 'button:has-text("登录")')
        or await element_visible(browser.page, 'text=登录')
    )
    navigation["login_required"] = login_required
    if login_required and args.login_wait_seconds > 0:
        logger.info("Login is required. Waiting %s seconds for manual login.", args.login_wait_seconds)
        await browser.page.wait_for_timeout(args.login_wait_seconds * 1000)
        try:
            navigation["url_after_login_wait"] = await browser.open_page(
                navigation["target_url"],
                wait_until=args.wait_until,
                timeout_ms=args.timeout_ms,
            )
        except PlaywrightTimeoutError as exc:
            navigation["post_login_error"] = str(exc)
            navigation["url_after_login_wait"] = browser.page.url

    return navigation


def load_body_from_args(args: argparse.Namespace) -> str:
    if args.body_file:
        return Path(args.body_file).read_text(encoding="utf-8")
    return args.body


def update_zhihu_manual(result: ZhihuArticleResult) -> Path:
    manager = ManualManager(PROJECT_ROOT / "manuals")
    manual = manager.read_manual("zhihu")
    current_article_mvp = manual.get("article_mvp", {})
    article_mvp = {
        **current_article_mvp,
        **build_zhihu_article_manual_flow(result),
    }
    article_mvp["description"] = current_article_mvp.get(
        "description",
        "知乎发文 MVP。默认 dry_run=true，只填充标题、正文、配图并检测发布按钮，不实际发布。",
    )
    article_mvp["default_title"] = current_article_mvp.get(
        "default_title",
        DEFAULT_ARTICLE_TITLE,
    )
    article_mvp["image_insert_position_default"] = current_article_mvp.get(
        "image_insert_position_default",
        "after_body",
    )
    article_mvp["image_insert_position_options"] = [
        "after_body",
        "before_body",
        "current_cursor",
    ]
    article_mvp["selector_candidates"] = {
        "editor_hint": [
            'textarea[placeholder*="标题"]',
            'input[placeholder*="标题"]',
            'button:has-text("发布")',
        ],
        "title": [
            'textarea[placeholder*="标题"]',
            'textarea[placeholder*="请输入标题"]',
            'input[placeholder*="标题"]',
            "textarea",
        ],
        "body": [
            '.DraftEditor-editorContainer [contenteditable="true"]',
            '.public-DraftEditor-content[contenteditable="true"]',
            '[contenteditable="true"]:not([data-placeholder*="标题"])',
        ],
        "image_upload": [
            'button[aria-label*="图片"]',
            'button[title*="图片"]',
            'text=图片',
            "paste_event",
            'input[type="file"][accept*="image"]',
            'input[type="file"]',
        ],
        "publish_button": [
            'button:has-text("发布")',
            '[role="button"]:has-text("发布")',
        ],
    }
    article_mvp["upload_verification"] = {
        "wait_ms_default": 30000,
        "failure_texts": ["上传失败", "图片上传失败", "上传出错", "网络错误", "重试"],
    }
    manual["article_mvp"] = article_mvp
    return manager.write_manual(PROJECT_ROOT / "manuals" / "zhihu.yaml", manual)


async def wait_for_enter(message: str) -> None:
    await asyncio.to_thread(input, message)


async def run(args: argparse.Namespace) -> int:
    logger = setup_logger("zhihu_publish_mvp")
    evaluator = Evaluator(PROJECT_ROOT / "logs" / "evaluator_runs.jsonl")
    record = evaluator.start_run(
        "zhihu_publish_mvp",
        metadata={
            "dry_run": args.dry_run,
            "explicit_publish": args.explicit_publish,
            "user_data_dir": str(args.user_data_dir),
            "headless": args.headless,
        },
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
    success = False
    try:
        await browser.start()
        navigation = await open_write_page(browser, args, logger)
        metadata["navigation"] = navigation

        config = ZhihuArticleConfig(
            title=args.title,
            body=load_body_from_args(args),
            dry_run=args.dry_run or not args.explicit_publish,
            image_insert_position=args.image_insert_position,
            timeout_ms=args.timeout_ms,
            draft_ready_wait_ms=args.draft_ready_wait_ms,
            image_upload_wait_ms=args.image_upload_wait_ms,
            screenshot_dir=PROJECT_ROOT / "logs" / "screenshots",
            artifact_dir=PROJECT_ROOT / "logs" / "artifacts",
            step_log_path=PROJECT_ROOT / "logs" / "zhihu_article_steps.jsonl",
        )
        writer = ZhihuArticleWriter(
            browser=browser,
            config=config,
            step_logger=StepLogger(config.step_log_path),
        )
        result = await writer.run()
        metadata["article_result"] = result.to_dict()
        success = result.success
        error_message = result.error_message

        if result.success and args.update_manual:
            manual_path = update_zhihu_manual(result)
            metadata["manual_updated"] = str(manual_path)
            logger.info("Updated Zhihu manual with successful article MVP selectors: %s", manual_path)
    except Exception as exc:
        error_message = str(exc)
        logger.exception("Zhihu publish MVP failed")
    finally:
        if args.pause_on_success and success and browser.page:
            logger.info("Publish MVP succeeded. Browser is paused for inspection.")
            await wait_for_enter("发文 MVP 已成功，浏览器会停留在当前页面。检查完后按 Enter 关闭浏览器...")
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

    logger.info("Zhihu publish MVP success=%s error=%s", success, error_message)
    return 0 if success else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Zhihu article publishing MVP.")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    parser.add_argument("--slow-mo-ms", type=int, default=50)
    parser.add_argument(
        "--wait-until",
        choices=["commit", "domcontentloaded", "load", "networkidle"],
        default="domcontentloaded",
    )
    parser.add_argument("--login-wait-seconds", type=int, default=120)
    parser.add_argument("--title", default=DEFAULT_ARTICLE_TITLE)
    parser.add_argument("--body", default=DEFAULT_ARTICLE_BODY)
    parser.add_argument("--body-file")
    parser.add_argument(
        "--image-insert-position",
        choices=["after_body", "before_body", "current_cursor"],
        default="after_body",
        help="Where to place the cursor before inserting the generated image.",
    )
    parser.add_argument(
        "--draft-ready-wait-ms",
        type=int,
        default=5000,
        help="Extra wait after the editor appears so Zhihu draft loading can settle.",
    )
    parser.add_argument(
        "--image-upload-wait-ms",
        type=int,
        default=30000,
        help="How long to wait for Zhihu to confirm image insertion/upload.",
    )
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument(
        "--explicit-publish",
        action="store_true",
        help="Required together with --no-dry-run before the script can click the real publish button.",
    )
    parser.add_argument("--update-manual", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument(
        "--pause-on-success",
        action="store_true",
        help="After a successful dry-run/publish run, keep the browser open until Enter is pressed.",
    )
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--keep-open-seconds", type=int, default=60)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
