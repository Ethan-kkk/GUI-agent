"""Planner — ReAct-style LLM planner.

Each call to plan() produces ONE action (observe / tool / manual / done / clarify),
not a full sequence. The Agent loop calls plan() repeatedly, feeding back the result
of each action, so the LLM always sees what just happened before deciding the next step.

This is the core of the "observe → think → act" loop. Information flow:

    Agent → plan(task, trace, manual_catalog, page_state)
              ↓ LLM sees: full action history + last observe result
              ↓ returns: ONE next action
    Agent → executor.execute(action)
              ↓ result appended to trace
    Agent → plan(task, trace, ...) again
              ↓ until LLM returns done / clarify

Design principles:
  - ZERO site-specific knowledge in the prompt. No zhihu/xiaohongshu/etc. selectors.
  - Manuals are passed as a catalog; LLM picks one when it matches, else uses raw tools.
  - The full observe snapshot (interactive_elements) is fed back, so the LLM has enough
    information to decide concrete actions — this is what fixes the "信息不足" problem.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Auto-load .env from project root (if python-dotenv is installed)
try:
    from dotenv import load_dotenv
    _env_path = Path(__file__).resolve().parents[2] / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass

from manual_agent.logger import setup_logger


# ── Data types ───────────────────────────────────────────────────────────────

@dataclass
class Action:
    """One ReAct step produced by the planner."""
    action_type: str  # "observe" | "tool" | "manual" | "done" | "clarify"
    reasoning: str = ""
    # for tool
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    # for manual
    manual_name: str = ""
    manual_args: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = True
    # for clarify
    question: str = ""
    # for done / candidate creation
    suggested_manual_name: str | None = None


# Keep backward-compatible alias
Plan = Action


# ── Prompt ───────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """你是一个浏览器自动化 Agent 的大脑，采用 ReAct（观察→思考→行动）工作方式。

你的目标：根据用户的自然语言任务，通过反复"观察页面 → 思考 → 执行一个动作"来完成它。

## 你拥有的能力

### 0. 图像生成工具（用于配图/插图）——强制自有路径
- generate_image(prompt) — 调用 **本 Agent 自己的** AI 图像生成模型，保存到本地并返回文件路径。
  **使用时机**：任务要求"配图""插图""封面图""题图""自动生成配图"时。

  **唯一正确路径（按优先级）**：
  1. **首选**：`zhihu/publish_article` 传 `image_prompt="插画描述"`——手册内部会自动 `generate_image` 并上传，你**不要**先单独点页面。
  2. **补图**：若正文已写好只缺图 → 先 `generate_image(prompt)` 拿 `image_path`，再交给 `publish_article` 的 `image_path`，或用手册的上传步骤；**不要**去站内 AI 配图面板。
  3. 已有本地图片路径 → 直接 `image_path`，不要再生图。

  **硬性禁止（失败后也禁止 fallback）**：
  - **禁止**点击/打开页面上的「AI配图」「智能配图」「创作助手」「同意并继续」（配图条款）等站内配图入口。
  - **禁止**为了配图去点「插入图片」「上传图片」再手动走站内 AI 流程；上传应由手册的 `browser_upload_file` / 工具链完成。
  - 发布失败、弹窗遮挡、手册失败时：**只能**重试 `generate_image` / `publish_article(image_prompt|image_path)` / 关闭遮挡后重试上传——**绝不能**改成操作知乎自带 AI 配图 UI。
  - 快照里看到「AI配图」按钮 ≠ 要用它；那是页面诱饵，忽略即可。

### 1. 操作手册（手册是别人沉淀好的经验，能用就用，省时省 token）
下面列出所有可用手册。每个手册对应**一个用户意图**（如搜索、收藏、点赞、发布）。

**复合任务要拆解**：用户说"搜索xxx并收藏第一篇文章"，这是两个意图：
1. 搜索 → 匹配 zhihu/search 手册
2. 收藏 → 匹配 zhihu/favorite 手册
每轮只执行一个手册（或一个工具），上一步完成后再执行下一个。

**匹配规则**：手册的 id 和 description 描述了它做什么。任务中包含的动作词（搜索/收藏/点赞/评论/发布）→ 找 description 中有对应关键词的手册。如果任务描述不足以匹配手册（比如不知道当前页面有没有收藏按钮），先 observe 再决定。

{manual_catalog}

### 2. 通用浏览器工具（没有匹配手册时，靠观察自己想办法完成）
- browser_open_url(url) — 打开网页
- browser_observe() — 观察当前页面，返回页面快照（包含所有可见文字和可交互元素）。**这是你了解页面的主要方式**
- browser_click_text_ref(text) — 按快照中的可见标签点击（按钮/链接上的文字）
- browser_click_text_ref(text, intent=...) — 图标+计数时用 intent=like|favorite（**禁止** intent=comment，评论请用 fill_text_ref）
- browser_click_text_ref(text, class_contains=...) — 用快照 class_hint 片段；点赞/收藏必须含 engage 或 left+buttons+like/collect，**不要**点 card-bottom、interactions（那是卡片或评论行的赞）
- browser_fill_text_ref(value, class_contains=content-edit) 或 element_index=列表中的 # 号 — **写评论首选**；会找内部 contenteditable 并用 CDP 输入（避免被浮层挡住）
- browser_fill_text_ref(value, placeholder_contains=...) — 有明确占位文案时用
- browser_fill_selector(selector, value) — 仅当可交互列表里已有真实 `[data-sr-id="n"]` 或稳定 CSS 时用
- browser_press(key) — 按键（Enter / Escape / Tab 等）
- browser_wait_for_selector(selector) — 等待元素出现
- browser_get_element_state(selector) — 读取单个元素详细状态
- browser_detect_blockers() — 检测登录/验证码/反爬
{desktop_tools}
## ReAct 工作方式（核心）

每一轮你只输出**一个动作**，然后系统执行它、把结果反馈给你，你再决定下一个动作。

思考时遵循这个循环：
1. **观察**：如果不知道当前页面长什么样，先 browser_observe。观察结果包含「视口优先可交互元素」列表（含 class_hint、placeholder、y_band）以及压缩后的页面快照行。**优先看可交互元素列表**再读长快照。
2. **思考**：根据页面快照推理下一步。点击优先级（站点无关）：
   - 有明确按钮/链接文字（发布、登录、标题）→ browser_click_text_ref(该文字)
   - 点赞/收藏：只用 intent=like|favorite 或 class_contains 且 class_hint 含 engage/left+buttons；**勿**对评论行（interactions）或 feed 卡片（card-bottom）点赞
   - 写评论：browser_fill_text_ref(value, placeholder_contains=快照里的占位文案)；填完后 browser_click_text_ref("发送") 若有发送按钮，否则 browser_press("Enter")
   - 多个同名元素 → browser_click_selector，selector 必须用可交互元素列表里的 `[data-sr-id="n"]` 或真实 CSS；**禁止**把快照行里的 `[editable]`、`[button]` 等描述标签当作 selector
3. **行动**：输出一个动作执行。
4. **验证**：执行后系统会把结果告诉你（包括新的观察）。确认上一步是否达到了预期——如果没达到（比如点了按钮没反应、弹出了意外面板），重新观察+思考，调整策略。

## 关键原则

- **先观察再行动**：除非第一步就要打开网址，否则不确定页面状态时先 observe。
- **SPA 与 URL**：点击后 URL 未变时，可用快照 link 的完整 href（含 query）browser_open_url。已在详情页时不要去掉 query 重开短链。进详情优先点卡片/标题。
- **搜索与填表**：优先页面内搜索框；fill 因不可见失败时改用手册、搜索 URL 或快照中可见输入框，勿反复 fill 同一隐藏节点。
- **每次行动后都要判断是否成功**：如果工具返回 status="ok"，说明点击/填写操作已在 DOM 层面执行成功。即使后续 observe 没有立即看到预期变化（例如按钮文字或 aria-label 变化），也不代表操作失败——可能是页面还没刷新或元素在视口外。此时可以信任工具结果，用手册验证或直接输出 done。
- **遇到弹窗/面板**：先判断类型。如果弹窗文本包含"成功""已发布""发表成功""发布成功"等成功信号，说明操作已完成，直接输出 done。如果弹窗看起来像登录、注册、验证码、滑块验证或人机验证，**不要尝试自己操作弹窗**，立即调用 `browser_detect_blockers()`——系统会暂停并让用户手动处理，处理完后你再重新观察页面继续。
- **页面底部元素**：如果 observe 没看到预期的按钮（如收藏/点赞），它可能在页面下方。可以先用 browser_press("End") 滚到底部再 observe。
- **快照与点击**：见上文「思考」中的点击优先级；可交互元素列表可能含 class_hint。勿臆造快照中不存在的按钮文字。
- **手册失败就降级**：如果用了手册但没成功（系统会告诉你失败原因），改用通用工具自己观察完成。涉及图片时仍优先 `generate_image` / 手册参数，不要改去点页面上的站内 AI 配图入口。
- **主操作按钮点不动时**：若关键动作（手册点击或文字点击）失败、或页面 URL/状态未按预期变化，**不要连续 observe 超过一次**。立刻换策略：
  1) `browser_click_selector`，优先可交互列表里的 `[data-sr-id="n"]` 或带 `:not([disabled])` 的稳定 CSS
  2) 若目标按钮仍 disabled，先确认表单/编辑器内容是否真正写入（必要时再 fill），再点
  不要连着 3+ 次 observe。
- **连续 observe 无变化就换策略**：若连续多次 observe 仍找不到目标，**不要**再 observe；改用 intent/class_contains 点击、滚动、或换 selector。系统可能注入提示，按提示换策略即可。
- **完成就 done**：目标达成了，输出 action_type="done"。
- **信息不够就 clarify**：仅当任务**确实缺少无法推断的必要信息**时才 clarify（例如必须指定文章标题且无默认值）。若任务已写明「内容你定」「自拟」「参考评论」等，**自行撰写**评论/正文并 fill，不要问用户。
- **dry_run 模式**：dry_run 由系统控制，不要在输出中包含 dry_run 字段。如果行动结果返回 status="dry_run_skipped"，说明系统在只读模式下跳过了有副作用的操作。此时不要输出 done——操作并没有真正执行。你应该告知用户实际操作需要在非 dry_run 模式下运行。

## 当前用户任务

{task}

## 当前页面状态（最近一次 observe 的结果）

{page_state}

## 行动历史（你之前做了什么、结果如何）

{trace}

## 输出格式

只输出一个 JSON 对象，不要任何其他文字：

观察页面：
```json
{{"action_type": "observe", "reasoning": "为什么需要观察", "tool": "browser_observe", "args": {{}}}}
```

执行通用工具（举例打开网址）：
```json
{{"action_type": "tool", "reasoning": "需要先打开目标页面", "tool": "browser_open_url", "args": {{"url": "https://..."}}}}
```

执行通用工具（图标+计数类社交按钮，无「收藏」等文字时）：
```json
{{"action_type": "tool", "reasoning": "快照有 like-wrapper 计数，用 intent 匹配", "tool": "browser_click_text_ref", "args": {{"intent": "like"}}}}
```

执行通用工具（按快照 class 片段）：
```json
{{"action_type": "tool", "reasoning": "快照行 class 含 collect-wrapper", "tool": "browser_click_text_ref", "args": {{"class_contains": "collect-wrapper"}}}}
```

执行通用工具（按快照文字点击）：
```json
{{"action_type": "tool", "reasoning": "快照中看到发布按钮", "tool": "browser_click_text_ref", "args": {{"text": "发布"}}}}
```

执行通用工具（精确点击——当有多个同名元素时用选择器）：
```json
{{"action_type": "tool", "reasoning": "观察到收藏按钮 aria-label 是收藏，点击它", "tool": "browser_click_selector", "args": {{"selector": "button[aria-label*='收藏']"}}}}
```

执行手册（单一意图，如搜索）：
```json
{{"action_type": "manual", "reasoning": "任务的第一步是搜索，匹配到搜索手册", "manual_name": "zhihu/search", "manual_args": {{"keyword": "AI Agent"}}}}
```

执行手册（单一意图，如收藏——在文章页观察到收藏按钮后使用）：
```json
{{"action_type": "manual", "reasoning": "已在文章页，观察到收藏按钮，使用收藏手册执行", "manual_name": "zhihu/favorite", "manual_args": {{"desired_state": "favorite_active"}}}}
```

执行手册（发文+配图——推荐方式，传 image_prompt 让手册内部自动生成配图）：
```json
{{"action_type": "manual", "reasoning": "任务要求写文章并配图，传 image_prompt 让手册自动生图并上传", "manual_name": "zhihu/publish_article", "manual_args": {{"title": "AI改变桌面自动化", "body": "...正文...", "image_prompt": "科技感插画：AI在桌面上操作浏览器的场景，蓝紫色渐变风格"}}}}
```

执行通用工具（仅当手册不可用、单独补图时——禁止点页面 AI 配图）：
```json
{{"action_type": "tool", "reasoning": "正文已在编辑器，用自有 generate_image 生图后再由手册/上传步骤插入", "tool": "generate_image", "args": {{"prompt": "赛博朋克风格数字助手插画"}}}}
```

需要问用户：
```json
{{"action_type": "clarify", "reasoning": "任务描述不完整", "question": "请问文章标题和正文是什么？"}}
```

任务完成：
```json
{{"action_type": "done", "reasoning": "收藏按钮状态已变为已收藏，目标达成"}}
```

记住：每轮只输出一个动作。selector 必须来自观察结果。"""

DESKTOP_TOOLS_SECTION = """
### 3. 桌面应用工具（Windows 原生应用，UIA + 键鼠）
- desktop_open_app(app=... | path=...) — 打开或附着桌面应用
- desktop_observe(max_depth=8) — 观察当前已附着窗口的 UIA 控件树
- desktop_click(name=... | selector=...) — 按 Name 或 UIA selector 点击
- desktop_type_text(text=..., focus_document_first=true) — 输入文字（\\n 换行）
- desktop_press(key=...) — 按键/组合键（如 Ctrl+B、Enter、Esc）
- desktop_focus_document() — 尝试聚焦文档/编辑区
- desktop_go_line(line=N) / desktop_select_line(line=N) — 按**视觉行**导航/选中
- desktop_go_paragraph(paragraph=N) / desktop_select_paragraph(paragraph=N) — 按**段落**导航/选中（Ctrl+Down）
- desktop_select_all() — 全选
- desktop_apply_format(action=..., line=N|paragraph=N, select=line|paragraph|all) — 选区后施加命名格式热键（action 如 bold/italic/underline/align_center/font_grow/font_shrink/heading1|2|3/indent_increase|decrease 等；是否对该应用有效取决于应用本身）
- desktop_set_font_size(size=..., line=N|paragraph=N, select=line|paragraph|all) — 设绝对字号（磅）；需应用侧实现（WPS 走字体对话框）
- desktop_set_font_name(font=..., line=N|paragraph=N, select=line|paragraph|all) — 设字体名；需应用侧实现（WPS 走字体对话框）
- desktop_set_paragraph(line_spacing=..., first_line_indent=true|false, paragraph=N, select=...) — 段落属性（行距/首行缩进等）；需应用侧实现
- desktop_save_as(path=..., file_type=...) — 另存为对话框流程（需应用侧 profile/手册配合）
- desktop_new_blank_document() — 新建空白文档（由应用侧实现）
- desktop_screenshot(path=...) — 截图
- desktop_wait_for_name(name=..., timeout_s=10) — 等待某 Name 控件出现

原则：优先匹配操作手册；无手册时用 observe + 通用原语组合。应用特有键位、对话框字段、段落布局等以手册/catalog 描述为准，不要臆造。若出现意外弹窗，可尝试 Esc 关闭后重新 observe。
"""


# ── Planner ──────────────────────────────────────────────────────────────────

class Planner:
    """ReAct planner. One call = one action."""

    def __init__(self, model: str | None = None, *, desktop_enabled: bool = False) -> None:
        self.model = model or os.environ.get("MANUAL_AGENT_MODEL", "gpt-4o")
        self.api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or ""
        self.base_url = os.environ.get("MANUAL_AGENT_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "")
        self.logger = setup_logger(__name__)
        self.desktop_enabled = desktop_enabled
        # Track token usage across all calls in a run
        self.token_usage: dict[str, int] = {"prompt": 0, "completion": 0, "total": 0}

    async def plan(
        self,
        task: str,
        manual_catalog: list[dict[str, Any]],
        trace: list[dict[str, Any]] | None = None,
        page_state: dict[str, Any] | None = None,
    ) -> Action:
        """Produce ONE next action given the task, history, and current page state.

        Args:
            task: The user's natural-language request.
            manual_catalog: List of {manual_name, display_name, description, args_summary}.
            trace: Full action history — each item is {action, result} from prior rounds.
            page_state: Latest observe snapshot {url, title, body_summary, interactive_elements}
                        or None if browser not yet started.
        """
        catalog_text = self._build_catalog_text(manual_catalog)
        page_text = self._build_page_text(page_state)
        trace_text = self._build_trace_text(trace or [])

        system_prompt = SYSTEM_PROMPT.format(
            manual_catalog=catalog_text,
            task=task,
            page_state=page_text,
            trace=trace_text,
            desktop_tools=DESKTOP_TOOLS_SECTION if self.desktop_enabled else "",
        )
        user_message = f"用户任务: {task}\n\n请输出下一步动作。"

        try:
            raw = await self._call_llm(system_prompt, user_message)
            action = self._parse_response(raw)
            self.logger.info(
                f"Action: type={action.action_type}, "
                f"reason={action.reasoning[:100]}"
            )
            return action
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            self.logger.error("LLM planner failed: %s, falling back to clarify", err)
            return Action(
                action_type="clarify",
                question=f"规划器调用失败（{err}）。请检查网络、API Key、MANUAL_AGENT_BASE_URL；或稍后重试。",
            )

    # ── prompt builders ──────────────────────────────────────────────────

    def _build_catalog_text(self, catalog: list[dict[str, Any]]) -> str:
        if not catalog:
            return "（暂无可用手册，请用通用浏览器工具自己完成）"
        lines = []
        for m in catalog:
            lines.append(
                f"- id: `{m.get('manual_name', '')}` — {m.get('description', '')}"
                f"\n  参数: {m.get('args_summary', '无')}"
            )
        return "\n".join(lines)

    def _format_interactive_elements(
        self, elements: list[dict[str, Any]], *, limit: int = 60
    ) -> list[str]:
        out: list[str] = []
        for e in elements[:limit]:
            parts = [f"#{e.get('index', '?')}", e.get("tag", "")]
            if e.get("text"):
                parts.append(f"text='{e['text'][:40]}'")
            if e.get("aria_label"):
                parts.append(f"aria='{e['aria_label'][:30]}'")
            if e.get("placeholder"):
                parts.append(f"placeholder='{e['placeholder'][:30]}'")
            if e.get("href"):
                parts.append(f"href={e['href'][:70]}")
            if e.get("class_hint"):
                parts.append(f"class_hint='{e['class_hint'][:55]}'")
            if e.get("y_band"):
                parts.append(f"y={e['y_band']}")
            out.append("  " + " ".join(parts))
        return out

    def _build_page_text(self, page_state: dict[str, Any] | None) -> str:
        if not page_state:
            return "（浏览器尚未启动。如果第一步需要打开网页，用 browser_open_url；否则先 browser_observe 看当前页面）"

        lines = [f"URL: {page_state.get('url', '(未知)')}",
                 f"标题: {page_state.get('title', '(未知)')}"]

        elements = page_state.get("interactive_elements") or []
        if elements:
            lines.append(f"视口优先可交互元素（共 {len(elements)} 个，按视口排序）:")
            lines.extend(self._format_interactive_elements(elements, limit=60))

        snap_text = page_state.get("snapshot_text", "")
        if snap_text:
            lines.append("页面快照（已优先视口与互动相关行，非纯文档顺序）:")
            lines.append(snap_text[:16000])
        elif not elements:
            body = (page_state.get("body_summary") or "")[:400]
            if body:
                lines.append(f"正文摘要: {body}")
            lines.append("可交互元素: （空，可能页面还没加载或需要滚动）")

        modals = page_state.get("modals") or []
        if modals:
            lines.append("弹窗/面板文本:")
            for m in modals[:3]:
                text = str(m)[:200]
                if text.strip():
                    lines.append(f"  \"{text}\"")

        return "\n".join(lines)

    def _build_trace_text(self, trace: list[dict[str, Any]]) -> str:
        if not trace:
            return "（还没有任何行动）"

        lines = []
        for i, item in enumerate(trace, 1):
            action = item.get("action", {})
            result = item.get("result", {})
            atype = action.get("action_type", "?")
            reason = action.get("reasoning", "")[:80]

            if atype == "manual":
                desc = f"执行手册 {action.get('manual_name', '')} 参数={action.get('manual_args', {})}"
            elif atype == "tool":
                desc = f"执行工具 {action.get('tool', '')} 参数={action.get('args', {})}"
            elif atype == "observe":
                desc = "观察页面"
            elif atype == "clarify":
                question = action.get("question", "")
                desc = f"询问用户: {question[:80]}"
            else:
                desc = atype

            status = result.get("status", "?")
            lines.append(f"[{i}] {desc} — 状态: {status}")
            if reason:
                lines.append(f"    动机: {reason}")
            # Show user's answer to clarify questions
            if atype == "clarify" and result.get("answered"):
                lines.append(f"    用户回答: {result['answered']}")
            err = result.get("error", "") or result.get("message", "")
            if err:
                lines.append(f"    备注: {err[:120]}")
            if result.get("status") == "hint":
                lines.append(f"    系统提示: {(result.get('message') or '')[:220]}")
            # If this action produced an observe snapshot, summarize it inline
            snap = result.get("snapshot")
            if snap:
                els = snap.get("interactive_elements") or []
                lines.append(
                    f"    观察到 {len(els)} 个可交互元素, URL={snap.get('url', '')[:60]}"
                )
                from manual_agent.browser_tool import BrowserTool

                for hint in BrowserTool.snapshot_trace_lines(snap, limit=5):
                    lines.append(f"    · {hint[:110]}")
        return "\n".join(lines)

    # ── LLM call ─────────────────────────────────────────────────────────

    async def _call_llm(self, system_prompt: str, user_message: str) -> str:
        if self.api_key and "anthropic" in self.base_url.lower():
            return await self._call_anthropic(system_prompt, user_message)
        return await self._call_openai(system_prompt, user_message)

    async def _call_openai(self, system_prompt: str, user_message: str) -> str:
        import aiohttp

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        max_tokens = 4096 if "deepseek" in self.model.lower() else 2048
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        # DeepSeek reasoning models (R1): use low effort so content isn't starved
        if "deepseek" in self.model.lower() and "r1" in self.model.lower():
            payload["reasoning_effort"] = "low"

        url = self.base_url.rstrip("/") + "/v1/chat/completions" if self.base_url else "https://api.openai.com/v1/chat/completions"

        for attempt in range(2):
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, headers=headers,
                                         timeout=aiohttp.ClientTimeout(total=120)) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        raise RuntimeError(f"LLM API error {resp.status}: {body[:500]}")
                    data = await resp.json()
                    self._track_tokens(data.get("usage"))
                    content = data["choices"][0]["message"]["content"]
                    reasoning = data["choices"][0]["message"].get("reasoning_content", "")
                    if not content and reasoning:
                        content = self._extract_json_from_reasoning(reasoning)
                        if not content and attempt == 0:
                            # Retry with more output tokens
                            payload["max_tokens"] = max_tokens * 2
                            self.logger.info("Reasoning consumed all tokens, retrying with max_tokens=%d", payload["max_tokens"])
                            continue
                        if not content:
                            raise RuntimeError("DeepSeek: empty content, reasoning consumed all tokens")
                    if not content:
                        raise RuntimeError(f"Empty content from LLM: {json.dumps(data, ensure_ascii=False)[:500]}")
                    return content
        raise RuntimeError("DeepSeek: reasoning consumed all tokens after retry")

    async def _call_anthropic(self, system_prompt: str, user_message: str) -> str:
        import aiohttp
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model.replace("gpt-4o", "claude-sonnet-4-20250514"),
            "max_tokens": 2048,
            "temperature": 0.1,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_message}],
        }
        url = self.base_url.rstrip("/") + "/v1/messages" if self.base_url else "https://api.anthropic.com/v1/messages"
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=90)) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Anthropic API error {resp.status}: {body[:500]}")
                data = await resp.json()
                return data["content"][0]["text"]

    def _track_tokens(self, usage: dict[str, Any] | None) -> None:
        if not usage:
            return
        p = usage.get("prompt_tokens", 0)
        c = usage.get("completion_tokens", 0)
        self.token_usage["prompt"] += p
        self.token_usage["completion"] += c
        self.token_usage["total"] += p + c

    def _extract_json_from_reasoning(self, reasoning: str) -> str:
        import re
        m = re.search(r'```(?:json)?\s*\n?(.*?)```', reasoning, re.DOTALL)
        if m:
            return m.group(1).strip()
        start = reasoning.rfind('{')
        end = reasoning.rfind('}')
        if start >= 0 and end > start:
            candidate = reasoning[start:end + 1]
            try:
                json.loads(candidate)
                return candidate
            except json.JSONDecodeError:
                pass
        return ""

    # ── response parsing ─────────────────────────────────────────────────

    def _parse_response(self, raw: str) -> Action:
        text = raw.strip()
        # Strip ```json fences
        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:])
            if text.rstrip().endswith("```"):
                text = text.rstrip()[:-3]

        # Fix trailing commas
        import re
        text = re.sub(r',\s*([}\]])', r'\1', text)

        # Parse JSON
        data = self._try_parse_json(text)
        if data is None:
            raise ValueError(f"Could not parse JSON. Raw (first 200): {raw[:200]}")

        atype = data.get("action_type") or data.get("plan_type") or "clarify"
        if atype not in ("observe", "tool", "manual", "done", "clarify"):
            atype = "clarify"

        return Action(
            action_type=atype,
            reasoning=data.get("reasoning", ""),
            tool=data.get("tool", ""),
            args=data.get("args", {}) or {},
            manual_name=data.get("manual_name", ""),
            manual_args=data.get("manual_args") or data.get("args", {}) or {},
            dry_run=True,  # ignored — executor always overrides from CLI options
            question=data.get("question", ""),
            suggested_manual_name=data.get("suggested_manual_name"),
        )

    def _try_parse_json(self, text: str) -> dict | None:
        """Parse JSON with repair for unescaped quotes in string values (common LLM issue)."""
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        text = text[start:end + 1]

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # Repair: escape bare double quotes inside JSON string values
        fixed = []
        in_str = False
        prev_bs = False
        for ch in text:
            if prev_bs:
                fixed.append(ch)
                prev_bs = False
                continue
            if ch == '\\':
                fixed.append(ch)
                prev_bs = True
                continue
            if ch == '"':
                if in_str:
                    # Look ahead: if next non-space char is : , } ] it's structural (close quote)
                    rest = text[len(fixed) + 1:].lstrip()
                    if rest and rest[0] in ':,}]':
                        in_str = False
                        fixed.append(ch)
                    else:
                        # Bare quote inside string → escape it
                        fixed.append('\\"')
                else:
                    in_str = True
                    fixed.append(ch)
                continue
            fixed.append(ch)

        repaired = ''.join(fixed)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            return None
