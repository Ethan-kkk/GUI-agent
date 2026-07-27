"""Vision sub-agent capability — delegates entire tasks to VisionTool.run().

This is the "vision path" for tasks on apps without UIA or DOM trees
(WeChat, QQ, DingTalk, Feishu, Telegram, etc.). Instead of the Planner
issuing single-step vision_* tools through the Executor, the entire task
is delegated to VisionTool's self-contained CUA agent loop.

Registered in the default capability registry so it's always available.
Keyword matching determines when the task should take this path.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from manual_agent.capabilities.base import (
    Capability,
    CapabilityContext,
    CapabilityMatch,
    CapabilityResult,
)
from manual_agent.vision_tool import VisionTool


# Apps that have no usable UIA/DOM tree and therefore MUST use vision.
# Lowercase for case-insensitive matching.
VISION_ONLY_APPS = [
    "微信", "wechat",
    "qq",
    "钉钉", "dingtalk",
    "飞书", "feishu", "lark",
    "telegram", "tg",
    "企业微信", "wework",
    "discord",
    "slack",
]


class VisionCapability:
    """Delegates to VisionTool.run() for apps without UIA/DOM."""

    name: str = "vision"

    def match(self, task: str, context: CapabilityContext) -> CapabilityMatch | None:
        """Keyword matching against vision-only app names.

        Score is 0.85 — lower than WPS (0.95) so WPS takes priority when
        both match (e.g. a task mentioning both WPS and WeChat is probably
        a WPS task).
        """
        task_lower = task.lower()
        for kw in VISION_ONLY_APPS:
            if kw in task_lower:
                return CapabilityMatch(
                    capability_name="vision",
                    score=0.85,
                    reason=f"Task mentions vision-only app: {kw}",
                )
        return None

    async def run(self, context: CapabilityContext) -> CapabilityResult:
        """Execute the task via VisionTool's CUA loop (off the main thread)."""
        start_time = time.time()
        task = context.task

        try:
            result = await asyncio.to_thread(self._run_sync, task)
        except Exception as exc:
            return CapabilityResult(
                success=False,
                capability_name="vision",
                status="failed",
                message=f"VisionAgent crashed: {exc}",
                errors=[{"phase": "vision_run", "error": str(exc)}],
                data={"duration_seconds": time.time() - start_time},
            )

        duration = time.time() - start_time
        ok = result.get("ok", False)
        steps = len(result.get("steps", []))
        raw_tokens = result.get("token_usage") or {}
        # VisionTool uses prompt/completion/total; tolerate prompt_tokens style too.
        token_usage = {
            "prompt": int(
                raw_tokens.get("prompt", raw_tokens.get("prompt_tokens", 0)) or 0
            ),
            "completion": int(
                raw_tokens.get("completion", raw_tokens.get("completion_tokens", 0))
                or 0
            ),
            "total": int(
                raw_tokens.get("total", raw_tokens.get("total_tokens", 0)) or 0
            ),
        }
        if not token_usage["total"]:
            token_usage["total"] = token_usage["prompt"] + token_usage["completion"]

        return CapabilityResult(
            success=ok,
            capability_name="vision",
            status="success" if ok else "failed",
            message=(
                f"Vision agent completed in {duration:.0f}s, {steps} steps. "
                + (result.get("final_message", "") or "")
            ),
            data={
                "duration_seconds": round(duration, 1),
                "steps": steps,
                "done_reason": result.get("done_reason", ""),
                "final_message": result.get("final_message", ""),
                "error": result.get("error", ""),
                "token_usage": token_usage,
            },
            errors=(
                [{"phase": "vision_run", "error": result.get("error", "")}]
                if not ok and result.get("error")
                else []
            ),
            token_usage=token_usage,
        )

    def _run_sync(self, task: str) -> dict[str, Any]:
        """Synchronous wrapper — called via asyncio.to_thread."""
        tool = VisionTool()
        return tool.run(task=task, max_steps=30)
