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
from manual_agent.evaluator import StepLogger, ToolCallLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_candidate import ManualCandidateManager
from manual_agent.manual_executor import ManualRunConfig, ManualRunner, validate_manual_data
from manual_agent.manual_manager import ManualManager
from manual_agent.planner import Plan, Planner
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
    """Accumulates state across rounds of the agent loop."""

    task: str
    round: int = 0
    user_inputs: list[str] = field(default_factory=list)
    completed_manuals: list[str] = field(default_factory=list)
    page_url: str | None = None
    page_title: str | None = None
    results: list[dict[str, Any]] = field(default_factory=list)
    selectors_used: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)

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
    candidates_created: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    token_usage: dict[str, int] = field(default_factory=dict)
    status: str = "done"  # "done" | "blocked" | "failed"


# ── Agent Options ────────────────────────────────────────────────────────────

@dataclass
class AgentOptions:
    max_rounds: int = 10
    dry_run: bool = True
    explicit_publish: bool = False
    confirm_comment: bool = False
    confirm_social: bool = False
    headless: bool = False
    user_data_dir: str | Path = PROJECT_ROOT / ".browser-data" / "manual-agent"
    timeout_ms: int = 60000
    manual_dir: Path = PROJECT_ROOT / "manuals"
    logs_dir: Path = PROJECT_ROOT / "logs"
    screenshot_dir: Path = PROJECT_ROOT / "logs" / "screenshots"
    interaction: Interaction | None = None
    planner_model: str | None = None  # None → use env default or "gpt-4o"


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

        # Manuals
        self.manual_manager = ManualManager(self.options.manual_dir)
        self.candidate_manager = ManualCandidateManager(
            log_path=self.options.logs_dir / "manual_candidates.jsonl",
            status_path=self.options.logs_dir / "manual_candidate_status.json",
            manual_manager=self.manual_manager,
        )

        # Planner
        self.planner = Planner(model=self.options.planner_model)

        # Executor
        self.executor = Executor(
            browser=self.browser,
            manual_manager=self.manual_manager,
            candidate_manager=self.candidate_manager,
            step_log_path=self.options.logs_dir / "agent_steps.jsonl",
            screenshot_dir=self.options.screenshot_dir,
            timeout_ms=self.options.timeout_ms,
        )

        # Interaction
        self.interaction: Interaction = self.options.interaction or CliInteraction()

        # Logging
        self.tool_logger = ToolCallLogger(self.options.logs_dir / "tool_calls.jsonl")
        self.step_logger = StepLogger(self.options.logs_dir / "agent_steps.jsonl")

    async def close(self) -> None:
        await self.browser.close()

    async def run(self, task: str) -> AgentResult:
        import time
        start_time = time.time()
        ctx = AgentContext(task=task)
        self.logger.info(f"Agent starting: task={task[:120]}")

        while ctx.round < self.options.max_rounds:
            ctx.round += 1
            self.logger.info(f"Round {ctx.round}: planning for task: {task[:120]}")

            # ── 1. Plan ──────────────────────────────────────────────────
            try:
                page_state = None
                try:
                    if self.browser.page:
                        snapshot = await self.browser.observe(max_text_chars=1200, max_elements=80)
                        elements = snapshot.get("interactive_elements", [])
                        page_state = {
                            "url": snapshot.get("url", ""),
                            "title": snapshot.get("title", ""),
                            "body_summary": (snapshot.get("body_text") or "")[:500],
                            "interactive_elements": [
                                {
                                    "index": e.get("index"),
                                    "tag": e.get("tag"),
                                    "text": e.get("text", "")[:40],
                                    "href": e.get("href", "")[:100],
                                    "aria_label": e.get("aria_label", "")[:40],
                                }
                                for e in elements[:40]
                            ],
                        }
                except Exception:
                    pass  # Browser not yet started

                manual_catalog = self._build_manual_catalog()
                plan = await self.planner.plan(task, manual_catalog, ctx, page_state)
            except Exception as exc:
                self.logger.error(f"Planner failed: {exc}")
                ctx.record_error({"round": ctx.round, "phase": "plan", "error": str(exc)})
                return AgentResult(
                    success=False, rounds=ctx.round,
                    duration_seconds=time.time() - start_time,
                    errors=ctx.errors, status="failed",
                )

            # ── 2. Handle plan type ──────────────────────────────────────
            if plan.plan_type == "clarify":
                answer = await self.interaction.ask(plan.question or "请提供更多信息")
                if not answer:
                    # No callback provided — can't continue
                    ctx.record_error({
                        "round": ctx.round,
                        "phase": "clarify",
                        "error": f"Planner asked: {plan.question}",
                    })
                    self.logger.info(f"Clarify needed but no interaction callback: {plan.question}")
                    break
                ctx.add_user_input(answer)
                continue

            if plan.plan_type == "done":
                self.logger.info("Planner signals task complete.")
                break

            # ── 3. Execute ──────────────────────────────────────────────
            plan_success = True
            for step in plan.steps:
                result = await self.executor.execute(step, ctx, self.options)

                match result.status:
                    case StepStatus.OK:
                        ctx.record_result(result.metadata)
                        continue

                    case StepStatus.BLOCKED:
                        await self.interaction.pause(
                            result.message or "操作被拦截，请在浏览器中手动处理后继续",
                            result.screenshot_path,
                        )
                        plan_success = False
                        break  # → back to planner

                    case StepStatus.NEEDS_INPUT:
                        answer = await self.interaction.ask(
                            result.message or "请提供更多信息"
                        )
                        ctx.add_user_input(answer)
                        plan_success = False
                        break  # → back to planner

                    case StepStatus.FAILED:
                        self.logger.warning(f"Step failed: {result.message}")
                        ctx.record_error({
                            "round": ctx.round, "step": step,
                            "error": result.message,
                        })
                        plan_success = False
                        break  # → back to planner to re-plan

            # ── 4. Post-execution ────────────────────────────────────────
            if plan_success:
                # All steps succeeded
                if plan.plan_type == "tool_plan":
                    try:
                        c = await self._create_plan_candidate(plan, ctx)
                        if c:
                            self.logger.info(f"Candidate created: {c.candidate_id}")
                    except Exception as exc:
                        self.logger.warning(f"Failed to create candidate: {exc}")

                # Let Planner decide whether to continue
                pass

            # Check for stuck loop: if the same manual was re-planned and re-executed
            # without making progress, stop.
            if not plan_success and ctx.round >= 2:
                last_errs = [e for e in ctx.errors if e.get('round') == ctx.round]
                prev_errs = [e for e in ctx.errors if e.get('round') == ctx.round - 1]
                if last_errs and prev_errs:
                    last_msg = last_errs[-1].get('error', '')
                    prev_msg = prev_errs[-1].get('error', '')
                    if last_msg == prev_msg:
                        self.logger.info("Detected repeated error — stopping loop.")
                        break

            # Always continue to next round (unless max_rounds reached).
            # Planner will output plan_type="done" when truly finished,
            # or it will plan the next sub-task.

        await self.interaction.notify(
            "任务执行完毕。" if not ctx.errors else
            f"任务部分完成（{len(ctx.errors)} 个错误）。"
        )

        return AgentResult(
            success=len(ctx.errors) == 0,
            rounds=ctx.round,
            duration_seconds=time.time() - start_time,
            results=ctx.results,
            selectors_used=ctx.selectors_used,
            errors=ctx.errors,
            status="blocked" if ctx.errors else "done",
        )

    # ── helpers ──────────────────────────────────────────────────────────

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
