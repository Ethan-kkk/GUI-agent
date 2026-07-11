"""Probe WPS Writer via UIA: launch/attach, dump control tree, smoke actions.

Usage (conda env manual-agent):

  python experiments/wps_uia_probe.py
  python experiments/wps_uia_probe.py --no-launch
  python experiments/wps_uia_probe.py --prefer-writer --no-launch
  python experiments/wps_uia_probe.py --style-smoke
  python experiments/wps_uia_probe.py --save-as artifacts/wps/probe.docx --file-type docx
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.wps_app import discover_wps_writer_exe, open_wps_writer, wps_window_score, WPS_SAVE_AS_PROFILE  # noqa: E402


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="WPS UIA probe")
    p.add_argument("--exe", type=str, default=None)
    p.add_argument("--no-launch", action="store_true")
    p.add_argument("--list-windows", action="store_true")
    p.add_argument("--prefer-writer", action="store_true", default=True)
    p.add_argument("--no-prefer-writer", action="store_false", dest="prefer_writer")
    p.add_argument("--exclude-pdf", action="store_true", default=True)
    p.add_argument("--include-pdf", action="store_false", dest="exclude_pdf")
    p.add_argument("--max-depth", type=int, default=12)
    p.add_argument("--max-controls", type=int, default=2000)
    p.add_argument("--out", type=str, default="logs/wps_uia_tree.txt")
    p.add_argument("--json-out", type=str, default="logs/wps_uia_probe.json")
    p.add_argument("--smoke-type", action="store_true")
    p.add_argument("--new-doc", action="store_true")
    p.add_argument("--style-smoke", action="store_true")
    p.add_argument("--save-as", type=str, default=None)
    p.add_argument("--file-type", type=str, default="docx", choices=["docx", "pdf", "wps", "doc"])
    p.add_argument("--wait", type=float, default=4.0)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    Path("logs").mkdir(exist_ok=True)
    Path("logs/screenshots").mkdir(parents=True, exist_ok=True)

    tool = DesktopTool(
        DesktopToolConfig(
            after_launch_wait_s=args.wait,
            observe_max_depth=args.max_depth,
            observe_max_controls=args.max_controls,
        )
    )

    if args.list_windows:
        windows = tool.list_top_windows()
        print(f"Top-level visible titled windows: {len(windows)}")
        for w in windows:
            print(f"  hwnd={w['handle']} class={w['class_name']!r} name={w['name']!r}")
        wps_like = tool.list_top_windows(name_re=r"WPS Office|WPS文字|WPS 文字")
        print(f"\nWPS-like: {len(wps_like)}")
        for w in wps_like:
            print(f"  - {w['name']!r}  class={w['class_name']!r}")
        return 0

    exe = Path(args.exe) if args.exe else discover_wps_writer_exe()
    print(f"Resolved wps.exe: {exe}")
    if exe is None and not args.no_launch:
        print("ERROR: wps.exe not found. Pass --exe or install WPS.")
        return 2

    summary: dict = {
        "exe": str(exe) if exe else None,
        "steps": [],
    }

    try:
        if args.no_launch:
            print("Attaching to existing WPS-like window...")
            info = tool.attach_window(
                name_re=r"WPS Office|WPS文字|WPS 文字",
                timeout_s=8.0,
                _score_fn=wps_window_score,
            )
        else:
            print("Opening WPS Writer (attach if already running)...")
            info = open_wps_writer(
                tool,
                path=exe,
                attach_existing=True,
                wait_s=args.wait,
            )
        print("Window:", info)
        summary["window"] = info
        summary["steps"].append({"step": "open", "ok": True, "info": info})
    except Exception as exc:
        print(f"ERROR open/attach: {exc}")
        summary["steps"].append({"step": "open", "ok": False, "error": str(exc)})
        summary["top_windows"] = tool.list_top_windows()
        summary["wps_like_windows"] = tool.list_top_windows(name_re=r"WPS Office|WPS文字|WPS 文字")
        Path(args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    time.sleep(0.5)

    try:
        out = tool.dump_tree(args.out, max_depth=args.max_depth, max_controls=args.max_controls)
        print(f"Tree dump: {out}")
        snap = tool.observe(max_depth=min(4, args.max_depth), max_controls=80)
        named = [c for c in snap.get("controls") or [] if c.get("name")]
        print(f"Named controls (depth<=4 sample): {len(named)}")
        for c in named[:40]:
            print(f"  [{c['index']}] {c.get('control_type')} {c.get('name')!r}")
        summary["dump_path"] = str(out)
        summary["named_control_sample"] = named[:60]
        summary["steps"].append({"step": "dump", "ok": True, "named": len(named)})
    except Exception as exc:
        print(f"ERROR dump: {exc}")
        summary["steps"].append({"step": "dump", "ok": False, "error": str(exc)})
        Path(args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    dump_text = Path(args.out).read_text(encoding="utf-8", errors="replace")
    keywords = ["新建", "文字", "文件", "保存", "另存", "导出", "PDF", "开始", "标题", "WPS", "文件名称(N)", "文件类型(T)", "保存(S)"]
    hits = {k: dump_text.count(k) for k in keywords if k in dump_text}
    summary["keyword_hits"] = hits
    print("Keyword hits in tree:", hits)

    if args.smoke_type or args.style_smoke:
        try:
            if args.new_doc:
                print("Sending Ctrl+N ...")
                tool.press("Ctrl+N")
                time.sleep(1.0)
            tool.focus_document()
            if args.style_smoke:
                title = f"Probe Title {time.strftime('%H:%M:%S')}"
                print(f"Style smoke title: {title!r}")
                tool.type_text(title + "\n", focus_document_first=True)
                tool.press("Ctrl+Home")
                tool.press("Shift+End")
                tool.press("Ctrl+B")
                tool.press("End")
                tool.press("Enter")
                tool.type_text("bullet candidate line")
                tool.press("Ctrl+Shift+L")
                tool.press("Enter")
                tool.type_text("body paragraph for style smoke\n")
                summary["steps"].append({"step": "style_smoke", "ok": True, "title": title})
            else:
                probe = f"GUI-agent UIA probe {time.strftime('%H:%M:%S')}"
                print(f"Typing: {probe!r}")
                tool.type_text(probe + "\n", focus_document_first=True)
                summary["steps"].append({"step": "smoke_type", "ok": True, "text": probe})
            shot = tool.screenshot(Path("logs/screenshots") / "wps_probe.png")
            print(f"Screenshot: {shot}")
            summary["screenshot"] = str(shot)
        except Exception as exc:
            print(f"ERROR smoke/style: {exc}")
            summary["steps"].append({"step": "smoke_or_style", "ok": False, "error": str(exc)})

    if args.save_as:
        try:
            target = Path(args.save_as)
            print(f"Save As -> {target} type={args.file_type}")
            save_info = tool.save_as(target, file_type=args.file_type, profile=WPS_SAVE_AS_PROFILE, timeout_s=12.0)
            print("save_as:", save_info)
            summary["steps"].append({"step": "save_as", "ok": bool(save_info.get("exists")), **save_info})
        except Exception as exc:
            print(f"ERROR save_as: {exc}")
            summary["steps"].append({"step": "save_as", "ok": False, "error": str(exc)})

    Path(args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Summary JSON: {args.json_out}")
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
