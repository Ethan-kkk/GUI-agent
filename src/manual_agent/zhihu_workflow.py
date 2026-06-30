from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from manual_agent.browser_tool import BrowserTool
from manual_agent.evaluator import StepLogger
from manual_agent.logger import setup_logger
from manual_agent.popup_handler import PopupHandler
from manual_agent.zhihu_writer import (
    DEFAULT_ARTICLE_BODY,
    DEFAULT_ARTICLE_TITLE,
    PUBLISH_BUTTON_SELECTORS,
    ZhihuArticleConfig,
    ZhihuArticleWriter,
)


DEFAULT_COMMENT_TEXT = "这是一条由操作手册增强型 GUI Agent 自动化流程生成的测试评论。"

PUBLISH_CONFIRM_SELECTORS = [
    'button:has-text("确认发布")',
    'button:has-text("确定发布")',
    'button:has-text("发布")',
    '[role="button"]:has-text("确认发布")',
    '[role="button"]:has-text("发布")',
]

SEARCH_RESULT_SELECTORS = [
    'a:has-text("{title}")',
    '[data-za-detail-view-path-module_name="SearchResult"] a:has-text("{title}")',
    '.SearchResult-Card a:has-text("{title}")',
    'xpath=//a[contains(normalize-space(.), {xpath_title})]',
]

COMMENT_ENTRY_SELECTORS = [
    'button:has-text("评论")',
    '[role="button"]:has-text("评论")',
    'text=添加评论',
    'text=写下你的评论',
]

COMMENT_EDITOR_SELECTORS = [
    '.Modal-content .public-DraftEditor-content[contenteditable="true"]',
    '.Modal-content [contenteditable="true"][role="textbox"]',
    '.Modal-content [contenteditable="true"]',
    '.Editable [contenteditable="true"]',
    'input[placeholder*="理性发言"]',
    'textarea[placeholder*="理性发言"]',
    'input[placeholder*="友善互动"]',
    'textarea[placeholder*="友善互动"]',
    '.Modal-content input[placeholder]',
    '.Modal-content textarea[placeholder]',
    'textarea[placeholder*="评论"]',
    'input[placeholder*="评论"]',
    '[contenteditable="true"][aria-label*="评论"]',
    '[contenteditable="true"][data-placeholder*="评论"]',
    '[contenteditable="true"]:near(:text("评论"))',
]

COMMENT_SUBMIT_SELECTORS = [
    '.Modal-content button:has-text("发布")',
    'button:has-text("发布评论")',
    'button:has-text("发表评论")',
    '[role="button"]:has-text("发布")',
    'button:has-text("评论")',
    '[role="button"]:has-text("发布评论")',
]

LIKE_BUTTON_SELECTORS = [
    'button[aria-label*="喜欢"]',
    'button:has-text("喜欢")',
    '[role="button"]:has-text("喜欢")',
    'button[aria-label*="点赞"]',
]

FAVORITE_BUTTON_SELECTORS = [
    'button[aria-label*="收藏"]',
    'button:has-text("收藏")',
    '[role="button"]:has-text("收藏")',
]

UPVOTE_BUTTON_SELECTORS = [
    'button[aria-label*="赞同"]',
    'button:has-text("赞同")',
    '[role="button"]:has-text("赞同")',
]


@dataclass
class ZhihuWorkflowConfig:
    title: str = DEFAULT_ARTICLE_TITLE
    body: str = DEFAULT_ARTICLE_BODY
    comment_text: str = DEFAULT_COMMENT_TEXT
    dry_run: bool = True
    explicit_publish: bool = False
    confirm_comment: bool = False
    confirm_social: bool = False
    target_title: str | None = None
    target_url: str | None = None
    skip_publish: bool = False
    image_insert_position: str = "after_body"
    timeout_ms: int = 60000
    draft_ready_wait_ms: int = 5000
    image_upload_wait_ms: int = 30000
    screenshot_dir: Path = Path("logs/screenshots")
    artifact_dir: Path = Path("logs/artifacts")
    step_log_path: Path = Path("logs/zhihu_workflow_steps.jsonl")
    wait_until: str = "domcontentloaded"


@dataclass
class ZhihuWorkflowResult:
    success: bool
    dry_run: bool
    article_title: str
    published: bool = False
    published_at: str | None = None
    current_url: str | None = None
    target_title: str | None = None
    target_url: str | None = None
    selectors_used: dict[str, str] = field(default_factory=dict)
    skipped_steps: list[str] = field(default_factory=list)
    failed_step: str | None = None
    error_message: str | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ZhihuWorkflow:
    """Reusable Zhihu full-chain workflow with explicit safety gates."""

    def __init__(
        self,
        browser: BrowserTool,
        config: ZhihuWorkflowConfig | None = None,
        step_logger: StepLogger | None = None,
    ) -> None:
        self.browser = browser
        self.config = config or ZhihuWorkflowConfig()
        self.step_logger = step_logger or StepLogger(self.config.step_log_path)
        self.logger = setup_logger(__name__)
        self.steps: list[dict[str, Any]] = []
        self.selectors_used: dict[str, str] = {}
        self.skipped_steps: list[str] = []
        self.popup_handler = PopupHandler(self.browser.page, timeout_ms=min(self.config.timeout_ms, 8000))

    async def run_full_chain(self) -> ZhihuWorkflowResult:
        published = False
        published_at: str | None = None
        target_title = self.config.target_title
        target_url = self.config.target_url
        failed_step: str | None = None
        error_message: str | None = None

        try:
            if self.config.skip_publish:
                await self._skip_step(
                    "publish_article",
                    "skip_publish=true; using target title/url for downstream steps.",
                )
            else:
                publish_result = await self.publish_article()
                published = bool(publish_result.get("published"))
                published_at = publish_result.get("published_at")
                current_url = publish_result.get("current_url")
                if published and not target_url:
                    target_url = current_url
                if published and not target_title:
                    target_title = self.config.title

            if not target_title and not target_url:
                await self._skip_step(
                    "search_article",
                    "No published article or target title/url in dry-run mode.",
                )
                await self._skip_step(
                    "open_article_from_search",
                    "No published article or target title/url in dry-run mode.",
                )
                await self._skip_step(
                    "comment_article",
                    "No article page target in dry-run mode.",
                )
                await self._skip_step("like_article", "No article page target in dry-run mode.")
                await self._skip_step("favorite_article", "No article page target in dry-run mode.")
                await self._skip_step("upvote_article", "No article page target in dry-run mode.")
            else:
                if target_url:
                    await self._run_step(
                        "open_target_article",
                        lambda: self._open_target_article(target_url),
                    )
                else:
                    await self.search_article(target_title or self.config.title)
                    await self.open_article_from_search(target_title or self.config.title)
                await self.comment_article(self.config.comment_text)
                await self.like_article()
                await self.favorite_article()
                await self.upvote_article()

            return ZhihuWorkflowResult(
                success=True,
                dry_run=self.config.dry_run,
                article_title=self.config.title,
                published=published,
                published_at=published_at,
                current_url=self._page().url,
                target_title=target_title,
                target_url=target_url,
                selectors_used=dict(self.selectors_used),
                skipped_steps=list(self.skipped_steps),
                steps=list(self.steps),
            )
        except Exception as exc:
            failed_step = self.steps[-1]["step_name"] if self.steps else None
            error_message = str(exc)
            return ZhihuWorkflowResult(
                success=False,
                dry_run=self.config.dry_run,
                article_title=self.config.title,
                published=published,
                published_at=published_at,
                current_url=self.browser.page.url if self.browser.page else None,
                target_title=target_title,
                target_url=target_url,
                selectors_used=dict(self.selectors_used),
                skipped_steps=list(self.skipped_steps),
                failed_step=failed_step,
                error_message=error_message,
                steps=list(self.steps),
            )

    async def publish_article(self) -> dict[str, Any]:
        return await self._run_step("publish_article", self._publish_article)

    async def search_article(self, title: str) -> dict[str, Any]:
        return await self._run_step("search_article", lambda: self._search_article(title))

    async def open_article_from_search(self, title: str) -> dict[str, Any]:
        return await self._run_step(
            "open_article_from_search",
            lambda: self._open_article_from_search(title),
        )

    async def comment_article(self, comment_text: str) -> dict[str, Any]:
        return await self._run_step(
            "comment_article",
            lambda: self._comment_article(comment_text),
        )

    async def like_article(self) -> dict[str, Any]:
        return await self._run_step(
            "like_article",
            lambda: self._social_action(
                action_name="like_article",
                selectors=LIKE_BUTTON_SELECTORS,
                selector_key="like_button",
                confirm=self.config.confirm_social,
            ),
        )

    async def favorite_article(self) -> dict[str, Any]:
        return await self._run_step(
            "favorite_article",
            lambda: self._social_action(
                action_name="favorite_article",
                selectors=FAVORITE_BUTTON_SELECTORS,
                selector_key="favorite_button",
                confirm=self.config.confirm_social,
            ),
        )

    async def upvote_article(self) -> dict[str, Any]:
        return await self._run_step(
            "upvote_article",
            lambda: self._social_action(
                action_name="upvote_article",
                selectors=UPVOTE_BUTTON_SELECTORS,
                selector_key="upvote_button",
                confirm=self.config.confirm_social,
            ),
        )

    async def _publish_article(self) -> dict[str, Any]:
        await self.browser.open_page(
            "https://zhuanlan.zhihu.com/write",
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        await self._page().wait_for_timeout(2000)
        await self._handle_popups("before_publish_article")

        writer_config = ZhihuArticleConfig(
            title=self.config.title,
            body=self.config.body,
            dry_run=self.config.dry_run or not self.config.explicit_publish,
            image_insert_position=self.config.image_insert_position,
            timeout_ms=self.config.timeout_ms,
            draft_ready_wait_ms=self.config.draft_ready_wait_ms,
            image_upload_wait_ms=self.config.image_upload_wait_ms,
            screenshot_dir=self.config.screenshot_dir,
            artifact_dir=self.config.artifact_dir,
            step_log_path=self.config.step_log_path,
        )
        writer = ZhihuArticleWriter(
            browser=self.browser,
            config=writer_config,
            step_logger=self.step_logger,
        )
        article_result = await writer.run()
        self.selectors_used.update(article_result.selectors_used)
        if not article_result.success:
            raise RuntimeError(article_result.error_message or "Zhihu article writer failed.")

        published = bool(article_result.published)
        published_at = None
        if published:
            confirm_result = await self._confirm_publish_if_needed()
            published = bool(confirm_result.get("published", published))
            published_at = self._now_local()

        return {
            "selector_used": article_result.selectors_used.get("publish_button"),
            "published": published,
            "published_at": published_at,
            "current_url": self._page().url,
            "article_result": article_result.to_dict(),
        }

    async def _confirm_publish_if_needed(self) -> dict[str, Any]:
        await self._page().wait_for_timeout(1500)
        await self._handle_popups("before_publish_confirm")
        selector, locator = await self._first_visible(PUBLISH_CONFIRM_SELECTORS, timeout_ms=2500)
        if selector and locator:
            self.selectors_used["publish_confirm"] = selector
            await locator.click(timeout=self._interaction_timeout_ms())
        await self._page().wait_for_timeout(5000)
        return {
            "selector_used": selector,
            "published": True,
            "current_url": self._page().url,
        }

    async def _search_article(self, title: str) -> dict[str, Any]:
        search_url = f"https://www.zhihu.com/search?type=content&q={quote(title)}"
        await self.browser.open_page(
            search_url,
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        await self._page().wait_for_timeout(3000)
        selector, _ = await self._first_visible(
            self._article_result_selectors(title),
            timeout_ms=2000,
        )
        if selector:
            self.selectors_used["search_result"] = selector
        return {
            "selector_used": selector,
            "search_url": search_url,
            "found_result": bool(selector),
        }

    async def _open_article_from_search(self, title: str) -> dict[str, Any]:
        selector, locator = await self._first_visible(
            self._article_result_selectors(title),
            timeout_ms=4000,
        )
        if not selector or not locator:
            raise RuntimeError(f"Could not find article in Zhihu search results: {title}")
        pages_before = set(self.browser.context.pages)
        await locator.click(timeout=self._interaction_timeout_ms())
        await self._page().wait_for_timeout(3000)
        new_pages = [page for page in self.browser.context.pages if page not in pages_before]
        if new_pages:
            self.browser.page = new_pages[-1]
        self.selectors_used["article_search_result"] = selector
        return {
            "selector_used": selector,
            "current_url": self._page().url,
        }

    async def _open_target_article(self, target_url: str) -> dict[str, Any]:
        opened_url = await self.browser.open_page(
            target_url,
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        return {
            "selector_used": None,
            "target_url": target_url,
            "current_url": opened_url,
        }

    async def _comment_article(self, comment_text: str) -> dict[str, Any]:
        page = self._page()
        await self._handle_popups("before_comment_article")
        selector, locator = await self._first_visible(COMMENT_EDITOR_SELECTORS, timeout_ms=2000)
        if not locator:
            entry_selector, entry = await self._first_visible(COMMENT_ENTRY_SELECTORS, timeout_ms=2000)
            if entry:
                await entry.click(timeout=self._interaction_timeout_ms())
                await page.wait_for_timeout(1000)
                self.selectors_used["comment_entry"] = entry_selector or ""
            selector, locator = await self._first_visible(COMMENT_EDITOR_SELECTORS, timeout_ms=3000)
        if not selector or not locator:
            raise RuntimeError("Could not locate Zhihu comment editor.")
        self.selectors_used["comment_editor"] = selector

        if self.config.dry_run or not self.config.confirm_comment:
            submit_selector, _ = await self._first_visible(COMMENT_SUBMIT_SELECTORS, timeout_ms=2000)
            close_selector = await self._close_visible_modal()
            return {
                "selector_used": selector,
                "submit_selector": submit_selector,
                "close_selector": close_selector,
                "submitted": False,
                "dry_run": self.config.dry_run,
            }

        await self._set_text(locator, comment_text)
        submit_selector, submit_locator = await self._first_visible(COMMENT_SUBMIT_SELECTORS, timeout_ms=2000)
        if not submit_selector or not submit_locator:
            raise RuntimeError("Could not locate Zhihu comment submit button.")
        self.selectors_used["comment_submit"] = submit_selector
        await submit_locator.click(timeout=self._interaction_timeout_ms())
        await page.wait_for_timeout(1500)
        return {
            "selector_used": selector,
            "submit_selector": submit_selector,
            "submitted": True,
        }

    async def _close_visible_modal(self) -> str | None:
        for selector in (
            ".Modal-closeButton",
            ".Modal-closeButton button",
            'button[aria-label*="关闭"]',
            '[aria-label*="关闭"]',
            'button[title*="关闭"]',
            '[title*="关闭"]',
        ):
            locator = self._page().locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
                await locator.click(timeout=self._interaction_timeout_ms())
                await self._page().wait_for_timeout(500)
                return selector
            except Exception:
                continue
        return None

    async def _social_action(
        self,
        action_name: str,
        selectors: list[str],
        selector_key: str,
        confirm: bool,
    ) -> dict[str, Any]:
        selector, locator = await self._first_visible(selectors, timeout_ms=2500)
        if not selector or not locator:
            raise RuntimeError(f"Could not locate Zhihu social action button: {action_name}")
        self.selectors_used[selector_key] = selector
        clicked = False
        enabled = await locator.is_enabled(timeout=1000)
        if not enabled:
            return {
                "selector_used": selector,
                "clicked": False,
                "enabled": False,
                "skipped": True,
                "skipped_reason": "button_disabled",
                "dry_run": self.config.dry_run,
                "confirm": confirm,
            }
        if not self.config.dry_run and confirm:
            await locator.click(timeout=self._interaction_timeout_ms())
            await self._page().wait_for_timeout(1000)
            clicked = True
        return {
            "selector_used": selector,
            "clicked": clicked,
            "enabled": enabled,
            "dry_run": self.config.dry_run,
            "confirm": confirm,
        }

    async def _run_step(
        self,
        step_name: str,
        operation: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        record = self.step_logger.start_step(step_name)
        self.logger.info("Zhihu workflow step started: %s", step_name)
        popup_actions_before = await self._handle_popups(f"before:{step_name}")
        try:
            result = await operation()
            popup_actions_after = await self._handle_popups(f"after:{step_name}")
            popup_actions = popup_actions_before + result.get("popup_actions", []) + popup_actions_after
            if popup_actions:
                result["popup_actions"] = popup_actions
            selector_used = result.get("selector_used")
            self.step_logger.finish_step(
                record,
                success=True,
                selector_used=selector_used,
                metadata={key: value for key, value in result.items() if key != "selector_used"},
            )
            step_result = {
                "step_name": step_name,
                "success": True,
                "selector_used": selector_used,
                **result,
            }
            self.steps.append(step_result)
            self.logger.info("Zhihu workflow step succeeded: %s selector=%s", step_name, selector_used)
            return result
        except Exception as exc:
            screenshot_path = await self._capture_failure_screenshot(step_name)
            self.step_logger.finish_step(
                record,
                success=False,
                error_message=str(exc),
                metadata={"screenshot_path": str(screenshot_path) if screenshot_path else None},
            )
            self.steps.append(
                {
                    "step_name": step_name,
                    "success": False,
                    "error_message": str(exc),
                    "screenshot_path": str(screenshot_path) if screenshot_path else None,
                }
            )
            self.logger.exception("Zhihu workflow step failed: %s", step_name)
            raise

    async def _skip_step(self, step_name: str, reason: str) -> None:
        record = self.step_logger.start_step(step_name)
        self.step_logger.finish_step(record, success=True, metadata={"status": "skipped", "reason": reason})
        self.skipped_steps.append(step_name)
        self.steps.append(
            {
                "step_name": step_name,
                "success": True,
                "skipped": True,
                "reason": reason,
            }
        )

    async def _first_visible(
        self,
        selectors: list[str],
        timeout_ms: int = 2000,
    ) -> tuple[str | None, Any | None]:
        page = self._page()
        for selector in selectors:
            formatted_selector = self._format_selector(selector, self.config.title)
            locator = page.locator(formatted_selector).first
            try:
                await locator.wait_for(state="visible", timeout=timeout_ms)
                return formatted_selector, locator
            except Exception:
                continue
        return None, None

    async def _set_text(self, locator: Any, text: str) -> None:
        try:
            await locator.fill(text, timeout=self.config.timeout_ms)
            return
        except Exception:
            await locator.click(timeout=self.config.timeout_ms)
            await self._page().keyboard.press("Control+A")
            await self._page().keyboard.press("Backspace")
            await self._page().keyboard.insert_text(text)

    async def _handle_popups(self, phase: str) -> list[dict[str, Any]]:
        if not self.browser.page:
            return []
        if self.popup_handler.page is not self.browser.page:
            self.popup_handler = PopupHandler(
                self.browser.page,
                timeout_ms=min(self.config.timeout_ms, 8000),
            )
        return await self.popup_handler.handle_known_popups(phase=phase)

    async def _capture_failure_screenshot(self, step_name: str) -> Path | None:
        try:
            self.config.screenshot_dir.mkdir(parents=True, exist_ok=True)
            path = self.config.screenshot_dir / f"{self._slugify(step_name)}_{self._timestamp_slug()}.png"
            return await self.browser.screenshot(path)
        except Exception:
            return None

    def _page(self) -> Any:
        if not self.browser.page:
            raise RuntimeError("Browser page is not available.")
        return self.browser.page

    def _interaction_timeout_ms(self) -> int:
        return min(self.config.timeout_ms, 5000)

    def _article_result_selectors(self, title: str) -> list[str]:
        return [self._format_selector(selector, title) for selector in SEARCH_RESULT_SELECTORS]

    @staticmethod
    def _format_selector(selector: str, title: str) -> str:
        return selector.format(
            title=title.replace('"', '\\"'),
            xpath_title=ZhihuWorkflow._xpath_literal(title),
        )

    @staticmethod
    def _xpath_literal(value: str) -> str:
        if '"' not in value:
            return f'"{value}"'
        if "'" not in value:
            return f"'{value}'"
        parts = value.split('"')
        return "concat(" + ', \'"\', '.join(f'"{part}"' for part in parts) + ")"

    @staticmethod
    def _slugify(value: str) -> str:
        import re

        slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", value).strip("_").lower()
        return slug[:48] or "zhihu_workflow"

    @staticmethod
    def _timestamp_slug() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    @staticmethod
    def _now_local() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")


async def run_zhihu_workflow(
    browser: BrowserTool,
    config: ZhihuWorkflowConfig,
    step_logger: StepLogger | None = None,
) -> ZhihuWorkflowResult:
    workflow = ZhihuWorkflow(browser=browser, config=config, step_logger=step_logger)
    return await workflow.run_full_chain()
