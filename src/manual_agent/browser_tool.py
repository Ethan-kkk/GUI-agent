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

  function semanticClassHint(el) {
    var parts = [];
    try {
      var cl = el.classList;
      for (var ci2 = 0; ci2 < cl.length && parts.join(' ').length < 80; ci2++) {
        var cn = cl[ci2];
        if (cn.length >= 3 && cn.length <= 40 &&
            !/^\\d/.test(cn) && !/^[-_]?(css|style|sc|hash|emotion)/i.test(cn)) {
          parts.push(cn);
        }
      }
      var parent = el.parentElement;
      for (var pi = 0; pi < 2 && parent && parts.join(' ').length < 80; pi++) {
        var pcl = parent.classList;
        for (var ci3 = 0; ci3 < pcl.length && parts.join(' ').length < 80; ci3++) {
          var cn = pcl[ci3];
          if (cn.length >= 3 && cn.length <= 40 &&
              !/^\\d/.test(cn) && !/^[-_]?(css|style|sc|hash|emotion)/i.test(cn)) {
            parts.push(cn);
          }
        }
        parent = parent.parentElement;
      }
    } catch(e) {}
    return parts.join(' ');
  }

  function registerElement(el) {
    var id = counter++;
    el.setAttribute('data-sr-id', id);
    var rect = el.getBoundingClientRect();
    var text = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('alt') || '').trim();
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
      placeholder: el.getAttribute('placeholder'),
      class_hint: semanticClassHint(el).slice(0, 120)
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
    if (!node) return;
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

    for (var i = 0; i < el.childNodes.length; i++) {
      var chNode = el.childNodes[i];
      if (chNode) walk(chNode, cd);
    }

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
            var cls = semanticClassHint(el);
            var line = '[clickable';
            if (t) line += ' "' + t + '"';
            if (at) line += ' aria="' + at.slice(0, 60) + '"';
            if (cls) line += ' class=' + cls;
            if (t || at || cls) {
              el.setAttribute('data-sr-clickable', '1');
              registerElement(el);
              addLine(line + ']', depth);
            }
          }
        } catch(e) {}
      }
    }
  }

  var root = document.body || document.documentElement;
  if (root) walk(root, 0);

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


# Class-name substrings commonly used for social actions (English tokens only; not site-specific).
_INTENT_CLASS_TOKENS: dict[str, tuple[str, ...]] = {
    "like": ("like", "thumb", "upvote", "praise"),
    "favorite": ("collect", "favorite", "favourite", "bookmark", "fav", "star"),
    "comment": ("comment", "chat", "reply", "discuss"),
}

# Generic class substrings that often mean "primary content action bar" vs feed card chrome.
_PRIMARY_ACTION_BAR_HINTS = ("engage", "interact", "action-bar", "toolbar", "bottom-bar")
_FEED_CARD_HINTS = ("card-bottom", "footer author", "author-wrapper footer", "note-item")
_COMMENT_ROW_HINTS = ("interactions", "reply icon", "icon-container interactions")


def _note_action_bar_only(intent: str | None, hint: str) -> bool:
    """For like/favorite on a content detail page, reject feed/comment-row controls."""
    if intent not in ("like", "favorite"):
        return True
    h = hint.lower()
    if any(x in h for x in _COMMENT_ROW_HINTS):
        return False
    if any(x in h for x in _FEED_CARD_HINTS):
        return False
    if "engage" in h:
        return True
    if "left" in h and "buttons" in h and ("like-wrapper" in h or "collect-wrapper" in h):
        return True
    if "left" in h and ("collect-wrapper" in h or "like-wrapper" in h) and "card" not in h:
        return True
    return False


def _y_band(rect: dict[str, Any], vh: float) -> str:
    cy = (rect.get("y") or 0) + (rect.get("h") or 0) / 2
    if cy < vh * 0.33:
        return "top"
    if cy > vh * 0.66:
        return "bottom"
    return "mid"


def _intent_match_rank(el: dict[str, Any], intent: str | None, class_contains: str | None) -> int:
    """Lower is better. Site-agnostic heuristics only."""
    hint = (el.get("class_hint") or "").lower()
    if not hint:
        return 50
    if class_contains and class_contains.lower() not in hint:
        return 100
    if intent:
        tokens = _INTENT_CLASS_TOKENS.get(intent, ())
        if not any(t in hint for t in tokens):
            return 100
    rank = 10
    if any(h in hint for h in _FEED_CARD_HINTS):
        rank += 25
    if "interactions" in hint and "engage" not in hint:
        rank += 80
    if any(h in hint for h in _PRIMARY_ACTION_BAR_HINTS):
        rank -= 25
    if "side-bar" in hint or "information-wrapper" in hint:
        rank += 40
    return rank


_RESOLVE_EDITABLE_JS = r"""(selector) => {
  var el = document.querySelector(selector);
  if (!el) return {found: false};
  function pick(node) {
    if (!node) return null;
    if (node.tagName === 'TEXTAREA' || node.tagName === 'INPUT') return node;
    if (node.isContentEditable || node.getAttribute('contenteditable') === 'true' || node.getAttribute('contenteditable') === '') return node;
    var kids = node.querySelectorAll('textarea,input,[contenteditable="true"],[contenteditable=""]');
    for (var i = 0; i < kids.length; i++) {
      var k = kids[i];
      var r = k.getBoundingClientRect();
      if (r.width > 2 && r.height > 2) return k;
    }
    return null;
  }
  var target = pick(el);
  if (!target) {
    el.scrollIntoView({block: 'center'});
    target = pick(el);
  }
  if (!target) return {found: false, reason: 'no_editable_child'};
  target.scrollIntoView({block: 'center'});
  target.focus();
  var rect = target.getBoundingClientRect();
  var sid = target.getAttribute('data-sr-id');
  var sel = sid ? '[data-sr-id="' + sid + '"]' : selector;
  return {
    found: true,
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2,
    w: rect.width,
    h: rect.height,
    target_selector: sel,
    tag: target.tagName,
    contenteditable: !!(target.isContentEditable || target.contentEditable === 'true')
  };
}"""


# SPA/search pages: commit should return quickly; long waits are usually hung navigation.
_GOTO_COMMIT_MAX_MS = 12_000


def _goto_likely_ok(current: str, target: str, before: str) -> bool:
    """True if navigation probably succeeded despite Playwright goto timeout."""
    if not current or current in ("about:blank", ""):
        return False
    if current == before and before not in ("", "about:blank"):
        return False
    try:
        from urllib.parse import parse_qs, unquote, urlparse

        tc, tt = urlparse(current), urlparse(target)
        if tt.netloc and tc.netloc:
            def _host_key(h: str) -> tuple[str, ...]:
                parts = h.lower().replace("www.", "").split(".")
                return tuple(parts[-2:]) if len(parts) >= 2 else tuple(parts)

            if _host_key(tt.netloc) != _host_key(tc.netloc):
                return False
        seg = (tt.path or "").strip("/").split("/")
        if seg and seg[0] and seg[0] in (tc.path or ""):
            return True
        tq = parse_qs(tt.query)
        if "keyword" in tq:
            kw = unquote(tq["keyword"][0])
            if kw and kw in unquote(current):
                return True
        if current != before:
            return True
    except Exception:
        if current != before and "about:blank" not in current:
            return True
    return False


@dataclass(slots=True)
class BrowserToolConfig:
    headless: bool = False
    user_data_dir: str | Path | None = ".browser-data/manual-agent"
    slow_mo_ms: int = 50
    default_timeout_ms: int = 60000
    viewport: dict[str, int] | None = None
    goto_retries: int = 2
    channel: str = "msedge"  # "chrome" = system Chrome; None = Playwright bundled Chromium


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
        self._last_snapshot_text: str = ""
        self._last_viewport_w: int = 1280
        self._last_viewport_h: int = 800
        from manual_agent.logger import setup_logger
        self.logger = setup_logger(__name__)

    async def start(self) -> None:
        if self.context:
            return

        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()

        # Anti-detection: disable automation flags so the browser appears normal.
        # BOSS直聘 and similar sites actively detect and block automated browsers.
        anti_detect_args = [
            "--disable-blink-features=AutomationControlled",
            "--disable-features=AutomationControlled",
            "--disable-field-trial-config",
            "--no-sandbox",
            "--disable-infobars",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-sync",
            "--disable-web-security",
            "--disable-features=TranslateUI,BlinkGenPropertyTrees",
            "--metrics-recording-only",
            "--no-first-run",
            "--password-store=basic",
            "--use-mock-keychain",
            "--disable-hang-monitor",
            "--disable-prompt-on-repost",
            "--disable-domain-reliability",
            "--disable-client-side-phishing-detection",
        ]

        launch_options = {
            "headless": self.config.headless,
            "slow_mo": self.config.slow_mo_ms,
            "args": anti_detect_args,
        }
        if self.config.channel:
            launch_options["channel"] = self.config.channel

        if self.config.user_data_dir:
            user_data_dir = Path(self.config.user_data_dir)
            user_data_dir.mkdir(parents=True, exist_ok=True)
            try:
                self.context = await self._playwright.chromium.launch_persistent_context(
                    user_data_dir=str(user_data_dir),
                    viewport=self.config.viewport,
                    **launch_options,
                )
            except Exception as exc:
                msg = str(exc)
                if "TargetClosed" in msg or "has been closed" in msg or "SingletonLock" in msg:
                    raise RuntimeError(
                        "浏览器启动失败：用户数据目录可能正被另一个 Chromium 窗口占用。"
                        "请先关闭所有自动化打开的浏览器窗口（含空白页），再重试。"
                        f" user_data_dir={user_data_dir}"
                    ) from exc
                raise
        else:
            self._browser = await self._playwright.chromium.launch(**launch_options)
            self.context = await self._browser.new_context(viewport=self.config.viewport)

        # Inject anti-detection scripts BEFORE any page loads.
        # These hide automation traces that sites like BOSS直聘 use to redirect to about:blank.
        await self.context.add_init_script("""
            // --- Override navigator.webdriver (most common detection) ---
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined,
            });

            // --- Override chrome runtime for headless detection ---
            window.chrome = {
                runtime: {},
                loadTimes: function() {},
                csi: function() {},
                app: {},
            };

            // --- Override permissions to avoid "automation" label ---
            const originalQuery = window.navigator.permissions.query;
            window.navigator.permissions.query = (parameters) => (
                parameters.name === 'notifications' ?
                Promise.resolve({ state: Notification.permission }) :
                originalQuery(parameters)
            );

            // --- Override plugins to look like a normal browser ---
            Object.defineProperty(navigator, 'plugins', {
                get: () => [1, 2, 3, 4, 5],
            });

            // --- Override languages ---
            Object.defineProperty(navigator, 'languages', {
                get: () => ['zh-CN', 'zh', 'en'],
            });

            // --- Hide Playwright-specific properties ---
            delete window.__playwright;
            delete window.__pw_manual;
            delete window.__PW_inspect;
        """)

        self.context.set_default_timeout(self.config.default_timeout_ms)
        self.page = await self._pick_working_page()
        await self._close_extra_blank_pages(keep=self.page)

    @staticmethod
    def _is_external_noise_url(url: str) -> bool:
        """Tabs opened by mis-clicks (ICP/备案) — never treat as the automation target."""
        u = (url or "").lower()
        return "miit.gov.cn" in u

    async def _close_extra_blank_pages(self, keep: Any | None = None) -> None:
        """Close leftover about:blank tabs so the window doesn't look like a robot opened junk."""
        if not self.context:
            return
        keep = keep or self.page
        for p in list(self.context.pages):
            if p is keep:
                continue
            url = p.url or ""
            if url in ("about:blank", ""):
                try:
                    await p.close()
                except Exception:
                    pass

    async def _pick_working_page(self) -> Any:
        """Choose a page for automation; avoid stale about:blank or wrong-site restored tabs."""
        pages = list(self.context.pages) if self.context else []
        if not pages:
            return await self.context.new_page()
        for p in reversed(pages):
            u = p.url or ""
            if self._is_external_noise_url(u):
                continue
            if u not in ("about:blank", ""):
                return p
        for p in reversed(pages):
            if not self._is_external_noise_url(p.url or ""):
                return p
        return pages[-1]

    async def close(self, *, keep_open: bool = False) -> None:
        if keep_open:
            self.logger.info("keep_open=True, 浏览器保持打开")
            return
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
        import asyncio as _asyncio

        page = self._ensure_page()
        self._cdp_session = None
        self._last_elements = []
        timeout = timeout_ms or self.config.default_timeout_ms
        if wait_until == "commit":
            timeout = min(timeout, _GOTO_COMMIT_MAX_MS)
        before_url = page.url or ""
        last_exc: Exception | None = None
        wait_chain = [wait_until]
        if wait_until == "domcontentloaded":
            wait_chain.append("commit")
        retries = max(1, int(self.config.goto_retries))
        for attempt in range(retries):
            for wu in wait_chain:
                per_timeout = timeout
                if wu == "commit":
                    per_timeout = min(per_timeout, _GOTO_COMMIT_MAX_MS)
                try:
                    await page.goto(url, wait_until=wu, timeout=per_timeout)
                    await self._close_extra_blank_pages(keep=page)
                    return page.url
                except Exception as exc:
                    last_exc = exc
                    if wu == "commit" and _goto_likely_ok(page.url or "", url, before_url):
                        self.logger.warning(
                            "goto commit timed out but URL looks navigated — continuing: %s",
                            (page.url or "")[:100],
                        )
                        try:
                            await page.wait_for_load_state("domcontentloaded", timeout=3000)
                        except Exception:
                            pass
                        return page.url
                    self.logger.warning(
                        f"goto attempt {attempt + 1}/{retries} wait_until={wu} failed: {str(exc)[:160]}"
                    )
            await _asyncio.sleep(0.3)
        if last_exc:
            raise last_exc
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

        # Find the new page — prefer same-site navigations over external tabs (e.g. ICP links)
        new_pages = [p for p in self.context.pages if p.url != url_before]
        if not new_pages:
            self.logger.info(f"New tab detected but URL still matches old page: {url_before}")
            return

        target = None
        for p in new_pages:
            if p.url != "about:blank" and not self._is_external_noise_url(p.url):
                target = p
                break
        if not target:
            for p in new_pages:
                if p.url != "about:blank":
                    target = p
                    break
        if not target:
            target = new_pages[0]
        if self._is_external_noise_url(target.url):
            self.logger.warning(
                f"Ignoring switch to external tab {target.url}; staying on {self.page.url}"
            )
            return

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
                    w: rect.width, h: rect.height,
                    text: (el.innerText || '').trim().slice(0, 100)};
        }""", selector)
        if not info.get("found"):
            raise RuntimeError(f"Element not found: {selector}")
        if (info.get("w") or 0) < 2 or (info.get("h") or 0) < 2:
            raise RuntimeError(
                f"Element '{selector}' has zero-size bounding box (not interactable)"
            )
        if info["x"] <= 1 and info["y"] <= 1:
            raise RuntimeError(
                f"Element '{selector}' resolved to viewport origin — likely hidden duplicate node"
            )
        await self.click_at(info["x"], info["y"])
        await self._maybe_switch_to_new_tab(n_pages, before_url)
        return info

    @staticmethod
    def _attach_class_hints_from_snapshot(
        elements: list[dict[str, Any]], snapshot_text: str
    ) -> None:
        """Parse [clickable \"label\" class=...] lines into element class_hint (site-agnostic)."""
        import re

        label_to_class: dict[str, str] = {}
        for line in (snapshot_text or "").split("\n"):
            if "clickable" not in line or "class=" not in line:
                continue
            patterns = (
                r'\[clickable\s+"([^"]*)"\s+class=([^\]]+)\]',
                r'\[clickable\s+"([^"]*)"[^\]]*class=([^\]]+)\]',
                r'\[clickable\s+class=([^\]]+)\]',
            )
            m = None
            for pat in patterns[:2]:
                m = re.search(pat, line, re.IGNORECASE)
                if m:
                    label_to_class[m.group(1).strip()] = m.group(2).strip()
                    break
            if not m:
                m = re.search(patterns[2], line, re.IGNORECASE)
                if m:
                    label_to_class[""] = m.group(1).strip()

        for e in elements:
            if e.get("class_hint"):
                continue
            label = (e.get("text") or "").strip()
            if label and label in label_to_class:
                e["class_hint"] = label_to_class[label]
            elif not label and "" in label_to_class:
                e["class_hint"] = label_to_class[""]

    @staticmethod
    def _is_footer_or_legal_text(el_text: str) -> bool:
        """Skip ICP / 备案 links when matching click_by_text."""
        t = (el_text or "").strip()
        if not t:
            return True
        if len(t) > 80 and ("备案" in t or "ICP" in t or "许可证" in t):
            return True
        markers = (
            "ICP备", "沪ICP", "公网安备", "营业执照", "增值电信", "医疗器械",
            "互联网药品", "违法不良信息", "举报中心", "有害信息举报", "网信算备",
            "个性化推荐算法", "自营经营者",
        )
        return any(m in t for m in markers)

    @staticmethod
    def _element_matches_class_intent(
        el: dict[str, Any],
        class_contains: str | None,
        intent: str | None,
    ) -> bool:
        hint = (el.get("class_hint") or "").lower()
        if not hint:
            return False
        if class_contains and class_contains.lower() in hint:
            return True
        if intent:
            tokens = _INTENT_CLASS_TOKENS.get(intent, ())
            if any(t in hint for t in tokens):
                return True
        return False

    async def click_by_text(
        self,
        text: str = "",
        *,
        class_contains: str | None = None,
        intent: str | None = None,
    ) -> dict[str, Any]:
        """Click an element from the last observe() cache (text and/or class/intent hints)."""
        page = self._ensure_page()
        n_pages = len(self.context.pages)
        before_url = page.url

        if not self._last_elements:
            raise RuntimeError(
                f"click_by_text('{text}'): no observe() snapshot cached. "
                "Call observe() first so the element list is available."
            )

        def _eligible(el: dict[str, Any]) -> bool:
            t = (el.get("text") or "").strip()
            if t and self._is_footer_or_legal_text(t):
                return False
            if not t and not (el.get("class_hint") or "").strip():
                return False
            return True

        matched = None
        text = (text or "").strip()

        if class_contains or intent:
            if intent == "comment" and not class_contains and not text:
                raise RuntimeError(
                    "intent=comment 容易误点链接/头像。请改用 browser_fill_text_ref："
                    "placeholder_contains='说点什么' 或 text 匹配快照 editable 的 placeholder，"
                    "不要点击 chat-wrapper。"
                )
            vw = getattr(self, "_last_viewport_w", 1280)
            vh = getattr(self, "_last_viewport_h", 800)
            candidates: list[tuple[int, int, float, float, dict[str, Any]]] = []
            for el in self._last_elements:
                if not _eligible(el):
                    continue
                if not self._element_matches_class_intent(el, class_contains, intent):
                    continue
                hint = (el.get("class_hint") or "").lower()
                if not _note_action_bar_only(intent, hint):
                    continue
                if "chat-wrapper" in hint and "engage" not in hint and not text:
                    continue
                rank = _intent_match_rank(el, intent, class_contains)
                if rank >= 100:
                    continue
                r = el.get("rect") or {}
                cx = r.get("x", 0) + r.get("w", 0) / 2
                cy = r.get("y", 0) + r.get("h", 0) / 2
                in_vp = (
                    0
                    if (0 <= cx < vw and 0 <= cy < vh and r.get("w", 0) > 2)
                    else 1
                )
                candidates.append((rank, in_vp, cy, cx, el))
            if candidates:
                candidates.sort(key=lambda t: (t[0], t[1], t[2], t[3]))
                matched = candidates[0][4]

        if not matched and text:
            for el in self._last_elements:
                el_text = (el.get("text") or "").strip()
                if not el_text or not _eligible(el):
                    continue
                if text == el_text:
                    matched = el
                    break

            if not matched:
                for el in self._last_elements:
                    el_text = (el.get("text") or "").strip()
                    if el_text and text in el_text and _eligible(el):
                        matched = el
                        break

            if not matched and len(text) >= 4:
                for el in self._last_elements:
                    el_text = (el.get("text") or "").strip()
                    if el_text and el_text in text and _eligible(el):
                        matched = el
                        break

        if not matched:
            hint = f"text={text!r}" if text else ""
            if class_contains:
                hint += f" class_contains={class_contains!r}"
            if intent:
                hint += f" intent={intent!r}"
            raise RuntimeError(
                f"No snapshot element matched ({hint.strip()}). "
                f"Searched {len(self._last_elements)} elements. "
                "Use observe first; for icon-only controls use intent or class_contains, "
                "or click the exact label in [clickable \"...\" class=...] lines."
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

    async def fill_by_text_ref(
        self,
        value: str,
        *,
        text: str = "",
        placeholder_contains: str = "",
        class_contains: str = "",
        element_index: int | None = None,
    ) -> dict[str, Any]:
        """Fill an input/textarea/contenteditable from last observe() cache."""
        if not self._last_elements:
            raise RuntimeError("fill_by_text_ref: call observe() first.")

        ph_sub = (placeholder_contains or "").strip()
        text_sub = (text or "").strip()
        cls_sub = (class_contains or "").strip().lower()
        matched = None

        if element_index is not None:
            for el in self._last_elements:
                if el.get("id") == element_index:
                    matched = el
                    break

        if not matched and cls_sub:
            for el in self._last_elements:
                ch = (el.get("class_hint") or "").lower()
                if cls_sub not in ch:
                    continue
                if ch == "active channel" or el.get("id") == 42:
                    continue
                if "content-edit" in ch or "content-input" in ch or "input-box" in ch:
                    matched = el
                    break
            if not matched:
                for el in self._last_elements:
                    ch = (el.get("class_hint") or "").lower()
                    if cls_sub in ch and "channel" not in ch and "side-bar" not in ch:
                        matched = el
                        break

        if not matched:
            for el in self._last_elements:
                tag = (el.get("tag") or "").upper()
                ph = (el.get("placeholder") or "") or ""
                el_text = (el.get("text") or "") or ""
                ch = (el.get("class_hint") or "").lower()
                if ph_sub and ph_sub not in ph and ph_sub not in el_text:
                    if not ("说" in ph_sub and ("content-edit" in ch or "input-box" in ch)):
                        continue
                if text_sub and text_sub not in el_text and text_sub not in ph:
                    continue
                if not ph_sub and not text_sub and not cls_sub:
                    continue
                if ph_sub or text_sub:
                    if tag not in ("INPUT", "TEXTAREA") and not ph and not el_text:
                        if "content-edit" not in ch and "input-box" not in ch:
                            continue
                matched = el
                break

        if not matched:
            for el in self._last_elements:
                ch = (el.get("class_hint") or "").lower()
                ph = (el.get("placeholder") or "") or ""
                el_text = (el.get("text") or "") or ""
                if ph_sub and (ph_sub in ph or ph_sub in el_text):
                    matched = el
                    break
                if "content-edit" in ch or "content-input" in ch:
                    if ph_sub or "说" in el_text or "评论" in el_text or not ph_sub:
                        matched = el
                        break

        if not matched:
            raise RuntimeError(
                f"fill_by_text_ref: no field matched placeholder_contains={ph_sub!r} "
                f"class_contains={class_contains!r} element_index={element_index!r}. "
                "Use observe; try class_contains=content-edit or element_index=# from list."
            )

        selector = matched.get("selector")
        if selector and selector.lstrip().startswith("#") and len(selector) > 1:
            sid = selector[1:]
            if sid in ("all", "app", "root") or (sid.isalpha() and len(sid) < 5):
                selector = None
        if not selector and matched.get("id") is not None:
            selector = f'[data-sr-id="{matched["id"]}"]'
        if not selector:
            raise RuntimeError("fill_by_text_ref: matched element has no selector (re-observe).")

        info = await self.fill_editable_selector(selector, value)
        return {
            "selector": selector,
            "target_selector": info.get("target_selector"),
            "filled_length": len(value),
            "placeholder": matched.get("placeholder"),
            "element_index": matched.get("id"),
        }

    async def _insert_text_at_focus(self, text: str) -> None:
        cdp = await self._get_cdp()
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2})
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2})
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace"})
        await cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace"})
        await cdp.send("Input.insertText", {"text": text})

    async def fill_editable_selector(self, selector: str, text: str) -> dict[str, Any]:
        """Fill input/textarea/contenteditable; resolves nested editors (SPA comment boxes)."""
        page = self._ensure_page()
        info = await page.evaluate(_RESOLVE_EDITABLE_JS, selector)
        if not info.get("found"):
            raise RuntimeError(
                f"fill_editable_selector: no editable target for {selector!r} "
                f"({info.get('reason', 'not found')})"
            )
        if (info.get("w") or 0) < 2 or (info.get("h") or 0) < 2:
            raise RuntimeError(f"fill_editable_selector: zero-size target for {selector!r}")

        await self.click_at(info["x"], info["y"])
        await page.evaluate(
            """(sel) => {
              const el = document.querySelector(sel);
              if (el) { el.focus(); }
            }""",
            info.get("target_selector") or selector,
        )
        await self._insert_text_at_focus(text)
        return info

    async def fill_cdp(self, locator: Any, text: str) -> None:
        """Fill via CDP insertText after CDP click (bypasses overlay hit-testing)."""
        page = self._ensure_page()
        selector = await locator.evaluate("""el => {
          if (el.id) return '#' + CSS.escape(el.id);
          var sid = el.getAttribute('data-sr-id');
          if (sid) return '[data-sr-id="' + sid + '"]';
          return null;
        }""")
        if selector:
            await self.fill_editable_selector(selector, text)
            return
        await locator.evaluate("el => el.scrollIntoView({block: 'center'})")
        box = await locator.bounding_box()
        if box:
            await self.click_at(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await self._insert_text_at_focus(text)

    # -- End CDP helpers ---------------------------------------------------------

    async def fill(self, selector: str, text: str, timeout_ms: int | None = None) -> None:
        page = self._ensure_page()
        locator = page.locator(selector).first
        timeout = timeout_ms or self.config.default_timeout_ms
        try:
            is_ce = await locator.evaluate(
                "el => el.contentEditable === 'true' || el.isContentEditable"
            )
        except Exception:
            is_ce = False
        try:
            has_child = await locator.evaluate(
                """el => !!el.querySelector('textarea,input,[contenteditable="true"],[contenteditable=""]')"""
            )
        except Exception:
            has_child = False
        if is_ce or has_child:
            await self.fill_editable_selector(selector, text)
            return
        try:
            await locator.fill(text, timeout=timeout)
        except Exception as exc:
            err = str(exc).lower()
            if "not an <input>" in err or "contenteditable" in err or "not editable" in err:
                await self.fill_editable_selector(selector, text)
                return
            if "not visible" not in err and "timeout" not in err:
                raise
            self.logger.info(
                f"fill() failed for {selector} ({str(exc)[:120]}), trying editable resolver"
            )
            await self.fill_editable_selector(selector, text)

    async def fill_via_cdp_selector(self, selector: str, text: str) -> None:
        """Fill when Playwright fill fails visibility checks."""
        await self.fill_editable_selector(selector, text)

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

    @staticmethod
    def _build_planner_snapshot_text(
        full_snapshot: str,
        elements: list[dict[str, Any]],
        *,
        max_chars: int,
        vh: float,
    ) -> str:
        """Prefer viewport-relevant lines + tail (inputs/actions), not only doc-order prefix."""
        lines = (full_snapshot or "").split("\n")
        if not lines:
            return ""

        priority: list[str] = []
        seen: set[str] = set()

        def add(line: str) -> None:
            s = line.strip()
            if not s or s in seen:
                return
            seen.add(s)
            priority.append(s)

        action_markers = (
            "engage", "interact", "like-wrapper", "collect-wrapper", "chat-wrapper",
            "comment", "editable", "placeholder=", "发送", "submit",
        )
        skip_markers = (
            "ICP备", "备案", "营业执照", "增值电信", "医疗器械", "互联网药品",
            "违法不良", "举报中心", "有害信息", "网信算备", "个性化推荐算法",
        )

        for e in elements[: min(120, len(elements))]:
            r = e.get("rect") or {}
            cy = r.get("y", 0) + r.get("h", 0) / 2
            if cy < 0 or cy > vh:
                continue
            t = (e.get("text") or "").strip()
            ph = (e.get("placeholder") or "").strip()
            ch = (e.get("class_hint") or "").strip()
            if any(m in t for m in skip_markers):
                continue
            if t or ph or ch:
                parts = [f"[el #{e.get('id', '?')}]"]
                if t:
                    parts.append(f'text="{t[:60]}"')
                if ph:
                    parts.append(f'placeholder="{ph[:40]}"')
                if ch:
                    parts.append(f"class={ch[:70]}")
                add(" ".join(parts))

        for e in elements:
            ch = (e.get("class_hint") or "").lower()
            if not any(h in ch for h in _PRIMARY_ACTION_BAR_HINTS):
                continue
            if "card-bottom" in ch:
                continue
            t = (e.get("text") or "").strip()
            ph = (e.get("placeholder") or "").strip()
            parts = [f"[primary-action #{e.get('id', '?')}]"]
            if t:
                parts.append(f'text="{t[:40]}"')
            if ph:
                parts.append(f'placeholder="{ph[:40]}"')
            parts.append(f"class={ch[:80]}")
            add(" ".join(parts))

        for line in lines:
            if any(m in line for m in skip_markers):
                continue
            low = line.lower()
            if any(m in low for m in action_markers):
                add(line)

        for line in lines[-80:]:
            if any(m in line for m in skip_markers):
                continue
            add(line)

        for line in lines:
            if any(m in line for m in skip_markers):
                continue
            add(line)

        out: list[str] = []
        total = 0
        for line in priority:
            if total + len(line) + 1 > max_chars:
                break
            out.append(line)
            total += len(line) + 1
        if not out:
            return full_snapshot[:max_chars]
        return "\n".join(out)

    @staticmethod
    def snapshot_trace_lines(snapshot: dict[str, Any] | None, limit: int = 6) -> list[str]:
        """Short lines for ReAct trace after observe."""
        if not snapshot:
            return []
        lines: list[str] = []
        for e in (snapshot.get("interactive_elements") or [])[:limit]:
            t = (e.get("text") or e.get("placeholder") or "")[:35]
            ch = (e.get("class_hint") or "")[:45]
            if t or ch:
                lines.append(f"#{e.get('index')} {t or '(icon)'} class={ch}".strip())
        st = snapshot.get("snapshot_text") or ""
        for raw in st.split("\n"):
            if not any(
                k in raw.lower()
                for k in ("engage", "editable", "collect-wrapper", "chat-wrapper", "placeholder=")
            ):
                continue
            if "ICP" in raw or "备案" in raw:
                continue
            lines.append(raw.strip()[:100])
            if len(lines) >= limit + 4:
                break
        return lines[: limit + 4]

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
        vp = await page.evaluate("() => ({w: innerWidth, h: innerHeight})")
        vw, vh = vp.get("w", 1280), vp.get("h", 800)
        self._last_viewport_w = int(vw)
        self._last_viewport_h = int(vh)

        def _vp_score(e: dict[str, Any]) -> tuple[int, float, float]:
            r = e.get("rect") or {}
            x, y, w, h = r.get("x", 0), r.get("y", 0), r.get("w", 0), r.get("h", 0)
            cx, cy = x + w / 2, y + h / 2
            in_vp = 0 if (0 <= cx < vw and 0 <= cy < vh and w > 2 and h > 2) else 1
            return (in_vp, cy, cx)

        elements = sorted(elements, key=_vp_score)
        self._attach_class_hints_from_snapshot(elements, snapshot_text)
        self._last_elements = elements
        self._last_snapshot_text = snapshot_text

        planner_text = self._build_planner_snapshot_text(
            snapshot_text, elements, max_chars=max(max_text_chars, 4000), vh=vh
        )
        body_text = planner_text[:max_text_chars] if max_text_chars < len(planner_text) else planner_text

        interactive_elements = []
        for e in elements[:max_elements]:
            r = e.get("rect") or {}
            interactive_elements.append({
                "index": e.get("id", 0),
                "tag": (e.get("tag") or "").lower(),
                "text": (e.get("text") or "")[:80],
                "role": e.get("role"),
                "selector": e.get("selector"),
                "aria_label": e.get("aria_label"),
                "placeholder": e.get("placeholder"),
                "class_hint": (e.get("class_hint") or "")[:80],
                "title": None,
                "disabled": False,
                "href": e.get("href", ""),
                "visible": True,
                "rect": r,
                "y_band": _y_band(r, vh),
            })

        # Surface primary action-bar controls even if viewport sort pushed them down the list.
        primary_ids = {
            e.get("id")
            for e in elements
            if any(h in (e.get("class_hint") or "").lower() for h in _PRIMARY_ACTION_BAR_HINTS)
            and "card-bottom" not in (e.get("class_hint") or "").lower()
        }
        existing = {x["index"] for x in interactive_elements}
        for e in elements:
            if e.get("id") not in primary_ids or e.get("id") in existing:
                continue
            r = e.get("rect") or {}
            interactive_elements.append({
                "index": e.get("id", 0),
                "tag": (e.get("tag") or "").lower(),
                "text": (e.get("text") or "")[:80],
                "role": e.get("role"),
                "aria_label": e.get("aria_label"),
                "placeholder": e.get("placeholder"),
                "selector": e.get("selector"),
                "class_hint": (e.get("class_hint") or "")[:80],
                "title": None,
                "disabled": False,
                "href": e.get("href", ""),
                "visible": True,
                "rect": r,
                "y_band": _y_band(r, vh),
            })
            existing.add(e.get("id"))
            if len(interactive_elements) >= max_elements + 15:
                break

        return {
            "url": page.url,
            "title": await page.title(),
            "snapshot_text": planner_text,
            "snapshot_text_full": snapshot_text,
            "elements": elements,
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
