"""ElementFromPoint + long-hover tooltip + group dialog launcher on ribbon."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import uiautomation as auto  # noqa: E402

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.wps_app import open_wps_writer  # noqa: E402


def describe_from_point(x: int, y: int) -> dict[str, Any]:
    try:
        el = auto.ControlFromPoint(x, y)
    except Exception as e:
        return {"error": str(e)}
    if not el:
        return {"error": "none"}
    out: dict[str, Any] = {}
    for attr in (
        "Name",
        "ClassName",
        "ControlTypeName",
        "AutomationId",
        "HelpText",
        "AccessKey",
        "AcceleratorKey",
    ):
        try:
            v = getattr(el, attr, None)
            out[attr] = "" if v is None else str(v).strip()
        except Exception as e:
            out[attr] = f"err:{e}"
    try:
        r = el.BoundingRectangle
        out["rect"] = {
            "l": int(r.left),
            "t": int(r.top),
            "r": int(r.right),
            "b": int(r.bottom),
        }
    except Exception:
        pass
    try:
        leg = el.GetLegacyIAccessiblePattern()
        if leg:
            legd = {}
            for k in (
                "Name",
                "Description",
                "Value",
                "DefaultAction",
                "Role",
                "State",
                "KeyboardShortcut",
                "Help",
            ):
                try:
                    v = getattr(leg, k, None)
                    if v is not None and str(v).strip():
                        legd[k] = str(v).strip()[:200]
                except Exception:
                    pass
            out["legacy"] = legd
    except Exception:
        pass
    parents = []
    p = el
    for _ in range(6):
        try:
            p = p.GetParentControl()
        except Exception:
            break
        if not p:
            break
        try:
            parents.append(
                {
                    "Name": (p.Name or "").strip() if p.Name else "",
                    "Class": str(p.ClassName or ""),
                    "Type": str(p.ControlTypeName or ""),
                }
            )
        except Exception:
            parents.append({"err": True})
    out["parents"] = parents
    return out


def walk_collect(ctrl, pred, depth=0, max_d=20, out=None):
    if out is None:
        out = []
    if depth > max_d:
        return out
    try:
        cls = str(ctrl.ClassName or "")
    except Exception:
        cls = ""
    if pred(cls, ctrl):
        out.append(ctrl)
    try:
        children = ctrl.GetChildren()
    except Exception:
        children = []
    for c in children:
        walk_collect(c, pred, depth + 1, max_d, out)
    return out


def main() -> int:
    out_dir = Path("logs/wps_ribbon_deep")
    out_dir.mkdir(parents=True, exist_ok=True)

    tool = DesktopTool(DesktopToolConfig(after_launch_wait_s=2))
    info = open_wps_writer(tool, attach_existing=True, ensure_document=True)
    print("window", info)
    for n in ("不再提醒", "关闭"):
        try:
            tool.click_name(n, timeout_s=0.6)
        except Exception:
            pass
    try:
        tool.click_name("开始", timeout_s=2)
        time.sleep(0.5)
    except Exception as e:
        print("tab", e)

    window = tool._ensure_window()
    kx = window.WindowControl(searchDepth=8, ClassName="KxWpsMainWindow")
    assert kx.Exists(0, 0)
    kx_rect = kx.BoundingRectangle
    print("kx", kx_rect.left, kx_rect.top, kx_rect.right, kx_rect.bottom)

    target_cls = {
        "KToolButton",
        "KMenuButton",
        "KQuickMenuButton",
        "KLiteButton",
        "KRbLogicGroup_Button",
    }
    targets: list[tuple[str, int, int, int, int]] = []

    def pred(cls, ctrl):
        if cls not in target_cls:
            return False
        try:
            r = ctrl.BoundingRectangle
            if not r or r.bottom - r.top <= 0 or r.right - r.left <= 0:
                return False
            cy = (r.top + r.bottom) // 2
            if kx_rect.top <= cy <= kx_rect.top + 200:
                targets.append(
                    (cls, int(r.left), int(r.top), int(r.right), int(r.bottom))
                )
                return True
        except Exception:
            return False
        return False

    walk_collect(kx, pred)
    seen = set()
    uniq = []
    for t in targets:
        cx = (t[1] + t[3]) // 2
        cy = (t[2] + t[4]) // 2
        key = (cx // 4, cy // 4)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)
    print("ribbon targets", len(uniq))

    efp = []
    for cls, l, t, r, b in uniq:
        cx = (l + r) // 2
        cy = (t + b) // 2
        d = describe_from_point(cx, cy)
        d["target_cls"] = cls
        d["xy"] = [cx, cy]
        efp.append(d)
        n = d.get("Name") or (d.get("legacy") or {}).get("Name") or ""
        h = d.get("HelpText") or ""
        if n or h:
            print(
                f"HIT EFP {cls} ({cx},{cy}) name={n!r} help={h!r} class={d.get('ClassName')}"
            )

    print(
        "efp named",
        sum(
            1
            for d in efp
            if d.get("Name") or (d.get("legacy") or {}).get("Name")
        ),
    )

    hover_hits = []
    step = max(1, len(uniq) // 25)
    sample = uniq[::step][:25]
    for cls, l, t, r, b in sample:
        cx = (l + r) // 2
        cy = (t + b) // 2
        try:
            auto.MoveTo(cx, cy)
            time.sleep(0.55)
        except Exception as e:
            hover_hits.append({"xy": [cx, cy], "move_err": str(e)})
            continue
        d = describe_from_point(cx, cy)
        tips = []
        try:
            root = auto.GetRootControl()
            for child in root.GetChildren():
                try:
                    name = (child.Name or "").strip() if child.Name else ""
                    cls2 = str(child.ClassName or "")
                    rr = child.BoundingRectangle
                    if not rr:
                        continue
                    w = rr.right - rr.left
                    h = rr.bottom - rr.top
                    if 10 < w < 400 and 10 < h < 120:
                        if abs((rr.left + rr.right) // 2 - cx) < 300 and abs(
                            rr.top - cy
                        ) < 200:
                            tip = {
                                "name": name,
                                "class": cls2,
                                "rect": [
                                    int(rr.left),
                                    int(rr.top),
                                    int(rr.right),
                                    int(rr.bottom),
                                ],
                                "type": str(child.ControlTypeName or ""),
                            }
                            try:
                                for gc in child.GetChildren()[:5]:
                                    gn = (gc.Name or "").strip() if gc.Name else ""
                                    if gn:
                                        tip.setdefault("child_names", []).append(gn)
                            except Exception:
                                pass
                            tips.append(tip)
                except Exception:
                    continue
        except Exception as e:
            tips = [{"scan_err": str(e)}]
        hit = {
            "cls": cls,
            "xy": [cx, cy],
            "efp_name": d.get("Name"),
            "efp_help": d.get("HelpText"),
            "efp_class": d.get("ClassName"),
            "legacy": d.get("legacy"),
            "tips": tips,
        }
        hover_hits.append(hit)
        if d.get("Name") or d.get("HelpText") or tips:
            print("HOVER", hit)

    print("=== group launchers ===")
    group_btns = []

    def pred_group(cls, ctrl):
        if cls != "KRbLogicGroup_Button":
            return False
        try:
            r = ctrl.BoundingRectangle
            if r and r.bottom > r.top:
                group_btns.append(
                    (int(r.left), int(r.top), int(r.right), int(r.bottom))
                )
                return True
        except Exception:
            return False
        return False

    walk_collect(kx, pred_group)
    print("group buttons", group_btns)
    group_results = []
    for l, t, r, b in group_btns:
        cx = (l + r) // 2
        cy = (t + b) // 2
        before_names = set()
        try:
            snap = tool.observe(
                max_depth=12, max_controls=800, interactive_only=False
            )
            before_names = {
                (c.get("name") or "").strip()
                for c in snap.get("controls") or []
                if (c.get("name") or "").strip()
            }
        except Exception:
            pass
        try:
            auto.Click(cx, cy)
            time.sleep(0.8)
        except Exception as e:
            group_results.append({"xy": [cx, cy], "err": str(e)})
            continue
        after = []
        try:
            snap = tool.observe(
                max_depth=14, max_controls=1500, interactive_only=False
            )
            after_names = {
                (c.get("name") or "").strip()
                for c in snap.get("controls") or []
                if (c.get("name") or "").strip()
            }
            new = sorted(after_names - before_names)
            after = new
            print(f"group click ({cx},{cy}) new names:", new[:40])
        except Exception as e:
            after = [f"err:{e}"]
        tops = []
        try:
            root = auto.GetRootControl()
            for child in root.GetChildren():
                try:
                    name = (child.Name or "").strip() if child.Name else ""
                    cls2 = str(child.ClassName or "")
                    if (
                        name
                        or "Dlg" in cls2
                        or "Popup" in cls2
                        or "Menu" in cls2
                        or "Tip" in cls2
                    ):
                        tops.append(
                            {
                                "name": name,
                                "class": cls2,
                                "type": str(child.ControlTypeName or ""),
                            }
                        )
                except Exception:
                    pass
        except Exception:
            pass
        group_results.append(
            {"xy": [cx, cy], "new_names": after, "top_windows": tops[:30]}
        )
        try:
            tool.press("Esc")
            time.sleep(0.2)
        except Exception:
            pass

    print("=== parent chain sample ===")
    samples_xy = [
        (709, 144),
        (737, 144),
        (857, 144),
        (1022, 144),
        (1106, 144),
        (1162, 116),
        (640, 116),
    ]
    parent_samples = []
    for xy in samples_xy:
        d = describe_from_point(*xy)
        parent_samples.append({"xy": list(xy), **d})
        print(
            xy,
            "name",
            d.get("Name"),
            "class",
            d.get("ClassName"),
            "parents",
            d.get("parents"),
        )

    out = {
        "efp_count": len(efp),
        "efp_with_name": [
            d
            for d in efp
            if d.get("Name") or (d.get("legacy") or {}).get("Name")
        ],
        "efp_all": efp,
        "hover_hits": hover_hits,
        "group_results": group_results,
        "parent_samples": parent_samples,
    }
    path = out_dir / "efp_hover.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", path)
    print("efp_with_name count", len(out["efp_with_name"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
