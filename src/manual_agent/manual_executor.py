from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from manual_agent.browser_tool import BrowserTool
from manual_agent.evaluator import StepLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_manager import ManualManager
from manual_agent.popup_handler import PopupHandler
from manual_agent.zhihu_writer import (
    DEFAULT_ARTICLE_BODY,
    DEFAULT_ARTICLE_TITLE,
    EDITOR_IMAGE_SELECTORS,
    ZhihuArticleConfig,
    ZhihuArticleWriter,
)
from manual_agent.zhihu_workflow import DEFAULT_COMMENT_TEXT


@dataclass
class ManualExecutionConfig:
    manual_name: str = "zhihu"
    section_name: str = "full_chain"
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
    timeout_ms: int = 60000
    wait_until: str = "domcontentloaded"
    screenshot_dir: Path = Path("logs/screenshots")
    artifact_dir: Path = Path("logs/artifacts")
    step_log_path: Path = Path("logs/zhihu_manual_steps.jsonl")


@dataclass
class ManualExecutionResult:
    success: bool
    task_name: str
    mode: str = "manual"
    dry_run: bool = True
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


class ManualExecutor:
    """Execute a manual-defined workflow without code-side selector exploration."""

    ARTICLE_TARGET_STEPS = {
        "search_article",
        "open_article_from_search",
        "comment_article",
        "like_article",
        "favorite_article",
        "upvote_article",
    }
    PUBLISH_STEPS = {
        "open_write_page",
        "detect_write_editor",
        "fill_title",
        "fill_body",
        "generate_cover_image",
        "insert_cover_image",
        "handle_publish_button",
    }

    def __init__(
        self,
        browser: BrowserTool,
        manual_manager: ManualManager | None = None,
        step_logger: StepLogger | None = None,
        config: ManualExecutionConfig | None = None,
    ) -> None:
        self.browser = browser
        self.config = config or ManualExecutionConfig()
        self.manual_manager = manual_manager or ManualManager()
        self.step_logger = step_logger or StepLogger(self.config.step_log_path)
        self.logger = setup_logger(__name__)
        self.manual = self.manual_manager.read_manual(self.config.manual_name)
        self.section = self.manual.get(self.config.section_name) or {}
        self.selectors = self.section.get("selectors") or {}
        self.steps: list[dict[str, Any]] = []
        self.selectors_used: dict[str, str] = {}
        self.skipped_steps: list[str] = []
        self.context: dict[str, Any] = {
            "title": self.config.title,
            "body": self.config.body,
            "comment_text": self.config.comment_text,
            "target_title": self.config.target_title,
            "target_url": self.config.target_url,
            "published": False,
        }
        self.popup_handler = PopupHandler(self.browser.page, timeout_ms=min(self.config.timeout_ms, 8000))

    async def run_zhihu_full_chain(self) -> ManualExecutionResult:
        task_name = self.section.get("task_name") or "zhihu_full_chain_manual"
        try:
            for index, step in enumerate(self.section.get("steps") or [], start=1):
                step_name = step.get("name") or f"step_{index}"
                if self._should_skip_publish_step(step_name):
                    await self._skip_step(
                        step_name,
                        "skip_publish=true; using target title/url for downstream steps.",
                    )
                    continue
                if self._should_skip_article_target_step(step_name):
                    await self._skip_step(
                        step_name,
                        "No published article or target title/url in dry-run mode.",
                    )
                    continue
                await self.execute_step(step)

            return ManualExecutionResult(
                success=True,
                task_name=task_name,
                dry_run=self.config.dry_run,
                published=bool(self.context.get("published")),
                published_at=self.context.get("published_at"),
                current_url=self.browser.page.url if self.browser.page else None,
                target_title=self.context.get("target_title"),
                target_url=self.context.get("target_url"),
                selectors_used=dict(self.selectors_used),
                skipped_steps=list(self.skipped_steps),
                steps=list(self.steps),
            )
        except Exception as exc:
            failed_step = self.steps[-1]["step_name"] if self.steps else None
            return ManualExecutionResult(
                success=False,
                task_name=task_name,
                dry_run=self.config.dry_run,
                published=bool(self.context.get("published")),
                published_at=self.context.get("published_at"),
                current_url=self.browser.page.url if self.browser.page else None,
                target_title=self.context.get("target_title"),
                target_url=self.context.get("target_url"),
                selectors_used=dict(self.selectors_used),
                skipped_steps=list(self.skipped_steps),
                failed_step=failed_step,
                error_message=str(exc),
                steps=list(self.steps),
            )

    async def execute_step(self, step: dict[str, Any]) -> dict[str, Any]:
        step_name = step.get("name") or "manual_step"
        action = step.get("action")
        if not action:
            raise ValueError(f"Manual step missing action: {step}")

        record = self.step_logger.start_step(step_name)
        self.logger.info("Manual step started: %s action=%s", step_name, action)
        await self._handle_popups(f"before:{step_name}")
        try:
            result = await self._dispatch_step(step)
            await self._handle_popups(f"after:{step_name}")
            selector_used = result.get("selector_used")
            self.step_logger.finish_step(
                record,
                success=True,
                selector_used=selector_used,
                metadata={key: value for key, value in result.items() if key != "selector_used"},
            )
            step_result = {
                "step_name": step_name,
                "action": action,
                "success": True,
                **result,
            }
            self.steps.append(step_result)
            self.logger.info("Manual step succeeded: %s selector=%s", step_name, selector_used)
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
                    "action": action,
                    "success": False,
                    "error_message": str(exc),
                    "screenshot_path": str(screenshot_path) if screenshot_path else None,
                }
            )
            self.logger.exception("Manual step failed: %s", step_name)
            raise

    async def _dispatch_step(self, step: dict[str, Any]) -> dict[str, Any]:
        action = step["action"]
        if action == "open_page":
            url = step.get("url") or step.get("params", {}).get("url")
            if not url:
                raise ValueError(f"open_page step missing url: {step}")
            opened_url = await self.browser.open_page(
                url,
                wait_until=self.config.wait_until,
                timeout_ms=self.config.timeout_ms,
            )
            return {"selector_used": None, "url": opened_url}
        if action == "wait_visible":
            selector, _ = await self._resolve_visible(step["selector_key"])
            return {"selector_used": selector}
        if action == "fill":
            selector, locator = await self._resolve_visible(step["selector_key"])
            value_key = step.get("value_key")
            text = self.context.get(value_key, step.get("text", ""))
            await self._set_text(locator, text)
            self.selectors_used[step["selector_key"]] = selector
            return {"selector_used": selector, "text_length": len(text)}
        if action == "press":
            key = step.get("key") or step.get("params", {}).get("key")
            if not key:
                raise ValueError(f"press step missing key: {step}")
            await self._page().keyboard.press(key)
            return {"selector_used": None, "key": key}
        if action == "click":
            selector, locator = await self._resolve_visible(step["selector_key"])
            await locator.click(timeout=self._interaction_timeout_ms())
            self.selectors_used[step["selector_key"]] = selector
            return {"selector_used": selector}
        if action == "generate_cover_image":
            return await self._generate_cover_image()
        if action == "upload_image":
            selector = await self._upload_image(step["selector_key"])
            return {"selector_used": selector, "image_path": str(self.context.get("image_path"))}
        if action == "publish_article":
            return await self._publish_article(step["selector_key"])
        if action == "search_article":
            return await self._search_article()
        if action == "open_search_result":
            return await self._open_article_from_search(step["selector_key"])
        if action == "comment_article":
            return await self._comment_article(step)
        if action == "detect_social_button":
            return await self._social_action(step)
        raise ValueError(f"Unsupported manual action: {action}")

    async def _generate_cover_image(self) -> dict[str, Any]:
        writer = ZhihuArticleWriter(
            browser=self.browser,
            config=ZhihuArticleConfig(
                title=self.config.title,
                body=self.config.body,
                dry_run=True,
                screenshot_dir=self.config.screenshot_dir,
                artifact_dir=self.config.artifact_dir,
                step_log_path=self.config.step_log_path,
            ),
            step_logger=self.step_logger,
        )
        result = await writer.generate_cover_image()
        self.context["image_path"] = result["image_path"]
        return result

    async def _upload_image(self, selector_key: str) -> str:
        image_path = self.context.get("image_path")
        if not image_path:
            raise RuntimeError("No generated image path available for upload_image.")

        before_count = await self._editor_image_count()
        for selector in self._selectors_for_key(selector_key):
            try:
                selector_used = await self._try_upload_with_selector(selector, Path(image_path))
                if selector_used:
                    await self._wait_for_image_count_increase(before_count)
                    self.selectors_used[selector_key] = selector_used
                    return selector_used
            except Exception:
                continue
        raise RuntimeError(f"All manual image upload selectors failed: {selector_key}")

    async def _try_upload_with_selector(self, selector: str, image_path: Path) -> str | None:
        page = self._page()
        if selector == "paste_event":
            return None
        if selector.startswith("button_then_input:"):
            button_selector, input_selector = selector.removeprefix("button_then_input:").split(" -> ", 1)
            await page.locator(self._format_selector(button_selector)).first.click(
                timeout=self._interaction_timeout_ms()
            )
            await page.locator(self._format_selector(input_selector)).first.set_input_files(
                str(image_path),
                timeout=self.config.timeout_ms,
            )
            return selector
        formatted = self._format_selector(selector)
        if 'input[type="file"' in formatted:
            await page.locator(formatted).first.set_input_files(str(image_path), timeout=self.config.timeout_ms)
            return selector
        try:
            async with page.expect_file_chooser(timeout=3000) as file_chooser_info:
                await page.locator(formatted).first.click(timeout=self._interaction_timeout_ms())
            file_chooser = await file_chooser_info.value
            await file_chooser.set_files(str(image_path))
            return selector
        except Exception:
            await page.locator(formatted).first.click(timeout=self._interaction_timeout_ms())
            input_selector = self._first_file_input_selector()
            if input_selector:
                await page.locator(input_selector).first.set_input_files(
                    str(image_path),
                    timeout=self.config.timeout_ms,
                )
                return f"button_then_input:{selector} -> {input_selector}"
        return None

    async def _publish_article(self, selector_key: str) -> dict[str, Any]:
        selector, locator = await self._resolve_visible(selector_key)
        self.selectors_used[selector_key] = selector
        if self.config.dry_run or not self.config.explicit_publish:
            return {
                "selector_used": selector,
                "published": False,
                "dry_run": self.config.dry_run,
            }
        await locator.click(timeout=self._interaction_timeout_ms())
        confirm_selector = await self._click_optional_selector("publish_confirm")
        await self._page().wait_for_timeout(5000)
        self.context["published"] = True
        self.context["published_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        self.context["target_title"] = self.config.title
        self.context["target_url"] = self._page().url
        return {
            "selector_used": selector,
            "confirm_selector": confirm_selector,
            "published": True,
            "published_at": self.context["published_at"],
            "current_url": self._page().url,
        }

    async def _search_article(self) -> dict[str, Any]:
        title = self.context.get("target_title") or self.config.target_title or self.config.title
        search_url = f"https://www.zhihu.com/search?type=content&q={quote(title)}"
        opened_url = await self.browser.open_page(
            search_url,
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        await self._page().wait_for_timeout(3000)
        result_selector = None
        try:
            result_selector, _ = await self._resolve_visible("search_result", title=title, timeout_ms=2500)
        except Exception:
            result_selector = None
        return {
            "selector_used": result_selector,
            "search_url": opened_url,
            "target_title": title,
            "found_result": bool(result_selector),
        }

    async def _open_article_from_search(self, selector_key: str) -> dict[str, Any]:
        target_url = self.context.get("target_url") or self.config.target_url
        if target_url:
            opened_url = await self.browser.open_page(
                target_url,
                wait_until=self.config.wait_until,
                timeout_ms=self.config.timeout_ms,
            )
            return {"selector_used": None, "current_url": opened_url}

        title = self.context.get("target_title") or self.config.target_title or self.config.title
        selector, locator = await self._resolve_visible(selector_key, title=title, timeout_ms=4000)
        pages_before = set(self.browser.context.pages)
        await locator.click(timeout=self._interaction_timeout_ms())
        await self._page().wait_for_timeout(3000)
        new_pages = [page for page in self.browser.context.pages if page not in pages_before]
        if new_pages:
            self.browser.page = new_pages[-1]
        self.selectors_used[selector_key] = selector
        self.context["target_url"] = self._page().url
        return {"selector_used": selector, "current_url": self._page().url}

    async def _comment_article(self, step: dict[str, Any]) -> dict[str, Any]:
        entry_key = step.get("entry_selector_key")
        if entry_key:
            try:
                selector, locator = await self._resolve_visible(entry_key, timeout_ms=1500)
                await locator.click(timeout=self._interaction_timeout_ms())
                self.selectors_used[entry_key] = selector
                await self._page().wait_for_timeout(1000)
            except Exception:
                pass

        editor_key = step["selector_key"]
        editor_selector, editor = await self._resolve_visible(editor_key, timeout_ms=3000)
        self.selectors_used[editor_key] = editor_selector

        if self.config.dry_run or not self.config.confirm_comment:
            submit_selector = None
            try:
                submit_selector, _ = await self._resolve_visible(
                    step["submit_selector_key"],
                    timeout_ms=1500,
                )
            except Exception:
                submit_selector = None
            close_selector = await self._close_visible_modal()
            return {
                "selector_used": editor_selector,
                "submit_selector": submit_selector,
                "close_selector": close_selector,
                "submitted": False,
            }

        await self._set_text(editor, self.config.comment_text)
        submit_selector, submit = await self._resolve_visible(step["submit_selector_key"], timeout_ms=2500)
        if not submit_selector or not submit:
            raise RuntimeError("Could not locate manual comment submit selector.")
        await submit.click(timeout=self._interaction_timeout_ms())
        self.selectors_used[step["submit_selector_key"]] = submit_selector
        return {"selector_used": editor_selector, "submit_selector": submit_selector, "submitted": True}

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

    async def _social_action(self, step: dict[str, Any]) -> dict[str, Any]:
        selector_key = step["selector_key"]
        selector, locator = await self._resolve_visible(selector_key, timeout_ms=2500)
        self.selectors_used[selector_key] = selector
        enabled = await locator.is_enabled(timeout=1000)
        if not enabled:
            return {
                "selector_used": selector,
                "clicked": False,
                "enabled": False,
                "skipped": True,
                "skipped_reason": "button_disabled",
                "dry_run": self.config.dry_run,
                "confirm_social": self.config.confirm_social,
            }
        clicked = False
        if not self.config.dry_run and self.config.confirm_social:
            await locator.click(timeout=self._interaction_timeout_ms())
            clicked = True
        return {
            "selector_used": selector,
            "clicked": clicked,
            "enabled": enabled,
            "dry_run": self.config.dry_run,
            "confirm_social": self.config.confirm_social,
        }

    async def _resolve_visible(
        self,
        selector_key: str,
        title: str | None = None,
        timeout_ms: int | None = None,
    ) -> tuple[str, Any]:
        for selector in self._selectors_for_key(selector_key):
            formatted = self._format_selector(selector, title=title)
            locator = self._page().locator(formatted).first
            try:
                await locator.wait_for(state="visible", timeout=timeout_ms or 2000)
                return formatted, locator
            except Exception:
                continue
        raise RuntimeError(f"All manual selectors failed for key: {selector_key}")

    def _selectors_for_key(self, selector_key: str) -> list[str]:
        spec = self.selectors.get(selector_key)
        if isinstance(spec, str):
            return [spec]
        if isinstance(spec, list):
            return [str(item) for item in spec]
        if isinstance(spec, dict):
            selectors: list[str] = []
            primary = spec.get("primary")
            if primary:
                selectors.append(str(primary))
            selectors.extend(str(item) for item in spec.get("fallback") or [])
            return selectors
        raise KeyError(f"Manual selector key not found: {selector_key}")

    async def _set_text(self, locator: Any, text: str) -> None:
        try:
            await locator.fill(text, timeout=self.config.timeout_ms)
            return
        except Exception:
            await locator.click(timeout=self.config.timeout_ms)
            await self._page().keyboard.press("Control+A")
            await self._page().keyboard.press("Backspace")
            await self._page().keyboard.insert_text(text)

    async def _click_optional_selector(self, selector_key: str) -> str | None:
        try:
            selector, locator = await self._resolve_visible(selector_key, timeout_ms=2000)
            await locator.click(timeout=self._interaction_timeout_ms())
            self.selectors_used[selector_key] = selector
            return selector
        except Exception:
            return None

    async def _wait_for_image_count_increase(self, before_count: int) -> int:
        deadline = datetime.now().timestamp() + 30
        last_count = before_count
        while datetime.now().timestamp() < deadline:
            last_count = await self._editor_image_count()
            if last_count > before_count:
                await self._page().wait_for_timeout(3000)
                return last_count
            await self._page().wait_for_timeout(500)
        raise TimeoutError(f"Timed out waiting for image upload in manual mode; last_count={last_count}")

    async def _editor_image_count(self) -> int:
        return await self._page().locator(", ".join(EDITOR_IMAGE_SELECTORS)).count()

    def _first_file_input_selector(self) -> str | None:
        for selector in self._selectors_for_key("image_file_input"):
            try:
                if self._page().locator(self._format_selector(selector)).first:
                    return selector
            except Exception:
                continue
        return None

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

    def _should_skip_article_target_step(self, step_name: str) -> bool:
        if step_name not in self.ARTICLE_TARGET_STEPS:
            return False
        has_target = bool(
            self.context.get("published")
            or self.context.get("target_title")
            or self.context.get("target_url")
            or self.config.target_title
            or self.config.target_url
        )
        return not has_target

    def _should_skip_publish_step(self, step_name: str) -> bool:
        return self.config.skip_publish and step_name in self.PUBLISH_STEPS

    def _format_selector(self, selector: str, title: str | None = None) -> str:
        title_value = title or self.context.get("target_title") or self.config.title
        return selector.format(
            title=title_value.replace('"', '\\"'),
            xpath_title=self._xpath_literal(title_value),
        )

    def _page(self) -> Any:
        if not self.browser.page:
            raise RuntimeError("Browser page is not available.")
        return self.browser.page

    def _interaction_timeout_ms(self) -> int:
        return min(self.config.timeout_ms, 5000)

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
        return slug[:48] or "manual_step"

    @staticmethod
    def _timestamp_slug() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")
