"""Planner — one LLM call per Agent round.

Translates natural-language tasks into structured Plans:
  plan_type=manual   → matched existing manuals → Executor runs manual_run
  plan_type=tool_plan → no manual matched → Executor runs raw browser tools
  plan_type=clarify   → need more info from user
  plan_type=done      → task is finished (or cannot be completed)

Design:
  - Exactly ONE LLM call per plan(). No loops, no tool-calling recursion.
  - Manual catalog is passed as text in the system prompt — no vector search needed.
  - LLM provider is pluggable (OpenAI-compatible API).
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
    pass  # python-dotenv not installed — rely on real env vars

from manual_agent.logger import setup_logger


# ── Data types ───────────────────────────────────────────────────────────────

@dataclass
class Plan:
    plan_type: str  # "manual" | "tool_plan" | "clarify" | "done"
    steps: list[dict[str, Any]] = field(default_factory=list)
    question: str | None = None       # for clarify
    reasoning: str = ""
    suggested_manual_name: str | None = None  # for tool_plan → candidate creation


# ── Prompts ──────────────────────────────────────────────────────────────────

SYSTEM_PROMPT_TEMPLATE = """你是一个浏览器自动化 Agent 的规划器。你的任务是：根据用户的自然语言需求，选择最合适的执行方案。

## 核心原则

1. **观察 → 行动 → 验证**：打开新页面或执行关键操作后，先 browser_observe 查看当前页面状态，再决定下一步。
2. **不确定时先观察**：如果你不知道当前页面长什么样、有哪些元素，加一步 browser_observe。
3. **优先匹配手册**：如果用户任务能匹配上面任一操作手册，直接选择它（plan_type="manual"）。多个手册可以组合。
4. **无手册时用通用工具**：如果没有匹配的手册，判断是否能用通用浏览器工具完成任务。如果可以，输出 plan_type="tool_plan"。
5. **每次只规划当前能确定的步骤**：如果当前页面有登录/验证码/反爬，优先处理这些阻塞。
6. **信息不够时反问**：如果任务描述不完整（如"发文章"但没说什么内容），输出 plan_type="clarify"。
7. **任务完成时**：当前步骤已全部完成，输出 plan_type="done"。
8. **manual_name 精确匹配**：manual 类型的 step 中，manual_name 必须使用上面"可用操作手册"中列出的 id 值。

## 可用操作手册

每个手册的"manual_name"是调用时要用的标识符。

{manual_catalog}

## 通用浏览器工具（当没有匹配的手册时可用）

- browser_open_url(url: str) → 打开网页
- browser_observe() → 获取当前页面摘要（URL、标题、可交互元素列表，每个元素包含 index/tag/text/href/aria_label 等字段）
- browser_click_text(text: str, exact: bool = False) → 按可见文本点击元素。**注意：这个方法会匹配文本而非链接元素，遇到浮层遮挡会失败。对于搜索结果页的链接，请用 browser_click_selector 并指定 href 属性选择器**
- browser_click_selector(selector: str) → 按 CSS selector 点击元素。**这是打开链接的首选方法**。对于搜索结果页的文章链接，使用 a[href*="/p/"] 或 a[href*="特定的URL片段"]，不要用 browser_click_text。
- browser_fill_selector(selector: str, value: str) → 填写输入框
- browser_press(key: str) → 发送键盘按键（如 "Enter"、"Escape"）
- browser_wait_for_selector(selector: str) → 等待元素出现
- browser_get_element_state(selector: str) → 读取元素状态
- browser_screenshot() → 截屏
- browser_detect_blockers() → 检测页面是否有登录/验证码/反爬

## 规划规则

1. **优先匹配手册**：如果用户任务能匹配上面任一操作手册，直接选择它（plan_type="manual"）。多个手册可以组合。
2. **无手册时用通用工具**：如果没有匹配的手册，判断是否能用上述通用浏览器工具完成任务。如果可以，输出 plan_type="tool_plan"，给出**真实有效的** CSS selector 和步骤。
   - **selector 必须从当前页面状态的 interactive_elements 中选取，不能自己编造。** 每个 tool step 的 selector 参数必须是一个有效的 CSS selector（如 `a[href*="/p/"]`），不能是中文描述。
   - 如果当前的"当前页面状态"中没有足够数据来确定 selector，必须先加一步 browser_observe。
3. **每次只规划当前能确定的步骤**：如果当前页面有登录/验证码/反爬，优先处理这些阻塞。
4. **信息不够时反问**：如果任务描述不完整（如"发文章"但没说什么内容），输出 plan_type="clarify"。
5. **任务完成时**：当前步骤已全部完成，输出 plan_type="done"。
6. **manual_name 精确匹配**：在 manual 类型的 step 中，manual_name 字段必须使用上面"可用操作手册"中列出的 id 值，不得自己编造。例如上面列出 id: zhihu/search，则 manual_name 必须是 "zhihu/search"。

## 当前页面状态

{page_state}

## 对话上下文

{context}

## 输出格式

必须输出严格的 JSON，不要包含任何其他文字：

```json
{{
  "plan_type": "manual",
  "reasoning": "简要说明选择逻辑",
  "steps": [
    {{
      "type": "manual",
      "manual_name": "zhihu/search",
      "dry_run": true,
      "args": {{"keyword": "AI Agent"}}
    }},
    {{
      "type": "manual",
      "manual_name": "zhihu/article_actions",
      "dry_run": true,
      "args": {{"ensure_favorite": true, "favorite_desired_state": "favorite_active"}}
    }}
  ]
}}
```

对于 tool_plan：
```json
{{
  "plan_type": "tool_plan",
  "reasoning": "没有匹配的手册，使用通用浏览器工具",
  "suggested_manual_name": "github/create_repo",
  "steps": [
    {{
      "type": "tool",
      "tool": "browser_open_url",
      "args": {{"url": "https://github.com/new"}}
    }}
  ]
}}
```

对于 clarify：
```json
{{
  "plan_type": "clarify",
  "question": "请问文章标题和正文内容是什么？"
}}
```

对于 done：
```json
{{
  "plan_type": "done",
  "reasoning": "所有步骤已完成"
}}
```"""


# ── Planner ──────────────────────────────────────────────────────────────────

class Planner:
    """One-shot LLM planner. One call = one plan."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("MANUAL_AGENT_MODEL", "gpt-4o")
        self.api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or ""
        self.base_url = os.environ.get("MANUAL_AGENT_BASE_URL") or os.environ.get("OPENAI_BASE_URL", "")
        self.logger = setup_logger(__name__)

    async def plan(
        self,
        task: str,
        manual_catalog: list[dict[str, Any]],
        context: Any = None,  # AgentContext
        page_state: dict[str, Any] | None = None,
    ) -> Plan:
        """Generate a plan for the given task.

        Args:
            task: The user's natural-language request.
            manual_catalog: List of {name, manual_path, description, args_schema} dicts.
            context: AgentContext with accumulated round state.
            page_state: {url, title, body_summary} or None if browser not yet started.
        """
        # Build manual catalog text
        catalog_lines: list[str] = []
        for m in manual_catalog:
            catalog_lines.append(
                f"- {m.get('display_name', '')}\n   id: {m.get('manual_name','')}\n   {m.get('description','')}\n   参数: {m.get('args_summary','无')}"
            )
        catalog_text = "\n".join(catalog_lines) if catalog_lines else "（暂无可用手册）"

        # Build context
        context_lines: list[str] = []
        if context is not None:
            context_lines.append(f"当前轮次: 第{context.round}轮")
            if context.completed_manuals:
                context_lines.append(f"已完成的手册: {', '.join(context.completed_manuals)}")
            if context.user_inputs:
                context_lines.append(f"用户额外输入: {'; '.join(context.user_inputs)}")
            if context.selectors_used:
                context_lines.append(f"使用的 selector: {', '.join(context.selectors_used[-10:])}")
            if context.errors:
                recent = context.errors[-3:]
                context_lines.append(f"最近的错误: {'; '.join(e.get('error','')[:80] for e in recent)}")
        context_text = "\n".join(context_lines) if context_lines else "（初始状态）"

        # Build page state
        if page_state:
            ps_lines = [
                f"URL: {page_state.get('url', '(unknown)')}",
                f"标题: {page_state.get('title', '(unknown)')}",
                f"页面摘要: {page_state.get('body_summary', '')[:300]}",
            ]
            page_text = "\n".join(ps_lines)
        else:
            page_text = "（浏览器尚未启动，第一步需要打开网页）"

        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            manual_catalog=catalog_text,
            page_state=page_text,
            context=context_text,
        )

        user_message = f"用户任务: {task}"

        # Call LLM
        try:
            raw = await self._call_llm(system_prompt, user_message)
            self.logger.info(f"LLM raw response length: {len(raw)}, first 500 chars: {raw[:500]}")
            plan = self._parse_response(raw)
            self.logger.info(f"Plan: type={plan.plan_type}, steps={len(plan.steps)}, reason={plan.reasoning[:100]}")
            return plan
        except Exception as exc:
            self.logger.error(f"LLM planner failed: {exc}, falling back to clarify")
            return Plan(
                plan_type="clarify",
                question=f"规划器遇到问题（{exc}）。请告诉我具体要做什么？",
            )

    async def _call_llm(self, system_prompt: str, user_message: str) -> str:
        """Call an OpenAI-compatible chat completion endpoint.

        Override this method or inject a different provider by setting:
        - OPENAI_API_KEY (or ANTHROPIC_API_KEY for Anthropic)
        - MANUAL_AGENT_BASE_URL (or OPENAI_BASE_URL)
        - MANUAL_AGENT_MODEL
        """
        # Try Anthropic first if API key is set (uses the same pattern)
        if self.api_key and "anthropic" in self.base_url.lower():
            return await self._call_anthropic(system_prompt, user_message)

        # Default: OpenAI-compatible
        import aiohttp

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": 0.1,
            "max_tokens": 4096,
        }
        # DeepSeek reasoning models: use low reasoning effort to make room for content
        if "deepseek" in self.model.lower() and ("r1" in self.model.lower() or "v4" in self.model.lower()):
            payload["reasoning_effort"] = "low"

        url = self.base_url.rstrip("/") + "/v1/chat/completions" if self.base_url else "https://api.openai.com/v1/chat/completions"

        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"LLM API error {resp.status}: {body[:500]}")
                data = await resp.json()
                content = data["choices"][0]["message"]["content"]
                reasoning = data["choices"][0]["message"].get("reasoning_content", "")
                if not content and reasoning:
                    content = self._extract_json_from_reasoning(reasoning)
                    if not content:
                        raise RuntimeError(
                            "DeepSeek response: empty content (reasoning consumed all tokens). "
                            "Try a shorter prompt or increase max_tokens."
                        )
                if not content:
                    raise RuntimeError(
                        f"Empty content from LLM. Full response: "
                        f"{json.dumps(data, ensure_ascii=False)[:800]}"
                    )
                return content

    async def _call_anthropic(self, system_prompt: str, user_message: str) -> str:
        """Call Anthropic Messages API."""
        import aiohttp

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }

        payload = {
            "model": self.model.replace("gpt-4o", "claude-sonnet-4-20250514"),
            "max_tokens": 2000,
            "temperature": 0.1,
            "system": system_prompt,
            "messages": [
                {"role": "user", "content": user_message},
            ],
        }

        url = self.base_url.rstrip("/") + "/v1/messages" if self.base_url else "https://api.anthropic.com/v1/messages"

        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Anthropic API error {resp.status}: {body[:500]}")
                data = await resp.json()
                return data["content"][0]["text"]

    def _parse_response(self, raw: str) -> Plan:
        """Extract JSON from LLM response (may be wrapped in markdown fences)."""
        text = raw.strip()

        # Strip ```json ... ``` fences
        if text.startswith("```"):
            lines = text.split("\n")
            # Remove first line (```json or ```) and last line (```)
            text = "\n".join(lines[1:])
            if text.rstrip().endswith("```"):
                text = text.rstrip()[:-3]

        # Strip trailing commas before ] or } (DeepSeek sometimes adds these)
        import re
        text = re.sub(r',\s*([}\]])', r'\1', text)

        # Try to find JSON in the response
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Try to find { ... } in the text
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                try:
                    data = json.loads(text[start:end + 1])
                except json.JSONDecodeError as e2:
                    raise ValueError(
                        f"Could not parse JSON from LLM response. "
                        f"Raw (first 200): {raw[:200]}\n"
                        f"Extracted (first 200): {text[start:end+1][:200]}"
                    ) from e2
            else:
                raise ValueError(f"Could not parse JSON from LLM response: {raw[:300]}")

        plan_type = data.get("plan_type", "clarify")
        if plan_type not in ("manual", "tool_plan", "clarify", "done"):
            plan_type = "clarify"

        steps = data.get("steps", [])

        # Normalize steps
        normalized: list[dict[str, Any]] = []
        for s in steps:
            step_type = s.get("type", "tool")
            if step_type == "manual":
                normalized.append({
                    "type": "manual",
                    "manual_name": s.get("manual_name", ""),
                    "dry_run": s.get("dry_run", True),
                    "args": s.get("args", {}),
                })
            elif step_type == "tool":
                normalized.append({
                    "type": "tool",
                    "tool": s.get("tool", ""),
                    "args": s.get("args", {}),
                })

        return Plan(
            plan_type=plan_type,
            steps=normalized,
            question=data.get("question"),
            reasoning=data.get("reasoning", ""),
            suggested_manual_name=data.get("suggested_manual_name"),
        )

    def _extract_json_from_reasoning(self, reasoning: str) -> str:
        """DeepSeek R1-style models sometimes put the plan in reasoning_content.

        Try to find a JSON block in the reasoning text and return just the JSON.
        """
        import re
        # Try ```json ... ``` first
        m = re.search(r'```(?:json)?\s*\n?(.*?)```', reasoning, re.DOTALL)
        if m:
            return m.group(1).strip()
        # Try to find { ... } in the text (last complete JSON object)
        start = reasoning.rfind('{')
        end = reasoning.rfind('}')
        if start >= 0 and end > start:
            candidate = reasoning[start:end + 1]
            try:
                json.loads(candidate)
                return candidate
            except json.JSONDecodeError:
                pass
        # Return empty — caller will handle
        return ""
