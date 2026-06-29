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
from manual_agent.evaluator import Evaluator
from manual_agent.logger import setup_logger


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


async def try_enter_write_page(browser: BrowserTool, write_selector: str | None) -> dict[str, Any]:
    page = browser.page
    used_selector = None
    if write_selector:
        try:
            await page.locator(write_selector).first.click(timeout=5000)
            used_selector = write_selector
        except Exception:
            used_selector = None

    if not used_selector:
        await browser.open_page("https://zhuanlan.zhihu.com/write")

    await page.wait_for_load_state("domcontentloaded")
    await page.wait_for_timeout(3000)
    hint_selector = await first_visible(page, WRITE_PAGE_HINT_SELECTORS, timeout_ms=1500)
    reached = bool(hint_selector or "write" in page.url.lower())
    return {
        "reached_write_page": reached,
        "used_selector": used_selector,
        "hint_selector": hint_selector,
        "url": page.url,
    }


async def run(args: argparse.Namespace) -> int:
    logger = setup_logger("zhihu_baseline")
    evaluator = Evaluator(PROJECT_ROOT / "logs" / "evaluator_runs.jsonl")
    record = evaluator.start_run(
        "zhihu_baseline",
        metadata={"user_data_dir": str(args.user_data_dir), "headless": args.headless},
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
        await browser.open_page("https://www.zhihu.com/")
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
            write_result = await try_enter_write_page(browser, state.get("write_selector"))
            metadata["write_result"] = write_result
            success = write_result["reached_write_page"]
            if not success:
                error_message = "Logged in, but failed to detect the write article page."
        else:
            error_message = "Zhihu login required or login state could not be detected."
    except Exception as exc:
        error_message = str(exc)
        logger.exception("Zhihu baseline failed")
    finally:
        if args.keep_open:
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

    logger.info("Baseline success=%s error=%s", success, error_message)
    return 0 if success else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Zhihu phase-1 Playwright baseline.")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true", help="Run Chromium in headless mode.")
    parser.add_argument("--timeout-ms", type=int, default=15000)
    parser.add_argument("--slow-mo-ms", type=int, default=50)
    parser.add_argument(
        "--login-wait-seconds",
        type=int,
        default=30,
        help="When login is required, keep the browser open for manual login before re-checking.",
    )
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--keep-open-seconds", type=int, default=60)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))

