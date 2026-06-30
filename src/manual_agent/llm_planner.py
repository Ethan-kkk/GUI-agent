from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ToolPlanStep:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ToolPlan:
    task: str
    llm_enabled: bool
    steps: list[ToolPlanStep]
    token_usage: int | dict[str, int] = 0
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "llm_enabled": self.llm_enabled,
            "steps": [step.to_dict() for step in self.steps],
            "token_usage": self.token_usage,
            "notes": self.notes,
        }


class LLMPlanner:
    """Natural-language-to-tool-plan planner.

    Phase-1 implementation is intentionally rule-based. Later LLM integration
    should preserve the contract: the planner returns tool plans and never
    directly clicks, types, screenshots, or controls coordinates.
    """

    def __init__(self, llm_enabled: bool = False) -> None:
        self.llm_enabled = llm_enabled

    def plan(self, task: str) -> ToolPlan:
        normalized = task.lower()
        if "知乎" in task and ("搜索" in task or "search" in normalized):
            keyword = self._extract_keyword(task) or "AI Agent"
            steps = [
                ToolPlanStep(
                    "manual_run",
                    {"name": "zhihu/search", "args": {"keyword": keyword}, "dry_run": True},
                )
            ]
            if "打开" in task or "open" in normalized:
                steps.append(ToolPlanStep("browser_observe", {"max_text_chars": 800, "max_elements": 30}))
            if "收藏" in task or "favorite" in normalized:
                steps.append(
                    ToolPlanStep(
                        "manual_run",
                        {
                            "name": "zhihu/article_actions",
                            "args": {"confirm_social": False},
                            "dry_run": True,
                        },
                    )
                )
            if "喜欢" in task or "点赞" in task or "like" in normalized:
                steps.append(
                    ToolPlanStep(
                        "manual_run",
                        {
                            "name": "zhihu/article_actions",
                            "args": {"confirm_social": False},
                            "dry_run": True,
                        },
                    )
                )
            return ToolPlan(
                task=task,
                llm_enabled=self.llm_enabled,
                steps=steps,
                notes="Rule-based planner stub; replace with LLM-generated tool plan later.",
            )

        if "知乎" in task and ("写" in task or "发布" in task):
            return ToolPlan(
                task=task,
                llm_enabled=self.llm_enabled,
                steps=[
                    ToolPlanStep(
                        "manual_run",
                        {
                            "name": "zhihu/publish_article",
                            "args": {"title": "AI Agent 如何改变桌面自动化"},
                            "dry_run": True,
                        },
                    ),
                ],
                notes="Publishing plans default to dry_run until explicit confirmation is provided.",
            )

        return ToolPlan(
            task=task,
            llm_enabled=self.llm_enabled,
            steps=[ToolPlanStep("browser_observe")],
            notes="No domain-specific plan matched; observe page state first.",
        )

    @staticmethod
    def _extract_keyword(task: str) -> str | None:
        for marker in ("搜索", "search"):
            if marker in task:
                suffix = task.split(marker, 1)[1].strip(" ：:，,。.")
                if suffix:
                    for separator in ("并且", "然后", "并", "，", ",", "。", "."):
                        suffix = suffix.split(separator, 1)[0]
                    return suffix.strip()
        return None
