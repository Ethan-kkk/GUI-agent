"""Verify product set_wps_paragraph path (line spacing + first-line indent).

Usage:
  set PYTHONPATH=src
  python experiments/wps_paragraph_product_verify.py
"""
from __future__ import annotations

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
    set_wps_paragraph,
)

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
OUT_DIR = ROOT / "logs" / "wps_paragraph_product"
ARTIFACT = ROOT / "artifacts" / "wps" / "paragraph_product.docx"


def dismiss(tool: DesktopTool, n: int = 4) -> None:
    for _ in range(n):
        try:
            tool.press("Esc")
            time.sleep(0.1)
        except Exception:
            pass


def inspect_docx(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    spacing: list[dict[str, Any]] = []
    indents: list[dict[str, Any]] = []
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
            for k in ("firstLine", "firstLineChars", "left", "right", "hanging")
            if ind.get(f"{{{NS['w']}}}{k}") is not None
        }
        if item:
            indents.append(item)
    texts = [
        "".join(t.text or "" for t in p.findall(".//w:t", NS))
        for p in root.findall(".//w:p", NS)
    ]
    return {
        "spacing": spacing,
        "indents": indents,
        "sample_text": "".join(texts)[:120],
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    tool = DesktopTool(DesktopToolConfig())
    result: dict[str, Any] = {}
    try:
        opened = open_wps_writer(tool, ensure_document=True)
        result["window"] = opened
        dismiss(tool)
        new_wps_blank_document(tool)
        time.sleep(0.5)
        dismiss(tool)
        tool.focus_document()
        tool.type_text("段落产品路径第一段。\n第二段默认。")
        time.sleep(0.3)

        apply_info = set_wps_paragraph(
            tool,
            line_spacing="1.5",
            first_line_indent=True,
            paragraph=1,
            select="paragraph",
        )
        result["apply"] = apply_info
        dismiss(tool)

        if ARTIFACT.exists():
            ARTIFACT.unlink()
        save = tool.save_as(str(ARTIFACT), file_type="docx", profile=WPS_SAVE_AS_PROFILE)
        result["save"] = save
        ooxml = inspect_docx(ARTIFACT)
        result["ooxml"] = ooxml
        line_ok = any(str(s.get("line")) == "360" for s in ooxml.get("spacing") or [])
        indent_ok = any(
            s.get("firstLine") is not None or s.get("firstLineChars") is not None
            for s in ooxml.get("indents") or []
        )
        result["success"] = bool(line_ok and indent_ok)
        result["checks"] = {"line_360": line_ok, "first_line_indent": indent_ok}
    except Exception as exc:
        result["success"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
        dismiss(tool)

    out = OUT_DIR / "summary.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"success": result.get("success"), "checks": result.get("checks"), "error": result.get("error"), "out": str(out)}, ensure_ascii=False))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
