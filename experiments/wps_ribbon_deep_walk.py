"""Deeper WPS ribbon walk: all UIA props on KxWpsMainWindow, dismiss banners, KeyTips.

Usage:
  python experiments/wps_ribbon_deep_walk.py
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
from manual_agent.wps_app import open_wps_writer  # noqa: E402


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", default="logs/wps_ribbon_deep")
    p.add_argument("--wait", type=float, default=3.0)
    p.add_argument("--max-nodes", type=int, default=4000)
    return p.parse_args()


def node_props(ctrl: Any) -> dict[str, Any]:
    def g(attr: str, default=None):
        try:
            v = getattr(ctrl, attr, default)
            if callable(v):
                return default
            return v
        except Exception:
            return default

    name = ""
    try:
        name = (ctrl.Name or "").strip()
    except Exception:
        pass
    ctype = ""
    try:
        ctype = str(ctrl.ControlTypeName or "")
    except Exception:
        pass
    class_name = ""
    try:
        class_name = str(ctrl.ClassName or "")
    except Exception:
        pass
    auto_id = ""
    try:
        auto_id = str(ctrl.AutomationId or "")
    except Exception:
        pass
    help_text = ""
    try:
        help_text = str(ctrl.HelpText or "")
    except Exception:
        pass
    accel = ""
    try:
        accel = str(ctrl.AcceleratorKey or "")
    except Exception:
        pass
    access = ""
    try:
        access = str(ctrl.AccessKey or "")
    except Exception:
        pass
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
        pass

    legacy = {}
    try:
        leg = ctrl.GetLegacyIAccessiblePattern()
        if leg:
            for key in ("Name", "Description", "Value", "DefaultAction", "Role", "State"):
                try:
                    v = getattr(leg, key, None)
                    if v is not None and str(v).strip():
                        legacy[key] = str(v).strip()[:200]
                except Exception:
                    pass
    except Exception:
        pass

    return {
        "name": name,
        "control_type": ctype,
        "class_name": class_name,
        "automation_id": auto_id,
        "help_text": help_text,
        "accelerator": accel,
        "access_key": access,
        "legacy": legacy,
        "rect": rect,
    }


def walk(ctrl: Any, depth: int, max_depth: int, max_nodes: int, out: list[dict], path: str = "") -> None:
    if len(out) >= max_nodes or depth > max_depth:
        return
    props = node_props(ctrl)
    props["depth"] = depth
    props["path"] = path
    out.append(props)
    try:
        children = ctrl.GetChildren()
    except Exception:
        children = []
    for i, child in enumerate(children):
        if len(out) >= max_nodes:
            break
        walk(child, depth + 1, max_depth, max_nodes, out, f"{path}/{i}")


def find_by_class(nodes: list[dict], substr: str) -> list[dict]:
    s = substr.lower()
    return [n for n in nodes if s in (n.get("class_name") or "").lower()]


def interesting(n: dict) -> bool:
    if (n.get("name") or "").strip():
        return True
    if (n.get("help_text") or "").strip():
        return True
    if (n.get("access_key") or "").strip():
        return True
    if (n.get("automation_id") or "").strip():
        return True
    leg = n.get("legacy") or {}
    if any(leg.get(k) for k in ("Name", "Description", "DefaultAction")):
        return True
    cls = n.get("class_name") or ""
    if any(x in cls for x in ("Rb", "Ribbon", "Font", "Qat", "Tool", "Combo", "Gallery")):
        return True
    return False


def main() -> int:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    tool = DesktopTool(
        DesktopToolConfig(after_launch_wait_s=args.wait, observe_max_depth=16, observe_max_controls=5000)
    )
    summary: dict[str, Any] = {}

    print("=== open ===")
    info = open_wps_writer(tool, attach_existing=True, wait_s=args.wait, ensure_document=True)
    print(info)
    summary["window"] = info
    time.sleep(1.0)

    # Dismiss recovery / tip banners if present
    for name in ("不再提醒", "关闭", "确定", "取消"):
        try:
            tool.click_name(name, timeout_s=1.0)
            print(f"clicked banner: {name}")
            time.sleep(0.3)
        except Exception:
            pass

    try:
        tool.focus_document()
        tool.type_text("ribbon deep walk\n", focus_document_first=True)
        time.sleep(0.3)
        tool.click_name("开始", timeout_s=2.0)
        time.sleep(0.6)
    except Exception as exc:
        summary["prep_error"] = str(exc)

    window = tool._ensure_window()
    print("=== full walk from main window ===")
    nodes: list[dict] = []
    walk(window, 0, 18, args.max_nodes, nodes)
    summary["node_count"] = len(nodes)
    print(f"nodes={len(nodes)}")

    # Stats
    named = [n for n in nodes if n.get("name")]
    with_help = [n for n in nodes if n.get("help_text")]
    with_access = [n for n in nodes if n.get("access_key")]
    with_auto = [n for n in nodes if n.get("automation_id")]
    with_legacy_name = [n for n in nodes if (n.get("legacy") or {}).get("Name")]
    with_legacy_desc = [n for n in nodes if (n.get("legacy") or {}).get("Description")]
    summary["counts"] = {
        "named": len(named),
        "help_text": len(with_help),
        "access_key": len(with_access),
        "automation_id": len(with_auto),
        "legacy_name": len(with_legacy_name),
        "legacy_desc": len(with_legacy_desc),
    }
    print("counts", summary["counts"])

    # Class histogram for ribbon-ish
    cls_hist: dict[str, int] = {}
    for n in nodes:
        c = n.get("class_name") or "(empty)"
        cls_hist[c] = cls_hist.get(c, 0) + 1
    summary["class_hist"] = dict(sorted(cls_hist.items(), key=lambda x: -x[1])[:60])

    # Focus on KRb* / ribbon region (y near top of KxWpsMainWindow)
    wps_main = None
    for n in nodes:
        if n.get("class_name") == "KxWpsMainWindow":
            wps_main = n
            break
    summary["kx_wps_main"] = wps_main

    rb_nodes = [n for n in nodes if "Rb" in (n.get("class_name") or "") or "Ribbon" in (n.get("class_name") or "")]
    summary["rb_nodes"] = rb_nodes
    print(f"Rb*/Ribbon class nodes: {len(rb_nodes)}")
    for n in rb_nodes[:40]:
        print(
            f"  d={n['depth']} {n.get('class_name')} type={n.get('control_type')} "
            f"name={n.get('name')!r} help={n.get('help_text')!r} id={n.get('automation_id')!r} "
            f"legacy={n.get('legacy')}"
        )

    # All interesting nodes in top 220px of window
    win_rect = nodes[0].get("rect") if nodes else None
    top_interesting = []
    if win_rect:
        y_cut = win_rect["top"] + 220
        for n in nodes:
            r = n.get("rect") or {}
            if not r:
                continue
            if r.get("top", 99999) > y_cut:
                continue
            if interesting(n) or (r.get("h", 0) > 0 and r.get("w", 0) > 0 and not n.get("name")):
                # keep small buttons even without name
                if interesting(n) or (
                    r.get("w", 0) <= 80 and r.get("h", 0) <= 80 and any(t in (n.get("control_type") or "") for t in ("Button", "CheckBox", "ComboBox", "Edit", "Split"))
                ):
                    top_interesting.append(n)
    summary["top_interesting"] = top_interesting
    print(f"top_interesting: {len(top_interesting)}")
    for n in top_interesting[:80]:
        print(
            f"  d={n['depth']} {n.get('control_type')} {n.get('class_name')} "
            f"name={n.get('name')!r} help={n.get('help_text')!r} acc={n.get('access_key')!r} "
            f"id={n.get('automation_id')!r} rect={n.get('rect')} legacy={n.get('legacy')}"
        )

    # Walk only KxWpsMainWindow subtree if found via UIA search
    print("=== walk KxWpsMainWindow only ===")
    try:
        child = window.WindowControl(searchDepth=8, ClassName="KxWpsMainWindow")
        if child and child.Exists(0, 0):
            sub: list[dict] = []
            walk(child, 0, 14, 3000, sub)
            summary["kx_subtree_count"] = len(sub)
            summary["kx_named"] = [n for n in sub if n.get("name")]
            summary["kx_help"] = [n for n in sub if n.get("help_text")]
            summary["kx_rb"] = [n for n in sub if "Rb" in (n.get("class_name") or "")]
            print(f"kx nodes={len(sub)} named={len(summary['kx_named'])} help={len(summary['kx_help'])} rb={len(summary['kx_rb'])}")
            for n in summary["kx_named"][:50]:
                print(f"  named: {n.get('class_name')} {n.get('name')!r} help={n.get('help_text')!r}")
            for n in summary["kx_help"][:50]:
                print(f"  help: {n.get('class_name')} name={n.get('name')!r} help={n.get('help_text')!r}")
            # all classes in kx
            ch: dict[str, int] = {}
            for n in sub:
                c = n.get("class_name") or "(empty)"
                ch[c] = ch.get(c, 0) + 1
            summary["kx_class_hist"] = dict(sorted(ch.items(), key=lambda x: -x[1])[:40])
            print("kx class hist", summary["kx_class_hist"])
        else:
            summary["kx_error"] = "KxWpsMainWindow not found"
            print("KxWpsMainWindow not found")
    except Exception as exc:
        summary["kx_error"] = str(exc)
        print("kx walk error", exc)

    # Alt KeyTips: press Alt, dump help/name again
    print("=== Alt KeyTips ===")
    try:
        tool.press("Alt")
        time.sleep(1.0)
        nodes_alt: list[dict] = []
        walk(window, 0, 16, args.max_nodes, nodes_alt)
        alt_named = [n for n in nodes_alt if n.get("name") or n.get("help_text") or n.get("access_key")]
        summary["alt"] = {
            "node_count": len(nodes_alt),
            "interesting": [
                {
                    "name": n.get("name"),
                    "help": n.get("help_text"),
                    "access": n.get("access_key"),
                    "class": n.get("class_name"),
                    "type": n.get("control_type"),
                    "legacy": n.get("legacy"),
                    "rect": n.get("rect"),
                }
                for n in alt_named
            ][:150],
        }
        print(f"alt nodes={len(nodes_alt)} interesting={len(alt_named)}")
        for n in alt_named[:40]:
            print(f"  {n.get('class_name')} name={n.get('name')!r} help={n.get('help_text')!r} access={n.get('access_key')!r}")
        try:
            summary["alt_shot"] = str(tool.screenshot(out_dir / "alt_keytips.png"))
        except Exception:
            pass
        tool.press("Esc")
        time.sleep(0.2)
    except Exception as exc:
        summary["alt_error"] = str(exc)

    # Try expanding QAT / more commands arrow near ribbon
    print("=== dump raw tree text ===")
    dump_path = out_dir / "full_props.jsonl"
    with dump_path.open("w", encoding="utf-8") as f:
        for n in nodes:
            f.write(json.dumps(n, ensure_ascii=False) + "\n")
    summary["props_jsonl"] = str(dump_path)

    # Keyword scan on any text field
    keys = ["加粗", "倾斜", "字体", "字号", "居中", "项目符号", "格式刷", "粘贴", "颜色", "样式", "标题"]
    blob_hits = {k: [] for k in keys}
    for n in nodes + (summary.get("alt") or {}).get("interesting") or []:
        texts = [
            n.get("name") or "",
            n.get("help_text") or "",
            n.get("access_key") or "",
            n.get("automation_id") or "",
            str((n.get("legacy") or {}).get("Name") or ""),
            str((n.get("legacy") or {}).get("Description") or ""),
        ]
        joined = " ".join(texts)
        for k in keys:
            if k in joined:
                blob_hits[k].append(
                    {
                        "name": n.get("name"),
                        "help": n.get("help_text"),
                        "class": n.get("class_name"),
                        "legacy": n.get("legacy"),
                    }
                )
    summary["keyword_prop_hits"] = {k: v for k, v in blob_hits.items() if v}
    print("keyword prop hits", {k: len(v) for k, v in summary["keyword_prop_hits"].items()})

    out = out_dir / "summary.json"
    # shrink huge lists for summary
    slim = dict(summary)
    slim["top_interesting"] = top_interesting[:120]
    slim["rb_nodes"] = rb_nodes[:80]
    if "kx_named" in slim:
        slim["kx_named"] = slim["kx_named"][:80]
    if "kx_help" in slim:
        slim["kx_help"] = slim["kx_help"][:80]
    out.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Summary", out)
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
