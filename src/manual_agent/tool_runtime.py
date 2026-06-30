from __future__ import annotations

import inspect
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.evaluator import StepLogger, ToolCallLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_executor import ManualExecutionConfig, ManualExecutor
from manual_agent.manual_manager import ManualManager
from manual_agent.zhihu_workflow import (
    DEFAULT_COMMENT_TEXT,
    COMMENT_EDITOR_SELECTORS,
    COMMENT_ENTRY_SELECTORS,
    COMMENT_SUBMIT_SELECTORS,
    FAVORITE_BUTTON_SELECTORS,
    LIKE_BUTTON_SELECTORS,
    UPVOTE_BUTTON_SELECTORS,
    ZhihuWorkflow,
    ZhihuWorkflowConfig,
)
from manual_agent.zhihu_writer import (
    BODY_SELECTORS,
    DEFAULT_ARTICLE_BODY,
    DEFAULT_ARTICLE_TITLE,
    PUBLISH_BUTTON_SELECTORS,
    TITLE_SELECTORS,
    ZhihuArticleConfig,
    ZhihuArticleWriter,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class ToolRuntimeConfig:
    user_data_dir: str | Path = PROJECT_ROOT / ".browser-data" / "zhihu"
    headless: bool = False
    slow_mo_ms: int = 50
    timeout_ms: int = 60000
    wait_until: str = "domcontentloaded"
    logs_dir: Path = PROJECT_ROOT / "logs"
    manual_dir: Path = PROJECT_ROOT / "manuals"


class ManualAgentTools:
    """Composable tools used by both MCP server and local examples."""

    def __init__(self, config: ToolRuntimeConfig | None = None, run_id: str | None = None) -> None:
        self.config = config or ToolRuntimeConfig()
        self.run_id = run_id or str(uuid.uuid4())
        self.browser = BrowserTool(
            BrowserToolConfig(
                headless=self.config.headless,
                user_data_dir=self.config.user_data_dir,
                slow_mo_ms=self.config.slow_mo_ms,
                default_timeout_ms=self.config.timeout_ms,
            )
        )
        self.manual_manager = ManualManager(self.config.manual_dir)
        self.tool_logger = ToolCallLogger(self.config.logs_dir / "tool_calls.jsonl")
        self.logger = setup_logger(__name__)
        self.last_search_results: list[dict[str, Any]] = []
        self.last_article_title: str | None = None
        self.last_article_url: str | None = None

    async def close(self) -> None:
        await self.browser.close()

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        operation: Callable[[], Awaitable[dict[str, Any]] | dict[str, Any]],
    ) -> dict[str, Any]:
        record = self.tool_logger.start_call(self.run_id, tool_name, arguments)
        try:
            result = operation()
            if inspect.isawaitable(result):
                result = await result
            skipped = bool(result.get("skipped"))
            self.tool_logger.finish_call(
                record,
                success=True,
                skipped=skipped,
                metadata=result,
            )
            return result
        except Exception as exc:
            screenshot_path = await self._capture_tool_failure(tool_name)
            self.tool_logger.finish_call(
                record,
                success=False,
                error_message=str(exc),
                screenshot_on_failure=str(screenshot_path) if screenshot_path else None,
            )
            raise

    async def browser_open_url(self, url: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_open_url",
            {"url": url},
            lambda: self._browser_open_url(url),
        )

    async def _browser_open_url(self, url: str) -> dict[str, Any]:
        await self.browser.start()
        opened_url = await self.browser.open_page(
            url,
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        return {"url": opened_url}

    async def browser_observe(self, max_text_chars: int = 1200, max_elements: int = 40) -> dict[str, Any]:
        return await self.call_tool(
            "browser_observe",
            {"max_text_chars": max_text_chars, "max_elements": max_elements},
            lambda: self._browser_observe(
                max_text_chars=max_text_chars,
                max_elements=max_elements,
            ),
        )

    async def _browser_observe(self, max_text_chars: int = 1200, max_elements: int = 40) -> dict[str, Any]:
        await self.browser.start()
        return await self.browser.observe(max_text_chars=max_text_chars, max_elements=max_elements)

    async def browser_click_text(self, text: str, exact: bool = False) -> dict[str, Any]:
        return await self.call_tool(
            "browser_click_text",
            {"text": text, "exact": exact},
            lambda: self._browser_click_text(text=text, exact=exact),
        )

    async def _browser_click_text(self, text: str, exact: bool = False) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.page.get_by_text(text, exact=exact).first.click(
            timeout=self._interaction_timeout_ms()
        )
        return {"selector_used": f"get_by_text:{text}", "exact": exact}

    async def browser_click_selector(self, selector: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_click_selector",
            {"selector": selector},
            lambda: self._browser_click_selector(selector),
        )

    async def _browser_click_selector(self, selector: str) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.click(selector, timeout_ms=self._interaction_timeout_ms())
        return {"selector_used": selector}

    async def browser_fill_selector(self, selector: str, value: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_fill_selector",
            {"selector": selector, "value": value},
            lambda: self._browser_fill_selector(selector, value),
        )

    async def _browser_fill_selector(self, selector: str, value: str) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.fill(selector, value, timeout_ms=self.config.timeout_ms)
        return {"selector_used": selector, "text_length": len(value)}

    async def browser_press(self, key: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_press",
            {"key": key},
            lambda: self._browser_press(key),
        )

    async def _browser_press(self, key: str) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.press(key)
        return {"key": key}

    async def browser_screenshot(self, path: str | None = None, full_page: bool = True) -> dict[str, Any]:
        return await self.call_tool(
            "browser_screenshot",
            {"path": path, "full_page": full_page},
            lambda: self._browser_screenshot(path=path, full_page=full_page),
        )

    async def _browser_screenshot(self, path: str | None = None, full_page: bool = True) -> dict[str, Any]:
        await self.browser.start()
        target = Path(path) if path else self._screenshot_path("browser_screenshot")
        screenshot_path = await self.browser.screenshot(target, full_page=full_page)
        return {"path": str(screenshot_path)}

    async def manual_list(self) -> dict[str, Any]:
        return await self.call_tool(
            "manual_list",
            {},
            lambda: {"manuals": [str(path) for path in self.manual_manager.list_manuals()]},
        )

    async def manual_get(self, name: str) -> dict[str, Any]:
        return await self.call_tool(
            "manual_get",
            {"name": name},
            lambda: {"name": name, "manual": self.manual_manager.read_manual(name)},
        )

    async def manual_run(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "manual_run",
            {"name": name, "args": args or {}, "dry_run": dry_run},
            lambda: self._manual_run(name=name, args=args or {}, dry_run=dry_run),
        )

    async def _manual_run(self, name: str, args: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        await self.browser.start()
        section_name = args.get("section_name") or args.get("section") or "full_chain"
        config = ManualExecutionConfig(
            manual_name=name,
            section_name=section_name,
            title=args.get("title", DEFAULT_ARTICLE_TITLE),
            body=args.get("body", DEFAULT_ARTICLE_BODY),
            comment_text=args.get("comment_text", DEFAULT_COMMENT_TEXT),
            dry_run=dry_run,
            explicit_publish=bool(args.get("explicit_publish", False)),
            confirm_comment=bool(args.get("confirm_comment", False)),
            confirm_social=bool(args.get("confirm_social", False)),
            target_title=args.get("target_title"),
            target_url=args.get("target_url"),
            skip_publish=bool(args.get("skip_publish", False)),
            timeout_ms=int(args.get("timeout_ms", self.config.timeout_ms)),
            wait_until=args.get("wait_until", self.config.wait_until),
            screenshot_dir=self.config.logs_dir / "screenshots",
            artifact_dir=self.config.logs_dir / "artifacts",
            step_log_path=self.config.logs_dir / "zhihu_manual_steps.jsonl",
        )
        executor = ManualExecutor(
            browser=self.browser,
            manual_manager=self.manual_manager,
            step_logger=StepLogger(config.step_log_path),
            config=config,
        )
        result = await executor.run_zhihu_full_chain()
        if result.target_url:
            self.last_article_url = result.target_url
        if result.target_title:
            self.last_article_title = result.target_title
        return result.to_dict()

    async def zhihu_search(self, keyword: str) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_search",
            {"keyword": keyword},
            lambda: self._zhihu_search(keyword),
        )

    async def _zhihu_search(self, keyword: str) -> dict[str, Any]:
        await self.browser.start()
        search_url = f"https://www.zhihu.com/search?type=content&q={quote(keyword)}"
        await self.browser.open_page(
            search_url,
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        await self.browser.page.wait_for_timeout(2500)
        results = await self.browser.page.evaluate(
            """
            () => Array.from(document.querySelectorAll('a'))
              .map((a, index) => ({
                index: index + 1,
                text: (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim(),
                href: a.href || a.getAttribute('href') || ''
              }))
              .filter(item => item.text && item.href.includes('zhihu.com'))
              .slice(0, 20)
            """
        )
        self.last_search_results = results
        return {"keyword": keyword, "search_url": self.browser.page.url, "results": results}

    async def zhihu_open_article(self, title_or_index: str | int = 1) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_open_article",
            {"title_or_index": title_or_index},
            lambda: self._zhihu_open_article(title_or_index),
        )

    async def _zhihu_open_article(self, title_or_index: str | int = 1) -> dict[str, Any]:
        await self.browser.start()
        selector_used: str | None = None
        if isinstance(title_or_index, int) or str(title_or_index).isdigit():
            index = int(title_or_index)
            if self.last_search_results and 1 <= index <= len(self.last_search_results):
                url = self.last_search_results[index - 1]["href"]
                await self.browser.open_page(
                    url,
                    wait_until=self.config.wait_until,
                    timeout_ms=self.config.timeout_ms,
                )
                selector_used = f"last_search_results[{index}]"
            else:
                locator = self.browser.page.locator("a[href*='zhihu.com']").nth(max(index - 1, 0))
                selector_used = f"a[href*='zhihu.com'] >> nth={max(index - 1, 0)}"
                await locator.click(timeout=self._interaction_timeout_ms())
        else:
            title = str(title_or_index)
            selector_used = f'a:has-text("{title}")'
            await self.browser.page.locator(selector_used).first.click(timeout=self._interaction_timeout_ms())
        await self.browser.page.wait_for_timeout(2500)
        self.last_article_url = self.browser.page.url
        self.last_article_title = await self._current_page_title()
        return {
            "selector_used": selector_used,
            "url": self.last_article_url,
            "title": self.last_article_title,
        }

    async def zhihu_like_current_article(self, dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_like_current_article",
            {"dry_run": dry_run, "confirm": confirm},
            lambda: self._zhihu_social_action(
                tool_name="zhihu_like_current_article",
                selectors=LIKE_BUTTON_SELECTORS,
                selector_key="like_button",
                dry_run=dry_run,
                confirm=confirm,
            ),
        )

    async def zhihu_favorite_current_article(self, dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_favorite_current_article",
            {"dry_run": dry_run, "confirm": confirm},
            lambda: self._zhihu_social_action(
                tool_name="zhihu_favorite_current_article",
                selectors=FAVORITE_BUTTON_SELECTORS,
                selector_key="favorite_button",
                dry_run=dry_run,
                confirm=confirm,
            ),
        )

    async def zhihu_upvote_current_article(self, dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_upvote_current_article",
            {"dry_run": dry_run, "confirm": confirm},
            lambda: self._zhihu_social_action(
                tool_name="zhihu_upvote_current_article",
                selectors=UPVOTE_BUTTON_SELECTORS,
                selector_key="upvote_button",
                dry_run=dry_run,
                confirm=confirm,
            ),
        )

    async def _zhihu_social_action(
        self,
        tool_name: str,
        selectors: list[str],
        selector_key: str,
        dry_run: bool,
        confirm: bool,
    ) -> dict[str, Any]:
        await self.browser.start()
        workflow = self._workflow(dry_run=dry_run, confirm_social=confirm)
        return await workflow._social_action(
            action_name=tool_name,
            selectors=selectors,
            selector_key=selector_key,
            confirm=confirm,
        )

    async def zhihu_comment_current_article(
        self,
        text: str,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_comment_current_article",
            {"text": text, "dry_run": dry_run, "confirm": confirm},
            lambda: self._zhihu_comment_current_article(text=text, dry_run=dry_run, confirm=confirm),
        )

    async def _zhihu_comment_current_article(
        self,
        text: str,
        dry_run: bool,
        confirm: bool,
    ) -> dict[str, Any]:
        await self.browser.start()
        workflow = self._workflow(dry_run=dry_run, confirm_comment=confirm)
        return await workflow._comment_article(text)

    async def zhihu_open_editor(self) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_open_editor",
            {},
            lambda: self._zhihu_open_editor(),
        )

    async def _zhihu_open_editor(self) -> dict[str, Any]:
        await self.browser.start()
        url = await self.browser.open_page(
            "https://zhuanlan.zhihu.com/write",
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        return {"url": url}

    async def zhihu_fill_article(
        self,
        title: str,
        body: str,
        image_path: str | None = None,
        image_insert_position: str = "after_body",
    ) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_fill_article",
            {
                "title": title,
                "body_length": len(body),
                "image_path": image_path,
                "image_insert_position": image_insert_position,
            },
            lambda: self._zhihu_fill_article(
                title=title,
                body=body,
                image_path=image_path,
                image_insert_position=image_insert_position,
            ),
        )

    async def _zhihu_fill_article(
        self,
        title: str,
        body: str,
        image_path: str | None = None,
        image_insert_position: str = "after_body",
    ) -> dict[str, Any]:
        await self.browser.start()
        config = ZhihuArticleConfig(
            title=title,
            body=body,
            dry_run=True,
            image_insert_position=image_insert_position,
            timeout_ms=self.config.timeout_ms,
            screenshot_dir=self.config.logs_dir / "screenshots",
            artifact_dir=self.config.logs_dir / "artifacts",
            step_log_path=self.config.logs_dir / "zhihu_article_steps.jsonl",
        )
        writer = ZhihuArticleWriter(
            browser=self.browser,
            config=config,
            step_logger=StepLogger(config.step_log_path),
        )
        steps: list[dict[str, Any]] = []
        steps.append(await writer._run_step("detect_write_editor", writer.detect_write_editor))
        steps.append(await writer._run_step("fill_title", writer.fill_title))
        steps.append(await writer._run_step("fill_body", writer.fill_body))
        final_image_path = image_path
        if final_image_path is None:
            image_result = await writer._run_step("generate_cover_image", writer.generate_cover_image)
            final_image_path = image_result["image_path"]
            steps.append(image_result)
        if final_image_path:
            steps.append(
                await writer._run_step(
                    "insert_cover_image",
                    lambda: writer.insert_cover_image(Path(final_image_path)),
                )
            )
        self.last_article_title = title
        return {
            "title": title,
            "body_length": len(body),
            "image_path": final_image_path,
            "selectors_used": writer.selectors_used,
            "steps": steps,
        }

    async def zhihu_publish_current_article(
        self,
        dry_run: bool = True,
        explicit_publish: bool = False,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_publish_current_article",
            {"dry_run": dry_run, "explicit_publish": explicit_publish},
            lambda: self._zhihu_publish_current_article(
                dry_run=dry_run,
                explicit_publish=explicit_publish,
            ),
        )

    async def _zhihu_publish_current_article(
        self,
        dry_run: bool = True,
        explicit_publish: bool = False,
    ) -> dict[str, Any]:
        await self.browser.start()
        selector, locator = await self._first_visible(PUBLISH_BUTTON_SELECTORS)
        if not selector or not locator:
            raise RuntimeError("Could not locate Zhihu publish button.")
        if dry_run or not explicit_publish:
            return {"selector_used": selector, "published": False, "dry_run": dry_run}
        await locator.click(timeout=self._interaction_timeout_ms())
        await self.browser.page.wait_for_timeout(5000)
        self.last_article_url = self.browser.page.url
        return {"selector_used": selector, "published": True, "url": self.last_article_url}

    async def zhihu_run_full_benchmark(
        self,
        title: str = DEFAULT_ARTICLE_TITLE,
        body: str = DEFAULT_ARTICLE_BODY,
        comment_text: str = DEFAULT_COMMENT_TEXT,
        dry_run: bool = True,
        explicit_publish: bool = False,
        confirm_comment: bool = False,
        confirm_social: bool = False,
        target_url: str | None = None,
        skip_publish: bool = False,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "zhihu_run_full_benchmark",
            {
                "title": title,
                "body_length": len(body),
                "dry_run": dry_run,
                "explicit_publish": explicit_publish,
                "confirm_comment": confirm_comment,
                "confirm_social": confirm_social,
                "target_url": target_url,
                "skip_publish": skip_publish,
            },
            lambda: self._zhihu_run_full_benchmark(
                title=title,
                body=body,
                comment_text=comment_text,
                dry_run=dry_run,
                explicit_publish=explicit_publish,
                confirm_comment=confirm_comment,
                confirm_social=confirm_social,
                target_url=target_url,
                skip_publish=skip_publish,
            ),
        )

    async def _zhihu_run_full_benchmark(
        self,
        title: str,
        body: str,
        comment_text: str,
        dry_run: bool,
        explicit_publish: bool,
        confirm_comment: bool,
        confirm_social: bool,
        target_url: str | None,
        skip_publish: bool,
    ) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        if skip_publish:
            if not target_url:
                raise ValueError("target_url is required when skip_publish=True.")
            steps.append(await self.browser_open_url(target_url))
            self.last_article_url = target_url
        else:
            steps.append(await self.zhihu_open_editor())
            steps.append(await self.zhihu_fill_article(title=title, body=body))
            publish_result = await self.zhihu_publish_current_article(
                dry_run=dry_run,
                explicit_publish=explicit_publish,
            )
            steps.append(publish_result)
            if publish_result.get("url"):
                self.last_article_url = publish_result["url"]

        if dry_run and not self.last_article_url:
            return {
                "success": True,
                "dry_run": dry_run,
                "steps": steps,
                "skipped_downstream": True,
                "reason": "No real article URL is available in dry-run publish mode.",
            }

        if self.last_article_url:
            steps.append(await self.browser_open_url(self.last_article_url))
        else:
            steps.append(await self.zhihu_search(title))
            steps.append(await self.zhihu_open_article(title))
        steps.append(
            await self.zhihu_comment_current_article(
                text=comment_text,
                dry_run=dry_run,
                confirm=confirm_comment,
            )
        )
        steps.append(
            await self.zhihu_like_current_article(
                dry_run=dry_run,
                confirm=confirm_social,
            )
        )
        steps.append(
            await self.zhihu_favorite_current_article(
                dry_run=dry_run,
                confirm=confirm_social,
            )
        )
        steps.append(
            await self.zhihu_upvote_current_article(
                dry_run=dry_run,
                confirm=confirm_social,
            )
        )
        return {"success": True, "dry_run": dry_run, "steps": steps, "url": self.last_article_url}

    async def _first_visible(
        self,
        selectors: list[str],
        timeout_ms: int = 2500,
    ) -> tuple[str | None, Any | None]:
        for selector in selectors:
            locator = self.browser.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=timeout_ms)
                return selector, locator
            except Exception:
                continue
        return None, None

    async def _current_page_title(self) -> str:
        try:
            return await self.browser.page.title()
        except Exception:
            return ""

    def _workflow(
        self,
        dry_run: bool = True,
        confirm_comment: bool = False,
        confirm_social: bool = False,
    ) -> ZhihuWorkflow:
        config = ZhihuWorkflowConfig(
            dry_run=dry_run,
            confirm_comment=confirm_comment,
            confirm_social=confirm_social,
            timeout_ms=self.config.timeout_ms,
            screenshot_dir=self.config.logs_dir / "screenshots",
            artifact_dir=self.config.logs_dir / "artifacts",
            step_log_path=self.config.logs_dir / "zhihu_tool_steps.jsonl",
            wait_until=self.config.wait_until,
        )
        return ZhihuWorkflow(
            browser=self.browser,
            config=config,
            step_logger=StepLogger(config.step_log_path),
        )

    async def _capture_tool_failure(self, tool_name: str) -> Path | None:
        if not self.browser.page:
            return None
        try:
            return await self.browser.screenshot(self._screenshot_path(tool_name))
        except Exception:
            return None

    def _screenshot_path(self, tool_name: str) -> Path:
        safe_name = "".join(char if char.isalnum() else "_" for char in tool_name).strip("_")
        return self.config.logs_dir / "screenshots" / f"{safe_name}_{uuid.uuid4().hex[:8]}.png"

    def _interaction_timeout_ms(self) -> int:
        return min(self.config.timeout_ms, 5000)
