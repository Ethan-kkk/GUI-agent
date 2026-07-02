# 操作手册增强型 GUI Agent —— 系统设计文档

> 项目：AI 桌面操控能力特化（南科大 x 法狗狗暑期实习）
> 阶段：第一阶段 —— 知乎网页端全流程
> 更新日期：2026-07-03

---

## 1. 项目概述

### 1.1 要解决的问题

当前 AI Agent 操控电脑桌面面临四个核心痛点：

| 痛点 | 表现 | 本系统的解法 |
|------|------|-------------|
| **太慢** | 人 30 秒的操作，AI 要 3-5 分钟 | 操作手册确定性执行，0 LLM 调用，秒级完成 |
| **容易错** | 相似按钮点错，弹窗不知道该关还是该填 | selector 链（primary + fallback）+ 状态感知 + 弹窗知识库 |
| **太贵** | 每次操作消耗大量 Token | 有手册的场景 0 Token；无手册时 ReAct 也只做 1 次 LLM 调用/轮 |
| **不会进步** | 昨天做过的事，今天不会更快 | 成功的 ReAct 运行自动沉淀为新手册，下次走确定性路径 |

### 1.2 核心思路

**Manual-first, ReAct-fallback, Auto-distill.**

```
用户自然语言任务
      │
      ▼
 ┌──────────────┐    匹配到手册    ┌──────────────────┐
 │   Planner    │ ───────────────→ │  Manual Runner   │ → 确定性执行（0 Token）
 │  （1次LLM）   │                 └──────────────────┘
 └──────┬───────┘
        │ 无匹配手册
        ▼
 ┌──────────────────┐
 │  ReAct 工具调用   │ → LLM 选择浏览器原语逐步执行
 └──────┬───────────┘
        │ 执行成功
        ▼
 ┌──────────────────┐
 │  Auto-Distill    │ → 从成功的工具序列中提取可复用手册
 └──────────────────┘
```

- **已知任务**走手册：YAML 定义好的 selector + 步骤 + 成功条件，确定性执行，0 Token
- **未知任务**走 ReAct：LLM 观察页面 → 思考 → 选择工具 → 执行 → 循环直到完成
- **成功经验**自动沉淀：ReAct 首次成功的工具序列经 LLM 提炼后，生成手册候选（candidate），人工审核后 apply 为正式手册

### 1.3 核心决策流程

系统中存在两类决策者：**Planner（LLM）**做推理决策，**代码**做规则决策。以下是完整的决策时序。

**运行时：每一轮的决策（谁在做什么决定）**

```
Agent 主循环（每轮执行 1 个 action）
  │
  ├─ Agent 代码：扫描 manuals/ 目录，构建 manual_catalog 列表
  │
  ├─ Planner LLM：拿到 {task, manual_catalog, 页面状态, 历史trace}
  │   │
  │   ├─ 判断：有没有手册能匹配当前子任务？
  │   │   ├─ 有 → 输出 action_type="manual"
  │   │   └─ 没有 → 输出 action_type="tool"（用通用浏览器工具）
  │   │
  │   └─ 判断：任务完成了吗？
  │       └─ 完成了 → 输出 action_type="done"
  │
  ├─ Executor 代码（纯规则，不调 LLM）
  │   ├─ action_type="manual" → ManualRunner 执行手册步骤
  │   │   └─ selector primary 失败 → 代码自动试 fallback → 成功则生成候选（confidence 0.72）
  │   ├─ action_type="tool" → BrowserTool 执行
  │   │   └─ dry_run=True 且有副作用 → 代码直接跳过，返回 dry_run_skipped
  │   └─ 执行后代码自动 observe → 更新页面快照
  │
  └─ 把执行结果回流给 Planner → 下一轮
```

**关键点：手册匹配是 Planner（LLM）决定的，不是代码 if/else。** Planner 拿到 manual_catalog 后自己判断哪个手册跟当前子任务匹配。

**完成后的决策（手册沉淀）**

```
任务成功完成
  │
  └─ Agent 代码：trace 里有没有用 tool（非 manual）且成功的步骤？
      ├─ 全是 manual → 不沉淀（已有手册，无需重复）
      └─ 有 tool → 调 LLM 分析：这些工具操作里有没有可复用的单元？
          ├─ 有 → 创建 candidate（confidence 0.5）→ 等人工审核
          └─ 没有 → 不创建
```

**完整生命周期示例**

```
第 1 次："收藏这篇文章"
  Round 1: Planner → observe（看看页面）
  Round 2: Planner → tool(browser_click_selector)（没有收藏手册，自己找按钮）
  Round 3: Planner → done（看到"已收藏"）
  ── 任务成功 ──
  代码检测：trace 里有 tool 步骤 → 调 LLM 沉淀 → 候选 zhihu/favorite 诞生
  人工审核 apply → 手册库更新

第 2 次："收藏这篇文章"
  Round 1: Planner → manual(zhihu/favorite)（匹配到手册了！）
  ── ManualRunner 1 轮执行完，0 Token ──
```

---

## 2. 系统架构

### 2.1 整体架构图

```
                    ┌─────────────────────────────────────────────┐
                    │                Agent (agent.py)              │
                    │  ReAct 主循环：plan → execute → observe →    │
                    │  feed back → repeat                          │
                    └─────────┬──────────────────┬────────────────┘
                              │                  │
                    ┌─────────▼─────────┐  ┌─────▼──────────────┐
                    │  Planner          │  │  Executor           │
                    │  (planner.py)     │  │  (executor.py)      │
                    │                   │  │                     │
                    │  · LLM 调用       │  │  · action 路由      │
                    │  · ReAct 推理     │  │  · dry_run 保护     │
                    │  · 手册目录匹配   │  │  · auto-observe     │
                    │  · JSON 输出解析  │  │  · 新标签页切换     │
                    └───────────────────┘  └────┬───────────────┘
                                                │
                           ┌────────────────────┬┴───────────────────┐
                           │                    │                     │
                  ┌────────▼────────┐  ┌────────▼────────┐  ┌───────▼────────┐
                  │  Manual Runner  │  │  Browser Tool   │  │  Human Check   │
                  │ (manual_        │  │ (browser_tool   │  │ (human_        │
                  │  executor.py)   │  │  .py)           │  │  checkpoint.py)│
                  │                 │  │                 │  │                │
                  │  · YAML 解析    │  │  · Playwright   │  │  · 登录检测    │
                  │  · 步骤调度     │  │  · DOM observe  │  │  · 验证码检测  │
                  │  · 状态感知     │  │  · 元素交互     │  │  · 暂停等待    │
                  │  · selector 链  │  │  · 截图         │  │                │
                  │  · 候选补丁     │  │  · 弹窗捕获     │  │                │
                  └────────┬────────┘  └─────────────────┘  └────────────────┘
                           │
                  ┌────────▼────────┐
                  │  Manual Manager │
                  │ (manual_manager │
                  │  .py)           │
                  │                 │
                  │  · YAML 读写    │
                  │  · 路径解析     │
                  │  · 手册目录     │
                  └─────────────────┘
```

### 2.2 单轮数据流

每一轮 ReAct 循环的信息流：

```
1. page_state ← 最新 observe 快照（URL/标题/正文/可交互元素/弹窗）
2. manual_catalog ← 扫描 manuals/ 目录所有 YAML
3. action ← Planner.plan(task, manual_catalog, trace, page_state)  ← 1 次 LLM 调用
4. result ← Executor.execute_action(action)
     · tool/manual 执行后自动 observe → 更新 page_state
5. trace.append({action, result}) → 回到步骤 1，直到 done 或 max_rounds
```

Planner 永远能看到最新页面状态——每次 tool/manual 执行后代码自动 observe 并更新快照。LLM 上下文 = System Prompt + manual_catalog + task + page_state + trace。

---

## 3. 核心组件设计

### 3.1 Agent (agent.py)

主入口，持有所有子组件，运行 ReAct 循环。关键设计决策：

- **1 action/round**：每轮只输出一个动作，执行后立刻回流结果。页面状态随时变化，多步计划第一步执行后状态就变了。
- **stuck-loop 检测**：同一错误连续 3 次 → 自动停止。
- **Interaction 协议**：支持 CLI 和 Callback 两种模式，处理登录、验证码、用户输入等中断。

### 3.2 Planner (planner.py)

每次调用产生**一个** Action，不生成完整计划。当前接入 DeepSeek v4-flash（OpenAI 兼容 API）。

**Action 类型：**

| action_type | 含义 |
|-------------|------|
| `observe` | 观察当前页面 |
| `tool` | 调用浏览器原语（click/fill/press） |
| `manual` | 执行手册 |
| `done` | 任务完成 |
| `clarify` | 询问用户 |

**关键原则：零网站特化。** System Prompt 里没有任何网站名。所有领域知识通过 `manual_catalog` 动态注入。selector 必须来自 observe 返回的元素，不能编造。

### 3.3 Executor (executor.py)

确定性分发层。不调用 LLM，只根据 action_type 路由到对应执行器。

**dry_run 保护机制（统一）：**

```
                    ┌── action_type=observe  → 直接执行（只读）
                    │
                    ├── action_type=tool ──┬── 只读工具 → 直接执行
                    │                      └── 有副作用 → dry_run? → 跳过(dry_run_skipped)
                    │
Executor ──────────├── action_type=manual → ManualRunner.run()
                    │                        └── 内部按 step 的 safety 字段处理
                    │
                    ├── action_type=done  → {done: true}
                    │
                    └── action_type=clarify → {question: "..."}
```

**有副作用的工具：** `browser_click_selector`, `browser_click_text`, `browser_fill_selector`, `browser_press`

**auto-observe：** 每个有副作用的 tool/manual 执行后，自动等 0.3s（让动画渲染）再 observe，确保 Planner 下一轮看到最新页面状态。

**新标签页处理：** 点击 `target="_blank"` 链接时，自动检测新标签页并切换（`_maybe_switch_to_new_tab`）。这是通用 web 行为，不是网站特化。

### 3.4 BrowserTool (browser_tool.py)

Playwright 的薄封装层，提供 `open_page` / `click` / `click_text` / `fill` / `press` / `observe` / `get_element_state` / `screenshot` 接口。

**observe 返回**：URL、标题、正文摘要、可交互元素列表（含 index/tag/text/href/aria_label）、弹窗文本。`href` 返回原始 DOM 属性（非绝对 URL），与 CSS `href*=` 选择器一致。

### 3.5 ManualRunner (manual_executor.py)

解析 YAML 手册并逐步执行。核心能力：

- **selector 链**：primary + 多个 fallback，依次尝试。fallback 命中时自动生成候选补丁（confidence 0.72）。
- **状态感知**：toggle 操作（收藏/点赞）先读当前状态，已是目标状态则跳过（`already_satisfied`），避免盲目点击反转状态。
- **跳过逻辑**：参数缺失跳过、确认参数未传跳过、dry_run 模式跳过。

详见第 4 节手册系统。

---

## 4. 操作手册系统

操作手册是本系统的核心创新点——把"需要看图推理的操作"变成"查表执行"。

### 4.1 手册存什么

| 存 | 不存 |
|----|------|
| 关键元素的 selector（primary + fallback 链） | 用户输入内容（标题、正文等 → 这是 args） |
| 操作步骤和顺序 | 账号密码 / Cookie |
| 状态判断条件（什么是"成功"） | 每次运行都变的数据 |
| 安全约束（哪些操作需要确认） | 通用浏览器行为（BrowserTool 处理） |

### 4.2 颗粒度：一个手册 = 一个用户意图

| 合适 | 太粗 | 太细 |
|---|---|---|
| "搜索" / "收藏" / "点赞" / "发布" / "评论" | "文章页所有互动操作" | "等待元素加载" |

一个手册对应一个动作词。编排型手册（如 `full_benchmark.yaml`）通过嵌套 `manual_run` 组合子手册，用于测试，不是普通用户意图。

### 4.3 YAML Schema

以 `zhihu/favorite.yaml` 为例：

```yaml
task_name: zhihu_favorite
description: 在知乎文章页收藏/取消收藏文章。通过 aria-label 判断当前状态，幂等执行。
args_schema:
  desired_state:
    type: string
    required: false
    description: "目标状态：favorite_active 或 favorite_inactive"
defaults:
  desired_state: favorite_active
selectors:
  favorite_button:
    primary: button[aria-label*="收藏"]
    fallback:
    - button:has-text("收藏")
    - '[role="button"]:has-text("收藏")'
states:
  favorite_active:
    selector_key: favorite_button
    any:
    - attribute_equals: {name: aria-pressed, value: "true"}
    - attribute_contains: {name: aria-label, value: 已收藏}
    - class_contains: is-active
steps:
- name: detect_favorite_button
  tool: browser_wait_for_selector
  selector_key: favorite_button
- name: favorite_article
  tool: browser_ensure_element_state
  selector_key: favorite_button
  desired_state: "{desired_state}"
  corrective_action: click
  safety:
    skip_when_dry_run: true
    confirm_arg: confirm_social
```

### 4.5 手册沉淀

手册的三种来源：

**人工编写（冷启动）：** 用 DevTools 找 selector，写 YAML。当前所有手册都是人工编写。

**Auto-Distill（自动沉淀）：** 任务成功且 trace 里有 tool 步骤时，LLM 分析工具序列，提取可复用操作单元，创建候选（confidence 0.5）。人工审核后 apply 为正式手册。

**Fallback 候选：** 手册的 primary selector 失败但 fallback 成功时，自动生成候选（confidence 0.72）。人工审核后升级。

所有候选**不自动修改正式手册**，必须人工 `manual_candidate_apply`。LLM 生成的 selector 可能不稳定，人工审核是质量保证的最后防线。

### 4.6 手册目录结构

```
manuals/
├── zhihu/
│   ├── search.yaml              # 搜索
│   ├── publish_article.yaml     # 发布文章
│   ├── favorite.yaml            # 收藏
│   ├── like.yaml                # 点赞
│   ├── upvote.yaml              # 赞同
│   ├── comment.yaml             # 评论
│   └── full_benchmark.yaml      # 编排型：组合多个子手册
├── github/
│   └── create_repo.yaml         # 创建仓库（跨网站验证）
├── wps.yaml                     # WPS（stub，二阶段）
└── wechat.yaml                  # 微信（stub，三阶段）
```

---

## 5. 安全机制

### 5.1 dry_run 保护（默认开启）

系统默认 `dry_run=True`，所有有副作用的操作被跳过：

| 路径 | dry_run=True 行为 |
|------|-------------------|
| tool (click/fill/press) | 返回 `dry_run_skipped`，不执行 |
| manual (有副作用的 step) | step 内部跳过，返回 `skipped=true, reason=dry_run` |
| tool (observe/open_url) | 正常执行（只读，无副作用） |

Planner 收到 `dry_run_skipped` 后不会误判为成功。

### 5.2 确认参数

| 参数 | 保护的操作 | CLI 对应 |
|------|-----------|---------|
| `confirm_social` | 点赞/收藏/喜欢/赞同 | `--confirm-social` |
| `confirm_comment` | 发表评论 | `--confirm-comment` |
| `explicit_publish` | 发布文章 | `--explicit-publish` |

### 5.3 人工接管 (human_checkpoint.py)

检测到登录页面、验证码、反爬检测时暂停执行，等人工处理后继续。通用关键词匹配（中英文），不绑定特定网站。

---

## 6. 评测体系

### 6.1 实验指标

| 指标 | 说明 | 测量方式 |
|------|------|---------|
| **任务耗时** | 从启动到完成的秒数 | `AgentResult.duration_seconds` |
| **Token 消耗** | LLM 调用总 token | `Planner.token_usage` 累计 |
| **成功率** | N 次运行中成功次数 | `AgentResult.success` |
| **轮次** | ReAct 循环了多少轮 | `AgentResult.rounds` |
| **模式** | 使用了手册还是纯 ReAct | `AgentResult.mode` |
| **失败原因** | 具体错误信息 | `AgentResult.errors` |

### 6.2 对照实验设计

| 组别 | 配置 | 说明 |
|------|------|------|
| Manual-enhanced | 默认 | 有手册走手册，无手册走 ReAct |
| Pure ReAct | `--no-manual` | 忽略所有手册，纯 LLM 驱动 |

同一任务两种模式各跑 N 次，对比耗时、Token、成功率。

### 6.3 当前测试结果

**任务："搜索机器学习并收藏第一篇文章"**

| 指标 | Manual-enhanced |
|------|----------------|
| 轮次 | 4 轮 |
| 耗时 | 32.2s |
| Token | 13,231 |
| 成功 | Yes |

执行路径：
1. zhihu/search manual → 搜索页（0 Token）
2. browser_click_text → 文章页（1 次 LLM）
3. browser_click_selector → 收藏按钮（1 次 LLM）
4. Planner 看到"已收藏" → done（1 次 LLM）

---

## 7. 扩展性设计

### 7.1 零网站特化原则

框架代码中**没有任何硬编码的网站知识**。不写死 selector、不写死 URL pattern、不写死某个网站的交互逻辑。

所有领域知识都在 YAML 手册中。要支持新网站：
1. 写 `manuals/{site}/{task}.yaml`
2. 用 DevTools 找 selector，写入 YAML
3. CLI 直接运行：`python -m manual_agent.cli "在 xxx 做 yyy"`

不需要改任何 Python 代码。

### 7.2 桌面端扩展：WPS 与微信

当前系统只覆盖浏览器（Playwright）。项目要求的二阶段接入 WPS，三阶段接入微信。两者都是 Windows 桌面应用，需要从 BrowserTool 切换到 Windows UI 自动化。

**核心挑战：从 Web DOM 到 Windows UIA**

| 维度 | 浏览器（当前） | WPS/微信（目标） |
|------|--------------|----------------|
| 自动化接口 | Playwright → DevTools Protocol | Windows UIA / Win32 API |
| 元素定位 | CSS 选择器（`button[aria-label*='收藏']`） | UIA 属性（`Name`, `AutomationId`, `ControlType`） |
| 页面快照 | `document.querySelectorAll` 遍历 DOM 树 | UIA TreeWalker 遍历控件树 |
| 交互原语 | click / fill / press（Web API） | Invoke / Toggle / ValuePattern（UIA Pattern） |
| 状态读取 | `aria-label`, `class`, `aria-pressed` | UIA TogglePattern / ValuePattern / 属性 |

**架构接入方案：Executor 分发**

当前 Planner 的 Action 已预留 `target` 字段（固定 "browser"）。桌面端接入时，Agent 根据 target 分发给不同 Executor：

```
Agent.run(task)
  │
  ├─ Planner.plan(task, ...) → Action {target: "browser" | "desktop"}
  │
  ├─ target="browser" → BrowserExecutor（已实现）
  │     └── Playwright + CSS selector + DOM observe
  │
  └─ target="desktop" → DesktopExecutor（第三周实现）
        └── Windows-MCP/UIA + UIA 属性 + 控件树 observe
```

关键：**Planner 的 ReAct 循环、手册匹配、dry_run 保护、候选补丁机制全部复用**。只有最底层的"怎么找到元素"和"怎么点击"换了实现。

**WPS 接入路线（二阶段，第 2-3 周）**

WPS 是结构化的办公软件，操作模式相对固定（菜单栏、工具栏、文档编辑区）。技术路线：

1. **调研 Windows UIA / Windows-MCP 等开源方案**：找到能以编程方式操控 WPS 窗口的底层接口。候选方案包括 Windows UIA（uiautomation Python 库）、pyautogui + pywinauto、或基于 MCP 协议的桌面自动化工具。
2. **实现 DesktopTool**：对标 BrowserTool，提供 `observe()` / `click()` / `fill()` 等统一接口，底层对接选中的自动化方案。observe 返回 UIA 控件树（类比 DOM 快照）。
3. **编写 WPS 手册**：`manuals/wps/*.yaml`，覆盖"新建文档"、"编辑内容"、"保存"、"导出 PDF"等操作。selector 用 UIA 属性（如 `Name='保存'`、`ControlType=Button`）。
4. **评测指标**：同样对比有手册 vs 无手册的 ReAct，关注成功率和操作步数。

预期产出：
- `windows_tool.py`（DesktopTool 实现）
- `manuals/wps/new_document.yaml`、`wps/edit_content.yaml`、`wps/save.yaml` 等
- WPS 评测数据（有手册 vs 无手册对比）

**微信接入路线（三阶段，第 3-4 周）**

微信比 WPS 更有挑战性：UI 结构复杂（聊天列表 + 输入区 + 多种消息类型），且微信大部分 UI 是自绘控件，标准 UIA 属性可能不够用。技术路线：

1. **调研微信桌面自动化方案**：搜索 GitHub 上已有的微信自动化开源项目，评估其稳定性、维护状态、是否基于 UIA/pyautogui/图像识别等技术。
2. **扩展 DesktopTool**：在 WPS 阶段的 DesktopTool 基础上增加微信特定的 observe 逻辑（识别聊天列表、消息气泡、输入框等控件）。
3. **编写微信手册**：`manuals/wechat/*.yaml`，覆盖"发消息"、"发文件"、"搜索联系人"、"发朋友圈"等。
4. **难点**：微信的自绘控件可能没有标准 AutomationId，需要依赖坐标偏移或图像匹配作为 fallback。这恰好是"操作文档 + 视觉兜底"方案的验证场景。

预期产出：
- 微信手册库（`manuals/wechat/send_message.yaml` 等）
- DesktopTool 微信适配（自绘控件的 fallback 定位策略）
- 微信操作评测数据

**操作文档沉淀标准（贯穿二三阶段）**

桌面端的手册 YAML schema 与浏览器端保持一致（selectors / steps / states / safety），只是 selector 的语法从 CSS 变为 UIA 属性表达式。这验证了手册系统的通用性：

```yaml
# 浏览器手册 selector（当前）
selectors:
  favorite_button:
    primary: button[aria-label*="收藏"]

# 桌面端手册 selector（WPS 场景）
selectors:
  save_button:
    primary: "[Name='保存'][ControlType=Button]"
    fallback:
    - "[AutomationId='save_btn']"
    - "[Name='Save'][ControlType=MenuItem]"
```

### 7.3 MCP Server 接入（已移除）

早期原型通过 `mcp_server.py` 暴露 MCP 协议供外部 Agent 调用，但实际测试中发现外部 Agent 大概率绕过 `manual_run`，手册引擎的价值发挥不出来。现已移除 MCP 层，主入口是 `agent.py`（自包含 ReAct Agent）。

---

## 8. 技术栈与文件结构

| 组件 | 技术 |
|------|------|
| 语言 | Python 3.10+ |
| 浏览器自动化 | Playwright (async API) |
| LLM | DeepSeek v4-flash（OpenAI 兼容 API） |
| 手册格式 | YAML |
| 日志 | JSONL |

```
src/manual_agent/
├── agent.py              # ReAct 主循环
├── planner.py            # LLM Planner
├── executor.py           # 执行器（dry_run + auto-observe）
├── browser_tool.py       # Playwright 封装
├── manual_executor.py    # YAML 手册执行
├── manual_manager.py     # 手册读写
├── manual_candidate.py   # 候选补丁
├── human_checkpoint.py   # 登录/验证码检测
├── evaluator.py          # 日志记录
├── cli.py                # CLI 入口
└── logger.py             # 日志配置
```

---

## 9. 开发路线

| 阶段 | 时间 | 状态 | 产出物 |
|------|------|------|--------|
| 第一阶段 | 第 1 周（6.29-7.5） | **进行中** | 系统设计文档 + 知乎网页端全流程 Agent |
| 第二阶段 | 第 2 周（7.6-7.12） | 待开始 | 阶段性开发汇报（Agent 评测 + WPS 桌面端初探） |
| 第三阶段 | 第 3 周（7.13-7.19） | 待开始 | 阶段性开发汇报（微信接入 + 桌面端手册沉淀） |
| 第四阶段 | 第 4 周（7.20-7.26） | 待开始 | 总结报告 + 可运行代码 + 答辩 PPT |

> **任务目标**（摘自项目要求）：
> - 一阶段（知乎网页）：登录 → 写文章 → Agent 自动配图 → 发表 → 搜索到这篇文章 → 评论 → 点赞/收藏/喜欢
> - 二阶段（WPS 客户端）：打开客户端 → 新建文字 → 写文章 → 样式格式设置 → 保存 → 导出 PDF
> - 三阶段（微信客户端）：打开客户端 → 搜索"火眼审阅" → 选择服务号 → 关注 → 发送文字私信
>
> **评价标准**：速度（耗时）、Token 消耗、稳定性（N 次成功率）、扩展性（新任务快速支持）

### 第一阶段已实现能力

- [x] ReAct Agent 主循环（observe → think → act → verify）
- [x] LLM Planner（DeepSeek v4-flash，1 次调用/轮）
- [x] YAML 手册执行引擎（selector 链 + 状态感知 + dry_run）
- [x] 知乎搜索 → 文章页导航 → 收藏完整流程
- [x] 知乎写文章 + 发布（含安全保护）
- [x] 候选补丁机制（fallback selector + auto-distill）
- [x] 新标签页自动切换（target=_blank 通用处理）
- [x] 弹窗内容捕获（modals 字段）
- [x] 登录/验证码人工接管
- [x] CLI 入口 + 实验日志
- [x] dry_run 一致性保护
- [x] 跨网站验证（GitHub create_repo manual）

---

## 附录 A：CLI 使用方式

```bash
# 激活环境
conda activate manual-agent

# 默认 dry_run 模式（只读，不执行副作用）
python -m manual_agent.cli "搜索人工智能并收藏第一篇文章"

# 允许执行社交操作（点赞/收藏/喜欢）
python -m manual_agent.cli --no-dry-run --confirm-social "搜索xxx并收藏第一篇文章"

# 允许发布文章
python -m manual_agent.cli --no-dry-run --explicit-publish "在知乎发布一篇关于AI的文章"

# 纯 ReAct 模式（对照实验，忽略所有手册）
python -m manual_agent.cli --no-manual --no-dry-run --confirm-social "搜索xxx并收藏第一篇文章"

# 无头模式
python -m manual_agent.cli --headless --no-dry-run --confirm-social "..."
```

## 附录 B：设计决策记录

| 决策 | 原因 |
|------|------|
| 1 action/round（非多步计划） | 页面状态随时变化，执行完第一步后的状态可能与预想不同 |
| observe 返回原始 href 属性 | CSS `href*=` 选择器匹配的是 DOM 属性，不是解析后的绝对 URL |
| auto-observe 加 0.3s 延迟 | 弹窗/动画需要时间渲染，0ms 抓快照会抓到旧状态 |
| click 后检测新标签页 | `target="_blank"` 是通用 web 行为，不是网站特化 |
| dry_run 对 tool 路径也生效 | 之前 tool 路径不检查 dry_run，导致"默认只读"形同虚设 |
| ManualRunner 的状态感知 | toggle 类操作（收藏/点赞）盲目点击会反转状态 |
| 候选补丁必须人工审核 | LLM 生成的 selector 可能不稳定，自动写入会污染手册库 |
| max_elements=80 | 页面底部元素（收藏/点赞按钮）在 60 以内可能被截断 |
