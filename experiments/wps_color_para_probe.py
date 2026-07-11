"""Probe WPS font color + paragraph (line spacing / first-line indent).

Usage:
  set PYTHONPATH=src
  python experiments/wps_color_para_probe.py
  python experiments/wps_color_para_probe.py --only color
  python experiments/wps_color_para_probe.py --only paragraph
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

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--only", choices=("all", "color", "paragraph"), default="all")
    p.add_argument("--color-name", default="红色", help="palette ListItem / Button name")
    p.add_argument("--line-spacing", default="1.5 倍行距")
    p.add_argument("--out-dir", default="logs/wps_color_para_probe")
    return p.parse_args()


def dismiss(tool: DesktopTool, n: int = 4) -> None:
    for _ in range(n):
        try:
            tool.press("Esc")
            time.sleep(0.12)
        except Exception:
            pass


def walk_named(tool: DesktopTool, *, max_depth: int = 16, max_nodes: int = 5000) -> list[dict[str, Any]]:
    window = tool._ensure_window()
    hits: list[dict[str, Any]] = []

    def walk(ctrl: Any, depth: int = 0) -> None:
        if depth > max_depth or len(hits) >= max_nodes:
            return
        try:
            name = (ctrl.Name or "").strip() if ctrl.Name else ""
            ctype = str(ctrl.ControlTypeName or "")
            cls = str(getattr(ctrl, "ClassName", "") or "")
            auto_id = str(getattr(ctrl, "AutomationId", "") or "")
        except Exception:
            name = ctype = cls = auto_id = ""
        if name or "Button" in ctype or "Combo" in ctype or "Edit" in ctype or "List" in ctype:
            rect = None
            try:
                r = ctrl.BoundingRectangle
                rect = {
                    "left": int(r.left),
                    "top": int(r.top),
                    "right": int(r.right),
                    "bottom": int(r.bottom),
                    "w": int(r.right - r.left),
                    "h": int(r.bottom - r.top),
                }
            except Exception:
                pass
            hits.append(
                {
                    "name": name,
                    "type": ctype,
                    "class": cls,
                    "auto_id": auto_id,
                    "depth": depth,
                    "rect": rect,
                }
            )
        try:
            children = ctrl.GetChildren()
        except Exception:
            children = []
        for ch in children:
            walk(ch, depth + 1)

    walk(window)
    return hits


def inspect_docx(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    colors: list[str] = []
    spacing: list[dict[str, Any]] = []
    indents: list[dict[str, Any]] = []
    texts: list[str] = []
    for c in root.findall(".//w:color", NS):
        val = c.get(f"{{{NS['w']}}}val")
        if val:
            colors.append(val)
    for s in root.findall(".//w:spacing", NS):
        item = {
            k: s.get(f"{{{NS['w']}}}{k}")
            for k in ("line", "lineRule", "before", "after")
            if s.get(f"{{{NS['w']}}}{k}") is not None
        }
        if item:
            spacing.append(item)
    for ind in root.findall(".//w:ind", NS):
        item = {
            k: ind.get(f"{{{NS['w']}}}{k}")
            for k in ("firstLine", "left", "right", "hanging", "firstLineChars")
            if ind.get(f"{{{NS['w']}}}{k}") is not None
        }
        if item:
            indents.append(item)
    for t in root.findall(".//w:t", NS):
        if t.text:
            texts.append(t.text)
    return {
        "colors": sorted(set(colors)),
        "spacing": spacing,
        "indents": indents,
        "sample_text": "".join(texts)[:200],
    }


def seed_doc(tool: DesktopTool, body: str) -> None:
    tool.focus_document()
    tool.press("Ctrl+A")
    time.sleep(0.05)
    tool.press("Delete")
    time.sleep(0.1)
    tool.type_text(body, focus_document_first=True, interval=0.02)
    time.sleep(0.3)


def try_click_names(tool: DesktopTool, names: list[str], *, control_type: str | None = None) -> dict[str, Any] | None:
    for name in names:
        try:
            info = tool.click_name(name, control_type=control_type, timeout_s=1.2)
            return {"name": name, "control_type": control_type, **info}
        except Exception:
            continue
    return None


def probe_color(tool: DesktopTool, out_dir: Path, color_name: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"color_name": color_name}
    dismiss(tool)
    seed_doc(tool, f"颜色探针目标{color_name}\n第二行默认色\n")
    tool.select_line(1, focus_document_first=True)

    tool.press("Ctrl+D")
    time.sleep(0.8)
    try:
        tool.wait_for_name("字体", timeout_s=4.0)
        summary["dialog_open"] = True
    except Exception as exc:
        summary["dialog_open"] = False
        summary["dialog_err"] = str(exc)
        return summary

    try:
        tool.screenshot(out_dir / "color_dialog_before.png")
    except Exception:
        pass

    # Click color group
    color_click = None
    for sel in (
        "Name=字体颜色(C),ControlType=Group",
        "Name=字体颜色(C)",
        "Name=字体颜色(C),ControlType=Button",
        "Name=字体颜色(C),ControlType=ComboBox",
    ):
        try:
            color_click = tool.click(sel, timeout_s=1.5)
            color_click = {"selector": sel, **color_click}
            break
        except Exception:
            continue
    if color_click is None:
        # try click_name
        color_click = try_click_names(tool, ["字体颜色(C)", "字体颜色"], control_type=None)
    summary["color_control_click"] = color_click
    time.sleep(0.5)

    after_open = walk_named(tool)
    # keep color-ish names
    interesting = [
        h
        for h in after_open
        if h.get("name")
        and any(
            k in str(h["name"])
            for k in (
                "红",
                "蓝",
                "绿",
                "黑",
                "白",
                "黄",
                "橙",
                "紫",
                "灰",
                "色",
                "自动",
                "其他",
                "主题",
                "标准",
                "RGB",
                "更多",
            )
        )
    ]
    summary["palette_named_count"] = len(interesting)
    summary["palette_named_sample"] = interesting[:80]
    (out_dir / "color_palette_named.json").write_text(
        json.dumps(interesting, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    try:
        tool.screenshot(out_dir / "color_palette.png")
    except Exception:
        pass

    # Try pick by name variants
    pick_names = [
        color_name,
        f"{color_name}(R)",
        "红色",
        "红",
        "Red",
        "标准色",
        "自动",
    ]
    # also from discovered
    for h in interesting:
        n = str(h.get("name") or "")
        if color_name in n or n in ("红色", "红", "深红", "玫红"):
            pick_names.append(n)
    pick_names = list(dict.fromkeys(pick_names))

    picked = None
    for n in pick_names:
        for ctype in ("ListItem", "Button", "MenuItem", "Hyperlink", None):
            try:
                if ctype:
                    info = tool.click_name(n, control_type=ctype, timeout_s=0.8)
                else:
                    info = tool.click_name(n, timeout_s=0.8)
                picked = {"name": n, "control_type": ctype, **info}
                break
            except Exception:
                continue
        if picked:
            break
    # walk-click by name contains
    if picked is None:
        try:
            window = tool._ensure_window()
            target = None

            def find(ctrl: Any, depth: int = 0) -> None:
                nonlocal target
                if target is not None or depth > 16:
                    return
                try:
                    name = (ctrl.Name or "").strip() if ctrl.Name else ""
                except Exception:
                    name = ""
                if name and (color_name in name or name in ("红色", "红")):
                    target = ctrl
                    return
                try:
                    for ch in ctrl.GetChildren():
                        find(ch, depth + 1)
                except Exception:
                    pass

            find(window)
            if target is not None:
                try:
                    target.Click()
                    picked = {"name": getattr(target, "Name", None), "method": "walk_Click"}
                except Exception as exc:
                    picked = {"error": str(exc)}
        except Exception as exc:
            picked = {"error": str(exc)}
    summary["picked"] = picked
    print("color picked:", picked)
    time.sleep(0.3)

    ok_info = try_click_names(tool, ["确定", "OK", "Ok"], control_type="Button")
    if ok_info is None:
        try:
            tool.press("Enter")
            ok_info = {"method": "Enter"}
        except Exception as exc:
            ok_info = {"error": str(exc)}
    summary["ok"] = ok_info
    time.sleep(0.35)
    dismiss(tool, 2)

    docx = Path("artifacts/wps/color_probe.docx")
    docx.parent.mkdir(parents=True, exist_ok=True)
    if docx.is_file():
        try:
            docx.unlink()
        except Exception:
            pass
    try:
        summary["save"] = tool.save_as(docx, file_type="docx", profile=WPS_SAVE_AS_PROFILE)
        if docx.is_file():
            insp = inspect_docx(docx)
            summary["ooxml"] = insp
            # success if any non-auto color present (auto is often 000000 or absent)
            cols = insp.get("colors") or []
            summary["success"] = bool(cols) and any(c.upper() not in ("AUTO",) for c in cols)
            # stronger: red-ish hex
            red_like = {"FF0000", "C00000", "FF0000", "E60000", "C00000", "FF5050", "FF3333"}
            summary["has_red_like"] = any(c.upper() in red_like or c.upper().endswith("0000") for c in cols)
            if summary.get("has_red_like"):
                summary["success"] = True
        else:
            summary["success"] = False
    except Exception as exc:
        summary["save_error"] = str(exc)
        summary["success"] = False
    return summary


def open_paragraph_dialog(tool: DesktopTool) -> dict[str, Any]:
    """Try several ways to open paragraph dialog."""
    attempts: list[dict[str, Any]] = []
    # 1) Alt+O then P is Word classic; WPS may differ
    # Prefer: Ctrl+Shift+M if mapped; Alt keys; ribbon group launcher by name
    key_combos = [
        ("Alt+O", 0.4),  # format menu sometimes
    ]
    # Direct: try wait after Alt+P? skip
    # Best known from findings: paragraph group launcher or dialog name 段落
    # Try Alt then look - too fragile. Use Alt+O P sequence via keys:
    sequences = [
        [("Alt+O", 0.35), ("P", 0.6)],  # classic
        [("Ctrl+Shift+M", 0.7)],
        [("Alt+H", 0.3), ("P", 0.3), ("G", 0.6)],  # Word ribbon style sometimes
    ]
    for seq in sequences:
        dismiss(tool, 2)
        tool.focus_document()
        time.sleep(0.15)
        for keys, pause in seq:
            tool.press(keys)
            time.sleep(pause)
        opened = False
        err = None
        try:
            tool.wait_for_name("段落", timeout_s=1.8)
            opened = True
        except Exception as exc:
            err = str(exc)
            # also 行距
            try:
                tool.wait_for_name("行距", timeout_s=0.8)
                opened = True
            except Exception as exc2:
                err = f"{err}; {exc2}"
        attempts.append({"seq": seq, "opened": opened, "err": err})
        if opened:
            return {"opened": True, "method": seq, "attempts": attempts}

    # Click named controls if any on ribbon after 开始
    try:
        tool.click_name("开始", timeout_s=1.0)
        time.sleep(0.3)
    except Exception:
        pass
    # Try click 段落 dialog launcher via name
    for name in ("段落", "行距", "段落设置"):
        try:
            tool.click_name(name, timeout_s=1.0)
            time.sleep(0.5)
            try:
                tool.wait_for_name("行距", timeout_s=1.5)
                return {"opened": True, "method": f"click_name:{name}", "attempts": attempts}
            except Exception:
                pass
        except Exception:
            continue

    # Last resort: open via font-group style - walk for KRbLogicGroup_Button near 段落
    # Click any control named containing 段落
    named = walk_named(tool)
    para_like = [h for h in named if h.get("name") and "段落" in str(h["name"])]
    attempts.append({"para_like_on_tree": para_like[:20]})
    return {"opened": False, "attempts": attempts}


def probe_paragraph(tool: DesktopTool, out_dir: Path, line_spacing: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"line_spacing": line_spacing}
    dismiss(tool)
    seed_doc(tool, "段落行距探针第一段。\n第二段默认。\n")
    tool.select_paragraph(1, focus_document_first=True)

    open_info = open_paragraph_dialog(tool)
    summary["open"] = open_info
    print("paragraph open:", open_info.get("opened"), open_info.get("method"))

    if not open_info.get("opened"):
        # dump tree for analysis
        named = walk_named(tool)
        (out_dir / "para_failed_named.json").write_text(
            json.dumps(named[:200], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            tool.screenshot(out_dir / "para_failed.png")
        except Exception:
            pass
        summary["success"] = False
        return summary

    time.sleep(0.4)
    named = walk_named(tool)
    interesting = [
        h
        for h in named
        if h.get("name")
        and any(
            k in str(h["name"])
            for k in ("行距", "缩进", "首行", "段前", "段后", "对齐", "倍", "单倍", "多倍", "固定", "确定", "特殊")
        )
    ]
    summary["dialog_named_sample"] = interesting[:100]
    (out_dir / "para_dialog_named.json").write_text(
        json.dumps(interesting, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    try:
        tool.screenshot(out_dir / "para_dialog.png")
    except Exception:
        pass

    # Select line spacing combo / list
    spacing_click = None
    for sel in (
        "Name=行距(N),ControlType=ComboBox",
        "Name=行距(N)",
        "Name=行距,ControlType=ComboBox",
        "Name=行距",
    ):
        try:
            spacing_click = tool.click(sel, timeout_s=1.5)
            spacing_click = {"selector": sel, **spacing_click}
            break
        except Exception:
            continue
    if spacing_click is None:
        spacing_click = try_click_names(tool, ["行距(N)", "行距"], control_type="ComboBox")
    summary["spacing_combo"] = spacing_click
    time.sleep(0.35)

    # pick list item
    pick_names = [
        line_spacing,
        "1.5 倍行距",
        "1.5倍行距",
        "1.5 倍",
        "2 倍行距",
        "单倍行距",
        "多倍行距",
    ]
    picked = None
    for n in pick_names:
        for ctype in ("ListItem", "MenuItem", None):
            try:
                if ctype:
                    info = tool.click_name(n, control_type=ctype, timeout_s=1.0)
                else:
                    info = tool.click_name(n, timeout_s=1.0)
                picked = {"name": n, "control_type": ctype, **info}
                break
            except Exception:
                continue
        if picked:
            break
    summary["spacing_pick"] = picked
    print("spacing pick:", picked)
    time.sleep(0.25)

    # first-line indent if visible: 特殊 / 首行缩进
    indent_info: dict[str, Any] = {}
    for sel in (
        "Name=特殊格式(S),ControlType=ComboBox",
        "Name=特殊(S),ControlType=ComboBox",
        "Name=特殊格式,ControlType=ComboBox",
        "Name=特殊,ControlType=ComboBox",
    ):
        try:
            indent_info["special_click"] = tool.click(sel, timeout_s=1.0)
            time.sleep(0.25)
            try:
                indent_info["first_line_pick"] = tool.click_name(
                    "首行缩进", control_type="ListItem", timeout_s=1.0
                )
            except Exception:
                try:
                    indent_info["first_line_pick"] = tool.click_name("首行缩进", timeout_s=1.0)
                except Exception as exc:
                    indent_info["first_line_err"] = str(exc)
            break
        except Exception:
            continue
    summary["indent"] = indent_info

    ok_info = try_click_names(tool, ["确定", "OK", "Ok"], control_type="Button")
    if ok_info is None:
        try:
            tool.press("Enter")
            ok_info = {"method": "Enter"}
        except Exception as exc:
            ok_info = {"error": str(exc)}
    summary["ok"] = ok_info
    time.sleep(0.35)
    dismiss(tool, 2)

    docx = Path("artifacts/wps/paragraph_probe.docx")
    if docx.is_file():
        try:
            docx.unlink()
        except Exception:
            pass
    try:
        summary["save"] = tool.save_as(docx, file_type="docx", profile=WPS_SAVE_AS_PROFILE)
        if docx.is_file():
            insp = inspect_docx(docx)
            summary["ooxml"] = insp
            # 1.5 line spacing often line=360 lineRule=auto (240=single)
            spac = insp.get("spacing") or []
            summary["success"] = bool(spac) or bool(insp.get("indents"))
            lines = [s.get("line") for s in spac if s.get("line")]
            summary["line_values"] = lines
            if any(str(v) in ("360", "480", "480") for v in lines):
                summary["success"] = True
        else:
            summary["success"] = False
    except Exception as exc:
        summary["save_error"] = str(exc)
        summary["success"] = False
    return summary


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"only": args.only}

    tool = DesktopTool(DesktopToolConfig(after_launch_wait_s=2.5))
    print("=== open writer ===")
    info = open_wps_writer(tool, attach_existing=True, ensure_document=True)
    report["window"] = info
    print(info)
    dismiss(tool)
    try:
        new_wps_blank_document(tool)
        time.sleep(0.4)
    except Exception as exc:
        report["new_doc_warn"] = str(exc)
    dismiss(tool)

    if args.only in ("all", "color"):
        print("=== color probe ===")
        report["color"] = probe_color(tool, out_dir, args.color_name)
        print("color success=", report["color"].get("success"), "ooxml=", report["color"].get("ooxml"))

    if args.only in ("all", "paragraph"):
        print("=== paragraph probe ===")
        report["paragraph"] = probe_paragraph(tool, out_dir, args.line_spacing)
        print(
            "paragraph success=",
            report["paragraph"].get("success"),
            "ooxml=",
            report["paragraph"].get("ooxml"),
        )

    (out_dir / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote", out_dir / "summary.json")
    ok_c = (report.get("color") or {}).get("success")
    ok_p = (report.get("paragraph") or {}).get("success")
    if args.only == "color":
        return 0 if ok_c else 2
    if args.only == "paragraph":
        return 0 if ok_p else 2
    # all: prefer at least one success for partial progress
    return 0 if (ok_c or ok_p) else 2


if __name__ == "__main__":
    raise SystemExit(main())
