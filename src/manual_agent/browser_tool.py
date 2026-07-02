from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from manual_agent.human_checkpoint import detect_human_blocker


@dataclass(slots=True)
class BrowserToolConfig:
    headless: bool = False
    user_data_dir: str | Path | None = ".browser-data/manual-agent"
    slow_mo_ms: int = 50
    default_timeout_ms: int = 60000
    viewport: dict[str, int] | None = None


class BrowserTool:
    """Thin async Playwright wrapper used by baseline and executor."""

    def __init__(self, config: BrowserToolConfig | None = None) -> None:
        self.config = config or BrowserToolConfig()
        self._playwright: Any = None
        self._browser: Any = None
        self.context: Any = None
        self.page: Any = None

    async def start(self) -> None:
        if self.context:
            return

        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        launch_options = {
            "headless": self.config.headless,
            "slow_mo": self.config.slow_mo_ms,
            "args": ["--disable-blink-features=AutomationControlled"],
        }

        if self.config.user_data_dir:
            user_data_dir = Path(self.config.user_data_dir)
            user_data_dir.mkdir(parents=True, exist_ok=True)
            self.context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(user_data_dir),
                viewport=self.config.viewport,
                **launch_options,
            )
        else:
            self._browser = await self._playwright.chromium.launch(**launch_options)
            self.context = await self._browser.new_context(viewport=self.config.viewport)

        self.context.set_default_timeout(self.config.default_timeout_ms)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()

    async def close(self) -> None:
        if self.context:
            await self.context.close()
            self.context = None
            self.page = None
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    async def open_page(
        self,
        url: str,
        wait_until: str = "domcontentloaded",
        timeout_ms: int | None = None,
    ) -> str:
        page = self._ensure_page()
        await page.goto(
            url,
            wait_until=wait_until,
            timeout=timeout_ms or self.config.default_timeout_ms,
        )
        return page.url

    async def click(self, selector: str, timeout_ms: int | None = None) -> None:
        page = self._ensure_page()
        n_pages = len(self.context.pages)
        before_url = page.url
        await page.locator(selector).first.click(timeout=timeout_ms or self.config.default_timeout_ms)
        await self._maybe_switch_to_new_tab(n_pages, before_url)

    async def click_text(self, text: str, exact: bool = False, timeout_ms: int | None = None) -> None:
        """Click the first visible element matching the given text."""
        page = self._ensure_page()
        n_pages = len(self.context.pages)
        before_url = page.url
        await page.get_by_text(text, exact=exact).first.click(
            timeout=timeout_ms or self.config.default_timeout_ms
        )
        await self._maybe_switch_to_new_tab(n_pages, before_url)

    async def _maybe_switch_to_new_tab(self, n_pages_before: int, url_before: str) -> None:
        """If the click opened a new tab (target=_blank), switch to it.

        This is generic behavior — many sites (search engines, feeds) open links
        in new tabs. Without this, the agent stays on the old page and thinks
        the click did nothing.
        """
        import asyncio
        # Wait briefly for a new tab to appear (some sites open tabs async)
        for _ in range(6):
            if len(self.context.pages) > n_pages_before:
                break
            await asyncio.sleep(0.1)
        else:
            return  # no new tab

        # Find the new page that navigated away
        for p in self.context.pages:
            if p.url != url_before and p.url != "about:blank":
                self.page = p
                await p.wait_for_load_state("domcontentloaded", timeout=5000)
                return

    async def fill(self, selector: str, text: str, timeout_ms: int | None = None) -> None:
        page = self._ensure_page()
        await page.locator(selector).first.fill(text, timeout=timeout_ms or self.config.default_timeout_ms)

    async def press(self, key: str) -> None:
        page = self._ensure_page()
        await page.keyboard.press(key)

    async def get_text(self, selector: str = "body", timeout_ms: int | None = None) -> str:
        locator = await self.find_element(selector, timeout_ms=timeout_ms)
        if locator is None:
            return ""
        return await locator.inner_text()

    async def find_element(self, selector: str, timeout_ms: int | None = None) -> Any | None:
        page = self._ensure_page()
        locator = page.locator(selector).first
        try:
            await locator.wait_for(
                state="attached",
                timeout=timeout_ms or self.config.default_timeout_ms,
            )
        except Exception:
            return None
        return locator

    async def element_exists(
        self,
        selector: str,
        timeout_ms: int | None = 1000,
        state: str = "visible",
    ) -> bool:
        page = self._ensure_page()
        try:
            await page.locator(selector).first.wait_for(state=state, timeout=timeout_ms)
        except Exception:
            return False
        return True

    async def wait_for(self, selector: str, timeout_ms: int | None = None, state: str = "visible") -> bool:
        page = self._ensure_page()
        await page.locator(selector).first.wait_for(
            state=state,
            timeout=timeout_ms or self.config.default_timeout_ms,
        )
        return True

    async def get_element_state(
        self,
        selector: str,
        attributes: list[str] | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        page = self._ensure_page()
        locator = page.locator(selector).first
        await locator.wait_for(
            state="attached",
            timeout=timeout_ms or self.config.default_timeout_ms,
        )
        visible = await locator.is_visible()
        enabled = await locator.is_enabled()
        state = await locator.evaluate(
            """
            (element, requestedAttributes) => {
              const clean = (value) => (value || "").replace(/\\s+/g, " ").trim();
              const tag = element.tagName.toLowerCase();
              const attrs = {};
              for (const attr of element.attributes) {
                if (
                  requestedAttributes.length === 0 ||
                  requestedAttributes.includes(attr.name) ||
                  attr.name.startsWith("aria-")
                ) {
                  attrs[attr.name] = attr.value;
                }
              }
              const aria = {};
              for (const attr of element.attributes) {
                if (attr.name.startsWith("aria-")) {
                  aria[attr.name] = attr.value;
                }
              }
              const value = "value" in element ? element.value : null;
              const checked = "checked" in element ? Boolean(element.checked) : null;
              const selected = "selected" in element ? Boolean(element.selected) : null;
              return {
                tag,
                role: element.getAttribute("role"),
                text: clean(element.innerText || element.textContent || ""),
                value,
                checked,
                selected,
                attributes: attrs,
                classes: Array.from(element.classList || []),
                aria,
              };
            }
            """,
            attributes or [],
        )
        state.update(
            {
                "visible": visible,
                "enabled": enabled,
                "selector_used": selector,
            }
        )
        return state

    async def screenshot(self, path: str | Path, full_page: bool = True) -> Path:
        page = self._ensure_page()
        target_path = Path(path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(target_path), full_page=full_page)
        return target_path

    async def observe(self, max_text_chars: int = 1200, max_elements: int = 40) -> dict[str, Any]:
        """Return a compact DOM-derived page state for planners and logs."""
        page = self._ensure_page()
        snapshot = await page.evaluate(
            """
            ({ maxTextChars, maxElements }) => {
              const clean = (value) => (value || "").replace(/\\s+/g, " ").trim();
              const elementSummary = (element, index) => {
                const rect = element.getBoundingClientRect();
                const text = clean(
                  element.innerText ||
                  element.value ||
                  element.getAttribute("aria-label") ||
                  element.getAttribute("placeholder") ||
                  element.getAttribute("title") ||
                  ""
                );
                return {
                  index,
                  tag: element.tagName.toLowerCase(),
                  text: text.slice(0, 80),
                  role: element.getAttribute("role"),
                  aria_label: element.getAttribute("aria-label"),
                  placeholder: element.getAttribute("placeholder"),
                  title: element.getAttribute("title"),
                  disabled: Boolean(element.disabled || element.getAttribute("aria-disabled") === "true"),
                  href: element.getAttribute("href") || element.href || "",
                  visible: rect.width > 0 && rect.height > 0,
                };
              };
              const candidates = Array.from(
                document.querySelectorAll(
                  "a,button,input,textarea,[contenteditable='true'],[role='button'],[role='textbox']"
                )
              )
                .filter((element) => {
                  const rect = element.getBoundingClientRect();
                  return rect.width > 0 && rect.height > 0;
                })
                .slice(0, maxElements)
                .map(elementSummary);
              const modalCandidates = Array.from(
                document.querySelectorAll(".Modal-content,[role='dialog'],.Modal")
              )
                .filter((element) => {
                  const rect = element.getBoundingClientRect();
                  return rect.width > 0 && rect.height > 0;
                })
                .slice(0, 3)
                .map((element) => clean(element.innerText).slice(0, 500));
              return {
                url: location.href,
                title: document.title,
                body_text: clean(document.body.innerText).slice(0, maxTextChars),
                interactive_elements: candidates,
                modals: modalCandidates,
              };
            }
            """,
            {"maxTextChars": max_text_chars, "maxElements": max_elements},
        )
        return snapshot

    async def detect_blockers(
        self,
        max_text_chars: int = 2000,
        max_elements: int = 80,
        extra_keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        """Detect login/captcha/anti-bot states that should pause for a human."""
        snapshot = await self.observe(max_text_chars=max_text_chars, max_elements=max_elements)
        result = detect_human_blocker(snapshot, extra_keywords=extra_keywords)
        data = result.to_dict()
        data["snapshot"] = {
            "url": snapshot.get("url"),
            "title": snapshot.get("title"),
            "modals": snapshot.get("modals"),
        }
        return data

    def _ensure_page(self) -> Any:
        if not self.page:
            raise RuntimeError("BrowserTool is not started. Call start() first.")
        return self.page

    async def __aenter__(self) -> "BrowserTool":
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()
