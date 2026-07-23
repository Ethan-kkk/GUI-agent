# Manual-Augmented GUI Agent

操作手册增强型 GUI Agent：用「操作手册」把熟悉场景从「截图→理解→推理→执行」变成「匹配→执行」，并在未知场景下回退到 ReAct / 视觉子代理。

对应法狗狗「AI 桌面操控能力特化」课题的三级任务：

| 阶段 | 目标 | 主路径 |
|------|------|--------|
| 一阶段 | 知乎网页：登录 / 写文配图 / 发布 / 搜索 / 评论 / 点赞收藏 | Playwright + manuals |
| 二阶段 | WPS 客户端：新建文字 / 写内容 / 样式 / 保存 / 导出 PDF | Desktop UIA + WPS capability |
| 三阶段 | 微信客户端：搜索「火眼审阅」服务号 / 关注 / 发私信 | Vision CUA 子代理（UIA 树几乎不可用） |

## 核心思路

**Capability-first → Manual-first → ReAct-fallback → Vision-fallback → Auto-distill**

```text
用户自然语言
    │
    ▼
CapabilityRegistry（任务级能力）
    ├─ WPS 文档生成  → LLM 出 DocumentSpec → 确定性 manuals/wps 流水线
    ├─ Vision 子代理 → 微信等无 UIA 应用，整任务交给 VisionTool CUA 循环
    └─ 未命中
         │
         ▼
      Planner（每轮 1 次 LLM）→ 一个 action
         ├─ manual  → ManualRunner（0 Token 确定性执行）
         ├─ tool    → BrowserTool / DesktopTool 原语
         ├─ observe / done / clarify
         └─ 成功 ReAct 轨迹可沉淀为 manual candidate
```

## 快速开始

```powershell
conda env create -f environment.yml
conda activate manual-agent
pip install -e .
playwright install chromium
```

或：

```powershell
pip install -r requirements.txt
pip install -e .
playwright install chromium
```

配置环境变量（项目根目录 `.env`，已被 gitignore）：

| 变量 | 用途 |
|------|------|
| `OPENAI_API_KEY` / `MANUAL_AGENT_BASE_URL` / `MANUAL_AGENT_MODEL` | Planner / 文档 spec / 配图 API（OpenAI 兼容） |
| `ARK_API_KEY` / `ARK_BASE_URL` / `ARK_MODEL` / `ARK_TIMEOUT` | 视觉 CUA（豆包 Seed via 火山方舟） |

## CLI

入口：`python -m manual_agent.cli`

```powershell
# 默认 dry-run（不执行副作用）
python -m manual_agent.cli "在知乎搜索 AI Agent"

# 真实社交操作
python -m manual_agent.cli --no-dry-run --confirm-social "在知乎搜索 AI Agent 并收藏第一篇"

# 发文（需显式确认发布）
python -m manual_agent.cli --no-dry-run --explicit-publish "在知乎写一篇关于桌面自动化的文章并发布"

# 纯 ReAct（忽略 manuals，对照实验）
python -m manual_agent.cli --no-manual "在知乎搜索 AI Agent"

# 桌面 / WPS（启用 UIA + WPS document capability）
python -m manual_agent.cli --desktop --dry-run --non-interactive "请用 WPS 写一篇关于桌面自动化阶段成果的报告，保存为 docx 并导出 PDF"

# 微信等视觉路径：任务描述含「微信/wechat」等关键词时，由 VisionCapability 接管
python -m manual_agent.cli --no-dry-run "在微信中搜索火眼审阅服务号，关注后发送私信你好"

# 手册候选
python -m manual_agent.cli candidates list
python -m manual_agent.cli candidates apply <id前缀>
python -m manual_agent.cli candidates apply-all
python -m manual_agent.cli candidates reject <id前缀>
```

常用参数：

| 参数 | 含义 |
|------|------|
| `--dry-run` / `--no-dry-run` | 默认 dry-run；加 `--no-dry-run` 才执行副作用 |
| `--explicit-publish` | 允许真实发布 |
| `--confirm-comment` / `--confirm-social` | 允许真实评论 / 点赞收藏赞同 |
| `--desktop` | 启用 DesktopTool + WPS capability |
| `--no-manual` | 忽略 manuals（纯 ReAct / 消融） |
| `--auto-apply-manuals` | 任务成功后自动 apply 新手册候选（不覆盖已有） |
| `--non-interactive` | 无人值守（验证码/提问不阻塞 stdin） |
| `--headless` / `--keep-open` / `--max-rounds` | 浏览器与循环控制 |

## 仓库结构

```text
src/manual_agent/
  agent.py                 # 主入口：Capability → ReAct 循环
  cli.py                   # CLI
  planner.py               # ReAct Planner（1 action / round）
  executor.py              # 确定性 action 分发（browser/desktop/manual）
  browser_tool.py          # Playwright + DOM tree-walk 快照
  desktop_tool.py          # Windows UIA 通用原语
  wps_app.py / wechat_app.py
  vision_tool.py           # VisionAgent / CUA 子代理（豆包 Seed）
  image_tool.py            # 文生图（发文配图）
  manual_executor.py       # YAML manual runner
  manual_manager.py / manual_candidate.py
  document_spec.py         # 应用无关的块式文档规格
  human_checkpoint.py      # 登录/验证码等人工接管
  evaluator.py / logger.py
  capabilities/            # 任务级 Capability 协议与注册表
  domains/wps/             # WPS 文档生成 capability
  domains/wechat/          # 微信领域占位

manuals/
  zhihu/                   # 搜索、发文、评论、点赞/收藏/赞同、full_benchmark
  wps/                     # 打开/新建/写入/大量格式/保存/导出 PDF 等
  xiaohongshu/ bilibili/ github/
  wechat.yaml              # 三阶段占位（执行主路径走 Vision）

docs/
  wps_document_capability.md   # WPS Capability 设计（现行）
  wechat_stage3_research.md    # 微信预研笔记（现行）
  claude_run_experiments.md    # 本机用 Claude 跑实验脚本的注意点

reports/
  system_design.md                 # 系统设计（与代码同步维护）
  阶段性开发汇报_WPS_20260716.md  # 二阶段汇报（历史里程碑，按日期保留）

experiments/               # 探测、benchmark、视觉链路实验脚本
scripts/                   # smoke / 包装脚本
```

## Manual 与 Capability

- **Manual（YAML）**：一个用户意图对应一份手册（搜索、收藏、设字号…）。`ManualRunner` 按 `tool` 字段调度 browser/desktop 原语；支持 selector 链、状态感知 toggle、`dry_run` / 确认参数跳过。
- **Candidate**：fallback selector 命中或成功 ReAct 轨迹可生成候选补丁，人工 `apply` 后才写入正式 YAML。
- **Capability**：比 manual 更高一层的整任务编排。当前默认注册：
  - `wps_document_generation`（需 `--desktop`）：自然语言 → `DocumentSpec` → WPS manuals 流水线
  - `vision`：任务命中微信等无 UIA 应用时，整任务交给 `VisionTool.run()`

领域知识放在 `manuals/` 与 `domains/*`，**不**在通用 Planner prompt 里写死站点选择器。

## 三条控制路径

| 路径 | 技术 | 适用 |
|------|------|------|
| Browser | Playwright DOM 快照 + CSS/data-sr-id | 知乎、小红书、B 站、GitHub 等网页 |
| Desktop UIA | `uiautomation` + win32 | WPS 等标准控件较完整的客户端 |
| Vision CUA | 截图 + 豆包 Seed / UI-TARS 动作解析 | 微信等自绘 UI、UIA 几乎为空 |

## 安全与副作用

- 默认 **dry-run**：有副作用的 click/fill/press/发布等会跳过并标记 `dry_run_skipped`。
- 真实发布 / 评论 / 社交按钮需分别加 `--explicit-publish` / `--confirm-comment` / `--confirm-social`。
- 检测到登录、验证码、安全验证时返回 `needs_human` / `blocked`，暂停等人处理，**不**自动绕过。

## 日志

运行时写入 `logs/`（默认 gitignore）：

- `tool_calls.jsonl` / `agent_steps.jsonl`
- `manual_candidates.jsonl` / `manual_candidate_status.json`
- `screenshots/`、`artifacts/`
- WPS 相关：`wps_document_capability_result.json` 等

## 文档说明

| 文档 | 状态 |
|------|------|
| [reports/system_design.md](reports/system_design.md) | 系统设计，随架构更新 |
| [docs/wps_document_capability.md](docs/wps_document_capability.md) | WPS 能力层现行说明 |
| [docs/wechat_stage3_research.md](docs/wechat_stage3_research.md) | 微信 Stage-3 预研结论 |
| [reports/阶段性开发汇报_WPS_20260716.md](reports/阶段性开发汇报_WPS_20260716.md) | 2026-07-16 阶段性汇报（历史快照） |
| `项目要求.txt` / `法狗狗-2026年项目说明(1).txt` / `项目要求.pdf` | 课题方要求原文 |

历史 MCP Server 形态已移除；主入口是自包含的 `Agent` + CLI，不再通过 MCP 暴露工具面。
