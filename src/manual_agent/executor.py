from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from typing import Any

from manual_agent.browser_tool import BrowserTool
from manual_agent.logger import setup_logger
from manual_agent.manual_manager import ManualManager
from manual_agent.planner import Planner
from manual_agent.vision_tool import VisionTool
from manual_agent.windows_tool import WindowsTool


@dataclass
class ExecutionResult:
    task_name: str
    success: bool
    used_manual: bool = False
    fallback_used: bool = False
    steps_executed: list[str] = field(default_factory=list)
    error_message: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class Executor:
    """Unified task executor: manual first, planner second, fallback last."""

    BROWSER_ACTIONS = {
        "open_page",
        "click",
        "fill",
        "get_text",
        "find_element",
        "element_exists",
        "wait_for",
    }
    WINDOWS_ACTIONS = {"open_app", "click_element", "type_text", "get_ui_tree", "wait_for_element"}
    VISION_ACTIONS = {"screenshot", "locate_element_by_text", "click_by_coordinates", "analyze_screen"}

    def __init__(
        self,
        manual_manager: ManualManager | None = None,
        browser_tool: BrowserTool | None = None,
        planner: Planner | None = None,
        windows_tool: WindowsTool | None = None,
        vision_tool: VisionTool | None = None,
    ) -> None:
        self.manual_manager = manual_manager or ManualManager()
        self.browser_tool = browser_tool
        self.planner = planner or Planner()
        self.windows_tool = windows_tool or WindowsTool()
        self.vision_tool = vision_tool or VisionTool()
        self.logger = setup_logger(__name__)

    async def execute(
        self,
        task_name: str,
        manual_name: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        context = context or {}
        steps = self.manual_manager.get_steps(task_name, manual_name)
        step_results: list[dict[str, Any]] = []
        steps_executed: list[str] = []

        if steps:
            try:
                for index, step in enumerate(steps, start=1):
                    step_name = step.get("name") or f"step_{index}"
                    result = await self._execute_step(step)
                    steps_executed.append(step_name)
                    step_results.append(
                        {"name": step_name, "action": step.get("action"), "result": self._summarize(result)}
                    )
                return ExecutionResult(
                    task_name=task_name,
                    success=True,
                    used_manual=True,
                    steps_executed=steps_executed,
                    details={"step_results": step_results},
                )
            except Exception as exc:
                self.logger.exception("Manual execution failed for task %s", task_name)
                context["manual_error"] = str(exc)

        planner_result = self.planner.plan(task_name, context=context)
        planned_steps = planner_result.get("steps") or []
        if planned_steps:
            try:
                for index, step in enumerate(planned_steps, start=1):
                    step_name = step.get("name") or f"planned_step_{index}"
                    result = await self._execute_step(step)
                    steps_executed.append(step_name)
                    step_results.append(
                        {"name": step_name, "action": step.get("action"), "result": self._summarize(result)}
                    )
                return ExecutionResult(
                    task_name=task_name,
                    success=True,
                    used_manual=bool(steps),
                    steps_executed=steps_executed,
                    details={"planner": planner_result, "step_results": step_results},
                )
            except Exception as exc:
                self.logger.exception("Planner execution failed for task %s", task_name)
                context["planner_error"] = str(exc)

        fallback_details = {
            "planner": planner_result,
            "vision": self.vision_tool.analyze_screen(f"Fallback requested for task: {task_name}"),
            "windows": self.windows_tool.get_ui_tree(),
        }
        error_message = (
            "No executable manual/planner steps were available."
            if not context.get("manual_error") and not context.get("planner_error")
            else "Manual/planner execution failed; fallback tools are still stubs in phase 1."
        )
        return ExecutionResult(
            task_name=task_name,
            success=False,
            used_manual=bool(steps),
            fallback_used=True,
            steps_executed=steps_executed,
            error_message=error_message,
            details={**fallback_details, "context": context, "step_results": step_results},
        )

    async def _execute_step(self, step: dict[str, Any]) -> Any:
        action = step.get("action")
        params = step.get("params") or {}
        if not action:
            raise ValueError(f"Step missing action: {step}")
        if not isinstance(params, dict):
            raise ValueError(f"Step params must be a mapping: {step}")

        if action == "wait":
            await asyncio.sleep(float(params.get("seconds", 1)))
            return {"status": "ok"}

        if action in self.BROWSER_ACTIONS:
            browser = await self._ensure_browser()
            method = getattr(browser, action)
            return await method(**params)

        if action in self.WINDOWS_ACTIONS:
            return getattr(self.windows_tool, action)(**params)

        if action in self.VISION_ACTIONS:
            return getattr(self.vision_tool, action)(**params)

        raise ValueError(f"Unsupported action: {action}")

    async def _ensure_browser(self) -> BrowserTool:
        if self.browser_tool is None:
            self.browser_tool = BrowserTool()
        await self.browser_tool.start()
        return self.browser_tool

    @staticmethod
    def _summarize(value: Any) -> Any:
        if inspect.isawaitable(value):
            return "<awaitable>"
        if value is None or isinstance(value, (str, int, float, bool, list, dict)):
            return value
        return repr(value)

