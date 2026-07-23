"""Generic block-based document specification.

This module is application-neutral.  LLMs produce this structure; domain
executors (WPS, Word, browser editors, etc.) decide how to realize it.

Formatting authority:
- The LLM decides per-block role and format fields.
- Executors apply only explicit format values (plus document-wide style defaults).
- No genre rules such as "if text starts with —— then right-align".
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

DocumentType = Literal[
    "article",
    "report",
    "notice",
    "summary",
    "memo",
    "letter",
    "speech",
    "generic",
]
BlockType = Literal["heading", "paragraph", "numbered_list", "bullet_list", "quote"]
Alignment = Literal["left", "center", "right", "justify"]

# Free-form roles the LLM may assign.  Unknown roles are accepted as-is.
KNOWN_BLOCK_ROLES = frozenset(
    {
        "title",
        "subtitle",
        "byline",
        "source",
        "heading",
        "body",
        "quote",
        "list_item",
        "signature",
        "date",
        "caption",
        "note",
    }
)


@dataclass
class BlockFormat:
    """Optional presentation for one block.

    Only fields that are not None are applied by executors.  Document-wide
    ``DocumentStyle`` may supply defaults when a per-block field is None.
    """

    bold: bool | None = None
    italic: bool | None = None
    alignment: Alignment | None = None
    outline_level: int | None = None
    font: str | None = None
    size_pt: int | None = None
    line_spacing: str | None = None
    first_line_indent: bool | None = None

    @classmethod
    def from_dict(cls, data: Any) -> "BlockFormat":
        if not isinstance(data, dict):
            return cls()
        outline = data.get("outline_level")
        try:
            outline_level = int(outline) if outline is not None and str(outline).strip() else None
        except Exception:
            outline_level = None
        alignment = str(data.get("alignment") or "").strip().lower() or None
        if alignment not in {"left", "center", "right", "justify"}:
            alignment = None
        size_pt = _optional_int(data.get("size_pt"), default=None)
        first_line_indent = data.get("first_line_indent")
        return cls(
            bold=_optional_bool(data.get("bold")),
            italic=_optional_bool(data.get("italic")),
            alignment=alignment,  # type: ignore[arg-type]
            outline_level=outline_level,
            font=_none_if_blank(data.get("font")),
            size_pt=size_pt,
            line_spacing=_none_if_blank(data.get("line_spacing")),
            first_line_indent=_optional_bool(first_line_indent) if first_line_indent is not None else None,
        )


@dataclass
class DocumentBlock:
    """A logical document block.

    ``text`` is used by heading/paragraph/quote.  List blocks use ``items``.
    ``role`` is a free-form semantic label decided by the LLM (subtitle, byline, ...).
    """

    type: BlockType
    text: str = ""
    level: int = 1
    items: list[str] = field(default_factory=list)
    format: BlockFormat = field(default_factory=BlockFormat)
    role: str | None = None

    @classmethod
    def from_dict(cls, data: Any) -> "DocumentBlock":
        if not isinstance(data, dict):
            return cls(type="paragraph", text=str(data or "").strip())
        block_type = str(data.get("type") or "paragraph").strip().lower()
        if block_type not in {"heading", "paragraph", "numbered_list", "bullet_list", "quote"}:
            block_type = "paragraph"
        raw_items = data.get("items") or []
        items = [str(item).strip() for item in raw_items if str(item).strip()]
        try:
            level = int(data.get("level") or 1)
        except Exception:
            level = 1
        level = max(1, min(level, 6))
        role = _none_if_blank(data.get("role"))
        if role:
            role = role.strip().lower()
        return cls(
            type=block_type,  # type: ignore[arg-type]
            text=str(data.get("text") or "").strip(),
            level=level,
            items=items,
            format=BlockFormat.from_dict(data.get("format") or {}),
            role=role,
        )

    def paragraph_texts(self) -> list[str]:
        if self.type == "numbered_list":
            return [f"{index}. {item}" for index, item in enumerate(self.items, 1)]
        if self.type == "bullet_list":
            return [f"• {item}" for item in self.items]
        text = self.text.strip()
        return [text] if text else []

    def effective_role(self) -> str:
        if self.role:
            return self.role
        if self.type == "heading":
            return "heading"
        if self.type == "quote":
            return "quote"
        if self.type in {"numbered_list", "bullet_list"}:
            return "list_item"
        return "body"


@dataclass
class DocumentStyle:
    """Document-wide formatting defaults, still independent of any app.

    These are AI-decided defaults.  Per-block ``BlockFormat`` overrides them.
    """

    title_font: str = "黑体"
    title_size_pt: int = 22
    body_font: str | None = None
    body_size_pt: int | None = None
    body_line_spacing: str = "1.5"
    body_first_line_indent: bool = True
    title_alignment: Alignment = "center"
    heading_bold: bool = True

    @classmethod
    def from_dict(cls, data: Any) -> "DocumentStyle":
        if not isinstance(data, dict):
            return cls()
        title_size = _optional_int(data.get("title_size_pt"), default=22)
        body_size = _optional_int(data.get("body_size_pt"), default=None)
        title_alignment = str(data.get("title_alignment") or "center").strip().lower()
        if title_alignment not in {"left", "center", "right", "justify"}:
            title_alignment = "center"
        return cls(
            title_font=str(data.get("title_font") or "黑体").strip() or "黑体",
            title_size_pt=title_size or 22,
            body_font=(str(data.get("body_font") or "").strip() or None),
            body_size_pt=body_size,
            body_line_spacing=str(data.get("body_line_spacing") or "1.5").strip() or "1.5",
            body_first_line_indent=_bool_value(data.get("body_first_line_indent"), True),
            title_alignment=title_alignment,  # type: ignore[arg-type]
            heading_bold=_bool_value(data.get("heading_bold"), True),
        )


@dataclass
class DocumentOutput:
    """Preferred output artifact paths."""

    docx_path: str | None = None
    pdf_path: str | None = None
    basename: str | None = None

    @classmethod
    def from_dict(cls, data: Any) -> "DocumentOutput":
        if not isinstance(data, dict):
            return cls()
        return cls(
            docx_path=_none_if_blank(data.get("docx_path")),
            pdf_path=_none_if_blank(data.get("pdf_path")),
            basename=_none_if_blank(data.get("basename")),
        )


@dataclass
class DocumentSpec:
    """A generic document generation plan."""

    doc_type: DocumentType = "generic"
    title: str = "未命名文档"
    subtitle: str | None = None
    blocks: list[DocumentBlock] = field(default_factory=list)
    style: DocumentStyle = field(default_factory=DocumentStyle)
    output: DocumentOutput = field(default_factory=DocumentOutput)
    language: str = "zh-CN"

    @classmethod
    def from_dict(cls, data: Any) -> "DocumentSpec":
        if not isinstance(data, dict):
            raise ValueError("DocumentSpec must be a JSON object")
        doc_type = str(data.get("doc_type") or "generic").strip().lower()
        if doc_type not in {
            "article",
            "report",
            "notice",
            "summary",
            "memo",
            "letter",
            "speech",
            "generic",
        }:
            doc_type = "generic"
        blocks = [DocumentBlock.from_dict(item) for item in (data.get("blocks") or [])]
        blocks = [block for block in blocks if block.paragraph_texts()]
        title = str(data.get("title") or "未命名文档").strip() or "未命名文档"
        subtitle = _none_if_blank(data.get("subtitle"))

        # Prefer expressing subtitle as a normal block with role/format.
        # If the LLM still used the top-level subtitle string and did not
        # already emit a subtitle/byline block, lift it into a block so the
        # executor can apply format fields the same way as any other block.
        has_subtitle_block = any(
            (block.role or "") in {"subtitle", "byline", "source"} for block in blocks
        )
        if subtitle and not has_subtitle_block:
            # Format is intentionally empty: only AI-provided format is applied.
            # Callers that want right-align must put format on a role block.
            blocks.insert(
                0,
                DocumentBlock(type="paragraph", text=subtitle, role="subtitle", format=BlockFormat()),
            )
            subtitle = None

        if not blocks:
            blocks = [DocumentBlock(type="paragraph", text="（正文待补充）", role="body")]
        return cls(
            doc_type=doc_type,  # type: ignore[arg-type]
            title=title,
            subtitle=subtitle,
            blocks=blocks,
            style=DocumentStyle.from_dict(data.get("style") or {}),
            output=DocumentOutput.from_dict(data.get("output") or {}),
            language=str(data.get("language") or "zh-CN").strip() or "zh-CN",
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def body_paragraphs(self) -> list[tuple[DocumentBlock, str]]:
        paragraphs: list[tuple[DocumentBlock, str]] = []
        for block in self.blocks:
            for paragraph in block.paragraph_texts():
                paragraphs.append((block, paragraph))
        return paragraphs

    def render_body_text(self) -> str:
        return "\n".join(text for _, text in self.body_paragraphs())

    def estimated_paragraph_count(self) -> int:
        count = 1  # title
        if self.subtitle:
            count += 1
        count += len(self.body_paragraphs())
        return count


def _optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    return _bool_value(value, False)


def _bool_value(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"", "none", "null"}:
        return default
    if text in {"1", "true", "yes", "on", "y", "是"}:
        return True
    if text in {"0", "false", "no", "off", "n", "否"}:
        return False
    return default


def _optional_int(value: Any, *, default: int | None) -> int | None:
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(float(str(value)))
    except Exception:
        return default


def _none_if_blank(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
