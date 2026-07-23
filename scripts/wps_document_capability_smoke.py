"""Smoke tests for the generic DocumentSpec and WPS document capability.

These tests avoid launching WPS.  They exercise the architecture boundary:
natural-language task → capability selection → structured spec/rendered pipeline.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.capabilities.base import CapabilityContext
from manual_agent.capabilities.registry import build_default_registry
from manual_agent.document_spec import BlockFormat, DocumentBlock, DocumentSpec
from manual_agent.domains.wps.document_capability import WPSDocumentGenerationCapability
from manual_agent.manual_manager import ManualManager


class DummyPlanner:
    api_key = ""
    base_url = ""
    token_usage = {"prompt": 0, "completion": 0, "total": 0}


def test_block_format_roundtrip() -> None:
    block = DocumentBlock.from_dict(
        {
            "type": "paragraph",
            "role": "byline",
            "text": "——作者",
            "format": {
                "alignment": "right",
                "size_pt": 12,
                "bold": False,
                "first_line_indent": False,
            },
        }
    )
    assert block.role == "byline"
    assert block.format.alignment == "right"
    assert block.format.size_pt == 12
    assert block.format.bold is False
    assert block.format.first_line_indent is False


def test_subtitle_lifted_to_block_without_invented_format() -> None:
    """Legacy subtitle string becomes a block; format stays empty (no heuristic)."""
    spec = DocumentSpec.from_dict(
        {
            "doc_type": "article",
            "title": "世界杯宣传",
            "subtitle": "——组委会",
            "blocks": [{"type": "paragraph", "role": "body", "text": "正文段落"}],
            "style": {},
            "output": {},
        }
    )
    assert spec.subtitle is None
    assert spec.blocks[0].role == "subtitle"
    assert spec.blocks[0].text == "——组委会"
    assert spec.blocks[0].format.alignment is None


def test_executor_applies_explicit_alignment_only() -> None:
    cap = WPSDocumentGenerationCapability()
    right = DocumentBlock(
        type="paragraph",
        role="byline",
        text="——作者",
        format=BlockFormat(alignment="right"),
    )
    plain = DocumentBlock(
        type="paragraph",
        role="byline",
        text="——作者",
        format=BlockFormat(),
    )
    style_spec = DocumentSpec.from_dict(
        {
            "doc_type": "article",
            "title": "T",
            "blocks": [{"type": "paragraph", "text": "x", "role": "body"}],
            "style": {"body_first_line_indent": True, "body_line_spacing": "1.5"},
            "output": {},
        }
    )
    right_steps = cap._format_steps_for_paragraph(2, right, style_spec, prefix="byline")
    plain_steps = cap._format_steps_for_paragraph(2, plain, style_spec, prefix="plain")
    assert any(s.manual == "wps/set_alignment" and s.args.get("alignment") == "right" for s in right_steps)
    assert not any(s.manual == "wps/set_alignment" for s in plain_steps)
    # byline is not body — should not inherit first-line indent from style
    assert not any(s.manual == "wps/set_first_line_indent" for s in plain_steps)


async def main() -> int:
    test_block_format_roundtrip()
    test_subtitle_lifted_to_block_without_invented_format()
    test_executor_applies_explicit_alignment_only()

    project_root = Path(__file__).resolve().parents[1]
    task = "请用 WPS 写一篇关于桌面自动化阶段成果的报告，保存为 docx 并导出 PDF"
    context = CapabilityContext(
        task=task,
        project_root=project_root,
        options=SimpleNamespace(dry_run=True),
        planner=DummyPlanner(),
        manual_manager=ManualManager(project_root / "manuals"),
        desktop=None,
        logs_dir=project_root / "logs",
        screenshot_dir=project_root / "logs" / "screenshots",
    )
    registry = build_default_registry(desktop_enabled=True)
    selected = registry.select(task, context)
    assert selected is not None, "WPS document capability should match WPS writing task"
    capability, match = selected
    assert match.capability_name == "wps_document_generation"
    result = await capability.run(context)
    assert result.success, result.message
    data = result.data
    spec = DocumentSpec.from_dict(data["spec"])
    assert spec.title
    assert spec.blocks
    assert data["dry_run"] is True
    assert data["steps"], "dry run should expose the deterministic manual pipeline"
    manuals = [step["manual"] for step in data["steps"]]
    assert manuals[:3] == ["wps/open_writer", "wps/new_document", "wps/write_document_content"]
    assert "wps/save_document" in manuals
    assert "wps/export_pdf" in manuals
    assert "rendered" in data and "paragraphs" in data["rendered"]

    # Article fallback should emit a right-aligned byline when no API key.
    article_task = "请用 WPS 写一篇世界杯宣传文章，保存为 docx 并导出 PDF"
    article_ctx = CapabilityContext(
        task=article_task,
        project_root=project_root,
        options=SimpleNamespace(dry_run=True),
        planner=DummyPlanner(),
        manual_manager=ManualManager(project_root / "manuals"),
        desktop=None,
        logs_dir=project_root / "logs",
        screenshot_dir=project_root / "logs" / "screenshots",
    )
    article_result = await capability.run(article_ctx)
    assert article_result.success, article_result.message
    article_data = article_result.data
    bylines = [
        p for p in article_data["rendered"]["paragraphs"] if p.get("role") in {"byline", "subtitle"}
    ]
    assert bylines, "article fallback should include a byline/subtitle block"
    assert any(
        (p.get("format") or {}).get("alignment") == "right"
        or (p.get("resolved_format") or {}).get("alignment") == "right"
        for p in bylines
    ), "byline format.alignment should be right when AI/fallback decides so"
    assert any(
        step["manual"] == "wps/set_alignment" and step["args"].get("alignment") == "right"
        for step in article_data["steps"]
    ), "pipeline should include right-align manual for byline"

    print("capability smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
