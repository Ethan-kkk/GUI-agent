"""Capability registry.

The registry is intentionally small and generic.  Domain knowledge lives in the
capability implementations (for example ``domains.wps``), not in Agent or
Planner.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from manual_agent.capabilities.base import Capability, CapabilityContext, CapabilityMatch


@dataclass
class CapabilityRegistry:
    """Select task-level capabilities by confidence."""

    capabilities: list[Capability] = field(default_factory=list)

    def register(self, capability: Capability) -> None:
        self.capabilities.append(capability)

    def select(
        self,
        task: str,
        context: CapabilityContext,
        *,
        min_score: float = 0.6,
    ) -> tuple[Capability, CapabilityMatch] | None:
        matches: list[tuple[Capability, CapabilityMatch]] = []
        for capability in self.capabilities:
            match = capability.match(task, context)
            if match is None:
                continue
            if match.score >= min_score:
                matches.append((capability, match))
        if not matches:
            return None
        matches.sort(key=lambda item: item[1].score, reverse=True)
        return matches[0]


def build_default_registry(*, desktop_enabled: bool = False) -> CapabilityRegistry:
    """Return the default runtime capability registry.

    Always includes VisionCapability as the fallback for apps without UIA/DOM
    (WeChat, QQ, DingTalk, etc.). WPS capability is only registered when
    desktop automation is enabled.
    """

    registry = CapabilityRegistry()

    # WPS document generation — UIA-based, needs desktop_enabled
    if desktop_enabled:
        from manual_agent.domains.wps.document_capability import WPSDocumentGenerationCapability

        registry.register(WPSDocumentGenerationCapability())

    # Vision sub-agent — always available as fallback for vision-only apps
    from manual_agent.capabilities.vision_capability import VisionCapability

    registry.register(VisionCapability())

    return registry
