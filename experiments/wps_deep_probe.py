"""Deep WPS UIA probe: font dialogs, ribbon, top-level windows.

Answers: can font dialogs be observed? are they top-level or nested?
What ribbon controls have Names? Does observe miss modals?

Usage (conda env manual-agent):
  python experiments/wps_deep_probe.py
  python experiments/wps_deep_probe.py --no-launch
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.wps_app import open_wps_writer, wps_window_score  # noqa: E402


FONT_KEYWORDS = (
    "字体", "字号", "字型", "颜色", "字形", "所有字体", "西文字体", "中文字体",
    "Font", "Size", "Color", "确定", "取消", "默认", "预览",
)
RIBBON_KEYWORDS = (
    "开始", "插入", "页面", "引用", "审阅", "视图", "文件",
    "加粗", "倾斜", "下划线", "居中", "左对齐", "右对齐",
    "项目符号", "编号", "增大字号", "减小字号", "字体颜色", "填充",
    "样式", "标题", "正文", "清除格式",
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Deep WPS UIA probe (font/ribbon/toplevel)")
    p.add_argument("--no-launch", action="store_true")
    p.add_argument("--wait", type=float, default=3.0)
    p.add_argument("--out-dir", type=str, default="logs/wps_deep_probe")
    return p.parse_args()


def summarize_named(controls: list[dict], keywords: tuple[str, ...] | None = None) -> list[dict]:
    out = []
    for c in controls:
        name = (c.get("name") or "").strip()
        if not name:
            continue
        if keywords and not any(k.lower() in name.lower() for k in keywords):
            continue
        out.append({
            "name": name,
            "control_type": c.get("control_type"),
            "class_name": c.get("class_name"),
            "automation_id": c.get("automation_id"),
            "depth": c.get("depth"),
            "rect": c.get("rect"),
        })
    return out


def dump_window_tree(tool: DesktopTool, path: Path, *, max_depth: int = 14, max_controls: int = 3000) -> dict:
    out = tool.dump_tree(path, max_depth=max_depth, max_controls=max_controls)
    snap = tool.observe(max_depth=max_depth, max_controls=max_controls, interactive_only=False)
    return {
        "dump_path": str(out),
        "window_name": snap.get("window_name"),
        "class_name": snap.get("class_name"),
        "control_count": snap.get("control_count"),
        "named_count": sum(1 for c in (snap.get("controls") or []) if c.get("name")),
        "named_fontish": summarize_named(snap.get("controls") or [], FONT_KEYWORDS)[:80],
        "named_ribbonish": summarize_named(snap.get("controls") or [], RIBBON_KEYWORDS)[:80],
        "named_sample": summarize_named(snap.get("controls") or [])[:100],
    }


def try_hotkey_and_observe(
    tool: DesktopTool,
    label: str,
    keys: str,
    out_dir: Path,
    *,
    settle_s: float = 0.9,
) -> dict[str, Any]:
    """Press hotkey, list top windows, dump attached tree, try reattach to new dialogs."""
    result: dict[str, Any] = {"label": label, "keys": keys}
    before = tool.list_top_windows()
    result["top_windows_before"] = [
        {"name": w["name"], "class_name": w["class_name"], "handle": w["handle"]}
        for w in before
        if re.search(r"WPS|字体|Font|对话框|Dialog|Office", w.get("name") or "", re.I)
        or "Qt" in (w.get("class_name") or "")
        or "K" == (w.get("class_name") or "")[:1]
    ][:40]
    result["top_windows_before_all_count"] = len(before)

    try:
        tool.focus_document()
    except Exception as exc:
        result["focus_error"] = str(exc)

    try:
        tool.press(keys)
        result["press_ok"] = True
    except Exception as exc:
        result["press_ok"] = False
        result["press_error"] = str(exc)
        return result

    time.sleep(settle_s)

    after = tool.list_top_windows()
    result["top_windows_after"] = [
        {"name": w["name"], "class_name": w["class_name"], "handle": w["handle"]}
        for w in after
    ]
    # Diff: windows that appeared or changed title
    before_set = {(w["handle"], w.get("name")) for w in before}
    newish = [
        {"name": w["name"], "class_name": w["class_name"], "handle": w["handle"]}
        for w in after
        if (w["handle"], w.get("name")) not in before_set
    ]
    result["new_or_retitled_windows"] = newish[:30]

    # Dump currently attached window (main WPS)
    slug = re.sub(r"[^\w\-]+", "_", label)[:40]
    try:
        attached = dump_window_tree(tool, out_dir / f"{slug}_attached.txt")
        result["attached_tree"] = attached
        # keyword presence in dump text
        text = Path(attached["dump_path"]).read_text(encoding="utf-8", errors="replace")
        result["keyword_hits_in_attached"] = {k: text.count(k) for k in FONT_KEYWORDS + ("另存为",) if k in text}
    except Exception as exc:
        result["attached_tree_error"] = str(exc)

    # Try attaching to candidate dialog windows by title
    candidates = []
    for w in after:
        name = w.get("name") or ""
        if re.search(r"字体|Font|字号|对话框|选项|段落|查找|替换", name, re.I):
            candidates.append(w)
        # also small Qt dialogs that aren't the main shell
        cls = w.get("class_name") or ""
        if re.search(r"Dialog|QWidget|Qt\d+|Kcfd|KDialog", cls, re.I) and name:
            candidates.append(w)
    # dedupe by handle
    seen = set()
    uniq = []
    for c in candidates:
        if c["handle"] in seen:
            continue
        seen.add(c["handle"])
        uniq.append(c)
    result["dialog_candidates"] = uniq

    reattach_results = []
    for cand in uniq[:5]:
        try:
            info = tool.attach_window(
                name_re=re.escape(cand["name"]) if cand["name"] else None,
                timeout_s=3.0,
            )
            # if name empty, try by handle via attach after listing — DesktopTool may not support hwnd
            tree = dump_window_tree(tool, out_dir / f"{slug}_dialog_{cand['handle']}.txt")
            reattach_results.append({
                "candidate": cand,
                "attach": info,
                "tree": tree,
            })
        except Exception as exc:
            reattach_results.append({"candidate": cand, "error": str(exc)})
    result["reattach_results"] = reattach_results

    # Screenshot
    try:
        shot = tool.screenshot(out_dir / f"{slug}.png")
        result["screenshot"] = str(shot)
    except Exception as exc:
        result["screenshot_error"] = str(exc)

    # Close dialog with Esc (and maybe second Esc)
    try:
        tool.press("Esc")
        time.sleep(0.3)
        tool.press("Esc")
        time.sleep(0.2)
        result["closed_with"] = "Esc"
    except Exception as exc:
        result["close_error"] = str(exc)

    # Re-attach main writer if we drifted
    try:
        tool.attach_window(
            name_re=r"WPS Office|WPS文字|WPS 文字",
            timeout_s=5.0,
            _score_fn=wps_window_score,
        )
    except Exception as exc:
        result["reattach_main_error"] = str(exc)

    return result


def probe_ribbon(tool: DesktopTool, out_dir: Path) -> dict[str, Any]:
    """Click 开始 tab if present and dump tree for ribbon controls."""
    result: dict[str, Any] = {"step": "ribbon"}
    try:
        tool.attach_window(
            name_re=r"WPS Office|WPS文字|WPS 文字",
            timeout_s=5.0,
            _score_fn=wps_window_score,
        )
    except Exception as exc:
        result["attach_error"] = str(exc)
        return result

    baseline = dump_window_tree(tool, out_dir / "ribbon_baseline.txt")
    result["baseline"] = {
        "control_count": baseline["control_count"],
        "named_ribbonish": baseline["named_ribbonish"],
        "named_fontish": baseline["named_fontish"],
        "named_sample": baseline["named_sample"][:40],
    }

    # Try click 开始
    for name in ("开始", "文件", "插入"):
        try:
            click_info = tool.click_name(name, timeout_s=2.5)
            time.sleep(0.6)
            after = dump_window_tree(tool, out_dir / f"ribbon_after_{name}.txt")
            result[f"after_click_{name}"] = {
                "click": click_info,
                "control_count": after["control_count"],
                "named_ribbonish": after["named_ribbonish"],
                "named_fontish": after["named_fontish"],
                "named_sample": after["named_sample"][:50],
            }
        except Exception as exc:
            result[f"after_click_{name}"] = {"error": str(exc)}

    # Alt KeyTip path (just observe after Alt)
    try:
        tool.press("Alt")
        time.sleep(0.8)
        alt = dump_window_tree(tool, out_dir / "ribbon_after_alt.txt")
        result["after_alt"] = {
            "control_count": alt["control_count"],
            "named_sample": alt["named_sample"][:50],
            "named_ribbonish": alt["named_ribbonish"],
        }
        try:
            result["alt_screenshot"] = str(tool.screenshot(out_dir / "ribbon_alt.png"))
        except Exception:
            pass
        tool.press("Esc")
        time.sleep(0.2)
    except Exception as exc:
        result["after_alt"] = {"error": str(exc)}

    return result


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    Path("logs/screenshots").mkdir(parents=True, exist_ok=True)

    tool = DesktopTool(
        DesktopToolConfig(
            after_launch_wait_s=args.wait,
            observe_max_depth=14,
            observe_max_controls=3000,
        )
    )

    summary: dict[str, Any] = {"steps": []}

    print("=== Open / attach WPS Writer ===")
    try:
        if args.no_launch:
            info = tool.attach_window(
                name_re=r"WPS Office|WPS文字|WPS 文字",
                timeout_s=8.0,
                _score_fn=wps_window_score,
            )
        else:
            info = open_wps_writer(tool, attach_existing=True, wait_s=args.wait, ensure_document=True)
        print("Window:", info)
        summary["window"] = info
        summary["steps"].append({"step": "open", "ok": True, "info": info})
    except Exception as exc:
        print(f"ERROR open: {exc}")
        summary["steps"].append({"step": "open", "ok": False, "error": str(exc)})
        Path(out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 1

    time.sleep(0.5)
    try:
        tool.focus_document()
        tool.type_text(f"Deep probe body {time.strftime('%H:%M:%S')}\n", focus_document_first=True)
        tool.press("Ctrl+Home")
        tool.press("Shift+End")  # select text so font dialog has a target
        summary["steps"].append({"step": "seed_text", "ok": True})
    except Exception as exc:
        summary["steps"].append({"step": "seed_text", "ok": False, "error": str(exc)})

    print("=== Baseline top windows ===")
    tops = tool.list_top_windows()
    summary["baseline_top_windows"] = [
        {"name": w["name"], "class_name": w["class_name"], "handle": w["handle"]} for w in tops
    ]
    for w in tops[:25]:
        print(f"  hwnd={w['handle']} class={w['class_name']!r} name={w['name']!r}")

    print("=== Ribbon probe ===")
    ribbon = probe_ribbon(tool, out_dir)
    summary["ribbon"] = ribbon
    summary["steps"].append({"step": "ribbon", "ok": "error" not in ribbon})

    # Font / format dialog hotkeys commonly used
    hotkeys = [
        ("font_ctrl_d", "Ctrl+D"),
        ("font_ctrl_shift_p", "Ctrl+Shift+P"),
        ("font_ctrl_shift_f", "Ctrl+Shift+F"),
        ("paragraph_ctrl_shift_m", "Ctrl+Shift+M"),  # may be indent; still useful
        ("replace_ctrl_h", "Ctrl+H"),  # known dialog for comparison
        ("find_ctrl_f", "Ctrl+F"),
    ]

    for label, keys in hotkeys:
        print(f"=== Hotkey probe: {label} ({keys}) ===")
        # reselect text
        try:
            tool.focus_document()
            tool.press("Ctrl+Home")
            tool.press("Shift+End")
        except Exception:
            pass
        r = try_hotkey_and_observe(tool, label, keys, out_dir)
        summary.setdefault("hotkey_probes", []).append(r)
        summary["steps"].append({
            "step": label,
            "ok": r.get("press_ok", False),
            "new_windows": len(r.get("new_or_retitled_windows") or []),
            "dialog_candidates": len(r.get("dialog_candidates") or []),
            "keyword_hits": r.get("keyword_hits_in_attached"),
            "attached_named_fontish": (r.get("attached_tree") or {}).get("named_fontish"),
        })
        print(
            f"  new_windows={len(r.get('new_or_retitled_windows') or [])} "
            f"dialog_cands={len(r.get('dialog_candidates') or [])} "
            f"hits={r.get('keyword_hits_in_attached')}"
        )
        fontish = (r.get("attached_tree") or {}).get("named_fontish") or []
        if fontish:
            print(f"  fontish names: {[x['name'] for x in fontish[:15]]}")
        time.sleep(0.4)

    # Final: ensure no leftover dialog
    try:
        tool.press("Esc")
        tool.press("Esc")
    except Exception:
        pass

    out_json = out_dir / "summary.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSummary: {out_json}")
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
