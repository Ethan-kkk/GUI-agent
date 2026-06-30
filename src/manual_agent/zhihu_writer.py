from __future__ import annotations

import re
import asyncio
import base64
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from manual_agent.browser_tool import BrowserTool
from manual_agent.evaluator import StepLogger
from manual_agent.logger import setup_logger
from manual_agent.popup_handler import PopupHandler

try:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
except ImportError:
    PlaywrightTimeoutError = TimeoutError


DEFAULT_ARTICLE_TITLE = "AI Agent 如何改变桌面自动化"

DEFAULT_ARTICLE_BODY = """AI Agent 正在改变桌面自动化的工作方式。过去，我们常常依赖固定脚本完成重复操作：打开网页、复制内容、填写表单、点击按钮。脚本速度快，但一旦页面结构变化、弹窗出现、客户端控件移动，就很容易失败。

新的 GUI Agent 思路不是完全抛弃脚本，而是把稳定的自动化能力和操作手册结合起来。对于高频任务，系统优先读取已经沉淀下来的领域知识，例如入口在哪里、标题框用什么选择器、发布按钮通常叫什么；对于不确定环节，再交给规划模型或视觉模型兜底。

这种方式的价值在于降低成本。Agent 不必每一步都截图、理解和推理，而是先执行可复用流程，只在异常处调用更昂贵的能力。以网页发文为例，Playwright 可以稳定完成打开页面、定位输入框和检查按钮；视觉模型只需要处理选择器失效、弹窗遮挡等少数情况。

长期看，桌面自动化会从“写一次脚本”走向“持续学习的操作系统助理”。它会记录每次成功的选择器、失败原因和耗时，把经验写回操作手册。下一次执行同类任务时，Agent 不只是重复调用大模型，而是站在上一次经验之上更快完成任务。

这也是操作手册增强型 GUI Agent 的核心目标：让自动化变得更快、更稳、更便宜，并且能够随着真实任务不断进步。"""


WRITE_EDITOR_HINT_SELECTORS = [
    'textarea[placeholder*="标题"]',
    'input[placeholder*="标题"]',
    '[contenteditable="true"]',
    'button:has-text("发布")',
]

TITLE_SELECTORS = [
    'textarea[placeholder*="标题"]',
    'textarea[placeholder*="请输入标题"]',
    'input[placeholder*="标题"]',
    '[contenteditable="true"][data-placeholder*="标题"]',
    "textarea",
    'input[type="text"]',
]

BODY_SELECTORS = [
    '.DraftEditor-editorContainer [contenteditable="true"]',
    '.public-DraftEditor-content[contenteditable="true"]',
    '[data-contents="true"] [contenteditable="true"]',
    '[contenteditable="true"][data-placeholder*="正文"]',
    '[contenteditable="true"][aria-label*="正文"]',
    '[role="textbox"][contenteditable="true"]',
    '[contenteditable="true"]:not([data-placeholder*="标题"])',
]

EDITOR_IMAGE_SELECTORS = [
    '.DraftEditor-editorContainer img',
    '.public-DraftEditor-content img',
    '[data-contents="true"] img',
    '[contenteditable="true"] img',
    'figure img',
    'img[src^="blob:"]',
    'img[src^="data:image"]',
    'img[src*="zhimg.com"]',
]

IMAGE_FILE_INPUT_SELECTORS = [
    'input[type="file"][accept*="image"]',
    'input[type="file"][accept*="png"]',
    'input[type="file"]',
]

IMAGE_BUTTON_SELECTORS = [
    'button[aria-label*="图片"]',
    'button[title*="图片"]',
    '[role="button"][aria-label*="图片"]',
    '[role="button"][title*="图片"]',
    'button:has-text("图片")',
    'text=图片',
]

UPLOAD_FAILURE_TEXTS = [
    "上传失败",
    "图片上传失败",
    "上传出错",
    "上传图片失败",
    "网络错误",
    "请重试",
    "重试",
]

PUBLISH_BUTTON_SELECTORS = [
    'button:has-text("发布")',
    '[role="button"]:has-text("发布")',
    'button[aria-label*="发布"]',
    '[aria-label*="发布"]',
    'text=发布',
]


@dataclass
class ZhihuArticleConfig:
    title: str = DEFAULT_ARTICLE_TITLE
    body: str = DEFAULT_ARTICLE_BODY
    dry_run: bool = True
    image_insert_position: str = "after_body"
    timeout_ms: int = 15000
    draft_ready_wait_ms: int = 5000
    image_upload_wait_ms: int = 30000
    image_upload_settle_ms: int = 5000
    screenshot_dir: Path = Path("logs/screenshots")
    artifact_dir: Path = Path("logs/artifacts")
    step_log_path: Path = Path("logs/zhihu_article_steps.jsonl")


@dataclass
class ZhihuArticleResult:
    success: bool
    dry_run: bool
    selectors_used: dict[str, str] = field(default_factory=dict)
    generated_image_path: str | None = None
    published: bool = False
    error_message: str | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ZhihuArticleWriter:
    """DOM-first Zhihu article editor automation."""

    def __init__(
        self,
        browser: BrowserTool,
        config: ZhihuArticleConfig | None = None,
        step_logger: StepLogger | None = None,
    ) -> None:
        self.browser = browser
        self.config = config or ZhihuArticleConfig()
        self.step_logger = step_logger or StepLogger(self.config.step_log_path)
        self.logger = setup_logger(__name__)
        self.selectors_used: dict[str, str] = {}
        self.step_results: list[dict[str, Any]] = []
        self.popup_handler = PopupHandler(self.browser.page, timeout_ms=min(self.config.timeout_ms, 8000))

    async def run(self) -> ZhihuArticleResult:
        image_path: Path | None = None
        try:
            await self._run_step("detect_write_editor", self.detect_write_editor)
            await self._run_step("fill_title", self.fill_title)
            await self._run_step("fill_body", self.fill_body)
            image_result = await self._run_step("generate_cover_image", self.generate_cover_image)
            image_path = Path(image_result["image_path"])
            await self._run_step("insert_cover_image", lambda: self.insert_cover_image(image_path))
            publish_result = await self._run_step("handle_publish_button", self.handle_publish_button)
            return ZhihuArticleResult(
                success=True,
                dry_run=self.config.dry_run,
                selectors_used=dict(self.selectors_used),
                generated_image_path=str(image_path) if image_path else None,
                published=bool(publish_result.get("published")),
                steps=list(self.step_results),
            )
        except Exception as exc:
            return ZhihuArticleResult(
                success=False,
                dry_run=self.config.dry_run,
                selectors_used=dict(self.selectors_used),
                generated_image_path=str(image_path) if image_path else None,
                error_message=str(exc),
                steps=list(self.step_results),
            )

    async def detect_write_editor(self) -> dict[str, Any]:
        page = self._page()
        selector, _ = await self._first_visible(WRITE_EDITOR_HINT_SELECTORS)
        current_url = page.url
        if not selector and "/write" not in current_url:
            raise RuntimeError(f"Current page is not recognized as a Zhihu writer page: {current_url}")
        await page.wait_for_timeout(self.config.draft_ready_wait_ms)
        popup_actions = await self._handle_popups("detect_write_editor:draft_ready_wait")
        self.selectors_used["editor_hint"] = selector or "url_contains:/write"
        return {
            "selector_used": self.selectors_used["editor_hint"],
            "url": current_url,
            "popup_actions": popup_actions,
        }

    async def fill_title(self) -> dict[str, Any]:
        selector, locator = await self._first_visible(TITLE_SELECTORS)
        if not selector or not locator:
            raise RuntimeError("Could not locate Zhihu article title input.")
        await self._set_text(locator, self.config.title)
        self.selectors_used["title"] = selector
        return {"selector_used": selector, "text_length": len(self.config.title)}

    async def fill_body(self) -> dict[str, Any]:
        selector, locator = await self._first_visible(BODY_SELECTORS)
        if not selector or not locator:
            raise RuntimeError("Could not locate Zhihu article body editor.")
        await self._set_text(locator, self.config.body)
        self.selectors_used["body"] = selector
        return {"selector_used": selector, "text_length": len(self.config.body)}

    async def generate_cover_image(self) -> dict[str, Any]:
        artifact_dir = self.config.artifact_dir
        artifact_dir.mkdir(parents=True, exist_ok=True)
        safe_title = self._slugify(self.config.title)
        svg_path = artifact_dir / f"{safe_title}.svg"
        png_path = artifact_dir / f"{safe_title}.png"

        svg = self._build_cover_svg(self.config.title)
        svg_path.write_text(svg, encoding="utf-8")

        original_page = self.browser.page
        render_page = await self.browser.context.new_page()
        try:
            await render_page.set_viewport_size({"width": 1200, "height": 675})
            await render_page.set_content(
                f"""
                <!doctype html>
                <html>
                  <head><meta charset="utf-8" /></head>
                  <body style="margin:0">{svg}</body>
                </html>
                """,
                wait_until="domcontentloaded",
            )
            await render_page.screenshot(path=str(png_path), full_page=False)
        finally:
            await render_page.close()
            self.browser.page = original_page

        return {
            "selector_used": None,
            "image_path": str(png_path),
            "svg_path": str(svg_path),
        }

    async def insert_cover_image(self, image_path: Path) -> dict[str, Any]:
        image_position = await self._prepare_image_insert_position()
        before_count = await self._editor_image_count()
        attempts: list[dict[str, Any]] = []

        button_result = await self._upload_via_image_button(
            image_path,
            before_count,
            attempts,
            image_position,
        )
        if button_result:
            return button_result

        paste_result = await self._upload_via_paste_event(
            image_path,
            before_count,
            attempts,
            image_position,
        )
        if paste_result:
            return paste_result

        direct_result = await self._upload_via_existing_file_input(
            image_path,
            before_count,
            attempts,
            image_position,
        )
        if direct_result:
            return direct_result

        raise RuntimeError(f"Could not verify image upload success. Attempts: {attempts}")

    async def handle_publish_button(self) -> dict[str, Any]:
        selector, locator = await self._first_visible(PUBLISH_BUTTON_SELECTORS)
        if not selector or not locator:
            raise RuntimeError("Could not locate Zhihu publish button.")
        self.selectors_used["publish_button"] = selector

        if self.config.dry_run:
            return {"selector_used": selector, "published": False, "dry_run": True}

        await locator.click(timeout=self.config.timeout_ms)
        return {"selector_used": selector, "published": True, "dry_run": False}

    async def _run_step(
        self,
        step_name: str,
        operation: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        record = self.step_logger.start_step(step_name)
        self.logger.info("Zhihu article step started: %s", step_name)
        popup_actions_before = await self._handle_popups(f"before:{step_name}")
        try:
            result = await operation()
            popup_actions_after = await self._handle_popups(f"after:{step_name}")
            selector_used = result.get("selector_used")
            popup_actions = (
                popup_actions_before
                + result.get("popup_actions", [])
                + popup_actions_after
            )
            if popup_actions:
                result["popup_actions"] = popup_actions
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
            self.step_results.append(step_result)
            self.logger.info("Zhihu article step succeeded: %s selector=%s", step_name, selector_used)
            return result
        except Exception as exc:
            screenshot_path = await self._capture_failure_screenshot(step_name)
            self.step_logger.finish_step(
                record,
                success=False,
                error_message=str(exc),
                metadata={"screenshot_path": str(screenshot_path) if screenshot_path else None},
            )
            self.step_results.append(
                {
                    "step_name": step_name,
                    "success": False,
                    "error_message": str(exc),
                    "screenshot_path": str(screenshot_path) if screenshot_path else None,
                }
            )
            self.logger.exception("Zhihu article step failed: %s", step_name)
            raise

    async def _first_visible(
        self,
        selectors: list[str],
        timeout_ms: int | None = None,
    ) -> tuple[str | None, Any | None]:
        page = self._page()
        timeout = timeout_ms or min(self.config.timeout_ms, 3000)
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=timeout)
                return selector, locator
            except Exception:
                continue
        return None, None

    async def _first_attached(self, selectors: list[str]) -> tuple[str | None, Any | None]:
        page = self._page()
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                await locator.wait_for(state="attached", timeout=1000)
                return selector, locator
            except Exception:
                continue
        return None, None

    async def _set_existing_file_input(self, image_path: Path) -> str | None:
        selector, locator = await self._first_attached(IMAGE_FILE_INPUT_SELECTORS)
        if not selector or not locator:
            return None
        await locator.set_input_files(str(image_path), timeout=self.config.timeout_ms)
        return selector

    async def _upload_via_image_button(
        self,
        image_path: Path,
        before_count: int,
        attempts: list[dict[str, Any]],
        image_position: str,
    ) -> dict[str, Any] | None:
        page = self._page()
        for button_selector in IMAGE_BUTTON_SELECTORS:
            button = page.locator(button_selector).first
            try:
                await button.wait_for(state="visible", timeout=1500)
            except Exception:
                continue

            try:
                await self._handle_popups(f"before_file_chooser:{button_selector}")
                async with page.expect_file_chooser(timeout=5000) as file_chooser_info:
                    await button.click(timeout=self._interaction_timeout_ms())
                file_chooser = await file_chooser_info.value
                await file_chooser.set_files(str(image_path))
                selector_used = f"file_chooser:{button_selector}"
                return await self._image_insert_result(
                    selector=selector_used,
                    before_count=before_count,
                    upload_strategy="toolbar_file_chooser",
                    attempts=attempts,
                    image_position=image_position,
                )
            except Exception as exc:
                attempts.append(
                    {
                        "strategy": "toolbar_file_chooser",
                        "selector": button_selector,
                        "error": str(exc),
                    }
                )

            try:
                await self._handle_popups(f"before_click_image_button:{button_selector}")
                await button.click(timeout=self._interaction_timeout_ms())
                attached_input = await self._set_existing_file_input(image_path)
                if attached_input:
                    selector_used = f"button_then_input:{button_selector} -> {attached_input}"
                    return await self._image_insert_result(
                        selector=selector_used,
                        before_count=before_count,
                        upload_strategy="button_then_existing_input",
                        attempts=attempts,
                        image_position=image_position,
                    )
            except Exception as exc:
                attempts.append(
                    {
                        "strategy": "button_then_existing_input",
                        "selector": button_selector,
                        "error": str(exc),
                    }
                )

        return None

    async def _upload_via_existing_file_input(
        self,
        image_path: Path,
        before_count: int,
        attempts: list[dict[str, Any]],
        image_position: str,
    ) -> dict[str, Any] | None:
        try:
            await self._handle_popups("before_existing_file_input_upload")
            direct_input = await self._set_existing_file_input(image_path)
            if not direct_input:
                attempts.append({"strategy": "existing_file_input", "error": "no file input found"})
                return None
            selector_used = f"existing_input:{direct_input}"
            return await self._image_insert_result(
                selector=selector_used,
                before_count=before_count,
                upload_strategy="existing_file_input",
                attempts=attempts,
                image_position=image_position,
            )
        except Exception as exc:
            attempts.append({"strategy": "existing_file_input", "error": str(exc)})
            return None

    async def _upload_via_paste_event(
        self,
        image_path: Path,
        before_count: int,
        attempts: list[dict[str, Any]],
        image_position: str,
    ) -> dict[str, Any] | None:
        try:
            page = self._page()
            body_selector = self.selectors_used.get("body") or BODY_SELECTORS[0]
            image_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
            await page.evaluate(
                """
                async ({ selector, filename, imageBase64 }) => {
                  const target =
                    document.querySelector(selector) ||
                    document.querySelector('.DraftEditor-editorContainer [contenteditable="true"]') ||
                    document.querySelector('[contenteditable="true"]');
                  if (!target) {
                    throw new Error('No editable target found for paste upload.');
                  }
                  const binary = atob(imageBase64);
                  const bytes = new Uint8Array(binary.length);
                  for (let i = 0; i < binary.length; i += 1) {
                    bytes[i] = binary.charCodeAt(i);
                  }
                  const file = new File([bytes], filename, { type: 'image/png' });
                  const dataTransfer = new DataTransfer();
                  dataTransfer.items.add(file);
                  target.focus();
                  const pasteEvent = new ClipboardEvent('paste', {
                    bubbles: true,
                    cancelable: true,
                    clipboardData: dataTransfer,
                  });
                  target.dispatchEvent(pasteEvent);
                }
                """,
                {
                    "selector": body_selector,
                    "filename": image_path.name,
                    "imageBase64": image_b64,
                },
            )
            selector_used = f"paste_event:{body_selector}"
            return await self._image_insert_result(
                selector=selector_used,
                before_count=before_count,
                upload_strategy="paste_event",
                attempts=attempts,
                image_position=image_position,
            )
        except Exception as exc:
            attempts.append({"strategy": "paste_event", "error": str(exc)})
            return None

    async def _image_insert_result(
        self,
        selector: str,
        before_count: int,
        upload_strategy: str,
        attempts: list[dict[str, Any]],
        image_position: str,
    ) -> dict[str, Any]:
        after_count = await self._wait_for_image_upload_result(before_count)
        self.selectors_used["image_upload"] = selector
        return {
            "selector_used": selector,
            "upload_strategy": upload_strategy,
            "image_insert_position": image_position,
            "image_count_before": before_count,
            "image_count_after": after_count,
            "attempts": attempts,
        }

    async def _wait_for_image_upload_result(self, before_count: int) -> int:
        deadline = asyncio.get_running_loop().time() + self.config.image_upload_wait_ms / 1000
        last_count = before_count

        while True:
            upload_error = await self._detect_upload_error()
            if upload_error:
                raise RuntimeError(f"Zhihu reported image upload failure: {upload_error}")

            last_count = await self._editor_image_count()
            if last_count > before_count:
                await self._page().wait_for_timeout(self.config.image_upload_settle_ms)
                upload_error = await self._detect_upload_error()
                if upload_error:
                    raise RuntimeError(f"Zhihu reported image upload failure after preview: {upload_error}")
                return last_count

            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(
                    "Timed out waiting for image insertion to be confirmed "
                    f"(before={before_count}, last={last_count})."
                )

            await self._page().wait_for_timeout(500)

    async def _editor_image_count(self) -> int:
        page = self._page()
        return await page.locator(", ".join(EDITOR_IMAGE_SELECTORS)).count()

    async def _detect_upload_error(self) -> str | None:
        page = self._page()
        try:
            text = await page.locator("body").inner_text(timeout=1000)
        except Exception:
            return None
        for failure_text in UPLOAD_FAILURE_TEXTS:
            if failure_text in text:
                return failure_text
        return None

    async def _focus_body_editor(self) -> None:
        await self._handle_popups("before_focus_body_editor")
        locator = await self._body_locator()
        if locator is not None:
            await locator.click(timeout=self._interaction_timeout_ms())

    async def _body_locator(self) -> Any | None:
        selector = self.selectors_used.get("body")
        locator = None
        if selector:
            locator = self._page().locator(selector).first
        else:
            _, locator = await self._first_visible(BODY_SELECTORS, timeout_ms=1000)
        return locator

    async def _prepare_image_insert_position(self) -> str:
        await self._handle_popups("before_prepare_image_insert_position")
        locator = await self._body_locator()
        if locator is None:
            raise RuntimeError("Could not locate body editor before image insertion.")

        position = self.config.image_insert_position
        if position == "after_body":
            await locator.click(timeout=self._interaction_timeout_ms())
            await self._page().keyboard.press("Control+End")
            await self._page().keyboard.press("Enter")
            await self._page().keyboard.press("Enter")
            return position

        if position == "before_body":
            await locator.click(timeout=self._interaction_timeout_ms())
            await self._page().keyboard.press("Control+Home")
            await self._page().keyboard.press("Enter")
            await self._page().keyboard.press("ArrowUp")
            return position

        if position == "current_cursor":
            await locator.click(timeout=self._interaction_timeout_ms())
            return position

        raise ValueError(
            "image_insert_position must be one of: after_body, before_body, current_cursor"
        )

    async def _handle_popups(self, phase: str) -> list[dict[str, Any]]:
        if self.browser.page is None:
            return []
        if self.popup_handler.page is not self.browser.page:
            self.popup_handler = PopupHandler(
                self.browser.page,
                timeout_ms=min(self.config.timeout_ms, 8000),
            )
        return await self.popup_handler.handle_known_popups(phase=phase)

    def _interaction_timeout_ms(self) -> int:
        return min(self.config.timeout_ms, 5000)

    async def _set_text(self, locator: Any, text: str) -> None:
        page = self._page()
        try:
            await locator.fill(text, timeout=self.config.timeout_ms)
            return
        except Exception:
            await locator.click(timeout=self.config.timeout_ms)
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Backspace")
            await page.keyboard.insert_text(text)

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

    @staticmethod
    def _slugify(value: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", value).strip("_").lower()
        return slug[:48] or "zhihu_article"

    @staticmethod
    def _timestamp_slug() -> str:
        from datetime import datetime

        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    @staticmethod
    def _build_cover_svg(title: str) -> str:
        escaped_title = (
            title.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        return f"""
        <svg xmlns="http://www.w3.org/2000/svg" width="1200" height="675" viewBox="0 0 1200 675">
          <defs>
            <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#0f172a"/>
              <stop offset="52%" stop-color="#155e75"/>
              <stop offset="100%" stop-color="#f59e0b"/>
            </linearGradient>
          </defs>
          <rect width="1200" height="675" fill="url(#bg)"/>
          <rect x="72" y="72" width="1056" height="531" rx="28" fill="rgba(255,255,255,0.12)" stroke="rgba(255,255,255,0.45)" stroke-width="2"/>
          <text x="120" y="160" fill="#e0f2fe" font-family="Microsoft YaHei, Arial, sans-serif" font-size="34" font-weight="700">GUI Agent MVP</text>
          <text x="120" y="312" fill="#ffffff" font-family="Microsoft YaHei, Arial, sans-serif" font-size="58" font-weight="800">{escaped_title}</text>
          <text x="120" y="405" fill="#fef3c7" font-family="Microsoft YaHei, Arial, sans-serif" font-size="30">操作手册增强 · Playwright 自动化 · Dry Run</text>
          <circle cx="1006" cy="184" r="54" fill="rgba(255,255,255,0.18)"/>
          <circle cx="1044" cy="222" r="24" fill="rgba(255,255,255,0.28)"/>
          <path d="M856 472 C926 402, 1002 402, 1072 472" fill="none" stroke="#fde68a" stroke-width="12" stroke-linecap="round"/>
        </svg>
        """


def build_zhihu_article_manual_flow(result: ZhihuArticleResult) -> dict[str, Any]:
    return {
        "task_name": "zhihu_publish_article_mvp",
        "dry_run_default": True,
        "last_success": result.success,
        "last_successful_selectors": result.selectors_used,
        "steps": [
            {"name": "detect_write_editor", "selector": result.selectors_used.get("editor_hint")},
            {"name": "fill_title", "selector": result.selectors_used.get("title")},
            {"name": "fill_body", "selector": result.selectors_used.get("body")},
            {"name": "insert_cover_image", "selector": result.selectors_used.get("image_upload")},
            {"name": "handle_publish_button", "selector": result.selectors_used.get("publish_button")},
        ],
    }
