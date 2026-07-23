"""WPS document generation capability.

This module contains WPS-specific orchestration.  The generic Agent only selects
this capability; it does not know how WPS writes or formats documents.
"""
from __future__ import annotations

import json
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from manual_agent.capabilities.base import CapabilityContext, CapabilityMatch, CapabilityResult
from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig
from manual_agent.document_spec import BlockFormat, DocumentBlock, DocumentSpec
from manual_agent.manual_executor import ManualRunConfig, ManualRunner


NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


DOCUMENT_KEYWORDS = (
    "wps",
    "WPS",
    "文档",
    "docx",
    "pdf",
    "报告",
    "文章",
    "通知",
    "总结",
    "纪要",
    "备忘录",
    "信函",
    "演讲稿",
    "发言稿",
    "写一篇",
    "生成一篇",
    "撰写",
    "排版",
    "导出",
    "保存",
)

WRITE_INTENT_KEYWORDS = (
    "写",
    "生成",
    "撰写",
    "编写",
    "草拟",
    "起草",
    "创建一份",
    "创建一篇",
    "做一份",
    "做一篇",
    "搞一份",
    "搞一篇",
    "输出一篇",
)


@dataclass
class RenderedDocument:
    title: str
    body: str
    paragraph_blocks: list[tuple[int, DocumentBlock, str]] = field(default_factory=list)


@dataclass(frozen=True)
class ManualStep:
    name: str
    manual: str
    args: dict[str, Any]


class WPSDocumentGenerationCapability:
    """Generate a block-based document spec, then execute it through WPS manuals."""

    name = "wps_document_generation"

    def match(self, task: str, context: CapabilityContext) -> CapabilityMatch | None:
        text = task or ""
        if not text.strip():
            return None
        lower = text.lower()
        has_document = any(keyword.lower() in lower for keyword in DOCUMENT_KEYWORDS)
        has_write_intent = any(keyword.lower() in lower for keyword in WRITE_INTENT_KEYWORDS)
        wants_wps = "wps" in lower or "docx" in lower or "pdf" in lower or "文字" in text
        if wants_wps and has_document and has_write_intent:
            return CapabilityMatch(self.name, 0.95, "WPS/document generation task")
        if wants_wps and has_write_intent:
            return CapabilityMatch(self.name, 0.85, "WPS writing task")
        if has_document and has_write_intent and context.desktop is not None:
            return CapabilityMatch(self.name, 0.7, "desktop document writing task")
        if wants_wps and has_document and not any(term in lower for term in ("打开", "查询", "观察", "测试手册", "调用手册")):
            return CapabilityMatch(self.name, 0.65, "WPS document task")
        return None

    async def run(self, context: CapabilityContext) -> CapabilityResult:
        started = time.perf_counter()
        dry_run = bool(getattr(context.options, "dry_run", True))
        logs_dir = context.logs_dir
        logs_dir.mkdir(parents=True, exist_ok=True)
        context.screenshot_dir.mkdir(parents=True, exist_ok=True)

        try:
            spec = await self._generate_spec(context)
            rendered = self._render_document(spec)
            docx_path, pdf_path = self._resolve_output_paths(spec, context.project_root)
            existing_error = self._existing_output_error(docx_path, pdf_path, dry_run=dry_run)
            if existing_error:
                return CapabilityResult(
                    success=False,
                    capability_name=self.name,
                    status="failed",
                    message=existing_error,
                    data={"spec": spec.to_dict(), "docx_path": str(docx_path), "pdf_path": str(pdf_path)},
                    errors=[{"phase": "preflight", "error": existing_error}],
                )

            steps = self._build_steps(spec, rendered, docx_path, pdf_path)
            step_results: list[dict[str, Any]] = []
            manual_success = True
            error_message: str | None = None
            failed_step: str | None = None

            if dry_run:
                step_results = [
                    {
                        "step_name": step.name,
                        "manual": step.manual,
                        "args": step.args,
                        "success": True,
                        "status": "dry_run_skipped",
                    }
                    for step in steps
                ]
            else:
                desktop = context.desktop or DesktopTool(
                    DesktopToolConfig(
                        observe_max_depth=12,
                        observe_max_controls=2000,
                        screenshot_dir=context.screenshot_dir,
                    )
                )
                runner = ManualRunner(
                    browser=None,
                    desktop=desktop,
                    manual_manager=context.manual_manager,
                    config=ManualRunConfig(
                        screenshot_dir=context.screenshot_dir,
                        step_log_path=logs_dir / "wps_document_capability_steps.jsonl",
                        detect_human_blockers=False,
                    ),
                )
                for step in steps:
                    try:
                        result = await runner.run(step.manual, args=step.args, dry_run=False)
                        result_dict = result.to_dict()
                        ok = result.success
                        if not ok:
                            manual_success = False
                            failed_step = step.name
                            error_message = result.error_message or result.status
                        step_results.append(
                            {
                                "step_name": step.name,
                                "manual": step.manual,
                                "args": step.args,
                                **result_dict,
                            }
                        )
                    except Exception as exc:
                        manual_success = False
                        failed_step = step.name
                        error_message = f"{type(exc).__name__}: {exc}"
                        step_results.append(
                            {
                                "step_name": step.name,
                                "manual": step.manual,
                                "args": step.args,
                                "success": False,
                                "status": "failed",
                                "error_message": error_message,
                            }
                        )
                    if not manual_success:
                        break

            verification = None
            if not dry_run and manual_success:
                verification = self._verify_artifacts(spec, rendered, docx_path, pdf_path)
                if not verification.get("ok"):
                    error_message = verification.get("error_message") or "artifact verification failed"

            success = bool(manual_success and (dry_run or (verification or {}).get("ok")))
            status = "success" if success else "failed"
            if dry_run and success:
                status = "dry_run"
            payload = {
                "capability": self.name,
                "success": success,
                "status": status,
                "dry_run": dry_run,
                "task": context.task,
                "spec": spec.to_dict(),
                "rendered": {
                    "title": rendered.title,
                    "body_preview": rendered.body[:1000],
                    "paragraph_count": 1 + len(rendered.paragraph_blocks),
                    "paragraphs": [
                        {
                            "paragraph": paragraph,
                            "role": block.effective_role(),
                            "type": block.type,
                            "text": text[:120],
                            "format": {
                                "bold": block.format.bold,
                                "italic": block.format.italic,
                                "alignment": block.format.alignment,
                                "font": block.format.font,
                                "size_pt": block.format.size_pt,
                                "line_spacing": block.format.line_spacing,
                                "first_line_indent": block.format.first_line_indent,
                            },
                            "resolved_format": self._resolve_format(block, spec),
                        }
                        for paragraph, block, text in rendered.paragraph_blocks
                    ],
                },
                "docx_path": str(docx_path),
                "pdf_path": str(pdf_path),
                "docx_exists": docx_path.is_file(),
                "pdf_exists": pdf_path.is_file(),
                "manual_success": manual_success,
                "failed_step": failed_step,
                "error_message": error_message,
                "verification": verification,
                "steps": step_results,
                "elapsed_s": round(time.perf_counter() - started, 3),
            }
            result_path = logs_dir / "wps_document_capability_result.json"
            result_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            payload["result_path"] = str(result_path)
            return CapabilityResult(
                success=success,
                capability_name=self.name,
                status=status,
                message=(
                    "WPS document generated" if success and not dry_run else
                    "WPS document dry-run completed" if success else
                    (error_message or "WPS document generation failed")
                ),
                data=payload,
                errors=[] if success else [{"phase": "run", "error": error_message or "failed"}],
            )
        except Exception as exc:
            return CapabilityResult(
                success=False,
                capability_name=self.name,
                status="failed",
                message=f"{type(exc).__name__}: {exc}",
                errors=[{"phase": "capability", "error": f"{type(exc).__name__}: {exc}"}],
            )

    async def _generate_spec(self, context: CapabilityContext) -> DocumentSpec:
        prompt = self._spec_prompt(context.task)
        if not getattr(context.planner, "api_key", "") and not getattr(context.planner, "base_url", ""):
            return self._fallback_spec(context.task)
        try:
            raw = await context.planner._call_llm(
                "你是文档写作规划器。你只生成结构化 JSON，不调用任何工具。",
                prompt,
            )
            data = _parse_json_object(raw)
            return DocumentSpec.from_dict(data)
        except Exception:
            # Keep the capability usable in local smoke tests without an API key.
            return self._fallback_spec(context.task)

    def _spec_prompt(self, task: str) -> str:
        return f"""请根据用户任务生成一个通用 DocumentSpec JSON。
你负责决定：文档类型、内容结构、正文内容、每个块的语义角色(role)、以及每个块的排版格式(format)。
不要输出 WPS 手册名、UI 操作步骤或工具调用。程序只会执行你在 format 里写明的字段，不会根据文本内容猜格式。

用户任务：{task}

JSON schema（只输出 JSON 对象，不要 Markdown）：
{{
  "doc_type": "article|report|notice|summary|memo|letter|speech|generic",
  "title": "文档主标题（单独作为第1段）",
  "subtitle": null,
  "language": "zh-CN",
  "blocks": [
    {{
      "type": "paragraph",
      "role": "subtitle",
      "text": "——作者 或 副标题/来源行",
      "format": {{"alignment": "right", "bold": false, "size_pt": 12}}
    }},
    {{
      "type": "heading",
      "role": "heading",
      "level": 1,
      "text": "小节标题",
      "format": {{"bold": true, "alignment": "left", "size_pt": 16}}
    }},
    {{
      "type": "paragraph",
      "role": "body",
      "text": "自然段正文",
      "format": {{"alignment": "left", "first_line_indent": true, "line_spacing": "1.5"}}
    }},
    {{"type": "numbered_list", "role": "list_item", "items": ["条目一", "条目二"], "format": {{}}}},
    {{"type": "bullet_list", "role": "list_item", "items": ["要点一", "要点二"], "format": {{}}}},
    {{
      "type": "paragraph",
      "role": "signature",
      "text": "落款单位",
      "format": {{"alignment": "right"}}
    }}
  ],
  "style": {{
    "title_font": "黑体",
    "title_size_pt": 22,
    "title_alignment": "center",
    "body_font": "宋体",
    "body_size_pt": 12,
    "body_line_spacing": "1.5",
    "body_first_line_indent": true,
    "heading_bold": true
  }},
  "output": {{"basename": "可选文件名，不含扩展名", "docx_path": null, "pdf_path": null}}
}}

role 可选值（也可自创更贴切的英文词）：
title, subtitle, byline, source, heading, body, quote, list_item, signature, date, caption, note

format 字段（均为可选；未写的字段不强制执行，正文块可继承 style 默认）：
- bold: true|false
- italic: true|false
- alignment: left|center|right|justify
- font: 字体名，如 黑体/宋体/微软雅黑
- size_pt: 字号（磅）
- line_spacing: "1.5"|"single"|"double" 等
- first_line_indent: true|false
- outline_level: 1-9

排版决策要求（由你根据文体自行判断，不要机械套规则）：
- 每个 block 都应给出 role，并尽量给出明确 format。
- 副标题、作者行、来源、日期、落款等：按你认为的常见排版自行设定 alignment（例如宣传稿副标题/破折号作者行常右对齐，通知落款常右对齐；若你认为居中更合适也可以居中）。
- 正文段落通常左对齐、首行缩进、1.5 倍行距；标题通常加粗居中；小节标题通常加粗。
- 不要把副标题只塞进顶层 subtitle 字符串而不给 format；优先写成 role=subtitle/byline 的 block，并写清 format.alignment。
- 程序不会根据“——”等字符自动右对齐，你必须在 format 里写出来。

内容要求：
- blocks 必须是块列表，不要使用 sections 字段。
- 如果用户只说“写报告/文章/通知”等但没有给细节，请自拟合理主题、结构和内容，不要向用户提问。
- 内容应适合真实办公文档，避免占位符和“待补充”。
- 默认生成 4 到 8 个正文块；长篇要求可更多。
- 如果用户明确给出保存路径或文件名，可写入 output；否则只给 basename。
"""

    def _fallback_spec(self, task: str) -> DocumentSpec:
        doc_type = "report" if "报告" in task else "article" if "文章" in task else "notice" if "通知" in task else "generic"
        title = _title_from_task(task) or {
            "report": "桌面自动化实践报告",
            "article": "智能办公自动化实践文章",
            "notice": "工作事项通知",
        }.get(doc_type, "WPS 文档")
        # Fallback is for smoke tests without API.  Format fields are explicit
        # here so the pipeline is still "spec-driven", not text-heuristic.
        blocks: list[dict[str, Any]] = [
            {
                "type": "heading",
                "role": "heading",
                "level": 1,
                "text": "背景与目标",
                "format": {"bold": True, "alignment": "left", "size_pt": 16},
            },
            {
                "type": "paragraph",
                "role": "body",
                "text": "本文档根据用户的自然语言需求自动生成，用于验证系统能够先形成结构化文档规格，再通过 WPS 手册完成写入、排版、保存与导出。",
                "format": {
                    "alignment": "left",
                    "first_line_indent": True,
                    "line_spacing": "1.5",
                },
            },
            {
                "type": "heading",
                "role": "heading",
                "level": 1,
                "text": "主要内容",
                "format": {"bold": True, "alignment": "left", "size_pt": 16},
            },
            {
                "type": "paragraph",
                "role": "body",
                "text": "系统将文档内容和桌面执行解耦：内容结构由文档规格描述，WPS 领域能力只负责把标题、正文段落和基础格式落实到实际文件中。",
                "format": {
                    "alignment": "left",
                    "first_line_indent": True,
                    "line_spacing": "1.5",
                },
            },
            {
                "type": "heading",
                "role": "heading",
                "level": 1,
                "text": "结论",
                "format": {"bold": True, "alignment": "left", "size_pt": 16},
            },
            {
                "type": "paragraph",
                "role": "body",
                "text": "该流程能够覆盖打开 WPS、新建文字文档、写入内容、设置基础格式、保存 DOCX 并导出 PDF 的最小闭环。",
                "format": {
                    "alignment": "left",
                    "first_line_indent": True,
                    "line_spacing": "1.5",
                },
            },
        ]
        if doc_type == "article":
            blocks.insert(
                0,
                {
                    "type": "paragraph",
                    "role": "byline",
                    "text": "——桌面自动化实践组",
                    "format": {"alignment": "right", "size_pt": 12},
                },
            )
        if doc_type == "notice":
            blocks.append(
                {
                    "type": "paragraph",
                    "role": "signature",
                    "text": "办公室",
                    "format": {"alignment": "right"},
                }
            )
            blocks.append(
                {
                    "type": "paragraph",
                    "role": "date",
                    "text": "2026年7月16日",
                    "format": {"alignment": "right"},
                }
            )
        data = {
            "doc_type": doc_type,
            "title": title,
            "subtitle": None,
            "blocks": blocks,
            "style": {
                "title_font": "黑体",
                "title_size_pt": 22,
                "title_alignment": "center",
                "body_line_spacing": "1.5",
                "body_first_line_indent": True,
                "heading_bold": True,
            },
            "output": {"basename": _safe_stem(title)},
            "language": "zh-CN",
        }
        return DocumentSpec.from_dict(data)

    def _render_document(self, spec: DocumentSpec) -> RenderedDocument:
        body_lines: list[str] = []
        paragraph_blocks: list[tuple[int, DocumentBlock, str]] = []
        paragraph_index = 1
        # Legacy top-level subtitle (rare after from_dict lift). Keep as a block.
        if spec.subtitle:
            paragraph_index += 1
            subtitle_block = DocumentBlock(
                type="paragraph",
                text=spec.subtitle,
                role="subtitle",
                format=BlockFormat(),
            )
            body_lines.append(spec.subtitle)
            paragraph_blocks.append((paragraph_index, subtitle_block, spec.subtitle))
        for block in spec.blocks:
            for text in block.paragraph_texts():
                paragraph_index += 1
                body_lines.append(text)
                paragraph_blocks.append((paragraph_index, block, text))
        return RenderedDocument(title=spec.title, body="\n".join(body_lines), paragraph_blocks=paragraph_blocks)

    def _resolve_output_paths(self, spec: DocumentSpec, project_root: Path) -> tuple[Path, Path]:
        docx = Path(spec.output.docx_path) if spec.output.docx_path else None
        pdf = Path(spec.output.pdf_path) if spec.output.pdf_path else None
        basename = spec.output.basename or _safe_stem(spec.title) or "wps_document"
        if docx is None:
            docx = project_root / "artifacts" / "wps" / f"{basename}.docx"
        if pdf is None:
            pdf = docx.with_suffix(".pdf") if spec.output.docx_path else project_root / "artifacts" / "wps" / f"{basename}.pdf"
        if not docx.is_absolute():
            docx = (project_root / docx).resolve()
        if not pdf.is_absolute():
            pdf = (project_root / pdf).resolve()
        docx.parent.mkdir(parents=True, exist_ok=True)
        pdf.parent.mkdir(parents=True, exist_ok=True)
        return docx, pdf

    def _existing_output_error(self, docx_path: Path, pdf_path: Path, *, dry_run: bool) -> str | None:
        if dry_run:
            return None
        existing = [str(path) for path in (docx_path, pdf_path) if path.exists()]
        if existing:
            return "target file already exists; choose a different output path or remove it first: " + ", ".join(existing)
        return None

    def _build_steps(
        self,
        spec: DocumentSpec,
        rendered: RenderedDocument,
        docx_path: Path,
        pdf_path: Path,
    ) -> list[ManualStep]:
        steps = [
            # Do not attach to an existing WPS document: document generation must
            # not mutate whatever file the user happened to leave open.  Opening
            # through the blank seed creates/focuses a clean Writer document path.
            ManualStep("open_writer", "wps/open_writer", {"attach_existing": False}),
            ManualStep("new_document", "wps/new_document", {}),
            ManualStep("write_document", "wps/write_document_content", {"title": rendered.title, "body": rendered.body}),
        ]
        # Title is paragraph 1.  Apply document-wide style defaults as the title's format.
        title_block = DocumentBlock(
            type="paragraph",
            role="title",
            text=rendered.title,
            format=BlockFormat(
                bold=True,
                alignment=spec.style.title_alignment,
                font=spec.style.title_font,
                size_pt=spec.style.title_size_pt,
            ),
        )
        steps.extend(self._format_steps_for_paragraph(1, title_block, spec, prefix="title"))

        for paragraph, block, _text in rendered.paragraph_blocks:
            steps.extend(self._format_steps_for_paragraph(paragraph, block, spec, prefix=f"p{paragraph}"))

        steps.extend(
            [
                ManualStep("save_docx", "wps/save_document", {"save_path": str(docx_path), "file_type": "docx"}),
                ManualStep("export_pdf", "wps/export_pdf", {"pdf_path": str(pdf_path), "file_type": "pdf"}),
            ]
        )
        return steps

    def _resolve_format(
        self,
        block: DocumentBlock,
        spec: DocumentSpec,
    ) -> dict[str, Any]:
        """Resolve the format fields that should actually be applied.

        Authority order:
        1. Explicit block.format fields win.
        2. Document-wide style defaults fill only when the block role is body/heading
           and the block did not set the field.
        3. No text-content heuristics (no "——" → right-align).
        """
        fmt = block.format
        role = block.effective_role()
        is_body = role in {"body", "paragraph"} or (
            block.type in {"paragraph", "quote"} and role not in {
                "subtitle", "byline", "source", "signature", "date", "caption", "note", "title"
            }
        )
        is_heading = role == "heading" or block.type == "heading"

        bold = fmt.bold
        if bold is None and is_heading and spec.style.heading_bold:
            bold = True

        alignment = fmt.alignment
        font = fmt.font
        size_pt = fmt.size_pt
        line_spacing = fmt.line_spacing
        first_line_indent = fmt.first_line_indent
        italic = fmt.italic

        if is_body:
            if line_spacing is None and spec.style.body_line_spacing:
                line_spacing = spec.style.body_line_spacing
            if first_line_indent is None:
                first_line_indent = spec.style.body_first_line_indent
            if font is None and spec.style.body_font:
                font = spec.style.body_font
            if size_pt is None and spec.style.body_size_pt:
                size_pt = spec.style.body_size_pt

        return {
            "bold": bold,
            "italic": italic,
            "alignment": alignment,
            "font": font,
            "size_pt": size_pt,
            "line_spacing": line_spacing,
            "first_line_indent": first_line_indent,
            "role": role,
        }

    def _format_steps_for_paragraph(
        self,
        paragraph: int,
        block: DocumentBlock,
        spec: DocumentSpec,
        *,
        prefix: str,
    ) -> list[ManualStep]:
        """Emit manuals only for fields that are explicitly resolved (not None)."""
        resolved = self._resolve_format(block, spec)
        steps: list[ManualStep] = []
        select = {"paragraph": paragraph, "select": "paragraph"}

        if resolved["bold"] is True:
            steps.append(
                ManualStep(
                    f"{prefix}_bold",
                    "wps/apply_bold",
                    {"paragraph": paragraph, "select": "paragraph"},
                )
            )
        if resolved["italic"] is True:
            steps.append(
                ManualStep(
                    f"{prefix}_italic",
                    "wps/apply_italic",
                    {"paragraph": paragraph},
                )
            )
        if resolved["alignment"]:
            steps.append(
                ManualStep(
                    f"{prefix}_align",
                    "wps/set_alignment",
                    {"alignment": resolved["alignment"], "paragraph": paragraph},
                )
            )
        if resolved["size_pt"] is not None:
            steps.append(
                ManualStep(
                    f"{prefix}_size",
                    "wps/set_font_size",
                    {"size": str(resolved["size_pt"]), **select},
                )
            )
        if resolved["font"]:
            steps.append(
                ManualStep(
                    f"{prefix}_font",
                    "wps/set_font_name",
                    {"font": resolved["font"], **select},
                )
            )
        if resolved["line_spacing"]:
            steps.append(
                ManualStep(
                    f"{prefix}_line_spacing",
                    "wps/set_line_spacing",
                    {"line_spacing": resolved["line_spacing"], **select},
                )
            )
        if resolved["first_line_indent"] is True:
            steps.append(
                ManualStep(
                    f"{prefix}_first_indent",
                    "wps/set_first_line_indent",
                    select,
                )
            )
        return steps

    def _verify_artifacts(
        self,
        spec: DocumentSpec,
        rendered: RenderedDocument,
        docx_path: Path,
        pdf_path: Path,
    ) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []

        def add(name: str, ok: bool, observed: Any = None, expected: Any = None) -> None:
            checks.append({"name": name, "ok": bool(ok), "observed": observed, "expected": expected})

        add("docx_exists", docx_path.is_file(), str(docx_path), "existing DOCX")
        paragraphs: list[str] = []
        if docx_path.is_file():
            try:
                paragraphs = _docx_paragraph_texts(docx_path)
            except Exception as exc:
                add("docx_parse", False, f"{type(exc).__name__}: {exc}", "parseable OOXML")
        if paragraphs:
            add("title_text", bool(paragraphs) and spec.title in paragraphs[0], paragraphs[0], spec.title)
            expected_texts = [rendered.title, *(text for _, _, text in rendered.paragraph_blocks)]
            missing = [text for text in expected_texts if text and not any(text in p for p in paragraphs)]
            add("all_spec_text_present", not missing, missing[:5], "no missing spec text")
        pdf = _validate_pdf(pdf_path)
        add("pdf_valid", bool(pdf.get("ok")), pdf, "PDF signature, EOF, non-empty")
        ok = all(check["ok"] for check in checks)
        return {
            "ok": ok,
            "checks": checks,
            "check_count": len(checks),
            "check_ok_count": sum(1 for check in checks if check.get("ok")),
            "error_message": None if ok else "artifact checks failed: " + ", ".join(c["name"] for c in checks if not c.get("ok")),
        }


def _parse_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        raw = "\n".join(lines[1:])
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3]
    raw = re.sub(r",\s*([}\]])", r"\1", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("LLM response did not contain a JSON object")
    return json.loads(raw[start : end + 1])


def _docx_paragraph_texts(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    paragraphs: list[str] = []
    for paragraph in root.findall(".//w:body/w:p", NS):
        parts = [t.text or "" for t in paragraph.findall(".//w:t", NS)]
        paragraphs.append("".join(parts))
    return paragraphs


def _validate_pdf(path: Path, *, min_size: int = 512) -> dict[str, Any]:
    if not path.is_file():
        return {"ok": False, "exists": False, "size": 0}
    size = path.stat().st_size
    with path.open("rb") as f:
        signature = f.read(5)
        f.seek(max(size - 2048, 0))
        tail = f.read()
    return {
        "ok": signature == b"%PDF-" and size >= min_size and b"%%EOF" in tail,
        "exists": True,
        "size": size,
        "signature": signature.decode("latin1", errors="replace"),
        "has_eof": b"%%EOF" in tail,
        "min_size": min_size,
    }


def _safe_stem(value: str) -> str:
    text = re.sub(r"[<>:\"/\\|?*\s]+", "_", str(value).strip())
    text = re.sub(r"_+", "_", text).strip("._ ")
    if not text:
        return "wps_document"
    return text[:80]


def _title_from_task(task: str) -> str | None:
    quoted = re.search(r"[《“\"]([^》”\"]{2,80})[》”\"]", task)
    if quoted:
        return quoted.group(1).strip()
    match = re.search(r"(?:题为|标题为|主题为|关于)([^，。；\n]{2,60})", task)
    if match:
        return match.group(1).strip(" ：:，。；")
    return None
