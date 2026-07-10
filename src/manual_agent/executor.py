"""Executor — deterministic step dispatcher for the Agent.

Takes a plan step (from Planner) and runs it. Does NOT call the LLM.
Two step types:
  type="manual" → manual_run → ManualRunner → BrowserTool
  type="tool"   → directly calls BrowserTool primitive

Returns ExecutionResult with a StepStatus enum that the Agent loop uses to decide:
  OK       → continue to next step
  BLOCKED  → pause, wait for human, then re-plan
  NEEDS_INPUT → ask user a question, then re-plan
  FAILED   → record error, re-plan
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from manual_agent.browser_tool import BrowserTool
from manual_agent.evaluator import StepLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_executor import ManualRunConfig, ManualRunner
from manual_agent.manual_manager import ManualManager


OBSERVE_MAX_TEXT_CHARS = 6000
OBSERVE_MAX_ELEMENTS = 120
GET_ELEMENT_STATE_TIMEOUT_MS = 5000


# ── Status ───────────────────────────────────────────────────────────────────

class StepStatus(Enum):
    OK = "ok"
    BLOCKED = "blocked"          # login, captcha, anti-bot — needs human
    NEEDS_INPUT = "needs_input"  # task missing info — needs user clarification
    FAILED = "failed"            # technical error (selector not found, timeout, etc.)


# ── Result ───────────────────────────────────────────────────────────────────

@dataclass
class ExecutionResult:
    status: StepStatus
    message: str = ""
    screenshot_path: Path | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    selectors_used: list[str] = field(default_factory=list)
    candidate_created: str | None = None  # candidate_id if a fallback was promoted


# ── Executor ─────────────────────────────────────────────────────────────────

class Executor:
    """Execute plan steps deterministically. No LLM in the loop."""

    def __init__(
        self,
        browser: BrowserTool,
        manual_manager: ManualManager,
        candidate_manager: Any = None,
        step_log_path: Path | None = None,
        screenshot_dir: Path | None = None,
        timeout_ms: int = 60000,
    ) -> None:
        self.browser = browser
        self.manual_manager = manual_manager
        self.candidate_manager = candidate_manager
        self.step_logger = StepLogger(step_log_path or Path("logs/agent_steps.jsonl"))
        self.screenshot_dir = screenshot_dir or Path("logs/screenshots")
        self.timeout_ms = timeout_ms
        self.logger = setup_logger(__name__)
        self._last_page_url: str | None = None

    async def execute(
        self,
        step: dict[str, Any],
        context: Any = None,  # AgentContext
        options: Any = None,  # AgentOptions
    ) -> ExecutionResult:
        """Execute a single plan step (legacy batch-step interface)."""
        step_type = step.get("type", "tool")
        step_name = step.get("manual_name") or step.get("tool", "unknown")
        self.logger.info(f"Executing step: {step_name} (type={step_type})")

        try:
            if step_type == "manual":
                return await self._execute_manual(step, context, options)
            elif step_type == "tool":
                return await self._execute_tool(step, context, options)
            else:
                return ExecutionResult(
                    status=StepStatus.FAILED,
                    message=f"Unknown step type: {step_type}",
                )
        except Exception as exc:
            self.logger.error(f"Step '{step_name}' failed with exception: {exc}")
            screenshot_path = await self._take_failure_screenshot(step_name)
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=str(exc),
                screenshot_path=screenshot_path,
            )

    async def execute_action(
        self,
        action: Any,  # planner.Action
        options: Any = None,
    ) -> dict[str, Any]:
        """Execute ONE ReAct action and return a result dict for the trace.

        For tool and manual actions, automatically observes the page afterward
        so the planner always has fresh page state information.

        Returns:
            {status: "ok"|"blocked"|"needs_input"|"failed",
             error: str, snapshot: {...}|None, metadata: {...}}
        """
        atype = action.action_type
        try:
            if atype == "observe":
                await self.browser.start()
                snap = await self.browser.observe(
                    max_text_chars=OBSERVE_MAX_TEXT_CHARS,
                    max_elements=OBSERVE_MAX_ELEMENTS,
                )
                return {"status": "ok", "snapshot": snap}

            if atype == "tool":
                # In dry_run mode, skip tools that have side effects
                SIDE_EFFECT_TOOLS = {
                    "browser_click_selector",
                    "browser_click_text",
                    "browser_click_text_ref",
                    "browser_fill_selector",
                    "browser_fill_text_ref",
                    "browser_press",
                }
                is_dry = getattr(options, "dry_run", False) if options else False
                if is_dry and action.tool in SIDE_EFFECT_TOOLS:
                    self.logger.info(f"dry_run: would execute {action.tool} args={action.args}")
                    return {
                        "status": "dry_run_skipped",
                        "tool": action.tool,
                        "args": action.args,
                        "message": f"[dry_run] 跳过有副作用的工具 {action.tool}",
                    }

                step = {"type": "tool", "tool": action.tool, "args": action.args}
                result = await self.execute(step, None, options)
                trace = self._result_to_trace(result)
                # Auto-observe after side-effect tools so planner sees fresh state
                if action.tool in ("browser_open_url", "browser_click_selector",
                                   "browser_click_text", "browser_click_text_ref",
                                   "browser_press", "browser_fill_selector",
                                   "browser_fill_text_ref"):
                    import asyncio
                    await asyncio.sleep(0.3)  # let animations/transitions settle
                    try:
                        snap = await self.browser.observe(
                            max_text_chars=OBSERVE_MAX_TEXT_CHARS,
                            max_elements=OBSERVE_MAX_ELEMENTS,
                        )
                        trace["snapshot"] = snap
                    except Exception:
                        pass  # observe failed — still return the action result
                return trace

            if atype == "manual":
                step = {
                    "type": "manual",
                    "manual_name": action.manual_name,
                    "args": action.manual_args,
                    "dry_run": action.dry_run,
                }
                result = await self.execute(step, None, options)
                trace = self._result_to_trace(result)
                # Auto-observe after manual so planner can verify result
                import asyncio
                await asyncio.sleep(0.3)
                try:
                    snap = await self.browser.observe(
                    max_text_chars=OBSERVE_MAX_TEXT_CHARS,
                    max_elements=OBSERVE_MAX_ELEMENTS,
                )
                    trace["snapshot"] = snap
                except Exception:
                    pass
                return trace

            if atype == "done":
                return {"status": "ok", "done": True}

            if atype == "clarify":
                return {"status": "needs_input", "question": action.question}

            return {"status": "failed", "error": f"Unknown action type: {atype}"}
        except Exception as exc:
            self.logger.error(f"Action '{atype}' failed: {exc}")
            screenshot_path = await self._take_failure_screenshot(atype)
            return {
                "status": "failed",
                "error": str(exc),
                "screenshot_path": str(screenshot_path) if screenshot_path else None,
            }

    def _result_to_trace(self, result: ExecutionResult) -> dict[str, Any]:
        """Convert ExecutionResult (legacy) into a trace dict for ReAct."""
        # If the manual had dry_run steps that were skipped, surface that clearly
        meta = result.metadata if isinstance(result.metadata, dict) else {}
        if meta.get("_dry_run") and meta.get("_skipped_steps"):
            return {
                "status": "dry_run_skipped",
                "message": f"[dry_run] 以下步骤被跳过: {', '.join(meta['_skipped_steps'])}",
                "metadata": result.metadata,
            }

        status_map = {
            StepStatus.OK: "ok",
            StepStatus.BLOCKED: "blocked",
            StepStatus.NEEDS_INPUT: "needs_input",
            StepStatus.FAILED: "failed",
        }
        out: dict[str, Any] = {
            "status": status_map.get(result.status, "failed"),
            "message": result.message,
        }
        if result.status == StepStatus.FAILED and result.message:
            out["error"] = result.message
        if result.metadata:
            # If this was an observe, surface the snapshot directly
            if isinstance(result.metadata, dict) and "snapshot" in result.metadata:
                out["snapshot"] = result.metadata["snapshot"]
            else:
                out["metadata"] = result.metadata
        return out

    # ── internal dispatch ────────────────────────────────────────────────

    async def _execute_manual(
        self,
        step: dict[str, Any],
        context: Any,
        options: Any,
    ) -> ExecutionResult:
        manual_name = step.get("manual_name", "")
        if not manual_name:
            return ExecutionResult(status=StepStatus.FAILED, message="Manual step missing manual_name")

        args = step.get("args", {})
        dry_run = step.get("dry_run", True)
        if options is not None:
            dry_run = getattr(options, "dry_run", dry_run)

        # Inject confirm flags from options
        if options is not None:
            if getattr(options, "explicit_publish", False):
                args.setdefault("explicit_publish", True)
            if getattr(options, "confirm_comment", False):
                args.setdefault("confirm_comment", True)
            if getattr(options, "confirm_social", False):
                args.setdefault("confirm_social", True)

        # Inject user inputs
        if context is not None and context.user_inputs:
            # Use the most recent user input if the manual needs content
            if "title" not in args and "body" not in args:
                pass  # Don't auto-inject — manual args should be explicit
            for ui in context.user_inputs:
                if "title" in args and isinstance(args["title"], str) and not args["title"].strip():
                    args["title"] = ui
                    break

        # Resolve manual path
        manual_path = self.manual_manager.resolve_manual_path(manual_name)

        # Build ManualRunConfig
        config = ManualRunConfig(
            timeout_ms=self.timeout_ms,
            screenshot_dir=str(self.screenshot_dir),
            step_log_path=str(self.step_logger.log_path) if self.step_logger.log_path else None,
        )

        runner = ManualRunner(
            browser=self.browser,
            manual_manager=self.manual_manager,
            step_logger=self.step_logger,
            candidate_manager=self.candidate_manager,
            config=config,
        )

        result = await runner.run(manual_name, args=args, dry_run=dry_run)

        # Map ManualRunResult -> ExecutionResult
        if result.needs_human:
            return ExecutionResult(
                status=StepStatus.BLOCKED,
                message=result.resume_hint or "需要人工处理",
                screenshot_path=Path(result.screenshot_path) if result.screenshot_path else None,
                metadata=result.outputs,
                selectors_used=result.selectors_used,
            )

        if not result.success:
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=result.error_message or f"Manual '{manual_name}' failed at step: {result.failed_step}",
                metadata=result.outputs,
                selectors_used=result.selectors_used,
            )

        # Include dry_run info in metadata so _result_to_trace can detect it
        out_meta = dict(result.outputs)
        if result.dry_run and result.skipped_steps:
            out_meta["_dry_run"] = True
            out_meta["_skipped_steps"] = result.skipped_steps

        return ExecutionResult(
            status=StepStatus.OK,
            metadata=out_meta,
            selectors_used=result.selectors_used,
        )

    async def _execute_tool(
        self,
        step: dict[str, Any],
        context: Any,
        options: Any,
    ) -> ExecutionResult:
        tool_name = step.get("tool", "")
        if not tool_name:
            return ExecutionResult(status=StepStatus.FAILED, message="Tool step missing tool name")

        args = step.get("args", {})

        await self.browser.start()

        # Route to BrowserTool method
        if tool_name == "browser_open_url":
            url = args.get("url", "")
            opened = await self.browser.open_page(url)
            self._last_page_url = opened
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"url": opened},
            )

        elif tool_name == "browser_observe":
            snapshot = await self.browser.observe(
                max_text_chars=args.get("max_text_chars", OBSERVE_MAX_TEXT_CHARS),
                max_elements=args.get("max_elements", OBSERVE_MAX_ELEMENTS),
            )
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"snapshot": snapshot},
            )

        elif tool_name == "browser_click_text":
            text = args.get("text", "")
            exact = args.get("exact", False)
            await self.browser.click_text(text, exact=exact)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"selector_used": f"get_by_text:{text}"},
                selectors_used=[f"get_by_text:{text}"],
            )

        elif tool_name == "browser_click_text_ref":
            text = args.get("text", "")
            info = await self.browser.click_by_text(
                text,
                class_contains=args.get("class_contains"),
                intent=args.get("intent"),
            )
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"clicked_text": text, "element_info": info},
                selectors_used=[f"text_ref:{text}"],
            )

        elif tool_name == "browser_click_selector":
            selector = args.get("selector", "")
            await self.browser.click(selector)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"selector_used": selector},
                selectors_used=[selector],
            )

        elif tool_name == "browser_fill_text_ref":
            value = args.get("value", "")
            info = await self.browser.fill_by_text_ref(
                value,
                text=args.get("text", ""),
                placeholder_contains=args.get("placeholder_contains", ""),
                class_contains=args.get("class_contains", ""),
                element_index=args.get("element_index"),
            )
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"fill_text_ref": info},
                selectors_used=[info.get("selector", "")],
            )

        elif tool_name == "browser_fill_selector":
            selector = args.get("selector", "")
            value = args.get("value", "")
            await self.browser.fill(selector, value)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"selector_used": selector, "text_length": len(value)},
                selectors_used=[selector],
            )

        elif tool_name == "browser_press":
            key = args.get("key", "")
            await self.browser.press(key)
            return ExecutionResult(status=StepStatus.OK)

        elif tool_name == "browser_wait_for_selector":
            selector = args.get("selector", "")
            await self.browser.wait_for(selector)
            return ExecutionResult(
                status=StepStatus.OK,
                selectors_used=[selector],
            )

        elif tool_name == "browser_get_element_state":
            selector = args.get("selector", "")
            timeout_ms = args.get("timeout_ms", GET_ELEMENT_STATE_TIMEOUT_MS)
            state = await self.browser.get_element_state(selector, timeout_ms=timeout_ms)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"element_state": state},
            )

        elif tool_name == "browser_screenshot":
            path = args.get("path", str(self.screenshot_dir / f"step_{id(step)}.png"))
            await self.browser.screenshot(path)
            return ExecutionResult(
                status=StepStatus.OK,
                screenshot_path=Path(path),
            )

        elif tool_name == "browser_detect_blockers":
            blockers = await self.browser.detect_blockers()
            if blockers.get("needs_human"):
                hint = blockers.get("resume_hint", "需要人工处理")
                return ExecutionResult(
                    status=StepStatus.BLOCKED,
                    message=hint,
                )
            return ExecutionResult(status=StepStatus.OK)

        else:
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=f"Unknown browser tool: {tool_name}",
            )

    # ── helpers ──────────────────────────────────────────────────────────

    async def _take_failure_screenshot(self, step_name: str) -> Path | None:
        try:
            self.screenshot_dir.mkdir(parents=True, exist_ok=True)
            import time
            name = f"failure_{step_name}_{int(time.time())}.png"
            path = self.screenshot_dir / name
            return await self.browser.screenshot(str(path))
        except Exception:
            return None
