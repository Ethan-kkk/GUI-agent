"""Probe: set Chinese font name via Ctrl+D font dialog.

Usage:
  set PYTHONPATH=src
  python experiments/wps_font_name_probe.py
  python experiments/wps_font_name_probe.py --font 黑体
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.wps_app import (  # noqa: E402
    WPS_SAVE_AS_PROFILE,
    new_wps_blank_document,
    open_wps_writer,
)


FONT_SELECTORS = (
    "Name=中文字体(T),ControlType=ComboBox",
    "Name=中文字体(T)",
    "Name=西文字体(X),ControlType=ComboBox",
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--font", default="黑体", help="Chinese font name to set")
    p.add_argument("--line", type=int, default=1)
    p.add_argument("--out-dir", default="logs/wps_font_name_probe")
    p.add_argument("--docx-out", default="artifacts/wps/font_name_probe.docx")
    p.add_argument("--no-save", action="store_true")
    return p.parse_args()


def dismiss_banners(tool: DesktopTool) -> None:
    for name in ("不再提醒", "关闭", "取消"):
        try:
            tool.click_name(name, timeout_s=0.5)
            time.sleep(0.1)
        except Exception:
            pass


def inspect_docx_fonts(path: Path) -> dict[str, Any]:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    east_asia: list[str] = []
    ascii_fonts: list[str] = []
    h_ansi: list[str] = []
    texts: list[str] = []
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    for rfonts in root.findall(".//w:rFonts", ns):
        ea = rfonts.get(f"{{{ns['w']}}}eastAsia")
        asc = rfonts.get(f"{{{ns['w']}}}ascii")
        ha = rfonts.get(f"{{{ns['w']}}}hAnsi")
        if ea:
            east_asia.append(ea)
        if asc:
            ascii_fonts.append(asc)
        if ha:
            h_ansi.append(ha)
    for t in root.findall(".//w:t", ns):
        if t.text:
            texts.append(t.text)
    return {
        "eastAsia": sorted(set(east_asia)),
        "ascii": sorted(set(ascii_fonts)),
        "hAnsi": sorted(set(h_ansi)),
        "sample_text": "".join(texts)[:200],
    }


def try_pick_list_item(tool: DesktopTool, font: str) -> dict[str, Any] | None:
    """If dropdown is open, try select ListItem by name (exact or contains)."""
    try:
        item = tool.find_control(f"Name={font},ControlType=ListItem", timeout_s=1.2)
        try:
            item.GetSelectionItemPattern().Select()
            return {"method": "SelectionItem", "name": font}
        except Exception:
            item.Click()
            return {"method": "Click", "name": font}
    except Exception:
        pass
    # partial walk
    try:
        window = tool._ensure_window()
        hits: list[Any] = []

        def walk(ctrl: Any, depth: int = 0) -> None:
            if depth > 14 or len(hits) > 0:
                return
            try:
                name = (ctrl.Name or "").strip() if ctrl.Name else ""
                ctype = str(ctrl.ControlTypeName or "")
            except Exception:
                name = ctype = ""
            if "ListItem" in ctype and font in name:
                hits.append(ctrl)
                return
            try:
                children = ctrl.GetChildren()
            except Exception:
                children = []
            for ch in children:
                walk(ch, depth + 1)

        walk(window)
        if hits:
            item = hits[0]
            try:
                item.GetSelectionItemPattern().Select()
                return {"method": "walk_SelectionItem", "name": getattr(item, "Name", None)}
            except Exception:
                item.Click()
                return {"method": "walk_Click", "name": getattr(item, "Name", None)}
    except Exception as exc:
        return {"method": None, "error": str(exc)}
    return None


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"font": args.font, "line": args.line}

    tool = DesktopTool(DesktopToolConfig(after_launch_wait_s=2.5))
    print("=== open writer ===")
    info = open_wps_writer(tool, attach_existing=True, ensure_document=True)
    summary["window"] = info
    print(info)
    dismiss_banners(tool)

    try:
        new_wps_blank_document(tool)
        time.sleep(0.5)
    except Exception as exc:
        summary["new_doc_warn"] = str(exc)

    dismiss_banners(tool)
    print("=== seed text ===")
    tool.focus_document()
    tool.press("Ctrl+A")
    time.sleep(0.05)
    tool.press("Delete")
    time.sleep(0.1)
    body = f"字体探针目标{args.font}\n第二行默认字体\n"
    tool.type_text(body, focus_document_first=True, interval=0.02)
    time.sleep(0.3)

    print("=== select line", args.line, "===")
    sel = tool.select_line(args.line, focus_document_first=True)
    summary["selection"] = sel

    print("=== open font dialog Ctrl+D ===")
    tool.press("Ctrl+D")
    time.sleep(0.8)
    try:
        tool.wait_for_name("字体", timeout_s=4.0)
        summary["dialog_open"] = True
    except Exception as exc:
        summary["dialog_open"] = False
        summary["dialog_wait_err"] = str(exc)

    try:
        tool.screenshot(out_dir / "font_dialog.png")
    except Exception:
        pass

    font_ctrl = None
    how = None
    for sel_s in FONT_SELECTORS:
        try:
            font_ctrl = tool.find_control(sel_s, timeout_s=1.5)
            how = sel_s
            break
        except Exception:
            continue
    summary["font_control_how"] = how
    print("font control:", how)
    if font_ctrl is None:
        summary["error"] = "Chinese font ComboBox not found"
        try:
            tool.press("Esc")
        except Exception:
            pass
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 1

    # Prefer typing into ComboBox (same as size path)
    fill = tool.fill_control_text(
        args.font,
        control=font_ctrl,
        selector=how,
        timeout_s=5.0,
    )
    summary["fill"] = fill
    print("fill:", fill)

    # Also try ListItem if value looks wrong
    list_pick = None
    current = fill.get("current_value")
    if current is None or args.font not in str(current):
        try:
            font_ctrl.Click()
            time.sleep(0.25)
        except Exception:
            pass
        list_pick = try_pick_list_item(tool, args.font)
        summary["list_pick"] = list_pick
        print("list_pick:", list_pick)
        if list_pick and list_pick.get("method"):
            # re-fill after list if needed
            try:
                fill2 = tool.fill_control_text(
                    args.font, control=font_ctrl, selector=how, timeout_s=3.0
                )
                summary["fill_after_list"] = fill2
            except Exception as exc:
                summary["fill_after_list_err"] = str(exc)

    ok_info = None
    for name in ("确定", "OK", "Ok"):
        try:
            ok_info = tool.click_name(name, control_type="Button", timeout_s=2.0)
            ok_info = {"ok": True, "name": name, **ok_info}
            break
        except Exception:
            continue
    if ok_info is None:
        try:
            tool.press("Enter")
            ok_info = {"ok": True, "method": "Enter"}
        except Exception as exc:
            ok_info = {"ok": False, "error": str(exc)}
    summary["ok"] = ok_info
    print("ok:", ok_info)
    time.sleep(0.4)
    try:
        tool.press("Esc")
        time.sleep(0.15)
    except Exception:
        pass

    try:
        tool.screenshot(out_dir / "after_ok.png")
    except Exception:
        pass

    if not args.no_save:
        docx = Path(args.docx_out)
        docx.parent.mkdir(parents=True, exist_ok=True)
        if docx.is_file():
            try:
                docx.unlink()
            except Exception:
                pass
        print("=== save_as ===", docx)
        try:
            save_info = tool.save_as(docx, file_type="docx", profile=WPS_SAVE_AS_PROFILE)
            summary["save"] = save_info
            if docx.is_file():
                insp = inspect_docx_fonts(docx)
                summary["ooxml"] = insp
                print("OOXML:", insp)
                font = args.font
                hits = insp.get("eastAsia") or []
                # some builds put CN font into ascii/hAnsi too
                all_fonts = set(hits) | set(insp.get("ascii") or []) | set(insp.get("hAnsi") or [])
                summary["success"] = any(font in f or f in font for f in all_fonts)
            else:
                summary["success"] = False
                summary["error"] = "docx missing"
        except Exception as exc:
            summary["save_error"] = str(exc)
            summary["success"] = False
    else:
        summary["success"] = None

    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("Summary", out_dir / "summary.json")
    print("success=", summary.get("success"))
    return 0 if summary.get("success") else 2


if __name__ == "__main__":
    raise SystemExit(main())
