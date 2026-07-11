"""WPS format matrix probe: selection + style hotkeys (research, not product manuals).

Usage (conda env manual-agent):

  set PYTHONPATH=src
  python experiments/wps_format_matrix.py
  python experiments/wps_format_matrix.py --no-save
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.wps_app import open_wps_writer, new_wps_blank_document, WPS_SAVE_AS_PROFILE  # noqa: E402

SAMPLE_LINES = [
    "L1 标题行 样式矩阵",
    "L2 正文将加粗倾斜下划线字号",
    "L3 本行将居中对齐",
    "L4 项目符号候选行",
    "L5 着色与对照未格式化",
]

# (case_id, line, action, select_mode, notes)
MATRIX = [
    ("S01_bold_L1", 1, "bold", "line", "first line bold"),
    ("S02_italic_L2", 2, "italic", "line", "non-first line italic"),
    ("S03_underline_L2", 2, "underline", "line", "same line underline stack"),
    ("S04_center_L3", 3, "align_center", "line", "center non-first"),
    ("S05_font_grow_L2", 2, "font_grow", "line", "Ctrl+] grow"),
    ("S06_bullet_L4", 4, "bullet", "line", "Ctrl+Shift+L list"),
    ("S07_heading1_L1", 1, "heading1", "line", "Ctrl+Alt+1 heading"),
    ("S08_bold_L5", 5, "bold", "line", "prove line 5 selectable"),
    ("S09_font_grow_alt_L3", 3, "font_grow_alt", "line", "Ctrl+Shift+> alt grow"),
]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="WPS format matrix probe")
    p.add_argument("--exe", default=None)
    p.add_argument("--no-save", action="store_true")
    p.add_argument("--json-out", default="logs/wps_format_matrix.json")
    p.add_argument("--docx-out", default="artifacts/wps/format_matrix.docx")
    p.add_argument("--shot-dir", default="logs/screenshots")
    return p.parse_args()


def write_sample(tool: DesktopTool) -> None:
    tool.focus_document()
    # Clear any seed content
    tool.press("Ctrl+A")
    time.sleep(0.05)
    tool.press("Delete")
    time.sleep(0.1)
    body = "\n".join(SAMPLE_LINES) + "\n"
    tool.type_text(body, focus_document_first=True, interval=0.015)
    time.sleep(0.3)


def inspect_docx_styles(path: Path) -> dict:
    """Lightweight OOXML flags: bold/italic/underline/jc/sz counts."""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    out = {
        "bold_runs": 0,
        "italic_runs": 0,
        "underline_runs": 0,
        "center_paragraphs": 0,
        "sz_values": [],
        "paragraph_count": 0,
        "text_preview": [],
    }
    if not path.is_file():
        return out
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml")
    except Exception as exc:
        out["error"] = str(exc)
        return out
    root = ET.fromstring(xml)
    for p in root.findall(".//w:p", ns):
        out["paragraph_count"] += 1
        ppr = p.find("w:pPr", ns)
        if ppr is not None:
            jc = ppr.find("w:jc", ns)
            if jc is not None and jc.get(f"{{{ns['w']}}}val") == "center":
                out["center_paragraphs"] += 1
        texts = []
        for r in p.findall("w:r", ns):
            rpr = r.find("w:rPr", ns)
            if rpr is not None:
                if rpr.find("w:b", ns) is not None:
                    out["bold_runs"] += 1
                if rpr.find("w:i", ns) is not None:
                    out["italic_runs"] += 1
                if rpr.find("w:u", ns) is not None:
                    out["underline_runs"] += 1
                sz = rpr.find("w:sz", ns)
                if sz is not None:
                    val = sz.get(f"{{{ns['w']}}}val")
                    if val:
                        out["sz_values"].append(val)
            for t in r.findall("w:t", ns):
                if t.text:
                    texts.append(t.text)
        if texts:
            out["text_preview"].append("".join(texts)[:80])
    out["sz_values"] = sorted(set(out["sz_values"]))
    return out


def main() -> int:
    args = parse_args()
    Path("logs").mkdir(exist_ok=True)
    Path(args.shot_dir).mkdir(parents=True, exist_ok=True)
    Path("artifacts/wps").mkdir(parents=True, exist_ok=True)

    tool = DesktopTool(
        DesktopToolConfig(
            observe_max_depth=12,
            observe_max_controls=2000,
            screenshot_dir=Path(args.shot_dir),
        )
    )

    summary: dict = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sample_lines": SAMPLE_LINES,
        "cases": [],
        "window": None,
        "docx": None,
        "ooxml": None,
    }

    t0 = time.time()
    try:
        info = open_wps_writer(
            tool,
            path=args.exe,
            attach_existing=True,
            ensure_document=True,
        )
        summary["window"] = info
        print("open:", info.get("window_name"), info.get("method"))
        new_info = new_wps_blank_document(tool)
        summary["new_document"] = new_info
        print("new:", new_info.get("window_name"), new_info.get("method"))
        write_sample(tool)
        shot0 = tool.screenshot(Path(args.shot_dir) / "fmt_sample_plain.png")
        summary["sample_shot"] = str(shot0)
        print("sample written", shot0)
    except Exception as exc:
        summary["error"] = f"setup failed: {exc}"
        Path(args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("SETUP ERROR:", exc)
        return 1

    for case_id, line, action, select_mode, notes in MATRIX:
        case = {
            "id": case_id,
            "line": line,
            "action": action,
            "select": select_mode,
            "notes": notes,
            "ok": False,
            "error": None,
            "result": None,
            "screenshot": None,
        }
        try:
            result = tool.apply_format(
                action,
                line=line,
                select=select_mode,
                focus_document_first=True,
            )
            case["result"] = result
            case["ok"] = True
            shot = tool.screenshot(Path(args.shot_dir) / f"fmt_{case_id}.png")
            case["screenshot"] = str(shot)
            print(f"OK  {case_id}: {action} line={line}")
        except Exception as exc:
            case["error"] = str(exc)
            try:
                shot = tool.screenshot(Path(args.shot_dir) / f"fmt_{case_id}_err.png")
                case["screenshot"] = str(shot)
            except Exception:
                pass
            print(f"ERR {case_id}: {exc}")
        summary["cases"].append(case)
        time.sleep(0.25)

    # Selection proof: go to line 5 without format failure earlier
    try:
        sel = tool.select_line(5, focus_document_first=True)
        tool.press("End")
        tool.type_text(" «SEL5»", focus_document_first=False)
        summary["selection_mark_L5"] = sel
        print("selection mark on L5 ok")
    except Exception as exc:
        summary["selection_mark_L5_error"] = str(exc)
        print("selection mark failed:", exc)

    if not args.no_save:
        try:
            docx_path = Path(args.docx_out)
            save_info = tool.save_as(docx_path, file_type="docx", profile=WPS_SAVE_AS_PROFILE, timeout_s=15.0)
            summary["docx"] = save_info
            summary["ooxml"] = inspect_docx_styles(docx_path)
            print("saved:", save_info.get("path"), "exists=", save_info.get("exists"))
            print("ooxml:", summary["ooxml"])
        except Exception as exc:
            summary["save_error"] = str(exc)
            print("SAVE ERROR:", exc)

    summary["elapsed_s"] = round(time.time() - t0, 3)
    summary["ok_count"] = sum(1 for c in summary["cases"] if c.get("ok"))
    summary["case_count"] = len(summary["cases"])
    json_path = Path(args.json_out)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"JSON: {args.json_out}  {summary['ok_count']}/{summary['case_count']} ok  {summary['elapsed_s']}s")
    return 0 if summary["ok_count"] == summary["case_count"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
