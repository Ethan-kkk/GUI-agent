from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from manual_agent.human_checkpoint import detect_human_blocker

# ---------------------------------------------------------------------------
# DOM-tree-walk snapshot JS (adapted from browser-relay/server/snapshot.js)
#
# Walks the entire visible DOM recursively instead of querySelectorAll.
# Assigns data-sr-id to interactive/clickable elements and returns both
# a human-readable snapshot text and a structured elements array.
# ---------------------------------------------------------------------------
_SNAPSHOT_JS = r"""
(params) => {
  var maxLen = params.maxLen || 100000;
  var counter = 0;
  var elements = [];

  var INTERACTIVE = {'A':1,'BUTTON':1,'INPUT':1,'SELECT':1,'TEXTAREA':1,'DETAILS':1,'SUMMARY':1};

  function isContentEditable(el) {
    return el.getAttribute('contenteditable') === 'true' ||
           el.getAttribute('contenteditable') === '' ||
           el.isContentEditable;
  }
  var SKIP = {'SCRIPT':1,'STYLE':1,'NOSCRIPT':1,'PATH':1,'CIRCLE':1,'RECT':1,'LINE':1,'POLYLINE':1,'POLYGON':1,'ELLIPSE':1,'TEMPLATE':1,'IFRAME':1,'OBJECT':1,'EMBED':1};
  var BLOCK = {'DIV':1,'P':1,'H1':1,'H2':1,'H3':1,'H4':1,'H5':1,'H6':1,'UL':1,'OL':1,'LI':1,'TABLE':1,'TR':1,'SECTION':1,'ARTICLE':1,'NAV':1,'HEADER':1,'FOOTER':1,'MAIN':1,'ASIDE':1,'FORM':1,'BLOCKQUOTE':1,'PRE':1,'HR':1,'BR':1,'DL':1,'DT':1,'DD':1,'FIGURE':1,'FIGCAPTION':1,'ADDRESS':1};

  function isVisible(el) {
    if (!el.offsetParent && el.tagName !== 'BODY' && el.tagName !== 'HTML') {
      var s = getComputedStyle(el);
      if (s.display === 'none' || s.visibility === 'hidden') return false;
      if (s.position !== 'fixed' && s.position !== 'sticky') {
        // 检查祖先是否有 fixed/sticky 容器
        var ancestor = el.parentElement;
        var found = false;
        for (var i = 0; i < 5 && ancestor; i++) {
          try {
            var as = getComputedStyle(ancestor);
            if (as.position === 'fixed' || as.position === 'sticky') {
              found = true;
              break;
            }
          } catch(e) { break; }
          ancestor = ancestor.parentElement;
        }
        if (!found) return false;
      }
    }
    if (el.getAttribute('aria-hidden') === 'true') return false;
    if (el.hasAttribute('hidden')) return false;
    return true;
  }

  function buildSelector(el) {
    if (el.id) return '#' + CSS.escape(el.id);
    var tid = el.getAttribute('data-testid');
    if (tid) return '[data-testid="' + tid + '"]';
    var nm = el.getAttribute('name');
    var tag = el.tagName;
    if (nm && (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'))
      return tag.toLowerCase() + '[name="' + nm + '"]';
    var srId = el.getAttribute('data-sr-id');
    if (srId) return '[data-sr-id="' + srId + '"]';
    return null;
  }

  function registerElement(el) {
    var id = counter++;
    el.setAttribute('data-sr-id', id);
    var rect = el.getBoundingClientRect();
    var text = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('alt') || '').trim();
    // contenteditable 的 placeholder 可能是 CSS ::before 伪元素
    if (!text && isContentEditable(el)) {
      try {
        var before = getComputedStyle(el, '::before').content;
        if (before && before !== 'none' && before !== 'normal') {
          text = before.replace(/^["']|["']$/g, '');
        }
      } catch(e) {}
    }
    elements.push({
      id: id,
      tag: el.tagName,
      text: text.slice(0, 120),
      selector: buildSelector(el),
      rect: { x: Math.round(rect.x), y: Math.round(rect.y), w: Math.round(rect.width), h: Math.round(rect.height) },
      role: el.getAttribute('role'),
      aria_label: el.getAttribute('aria-label'),
      href: el.tagName === 'A' ? (el.getAttribute('href') || '') : '',
      placeholder: el.getAttribute('placeholder')
    });
    return id;
  }

  function desc(el) {
    var tag = el.tagName;
    if (tag === 'A') {
      var href = el.getAttribute('href') || '';
      var t = (el.innerText || '').trim().slice(0, 120);
      return '[link' + (t ? ' "' + t + '"' : '') + (href ? ' href="' + href + '"' : '') + ']';
    }
    if (tag === 'BUTTON' || el.getAttribute('role') === 'button') {
      var t = (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 80);
      return '[button' + (t ? ' "' + t + '"' : '') + ']';
    }
    if (tag === 'INPUT') {
      var tp = el.getAttribute('type') || 'text';
      var nm = el.getAttribute('name') || '';
      var ph = el.getAttribute('placeholder') || '';
      var lb = el.getAttribute('aria-label') || '';
      var v = (el.value || '').slice(0, 80);
      var d = '[input type=' + tp;
      if (nm) d += ' name="' + nm + '"';
      if (ph) d += ' placeholder="' + ph + '"';
      if (lb) d += ' label="' + lb + '"';
      if (v) d += ' value="' + v + '"';
      return d + ']';
    }
    if (tag === 'TEXTAREA') {
      var nm = el.getAttribute('name') || '';
      var ph = el.getAttribute('placeholder') || '';
      var v = (el.value || '').slice(0, 200);
      var d = '[textarea';
      if (nm) d += ' name="' + nm + '"';
      if (ph) d += ' placeholder="' + ph + '"';
      if (v) d += ' value="' + v + '"';
      return d + ']';
    }
    if (tag === 'SELECT') {
      var nm = el.getAttribute('name') || '';
      var sel = el.options && el.selectedIndex >= 0 ? (el.options[el.selectedIndex].text || '').slice(0, 60) : '';
      var d = '[select';
      if (nm) d += ' name="' + nm + '"';
      if (sel) d += ' selected="' + sel + '"';
      return d + ']';
    }
    if (tag === 'IMG') {
      var alt = el.getAttribute('alt') || '';
      return alt ? '[image "' + alt.slice(0, 100) + '"]' : '[image]';
    }
    if (isContentEditable(el)) {
      var ph = el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '';
      var t = (el.innerText || '').trim().slice(0, 200);
      // CSS ::before 伪元素模拟的 placeholder（如知乎评论框）
      if (!t && !ph) {
        try {
          var before = getComputedStyle(el, '::before').content;
          if (before && before !== 'none' && before !== 'normal') {
            ph = before.replace(/^["']|["']$/g, '');
          }
        } catch(e) {}
      }
      // 有子元素的 contenteditable 是包装容器，不描述，留给子元素
      if (!ph && !t && el.children.length > 0) return null;
      var d = '[editable';
      if (ph) d += ' placeholder="' + ph.slice(0, 80) + '"';
      if (t) d += ' value="' + t.slice(0, 80) + '"';
      return d + ']';
    }
    // onclick 属性（内联或 JS 绑定）
    if (el.hasAttribute('onclick')) {
      var t = (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 80);
      return '[clickable' + (t ? ' "' + t + '"' : '') + ']';
    }
    // ARIA role 语义
    var r = el.getAttribute('role');
    if (r === 'button' || r === 'link' || r === 'checkbox' || r === 'switch' ||
        r === 'option' || r === 'tab' || r === 'menuitem') {
      var t = (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 80);
      return '[clickable' + (t ? ' "' + t + '"' : '') + ']';
    }
    // SVG 图标标题（<title> 子元素或 aria-label）
    if (tag === 'SVG') {
      var titleEl = el.querySelector('title');
      var svgLabel = (titleEl ? titleEl.textContent : '') || el.getAttribute('aria-label') || '';
      if (svgLabel) return '[icon "' + svgLabel.trim().slice(0, 40) + '"]';
    }
    return null;
  }

  var lines = [];
  var totalLen = 0;
  var truncated = false;

  function addLine(text, indent) {
    if (truncated) return;
    var line = '  '.repeat(indent) + text;
    totalLen += line.length + 1;
    if (totalLen > maxLen) { truncated = true; return; }
    lines.push(line);
  }

  function hasInteractiveDescendant(el) {
    var ch = el.children;
    for (var i = 0; i < ch.length; i++) {
      if (INTERACTIVE[ch[i].tagName] || isContentEditable(ch[i])) return true;
      if (ch[i].children.length > 0 && hasInteractiveDescendant(ch[i])) return true;
    }
    return false;
  }

  function walk(node, depth) {
    if (truncated) return;
    if (node.nodeType === 3) {
      var t = node.textContent.trim();
      if (t) addLine(t, depth);
      return;
    }
    if (node.nodeType !== 1) return;
    var el = node;
    var tag = el.tagName;
    if (SKIP[tag]) return;
    if (!isVisible(el)) return;

    var hm = tag.match(/^H([1-6])$/);
    if (hm) {
      var t = (el.innerText || '').trim().slice(0, 200);
      if (t) addLine('#'.repeat(parseInt(hm[1])) + ' ' + t, depth);
      if (!hasInteractiveDescendant(el)) return;
      // Continue walking children so <a> inside <h2> etc. are captured
    }

    var d = desc(el);
    if (d) {
      registerElement(el);
      addLine(d, depth);
      if (tag === 'A' || tag === 'BUTTON') return;
    }

    var cd = d ? depth + 1 : depth;

    if (tag === 'LI') {
      var t = '';
      for (var i = 0; i < el.childNodes.length; i++) {
        if (el.childNodes[i].nodeType === 3) t += el.childNodes[i].textContent;
      }
      t = t.trim();
      if (t) addLine('- ' + t.slice(0, 200), depth);
      for (var i = 0; i < el.children.length; i++) walk(el.children[i], depth + 1);
      return;
    }

    if (tag === 'TR') {
      var cells = [];
      for (var i = 0; i < el.children.length; i++)
        cells.push((el.children[i].innerText || '').trim().slice(0, 100));
      if (cells.some(function(c){ return c; })) addLine('| ' + cells.join(' | ') + ' |', depth);
      return;
    }

    for (var i = 0; i < el.childNodes.length; i++) walk(el.childNodes[i], cd);

    // cursor:pointer 检测（所有元素，不限 BLOCK，递归后检查叶子）
    if (!INTERACTIVE[tag] && !d) {
      var hasClickableChild = false;
      for (var ci = 0; ci < el.children.length; ci++) {
        if (el.children[ci].getAttribute('data-sr-clickable')) { hasClickableChild = true; break; }
      }
      if (!hasClickableChild && !hasInteractiveDescendant(el)) {
        try {
          if (getComputedStyle(el).cursor === 'pointer') {
            var at = el.getAttribute('aria-label');
            var t = (el.innerText || '').trim().slice(0, 80);
            // 从 class 中提取语义线索（SPA 框架的 class 常含 like/collect/comment 等）
            var cls = '';
            try {
              var cl = el.classList;
              var parts = [];
              for (var ci2 = 0; ci2 < cl.length && parts.join(' ').length < 50; ci2++) {
                var cn = cl[ci2];
                if (cn.length >= 3 && cn.length <= 30 &&
                    !/^\d/.test(cn) && !/^[-_]?(css|style|sc|hash|emotion)/i.test(cn)) {
                  parts.push(cn);
                }
              }
              // 向上查找父元素的 class，组合起来给 Planner 更多语义信息
              var parent = el.parentElement;
              for (var pi = 0; pi < 3 && parent && parts.join(' ').length < 50; pi++) {
                var pcl = parent.classList;
                for (var ci3 = 0; ci3 < pcl.length && parts.join(' ').length < 50; ci3++) {
                  var cn = pcl[ci3];
                  if (cn.length >= 3 && cn.length <= 30 &&
                      !/^\d/.test(cn) && !/^[-_]?(css|style|sc|hash|emotion)/i.test(cn)) {
                    parts.push(cn);
                  }
                }
                parent = parent.parentElement;
              }
              cls = parts.join(' ');
            } catch(e) {}
            var line = '[clickable';
            if (t) line += ' "' + t + '"';
            if (at) line += ' aria="' + at.slice(0, 60) + '"';
            if (cls) line += ' class=' + cls;
            if (t || at) {
              el.setAttribute('data-sr-clickable', '1');
              registerElement(el);
              addLine(line + ']', depth);
            }
          }
        } catch(e) {}
      }
    }
  }

  walk(document.body, 0);

  var modals = [];
  try {
    var modalEls = document.querySelectorAll('.Modal-content,[role="dialog"],.Modal');
    for (var i = 0; i < modalEls.length && modals.length < 3; i++) {
      var m = modalEls[i];
      if (m.getBoundingClientRect().width > 0) {
        modals.push((m.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 500));
      }
    }
  } catch(e) {}

  return JSON.stringify({
    snapshot: lines.join('\n'),
    elements: elements,
    modals: modals,
    truncated: truncated
  });
}
"""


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
        self._cdp_session: Any = None
        self._last_elements: list[dict[str, Any]] = []  # elements from last observe()
        from manual_agent.logger import setup_logger
        self.logger = setup_logger(__name__)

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
        self._cdp_session = None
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
        self._cdp_session = None  # CDP session is bound to a specific page
        self._last_elements = []  # snapshot cache is stale after navigation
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
        try:
            await page.locator(selector).first.click(timeout=timeout_ms or self.config.default_timeout_ms)
        except Exception:
            self.logger.info(f"Playwright click failed for {selector}, falling back to CDP click")
            await self.click_element(selector)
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
        """If the click opened a new tab (target=_blank), switch to it."""
        import asyncio

        # Wait up to 3 seconds for a new tab (some sites open tabs async)
        for _ in range(30):
            if len(self.context.pages) > n_pages_before:
                break
            await asyncio.sleep(0.1)
        else:
            self.logger.info(f"No new tab after 3s (pages={len(self.context.pages)})")
            await self._maybe_wait_for_spa_nav(url_before)
            return

        # Find the new page — prefer one that has already navigated
        new_pages = [p for p in self.context.pages if p.url != url_before]
        if not new_pages:
            self.logger.info(f"New tab detected but URL still matches old page: {url_before}")
            return

        # 优先选已加载完的页面（非 about:blank）
        target = None
        for p in new_pages:
            if p.url != "about:blank":
                target = p
                break
        if not target:
            target = new_pages[0]  # 都是 about:blank，取第一个

        self.page = target
        self._cdp_session = None  # CDP session 绑定在旧页面
        try:
            await target.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass  # timeout — 页面可能还在加载
        self.logger.info(f"Switched to new tab: {target.url}")

    async def _maybe_wait_for_spa_nav(self, url_before: str) -> None:
        """After a click, wait for SPA navigation to complete."""
        import asyncio

        url_now = self.page.url
        if url_now == url_before:
            # URL hasn't changed yet — wait up to 2s for it to change
            for _ in range(20):
                await asyncio.sleep(0.1)
                if self.page.url != url_before:
                    break
            else:
                return  # URL never changed — not a SPA nav

        # URL changed — wait for the new page to settle
        self.logger.info(f"SPA navigation detected: {url_before} -> {self.page.url}")
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        # 等待 DOM 稳定：连续 500ms 无子树变化才认为加载完成，最长 5s
        await self._wait_for_dom_stable(timeout_s=5.0)

    async def _wait_for_dom_stable(self, timeout_s: float = 5.0) -> None:
        """等待 DOM 稳定：连续 500ms 无子树变化才返回，最长等 timeout_s 秒。"""
        import asyncio

        MUTATION_JS = """() => {
            let count = 0;
            const obs = new MutationObserver(() => { count++; });
            obs.observe(document.body, {childList: true, subtree: true});
            return {
                disconnect: () => obs.disconnect(),
                getCount: () => count
            };
        }"""
        try:
            handle = await self.page.evaluate_handle(MUTATION_JS)
            elapsed = 0.0
            while elapsed < timeout_s:
                await asyncio.sleep(0.5)
                elapsed += 0.5
                count = await handle.evaluate("h => h.getCount()")
                if count > 0:
                    # 重置计数器，继续等
                    await handle.evaluate("h => { h.disconnect(); }")
                    handle = await self.page.evaluate_handle(MUTATION_JS)
                else:
                    # 500ms 内无变化，DOM 已稳定
                    await handle.evaluate("h => { h.disconnect(); }")
                    return
            await handle.evaluate("h => { h.disconnect(); }")
        except Exception:
            pass  # 失败时静默返回，不阻塞后续操作

    # -- CDP (Chrome DevTools Protocol) helpers ----------------------------------
    # Used for coordinate-based clicks that bypass Playwright actionability checks
    # (modal backdrops) and for fast text insertion via Input.insertText.

    async def _get_cdp(self) -> Any:
        """Return a CDP session, creating one lazily if needed."""
        if not self._cdp_session:
            self._cdp_session = await self.context.new_cdp_session(self.page)
        return self._cdp_session

    async def click_at(self, x: float, y: float) -> None:
        """Dispatch a real mouse click at viewport coordinates via CDP.

        This bypasses Playwright's actionability checks, so modal overlays and
        backdrops cannot block the click.  Coordinates come from
        getBoundingClientRect() (viewport-relative).
        """
        cdp = await self._get_cdp()
        xi, yi = round(x), round(y)
        await cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": xi, "y": yi})
        await cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": xi, "y": yi, "button": "left", "clickCount": 1})
        await cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": xi, "y": yi, "button": "left", "clickCount": 1})

    async def click_element(self, selector: str) -> dict[str, Any]:
        """Find an element by CSS selector, scroll it into view, and click via CDP mouse events.

        Uses CDP Input.dispatchMouseEvent instead of el.click() because real
        mouse events (mouseMoved→mousePressed→mouseReleased) trigger UI
        components that only listen to mousedown/mouseup, e.g. Ant Design
        modals and React synthetic event delegation.

        Returns dict with found, x, y, text keys.
        """
        page = self._ensure_page()
        n_pages = len(self.context.pages)
        before_url = page.url
        info = await page.evaluate("""(selector) => {
            var el = document.querySelector(selector);
            if (!el) return {found: false};
            el.scrollIntoView({block: 'center'});
            var rect = el.getBoundingClientRect();
            return {found: true, x: rect.left + rect.width/2, y: rect.top + rect.height/2,
                    text: (el.innerText || '').trim().slice(0, 100)};
        }""", selector)
        if not info.get("found"):
            raise RuntimeError(f"Element not found: {selector}")
        await self.click_at(info["x"], info["y"])
        await self._maybe_switch_to_new_tab(n_pages, before_url)
        return info

    async def click_by_text(self, text: str) -> dict[str, Any]:
        """Find an element by text from the last observe() snapshot and click via CDP.

        Uses the cached element list from the most recent observe() call,
        so the click targets the exact same DOM tree walk output that the
        Planner sees.  No querySelectorAll — fully consistent with the
        snapshot system.

        Falls back to querySelector with the stored selector if the element
        was removed and re-created between observe and click (SPA soft nav).
        """
        page = self._ensure_page()
        n_pages = len(self.context.pages)
        before_url = page.url

        if not self._last_elements:
            raise RuntimeError(
                f"click_by_text('{text}'): no observe() snapshot cached. "
                "Call observe() first so the element list is available."
            )

        # Search cached elements from last observe()
        # Match priority: exact > query-in-element > element-in-query (len >= 4)
        matched = None
        for el in self._last_elements:
            el_text = (el.get("text") or "").strip()
            if not el_text:
                continue
            if text == el_text:
                matched = el
                break

        if not matched:
            for el in self._last_elements:
                el_text = (el.get("text") or "").strip()
                if el_text and text in el_text:
                    matched = el
                    break

        if not matched and len(text) >= 4:
            for el in self._last_elements:
                el_text = (el.get("text") or "").strip()
                if el_text and el_text in text:
                    matched = el
                    break

        if not matched:
            raise RuntimeError(
                f"No element with text '{text}' found in snapshot. "
                f"Searched {len(self._last_elements)} elements. "
                "Run observe() first and use text exactly as shown in the snapshot."
            )

        selector = matched["selector"]

        # Scroll into view and get fresh coordinates (post-scroll rect)
        info = await page.evaluate("""(selector) => {
            var el = document.querySelector(selector);
            if (!el) return {found: false};
            el.scrollIntoView({block: 'center'});
            var rect = el.getBoundingClientRect();
            return {found: true, x: rect.left + rect.width/2, y: rect.top + rect.height/2,
                    text: (el.innerText || '').trim().slice(0, 100), tag: el.tagName};
        }""", selector)
        if not info.get("found"):
            raise RuntimeError(
                f"Element found in snapshot but selector '{selector}' "
                "no longer matches a DOM element. Page may have changed."
            )

        await self.click_at(info["x"], info["y"])
        await self._maybe_switch_to_new_tab(n_pages, before_url)
        return {**info, "selector": selector, "snapshot_text": matched.get("text", "")}

    async def fill_cdp(self, locator: Any, text: str) -> None:
        """Fill a contenteditable element using CDP Input.insertText.

        Much faster than keyboard.type(delay=20) and triggers proper state
        updates in Draft.js / ProseMirror style editors.
        """
        await locator.click(timeout=5000)
        cdp = await self._get_cdp()
        # Ctrl+A (select all) then Backspace (clear)
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2})
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2})
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace"})
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace"})
        # Insert all text at once
        await cdp.send("Input.insertText", {"text": text})

    # -- End CDP helpers ---------------------------------------------------------

    async def fill(self, selector: str, text: str, timeout_ms: int | None = None) -> None:
        page = self._ensure_page()
        locator = page.locator(selector).first
        timeout = timeout_ms or self.config.default_timeout_ms
        # Draft.js / contenteditable: fill() doesn't update internal state,
        # so publish buttons think the editor is empty. Use keyboard.type() instead.
        is_ce = False
        try:
            is_ce = await locator.evaluate(
                "el => el.contentEditable === 'true' || el.isContentEditable"
            )
        except Exception:
            pass
        if is_ce:
            await self.fill_cdp(locator, text)
        else:
            await locator.fill(text, timeout=timeout)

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
        """Return a compact DOM-derived page state for planners and logs.

        Uses a recursive DOM tree walk (adapted from browser-relay) instead of
        querySelectorAll, so SPA clickable divs and other non-standard interactive
        elements are captured.
        """
        page = self._ensure_page()
        raw = await page.evaluate(_SNAPSHOT_JS, {"maxLen": 100000})
        import json
        result = json.loads(raw)

        snapshot_text = result.get("snapshot", "")
        elements = result.get("elements", [])
        modals = result.get("modals", [])
        self._last_elements = elements  # cache for click_by_text

        # Build compatibility fields so downstream code (human_checkpoint,
        # executor, agent, planner) works without changes.
        body_text = snapshot_text[:max_text_chars]
        interactive_elements = []
        for e in elements[:max_elements]:
            interactive_elements.append({
                "index": e.get("id", 0),
                "tag": (e.get("tag") or "").lower(),
                "text": (e.get("text") or "")[:80],
                "role": e.get("role"),
                "aria_label": e.get("aria_label"),
                "placeholder": e.get("placeholder"),
                "title": None,
                "disabled": False,
                "href": e.get("href", ""),
                "visible": True,
            })

        return {
            "url": page.url,
            "title": await page.title(),
            "snapshot_text": snapshot_text,
            "elements": elements,
            # Compat fields (same shape as before the refactoring)
            "body_text": body_text,
            "interactive_elements": interactive_elements,
            "modals": modals,
        }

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
        self.logger.info(
            f"detect_blockers: needs_human={result.needs_human}, "
            f"category={result.category}, matched={result.matched_texts}"
        )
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
