from __future__ import annotations

from typing import Any


class WindowsTool:
    """Reserved Windows automation adapter for Windows-MCP/UIA integration."""

    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled

    def open_app(self, app_name: str, **kwargs: Any) -> dict[str, Any]:
        return self._stub("open_app", {"app_name": app_name, **kwargs})

    def click_element(self, element: str | int, **kwargs: Any) -> dict[str, Any]:
        return self._stub("click_element", {"element": element, **kwargs})

    def type_text(self, text: str, element: str | int | None = None, **kwargs: Any) -> dict[str, Any]:
        return self._stub("type_text", {"text": text, "element": element, **kwargs})

    def get_ui_tree(self, **kwargs: Any) -> dict[str, Any]:
        return self._stub("get_ui_tree", kwargs)

    def wait_for_element(self, element: str, timeout_seconds: float = 10.0) -> dict[str, Any]:
        return self._stub(
            "wait_for_element",
            {"element": element, "timeout_seconds": timeout_seconds},
        )

    def _stub(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.enabled:
            raise NotImplementedError(
                f"WindowsTool.{method} is reserved for Windows-MCP/UIA integration."
            )
        return {
            "status": "stub",
            "tool": "windows",
            "method": method,
            "payload": payload,
            "message": "Windows automation is not connected in phase 1.",
        }

