"""Task-level capabilities.

A capability is above manuals: it owns a whole user intent such as
"generate an office document".  It may use an LLM to create a structured spec,
then execute deterministic manuals/tools to realize that spec.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class CapabilityMatch:
    """A capability's confidence for handling a natural-language task."""

    capability_name: str
    score: float
    reason: str = ""


@dataclass
class CapabilityContext:
    """Runtime dependencies exposed to task-level capabilities."""

    task: str
    project_root: Path
    options: Any
    planner: Any
    manual_manager: Any
    desktop: Any = None
    browser: Any = None
    logs_dir: Path = Path("logs")
    screenshot_dir: Path = Path("logs/screenshots")


@dataclass
class CapabilityResult:
    """Structured result returned by a capability run."""

    success: bool
    capability_name: str
    status: str = "success"
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    # Keys aligned with Planner/Agent: prompt / completion / total
    token_usage: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Capability(Protocol):
    """Protocol implemented by concrete domain capabilities."""

    name: str

    def match(self, task: str, context: CapabilityContext) -> CapabilityMatch | None:
        """Return a match if this capability should handle *task*."""
        ...

    async def run(self, context: CapabilityContext) -> CapabilityResult:
        """Execute the capability."""
        ...
