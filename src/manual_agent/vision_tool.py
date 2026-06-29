from __future__ import annotations

from pathlib import Path
from typing import Any


class VisionTool:
    """Reserved visual fallback adapter for UI-TARS Desktop or multimodal models."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled

    def screenshot(self, output_path: str | Path | None = None, **kwargs: Any) -> dict[str, Any]:
        return self._stub("screenshot", {"output_path": str(output_path) if output_path else None, **kwargs})

    def locate_element_by_text(self, text: str, **kwargs: Any) -> dict[str, Any]:
        return self._stub("locate_element_by_text", {"text": text, **kwargs})

    def click_by_coordinates(self, x: int, y: int, **kwargs: Any) -> dict[str, Any]:
        return self._stub("click_by_coordinates", {"x": x, "y": y, **kwargs})

    def analyze_screen(self, instruction: str | None = None, **kwargs: Any) -> dict[str, Any]:
        return self._stub("analyze_screen", {"instruction": instruction, **kwargs})

    def _stub(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.enabled:
            raise NotImplementedError(
                f"VisionTool.{method} is reserved for UI-TARS/multimodal integration."
            )
        return {
            "status": "stub",
            "tool": "vision",
            "method": method,
            "payload": payload,
            "message": "Visual fallback is not connected in phase 1.",
        }

