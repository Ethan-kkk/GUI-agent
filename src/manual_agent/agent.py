"""Agent — the main entry point for the Manual-Augmented Browser Agent.

Natural language in → multi-round plan/execute/interact loop → result.

The Agent owns the orchestration loop:
  Planner (1 LLM call per round) → Executor (deterministic step dispatch) → Interaction (pause/resume)
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.capabilities.base import CapabilityContext
from manual_agent.capabilities.registry import build_default_registry
from manual_agent.evaluator import StepLogger, ToolCallLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_candidate import ManualCandidateManager
from manual_agent.manual_executor import ManualRunConfig, ManualRunner, validate_manual_data
from manual_agent.manual_manager import ManualManager
from manual_agent.planner import Action, Planner
from manual_agent.executor import Executor, ExecutionResult, StepStatus

PROJECT_ROOT = Path(__file__).resolve().parents[2]


# ── Interaction ──────────────────────────────────────────────────────────────

class Interaction(Protocol):
    """Protocol for pausing execution and asking the user for input.

    Two built-in implementations: CliInteraction (terminal) and CallbackInteraction
    (programmatic). Pass your own callable to AgentOptions.interaction for custom UIs.
    """

    async def ask(self, question: str) -> str: ...

    async def pause(self, message: str, screenshot_path: Path | None = None) -> None: ...

    async def notify(self, message: str) -> None: ...


class CliInteraction:
    """Read user responses from stdin (blocks the event loop — acceptable for CLI use)."""

    async def ask(self, question: str) -> str:
        return input(f"\n[?] {question}\n> ").strip()

    async def pause(self, message: str, screenshot_path: Path | None = None) -> None:
        if screenshot_path:
            print(f"\n[screenshot] {screenshot_path}")
        input(f"\n[wait] {message}\n       Press Enter to continue...")

    async def notify(self, message: str) -> None:
        print(f"\n[*] {message}")


class CallbackInteraction:
    """Delegates to user-supplied async callables — useful for embedding in other apps."""

    def __init__(
        self,
        on_ask=None,
        on_pause=None,
        on_notify=None,
    ) -> None:
        self._on_ask = on_ask
        self._on_pause = on_pause
        self._on_notify = on_notify

    async def ask(self, question: str) -> str:
        import asyncio as _asyncio
        if self._on_ask is None:
            # Non-interactive fallback: return empty string
            return ""
        result = self._on_ask(question)
        if _asyncio.iscoroutine(result):
            return await result
        if _asyncio.isfuture(result):
            return await result
        return result

    async def pause(self, message: str, screenshot_path: Path | None = None) -> None:
        if self._on_pause is None:
            return
        result = self._on_pause(message, screenshot_path)
        if asyncio.iscoroutine(result):
            await result

    async def notify(self, message: str) -> None:
        if self._on_notify is None:
            return
        result = self._on_notify(message)
        if asyncio.iscoroutine(result):
            await result


# ── Agent Context ────────────────────────────────────────────────────────────

@dataclass
class AgentContext:
    """Accumulates state across rounds of the ReAct agent loop."""

    task: str
    round: int = 0
    user_inputs: list[str] = field(default_factory=list)
    completed_manuals: list[str] = field(default_factory=list)
    page_url: str | None = None
    page_title: str | None = None
    results: list[dict[str, Any]] = field(default_factory=list)
    selectors_used: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)  # ReAct action history
    last_snapshot: dict[str, Any] | None = None  # latest observe result

    def add_user_input(self, text: str) -> None:
        self.user_inputs.append(text)

    def record_result(self, step_result: dict[str, Any]) -> None:
        self.results.append(step_result)
        for sel in step_result.get("selectors_used", []):
            if sel not in self.selectors_used:
                self.selectors_used.append(sel)

    def record_error(self, error: dict[str, Any]) -> None:
        self.errors.append(error)


@dataclass
class AgentResult:
    success: bool
    rounds: int
    duration_seconds: float
    results: list[dict[str, Any]] = field(default_factory=list)
    selectors_used: list[str] = field(default_factory=list)
    candidates_created: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    token_usage: dict[str, int] = field(default_factory=dict)
    status: str = "done"  # "done" | "blocked" | "failed"
    mode: str = "react"  # "react" | "manual"


# ── Agent Options ────────────────────────────────────────────────────────────

@dataclass
class AgentOptions:
    max_rounds: int = 50
    dry_run: bool = True
    headless: bool = False
    user_data_dir: str | Path = PROJECT_ROOT / ".browser-data" / "manual-agent"
    timeout_ms: int = 60000
    manual_dir: Path = PROJECT_ROOT / "manuals"
    logs_dir: Path = PROJECT_ROOT / "logs"
    screenshot_dir: Path = PROJECT_ROOT / "logs" / "screenshots"
    interaction: Interaction | None = None
    planner_model: str | None = None  # None → use env default or "gpt-4o"
    no_manual: bool = False  # if True, ignore all manuals (pure ReAct, for ablation)
    auto_apply_manuals: bool = False  # if True, auto-apply distilled manuals
    enable_desktop: bool = False  # if True, create DesktopTool for native Windows apps
    keep_open: bool = False  # if True, don't close browser when task ends


# ── Agent ────────────────────────────────────────────────────────────────────

class Agent:
    """Natural-language browser agent.

    Usage:
        agent = Agent()
        result = await agent.run("在知乎搜索AI Agent并收藏第一篇文章")
    """

    def __init__(self, options: AgentOptions | None = None) -> None:
        self.options = options or AgentOptions()
        self.logger = setup_logger(__name__)

        # Browser
        self.browser = BrowserTool(
            BrowserToolConfig(
                headless=self.options.headless,
                user_data_dir=self.options.user_data_dir,
                default_timeout_ms=self.options.timeout_ms,
            )
        )

        # Desktop (optional)
        self.desktop: DesktopTool | None = None
        if self.options.enable_desktop:
            from manual_agent.desktop_tool import DesktopTool
            self.desktop = DesktopTool()

        # Manuals
        self.manual_manager = ManualManager(self.options.manual_dir)
        self.candidate_manager = ManualCandidateManager(
            log_path=self.options.logs_dir / "manual_candidates.jsonl",
            status_path=self.options.logs_dir / "manual_candidate_status.json",
            manual_manager=self.manual_manager,
        )

        # Planner
        self.planner = Planner(
            model=self.options.planner_model,
            desktop_enabled=self.options.enable_desktop,
        )

        # Executor — browser and desktop can coexist; browser is not opened
        # until needed (BrowserTool.start() is called lazily by the executor)
        self.executor = Executor(
            browser=self.browser,
            desktop=self.desktop,
            manual_manager=self.manual_manager,
            candidate_manager=self.candidate_manager,
            step_log_path=self.options.logs_dir / "agent_steps.jsonl",
            screenshot_dir=self.options.screenshot_dir,
            timeout_ms=self.options.timeout_ms,
        )

        # Task-level capabilities (domain implementations are registered here,
        # but selected/executed outside the generic ReAct prompt).
        self.capability_registry = build_default_registry(
            desktop_enabled=self.options.enable_desktop and not self.options.no_manual,
        )

        # Interaction
        self.interaction: Interaction = self.options.interaction or CliInteraction()

        # Logging
        self.tool_logger = ToolCallLogger(self.options.logs_dir / "tool_calls.jsonl")
        self.step_logger = StepLogger(self.options.logs_dir / "agent_steps.jsonl")

    async def close(self) -> None:
        await self.browser.close(keep_open=self.options.keep_open)
        if self.desktop is not None:
            try:
                self.desktop.close()
            except Exception:
                pass

    async def run(self, task: str) -> AgentResult:
        """ReAct main loop: plan one action → execute → feed result back → repeat."""
        import time
        start_time = time.time()
        ctx = AgentContext(task=task)
        self.logger.info(f"Agent starting (mode={'react-no-manual' if self.options.no_manual else 'react'}): task={task[:120]}")

        capability_result = await self._try_run_capability(task)
        if capability_result is not None:
            result_dict = capability_result.to_dict()
            await self.interaction.notify(
                "任务完成。" if capability_result.success else f"任务未完成：{capability_result.message}"
            )
            # Merge planner tokens (e.g. WPS DocumentSpec) with capability tokens
            # (e.g. Vision CUA). Capability path previously only reported planner
            # usage, so pure vision runs always showed Token: 0.
            total_tokens = dict(self.planner.token_usage or {})
            cap_tokens = getattr(capability_result, "token_usage", None) or {}
            if not cap_tokens and isinstance(capability_result.data, dict):
                cap_tokens = capability_result.data.get("token_usage") or {}
            for k in ("prompt", "completion", "total"):
                total_tokens[k] = int(total_tokens.get(k, 0) or 0) + int(
                    cap_tokens.get(k, 0) or 0
                )
            if not total_tokens.get("total"):
                total_tokens["total"] = int(total_tokens.get("prompt", 0) or 0) + int(
                    total_tokens.get("completion", 0) or 0
                )
            return AgentResult(
                success=capability_result.success,
                rounds=1,
                duration_seconds=time.time() - start_time,
                results=[result_dict],
                errors=capability_result.errors,
                token_usage=total_tokens,
                status=capability_result.status,
                mode=f"capability:{capability_result.capability_name}",
            )

        task_done = False
        exit_status = "failed"
        while ctx.round < self.options.max_rounds:
            ctx.round += 1
            self.logger.info(f"Round {ctx.round}")

            # ── 1. Build page state from latest snapshot ────────────────
            page_state = self._snapshot_to_page_state(ctx.last_snapshot)

            # ── 2. Build manual catalog (empty if --no-manual) ───────────
            manual_catalog = [] if self.options.no_manual else self._build_manual_catalog()

            # ── 3. Ask planner for ONE action ────────────────────────────
            try:
                action = await self.planner.plan(
                    task=task,
                    manual_catalog=manual_catalog,
                    trace=ctx.trace,
                    page_state=page_state,
                )
            except Exception as exc:
                self.logger.error(f"Planner crashed: {exc}")
                ctx.record_error({"round": ctx.round, "phase": "plan", "error": str(exc)})
                fb = self._fallback_first_action(task, manual_catalog)
                if fb and ctx.round == 1 and not ctx.trace:
                    self.logger.warning("Planner exception; using deterministic first action")
                    action = fb
                else:
                    exit_status = "failed"
                    break

            if (
                action.action_type == "clarify"
                and ctx.round == 1
                and not ctx.trace
                and action.question
                and ("规划器调用失败" in action.question or "LLM" in action.question)
            ):
                fb = self._fallback_first_action(task, manual_catalog)
                if fb:
                    self.logger.warning("LLM unavailable on round 1; using deterministic first action")
                    action = fb

            # ── 4. Handle terminal actions ───────────────────────────────
            if action.action_type == "done":
                self.logger.info(f"Planner signals done: {action.reasoning[:100]}")
                task_done = True
                exit_status = "done"
                break

            if action.action_type == "clarify":
                answer = await self.interaction.ask(action.question or "请提供更多信息")
                if not answer:
                    # Non-interactive / empty stdin: do not kill the run; let planner retry with task context
                    self.logger.info(
                        f"Clarify skipped (no user input): {action.question}"
                    )
                    ctx.trace.append({
                        "action": {
                            "action_type": "clarify",
                            "reasoning": action.reasoning,
                            "question": action.question,
                        },
                        "result": {
                            "status": "needs_input",
                            "answered": "",
                            "message": (
                                "用户未在终端回答。若原任务已允许你自拟内容（如「内容你定」「参考其他评论」），"
                                "请自行生成评论/正文并继续执行，不要再次 clarify。"
                            ),
                        },
                    })
                    continue
                ctx.add_user_input(answer)
                # Record the clarify action in trace so planner sees it answered
                ctx.trace.append({"action": {"action_type": "clarify", "reasoning": action.reasoning,
                                              "question": action.question},
                                  "result": {"status": "needs_input", "answered": answer}})
                continue

            # ── 5. Execute the action ────────────────────────────────────
            self.logger.info(f"Executing action: {action.action_type} "
                             f"({action.tool or action.manual_name})")
            result = await self.executor.execute_action(action, self.options)

            # Update last_snapshot if this action observed the page
            if result.get("snapshot"):
                ctx.last_snapshot = result["snapshot"]
                ctx.page_url = result["snapshot"].get("url")
                ctx.page_title = result["snapshot"].get("title")

            # Record selectors
            meta = result.get("metadata") or {}
            for sel in meta.get("selectors_used", []):
                if sel not in ctx.selectors_used:
                    ctx.selectors_used.append(sel)

            # Record in trace (this is the key: full info flows back to planner)
            ctx.trace.append({
                "action": {
                    "action_type": action.action_type,
                    "reasoning": action.reasoning,
                    "tool": action.tool,
                    "args": action.args,
                    "manual_name": action.manual_name,
                    "manual_args": action.manual_args,
                },
                "result": result,
            })

            # Handle non-ok results
            status = result.get("status")
            if status == "blocked":
                await self.interaction.pause(
                    result.get("message") or "操作被拦截，请在浏览器中手动处理后继续",
                    Path(result["screenshot_path"]) if result.get("screenshot_path") else None,
                )
                if ctx.trace:
                    ctx.trace[-1]["result"]["human_handled"] = True
                    ctx.trace[-1]["result"]["message"] = (
                        (result.get("message") or "已暂停等待人工处理")
                        + "。若你已在浏览器中完成登录/验证，请继续执行任务，不要重复 detect_blockers。"
                    )
            elif status == "needs_input":
                answer = await self.interaction.ask(result.get("question") or "请提供更多信息")
                if answer:
                    ctx.add_user_input(answer)
            elif status == "failed":
                err = result.get("error") or result.get("message") or ""
                ctx.record_error({"round": ctx.round, "action": action.action_type,
                                  "error": err})
                self.logger.warning(f"Action failed: {err[:120]}")

            # If a manual action succeeded, record it as completed
            if status == "ok" and action.action_type == "manual":
                ctx.completed_manuals.append(action.manual_name)

            if self._is_stuck(ctx):
                last = ctx.trace[-1] if ctx.trace else {}
                if last.get("action", {}).get("action_type") != "system":
                    self.logger.info(
                        "Detected repeated failures — injecting hint for planner (not stopping)."
                    )
                    ctx.trace.append({
                        "action": {"action_type": "system", "reasoning": "stuck guard"},
                        "result": {
                            "status": "hint",
                            "message": (
                                "系统提示：已连续多次失败或空转观察。请换策略："
                                "优先 browser_click_selector + 可交互列表的 [data-sr-id] 或 :not([disabled])；"
                                "用 intent=like|favorite 或 class_contains 点图标按钮；"
                                "不要连续 observe；不要去掉 URL 查询参数重开当前页。"
                            ),
                        },
                    })

        candidates: list[dict[str, Any]] = []
        # ── Post-loop: maybe create candidate from successful ReAct run ──
        if task_done and self.options.no_manual is False:
            try:
                c = await self._maybe_create_candidate(task, ctx)
                if c:
                    candidates.append({
                        "candidate_id": c.candidate_id,
                        "target_manual": c.target_manual,
                        "summary": c.summary,
                        "status": c.status,
                    })
                    self.logger.info(f"Candidate created: {c.candidate_id}")
                    # Auto-apply if enabled and target manual doesn't exist yet
                    if self.options.auto_apply_manuals and c.status == "pending":
                        target = c.target_manual
                        manual_path = self.options.manual_dir / f"{target}.yaml"
                        if not manual_path.exists():
                            try:
                                self.candidate_manager.apply(c.candidate_id)
                                self.logger.info(f"Auto-applied: {target}")
                            except Exception as exc:
                                self.logger.warning(f"Auto-apply failed: {exc}")
            except Exception as exc:
                self.logger.warning(f"Failed to create candidate: {exc}")

        if task_done:
            exit_status = "done"
        elif ctx.round >= self.options.max_rounds:
            exit_status = "max_rounds"

        # ── Vision fallback: if ReAct failed, try VisionAgent as last resort ──
        if not task_done and self._should_try_vision_fallback(ctx):
            self.logger.info("ReAct failed — attempting vision fallback")
            vision_result = await self._try_vision_fallback(task, ctx)
            if vision_result is not None:
                success = vision_result.get("ok", False)
                # Merge vision tokens into planner totals
                v_tokens = vision_result.get("token_usage", {})
                total_tokens = dict(self.planner.token_usage)
                for k in ("prompt", "completion", "total"):
                    total_tokens[k] = total_tokens.get(k, 0) + v_tokens.get(k, 0)
                return AgentResult(
                    success=success,
                    rounds=ctx.round,
                    duration_seconds=time.time() - start_time,
                    results=[vision_result],
                    errors=ctx.errors,
                    token_usage=total_tokens,
                    status="done" if success else "failed",
                    mode="fallback:vision",
                )

        await self.interaction.notify(
            "任务完成。" if task_done else
            f"任务未完成（{len(ctx.errors)} 个错误，已达最大轮数或中断）。"
        )

        return AgentResult(
            success=task_done,
            rounds=ctx.round,
            duration_seconds=time.time() - start_time,
            results=ctx.results,
            selectors_used=ctx.selectors_used,
            candidates_created=candidates,
            errors=ctx.errors,
            token_usage=dict(self.planner.token_usage),
            status=exit_status,
            mode="react" if not self.options.no_manual else "react-no-manual",
        )

    async def _try_run_capability(self, task: str):
        """Run a task-level capability when one confidently matches the task."""
        if self.options.no_manual:
            return None
        capability_context = CapabilityContext(
            task=task,
            project_root=PROJECT_ROOT,
            options=self.options,
            planner=self.planner,
            manual_manager=self.manual_manager,
            desktop=self.desktop,
            browser=self.browser,
            logs_dir=self.options.logs_dir,
            screenshot_dir=self.options.screenshot_dir,
        )
        selected = self.capability_registry.select(task, capability_context)
        if selected is None:
            return None
        capability, match = selected
        self.logger.info(
            "Selected capability %s score=%.2f reason=%s",
            match.capability_name,
            match.score,
            match.reason,
        )
        return await capability.run(capability_context)

    def _snapshot_to_page_state(self, snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
        """Convert a raw observe snapshot into the compact page_state for the planner."""
        if not snapshot:
            return None
        elements = snapshot.get("interactive_elements") or []
        modals = snapshot.get("modals") or []
        return {
            "url": snapshot.get("url", ""),
            "title": snapshot.get("title", ""),
            "snapshot_text": snapshot.get("snapshot_text", ""),
            "body_summary": (snapshot.get("body_text") or "")[:400],
            "modals": modals[:3],  # include dialog text so planner sees popups
            "interactive_elements": [
                {
                    "index": e.get("index"),
                    "tag": e.get("tag"),
                    "text": (e.get("text") or "")[:40],
                    "href": (e.get("href") or "")[:100],
                    "aria_label": (e.get("aria_label") or "")[:40],
                    "placeholder": (e.get("placeholder") or "")[:30],
                    "class_hint": (e.get("class_hint") or "")[:60],
                    "y_band": e.get("y_band"),
                }
                for e in elements[:80]
            ],
        }

    def _is_stuck(self, ctx: AgentContext) -> bool:
        """Heuristic: repeated identical errors (observe-only no longer stops the run)."""
        errs = [e.get("error", "") for e in ctx.errors[-3:]]
        if len(errs) == 3 and errs[0] and errs[0] == errs[1] == errs[2]:
            return True
        recent = ctx.trace[-4:]
        if len(recent) >= 4:
            obs = sum(
                1 for t in recent
                if t.get("action", {}).get("action_type") == "observe"
            )
            if obs >= 4:
                self.logger.info("Stuck heuristic: 4+ observe in last 4 trace entries")
                return True
        return False

    async def _maybe_create_candidate(self, task: str, ctx: AgentContext):
        """If the ReAct run used tool actions (not just manuals), propose a new manual.

        Lets the LLM decide granularity: which sub-sequences are reusable units.
        """
        # Only create candidate if we used tool actions (manual actions are already known)
        tool_actions = [t for t in ctx.trace
                        if t.get("action", {}).get("action_type") == "tool"
                        and t.get("result", {}).get("status") == "ok"]
        if not tool_actions:
            return None

        # Ask planner to distill the tool sequence into reusable manual units
        # (this is a separate, lighter LLM call — reuse the same planner instance)
        try:
            manual_data = await self._distill_manual_from_trace(task, ctx, tool_actions)
        except Exception as exc:
            self.logger.warning(f"Distill failed: {exc}")
            return None
        if not manual_data:
            return None

        return self.candidate_manager.create(
            target_manual=manual_data.get("name", "auto/generated"),
            summary=f"从任务「{task[:60]}」沉淀：{manual_data.get('description','')[:80]}",
            proposed_patch={
                "operation": "create_manual",
                "manual_name": manual_data.get("name", "auto/generated"),
                "manual_data": manual_data,
            },
            evidence={"task": task, "trace_len": len(ctx.trace)},
            confidence=0.5,
            fingerprint=f"distill:{manual_data.get('name','auto')}:{task[:40]}",
        )

    async def _distill_manual_from_trace(self, task: str, ctx: AgentContext,
                                   tool_actions: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Ask the LLM to extract a reusable manual from the successful tool sequence.

        The LLM decides granularity — what's a reusable unit vs task-specific chaff.
        """
        # Build a compact description of the tool sequence
        seq_lines = []
        for i, t in enumerate(tool_actions, 1):
            a = t["action"]
            seq_lines.append(f"{i}. {a.get('tool','')} args={a.get('args',{})}")
        seq_text = "\n".join(seq_lines)

        prompt = f"""你刚成功完成了一个浏览器任务。请把其中一个可复用的原子意图沉淀成操作手册。

任务: {task}

成功执行的工具序列:
{seq_text}

规则：
1. **一个手册只包含一个意图**：搜索、点赞、收藏、评论、发布，五选一。不要把多个意图打包。
2. **只提取最后一个意图**：前面的步骤（如搜索→打开文章）是铺垫，后面的步骤（如点赞/评论）才是要沉淀的动作。
3. name 格式：`站点/动作`，如 `xiaohongshu/search`、`bilibili/like`、`zhihu/comment`。
4. steps 只包含实现这一个意图的步骤。如果需要先滚动到特定位置再操作，滚动也算步骤。
5. args 用 `{{"参数名": true}}` 表示该步骤引用参数；固定值直接写。

输出 JSON：
{{"name": "site/action",
  "description": "一句话说明这个手册的意图",
  "args_schema": {{"参数名": {{"type": "string", "required": true/false, "description": "..."}}}},
  "steps": [{{"name": "step名", "tool": "browser_xxx", "args": {{...}}}}]}}

只输出 JSON。如果没有可复用价值，输出 {{"skip": true}}。"""

        try:
            raw = await self.planner._call_llm("你是一个操作手册沉淀助手。", prompt)
            import json as _json, re
            text = raw.strip()
            if text.startswith("```"):
                text = "\n".join(text.split("\n")[1:])
                if text.rstrip().endswith("```"):
                    text = text.rstrip()[:-3]
            text = re.sub(r',\s*([}\]])', r'\1', text)
            try:
                data = _json.loads(text)
            except _json.JSONDecodeError:
                s, e = text.find("{"), text.rfind("}")
                if s >= 0 and e > s:
                    data = _json.loads(text[s:e+1])
                else:
                    return None
            if not data or data.get("skip"):
                return None
            return data
        except Exception as exc:
            self.logger.warning(f"Distill LLM call failed: {exc}")
            return None

    # ── helpers ──────────────────────────────────────────────────────────

    def _fallback_first_action(
        self, task: str, manual_catalog: list[dict[str, Any]]
    ) -> Action | None:
        """When LLM fails on round 1, start with a manual or observe (no site-specific code)."""
        import re

        if manual_catalog and ("搜索" in task or "search" in task.lower()):
            keyword = ""
            m = re.search(r"搜索\s*([^，。；\s]+)", task)
            if m:
                keyword = m.group(1).strip("「」\"'（）()")
            chosen = None
            for entry in manual_catalog:
                mid = entry.get("manual_name", "")
                desc = entry.get("description", "")
                if "search" in mid.lower() or "搜索" in desc:
                    if "video" in mid.lower() and ("图文" in task or "文章" in task):
                        continue
                    if "video" not in mid.lower() or "视频" in task:
                        chosen = mid
                        if "notes" in mid.lower() or "图文" in desc:
                            break
            if not chosen:
                for entry in manual_catalog:
                    mid = entry.get("manual_name", "")
                    if "search" in mid.lower():
                        chosen = mid
                        break
            if chosen and keyword:
                return Action(
                    action_type="manual",
                    reasoning="planner fallback: search manual",
                    manual_name=chosen,
                    manual_args={"keyword": keyword},
                )
        return Action(
            action_type="observe",
            reasoning="planner fallback: observe current page",
            tool="browser_observe",
            args={},
        )

    # ── Vision fallback (ReAct failed → try VisionAgent) ──────────────────

    UIA_FAILURE_PATTERNS = (
        "control not found", "无法定位", "no matching",
        "empty tree", "Timeout",
        "not found", "unable to locate", "找不到",
    )

    def _should_try_vision_fallback(self, ctx: AgentContext) -> bool:
        """Return True if ReAct failed and errors suggest desktop/UIA is unusable."""
        # Only fallback if we have desktop enabled (i.e. a desktop task) or
        # the task mentions apps that could benefit from visual fallback
        if len(ctx.errors) < 3:
            return False
        recent = ctx.errors[-6:]
        matches = 0
        for e in recent:
            msg = str(e.get("error", "")).lower()
            if any(pattern.lower() in msg for pattern in self.UIA_FAILURE_PATTERNS):
                matches += 1
        return matches >= 3

    async def _try_vision_fallback(self, task: str, ctx: AgentContext) -> dict[str, Any] | None:
        """Attempt to complete the task via VisionTool as a last resort."""
        import asyncio
        from manual_agent.vision_tool import VisionTool

        # Build context-aware task: what did we already do?
        completed = [
            f"{t['action'].get('manual_name') or t['action'].get('tool', '?')} → {t['result'].get('status', '?')}"
            for t in ctx.trace[-6:]
            if t.get("result", {}).get("status") == "ok"
        ]
        if completed:
            prefix = "此前已完成的步骤: " + "; ".join(completed) + "。现在需要用视觉方式(看截图操作)继续完成剩余任务: "
        else:
            prefix = "请用视觉方式(看截图操作)完成以下任务: "

        vision_task = prefix + task

        self.logger.info(f"Vision fallback task: {vision_task[:200]}")
        await self.interaction.notify("ReAct 失败，尝试用视觉 Agent 兜底...")

        try:
            result = await asyncio.to_thread(
                lambda: VisionTool().run(task=vision_task, max_steps=30)
            )
            ok = result.get("ok", False)
            self.logger.info(
                f"Vision fallback: {'OK' if ok else 'FAILED'}: "
                f"{len(result.get('steps', []))} steps, "
                f"reason={result.get('done_reason', '?')}"
            )
            return result
        except Exception as exc:
            self.logger.error(f"Vision fallback crashed: {exc}")
            return None

    def _build_manual_catalog(self) -> list[dict[str, Any]]:
        catalog: list[dict[str, Any]] = []
        for manual_path in self.manual_manager.list_manuals():
            try:
                manual = self.manual_manager.read_manual(manual_path)
                try:
                    rel = manual_path.relative_to(self.manual_manager.manual_dir)
                    manual_name = str(rel.with_suffix("")).replace("\\", "/")
                except ValueError:
                    manual_name = str(manual_path)

                args_schema = manual.get("args_schema", {})
                args_summary = ", ".join(
                    f"{k}({'必填' if v.get('required') else '选填'})"
                    for k, v in args_schema.items()
                ) if args_schema else "无"

                catalog.append({
                    "manual_name": manual_name,
                    "display_name": f"{manual_name} (任务: {manual.get('task_name','')})",
                    "description": manual.get("description", ""),
                    "args_schema": args_schema,
                    "args_summary": args_summary,
                })
            except Exception as exc:
                self.logger.warning(f"Skipping {manual_path}: {exc}")
        return catalog

    async def _create_plan_candidate(
        self, plan: Plan, ctx: AgentContext
    ) -> Any:
        """Convert a successful LLM-generated tool plan into a manual candidate."""
        manual_name = plan.suggested_manual_name
        if not manual_name:
            return None

        manual_data = {
            "task_name": manual_name.replace("/", "_"),
            "description": f"Auto-generated manual from task: {ctx.task[:100]}",
            "args_schema": {},
            "steps": [
                {
                    "name": f"step_{i}",
                    "tool": s.get("tool", ""),
                    **{k: v for k, v in s.items() if k not in ("tool",)},
                }
                for i, s in enumerate(plan.steps)
            ],
            "auto_generated": True,
        }

        return self.candidate_manager.create(
            target_manual=manual_name,
            summary=f"LLM生成的手册：{ctx.task[:80]}",
            proposed_patch={
                "operation": "create_manual",
                "manual_name": manual_name,
                "manual_data": manual_data,
            },
            evidence={
                "task": ctx.task,
                "selectors_used": ctx.selectors_used,
                "results": ctx.results,
            },
            confidence=0.5,
            fingerprint=f"llm_plan:{manual_name}",
        )
