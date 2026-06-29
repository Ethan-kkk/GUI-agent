from __future__ import annotations

from typing import Any


class Planner:
    """Placeholder planner. Real LLM planning is intentionally not wired in phase 1."""

    def plan(self, task_name: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "status": "not_configured",
            "task_name": task_name,
            "message": "LLM planner is not configured in phase 1; use manual steps or fallback tools.",
            "steps": [],
            "context": context or {},
        }

