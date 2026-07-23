"""WPS-specific application profile: discovery, open, focus, save-as selectors.

This file is the only place with WPS domain knowledge.
DesktopTool stays generic (like BrowserTool) and receives this profile at call time.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ── WPS install discovery ────────────────────────────────────────────────────

DEFAULT_WPS_ROOTS = (
    Path(r"C:\Program Files (x86)\WPS Office"),
    Path(r"C:\Program Files\WPS Office"),
)

DEFAULT_BLANK_SEED = Path("artifacts/wps/_blank_seed.docx")

# ── Title / window helpers ───────────────────────────────────────────────────

_WRITER_HINT_RE = re.compile(r"文字|Writer|docx|doc\b|文稿", re.IGNORECASE)
_DOC_FILE_TITLE_RE = re.compile(r"\.(docx?|wps|rtf)\b", re.IGNORECASE)
_HOME_TITLE_RE = re.compile(r"^WPS Office$", re.IGNORECASE)
_PDF_TITLE_RE = re.compile(r"\.pdf\b", re.IGNORECASE)

# Save-As dialog file type ListItem names (WPS 12 CN).
FILE_TYPE_LISTITEM: dict[str, str] = {
    "docx": "Microsoft Word 文件(*.docx)",
    "doc":  "Microsoft Word 97-2003 文件(*.doc)",
    "wps":  "WPS文字 文件(*.wps)",
    "pdf":  "PDF 文件格式(*.pdf)",
}


def discover_wps_writer_exe(roots: tuple[Path, ...] = DEFAULT_WPS_ROOTS) -> Path | None:
    """Return newest wps.exe under known install roots, or None."""
    best: Path | None = None
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("wps.exe"):
            if best is None or path.stat().st_mtime > best.stat().st_mtime:
                best = path
    return best


def ensure_blank_docx_seed(path: str | Path | None = None) -> Path:
    """Create (if needed) a minimal blank OOXML docx used to open Writer edit mode."""
    out = Path(path or DEFAULT_BLANK_SEED).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_file() and out.stat().st_size > 0:
        return out
    content_types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        '</Relationships>'
    )
    document = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p/></w:body></w:document>'
    )
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)
    return out


def is_writer_document_title(title: str | None) -> bool:
    """True when window title looks like an open Writer document (not home/start page)."""
    name = (title or "").strip()
    if not name or _HOME_TITLE_RE.match(name):
        return False
    if _DOC_FILE_TITLE_RE.search(name):
        return True
    if "WPS 文字" in name or "WPS文字" in name:
        return True
    if _WRITER_HINT_RE.search(name):
        return True
    return False


def wps_window_score(
    name: str,
    *,
    prefer_writer: bool = True,
    exclude_pdf: bool = True,
) -> int | None:
    """Rank WPS-like windows. Higher is better. None = reject."""
    if exclude_pdf and (_PDF_TITLE_RE.search(name) or "WPS PDF" in name):
        return None
    score = 0
    if prefer_writer:
        if "WPS 文字" in name or "WPS文字" in name:
            score += 20
        elif is_writer_document_title(name):
            score += 10
        elif _HOME_TITLE_RE.match(name.strip()):
            score -= 30
    else:
        score = 1
    return score


# ── WPS dialog profile (save-as) ─────────────────────────────────────────────

@dataclass(frozen=True)
class SaveAsProfile:
    """Selectors for a Save-As dialog. Passed to generic DesktopTool.save_as()."""
    filename_fields: tuple[str, ...] = (
        "Name=文件名称(N),ControlType=ComboBox",
        "Name=文件名(N),ControlType=ComboBox",
        "Name=文件名称(N)",
        "Name=文件名(N)",
    )
    filetype_field: str = "Name=文件类型(T),ControlType=ComboBox"
    save_button: tuple[str, ...] = (
        "Name=保存(S),ControlType=Button",
        "Name=保存(S)",
        "Name=保存,ControlType=Button",
    )
    save_hotkeys: tuple[tuple[str, str], ...] = (("%s", "Alt+S"), ("{Enter}", "Enter"))
    confirm_overwrite_names: tuple[str, ...] = ("是(Y)", "是", "确定", "确认", "替换", "Yes", "OK")
    file_type_map: dict[str, str] = field(default_factory=lambda: dict(FILE_TYPE_LISTITEM))
    open_dialog_keys: tuple[tuple[str, float], ...] = (
        ("F12", 0.7),
        ("Ctrl+S", 0.6),
        ("Ctrl+Shift+S", 0.5),
    )
    dialog_title_name: str = "另存为"


WPS_SAVE_AS_PROFILE = SaveAsProfile()


# ── WPS open helpers (delegates to generic DesktopTool) ──────────────────────

def open_wps_writer(
    dt,  # DesktopTool
    *,
    path: str | Path | None = None,
    attach_existing: bool = True,
    wait_s: float | None = None,
    prefer_writer: bool = True,
    exclude_pdf: bool = True,
    ensure_document: bool = True,
    seed_path: str | Path | None = None,
) -> dict[str, Any]:
    """Open WPS Writer. Uses generic open_app + WPS profile logic.

    Args:
        dt: DesktopTool instance (must be importable or duck-typed)
        path: wps.exe explicit path; auto-discovered when None
        ensure_document: if True, opens a blank seed docx so we land in edit mode
        seed_path: custom blank seed docx path (default: DEFAULT_BLANK_SEED)
    """
    exe = Path(path) if path else discover_wps_writer_exe()
    if exe is None:
        raise FileNotFoundError(
            "wps.exe not found under default WPS install roots. Pass path= explicitly."
        )
    name_re = r"WPS Office|WPS文字|WPS 文字"
    wait = dt.config.after_launch_wait_s if wait_s is None else wait_s

    if attach_existing:
        existing = dt.find_window(
            name_re=name_re,
            timeout_s=0.8,
            _score_fn=wps_window_score,
        )
        if existing is not None:
            title = str(getattr(existing, "Name", "") or "")
            dt._set_window(existing)
            dt._focus_window(existing)
            if not ensure_document or is_writer_document_title(title):
                return {
                    "attached": True,
                    "launched": False,
                    "path": str(exe),
                    "window_name": title,
                    "class_name": getattr(existing, "ClassName", None),
                    "is_document": is_writer_document_title(title),
                    "method": "attach_existing",
                }
            # Attached WPS home window — need blank seed to get into edit mode

    if ensure_document:
        return _open_wps_blank_document(
            dt, exe,
            wait_s=wait,
            seed_path=seed_path,
        )

    info = dt.open_app(
        exe,
        window_name_re=name_re,
        attach_existing=False,
        wait_s=wait,
        _score_fn=wps_window_score,
    )
    info["is_document"] = is_writer_document_title(str(info.get("window_name") or ""))
    info["method"] = "launch_bare"
    return info


def _open_wps_blank_document(
    dt,
    exe: Path,
    *,
    wait_s: float = 4.0,
    seed_path: str | Path | None = None,
) -> dict[str, Any]:
    """Launch/open blank seed docx so WPS enters Writer document mode."""
    import subprocess
    import time
    from manual_agent.desktop_tool import enum_top_windows

    seed = ensure_blank_docx_seed(seed_path or DEFAULT_BLANK_SEED)
    seed_abs = str(seed.resolve())
    name_re = r"WPS Office|WPS文字|WPS 文字|_blank_seed|\.docx"

    before = {
        int(w["handle"]): str(w.get("name") or "")
        for w in enum_top_windows(name_re=r"WPS|文字|docx|文稿")
    }

    cmd = [str(exe), seed_abs]
    dt.logger.info("Opening WPS blank seed: %s", cmd)
    dt._process = subprocess.Popen(cmd, cwd=str(exe.parent))
    time.sleep(max(wait_s, 3.0))

    deadline = time.time() + max(wait_s, 10.0)
    window = None
    title = ""
    while time.time() < deadline:
        candidates = enum_top_windows(name_re=name_re)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for item in candidates:
            t = str(item.get("name") or "")
            score = wps_window_score(t)
            if score is None:
                continue
            if "_blank_seed" in t or seed.name in t:
                score += 200
            elif is_writer_document_title(t):
                score += 100
            if int(item["handle"]) not in before and is_writer_document_title(t):
                score += 50
            ranked.append((score, item))
        ranked.sort(key=lambda x: x[0], reverse=True)
        for _score, item in ranked:
            if not is_writer_document_title(str(item.get("name") or "")):
                continue
            try:
                import uiautomation as auto
                ctrl = auto.ControlFromHandle(int(item["handle"]))
                if ctrl is not None:
                    window = ctrl
                    title = str(item.get("name") or "")
                    break
            except Exception as exc:
                dt.logger.debug("ControlFromHandle failed: %s", exc)
        if window is not None:
            break
        time.sleep(0.35)

    if window is None:
        window = dt.find_window(
            name_re=name_re,
            timeout_s=2.0,
            _score_fn=wps_window_score,
        )
        if window is None:
            raise RuntimeError(
                f"Opened blank seed but no WPS window found (seed={seed_abs})"
            )
        title = str(getattr(window, "Name", "") or "")

    dt._set_window(window)
    dt._focus_window(window)
    if not is_writer_document_title(title):
        raise RuntimeError(
            f"Blank seed open did not reach Writer document mode; "
            f"window_name={title!r} seed={seed_abs}"
        )
    return {
        "attached": False,
        "launched": True,
        "path": str(exe),
        "seed_path": seed_abs,
        "pid": dt._process.pid if dt._process else None,
        "window_name": title,
        "class_name": getattr(window, "ClassName", None),
        "is_document": True,
        "method": "open_blank_seed",
    }


def new_wps_blank_document(
    dt,
    *,
    wait_s: float | None = None,
    seed_path: str | Path | None = None,
) -> dict[str, Any]:
    """Ensure a blank Writer document is open and focused.

    Strategy:
    1. If already on a document window → Ctrl+N and focus.
    2. Else open blank seed via wps.exe (cold start / home page).
    """
    import time

    wait = dt.config.after_launch_wait_s if wait_s is None else wait_s
    name_re = r"WPS Office|WPS文字|WPS 文字|_blank_seed|\.docx"

    try:
        info = dt.window_info()
        title = str(info.get("window_name") or "")
    except Exception:
        title = ""
        try:
            dt.attach_window(
                name_re=name_re,
                timeout_s=1.5,
                _score_fn=wps_window_score,
            )
            title = str(dt.window_info().get("window_name") or "")
        except Exception:
            title = ""

    if is_writer_document_title(title):
        try:
            dt.press("Ctrl+N")
            time.sleep(0.8)
        except Exception as exc:
            dt.logger.debug("Ctrl+N in document mode failed: %s", exc)
        focus = dt.focus_document()
        final_title = str(dt.window_info().get("window_name") or title)
        return {
            "method": "ctrl_n_or_focus",
            "window_name": final_title,
            "is_document": is_writer_document_title(final_title),
            "focus": focus,
        }

    exe = discover_wps_writer_exe()
    if exe is None:
        raise FileNotFoundError("wps.exe not found; cannot create blank document")
    opened = _open_wps_blank_document(
        dt, exe,
        wait_s=wait,
        seed_path=seed_path,
    )
    focus = dt.focus_document()
    opened["focus"] = focus
    opened["method"] = "open_blank_seed"
    return opened


# ── Font dialog (absolute size) ──────────────────────────────────────────────

# Proven on WPS 12 CN (2026-07-11): Ctrl+D → FontSizeList / FontSize → 确定.
# Keep selectors specific: a broad "Name=FontSize" Control search can hang in the
# Qt dialog tree before the value is ever filled.
WPS_FONT_SIZE_SELECTORS: tuple[str, ...] = (
    "Name=FontSizeList,ControlType=ComboBox",
    "Name=字号(S),ControlType=ComboBox",
    "Name=FontSize,ControlType=Edit",
    "AutomationId=FontSize,ControlType=Edit",
    "Name=字号(Z),ControlType=ComboBox",
    "Name=字号,ControlType=ComboBox",
)

def _find_child_edit(ctrl, *, names: tuple[str, ...] = ()):
    """Best-effort direct child Edit lookup for Qt ComboBox controls."""
    try:
        for name in names:
            edit = ctrl.EditControl(Name=name, searchDepth=4)
            if edit is not None and edit.Exists(0, 0):
                return edit
    except Exception:
        pass
    try:
        edit = ctrl.EditControl(searchDepth=4)
        if edit is not None and edit.Exists(0, 0):
            return edit
    except Exception:
        pass
    return None


def _fill_combo_or_edit_text(dt, ctrl, value: str, *, selector: str | None, timeout_s: float) -> dict[str, Any]:
    """Fill a WPS Qt ComboBox/Edit and explicitly commit typed text.

    WPS KDSelect accepts clipboard text in its inner Edit, but a plain paste is
    not always committed until focus/Enter changes. This helper targets the
    inner edit directly, then presses Enter so numeric font sizes like 18 do not
    leave the dialog sitting on the old Chinese size (e.g. 五号).
    """
    import time
    import uiautomation as auto

    edit = _find_child_edit(ctrl, names=("FontSize",))
    target = edit or ctrl
    try:
        target.Click()
    except Exception:
        try:
            target.SetFocus()
        except Exception:
            pass
    time.sleep(0.1)

    steps: list[str] = []
    filled_via = None
    current = None

    try:
        target.GetValuePattern().SetValue(value)
        time.sleep(0.1)
        current = target.GetValuePattern().Value
        filled_via = "value_pattern_inner_edit" if edit is not None else "value_pattern_control"
        steps.append(filled_via)
    except Exception as exc:
        steps.append(f"value_pattern_err:{exc}")

    if current is None or value not in str(current):
        try:
            dt._clipboard_set_text(value)
            auto.SendKeys("{Ctrl}a")
            time.sleep(0.04)
            auto.SendKeys("{Delete}")
            time.sleep(0.04)
            auto.SendKeys("{Ctrl}v")
            time.sleep(0.12)
            filled_via = "clipboard_inner_edit" if edit is not None else "clipboard_control"
            steps.append(filled_via)
        except Exception as exc:
            steps.append(f"clipboard_err:{exc}")
            auto.SendKeys("{Ctrl}a")
            time.sleep(0.04)
            auto.SendKeys("{Delete}")
            time.sleep(0.04)
            auto.SendKeys(dt._escape_send_keys(value), interval=0.02, waitTime=0.01)
            time.sleep(0.12)
            filled_via = "sendkeys_inner_edit" if edit is not None else "sendkeys_control"
            steps.append(filled_via)

        try:
            current = target.GetValuePattern().Value
        except Exception:
            current = None

    # Commit the typed value inside the combo before clicking dialog OK.
    try:
        auto.SendKeys("{Tab}")
        steps.append("tab_commit")
        time.sleep(0.15)
    except Exception as exc:
        steps.append(f"tab_commit_err:{exc}")

    return {
        "text": value,
        "selector": selector,
        "target": "inner_edit" if edit is not None else "control",
        "filled_via": filled_via,
        "current_value": current,
        "steps": steps,
    }


WPS_FONT_DIALOG_OK_NAMES: tuple[str, ...] = ("确定", "OK", "Ok")


def set_wps_font_size(
    dt,
    size: str | int | float,
    *,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Set absolute font size (points) via the WPS font dialog (Ctrl+D).

    OOXML stores half-points (30pt → w:sz=60). Relative grow/shrink remains
    on DesktopTool.apply_format; this path is WPS-specific dialog UIA.
    """
    import time

    size_str = str(size).strip()
    if not size_str:
        raise ValueError("set_wps_font_size requires a non-empty size")

    mode = (select or "line").strip().lower()
    selection = _select_range(
        dt,
        line=line,
        paragraph=paragraph,
        select=mode,
        focus_document_first=focus_document_first,
    )

    dt.press("Ctrl+D")
    time.sleep(0.7)
    try:
        dt.wait_for_name("字体", timeout_s=timeout_s)
        dialog_open = True
    except Exception as exc:
        dialog_open = False
        raise RuntimeError(f"WPS font dialog did not open after Ctrl+D: {exc}") from exc

    size_ctrl = None
    size_how = None
    last_err: Exception | None = None
    for sel in WPS_FONT_SIZE_SELECTORS:
        try:
            size_ctrl = dt.find_control(sel, timeout_s=min(1.5, timeout_s))
            size_how = sel
            break
        except Exception as exc:
            last_err = exc
            continue
    if size_ctrl is None:
        try:
            dt.press("Esc")
        except Exception:
            pass
        raise RuntimeError(
            f"FontSize control not found in font dialog "
            f"(tried {WPS_FONT_SIZE_SELECTORS}); last={last_err}"
        )

    # Numeric point sizes (18/30/10.5...) are free text in FontSize. Do NOT
    # expand the dropdown first: the WPS list often only exposes visible items
    # up to 14, and a failed ListItem search leaves focus in the popup so the
    # text stays at the old Chinese size (e.g. 五号).
    def _is_numeric_size(value: str) -> bool:
        try:
            float(value)
            return True
        except Exception:
            return False

    list_pick: dict[str, Any] | None = None
    fill: dict[str, Any] | None = None
    if _is_numeric_size(size_str):
        fill = _fill_combo_or_edit_text(
            dt,
            size_ctrl,
            size_str,
            selector=size_how,
            timeout_s=timeout_s,
        )
    else:
        try:
            size_ctrl.Click()
            time.sleep(0.2)
            list_pick = _wps_pick_list_item(dt, size_str, timeout_s=min(1.5, timeout_s))
        except Exception as exc:
            list_pick = {"error": str(exc)}
        if not list_pick.get("method"):
            fill = _fill_combo_or_edit_text(
                dt,
                size_ctrl,
                size_str,
                selector=size_how,
                timeout_s=timeout_s,
            )

    applied = _combo_fill_succeeded(fill, size_str) or _list_pick_succeeded(list_pick)
    if not applied:
        try:
            dt.press("Esc")
        except Exception:
            pass
        raise RuntimeError(
            f"Could not apply font size {size_str!r} in WPS font dialog combo {size_how}; "
            f"fill={fill}; list_pick={list_pick}"
        )

    try:
        ok_info = _wps_confirm_font_dialog(dt, timeout_s=2.0)
    except Exception as exc:
        try:
            dt.press("Esc")
        except Exception:
            pass
        raise RuntimeError(f"Could not confirm font dialog: {exc}") from exc

    time.sleep(0.35)
    # Dismiss if dialog still open
    try:
        dt.press("Esc")
        time.sleep(0.1)
    except Exception:
        pass

    return {
        "size": size_str,
        "selection": selection,
        "dialog_open": dialog_open,
        "size_control": size_how,
        "fill": fill,
        "list_pick": list_pick,
        "applied": applied,
        "ok": ok_info,
        "method": "ctrl_d_font_dialog_size",
    }


# Proven on WPS 12 CN (2026-07-12): Ctrl+D → Name=中文字体(T) ComboBox → 确定
# OOXML: w:rFonts w:eastAsia="黑体"
WPS_FONT_NAME_SELECTORS: tuple[str, ...] = (
    "Name=中文字体(T),ControlType=ComboBox",
    "Name=中文字体(T)",
    "Name=西文字体(X),ControlType=ComboBox",
    "Name=西文字体(X)",
)


def set_wps_font_name(
    dt,
    font: str,
    *,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
    prefer_chinese: bool = True,
) -> dict[str, Any]:
    """Set font name via the WPS font dialog (Ctrl+D).

    Default targets Chinese font ComboBox (中文字体). Set prefer_chinese=False
    to try 西文字体 first. Verified: fill_control_text + 确定 → eastAsia in OOXML.
    """
    import time

    font_str = str(font).strip()
    if not font_str:
        raise ValueError("set_wps_font_name requires a non-empty font name")

    mode = (select or "line").strip().lower()
    selection: dict[str, Any]
    if mode == "all":
        selection = dt.select_all(focus_document_first=focus_document_first)
    elif mode == "paragraph":
        selection = dt.select_paragraph(
            1 if paragraph is None else int(paragraph),
            focus_document_first=focus_document_first,
        )
    elif mode == "none":
        if focus_document_first:
            dt.focus_document()
        selection = {"selected": "none"}
    else:
        selection = dt.select_line(
            1 if line is None else int(line),
            focus_document_first=focus_document_first,
        )

    dt.press("Ctrl+D")
    time.sleep(0.7)
    try:
        dt.wait_for_name("字体", timeout_s=timeout_s)
        dialog_open = True
    except Exception as exc:
        dialog_open = False
        raise RuntimeError(f"WPS font dialog did not open after Ctrl+D: {exc}") from exc

    selectors = WPS_FONT_NAME_SELECTORS
    if not prefer_chinese:
        selectors = tuple(reversed(WPS_FONT_NAME_SELECTORS))

    font_ctrl = None
    font_how = None
    last_err: Exception | None = None
    for sel in selectors:
        try:
            font_ctrl = dt.find_control(sel, timeout_s=min(1.5, timeout_s))
            font_how = sel
            break
        except Exception as exc:
            last_err = exc
            continue
    if font_ctrl is None:
        try:
            dt.press("Esc")
        except Exception:
            pass
        raise RuntimeError(
            f"Font name ComboBox not found in font dialog "
            f"(tried {selectors}); last={last_err}"
        )

    fill = dt.fill_control_text(
        font_str,
        control=font_ctrl,
        selector=font_how,
        timeout_s=timeout_s,
    )

    # If ValuePattern readable and mismatched, try ListItem pick then re-fill
    current = fill.get("current_value")
    list_pick: dict[str, Any] | None = None
    if current is not None and font_str not in str(current):
        try:
            font_ctrl.Click()
            time.sleep(0.2)
        except Exception:
            pass
        try:
            item = dt.find_control(
                f"Name={font_str},ControlType=ListItem",
                timeout_s=1.2,
            )
            try:
                item.GetSelectionItemPattern().Select()
                list_pick = {"method": "SelectionItem", "name": font_str}
            except Exception:
                item.Click()
                list_pick = {"method": "Click", "name": font_str}
        except Exception as exc:
            list_pick = {"method": None, "error": str(exc)}
        if list_pick and list_pick.get("method"):
            fill = dt.fill_control_text(
                font_str,
                control=font_ctrl,
                selector=font_how,
                timeout_s=timeout_s,
            )

    applied = _combo_fill_succeeded(fill, font_str) or _list_pick_succeeded(list_pick)
    if not applied:
        try:
            dt.press("Esc")
        except Exception:
            pass
        raise RuntimeError(
            f"Could not apply font name {font_str!r} in WPS font dialog combo {font_how}; "
            f"fill={fill}; list_pick={list_pick}"
        )

    ok_info: dict[str, Any] | None = None
    for name in WPS_FONT_DIALOG_OK_NAMES:
        try:
            ok_info = dt.click_name(name, control_type="Button", timeout_s=2.0)
            ok_info = {"ok": True, "name": name, **ok_info}
            break
        except Exception:
            continue
    if ok_info is None:
        try:
            dt.press("Enter")
            ok_info = {"ok": True, "name": None, "method": "Enter"}
        except Exception as exc:
            try:
                dt.press("Esc")
            except Exception:
                pass
            raise RuntimeError(f"Could not confirm font dialog: {exc}") from exc

    time.sleep(0.35)
    try:
        dt.press("Esc")
        time.sleep(0.1)
    except Exception:
        pass

    return {
        "font": font_str,
        "selection": selection,
        "dialog_open": dialog_open,
        "font_control": font_how,
        "fill": fill,
        "list_pick": list_pick,
        "applied": applied,
        "ok": ok_info,
        "method": "ctrl_d_font_dialog",
    }


def _wps_confirm_font_dialog(dt, timeout_s: float = 2.0) -> dict[str, Any]:
    ok_info: dict[str, Any] | None = None
    for name in WPS_FONT_DIALOG_OK_NAMES:
        try:
            raw = dt.click_name(name, control_type="Button", timeout_s=timeout_s)
            ok_info = {"ok": True, "name": name, **raw}
            break
        except Exception:
            continue
    if ok_info is None:
        dt.press("Enter")
        ok_info = {"ok": True, "name": None, "method": "Enter"}
    import time
    time.sleep(0.35)
    try:
        dt.press("Esc")
        time.sleep(0.1)
    except Exception:
        pass
    return ok_info


def _wps_pick_list_item(dt, item_name: str, *, timeout_s: float = 1.5) -> dict[str, Any]:
    import time
    sel = f"Name={item_name},ControlType=ListItem"
    item = dt.find_control(sel, timeout_s=timeout_s)
    try:
        item.GetSelectionItemPattern().Select()
        return {"method": "SelectionItem", "name": item_name}
    except Exception:
        item.Click()
        time.sleep(0.12)
        return {"method": "Click", "name": item_name}


def _combo_fill_succeeded(fill: dict[str, Any] | None, expected: str) -> bool:
    if not fill or fill.get("error") or not fill.get("filled_via"):
        return False
    current = fill.get("current_value")
    if current is not None and expected not in str(current):
        return False
    return True


def _list_pick_succeeded(list_pick: dict[str, Any] | None) -> bool:
    return bool(list_pick and list_pick.get("method") and not list_pick.get("error"))


def set_wps_font_dialog_combo(
    dt,
    *,
    combo_selectors: tuple[str, ...],
    value: str,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
    pick_list_item: bool = True,
) -> dict[str, Any]:
    """Ctrl+D → open combo → fill or ListItem pick → 确定. Same tree as font/size/name."""
    import time

    val = str(value).strip()
    if not val:
        raise ValueError("set_wps_font_dialog_combo requires non-empty value")

    selection = _select_range(
        dt,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
    )
    dt.press("Ctrl+D")
    time.sleep(0.7)
    dt.wait_for_name("字体", timeout_s=timeout_s)

    combo = None
    how = None
    last_err: Exception | None = None
    for sel in combo_selectors:
        try:
            combo = dt.find_control(sel, timeout_s=min(1.5, timeout_s))
            how = sel
            break
        except Exception as exc:
            last_err = exc
    if combo is None:
        dt.press("Esc")
        raise RuntimeError(f"Combo not found {combo_selectors}; last={last_err}")

    try:
        combo.Click()
        time.sleep(0.25)
    except Exception:
        pass

    fill: dict[str, Any] | None = None
    list_pick: dict[str, Any] | None = None
    try:
        fill = dt.fill_control_text(val, control=combo, selector=how, timeout_s=timeout_s)
    except Exception as exc:
        fill = {"error": str(exc)}

    if pick_list_item:
        try:
            list_pick = _wps_pick_list_item(dt, val, timeout_s=min(1.5, timeout_s))
        except Exception as exc:
            list_pick = {"error": str(exc)}

    applied = _combo_fill_succeeded(fill, val) or _list_pick_succeeded(list_pick)
    if not applied:
        try:
            dt.press("Esc")
        except Exception:
            pass
        raise RuntimeError(
            f"Could not apply {val!r} in WPS font dialog combo {how}; "
            f"fill={fill}; list_pick={list_pick}"
        )

    ok_info = _wps_confirm_font_dialog(dt, timeout_s=2.0)
    return {
        "value": val,
        "selection": selection,
        "combo_control": how,
        "fill": fill,
        "list_pick": list_pick,
        "applied": applied,
        "ok": ok_info,
        "method": "ctrl_d_font_dialog_combo",
    }


WPS_FONT_STYLE_SELECTORS: tuple[str, ...] = (
    "Name=FontStyleList,ControlType=ComboBox",
    "Name=字形(L),ControlType=ComboBox",
    "Name=字形(Y),ControlType=ComboBox",
    "Name=FontStyle",
)

WPS_FONT_STYLE_ALIASES: dict[str, str] = {
    "regular": "常规",
    "normal": "常规",
    "bold": "加粗",
    "italic": "倾斜",
    "oblique": "倾斜",
    "bold_italic": "加粗 倾斜",
    "bolditalic": "加粗 倾斜",
}


def set_wps_font_style(
    dt,
    style: str,
    *,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    key = str(style).strip().lower().replace(" ", "_")
    val = WPS_FONT_STYLE_ALIASES.get(key, str(style).strip())
    return set_wps_font_dialog_combo(
        dt,
        combo_selectors=WPS_FONT_STYLE_SELECTORS,
        value=val,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
        timeout_s=timeout_s,
    )


WPS_CHINESE_SIZE_SELECTORS: tuple[str, ...] = (
    "Name=FontSizeList,ControlType=ComboBox",
    "Name=字号(Z),ControlType=ComboBox",
    "Name=字号(S),ControlType=ComboBox",
    "Name=FontSize",
)


def set_wps_chinese_font_size(
    dt,
    size_name: str,
    *,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Chinese catalog size (初号/小四/二号…) via ListItem in font dialog."""
    return set_wps_font_dialog_combo(
        dt,
        combo_selectors=WPS_CHINESE_SIZE_SELECTORS,
        value=str(size_name).strip(),
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
        timeout_s=timeout_s,
    )


WPS_WESTERN_FONT_SELECTORS: tuple[str, ...] = (
    "Name=西文字体(X),ControlType=ComboBox",
    "Name=西文字体(X)",
)


def set_wps_western_font_name(
    dt,
    font: str,
    *,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    return set_wps_font_dialog_combo(
        dt,
        combo_selectors=WPS_WESTERN_FONT_SELECTORS,
        value=str(font).strip(),
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
        timeout_s=timeout_s,
    )


WPS_EMPHASIS_SELECTORS: tuple[str, ...] = (
    "Name=着重号&,ControlType=ComboBox",
    "Name=着重号&,ControlType=Group",
)


def set_wps_emphasis_mark(
    dt,
    mark: str,
    *,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    aliases = {"none": "(无)", "dot": ".", "顿号": "、"}
    val = aliases.get(str(mark).strip().lower(), str(mark).strip())
    return set_wps_font_dialog_combo(
        dt,
        combo_selectors=WPS_EMPHASIS_SELECTORS,
        value=val,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
        timeout_s=timeout_s,
    )


WPS_FONT_EFFECT_CHECKBOXES: dict[str, str] = {
    "strikethrough": "删除线(K)",
    "strike": "删除线(K)",
    "double_strikethrough": "双删除线(G)",
    "superscript": "上标(P)",
    "subscript": "下标(B)",
    "all_caps": "全部大写字母(A)",
    "small_caps": "小型大写字母(M)",
    "hidden": "隐藏文字(H)",
}


def set_wps_font_effect(
    dt,
    effect: str,
    *,
    enabled: bool = True,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "line",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Toggle a font dialog checkbox under 效果."""
    import time

    key = str(effect).strip().lower().replace(" ", "_")
    cb_name = WPS_FONT_EFFECT_CHECKBOXES.get(key)
    if not cb_name:
        raise ValueError(f"Unknown font effect {effect!r}; known={list(WPS_FONT_EFFECT_CHECKBOXES)}")

    selection = _select_range(
        dt,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
    )
    dt.press("Ctrl+D")
    time.sleep(0.7)
    dt.wait_for_name("字体", timeout_s=timeout_s)
    cb = dt.find_control(f"Name={cb_name},ControlType=CheckBox", timeout_s=timeout_s)
    try:
        toggle = cb.GetTogglePattern()
        current = toggle.CurrentToggleState
        want_on = 1 if enabled else 0
        if current != want_on:
            toggle.Toggle()
    except Exception:
        cb.Click()
    time.sleep(0.15)
    ok_info = _wps_confirm_font_dialog(dt)
    return {
        "effect": key,
        "checkbox": cb_name,
        "enabled": enabled,
        "selection": selection,
        "ok": ok_info,
        "method": "ctrl_d_font_dialog_checkbox",
    }


# Proven on WPS 12 CN (2026-07-12): Alt+O, P → 段落 dialog
# 行距 ListItem "1.5 倍行距" → OOXML w:spacing w:line=360 w:lineRule=auto
# 特殊格式 "首行缩进" → OOXML w:ind w:firstLine / firstLineChars
WPS_PARAGRAPH_OPEN_SEQUENCES: tuple[tuple[tuple[str, float], ...], ...] = (
    (("Alt+O", 0.35), ("P", 0.6)),
    (("Alt+O", 0.35), ("P", 0.6)),
    (("Ctrl+Shift+M", 0.7),),
)

WPS_LINE_SPACING_ALIASES: dict[str, tuple[str, ...]] = {
    "single": ("单倍行距", "单倍"),
    "1": ("单倍行距", "单倍"),
    "1.0": ("单倍行距", "单倍"),
    "1.5": ("1.5 倍行距", "1.5倍行距", "1.5 倍"),
    "1.5x": ("1.5 倍行距", "1.5倍行距"),
    "double": ("2 倍行距", "2倍行距", "双倍行距"),
    "2": ("2 倍行距", "2倍行距"),
    "2.0": ("2 倍行距", "2倍行距"),
    "multiple": ("多倍行距",),
    "exact": ("固定值",),
    "fixed": ("固定值",),
}

WPS_PARAGRAPH_OK_NAMES: tuple[str, ...] = ("确定", "OK", "Ok")


def _select_range(
    dt,
    *,
    line: int | None,
    paragraph: int | None,
    select: str,
    focus_document_first: bool,
) -> dict[str, Any]:
    mode = (select or "paragraph").strip().lower()
    if mode == "all":
        return dt.select_all(focus_document_first=focus_document_first)
    if mode == "line":
        return dt.select_line(
            1 if line is None else int(line),
            focus_document_first=focus_document_first,
        )
    if mode == "none":
        if focus_document_first:
            dt.focus_document()
        return {"selected": "none"}
    if mode == "paragraph":
        return dt.select_paragraph(
            1 if paragraph is None else int(paragraph),
            focus_document_first=focus_document_first,
        )
    raise ValueError(f"Unknown select mode {select!r}; use line|paragraph|all|none")


def _reselect_paragraph_before_dialog(
    dt,
    *,
    line: int | None,
    paragraph: int | None,
    select: str,
    focus_document_first: bool,
) -> dict[str, Any]:
    """Select the target immediately before opening the paragraph dialog."""
    import time

    sel = _select_range(
        dt,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
    )
    time.sleep(0.45)
    return sel


def _open_wps_paragraph_dialog(dt, *, timeout_s: float = 5.0, retry_select=None) -> dict[str, Any]:
    """Open 段落 dialog while preserving the active selection between retries."""
    import time

    last_err: Exception | None = None
    for index, seq in enumerate(WPS_PARAGRAPH_OPEN_SEQUENCES):
        if index > 0:
            try:
                dt.press("Esc")
                time.sleep(0.15)
            except Exception:
                pass
            if retry_select is not None:
                retry_select()
        time.sleep(0.05)
        for keys, pause in seq:
            dt.press(keys)
            time.sleep(pause)
        deadline = time.time() + min(1.8, timeout_s)
        while time.time() < deadline:
            root = _find_wps_paragraph_dialog_root(dt)
            if root is not None:
                try:
                    seen = (root.Name or "").strip() or "KxWpsParagraphDlg"
                except Exception:
                    seen = "KxWpsParagraphDlg"
                return {"opened": True, "method": seq, "seen": seen, "attempt": index + 1}
            time.sleep(0.1)
    try:
        dt.press("Esc")
    except Exception:
        pass
    raise RuntimeError(f"WPS paragraph dialog did not open; last={last_err}")


def _click_list_item_names(dt, names: tuple[str, ...] | list[str], *, timeout_s: float = 1.5, strict: bool = False) -> dict[str, Any]:
    last_err: Exception | None = None
    control_types: tuple[str | None, ...] = ("ListItem", "MenuItem") if strict else ("ListItem", "MenuItem", None)
    for name in names:
        if not name:
            continue
        for ctype in control_types:
            try:
                if ctype:
                    info = dt.click_name(str(name), control_type=ctype, timeout_s=timeout_s)
                else:
                    info = dt.click_name(str(name), timeout_s=timeout_s)
                return {"name": name, "control_type": ctype, **info}
            except Exception as exc:
                last_err = exc
                continue
        try:
            item = dt.find_control(f"Name={name},ControlType=ListItem", timeout_s=timeout_s)
            try:
                item.GetSelectionItemPattern().Select()
                return {"name": name, "method": "SelectionItem"}
            except Exception:
                item.Click()
                return {"name": name, "method": "Click"}
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(f"List item not found among {names}; last={last_err}")


WPS_ALIGNMENT_ALIASES: dict[str, tuple[str, ...]] = {
    "left": ("左对齐",),
    "center": ("居中对齐",),
    "centre": ("居中对齐",),
    "right": ("右对齐",),
    "justify": ("两端对齐",),
    "distributed": ("分散对齐",),
    "both": ("两端对齐",),
}

WPS_PARAGRAPH_ALIGNMENT_SELECTORS: tuple[str, ...] = (
    "Name=对齐方式(G),ControlType=ComboBox",
    "Name=对齐方式(G)",
)

WPS_PARAGRAPH_SPECIAL_SELECTORS: tuple[str, ...] = (
    "Name=特殊格式(S),ControlType=ComboBox",
    "Name=特殊格式(S)",
)

WPS_OUTLINE_LEVEL_SELECTORS: tuple[str, ...] = (
    "Name=大纲级别(O),ControlType=ComboBox",
    "Name=大纲级别(O)",
)

# KDDoubleSpinBox under KDUnitCtrl (probe: Sp_BeforePargraph typo in WPS UIA Name)
WPS_PARA_SPINNER_NAMES: dict[str, str] = {
    "space_before": "Sp_BeforePargraph",
    "space_after": "Sp_AfterPargraph",
    "indent_left": "Sp_BeforeText",
    "indent_right": "Sp_AfterText",
}


def _wps_outline_list_name(level: str | int) -> str:
    s = str(level).strip().lower()
    if s in ("0", "body", "正文", "正文文本", "normal"):
        return "正文文本"
    n = int(float(s))
    if n < 1 or n > 9:
        raise ValueError(f"outline_level must be 0-9 or body, got {level!r}")
    return f"{n} 级"


def _find_wps_paragraph_dialog_root(dt) -> Any | None:
    """Return the actual WPS paragraph dialog root, if it is present."""
    window = dt._ensure_window()

    def walk(ctrl: Any, depth: int = 0) -> Any | None:
        if depth > 12:
            return None
        try:
            name = (ctrl.Name or "").strip() if ctrl.Name else ""
            cls = str(getattr(ctrl, "ClassName", "") or "")
            ctype = str(getattr(ctrl, "ControlTypeName", "") or "")
        except Exception:
            return None
        if cls == "KxWpsParagraphDlg" or (name == "段落" and "Window" in ctype):
            return ctrl
        try:
            for ch in ctrl.GetChildren() or []:
                hit = walk(ch, depth + 1)
                if hit is not None:
                    return hit
        except Exception:
            pass
        return None

    return walk(window)


def _wps_paragraph_dialog_root(dt) -> Any:
    """Prefer KxWpsParagraphDlg subtree and fail if the paragraph dialog is absent."""
    root = _find_wps_paragraph_dialog_root(dt)
    if root is None:
        raise RuntimeError("WPS paragraph dialog root not found")
    return root


def _wps_find_spinner_by_name(dt, uia_name: str) -> Any:
    """Find KDDoubleSpinBox under paragraph dialog (Name may be on Group or Spinner)."""
    root = _wps_paragraph_dialog_root(dt)

    def walk(ctrl: Any, depth: int = 0) -> Any | None:
        if depth > 28:
            return None
        try:
            name = (ctrl.Name or "").strip() if ctrl.Name else ""
            cls = str(getattr(ctrl, "ClassName", "") or "")
            ctype = str(ctrl.ControlTypeName or "")
        except Exception:
            return None
        if name == uia_name and (
            "Spinner" in ctype or "KDDoubleSpinBox" in cls or "KDUnitCtrl" in cls
        ):
            if "KDDoubleSpinBox" in cls or "Spinner" in ctype:
                return ctrl
            if "KDUnitCtrl" in cls:
                for ch in ctrl.GetChildren() or []:
                    try:
                        ccls = str(getattr(ch, "ClassName", "") or "")
                        cty = str(ch.ControlTypeName or "")
                        if "KDDoubleSpinBox" in ccls or "Spinner" in cty:
                            return ch
                    except Exception:
                        continue
        try:
            for ch in ctrl.GetChildren() or []:
                hit = walk(ch, depth + 1)
                if hit is not None:
                    return hit
        except Exception:
            pass
        return None

    hit = walk(root)
    if hit is None:
        raise RuntimeError(f"Paragraph spinner {uia_name!r} not found in dialog tree")
    return hit


def _wps_fill_unit_spinner(
    dt,
    uia_name: str,
    value: str | int | float,
    *,
    unit: str | None = None,
    timeout_s: float = 2.0,
) -> dict[str, Any]:
    """Fill kd::expand::KDDoubleSpinBox (段前/段后/文本之前/之后)."""
    import time

    val_str = str(value).strip()
    spin = _wps_find_spinner_by_name(dt, uia_name)
    how = f"walk:{uia_name}"
    fill = dt.fill_control_text(val_str, control=spin, selector=how, timeout_s=timeout_s)
    # Default unit is already 磅 for 段前/段后; skip unit dropdown (can hang UIA).
    unit_info = None
    if unit and unit not in ("磅", "pt", "point"):
        try:
            grp = dt.find_control(f"Name={uia_name},ControlType=Group", timeout_s=1.0)
            for ch in grp.GetChildren() or []:
                try:
                    cls = str(getattr(ch, "ClassName", "") or "")
                    if "KDUnitButton" in cls or "Button" in str(ch.ControlTypeName or ""):
                        ch.Click()
                        time.sleep(0.2)
                        break
                except Exception:
                    continue
            unit_info = _click_list_item_names(dt, (unit,), timeout_s=0.9, strict=True)
            fill = dt.fill_control_text(val_str, control=spin, selector=how, timeout_s=timeout_s)
        except Exception as exc:
            raise RuntimeError(f"Could not select requested unit {unit!r}: {exc}") from exc
    return {"name": uia_name, "fill": fill, "unit": unit_info}


def _wps_paragraph_combo_pick(
    dt,
    combo_selectors: tuple[str, ...],
    list_names: tuple[str, ...] | list[str],
    *,
    timeout_s: float = 1.5,
) -> dict[str, Any]:
    import time

    combo = None
    how = None
    for sel in combo_selectors:
        try:
            combo = dt.find_control(sel, timeout_s=min(1.5, timeout_s))
            how = sel
            break
        except Exception:
            continue
    if combo is None:
        raise RuntimeError(f"Paragraph combo not found among selectors: {combo_selectors}")
    try:
        combo.Click()
        time.sleep(0.25)
    except Exception:
        pass
    return {
        "combo": how,
        "pick": _click_list_item_names(dt, list_names, timeout_s=1.2, strict=True),
    }


def set_wps_paragraph(
    dt,
    *,
    line_spacing: str | None = None,
    first_line_indent: bool | None = None,
    special_format: str | None = None,
    alignment: str | None = None,
    outline_level: str | int | None = None,
    space_before: str | int | float | None = None,
    space_after: str | int | float | None = None,
    indent_left: str | int | float | None = None,
    indent_right: str | int | float | None = None,
    indent_unit: str | None = None,
    space_unit: str | None = None,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "paragraph",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Set paragraph attributes via the WPS paragraph dialog (Alt+O, P)."""
    import time

    if (
        line_spacing is None
        and first_line_indent is None
        and special_format is None
        and alignment is None
        and outline_level is None
        and space_before is None
        and space_after is None
        and indent_left is None
        and indent_right is None
    ):
        raise ValueError(
            "set_wps_paragraph requires at least one of: line_spacing, alignment, "
            "first_line_indent, special_format, outline_level, space_before, "
            "space_after, indent_left, indent_right"
        )

    selection = _reselect_paragraph_before_dialog(
        dt,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
    )

    def _retry_selection() -> None:
        nonlocal selection
        selection = _reselect_paragraph_before_dialog(
            dt,
            line=line,
            paragraph=paragraph,
            select=select,
            focus_document_first=focus_document_first,
        )

    try:
        dt.focus_window_only()
    except Exception:
        pass
    time.sleep(0.12)
    open_info = _open_wps_paragraph_dialog(dt, timeout_s=timeout_s, retry_select=_retry_selection)
    time.sleep(0.3)

    alignment_info: dict[str, Any] | None = None
    if alignment is not None and str(alignment).strip() != "":
        key = str(alignment).strip().lower()
        names = WPS_ALIGNMENT_ALIASES.get(key, (str(alignment).strip(),))
        alignment_info = _wps_paragraph_combo_pick(
            dt, WPS_PARAGRAPH_ALIGNMENT_SELECTORS, names, timeout_s=timeout_s
        )
        time.sleep(0.2)

    outline_info: dict[str, Any] | None = None
    if outline_level is not None and str(outline_level).strip() != "":
        ol_name = _wps_outline_list_name(outline_level)
        outline_info = _wps_paragraph_combo_pick(
            dt, WPS_OUTLINE_LEVEL_SELECTORS, (ol_name,), timeout_s=timeout_s
        )
        time.sleep(0.2)

    space_before_info = None
    if space_before is not None and str(space_before).strip() != "":
        space_before_info = _wps_fill_unit_spinner(
            dt,
            WPS_PARA_SPINNER_NAMES["space_before"],
            space_before,
            unit=space_unit or "磅",
            timeout_s=timeout_s,
        )
        time.sleep(0.15)

    space_after_info = None
    if space_after is not None and str(space_after).strip() != "":
        space_after_info = _wps_fill_unit_spinner(
            dt,
            WPS_PARA_SPINNER_NAMES["space_after"],
            space_after,
            unit=space_unit or "磅",
            timeout_s=timeout_s,
        )
        time.sleep(0.15)

    indent_left_info = None
    if indent_left is not None and str(indent_left).strip() != "":
        indent_left_info = _wps_fill_unit_spinner(
            dt,
            WPS_PARA_SPINNER_NAMES["indent_left"],
            indent_left,
            unit=indent_unit or "字符",
            timeout_s=timeout_s,
        )
        time.sleep(0.15)

    indent_right_info = None
    if indent_right is not None and str(indent_right).strip() != "":
        indent_right_info = _wps_fill_unit_spinner(
            dt,
            WPS_PARA_SPINNER_NAMES["indent_right"],
            indent_right,
            unit=indent_unit or "字符",
            timeout_s=timeout_s,
        )
        time.sleep(0.15)

    spacing_info: dict[str, Any] | None = None
    if line_spacing is not None and str(line_spacing).strip() != "":
        raw = str(line_spacing).strip()
        alias_key = raw.lower().strip()
        compact = alias_key.replace(" ", "")
        candidates: list[str] = []
        # Prefer exact WPS ListItem labels first (aliases expand to Chinese names).
        if alias_key in WPS_LINE_SPACING_ALIASES:
            candidates.extend(WPS_LINE_SPACING_ALIASES[alias_key])
        for k, vals in WPS_LINE_SPACING_ALIASES.items():
            if compact == k.replace(" ", "") or compact in {v.replace(" ", "") for v in vals}:
                candidates.extend(vals)
        if compact in ("1.5", "1.5x", "1.5倍", "1.5倍行距"):
            candidates.extend(WPS_LINE_SPACING_ALIASES["1.5"])
        candidates.append(raw)
        candidates = list(dict.fromkeys(candidates))

        combo = None
        combo_how = None
        for sel in (
            "Name=行距(N),ControlType=ComboBox",
            "Name=行距(N)",
            "Name=行距,ControlType=ComboBox",
        ):
            try:
                combo = dt.find_control(sel, timeout_s=min(1.5, timeout_s))
                combo_how = sel
                break
            except Exception:
                continue
        if combo is not None:
            try:
                combo.Click()
                time.sleep(0.25)
            except Exception:
                pass
        else:
            try:
                dt.click_name("行距(N)", control_type="ComboBox", timeout_s=1.5)
                time.sleep(0.25)
            except Exception:
                try:
                    dt.click_name("行距", timeout_s=1.0)
                    time.sleep(0.25)
                except Exception:
                    pass
        spacing_info = {
            "combo": combo_how,
            "candidates": candidates,
            "pick": _click_list_item_names(dt, candidates, timeout_s=1.2, strict=True),
        }
        time.sleep(0.2)

    indent_info: dict[str, Any] | None = None
    special_pick: tuple[str, ...] | None = None
    if first_line_indent is True:
        special_pick = ("首行缩进",)
    elif first_line_indent is False:
        special_pick = ("(无)", "无")
    elif special_format is not None and str(special_format).strip() != "":
        sf = str(special_format).strip().lower()
        if sf in ("hanging", "悬挂", "悬挂缩进"):
            special_pick = ("悬挂缩进",)
        else:
            special_pick = (str(special_format).strip(),)
    if special_pick:
        indent_info = {
            "special_combo": WPS_PARAGRAPH_SPECIAL_SELECTORS[0],
            **_wps_paragraph_combo_pick(
                dt, WPS_PARAGRAPH_SPECIAL_SELECTORS, special_pick, timeout_s=timeout_s
            ),
        }
        time.sleep(0.2)

    ok_info: dict[str, Any] | None = None
    for name in WPS_PARAGRAPH_OK_NAMES:
        try:
            ok_info = dt.click_name(name, control_type="Button", timeout_s=2.0)
            ok_info = {"ok": True, "name": name, **ok_info}
            break
        except Exception:
            continue
    if ok_info is None:
        try:
            dt.press("Enter")
            ok_info = {"ok": True, "method": "Enter"}
        except Exception as exc:
            try:
                dt.press("Esc")
            except Exception:
                pass
            raise RuntimeError(f"Could not confirm paragraph dialog: {exc}") from exc

    time.sleep(0.3)
    try:
        dt.press("Esc")
        time.sleep(0.1)
    except Exception:
        pass

    return {
        "selection": selection,
        "pre_dialog_selection": selection,
        "open": open_info,
        "alignment": alignment,
        "alignment_info": alignment_info,
        "outline_level": outline_level,
        "outline_info": outline_info,
        "space_before": space_before,
        "space_before_info": space_before_info,
        "space_after": space_after,
        "space_after_info": space_after_info,
        "indent_left": indent_left,
        "indent_left_info": indent_left_info,
        "indent_right": indent_right,
        "indent_right_info": indent_right_info,
        "line_spacing": line_spacing,
        "spacing": spacing_info,
        "first_line_indent": first_line_indent,
        "special_format": special_format,
        "indent": indent_info,
        "ok": ok_info,
        "method": "alt_o_p_paragraph_dialog",
    }
