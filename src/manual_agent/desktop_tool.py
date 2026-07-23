"""Windows desktop automation via UI Automation (UIA).

Mirrors BrowserTool's role for native apps: open window, observe control tree,
click / type / press, screenshot.  Generic UIA primitives only — no
app-specific domain knowledge lives here.  App profiles (e.g. WPS) are
imported from ``manual_agent.wps_app`` and passed at call time.

Note: GetRootControl().GetChildren() can hang; window discovery uses win32gui.EnumWindows.
"""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


# Control types we treat as interactive for observe().
_INTERACTIVE_TYPES = {
    "Button",
    "Edit",
    "Document",
    "MenuItem",
    "MenuBar",
    "Menu",
    "TabItem",
    "CheckBox",
    "RadioButton",
    "ComboBox",
    "ListItem",
    "Hyperlink",
    "SplitButton",
    "ToolBar",
    "TreeItem",
    "DataItem",
    "Text",
}


@dataclass
class DesktopToolConfig:
    """Config for desktop automation."""

    default_app_path: str | Path | None = None
    window_name_re: str | None = None  # regex matched against window Name
    window_class_name: str | None = None
    search_depth: int = 14
    observe_max_depth: int = 12
    observe_max_controls: int = 2000
    action_retry: int = 3
    action_retry_interval_s: float = 0.4
    after_launch_wait_s: float = 3.0
    screenshot_dir: Path = field(default_factory=lambda: Path("logs/screenshots"))


def parse_uia_selector(selector: str) -> dict[str, str]:
    """Parse 'Name=保存,ControlType=Button,AutomationId=x' into a dict.

    Also accepts bare text as Name=...
    """
    raw = (selector or "").strip()
    if not raw:
        return {}
    if "=" not in raw:
        return {"Name": raw}
    result: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def enum_top_windows(
    *,
    name_re: str | None = None,
    class_name: str | None = None,
    visible_only: bool = True,
) -> list[dict[str, Any]]:
    """Enumerate top-level windows via win32gui (does not hang like UIA root walk)."""
    import win32gui

    pattern = re.compile(name_re) if name_re else None
    result: list[dict[str, Any]] = []

    def _cb(hwnd: int, _: Any) -> bool:
        if visible_only and not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            title = win32gui.GetWindowText(hwnd) or ""
            cls = win32gui.GetClassName(hwnd) or ""
        except Exception:
            return True
        if not title and not class_name:
            return True
        if class_name and cls != class_name:
            return True
        if pattern and not pattern.search(title):
            return True
        result.append({"handle": int(hwnd), "name": title, "class_name": cls})
        return True

    win32gui.EnumWindows(_cb, None)
    return result


class DesktopTool:
    """Generic UIA wrapper for Windows desktop apps."""

    def __init__(self, config: DesktopToolConfig | None = None) -> None:
        self.config = config or DesktopToolConfig()
        self._window: Any = None
        self._hwnd: int | None = None
        self._process: subprocess.Popen[Any] | None = None
        self._last_controls: list[dict[str, Any]] = []
        self._last_snapshot_text: str = ""
        from manual_agent.logger import setup_logger

        self.logger = setup_logger(__name__)

    def start(self) -> None:
        """No-op reserved for parity with BrowserTool; UIA needs no session."""
        return

    def close(self, kill_app: bool = False) -> None:
        if kill_app and self._process and self._process.poll() is None:
            self._process.terminate()
        self._process = None
        self._window = None
        self._hwnd = None

    def kill_processes(self, names: list[str] | tuple[str, ...]) -> dict[str, Any]:
        """Terminate named local processes, then clear any attached window state."""
        killed: list[str] = []
        errors: list[str] = []
        for name in names:
            proc = str(name).strip()
            if not proc:
                continue
            try:
                result = subprocess.run(
                    ["taskkill", "/F", "/IM", proc, "/T"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if result.returncode == 0:
                    killed.append(proc)
                else:
                    msg = (result.stderr or result.stdout or "").strip()
                    # taskkill returns non-zero when the process is absent; that is fine
                    # for a preflight cleanup step.
                    if "not found" in msg.lower() or "没有找到" in msg or "找不到" in msg:
                        continue
                    errors.append(f"{proc}: {msg}")
            except Exception as exc:
                errors.append(f"{proc}: {exc}")
        self._process = None
        self._window = None
        self._hwnd = None
        time.sleep(0.5)
        return {"killed": killed, "errors": errors}

    def __enter__(self) -> DesktopTool:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def open_app(
        self,
        path: str | Path | None = None,
        *,
        args: list[str] | None = None,
        window_name_re: str | None = None,
        window_class_name: str | None = None,
        wait_s: float | None = None,
        attach_existing: bool = True,
        _score_fn: Callable[[str], int | None] | None = None,
    ) -> dict[str, Any]:
        """Launch an app (or attach if already open) and focus its main window."""
        app_path = Path(path or self.config.default_app_path or "")
        if not app_path or not str(app_path):
            raise ValueError("open_app requires path or config.default_app_path")
        if not app_path.is_file():
            raise FileNotFoundError(f"App not found: {app_path}")

        name_re = window_name_re or self.config.window_name_re
        class_name = window_class_name or self.config.window_class_name
        wait = self.config.after_launch_wait_s if wait_s is None else wait_s

        if attach_existing:
            existing = self.find_window(
                name_re=name_re,
                class_name=class_name,
                timeout_s=0.5,
                _score_fn=_score_fn,
            )
            if existing is not None:
                self._set_window(existing)
                self._focus_window(existing)
                return {
                    "attached": True,
                    "launched": False,
                    "path": str(app_path),
                    "window_name": existing.Name,
                    "class_name": existing.ClassName,
                }

        cmd = [str(app_path), *(args or [])]
        self.logger.info("Launching: %s", cmd)
        self._process = subprocess.Popen(cmd)  # noqa: S603
        time.sleep(wait)
        window = self.find_window(
            name_re=name_re,
            class_name=class_name,
            timeout_s=max(wait, 8.0),
            _score_fn=_score_fn,
        )
        if window is None:
            raise RuntimeError(
                f"App launched but window not found (name_re={name_re!r}, class={class_name!r})"
            )
        self._set_window(window)
        self._focus_window(window)
        return {
            "attached": False,
            "launched": True,
            "path": str(app_path),
            "pid": self._process.pid if self._process else None,
            "window_name": window.Name,
            "class_name": window.ClassName,
        }

    def find_window(
        self,
        *,
        name_re: str | None = None,
        class_name: str | None = None,
        timeout_s: float = 5.0,
        _score_fn: Callable[[str], int | None] | None = None,
    ) -> Any | None:
        """Find a top-level window via win32 enum, return UIA Control.

        When *_score_fn* is given, each candidate title is scored; the
        highest-scoring window is tried first.  ``None`` returned by
        *score_fn* rejects the candidate entirely.
        """
        import uiautomation as auto

        deadline = time.time() + max(timeout_s, 0.0)
        while True:
            matches = enum_top_windows(name_re=name_re, class_name=class_name)
            if _score_fn is not None:
                ranked: list[tuple[int, dict[str, Any]]] = []
                for item in matches:
                    score = _score_fn(str(item.get("name") or ""))
                    if score is None:
                        continue
                    ranked.append((score, item))
                ranked.sort(key=lambda x: x[0], reverse=True)
                ordered = [item for _, item in ranked]
            else:
                ordered = matches
            for item in ordered:
                hwnd = int(item["handle"])
                try:
                    ctrl = auto.ControlFromHandle(hwnd)
                    if ctrl is not None:
                        return ctrl
                except Exception as exc:
                    self.logger.debug("ControlFromHandle(%s) failed: %s", hwnd, exc)
                    continue
            if time.time() >= deadline:
                return None
            time.sleep(0.25)

    def attach_window(
        self,
        *,
        name_re: str | None = None,
        class_name: str | None = None,
        timeout_s: float = 5.0,
        _score_fn: Callable[[str], int | None] | None = None,
    ) -> dict[str, Any]:
        window = self.find_window(
            name_re=name_re,
            class_name=class_name,
            timeout_s=timeout_s,
            _score_fn=_score_fn,
        )
        if window is None:
            raise RuntimeError(f"Window not found name_re={name_re!r} class={class_name!r}")
        self._set_window(window)
        self._focus_window(window)
        return {
            "window_name": window.Name,
            "class_name": window.ClassName,
        }

    def _set_window(self, window: Any) -> None:
        self._window = window
        try:
            self._hwnd = int(getattr(window, "NativeWindowHandle", 0) or 0) or None
        except Exception:
            self._hwnd = None

    def _focus_window(self, window: Any) -> None:
        try:
            if hasattr(window, "SetActive"):
                window.SetActive()
            elif hasattr(window, "SetFocus"):
                window.SetFocus()
        except Exception as exc:
            self.logger.warning("SetActive/SetFocus failed: %s", exc)
        try:
            handle = getattr(window, "NativeWindowHandle", 0) or 0
            if handle:
                import win32con
                import win32gui

                if win32gui.IsIconic(handle):
                    win32gui.ShowWindow(handle, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(handle)
        except Exception as exc:
            self.logger.warning("Foreground window failed: %s", exc)

    def _ensure_window(self) -> Any:
        if self._window is None:
            raise RuntimeError("No desktop window attached. Call open_app first.")
        return self._window

    def observe(
        self,
        *,
        max_depth: int | None = None,
        max_controls: int | None = None,
        interactive_only: bool = True,
    ) -> dict[str, Any]:
        """Walk UIA tree under the active window; return planner-friendly snapshot."""
        window = self._ensure_window()
        max_d = max_depth if max_depth is not None else self.config.observe_max_depth
        max_n = max_controls if max_controls is not None else self.config.observe_max_controls

        controls: list[dict[str, Any]] = []
        lines: list[str] = []
        counter = 0

        def walk(ctrl: Any, depth: int) -> None:
            nonlocal counter
            if depth > max_d or counter >= max_n:
                return
            try:
                name = (ctrl.Name or "").strip()
                ctype = ""
                try:
                    ctype = str(ctrl.ControlTypeName or "")
                except Exception:
                    ctype = ""
                auto_id = ""
                try:
                    auto_id = str(ctrl.AutomationId or "")
                except Exception:
                    auto_id = ""
                class_name = ""
                try:
                    class_name = str(ctrl.ClassName or "")
                except Exception:
                    class_name = ""
                rect = None
                try:
                    r = ctrl.BoundingRectangle
                    if r:
                        rect = {
                            "left": int(r.left),
                            "top": int(r.top),
                            "right": int(r.right),
                            "bottom": int(r.bottom),
                            "w": int(r.right - r.left),
                            "h": int(r.bottom - r.top),
                        }
                except Exception:
                    rect = None

                is_interactive = any(t in ctype for t in _INTERACTIVE_TYPES)
                if not interactive_only or is_interactive or depth == 0 or name:
                    idx = counter
                    counter += 1
                    selector_parts = []
                    if name:
                        selector_parts.append(f"Name={name}")
                    if ctype:
                        selector_parts.append(f"ControlType={ctype.replace('Control', '')}")
                    if auto_id:
                        selector_parts.append(f"AutomationId={auto_id}")
                    selector = ",".join(selector_parts) if selector_parts else f"index={idx}"
                    item = {
                        "index": idx,
                        "name": name,
                        "control_type": ctype,
                        "automation_id": auto_id,
                        "class_name": class_name,
                        "selector": selector,
                        "rect": rect,
                        "depth": depth,
                    }
                    controls.append(item)
                    indent = "  " * depth
                    label = name or "(no name)"
                    lines.append(f"{indent}[{idx}] {ctype or 'Control'} {label!r} {selector}")
            except Exception:
                pass

            if depth >= max_d or counter >= max_n:
                return
            try:
                children = ctrl.GetChildren()
            except Exception:
                children = []
            for child in children:
                if counter >= max_n:
                    break
                walk(child, depth + 1)

        walk(window, 0)
        snapshot_text = "\n".join(lines)
        self._last_controls = controls
        self._last_snapshot_text = snapshot_text
        return {
            "target": "desktop",
            "window_name": getattr(window, "Name", None),
            "class_name": getattr(window, "ClassName", None),
            "snapshot_text": snapshot_text[:8000],
            "snapshot_text_full": snapshot_text,
            "controls": controls,
            "interactive_elements": [
                {
                    "index": c["index"],
                    "name": c["name"],
                    "control_type": c["control_type"],
                    "selector": c["selector"],
                    "automation_id": c["automation_id"],
                    "rect": c["rect"],
                }
                for c in controls
                if c.get("name") or c.get("automation_id")
            ][:80],
            "control_count": len(controls),
        }

    def dump_tree(
        self,
        path: str | Path | None = None,
        *,
        max_depth: int = 12,
        max_controls: int = 2000,
    ) -> Path:
        """Write a full-ish control tree dump for manual analysis."""
        snap = self.observe(
            max_depth=max_depth,
            max_controls=max_controls,
            interactive_only=False,
        )
        out = Path(path) if path else Path("logs/desktop_uia_tree.txt")
        out.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"window_name={snap.get('window_name')!r}\n"
            f"class_name={snap.get('class_name')!r}\n"
            f"control_count={snap.get('control_count')}\n"
            f"{'=' * 60}\n"
        )
        out.write_text(header + (snap.get("snapshot_text_full") or ""), encoding="utf-8")
        self.logger.info("UIA tree dumped to %s (%s controls)", out, snap.get("control_count"))
        return out

    def find_control(
        self,
        selector: str,
        *,
        timeout_s: float = 5.0,
        search_from_window: bool = True,
    ) -> Any:
        """Find a control by UIA selector string under the active window."""
        window = self._ensure_window() if search_from_window else None
        if window is None:
            raise RuntimeError("find_control requires an attached window")
        fields = parse_uia_selector(selector)
        if not fields:
            raise ValueError(f"Empty UIA selector: {selector!r}")

        kwargs: dict[str, Any] = {"searchDepth": self.config.search_depth}
        if "Name" in fields:
            kwargs["Name"] = fields["Name"]
        if "AutomationId" in fields:
            kwargs["AutomationId"] = fields["AutomationId"]
        if "ClassName" in fields:
            kwargs["ClassName"] = fields["ClassName"]

        type_name = fields.get("ControlType") or fields.get("Type")
        control_factory = self._control_factory(type_name)

        deadline = time.time() + timeout_s
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                ctrl = control_factory(searchFromControl=window, **kwargs)
                if ctrl.Exists(0, 0):
                    return ctrl
            except Exception as exc:
                last_err = exc
            if "Name" in fields:
                found = self._walk_find_by_name(window, fields["Name"], type_name)
                if found is not None:
                    return found
            time.sleep(self.config.action_retry_interval_s)
        raise RuntimeError(f"Control not found: {selector!r} last_error={last_err}")

    def _control_factory(self, type_name: str | None) -> Any:
        import uiautomation as auto

        mapping = {
            "Button": auto.ButtonControl,
            "Edit": auto.EditControl,
            "Document": auto.DocumentControl,
            "MenuItem": auto.MenuItemControl,
            "Menu": auto.MenuControl,
            "MenuBar": auto.MenuBarControl,
            "Text": auto.TextControl,
            "CheckBox": auto.CheckBoxControl,
            "ComboBox": auto.ComboBoxControl,
            "ListItem": auto.ListItemControl,
            "Hyperlink": auto.HyperlinkControl,
            "TabItem": auto.TabItemControl,
            "ToolBar": auto.ToolBarControl,
            "Pane": auto.PaneControl,
            "Window": auto.WindowControl,
            "SplitButton": auto.ButtonControl,
        }
        if not type_name:
            return auto.Control
        key = type_name.replace("Control", "")
        return mapping.get(key, auto.Control)

    def _walk_find_by_name(self, root: Any, name: str, type_name: str | None) -> Any | None:
        target = name.strip()
        type_key = (type_name or "").replace("Control", "")

        def walk(ctrl: Any, depth: int) -> Any | None:
            if depth > self.config.search_depth:
                return None
            try:
                n = (ctrl.Name or "").strip()
                ctype = str(getattr(ctrl, "ControlTypeName", "") or "")
                if target in n or n == target:
                    if not type_key or type_key in ctype:
                        return ctrl
            except Exception:
                pass
            try:
                children = ctrl.GetChildren()
            except Exception:
                children = []
            for child in children:
                found = walk(child, depth + 1)
                if found is not None:
                    return found
            return None

        return walk(root, 0)

    def wait_for_name(
        self,
        name: str,
        *,
        control_type: str | None = None,
        timeout_s: float = 8.0,
    ) -> dict[str, Any]:
        """Poll until a control with Name appears under the window."""
        parts = [f"Name={name}"]
        if control_type:
            parts.append(f"ControlType={control_type}")
        selector = ",".join(parts)
        ctrl = self.find_control(selector, timeout_s=timeout_s)
        return {
            "name": getattr(ctrl, "Name", name) or name,
            "selector": selector,
            "found": True,
        }

    def click(
        self,
        selector: str,
        *,
        timeout_s: float = 5.0,
        simulate_move: bool = True,
    ) -> dict[str, Any]:
        """Click a control identified by UIA selector."""
        ctrl = self.find_control(selector, timeout_s=timeout_s)
        name = getattr(ctrl, "Name", "") or ""
        try:
            ctrl.Click(simulateMove=simulate_move)
        except Exception:
            try:
                ctrl.GetInvokePattern().Invoke()
            except Exception as exc:
                raise RuntimeError(f"Click failed for {selector!r}: {exc}") from exc
        return {"selector_used": selector, "name": name}

    def click_name(
        self,
        name: str,
        *,
        control_type: str | None = None,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        parts = [f"Name={name}"]
        if control_type:
            parts.append(f"ControlType={control_type}")
        return self.click(",".join(parts), timeout_s=timeout_s)

    def dismiss_dialogs(
        self,
        names: list[str] | tuple[str, ...] = ("关闭", "完成", "确定", "OK"),
        *,
        attempts: int = 3,
        interval_s: float = 0.4,
        press_esc: bool = True,
        window_name_re: str | None = None,
    ) -> dict[str, Any]:
        """Dismiss transient dialogs by clicking safe button names or pressing Esc.

        This is intentionally generic and caller-configured: app/domain manuals pass
        the button names that are safe for that context.  It first searches under
        the attached window, then visible top-level windows whose title matches
        ``window_name_re``.  This covers modal popups that are not children of the
        main UIA window.
        """
        import uiautomation as auto

        clicked: list[dict[str, Any]] = []
        errors: list[str] = []
        pattern = re.compile(window_name_re) if window_name_re else None

        def _click_control(ctrl: Any) -> dict[str, Any]:
            name = str(getattr(ctrl, "Name", "") or "")
            try:
                ctrl.Click()
                return {"name": name, "method": "Click"}
            except Exception:
                try:
                    ctrl.GetInvokePattern().Invoke()
                    return {"name": name, "method": "Invoke"}
                except Exception as exc:
                    raise RuntimeError(str(exc)) from exc

        def _top_window_controls() -> list[Any]:
            controls: list[Any] = []
            current_hwnd = self._hwnd
            for item in enum_top_windows():
                title = str(item.get("name") or "")
                handle = int(item.get("handle") or 0)
                if pattern is not None and not pattern.search(title):
                    continue
                # Always include current WPS window; otherwise use caller pattern.
                if pattern is None and current_hwnd is not None and handle != current_hwnd:
                    continue
                try:
                    controls.append(auto.ControlFromHandle(handle))
                except Exception as exc:
                    errors.append(f"ControlFromHandle({handle}, {title!r}): {exc}")
            return controls

        roots: list[Any] = []
        try:
            roots.append(self._ensure_window())
        except Exception as exc:
            errors.append(f"attached_window: {exc}")

        for _ in range(max(int(attempts), 1)):
            roots.extend(_top_window_controls())
            seen_roots: set[int] = set()
            unique_roots: list[Any] = []
            for root in roots:
                try:
                    rid = int(getattr(root, "NativeWindowHandle", 0) or id(root))
                except Exception:
                    rid = id(root)
                if rid in seen_roots:
                    continue
                seen_roots.add(rid)
                unique_roots.append(root)
            roots = unique_roots

            clicked_this_round = False
            for button_name in names:
                label = str(button_name).strip()
                if not label:
                    continue
                # Fast path: attached window tree.
                try:
                    info = self.click_name(label, control_type="Button", timeout_s=0.2)
                    clicked.append({"name": label, "scope": "attached", **info})
                    clicked_this_round = True
                    time.sleep(interval_s)
                    continue
                except Exception as exc:
                    errors.append(f"attached:{label}: {exc}")

                for root in roots:
                    try:
                        ctrl = self._walk_find_by_name(root, label, "Button")
                        if ctrl is None:
                            continue
                        info = _click_control(ctrl)
                        clicked.append({"name": label, "scope": "top_window", **info})
                        clicked_this_round = True
                        time.sleep(interval_s)
                        break
                    except Exception as exc:
                        errors.append(f"top_window:{label}: {exc}")

            if not clicked_this_round and press_esc:
                try:
                    auto.SendKeys("{Esc}", waitTime=0.05)
                except Exception as exc:
                    errors.append(f"esc: {exc}")
            time.sleep(interval_s)

        return {"clicked": clicked, "clicked_count": len(clicked), "errors": errors[-8:]}

    def focus_document(self) -> dict[str, Any]:
        """Focus the document surface so typing goes into the body.

        Tries DocumentControl / EditControl via UIA, then falls back to
        clicking the approximate center of the window.
        """
        window = self._ensure_window()
        self._focus_window(window)
        focused = False
        try:
            import uiautomation as auto
            child = window.DocumentControl(searchDepth=5)
            if child is not None and child.Exists(0, 0):
                try:
                    child.Click()
                    focused = True
                except Exception:
                    try:
                        child.SetFocus()
                        focused = True
                    except Exception:
                        pass
            if not focused:
                child = window.EditControl(searchDepth=5)
                if child is not None and child.Exists(0, 0):
                    try:
                        child.Click()
                        focused = True
                    except Exception:
                        try:
                            child.SetFocus()
                            focused = True
                        except Exception:
                            pass
        except Exception as exc:
            self.logger.debug("focus_document control search: %s", exc)

        if not focused:
            try:
                r = window.BoundingRectangle
                if r:
                    import uiautomation as auto

                    x = int((r.left + r.right) / 2)
                    y = int(r.top + (r.bottom - r.top) * 0.55)
                    auto.Click(x, y)
                    focused = True
            except Exception as exc:
                self.logger.warning("focus_document click fallback failed: %s", exc)

        time.sleep(0.15)
        return {
            "focused": focused,
            "window_name": getattr(window, "Name", None),
        }

    def focus_window_only(self) -> dict[str, Any]:
        """Raise WPS window without clicking document (preserves text selection)."""
        window = self._ensure_window()
        self._focus_window(window)
        time.sleep(0.08)
        return {"focused": True, "window_name": getattr(window, "Name", None)}

    def type_text(
        self,
        text: str,
        *,
        selector: str | None = None,
        clear: bool = False,
        interval: float = 0.02,
        focus_document_first: bool = False,
        prefer_clipboard: bool | None = None,
    ) -> dict[str, Any]:
        """Type into focused control, or click selector first then type."""
        import uiautomation as auto

        window = self._ensure_window()
        self._focus_window(window)
        if focus_document_first and not selector:
            self.focus_document()
        if selector:
            ctrl = self.find_control(selector)
            try:
                ctrl.Click()
            except Exception:
                try:
                    ctrl.SetFocus()
                except Exception:
                    pass
            time.sleep(0.15)
        if clear:
            auto.SendKeys("{Ctrl}a")
            time.sleep(0.05)
            auto.SendKeys("{Delete}")
            time.sleep(0.05)

        text_str = str(text)
        use_clipboard = prefer_clipboard
        if use_clipboard is None:
            use_clipboard = len(text_str) > 20 or any(ord(ch) > 127 for ch in text_str)

        method = "sendkeys"
        if use_clipboard:
            try:
                self._clipboard_set_text(text_str)
                auto.SendKeys("{Ctrl}v", waitTime=0.05)
                time.sleep(max(0.25, min(1.2, 0.01 * len(text_str))))
                method = "clipboard"
                return {
                    "text_length": len(text_str),
                    "selector": selector,
                    "cleared": clear,
                    "method": method,
                }
            except Exception as exc:
                self.logger.debug("type_text clipboard failed; falling back to SendKeys: %s", exc)

        auto.SendKeys(self._escape_send_keys(text_str), interval=interval, waitTime=0.01)
        return {"text_length": len(text_str), "selector": selector, "cleared": clear, "method": method}

    def press(self, keys: str, *, wait_s: float = 0.05) -> dict[str, Any]:
        """Send key combination. Accepts 'Ctrl+S', 'Enter', 'Alt+F' etc."""
        import uiautomation as auto

        window = self._ensure_window()
        self._focus_window(window)
        send = self._normalize_hotkey(keys)
        auto.SendKeys(send, waitTime=wait_s)
        return {"keys": keys, "sent": send}

    def go_line(
        self,
        line: int = 1,
        *,
        focus_document_first: bool = True,
    ) -> dict[str, Any]:
        """Move caret to the start of 1-based visual line via keyboard (Down = next visual line)."""
        n = max(int(line), 1)
        if focus_document_first:
            self.focus_document()
        self.press("Ctrl+Home", wait_s=0.08)
        time.sleep(0.05)
        for _ in range(n - 1):
            self.press("Down", wait_s=0.03)
        self.press("Home", wait_s=0.05)
        time.sleep(0.05)
        return {"line": n, "method": "ctrl_home_down_home"}

    def select_line(
        self,
        line: int = 1,
        *,
        focus_document_first: bool = True,
    ) -> dict[str, Any]:
        """Select a whole visual line (Home..Shift+End) at 1-based index."""
        nav = self.go_line(line, focus_document_first=focus_document_first)
        self.press("Shift+End", wait_s=0.08)
        time.sleep(0.05)
        return {**nav, "selected": "line", "keys": "Shift+End"}

    def go_paragraph(
        self,
        paragraph: int = 1,
        *,
        focus_document_first: bool = True,
        dismiss_first: bool = False,
    ) -> dict[str, Any]:
        """Move caret to the start of 1-based paragraph via Ctrl+Down.

        dismiss_first: if True, Esc before navigate (clears selection — avoid when selecting).
        """
        n = max(int(paragraph), 1)
        if focus_document_first:
            self.focus_document()
        time.sleep(0.08)
        if dismiss_first:
            for _ in range(2):
                try:
                    self.press("Esc", wait_s=0.06)
                except Exception:
                    pass
            time.sleep(0.1)
            if focus_document_first:
                self.focus_document()
        self.press("Ctrl+Home", wait_s=0.1)
        time.sleep(0.12)
        for _ in range(n - 1):
            self.press("Ctrl+Down", wait_s=0.06)
            time.sleep(0.1)
        self.press("Home", wait_s=0.06)
        time.sleep(0.1)
        return {"paragraph": n, "method": "ctrl_home_ctrldown_home", "dismiss_first": dismiss_first}

    def select_paragraph(
        self,
        paragraph: int = 1,
        *,
        focus_document_first: bool = True,
    ) -> dict[str, Any]:
        """Select a whole paragraph via Ctrl+Down + Ctrl+Shift+Down (paragraph-level)."""
        nav = self.go_paragraph(
            paragraph,
            focus_document_first=focus_document_first,
            dismiss_first=False,
        )
        self.press("Ctrl+Shift+Down", wait_s=0.1)
        time.sleep(0.2)
        return {**nav, "selected": "paragraph", "keys": "Ctrl+Shift+Down"}

    def select_all(self, *, focus_document_first: bool = True) -> dict[str, Any]:
        """Select entire document body (Ctrl+A)."""
        if focus_document_first:
            self.focus_document()
        self.press("Ctrl+A", wait_s=0.08)
        time.sleep(0.05)
        return {"selected": "all", "keys": "Ctrl+A"}

    def apply_format(
        self,
        action: str,
        *,
        line: int | None = None,
        paragraph: int | None = None,
        select: str = "line",
        focus_document_first: bool = True,
    ) -> dict[str, Any]:
        """Select a range then apply a named format hotkey.

        action: bold|italic|underline|align_center|align_left|align_right|
                align_justify|font_grow|font_shrink|bullet|heading1|heading2|heading3|
                indent_increase|indent_decrease
        select: line|paragraph|all|none
        line: 1-based visual line when select=line (default 1)
        paragraph: 1-based paragraph when select=paragraph (uses Ctrl+Down)
        """
        hotkeys = {
            "bold": "Ctrl+B",
            "italic": "Ctrl+I",
            "underline": "Ctrl+U",
            "align_center": "Ctrl+E",
            "align_left": "Ctrl+L",
            "align_right": "Ctrl+R",
            "align_justify": "Ctrl+J",
            "font_grow": "Ctrl+]",
            "font_shrink": "Ctrl+[",
            "font_grow_alt": "Ctrl+Shift+>",
            "font_shrink_alt": "Ctrl+Shift+<",
            "bullet": "Ctrl+Shift+L",
            "heading1": "Ctrl+Alt+1",
            "heading2": "Ctrl+Alt+2",
            "heading3": "Ctrl+Alt+3",
            # Ribbon tooltip on WPS 12 CN (2026-07-11)
            "indent_increase": "Shift+Alt+.",
            "indent_decrease": "Shift+Alt+,",
            "increase_indent": "Shift+Alt+.",
            "decrease_indent": "Shift+Alt+,",
        }
        key = (action or "").strip().lower()
        if key not in hotkeys:
            raise ValueError(f"Unknown format action {action!r}; known={sorted(hotkeys)}")

        selection: dict[str, Any] = {"select": select}
        mode = (select or "line").strip().lower()
        if mode == "all":
            selection = self.select_all(focus_document_first=focus_document_first)
        elif mode == "line":
            selection = self.select_line(
                1 if line is None else int(line),
                focus_document_first=focus_document_first,
            )
        elif mode == "paragraph":
            selection = self.select_paragraph(
                1 if paragraph is None else int(paragraph),
                focus_document_first=focus_document_first,
            )
        elif mode == "none":
            if focus_document_first:
                self.focus_document()
            selection = {"selected": "none"}
        else:
            raise ValueError(f"Unknown select mode {select!r}; use line|paragraph|all|none")

        pressed = self.press(hotkeys[key], wait_s=0.1)
        time.sleep(0.08)
        return {
            "action": key,
            "hotkey": hotkeys[key],
            "selection": selection,
            "press": pressed,
        }

    def select_file_type(
        self,
        file_type: str,
        *,
        selector: str | None = None,
        file_type_map: dict[str, str] | None = None,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Open a file-type ComboBox and pick a ListItem.

        *selector*: UIA selector for the ComboBox.
        *file_type_map*: maps short keys (``"docx"``) to ListItem names.
        """
        type_key = (file_type or "").strip().lower()
        list_name = (file_type_map or {}).get(type_key, file_type)
        combo_sel = selector or "ControlType=ComboBox"
        self.click(combo_sel, timeout_s=timeout_s)
        time.sleep(0.3)

        item = None
        try:
            item = self.find_control(f"Name={list_name},ControlType=ListItem", timeout_s=timeout_s)
        except Exception:
            ext = type_key if type_key.startswith(".") else f"*.{type_key}"
            window = self._ensure_window()
            item = self._walk_find_by_name(window, ext, "ListItem")
            if item is None:
                item = self._walk_find_by_name(window, list_name, "ListItem")
        if item is None:
            raise RuntimeError(f"File type ListItem not found for {file_type!r} ({list_name!r})")

        method = "Click"
        try:
            item.GetSelectionItemPattern().Select()
            method = "SelectionItem"
        except Exception:
            try:
                item.GetInvokePattern().Invoke()
                method = "Invoke"
            except Exception:
                item.Click()
                method = "Click"
        time.sleep(0.25)
        return {
            "file_type": file_type,
            "list_item": list_name,
            "method": method,
            "name": getattr(item, "Name", list_name),
        }

    def fill_control_text(
        self,
        text: str,
        *,
        selector: str | None = None,
        control: Any | None = None,
        timeout_s: float = 5.0,
        prefer_clipboard: bool = True,
    ) -> dict[str, Any]:
        """Fill a UIA Edit/ComboBox via clipboard paste, with SendKeys fallback.

        Prefer this over ValuePattern.SetValue for Qt dialogs (often a no-op).
        Either *selector* or *control* must be provided.
        """
        import uiautomation as auto

        ctrl = control
        if ctrl is None:
            if not selector:
                raise ValueError("fill_control_text requires selector or control")
            ctrl = self.find_control(selector, timeout_s=timeout_s)

        try:
            ctrl.Click()
        except Exception:
            try:
                ctrl.SetFocus()
            except Exception:
                pass
        time.sleep(0.12)

        edit = None
        try:
            edit = ctrl.EditControl(searchDepth=4)
            if edit is None or not edit.Exists(0, 0):
                edit = None
        except Exception:
            edit = None
        if edit is not None:
            try:
                edit.Click()
                time.sleep(0.08)
            except Exception:
                pass

        target = edit or ctrl
        filled_via: str | None = None
        steps: list[str] = []

        if prefer_clipboard:
            try:
                self._clipboard_set_text(str(text))
                auto.SendKeys("{Ctrl}a")
                time.sleep(0.05)
                auto.SendKeys("{Ctrl}v")
                time.sleep(0.15)
                filled_via = "clipboard"
                steps.append("clipboard")
            except Exception as exc:
                steps.append(f"clipboard_err:{exc}")
                self.logger.debug("fill_control_text clipboard failed: %s", exc)

        if not filled_via:
            try:
                auto.SendKeys("{Ctrl}a")
                time.sleep(0.05)
                auto.SendKeys("{Delete}")
                time.sleep(0.05)
                auto.SendKeys(self._escape_send_keys(str(text)), interval=0.02, waitTime=0.01)
                time.sleep(0.15)
                filled_via = "sendkeys"
                steps.append("sendkeys")
            except Exception as exc:
                steps.append(f"sendkeys_err:{exc}")
                raise RuntimeError(f"fill_control_text failed for {selector!r}: {exc}") from exc

        current = None
        for c in (edit, ctrl, target):
            if c is None:
                continue
            try:
                current = c.GetValuePattern().Value
                break
            except Exception:
                continue

        # Force retype if value readable and mismatched
        if current is not None and str(text) not in str(current):
            steps.append(f"value_mismatch:{current!r}")
            try:
                auto.SendKeys("{Ctrl}a")
                time.sleep(0.04)
                auto.SendKeys(self._escape_send_keys(str(text)), interval=0.03, waitTime=0.01)
                time.sleep(0.12)
                filled_via = f"{filled_via}+force"
                steps.append("force_sendkeys")
                try:
                    current = (edit or ctrl).GetValuePattern().Value
                except Exception:
                    pass
            except Exception as exc:
                steps.append(f"force_err:{exc}")

        return {
            "text": str(text),
            "selector": selector,
            "filled_via": filled_via,
            "current_value": current,
            "steps": steps,
        }

    def _clipboard_set_text(self, text: str) -> None:
        """Put unicode text on the Windows clipboard."""
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()

    def _fill_save_as_path(
        self,
        target: str,
        *,
        filename_fields: tuple[str, ...] | None = None,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Fill the filename field in a Save-As dialog via clipboard paste."""
        import uiautomation as auto

        fallbacks = filename_fields or ("ControlType=ComboBox",)
        combo = None
        for sel in fallbacks:
            try:
                combo = self.find_control(sel, timeout_s=min(2.0, timeout_s))
                break
            except Exception:
                continue
        if combo is None:
            raise RuntimeError(f"Save As filename ComboBox not found ({fallbacks})")

        try:
            combo.Click()
        except Exception:
            try:
                combo.SetFocus()
            except Exception:
                pass
        time.sleep(0.12)

        edit = None
        try:
            edit = combo.EditControl(searchDepth=4)
            if edit is None or not edit.Exists(0, 0):
                edit = None
        except Exception:
            edit = None
        if edit is not None:
            try:
                edit.Click()
                time.sleep(0.08)
            except Exception:
                pass

        filled_via = None
        # Prefer clipboard paste: SetValue is a no-op on some UI frameworks.
        try:
            self._clipboard_set_text(target)
            auto.SendKeys("{Ctrl}a")
            time.sleep(0.05)
            auto.SendKeys("{Ctrl}v")
            time.sleep(0.15)
            filled_via = "clipboard"
        except Exception as exc:
            self.logger.debug("clipboard paste failed: %s", exc)

        if not filled_via:
            try:
                auto.SendKeys("{Ctrl}a")
                time.sleep(0.05)
                auto.SendKeys("{Delete}")
                time.sleep(0.05)
                auto.SendKeys(self._escape_send_keys(target), interval=0.01, waitTime=0.01)
                time.sleep(0.15)
                filled_via = "SendKeys"
            except Exception as exc:
                raise RuntimeError(f"Failed to fill Save As path: {exc}") from exc

        # Verify the field actually accepted the path.
        current = None
        for ctrl in (edit, combo):
            if ctrl is None:
                continue
            try:
                current = ctrl.GetValuePattern().Value
                break
            except Exception:
                continue
        if current is not None and Path(str(current)).resolve() != Path(target).resolve():
            # Path not fully applied — force keyboard retype.
            try:
                auto.SendKeys("{Ctrl}a")
                time.sleep(0.05)
                auto.SendKeys("{Delete}")
                time.sleep(0.05)
                auto.SendKeys(self._escape_send_keys(target), interval=0.008, waitTime=0.005)
                time.sleep(0.15)
                filled_via = f"{filled_via}+retype"
                try:
                    current = (edit or combo).GetValuePattern().Value
                except Exception:
                    pass
            except Exception as exc:
                self.logger.warning("path retype failed: %s", exc)

        return {"path": target, "filled_via": filled_via, "current_value": current}

    def _click_save_button(
        self,
        *,
        button_selectors: tuple[str, ...] | None = None,
        hotkeys: tuple[tuple[str, str], ...] | None = None,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Click the Save button with Invoke / hotkey fallbacks."""
        import uiautomation as auto

        sels = button_selectors or ("ControlType=Button",)
        last_err: Exception | None = None
        for sel in sels:
            try:
                ctrl = self.find_control(sel, timeout_s=min(2.5, timeout_s))
                name = getattr(ctrl, "Name", "") or ""
                try:
                    ctrl.GetInvokePattern().Invoke()
                    return {"method": "Invoke", "name": name, "selector": sel}
                except Exception:
                    try:
                        ctrl.Click(simulateMove=True)
                        return {"method": "Click", "name": name, "selector": sel}
                    except Exception as exc:
                        last_err = exc
            except Exception as exc:
                last_err = exc

        for keys, method in (hotkeys or (("{Enter}", "Enter"),)):
            try:
                auto.SendKeys(keys, waitTime=0.1)
                return {"method": method, "name": None, "selector": None, "last_err": str(last_err)}
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Could not click Save button: {last_err}")

    def _open_save_as_dialog(
        self,
        *,
        dialog_title: str = "另存为",
        open_dialog_keys: tuple[tuple[str, float], ...] | None = None,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Open Save-As dialog by trying a series of key combos."""
        import uiautomation as auto

        attempts = open_dialog_keys or (("F12", 0.7), ("Ctrl+S", 0.6))
        last_err: Exception | None = None
        for keys, pause in attempts:
            try:
                self.press(keys)
            except Exception as exc:
                last_err = exc
                continue
            time.sleep(pause)
            try:
                self.wait_for_name(dialog_title, timeout_s=2.5)
                return {"opened_with": keys}
            except Exception as exc:
                last_err = exc
                try:
                    auto.SendKeys("{Esc}", waitTime=0.1)
                    time.sleep(0.2)
                except Exception:
                    pass
                continue
        try:
            self.press("F12")
            time.sleep(0.8)
            self.wait_for_name(dialog_title, timeout_s=timeout_s)
            return {"opened_with": "F12/final"}
        except Exception as exc:
            raise RuntimeError(f"Save As dialog not found: {exc}; last={last_err}") from exc

    def _confirm_overwrite_if_any(
        self,
        *,
        confirm_names: tuple[str, ...] | None = None,
    ) -> str | None:
        for confirm_name in confirm_names or ():
            try:
                ctrl = self.find_control(
                    f"Name={confirm_name},ControlType=Button",
                    timeout_s=0.7,
                )
                try:
                    ctrl.GetInvokePattern().Invoke()
                except Exception:
                    ctrl.Click(simulateMove=True)
                time.sleep(0.35)
                return confirm_name
            except Exception:
                continue
        return None

    def save_as(
        self,
        path: str | Path,
        *,
        file_type: str = "docx",
        profile: Any | None = None,
        timeout_s: float = 10.0,
        open_dialog: bool = True,
        confirm_overwrite: bool = True,
    ) -> dict[str, Any]:
        """Save As via dialog: open → pick type → fill path (paste) → save → wait file.

        *profile* is a ``SaveAsProfile``-like dataclass providing app-specific
        selectors for the filename combo, filetype combo, save button, etc.
        When ``None``, sensible generic defaults are used.
        """
        out = Path(path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        target = str(out)

        if out.is_file():
            try:
                out.unlink()
            except Exception as exc:
                self.logger.warning("Could not remove existing %s: %s", out, exc)

        open_info: dict[str, Any] = {"opened_with": None}
        if open_dialog:
            dialog_title = getattr(profile, "dialog_title_name", "另存为")
            open_keys = getattr(profile, "open_dialog_keys", None)
            open_info = self._open_save_as_dialog(
                dialog_title=dialog_title,
                open_dialog_keys=open_keys,
                timeout_s=timeout_s,
            )

        try:
            self._focus_window(self._ensure_window())
        except Exception:
            pass
        time.sleep(0.2)

        # Type first, then path: selecting type often resets the filename field.
        filetype_selector = getattr(profile, "filetype_field", "ControlType=ComboBox")
        file_type_map = getattr(profile, "file_type_map", None)
        type_info = self.select_file_type(
            file_type, selector=filetype_selector, file_type_map=file_type_map, timeout_s=timeout_s,
        )
        path_info = self._fill_save_as_path(
            target, filename_fields=getattr(profile, "filename_fields", None), timeout_s=timeout_s,
        )

        click_info = self._click_save_button(
            button_selectors=getattr(profile, "save_button", None),
            hotkeys=getattr(profile, "save_hotkeys", None),
            timeout_s=timeout_s,
        )
        time.sleep(0.5)

        overwrite_names = getattr(profile, "confirm_overwrite_names", None) or ()
        confirmed = None
        if confirm_overwrite:
            confirmed = self._confirm_overwrite_if_any(confirm_names=overwrite_names)
            if confirmed is None:
                time.sleep(0.4)
                confirmed = self._confirm_overwrite_if_any(confirm_names=overwrite_names)

        wait_s = max(float(timeout_s), 8.0)
        deadline = time.time() + wait_s
        exists = out.is_file()
        while time.time() < deadline and not exists:
            if confirm_overwrite:
                self._confirm_overwrite_if_any(confirm_names=overwrite_names)
            time.sleep(0.35)
            exists = out.is_file()

        if not exists:
            try:
                import uiautomation as auto

                auto.SendKeys("{Enter}", waitTime=0.1)
                time.sleep(0.5)
                if confirm_overwrite:
                    self._confirm_overwrite_if_any(confirm_names=overwrite_names)
                deadline2 = time.time() + 4.0
                while time.time() < deadline2 and not exists:
                    time.sleep(0.3)
                    exists = out.is_file()
            except Exception:
                pass

        result = {
            "path": str(out),
            "file_type": file_type,
            "exists": exists,
            "type_info": type_info,
            "path_info": path_info,
            "click_info": click_info,
            "open_info": open_info,
            "confirmed_overwrite": confirmed,
            "size": out.stat().st_size if exists else 0,
        }
        if not exists:
            raise RuntimeError(
                f"save_as did not create file: {out} "
                f"(opened_with={open_info.get('opened_with')}, "
                f"click={click_info.get('method')}, "
                f"filled_via={path_info.get('filled_via')}, "
                f"current_value={path_info.get('current_value')!r}, type={file_type})"
            )
        return result


    @staticmethod
    def _normalize_hotkey(keys: str) -> str:
        """Map 'Ctrl+S' → '{Ctrl}s', 'Enter' → '{Enter}'."""
        raw = keys.strip()
        if not raw:
            return raw
        if raw.startswith("{") and raw.endswith("}"):
            return raw
        parts = re.split(r"[+]", raw)
        parts = [p.strip() for p in parts if p.strip()]
        if len(parts) == 1:
            token = parts[0]
            specials = {
                "enter": "{Enter}",
                "tab": "{Tab}",
                "esc": "{Esc}",
                "escape": "{Esc}",
                "delete": "{Delete}",
                "backspace": "{Backspace}",
                "space": " ",
                "down": "{Down}",
                "up": "{Up}",
                "left": "{Left}",
                "right": "{Right}",
                "home": "{Home}",
                "end": "{End}",
                "pagedown": "{PageDown}",
                "page_down": "{PageDown}",
                "pgdn": "{PageDown}",
                "pageup": "{PageUp}",
                "page_up": "{PageUp}",
                "pgup": "{PageUp}",
                "f12": "{F12}",
            }
            if re.fullmatch(r"[Ff]\d{1,2}", token):
                return "{" + token.upper() + "}"
            return specials.get(token.lower(), token)
        mods = []
        key = parts[-1]
        for m in parts[:-1]:
            ml = m.lower()
            if ml in ("ctrl", "control"):
                mods.append("Ctrl")
            elif ml in ("alt",):
                mods.append("Alt")
            elif ml in ("shift",):
                mods.append("Shift")
            elif ml in ("win", "meta"):
                mods.append("Win")
            else:
                mods.append(m)
        prefix = "".join(f"{{{m}}}" for m in mods)
        if len(key) == 1:
            return prefix + key.lower()
        if re.fullmatch(r"[Ff]\d{1,2}", key):
            return prefix + "{" + key.upper() + "}"
        return prefix + "{" + key + "}"

    @staticmethod
    def _escape_send_keys(text: str) -> str:
        """Escape characters special to uiautomation SendKeys."""
        specials = set("{}+^%~[]()")
        out: list[str] = []
        for ch in text:
            if ch == "\n":
                out.append("{Enter}")
            elif ch == "\t":
                out.append("{Tab}")
            elif ch in specials:
                out.append("{" + ch + "}")
            else:
                out.append(ch)
        return "".join(out)

    def screenshot(self, path: str | Path | None = None) -> Path:
        """Capture active window (or full screen fallback) to PNG.

        Order matters for Qt / DWM apps (WeChat Weixin):
        1. PrintWindow(PW_RENDERFULLCONTENT) — force-render, not stale client DC
        2. Screen-region ImageGrab of window rect — works if window is visible
        3. UIA CaptureToImage / BitBlt fallbacks
        """
        out = Path(path) if path else self.config.screenshot_dir / f"desktop_{int(time.time())}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        window = self._window
        hwnd = 0
        if window is not None:
            try:
                hwnd = int(getattr(window, "NativeWindowHandle", 0) or 0)
            except Exception:
                hwnd = 0
        if not hwnd and self._hwnd:
            hwnd = int(self._hwnd)

        # 1) Screen crop first when the window is visible.
        # Qt/Weixin PrintWindow/BitBlt often returns a frozen client buffer that
        # does not reflect the live search panel; screen pixels are trustworthy.
        if hwnd:
            try:
                import win32gui

                if win32gui.IsWindowVisible(int(hwnd)) and not win32gui.IsIconic(int(hwnd)):
                    captured = self._capture_screen_region(hwnd, out)
                    if captured is not None:
                        return captured
            except Exception as exc:
                self.logger.warning("ImageGrab capture failed: %s", exc)

        # 2) PrintWindow with full content (hidden / off-screen fallback)
        if hwnd:
            try:
                captured = self._capture_print_window(hwnd, out)
                if captured is not None:
                    return captured
            except Exception as exc:
                self.logger.warning("PrintWindow capture failed: %s", exc)

        # 3) UIA CaptureToImage
        try:
            if window is not None and hasattr(window, "CaptureToImage"):
                try:
                    window.CaptureToImage(str(out))
                    if out.is_file() and out.stat().st_size > 0:
                        return out
                except TypeError:
                    bitmap = window.CaptureToImage()
                    if bitmap is not None:
                        if hasattr(bitmap, "Save"):
                            bitmap.Save(str(out))
                        if out.is_file() and out.stat().st_size > 0:
                            return out
        except Exception as exc:
            self.logger.warning("Window CaptureToImage failed: %s", exc)

        # 4) Classic BitBlt (often stale on Qt; last resort)
        try:
            import win32con
            import win32gui
            import win32ui

            use_hwnd = hwnd or win32gui.GetDesktopWindow()
            left, top, right, bottom = win32gui.GetWindowRect(use_hwnd)
            w, h = max(right - left, 1), max(bottom - top, 1)
            hwnd_dc = win32gui.GetWindowDC(use_hwnd)
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            bitmap.CreateCompatibleBitmap(mfc_dc, w, h)
            save_dc.SelectObject(bitmap)
            save_dc.BitBlt((0, 0), (w, h), mfc_dc, (0, 0), win32con.SRCCOPY)
            bitmap.SaveBitmapFile(save_dc, str(out))
            win32gui.DeleteObject(bitmap.GetHandle())
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(use_hwnd, hwnd_dc)
            return out
        except Exception as exc:
            raise RuntimeError(f"screenshot failed: {exc}") from exc

    @staticmethod
    def _capture_print_window(hwnd: int, out: Path) -> Path | None:
        """Render window via PrintWindow(PW_RENDERFULLCONTENT=2)."""
        import ctypes

        import win32gui
        import win32ui

        left, top, right, bottom = win32gui.GetWindowRect(int(hwnd))
        w, h = right - left, bottom - top
        if w <= 1 or h <= 1:
            return None

        hwnd_dc = win32gui.GetWindowDC(int(hwnd))
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, w, h)
        save_dc.SelectObject(bitmap)

        # PW_RENDERFULLCONTENT = 2 (Windows 8.1+)
        PW_RENDERFULLCONTENT = 2
        result = ctypes.windll.user32.PrintWindow(int(hwnd), save_dc.GetSafeHdc(), PW_RENDERFULLCONTENT)
        if not result:
            result = ctypes.windll.user32.PrintWindow(int(hwnd), save_dc.GetSafeHdc(), 0)

        ok = False
        try:
            if result:
                bitmap.SaveBitmapFile(save_dc, str(out))
                ok = out.is_file() and out.stat().st_size > 0
        finally:
            win32gui.DeleteObject(bitmap.GetHandle())
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(int(hwnd), hwnd_dc)

        return out if ok else None

    @staticmethod
    def _capture_screen_region(hwnd: int, out: Path) -> Path | None:
        """Grab the on-screen pixels covered by the window rect."""
        import win32gui
        from PIL import ImageGrab

        left, top, right, bottom = win32gui.GetWindowRect(int(hwnd))
        if right - left <= 1 or bottom - top <= 1:
            return None
        # ImageGrab uses physical pixels; on some DPI setups may need all_screens
        try:
            img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
        except TypeError:
            img = ImageGrab.grab(bbox=(left, top, right, bottom))
        img.save(str(out))
        if out.is_file() and out.stat().st_size > 0:
            return out
        return None

    def list_top_windows(self, name_re: str | None = None) -> list[dict[str, Any]]:
        """List top-level windows (win32 enum — safe, non-hanging)."""
        return enum_top_windows(name_re=name_re)

    def window_info(self) -> dict[str, Any]:
        window = self._ensure_window()
        return {
            "window_name": getattr(window, "Name", None),
            "class_name": getattr(window, "ClassName", None),
            "hwnd": self._hwnd,
        }
