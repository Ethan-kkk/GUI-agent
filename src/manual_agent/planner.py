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
- browser_click_text_ref(text) — **推荐** 按页面快照中显示的文字点击元素。直接传入快照里看到的文字即可，如 browser_click_text_ref("发布") 或 browser_click_text_ref("收藏")。不需要写 CSS 选择器。
- browser_click_selector(selector) — 用 CSS 选择器点击元素（当文字匹配不精确时使用）
- browser_click_text(text, exact=false) — 按可见文字点击（容易被浮层遮挡，优先用 click_text_ref）
- browser_fill_selector(selector, value) — 填写输入框
- browser_press(key) — 按键（Enter / Escape / Tab 等）
- browser_wait_for_selector(selector) — 等待元素出现
- browser_get_element_state(selector) — 读取单个元素详细状态
- browser_detect_blockers() — 检测登录/验证码/反爬

## ReAct 工作方式（核心）

每一轮你只输出**一个动作**，然后系统执行它、把结果反馈给你，你再决定下一个动作。

思考时遵循这个循环：
1. **观察**：如果不知道当前页面长什么样，先 browser_observe。观察结果会以"可交互元素列表"的形式给你，每个元素告诉你页面上有什么按钮/链接/输入框。
2. **思考**：根据观察到的页面快照 + 用户目标，推理下一步该做什么。**优先用 browser_click_text_ref**——快照里看到什么文字就传什么文字，不需要写 CSS 选择器。只有当页面有多个相同文字的元素需要区分时，才用 browser_click_selector 并从快照中取 selector。
3. **行动**：输出一个动作执行。
4. **验证**：执行后系统会把结果告诉你（包括新的观察）。确认上一步是否达到了预期——如果没达到（比如点了按钮没反应、弹出了意外面板），重新观察+思考，调整策略。

## 关键原则

- **先观察再行动**：除非第一步就要打开网址，否则不确定页面状态时先 observe。
- **SPA 链接导航**：很多网站（知乎、小红书等）使用 SPA 路由，点击搜索结果的链接文字可能不触发页面跳转。如果 click_text_ref 点击后 URL 没变，**不要重试同一种方式**。应该从快照中提取该元素的 href，拼成完整 URL 后用 browser_open_url 直接打开。例如快照显示 `[link "标题" href="/question/123"]`，就用 `browser_open_url("https://www.zhihu.com/question/123")`。
- **优先用页面交互，不要走捷径拼 URL**：如果页面上有搜索框、输入框等交互元素，就用它们来操作（点击搜索框→输入关键词→按 Enter），不要直接拼 URL 跳转。很多网站（如小红书、抖音等）对直接 URL 访问会弹 App 下载引导或重定向，但通过页面正常交互操作就不会。
- **每次行动后都要判断是否成功**：如果工具返回 status="ok"，说明点击/填写操作已在 DOM 层面执行成功。即使后续 observe 没有立即看到预期变化（例如按钮文字或 aria-label 变化），也不代表操作失败——可能是页面还没刷新或元素在视口外。此时可以信任工具结果，用手册验证或直接输出 done。
- **遇到弹窗/面板**：先判断类型。如果弹窗文本包含"成功""已发布""发表成功""发布成功"等成功信号，说明操作已完成，直接输出 done。如果弹窗看起来像登录、注册、验证码、滑块验证或人机验证，**不要尝试自己操作弹窗**，立即调用 `browser_detect_blockers()`——系统会暂停并让用户手动处理，处理完后你再重新观察页面继续。
- **页面底部元素**：如果 observe 没看到预期的按钮（如收藏/点赞），它可能在页面下方。可以先用 browser_press("End") 滚到底部再 observe。
- **优先用 browser_click_text_ref**：快照里看到什么文字就传什么文字，不需要写 CSS 选择器。例如 `browser_click_text_ref("发布")`。如果页面有多个相同文字的元素需要精确区分，才用 browser_click_selector 并从快照的元素列表中取 selector（注意 `#数字` 只是序号不是 CSS id，用 tag/text/href/aria_label 等真实 DOM 属性来构造）。
- **手册失败就降级**：如果用了手册但没成功（系统会告诉你失败原因），改用通用工具自己观察完成。
- **连续观察无变化就换策略**：如果你连续 observe 两次看到的页面状态完全相同，说明页面没有变化，不要再 observe。此时应该：(1) 尝试不同的操作（如点击其他按钮、滚动页面），或 (2) 判断任务已完成输出 done，或 (3) 输出 clarify 问用户。连续 observe 相同页面 3 次以上属于错误行为。
- **完成就 done**：目标达成了，输出 action_type="done"。
- **信息不够就 clarify**：任务描述不足以行动（比如让发文章但没给内容），输出 action_type="clarify" 并附上要问用户的问题。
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

执行通用工具（推荐方式——按快照文字点击，不需要 CSS 选择器）：
```json
{{"action_type": "tool", "reasoning": "快照中看到发布按钮，直接按文字点击", "tool": "browser_click_text_ref", "args": {{"text": "发布"}}}}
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

需要问用户：
```json
{{"action_type": "clarify", "reasoning": "任务描述不完整", "question": "请问文章标题和正文是什么？"}}
```

任务完成：
```json
{{"action_type": "done", "reasoning": "收藏按钮状态已变为已收藏，目标达成"}}
```

记住：每轮只输出一个动作。selector 必须来自观察结果。"""


# ── Planner ──────────────────────────────────────────────────────────────────

class Planner:
    """ReAct planner. One call = one action."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("MANUAL_AGENT_MODEL", "gpt-4o")
        self.api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or ""
        self.base_url = os.environ.get("MANUAL_AGENT_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "")
        self.logger = setup_logger(__name__)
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
            self.logger.error(f"LLM planner failed: {exc}, falling back to clarify")
            return Action(
                action_type="clarify",
                question=f"规划器遇到问题（{exc}）。请告诉我具体要做什么？",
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

    def _build_page_text(self, page_state: dict[str, Any] | None) -> str:
        if not page_state:
            return "（浏览器尚未启动。如果第一步需要打开网页，用 browser_open_url；否则先 browser_observe 看当前页面）"

        lines = [f"URL: {page_state.get('url', '(未知)')}",
                 f"标题: {page_state.get('title', '(未知)')}"]

        # Prefer new snapshot_text (DOM tree walk output) over old body_summary
        snap_text = page_state.get("snapshot_text", "")
        if snap_text:
            lines.append("页面快照:")
            lines.append(snap_text[:16000])
        else:
            # Fallback to old format for backward compatibility
            body = (page_state.get("body_summary") or "")[:400]
            if body:
                lines.append(f"正文摘要: {body}")

            elements = page_state.get("interactive_elements") or []
            if elements:
                lines.append("可交互元素（共 {} 个）:".format(len(elements)))
                for e in elements[:50]:
                    parts = [f"#{e.get('index','?')}", e.get("tag", "")]
                    if e.get("text"):
                        parts.append(f"text='{e['text'][:40]}'")
                    if e.get("aria_label"):
                        parts.append(f"aria='{e['aria_label'][:30]}'")
                    if e.get("href"):
                        parts.append(f"href={e['href'][:70]}")
                    if e.get("placeholder"):
                        parts.append(f"placeholder='{e['placeholder'][:30]}'")
                    lines.append("  " + " ".join(parts))
            else:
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
            # If this action produced an observe snapshot, summarize it inline
            snap = result.get("snapshot")
            if snap:
                els = snap.get("interactive_elements") or []
                lines.append(f"    观察到 {len(els)} 个可交互元素, URL={snap.get('url','')[:60]}")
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
                                         timeout=aiohttp.ClientTimeout(total=90)) as resp:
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
