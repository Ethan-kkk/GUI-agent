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
            try:
                dt.attach_window(
                    name_re=name_re,
                    timeout_s=2.0,
                    _score_fn=wps_window_score,
                )
            except Exception:
                pass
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

# Proven on WPS 12 CN (2026-07-11): Ctrl+D → Name=FontSize Edit → 确定
WPS_FONT_SIZE_SELECTORS: tuple[str, ...] = (
    "Name=FontSize",
    "AutomationId=FontSize",
    "Name=字号(S),ControlType=ComboBox",
    "Name=字号(Z),ControlType=ComboBox",
    "Name=字号,ControlType=ComboBox",
)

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

    fill = dt.fill_control_text(
        size_str,
        control=size_ctrl,
        selector=size_how,
        timeout_s=timeout_s,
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
        "ok": ok_info,
        "method": "ctrl_d_font_dialog",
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
        "ok": ok_info,
        "method": "ctrl_d_font_dialog",
    }


# Proven on WPS 12 CN (2026-07-12): Alt+O, P → 段落 dialog
# 行距 ListItem "1.5 倍行距" → OOXML w:spacing w:line=360 w:lineRule=auto
# 特殊格式 "首行缩进" → OOXML w:ind w:firstLine / firstLineChars
WPS_PARAGRAPH_OPEN_SEQUENCES: tuple[tuple[tuple[str, float], ...], ...] = (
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
    return dt.select_paragraph(
        1 if paragraph is None else int(paragraph),
        focus_document_first=focus_document_first,
    )


def _open_wps_paragraph_dialog(dt, *, timeout_s: float = 5.0) -> dict[str, Any]:
    import time

    last_err: Exception | None = None
    for seq in WPS_PARAGRAPH_OPEN_SEQUENCES:
        try:
            dt.press("Esc")
            time.sleep(0.1)
        except Exception:
            pass
        if True:
            try:
                dt.focus_document()
            except Exception:
                pass
        for keys, pause in seq:
            dt.press(keys)
            time.sleep(pause)
        for name in ("段落", "行距", "行距(N)", "缩进和间距(I)"):
            try:
                dt.wait_for_name(name, timeout_s=min(1.8, timeout_s))
                return {"opened": True, "method": seq, "seen": name}
            except Exception as exc:
                last_err = exc
                continue
    raise RuntimeError(f"WPS paragraph dialog did not open; last={last_err}")


def _click_list_item_names(dt, names: tuple[str, ...] | list[str], *, timeout_s: float = 1.5) -> dict[str, Any]:
    last_err: Exception | None = None
    for name in names:
        if not name:
            continue
        for ctype in ("ListItem", "MenuItem", None):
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


def set_wps_paragraph(
    dt,
    *,
    line_spacing: str | None = None,
    first_line_indent: bool | None = None,
    line: int | None = None,
    paragraph: int | None = None,
    select: str = "paragraph",
    focus_document_first: bool = True,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Set paragraph attributes via the WPS paragraph dialog (Alt+O, P).

    line_spacing: alias (1.5 / single / double) or exact ListItem name (e.g. '1.5 倍行距')
    first_line_indent: True → 特殊格式=首行缩进; False → leave unchanged (no '无' force yet)
    """
    import time

    if line_spacing is None and first_line_indent is None:
        raise ValueError("set_wps_paragraph requires line_spacing and/or first_line_indent")

    selection = _select_range(
        dt,
        line=line,
        paragraph=paragraph,
        select=select,
        focus_document_first=focus_document_first,
    )

    open_info = _open_wps_paragraph_dialog(dt, timeout_s=timeout_s)
    time.sleep(0.25)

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
            "pick": _click_list_item_names(dt, candidates, timeout_s=1.2),
        }
        time.sleep(0.2)

    indent_info: dict[str, Any] | None = None
    if first_line_indent is True:
        special_how = None
        for sel in (
            "Name=特殊格式(S),ControlType=ComboBox",
            "Name=特殊格式(S)",
            "Name=特殊,ControlType=ComboBox",
        ):
            try:
                ctrl = dt.find_control(sel, timeout_s=min(1.5, timeout_s))
                special_how = sel
                try:
                    ctrl.Click()
                except Exception:
                    pass
                time.sleep(0.25)
                break
            except Exception:
                continue
        if special_how is None:
            try:
                dt.click_name("特殊格式(S)", control_type="ComboBox", timeout_s=1.5)
                time.sleep(0.25)
                special_how = "click_name:特殊格式(S)"
            except Exception as exc:
                raise RuntimeError(f"特殊格式 ComboBox not found: {exc}") from exc
        indent_info = {
            "special_combo": special_how,
            "pick": _click_list_item_names(dt, ("首行缩进",), timeout_s=1.2),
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
        "open": open_info,
        "line_spacing": line_spacing,
        "spacing": spacing_info,
        "first_line_indent": first_line_indent,
        "indent": indent_info,
        "ok": ok_info,
        "method": "alt_o_p_paragraph_dialog",
    }
