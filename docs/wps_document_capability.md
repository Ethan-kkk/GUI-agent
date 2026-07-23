# WPS 文档生成 Capability 设计

## 目标

让自然语言任务进入 WPS 文档生成时，不再让 ReAct Planner 一步步猜手册参数，也不再把“桌面实践报告”写死成唯一模板。

新的分层是：

1. 用户自然语言任务。
2. Capability registry 判断是否属于 WPS 文档生成任务。
3. LLM 生成通用 `DocumentSpec` JSON：文档类型、标题、块结构、**每个块的 role 与 format**、输出路径。
4. WPS capability 把 `DocumentSpec` 渲染成段落文本和 deterministic manual pipeline。
5. `manuals/wps/*.yaml` 与 `wps_app.py` 负责实际 WPS 操作。

## 格式决策权

- **LLM 决定**：每个 block 的 `role`（subtitle/byline/body/signature…）和 `format`（alignment/bold/font/size/line_spacing/first_line_indent…）。
- **程序只执行**：规格里写明的字段 + 文档级 `style` 对 body/heading 的默认值。
- **不做硬编码文体规则**：例如不会因为文本以“——”开头就强制右对齐。若要对齐，必须由 AI 在 `format.alignment` 中写出。

副标题推荐写法：

```json
{
  "type": "paragraph",
  "role": "byline",
  "text": "——作者名",
  "format": {"alignment": "right", "size_pt": 12}
}
```

结果 JSON（`logs/wps_document_capability_result.json`）中的 `spec` 与 `rendered.paragraphs[].resolved_format` 可用来核对 AI 是否给出了右对齐等决策。

## 分层边界

- `src/manual_agent/document_spec.py`
  - 应用无关的块式文档规格。
  - 支持 `article/report/notice/summary/memo/letter/speech/generic`。
  - 使用 `blocks` + `role` + `format`，不使用固定 section 模型。

- `src/manual_agent/capabilities/`
  - 通用 capability 协议和 registry。
  - 不包含 WPS 字段名、对话框、段落号等领域知识。

- `src/manual_agent/domains/wps/document_capability.py`
  - WPS 领域编排。
  - 调用 LLM 生成 `DocumentSpec`，再调用 `wps/open_writer`、`wps/new_document`、`wps/write_document_content`、格式手册、保存/导出手册。
  - `_format_steps_for_paragraph` 仅对 resolved 后非空字段发出手册步骤。

- `manuals/wps/write_document_content.yaml`
  - 通用写入手册：清空当前文档，写入标题和换行分段的正文。
  - 内容结构来自上层 `DocumentSpec`，手册本身不写死报告模板。

## 当前能力

- 自然语言包含 WPS/docx/pdf/报告/文章/通知等文档生成意图时，CLI `--desktop` 会先尝试 capability。
- 有 LLM 配置时：LLM 生成 `DocumentSpec`（含 per-block format）。
- 无 LLM/API 不可用时：用 fallback spec 保证 smoke test 可跑通（fallback 也使用显式 format，不用文本启发式）。
- dry-run 模式不会启动 WPS，只输出将执行的 deterministic manual pipeline。
- 非 dry-run 模式会执行 WPS 手册并验证 DOCX/PDF 基础产物。
- `wps/export_pdf` 在导出成功后会主动关闭“输出 PDF 文件”完成弹窗，避免残留弹窗拦截后续字体/段落对话框操作。

## 验证

轻量验证：

```bash
PYTHONIOENCODING=utf-8 python scripts/wps_document_capability_smoke.py
```

CLI dry-run：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python -m manual_agent.cli --desktop --dry-run --non-interactive "请用 WPS 写一篇关于桌面自动化阶段成果的报告，保存为 docx 并导出 PDF"
```

宣传稿（检查副标题/破折号行是否在 spec 中带 `alignment: right`）：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python -m manual_agent.cli --desktop --dry-run --non-interactive "请用 WPS 写一篇2026世界杯宣传文章，标题下方加作者行，保存为 docx 并导出 PDF"
```

真实 WPS E2E 仍使用项目验证 skill 中的 benchmark 命令，避免在用户未确认时关闭 WPS 或覆盖文件。
