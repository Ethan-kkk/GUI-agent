"""WeChat / Weixin application profile for desktop automation.

Domain knowledge only.  DesktopTool stays generic; this module discovers the
client, ranks windows, and opens/focuses the main chat window.

Stage-3 measured fact (2026-07-16, Weixin Qt build):
- Main chat window class is often ``Qt51514QWindowIcon`` with title ``微信``.
- Its UIA tree is nearly empty (~3 nodes: window + Weixin pane + MMUIRenderSubWindow).
- Login/entry shells (``mmui::LoginWindow``) have *more* named buttons, but launching
  a second instance while already logged in may only surface that login shell.
- Therefore: prefer attaching the largest non-login main window; never treat a
  login shell as proof that the main UI is automatable via UIA.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

# Common install locations for both classic WeChat and the newer Weixin client.
DEFAULT_WECHAT_CANDIDATES = (
    Path(r"C:\Program Files\Tencent\Weixin\Weixin.exe"),
    Path(r"C:\Program Files (x86)\Tencent\Weixin\Weixin.exe"),
    Path(r"C:\Program Files\Tencent\WeChat\WeChat.exe"),
    Path(r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe"),
)

_WECHAT_TITLE_RE = re.compile(
    r"微信|WeChat|Weixin|Weixin\.exe|微信\s*\(",
    re.IGNORECASE,
)
_LOGIN_HINT_RE = re.compile(r"登录|掃碼|扫码|Login|二维码|QR", re.IGNORECASE)
_REJECT_TITLE_RE = re.compile(
    r"企业微信|WXWork|WeCom|WeChat\s*DevTools|微信开发者工具|WeixinOpenSDK",
    re.IGNORECASE,
)
_LOGIN_CLASS_RE = re.compile(r"LoginWindow|Login", re.IGNORECASE)
_TRAY_CLASS_RE = re.compile(r"TrayIcon|ToolSaveBits|IME|MSCTFIME", re.IGNORECASE)

WINDOW_NAME_RE = r"微信|WeChat|Weixin"


def discover_wechat_exe(extra_paths: tuple[Path, ...] = ()) -> Path | None:
    """Return the best available WeChat/Weixin executable, or None."""
    candidates: list[Path] = []
    candidates.extend(extra_paths)
    candidates.extend(DEFAULT_WECHAT_CANDIDATES)

    local = os.environ.get("LOCALAPPDATA") or ""
    if local:
        candidates.extend(
            [
                Path(local) / "Tencent" / "WeChat" / "WeChat.exe",
                Path(local) / "Programs" / "Tencent" / "Weixin" / "Weixin.exe",
            ]
        )

    best: Path | None = None
    for path in candidates:
        try:
            if path.is_file():
                if best is None or path.stat().st_mtime > best.stat().st_mtime:
                    best = path
        except OSError:
            continue
    return best


def is_wechat_main_title(title: str | None) -> bool:
    name = (title or "").strip()
    if not name:
        return False
    if _REJECT_TITLE_RE.search(name):
        return False
    return bool(_WECHAT_TITLE_RE.search(name))


def is_wechat_login_title(title: str | None) -> bool:
    name = (title or "").strip()
    if not name:
        return False
    if not is_wechat_main_title(name) and not _LOGIN_HINT_RE.search(name):
        return False
    return bool(_LOGIN_HINT_RE.search(name))


def is_wechat_login_shell(*, title: str | None = None, class_name: str | None = None) -> bool:
    """True for QR/login/entry shells that are not the main chat UI."""
    cls = (class_name or "").strip()
    if _LOGIN_CLASS_RE.search(cls):
        return True
    return is_wechat_login_title(title)


def wechat_window_score(name: str) -> int | None:
    """Title-only rank (DesktopTool._score_fn compatible). Prefer richer scorer."""
    return score_wechat_window(name=name)


def score_wechat_window(
    *,
    name: str | None = None,
    class_name: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> int | None:
    """Rank WeChat-like windows. Higher is better. None = reject.

    Prefers the large main chat shell over login QR popups and tiny tool windows.
    """
    title = (name or "").strip()
    cls = (class_name or "").strip()
    if _REJECT_TITLE_RE.search(title):
        return None
    if _TRAY_CLASS_RE.search(cls) and not title:
        return None
    if not title and not _WECHAT_TITLE_RE.search(cls):
        # Need at least a WeChat-ish title for top-level shells we care about.
        if "Qt" not in cls and "mmui" not in cls.lower():
            return None
    if title and not _WECHAT_TITLE_RE.search(title) and not _LOGIN_HINT_RE.search(title):
        return None
    if not title and "Qt" in cls:
        # Untitled Qt tool windows — skip unless clearly main (handled by size below).
        return None

    score = 10
    if title in {"微信", "WeChat", "Weixin"}:
        score += 30
    if title and (_WECHAT_TITLE_RE.search(title)):
        score += 10
    if is_wechat_login_shell(title=title, class_name=cls):
        score -= 80  # strongly prefer already-open main UI over second-instance login shell
    if cls.startswith("Qt") and "Icon" in cls and not is_wechat_login_shell(title=title, class_name=cls):
        score += 25  # measured main shell: Qt51514QWindowIcon
    if "mmui::" in cls and not is_wechat_login_shell(title=title, class_name=cls):
        score += 10
    if _LOGIN_HINT_RE.search(title or ""):
        score -= 25
    if len(title) <= 12:
        score += 5

    # Prefer real chat geometry over tiny login cards.
    w = int(width or 0)
    h = int(height or 0)
    area = w * h
    if area >= 600_000:
        score += 40
    elif area >= 300_000:
        score += 25
    elif area >= 100_000:
        score += 10
    elif 0 < area < 50_000:
        score -= 20
    return score


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    try:
        import win32gui

        left, top, right, bottom = win32gui.GetWindowRect(int(hwnd))
        return int(left), int(top), int(right), int(bottom)
    except Exception:
        return None


def _restore_window(hwnd: int) -> dict[str, Any]:
    """Show/restore a WeChat window that may be tray-hidden (IsWindowVisible=0)."""
    import win32con
    import win32gui

    info: dict[str, Any] = {"hwnd": int(hwnd)}
    try:
        info["visible_before"] = bool(win32gui.IsWindowVisible(int(hwnd)))
        info["iconic_before"] = bool(win32gui.IsIconic(int(hwnd)))
    except Exception as exc:
        info["status_before_error"] = str(exc)

    try:
        win32gui.ShowWindow(int(hwnd), win32con.SW_RESTORE)
    except Exception as exc:
        info["restore_error"] = str(exc)
    try:
        win32gui.ShowWindow(int(hwnd), win32con.SW_SHOW)
    except Exception as exc:
        info["show_error"] = str(exc)
    try:
        win32gui.BringWindowToTop(int(hwnd))
    except Exception:
        pass
    time.sleep(0.25)

    try:
        info["visible"] = bool(win32gui.IsWindowVisible(int(hwnd)))
        info["iconic"] = bool(win32gui.IsIconic(int(hwnd)))
        info["rect"] = list(win32gui.GetWindowRect(int(hwnd)))
    except Exception as exc:
        info["status_error"] = str(exc)
    return info


def list_wechat_windows(desktop: Any | None = None) -> list[dict[str, Any]]:
    """List and rank WeChat/Weixin top-level windows with class + geometry.

    Includes tray-hidden main shells (``IsWindowVisible=0``). Generic
    ``DesktopTool.list_top_windows`` is visible-only; WeChat often hides there.
    """
    from manual_agent.desktop_tool import enum_top_windows

    # Prefer visible windows, but always also enumerate hidden WeChat shells.
    # Hidden main window is common after close-to-tray.
    visible = enum_top_windows(name_re=WINDOW_NAME_RE, visible_only=True)
    hidden = enum_top_windows(name_re=WINDOW_NAME_RE, visible_only=False)
    by_hwnd: dict[int, dict[str, Any]] = {}
    for item in visible + hidden:
        hwnd = int(item.get("handle") or 0)
        if hwnd:
            by_hwnd[hwnd] = item
    windows = list(by_hwnd.values())

    ranked: list[tuple[int, dict[str, Any]]] = []
    for item in windows:
        hwnd = int(item.get("handle") or 0)
        rect = _window_rect(hwnd)
        width = height = None
        if rect:
            width = max(0, rect[2] - rect[0])
            height = max(0, rect[3] - rect[1])
        score = score_wechat_window(
            name=str(item.get("name") or ""),
            class_name=str(item.get("class_name") or ""),
            width=width,
            height=height,
        )
        if score is None:
            continue
        enriched = dict(item)
        enriched["width"] = width
        enriched["height"] = height
        enriched["score"] = score
        enriched["likely_login"] = is_wechat_login_shell(
            title=str(item.get("name") or ""),
            class_name=str(item.get("class_name") or ""),
        )
        try:
            import win32gui

            enriched["visible"] = bool(win32gui.IsWindowVisible(hwnd)) if hwnd else None
        except Exception:
            enriched["visible"] = None
        ranked.append((score, enriched))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in ranked]


def _attach_hwnd(desktop: Any, hwnd: int) -> dict[str, Any]:
    import uiautomation as auto

    restore_info = _restore_window(int(hwnd))
    ctrl = auto.ControlFromHandle(int(hwnd))
    if ctrl is None:
        raise RuntimeError(f"ControlFromHandle failed for hwnd={hwnd}")
    desktop._set_window(ctrl)
    desktop._focus_window(ctrl)
    title = str(getattr(ctrl, "Name", "") or "")
    class_name = str(getattr(ctrl, "ClassName", "") or "")
    return {
        "window_name": title,
        "class_name": class_name,
        "hwnd": int(hwnd),
        "likely_login": is_wechat_login_shell(title=title, class_name=class_name),
        "restore": restore_info,
    }


def attach_wechat(desktop: Any, *, timeout_s: float = 3.0) -> dict[str, Any]:
    """Attach the best-scoring existing WeChat window (prefer main over login)."""
    deadline = time.time() + max(timeout_s, 0.0)
    last: list[dict[str, Any]] = []
    while True:
        last = list_wechat_windows(desktop)
        if last:
            best = last[0]
            info = _attach_hwnd(desktop, int(best["handle"]))
            info["candidates"] = last
            info["score"] = best.get("score")
            info["width"] = best.get("width")
            info["height"] = best.get("height")
            return info
        if time.time() >= deadline:
            break
        time.sleep(0.25)
    raise RuntimeError(f"WeChat window not found (name_re={WINDOW_NAME_RE!r}); candidates={last}")


def open_wechat(
    desktop: Any,
    *,
    path: str | Path | None = None,
    attach_existing: bool = True,
    wait_s: float = 3.0,
    allow_launch: bool = True,
) -> dict[str, Any]:
    """Attach to a running WeChat window, optionally launching the client.

    Important: if a main session is already open, a second launch often only
    creates a login shell and does **not** mean the user is logged out.  When
    ``attach_existing`` is true we therefore prefer an existing large main
    window and skip launch entirely.
    """
    exe = Path(path) if path else discover_wechat_exe()

    if attach_existing:
        existing = list_wechat_windows(desktop)
        main_existing = [w for w in existing if not w.get("likely_login")]
        if main_existing or existing:
            info = attach_wechat(desktop, timeout_s=2.0)
            return {
                "attached": True,
                "launched": False,
                "path": str(exe) if exe else None,
                "window_name": info.get("window_name"),
                "class_name": info.get("class_name"),
                "hwnd": info.get("hwnd"),
                "likely_login": bool(info.get("likely_login")),
                "score": info.get("score"),
                "width": info.get("width"),
                "height": info.get("height"),
                "candidates": info.get("candidates") or existing,
                "skipped_launch_reason": (
                    "main_window_already_present"
                    if main_existing
                    else "wechat_window_already_present"
                ),
            }

    if not allow_launch:
        raise RuntimeError("No WeChat window to attach and allow_launch=False")

    if exe is None:
        raise FileNotFoundError(
            "WeChat/Weixin executable not found. Pass path=... or install WeChat."
        )

    # Launch, then re-rank all windows so a pre-existing main UI still wins
    # over a newly spawned login shell.
    desktop.open_app(
        exe,
        window_name_re=WINDOW_NAME_RE,
        wait_s=wait_s,
        attach_existing=False,
        _score_fn=wechat_window_score,
    )
    time.sleep(0.3)
    info = attach_wechat(desktop, timeout_s=max(wait_s, 3.0))
    return {
        "attached": False,
        "launched": True,
        "path": str(exe),
        "window_name": info.get("window_name"),
        "class_name": info.get("class_name"),
        "hwnd": info.get("hwnd"),
        "likely_login": bool(info.get("likely_login")),
        "score": info.get("score"),
        "width": info.get("width"),
        "height": info.get("height"),
        "candidates": info.get("candidates") or list_wechat_windows(desktop),
    }


def focus_wechat(desktop: Any, *, timeout_s: float = 3.0) -> dict[str, Any]:
    """Focus the best-scoring WeChat window (main preferred)."""
    return attach_wechat(desktop, timeout_s=timeout_s)
