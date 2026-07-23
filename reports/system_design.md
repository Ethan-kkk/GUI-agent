# 操作手册增强型 GUI Agent —— 系统设计文档

> 项目：AI 桌面操控能力特化（南科大 × 法狗狗暑期实习）  
> 更新日期：2026-07-24  
> 对应代码：`src/manual_agent/`，分支能力以仓库现状为准

---

## 1. 项目概述

### 1.1 要解决的问题

| 痛点 | 表现 | 本系统的解法 |
|------|------|-------------|
| **太慢** | 人 30 秒的操作，AI 要 3–5 分钟 | 手册确定性执行（0 LLM）；Capability 把整任务编排成固定流水线 |
| **容易错** | 相似按钮点错，弹窗不知该关还是该填 | selector 链 + 状态感知 toggle + 弹窗/人工接管 |
| **太贵** | 每次操作大量 Token | 有手册场景近 0 Token；ReAct 1 次 LLM/轮；视觉只用于无结构界面 |
| **不会进步** | 昨天做过的事今天不会更快 | 成功轨迹沉淀 manual candidate，审核后复用 |

### 1.2 核心思路

**Capability-first, Manual-first, ReAct-fallback, Vision-fallback, Auto-distill.**

```text
用户自然语言
      │
      ▼
 CapabilityRegistry.match(task)
      ├─ 命中 WPS 文档生成 ──► DocumentSpec → manuals/wps 确定性流水线
      ├─ 命中 Vision（微信等）► VisionTool CUA 子循环（截图→模型→键鼠）
      └─ 未命中
            │
            ▼
       Planner（1 LLM / 轮）→ 一个 Action
            ├─ manual  → ManualRunner
            ├─ tool    → BrowserTool / DesktopTool
            ├─ observe / done / clarify
            └─ 成功 tool 轨迹 → candidate → 人工 apply → 正式手册
```

### 1.3 课题三级任务与主路径

| 阶段 | 任务 | 主路径 | 状态（相对代码） |
|------|------|--------|------------------|
| 一阶段 | 知乎：登录→写文配图→发布→搜索→评论→点赞/收藏/喜欢 | Browser + manuals/zhihu | 已有完整 manuals 与 ReAct 闭环 |
| 二阶段 | WPS：打开→新建→写作→样式→保存→导出 PDF | Desktop UIA + WPS Capability | 已产品化 DocumentSpec 流水线与大量格式 manuals |
| 三阶段 | 微信：搜索「火眼审阅」服务号→关注→私信 | Vision CUA（UIA 几乎为空） | 预研完成 + Vision 子代理接入；正式 manuals 仍为占位 |

评价维度：速度、Token/API 调用、稳定性（N 次成功率）、扩展性（新任务是否快速支持）。

---

## 2. 系统架构

### 2.1 整体架构

```text
                         ┌──────────────────────────────────────┐
                         │            Agent (agent.py)          │
                         │  1) CapabilityRegistry 优先          │
                         │  2) 否则 ReAct：plan→execute→反馈    │
                         └───────────┬───────────────┬──────────┘
                                     │               │
                    ┌────────────────▼──┐   ┌────────▼────────────┐
                    │ Capability 层      │   │ Planner + Executor  │
                    │ capabilities/      │   │ planner.py          │
                    │ domains/wps|wechat │   │ executor.py         │
                    └────────┬───────────┘   └────────┬───────────┘
                             │                        │
          ┌──────────────────┼────────────┬───────────┼──────────────┐
          ▼                  ▼            ▼           ▼              ▼
   DocumentSpec      ManualRunner   BrowserTool  DesktopTool   VisionTool
   document_spec.py  manual_*.py    Playwright   UIA 原语      豆包 Seed CUA
          │                  │            │           │              │
          └──────── wps_app / wechat_app 领域知识 ────┘              │
          manuals/**/*.yaml                                          │
                                                                     │
                                                         键鼠 / 截图 / 窗口附着
```

### 2.2 运行时决策时序

**任务开始**

```text
Agent.run(task)
  │
  ├─ build CapabilityContext
  ├─ registry.select(task)  score≥0.6 取最高
  │     ├─ WPSDocumentGenerationCapability → run() 后直接返回 AgentResult
  │     ├─ VisionCapability → VisionTool.run() 后返回
  │     └─ None → 进入 ReAct 主循环
  │
  └─ ReAct 主循环（max_rounds）
        page_state ← last snapshot
        manual_catalog ← 扫描 manuals/（--no-manual 时为空）
        action ← Planner.plan(...)          # 1 次 LLM
        result ← Executor.execute_action()  # 无 LLM
        trace.append({action, result})
        blocked → Interaction.pause
        needs_input → Interaction.ask
        done → 退出；可触发 auto-distill candidate
```

**手册匹配由 Planner（LLM）决定**，代码只提供 catalog，不做站点 if/else。  
**Capability 匹配由代码关键词/置信度决定**，避免把「生成一整份 WPS 报告」拆成几十步低层 ReAct。

### 2.3 单轮 ReAct 数据流

```text
1. page_state ← 最近 observe（URL/标题/正文摘要/可交互元素/弹窗）
2. manual_catalog ← YAML 列表
3. action ← Planner（observe|tool|manual|done|clarify）
4. Executor 执行；副作用 action 后 auto-observe
5. trace 回流 → 下一轮
```

---

## 3. 核心组件

### 3.1 Agent (`agent.py`)

- 持有 Browser、可选 Desktop、ManualManager、Candidate、Planner、Executor、CapabilityRegistry。
- **先 Capability，后 ReAct**。
- Interaction 协议：`CliInteraction` / `CallbackInteraction`（嵌入、无人值守）。
- stuck 检测：连续失败时注入 system hint，换策略而不是立刻死掉。
- 成功后可选 auto-distill + `--auto-apply-manuals`。

### 3.2 Planner (`planner.py`)

- 每轮输出 **一个** JSON Action。
- LLM：OpenAI 兼容 API（`MANUAL_AGENT_MODEL` / `MANUAL_AGENT_BASE_URL` / `OPENAI_API_KEY`）。
- 原则：**零网站特化**；领域知识只来自 manual_catalog 与 observe 快照。
- `--desktop` 时注入桌面工具说明段（`DESKTOP_TOOLS_SECTION`）。
- 工具面还包括 `generate_image`（发文配图）。

| action_type | 含义 |
|-------------|------|
| `observe` | 观察当前页面/状态 |
| `tool` | 调用 browser/desktop/image 原语 |
| `manual` | 执行 YAML 手册 |
| `done` | 任务完成 |
| `clarify` | 向用户提问 |

### 3.3 Executor (`executor.py`)

确定性分发，不调 LLM：

- `manual` → `ManualRunner`
- `tool` → BrowserTool / DesktopTool / ImageTool 等
- `dry_run`：副作用工具返回 `dry_run_skipped`
- 副作用后 auto-observe（含短延迟，等动画/面板）
- 新标签页自动切换（通用 web 行为）
- 失败截图 → `logs/screenshots/`

### 3.4 BrowserTool (`browser_tool.py`)

- Playwright 异步封装。
- **DOM tree-walk 快照**（非单纯 `querySelectorAll`）：`data-sr-id`、class_hint、可见性、SPA 链接等。
- 点击优先 CDP 坐标 / text_ref / intent（like|favorite），降低浮层误点。
- `human_checkpoint`：登录/验证码/访问异常检测。

### 3.5 DesktopTool (`desktop_tool.py`) + 领域 App

- 通用 UIA：open/attach/observe/click/type/press/save_as/format 等。
- **不写** WPS/微信特有选择器；应用知识在：
  - `wps_app.py`：安装发现、Writer 窗口、字体/段落对话框、另存为 profile
  - `wechat_app.py`：exe 发现、主窗打分、禁止误附着登录壳

### 3.6 VisionTool / VisionAgent (`vision_tool.py`)

- 自包含 CUA 循环：截图 → 豆包 Seed（Ark）→ 解析动作 → 键鼠执行。
- 协议对齐 seed_cua xml65 + ui-tars action parser。
- 由 `VisionCapability` 整任务委托，而不是 Planner 逐步发 `vision_*` 原语。
- 配置：`ARK_API_KEY`、`ARK_BASE_URL`、`ARK_MODEL`、`ARK_TIMEOUT`。

### 3.7 Manual 系统

| 模块 | 职责 |
|------|------|
| `manual_manager.py` | 读写、列举 YAML |
| `manual_executor.py` | 按 step.tool 调度；selector 链；状态感知；desktop 工具集 |
| `manual_candidate.py` | 候选创建 / apply / reject |

手册颗粒度：**一个用户意图一份**（搜索、收藏、设字号…），复合任务由 Planner 或 Capability 拆解。

状态感知示例（toggle）：

```yaml
states:
  favorite_inactive:
    selector_key: favorite_button
    any:
      - attribute_equals: {name: aria-pressed, value: "false"}
      - text_not_contains: 已收藏
steps:
  - name: ensure_unfavorite
    tool: browser_ensure_element_state
    selector_key: favorite_button
    desired_state: favorite_inactive
```

### 3.8 Capability 层

| 类型 | 作用 |
|------|------|
| `capabilities/base.py` | `Capability` 协议、`CapabilityMatch/Context/Result` |
| `capabilities/registry.py` | 按 score 选择；`build_default_registry` |
| `domains/wps/document_capability.py` | NL → DocumentSpec → WPS manuals |
| `capabilities/vision_capability.py` | 微信等关键词 → VisionTool |

**WPS 格式决策权**：LLM 在 `DocumentSpec` 的 per-block `role`/`format` 中决策；程序只执行显式字段 + 文档级默认，不做「看到 —— 就右对齐」类硬编码。

### 3.9 ImageTool (`image_tool.py`)

OpenAI Images 兼容 API，供知乎发文 `generate_image` / `image_prompt` 使用。

### 3.10 评测与日志 (`evaluator.py`)

JSONL：tool call、step、耗时、成功、截图路径、token_usage 等。实验脚本在 `experiments/`。

---

## 4. 三条控制路径对照

| 维度 | 浏览器 | WPS 客户端 | 微信客户端 |
|------|--------|------------|------------|
| 接口 | Playwright DOM | Windows UIA | 截图 + VLM |
| 定位 | CSS / data-sr-id / text_ref | Name/ControlType/对话框 | 坐标点击 |
| 快照 | DOM tree-walk | UIA 控件树 | 位图 |
| 领域编排 | manuals/zhihu 等 | WPS Capability + manuals/wps | Vision 子代理；manuals/wechat 占位 |
| 人工点 | 登录/验证码 | 偶发弹窗 | 登录态、搜索面板确认 |

微信预研结论（详见 `docs/wechat_stage3_research.md`）：

1. 新版 Weixin（Qt）主聊天区 UIA 业务树近乎为空。  
2. 已登录时禁止二次 launch（会弹出 `mmui::LoginWindow` 假路径）。  
3. 主路径：附着主窗 → 搜索锚点 → 粘贴 → VLM/OCR 点选 → 会话操作。

---

## 5. 安全机制

| 机制 | 说明 |
|------|------|
| 默认 dry-run | CLI 默认只读；`--no-dry-run` 才执行副作用 |
| 分级确认 | publish / comment / social 分别开关 |
| needs_human / blocked | 登录验证等人处理，不自动过验证码 |
| candidate 人工 apply | 默认不自动改正式 manuals |
| 不落盘敏感信息 | 手册不写账号密码 cookie |

---

## 6. 手册与仓库布局

```text
manuals/
  zhihu/          # search, publish_article, comment, like, favorite, upvote, full_benchmark, ...
  wps/            # open/new/write/format/save/export_pdf + 细粒度格式手册
  xiaohongshu/ bilibili/ github/
  wechat.yaml     # Stage-3 占位

src/manual_agent/
  agent.py planner.py executor.py cli.py
  browser_tool.py desktop_tool.py vision_tool.py image_tool.py
  wps_app.py wechat_app.py document_spec.py
  manual_*.py human_checkpoint.py evaluator.py logger.py
  capabilities/ domains/wps/ domains/wechat/

docs/             # 现行专题设计与预研
reports/          # 系统设计 + 阶段性汇报（按日期保留）
experiments/      # 探测与 benchmark（多数本地脚本，部分 gitignore）
scripts/          # smoke / 包装脚本
```

---

## 7. 技术栈

| 组件 | 技术 |
|------|------|
| 语言 | Python ≥ 3.11 |
| 浏览器 | Playwright |
| 桌面 UIA | uiautomation + pywin32 |
| Planner / Spec / 配图 | OpenAI 兼容 HTTP API |
| 视觉 CUA | 豆包 Seed（火山方舟 Ark） |
| 手册 | YAML |
| 日志 | JSONL |

依赖见 `requirements.txt` / `environment.yml`。早期 MCP Server 依赖与入口已移除；`pyproject.toml` 不再声明 `mcp`。

---

## 8. 开发路线（对照课题四周）

| 阶段 | 时间（约） | 课题产出 | 代码侧重点 |
|------|------------|----------|------------|
| 第 1 周 | 6.29–7.5 | 系统设计 + 环境 | ReAct Agent、知乎 manuals、observe 通用化 |
| 第 2 周 | 7.6–7.12 | 阶段性汇报 | DesktopTool、WPS 格式产品化、探测矩阵 |
| 第 3 周 | 7.13–7.19 | 阶段性汇报 | WPS Document Capability、微信 UIA 预研 |
| 第 4 周 | 7.20–7.26 | 总结 + 可运行代码 + 答辩 PPT | Vision CUA 子代理、Capability 委托、文档与现状对齐 |

历史里程碑文档：`reports/阶段性开发汇报_WPS_20260716.md`（按日期保留，不随每次重构改写）。

---

## 9. CLI 速查

```bash
conda activate manual-agent

# 浏览器（默认 dry-run）
python -m manual_agent.cli "在知乎搜索 AI Agent"
python -m manual_agent.cli --no-dry-run --confirm-social "搜索xxx并收藏第一篇"
python -m manual_agent.cli --no-dry-run --explicit-publish "在知乎写文章并发布"
python -m manual_agent.cli --no-manual --no-dry-run --confirm-social "..."  # 消融

# 桌面 WPS
python -m manual_agent.cli --desktop --dry-run --non-interactive \
  "请用 WPS 写一篇关于桌面自动化阶段成果的报告，保存为 docx 并导出 PDF"

# 微信 / 视觉（任务含微信关键词 → VisionCapability）
python -m manual_agent.cli --no-dry-run "在微信中搜索火眼审阅服务号并关注后发私信"

# 手册候选
python -m manual_agent.cli candidates list
python -m manual_agent.cli candidates apply <id前缀>
```

更多 WPS 细节见 `docs/wps_document_capability.md`；微信预研见 `docs/wechat_stage3_research.md`。

---

## 附录：关键设计决策

| 决策 | 原因 |
|------|------|
| Capability 优先于 ReAct | 文档生成等任务需要「先规划结构再执行」，不适合逐步猜手册参数 |
| 1 action / round | 页面/窗口状态易变，多步计划第一步后就失效 |
| 手册匹配交给 LLM catalog | 避免框架硬编码站点；扩展新站只加 YAML |
| WPS 领域只进 `wps_app` / `domains/wps` | DesktopTool 保持与 BrowserTool 同级的通用原语层 |
| 微信走 Vision 整任务委托 | 主窗 UIA 不可用；逐步 vision tool 会把错误放大且更贵 |
| DocumentSpec 与 WPS 解耦 | 同一规格将来可落到 Word/网页编辑器 |
| 格式由 LLM 写进 spec | 避免硬编码文体规则 |
| dry_run 覆盖 tool 与 manual | 「默认只读」必须一致 |
| candidate 默认人工审核 | 防止不稳定 selector 污染手册库 |
| 移除 MCP 主路径 | 外部 Agent 易绕过 `manual_run`，手册价值无法体现；改为自包含 Agent |
