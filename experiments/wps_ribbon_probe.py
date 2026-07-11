"""Deep dump of WPS ribbon / top chrome — walk UIA tree focusing on top band.

Usage:
  python experiments/wps_ribbon_probe.py
  python experiments/wps_ribbon_probe.py --no-launch
"""
from __future__ import annotations

import argparse
import json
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


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--no-launch", action="store_true")
    p.add_argument("--wait", type=float, default=3.0)
    p.add_argument("--out-dir", type=str, default="logs/wps_ribbon_probe")
    p.add_argument("--top-band-ratio", type=float, default=0.28, help="fraction of window height treated as ribbon")
    return p.parse_args()


def ctrl_brief(c: dict) -> dict:
    return {
        "name": c.get("name"),
        "control_type": c.get("control_type"),
        "class_name": c.get("class_name"),
        "automation_id": c.get("automation_id"),
        "depth": c.get("depth"),
        "rect": c.get("rect"),
        "selector": c.get("selector"),
    }


def in_top_band(c: dict, win_top: int, win_h: int, ratio: float) -> bool:
    r = c.get("rect") or {}
    if not r or win_h <= 0:
        return False
    cy = (r.get("top", 0) + r.get("bottom", 0)) / 2
    return win_top <= cy <= win_top + win_h * ratio


def collect_named(controls: list[dict]) -> list[dict]:
    return [ctrl_brief(c) for c in controls if (c.get("name") or "").strip()]


def type_histogram(controls: list[dict]) -> dict[str, int]:
    h: dict[str, int] = {}
    for c in controls:
        t = c.get("control_type") or "?"
        h[t] = h.get(t, 0) + 1
    return dict(sorted(h.items(), key=lambda x: -x[1]))


def class_histogram(controls: list[dict], limit: int = 40) -> dict[str, int]:
    h: dict[str, int] = {}
    for c in controls:
        t = (c.get("class_name") or "(empty)")[:80]
        h[t] = h.get(t, 0) + 1
    return dict(sorted(h.items(), key=lambda x: -x[1])[:limit])


def dump_state(tool: DesktopTool, label: str, out_dir: Path, top_ratio: float) -> dict[str, Any]:
    slug = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)[:50]
    path = out_dir / f"{slug}_tree.txt"
    tool.dump_tree(path, max_depth=16, max_controls=5000)
    snap = tool.observe(max_depth=16, max_controls=5000, interactive_only=False)
    controls = snap.get("controls") or []
    win = next((c for c in controls if c.get("depth") == 0), None)
    rect = (win or {}).get("rect") or {}
    win_top = int(rect.get("top") or 0)
    win_h = int(rect.get("h") or 0)

    named = collect_named(controls)
    top_controls = [c for c in controls if in_top_band(c, win_top, win_h, top_ratio)]
    top_named = [ctrl_brief(c) for c in top_controls if (c.get("name") or "").strip()]
    top_interactive = [
        ctrl_brief(c)
        for c in top_controls
        if any(
            t in (c.get("control_type") or "")
            for t in ("Button", "CheckBox", "ComboBox", "MenuItem", "TabItem", "SplitButton", "ToolBar", "ListItem", "Edit", "Hyperlink")
        )
        or (c.get("name") or "").strip()
    ]

    # Group top named by roughly y-row (ribbon rows)
    rows: dict[int, list[str]] = {}
    for c in top_named:
        r = c.get("rect") or {}
        y = int((r.get("top") or 0) // 20 * 20)
        rows.setdefault(y, []).append(c.get("name") or "")

    try:
        shot = str(tool.screenshot(out_dir / f"{slug}.png"))
    except Exception as exc:
        shot = f"error:{exc}"

    return {
        "label": label,
        "window_name": snap.get("window_name"),
        "class_name": snap.get("class_name"),
        "control_count": snap.get("control_count"),
        "named_count": len(named),
        "top_band_control_count": len(top_controls),
        "top_band_named_count": len(top_named),
        "type_hist": type_histogram(controls),
        "top_type_hist": type_histogram(top_controls),
        "class_hist_top40": class_histogram(controls),
        "top_named": top_named,
        "top_interactive": top_interactive[:200],
        "all_named": named,
        "top_name_rows": {str(k): v for k, v in sorted(rows.items())},
        "dump_path": str(path),
        "screenshot": shot,
        "win_rect": rect,
        "top_band_ratio": top_ratio,
    }


def try_click_and_dump(tool: DesktopTool, name: str, out_dir: Path, top_ratio: float) -> dict[str, Any]:
    result: dict[str, Any] = {"click_name": name}
    try:
        result["click"] = tool.click_name(name, timeout_s=2.5)
        time.sleep(0.7)
        result["after"] = dump_state(tool, f"after_click_{name}", out_dir, top_ratio)
        result["ok"] = True
    except Exception as exc:
        result["ok"] = False
        result["error"] = str(exc)
    return result


def hover_scan_top_band(tool: DesktopTool, out_dir: Path, top_ratio: float, step: int = 40) -> dict[str, Any]:
    """Move mouse across top band; after each move, re-observe for tooltip/popup names."""
    import uiautomation as auto

    window = tool._ensure_window()
    r = window.BoundingRectangle
    if not r:
        return {"error": "no rect"}
    left, top, right, bottom = int(r.left), int(r.top), int(r.right), int(r.bottom)
    h = bottom - top
    band_bottom = top + int(h * top_ratio)
    y_mid = top + int(h * 0.12)  # roughly ribbon button row
    names_seen: dict[str, int] = {}
    samples = []
    x = left + 40
    while x < right - 40:
        try:
            auto.MoveTo(x, y_mid)
            time.sleep(0.18)
            snap = tool.observe(max_depth=10, max_controls=800, interactive_only=False)
            for c in snap.get("controls") or []:
                n = (c.get("name") or "").strip()
                if n:
                    names_seen[n] = names_seen.get(n, 0) + 1
            # capture any control near mouse with small height (tooltips)
            near = []
            for c in snap.get("controls") or []:
                rr = c.get("rect") or {}
                if not rr:
                    continue
                if abs((rr.get("top", 0) + rr.get("bottom", 0)) / 2 - y_mid) < 80 and (c.get("name") or "").strip():
                    near.append(c.get("name"))
            samples.append({"x": x, "y": y_mid, "near_names": near[:15]})
        except Exception as exc:
            samples.append({"x": x, "error": str(exc)})
        x += step
    try:
        shot = str(tool.screenshot(out_dir / "hover_scan.png"))
    except Exception as exc:
        shot = f"error:{exc}"
    return {
        "y": y_mid,
        "band": [left, top, right, band_bottom],
        "unique_names": sorted(names_seen.keys()),
        "name_counts": dict(sorted(names_seen.items(), key=lambda x: -x[1])[:80]),
        "samples": samples[:60],
        "screenshot": shot,
    }


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    tool = DesktopTool(
        DesktopToolConfig(
            after_launch_wait_s=args.wait,
            observe_max_depth=16,
            observe_max_controls=5000,
        )
    )
    summary: dict[str, Any] = {"steps": []}

    print("=== Open / attach ===")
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
    except Exception as exc:
        print("ERROR", exc)
        summary["error"] = str(exc)
        (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    time.sleep(0.4)
    try:
        tool.focus_document()
        tool.type_text(f"ribbon probe {time.strftime('%H:%M:%S')}\n", focus_document_first=True)
    except Exception as exc:
        summary["seed_error"] = str(exc)

    print("=== Baseline deep dump ===")
    baseline = dump_state(tool, "baseline", out_dir, args.top_band_ratio)
    summary["baseline"] = baseline
    print(
        f"  controls={baseline['control_count']} named={baseline['named_count']} "
        f"top_named={baseline['top_band_named_count']}"
    )
    print("  top names:", [c["name"] for c in baseline["top_named"][:40]])
    print("  type_hist:", baseline["type_hist"])

    # Click each ribbon tab we know
    for tab in ("开始", "插入", "页面", "引用", "审阅", "视图", "工具", "文件"):
        print(f"=== Click tab {tab!r} ===")
        r = try_click_and_dump(tool, tab, out_dir, args.top_band_ratio)
        summary.setdefault("tabs", []).append(r)
        if r.get("ok"):
            after = r["after"]
            print(
                f"  after: controls={after['control_count']} named={after['named_count']} "
                f"top_named={after['top_band_named_count']}"
            )
            print("  top names:", [c["name"] for c in after["top_named"][:50]])
        else:
            print("  fail:", r.get("error"))
        time.sleep(0.3)

    # Ensure 开始 selected for hover
    try:
        tool.click_name("开始", timeout_s=2.0)
        time.sleep(0.5)
    except Exception:
        pass

    print("=== Hover scan top band ===")
    try:
        hover = hover_scan_top_band(tool, out_dir, args.top_band_ratio, step=48)
        summary["hover_scan"] = hover
        print(f"  unique names during hover: {len(hover.get('unique_names') or [])}")
        print("  sample:", (hover.get("unique_names") or [])[:40])
    except Exception as exc:
        summary["hover_scan"] = {"error": str(exc)}
        print("  hover error:", exc)

    # Diff: names only present after 开始 vs 插入
    tabs = summary.get("tabs") or []
    by_name = {t.get("click_name"): t for t in tabs if t.get("ok")}
    if "开始" in by_name and "插入" in by_name:
        n_start = {c["name"] for c in by_name["开始"]["after"]["top_named"]}
        n_insert = {c["name"] for c in by_name["插入"]["after"]["top_named"]}
        summary["diff_start_vs_insert"] = {
            "only_start": sorted(n_start - n_insert),
            "only_insert": sorted(n_insert - n_start),
            "both": sorted(n_start & n_insert),
        }
        print("=== Diff 开始 vs 插入 (top-band names) ===")
        print("  only_start:", summary["diff_start_vs_insert"]["only_start"][:40])
        print("  only_insert:", summary["diff_start_vs_insert"]["only_insert"][:40])

    # Keyword search across all dumps
    keywords = [
        "加粗", "倾斜", "下划线", "字体", "字号", "颜色", "居中", "对齐", "项目符号",
        "编号", "增大", "减小", "样式", "标题", "格式刷", "剪切", "复制", "粘贴",
        "撤销", "查找", "替换", "表格", "图片", "超链接", "页眉", "页脚",
        "Bold", "Italic", "Font", "Size", "Center", "Bullet",
    ]
    all_names = set()
    for t in tabs:
        if t.get("ok"):
            for c in t["after"].get("all_named") or []:
                all_names.add(c.get("name") or "")
    for c in baseline.get("all_named") or []:
        all_names.add(c.get("name") or "")
    for n in (summary.get("hover_scan") or {}).get("unique_names") or []:
        all_names.add(n)
    hits = {k: [n for n in all_names if k.lower() in n.lower()] for k in keywords}
    hits = {k: v for k, v in hits.items() if v}
    summary["keyword_hits_across_probe"] = hits
    print("=== Keyword hits ===")
    for k, v in hits.items():
        print(f"  {k}: {v[:10]}")

    out = out_dir / "summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSummary: {out}")
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
