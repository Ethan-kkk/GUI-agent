"""Probe: set absolute font size via Ctrl+D font dialog (research).

Usage:
  set PYTHONPATH=src
  python experiments/wps_font_size_probe.py
  python experiments/wps_font_size_probe.py --size 30 --line 1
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


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--size", default="30", help="font size to set (points)")
    p.add_argument("--line", type=int, default=1)
    p.add_argument("--out-dir", default="logs/wps_font_size_probe")
    p.add_argument("--docx-out", default="artifacts/wps/font_size_30.docx")
    p.add_argument("--no-save", action="store_true")
    return p.parse_args()


def dismiss_banners(tool: DesktopTool) -> None:
    for name in ("不再提醒", "关闭", "取消"):
        try:
            tool.click_name(name, timeout_s=0.5)
            time.sleep(0.15)
        except Exception:
            pass


def dump_font_dialog_controls(tool: DesktopTool, path: Path) -> list[dict[str, Any]]:
    snap = tool.observe(max_depth=14, max_controls=2000, interactive_only=False)
    controls = snap.get("controls") or []
    interesting = []
    keys = ("字号", "字体", "FontSize", "FontStyle", "确定", "取消", "字形")
    for c in controls:
        blob = " ".join(
            str(c.get(k) or "")
            for k in ("name", "automation_id", "class_name", "control_type")
        )
        if any(k in blob for k in keys) or c.get("automation_id"):
            interesting.append(
                {
                    "name": c.get("name"),
                    "type": c.get("control_type"),
                    "class": c.get("class_name"),
                    "auto_id": c.get("automation_id"),
                    "selector": c.get("selector"),
                    "rect": c.get("rect"),
                    "depth": c.get("depth"),
                }
            )
    path.write_text(json.dumps(interesting, ensure_ascii=False, indent=2), encoding="utf-8")
    return interesting


def try_find_size_control(tool: DesktopTool) -> tuple[Any | None, str]:
    """Return (control, how) for the font-size field."""
    candidates = [
        "AutomationId=FontSize",
        "Name=FontSize",
        "Name=字号(S),ControlType=ComboBox",
        "Name=字号(Z),ControlType=ComboBox",
        "Name=字号,ControlType=ComboBox",
        "ControlType=ComboBox,Name=字号(S)",
    ]
    for sel in candidates:
        try:
            ctrl = tool.find_control(sel, timeout_s=1.2)
            return ctrl, sel
        except Exception:
            continue

    # Walk: prefer ComboBox/Edit near name 字号 / id FontSize
    window = tool._ensure_window()
    hits: list[tuple[Any, str]] = []

    def walk(ctrl: Any, depth: int = 0) -> None:
        if depth > 16:
            return
        try:
            name = (ctrl.Name or "").strip() if ctrl.Name else ""
            auto_id = str(ctrl.AutomationId or "")
            ctype = str(ctrl.ControlTypeName or "")
            cls = str(ctrl.ClassName or "")
        except Exception:
            name = auto_id = ctype = cls = ""
        score = 0
        if auto_id == "FontSize" or "FontSize" in auto_id:
            score += 10
        if "字号" in name:
            score += 5
        if "ComboBox" in ctype or "Edit" in ctype:
            score += 2
        if "FontSize" in cls:
            score += 3
        if score >= 5:
            hits.append((ctrl, f"walk name={name!r} id={auto_id!r} type={ctype} score={score}"))
        try:
            children = ctrl.GetChildren()
        except Exception:
            children = []
        for ch in children:
            walk(ch, depth + 1)

    walk(window)
    hits.sort(key=lambda x: -int(x[1].split("score=")[-1]))
    if hits:
        return hits[0][0], hits[0][1]
    return None, "not_found"


def fill_size(tool: DesktopTool, ctrl: Any, size: str) -> dict[str, Any]:
    """Try clipboard / SendKeys / list pick to set size."""
    import uiautomation as auto

    result: dict[str, Any] = {"size": size, "steps": []}
    try:
        ctrl.Click()
        result["steps"].append("click")
        time.sleep(0.12)
    except Exception as exc:
        result["steps"].append(f"click_err:{exc}")
        try:
            ctrl.SetFocus()
            result["steps"].append("focus")
            time.sleep(0.1)
        except Exception as exc2:
            result["steps"].append(f"focus_err:{exc2}")

    # Prefer nested Edit if ComboBox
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
            result["steps"].append("edit_click")
        except Exception as exc:
            result["steps"].append(f"edit_click_err:{exc}")

    target = edit or ctrl
    filled_via = None

    # 1) clipboard
    try:
        tool._clipboard_set_text(size)
        auto.SendKeys("{Ctrl}a")
        time.sleep(0.05)
        auto.SendKeys("{Ctrl}v")
        time.sleep(0.15)
        filled_via = "clipboard"
        result["steps"].append("clipboard")
    except Exception as exc:
        result["steps"].append(f"clipboard_err:{exc}")

    # 2) SendKeys retype
    if not filled_via:
        try:
            auto.SendKeys("{Ctrl}a")
            time.sleep(0.05)
            auto.SendKeys("{Delete}")
            time.sleep(0.05)
            auto.SendKeys(tool._escape_send_keys(size), interval=0.02, waitTime=0.01)
            time.sleep(0.15)
            filled_via = "sendkeys"
            result["steps"].append("sendkeys")
        except Exception as exc:
            result["steps"].append(f"sendkeys_err:{exc}")

    # Read back
    current = None
    for c in (edit, ctrl, target):
        if c is None:
            continue
        try:
            current = c.GetValuePattern().Value
            break
        except Exception:
            continue
    result["current_value"] = current
    result["filled_via"] = filled_via

    # If value mismatch, try list item
    if current is not None and str(size) not in str(current):
        result["steps"].append(f"value_mismatch:{current!r}")
        try:
            # reopen dropdown and pick ListItem
            ctrl.Click()
            time.sleep(0.25)
            item = tool.find_control(f"Name={size},ControlType=ListItem", timeout_s=2.0)
            try:
                item.GetSelectionItemPattern().Select()
                result["steps"].append("list_select")
            except Exception:
                item.Click()
                result["steps"].append("list_click")
            filled_via = f"{filled_via}+list" if filled_via else "list"
            time.sleep(0.15)
            try:
                current = (edit or ctrl).GetValuePattern().Value
            except Exception:
                pass
            result["current_value"] = current
            result["filled_via"] = filled_via
        except Exception as exc:
            result["steps"].append(f"list_err:{exc}")

    # Still mismatch: force sendkeys again
    if current is None or str(size) not in str(current):
        try:
            auto.SendKeys("{Ctrl}a")
            time.sleep(0.04)
            auto.SendKeys(tool._escape_send_keys(size), interval=0.03, waitTime=0.01)
            time.sleep(0.12)
            result["steps"].append("force_sendkeys")
            try:
                current = (edit or ctrl).GetValuePattern().Value
            except Exception:
                pass
            result["current_value"] = current
            result["filled_via"] = (result.get("filled_via") or "") + "+force"
        except Exception as exc:
            result["steps"].append(f"force_err:{exc}")

    return result


def click_ok(tool: DesktopTool) -> dict[str, Any]:
    for name in ("确定", "OK", "Ok"):
        try:
            r = tool.click_name(name, control_type="Button", timeout_s=2.0)
            return {"ok": True, "name": name, **r}
        except Exception:
            continue
    # Enter fallback
    try:
        tool.press("Enter")
        return {"ok": True, "name": None, "method": "Enter"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def inspect_docx_sz(path: Path) -> dict[str, Any]:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    sz_vals: list[str] = []
    texts: list[str] = []
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    for sz in root.findall(".//w:sz", ns):
        v = sz.get(f"{{{ns['w']}}}val")
        if v:
            sz_vals.append(v)
    for t in root.findall(".//w:t", ns):
        if t.text:
            texts.append(t.text)
    # OOXML half-points: 30pt → 60
    half_pts = sorted({int(v) for v in sz_vals if v.isdigit()})
    pts = [h / 2 for h in half_pts]
    return {
        "sz_half_points": half_pts,
        "sz_points": pts,
        "has_30pt": 60 in half_pts,
        "sample_text": "".join(texts)[:200],
    }


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"size": args.size, "line": args.line}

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
    body = f"字号探针目标{args.size}磅\n第二行保持默认\n"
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
        # still dump
    try:
        tool.screenshot(out_dir / "font_dialog.png")
    except Exception:
        pass

    interesting = dump_font_dialog_controls(tool, out_dir / "dialog_controls.json")
    summary["dialog_interesting_count"] = len(interesting)
    print(f"interesting controls: {len(interesting)}")
    for c in interesting[:25]:
        print(
            f"  {c.get('type')} name={c.get('name')!r} id={c.get('auto_id')!r} "
            f"class={c.get('class')!r}"
        )

    ctrl, how = try_find_size_control(tool)
    summary["size_control_how"] = how
    print("size control:", how)
    if ctrl is None:
        summary["error"] = "font size control not found"
        try:
            tool.press("Esc")
        except Exception:
            pass
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("FAIL: no size control")
        return 1

    fill = fill_size(tool, ctrl, str(args.size))
    summary["fill"] = fill
    print("fill:", fill)

    ok = click_ok(tool)
    summary["ok_click"] = ok
    print("ok:", ok)
    time.sleep(0.5)

    # Ensure dialog closed
    try:
        tool.press("Esc")
        time.sleep(0.2)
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
                insp = inspect_docx_sz(docx)
                summary["ooxml"] = insp
                print("OOXML:", insp)
                summary["success"] = bool(insp.get("has_30pt") or float(args.size) in insp.get("sz_points", []))
            else:
                summary["success"] = False
                summary["error"] = "docx missing after save"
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
