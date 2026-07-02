"""MCP Server — optional access point for external agents.

⚠️  This is NOT the primary entry point for the Manual-Augmented Browser Agent.
    The main entry is agent.py (Agent.run(task) → natural-language → result).

    Use this MCP server when you want an external agent (OpenCode, Hermes, etc.)
    to call individual tools (manual_run, browser_observe, etc.) directly.

Start:
    python -m manual_agent.mcp_server                    # stdio
    python -m manual_agent.mcp_server --transport streamable-http  # HTTP
"""

from __future__ import annotations

import argparse
from typing import Any

from mcp.server.fastmcp import FastMCP

from manual_agent.tool_runtime import ManualAgentTools, ToolRuntimeConfig


mcp = FastMCP("manual-augmented-desktop-web")
tools = ManualAgentTools()


@mcp.tool()
async def browser_open_url(url: str) -> dict[str, Any]:
    """Open a URL in the persistent Playwright browser."""
    return await tools.browser_open_url(url)


@mcp.tool()
async def browser_observe(max_text_chars: int = 1200, max_elements: int = 40) -> dict[str, Any]:
    """Return a compact DOM-derived page state instead of full HTML."""
    return await tools.browser_observe(max_text_chars=max_text_chars, max_elements=max_elements)


@mcp.tool()
async def browser_detect_blockers(
    max_text_chars: int = 2000,
    max_elements: int = 80,
    extra_keywords: list[str] | None = None,
) -> dict[str, Any]:
    """Detect login/captcha/anti-bot states that should pause for a human."""
    return await tools.browser_detect_blockers(
        max_text_chars=max_text_chars,
        max_elements=max_elements,
        extra_keywords=extra_keywords or [],
    )


@mcp.tool()
async def browser_get_element_state(
    selector: str,
    attributes: list[str] | None = None,
    timeout_ms: int | None = None,
) -> dict[str, Any]:
    """Read generic DOM state for one element."""
    return await tools.browser_get_element_state(
        selector=selector,
        attributes=attributes or [],
        timeout_ms=timeout_ms,
    )


@mcp.tool()
async def browser_click_text(text: str, exact: bool = False) -> dict[str, Any]:
    """Click the first visible element matching text."""
    return await tools.browser_click_text(text=text, exact=exact)


@mcp.tool()
async def browser_click_selector(selector: str) -> dict[str, Any]:
    """Click the first visible element matching a Playwright selector."""
    return await tools.browser_click_selector(selector)


@mcp.tool()
async def browser_fill_selector(selector: str, value: str) -> dict[str, Any]:
    """Fill a Playwright selector with text."""
    return await tools.browser_fill_selector(selector=selector, value=value)


@mcp.tool()
async def browser_press(key: str) -> dict[str, Any]:
    """Send a keyboard key such as Enter, Escape, or Control+A."""
    return await tools.browser_press(key)


@mcp.tool()
async def browser_wait_for_selector(
    selector: str,
    state: str = "visible",
    timeout_ms: int | None = None,
) -> dict[str, Any]:
    """Wait until a selector reaches the requested Playwright state."""
    return await tools.browser_wait_for_selector(selector=selector, state=state, timeout_ms=timeout_ms)


@mcp.tool()
async def browser_screenshot(path: str | None = None, full_page: bool = True) -> dict[str, Any]:
    """Capture a browser screenshot."""
    return await tools.browser_screenshot(path=path, full_page=full_page)


@mcp.tool()
async def manual_list() -> dict[str, Any]:
    """List available operation manuals."""
    return await tools.manual_list()


@mcp.tool()
async def manual_get(name: str) -> dict[str, Any]:
    """Read a manual by name, for example zhihu/search."""
    return await tools.manual_get(name)


@mcp.tool()
async def manual_validate(name: str) -> dict[str, Any]:
    """Validate that a manual only uses supported generic primitives."""
    return await tools.manual_validate(name)


@mcp.tool()
async def manual_run(name: str, args: dict[str, Any] | None = None, dry_run: bool = True) -> dict[str, Any]:
    """Run a manual-defined workflow."""
    return await tools.manual_run(name=name, args=args or {}, dry_run=dry_run)


@mcp.tool()
async def manual_candidate_list(include_resolved: bool = False) -> dict[str, Any]:
    """List pending manual update candidates."""
    return await tools.manual_candidate_list(include_resolved=include_resolved)


@mcp.tool()
async def manual_candidate_create(
    target_manual: str,
    summary: str,
    proposed_patch: dict[str, Any],
    evidence: dict[str, Any] | None = None,
    confidence: float = 0.0,
    fingerprint: str | None = None,
) -> dict[str, Any]:
    """Create a manual update candidate without mutating the target manual."""
    return await tools.manual_candidate_create(
        target_manual=target_manual,
        summary=summary,
        proposed_patch=proposed_patch,
        evidence=evidence or {},
        confidence=confidence,
        fingerprint=fingerprint,
    )


@mcp.tool()
async def manual_candidate_get(candidate_id: str) -> dict[str, Any]:
    """Read one manual update candidate."""
    return await tools.manual_candidate_get(candidate_id)


@mcp.tool()
async def manual_candidate_apply(candidate_id: str) -> dict[str, Any]:
    """Apply one confirmed manual update candidate to YAML."""
    return await tools.manual_candidate_apply(candidate_id)


@mcp.tool()
async def manual_candidate_reject(candidate_id: str, reason: str | None = None) -> dict[str, Any]:
    """Reject one manual update candidate."""
    return await tools.manual_candidate_reject(candidate_id, reason=reason)


@mcp.tool()
async def log_recent_tool_calls(limit: int = 20) -> dict[str, Any]:
    """Return recent MCP tool call records."""
    return await tools.log_recent_tool_calls(limit=limit)


@mcp.tool()
async def log_failure_screenshots(limit: int = 20) -> dict[str, Any]:
    """Return recent failure screenshot files."""
    return await tools.log_failure_screenshots(limit=limit)


@mcp.tool()
async def manual_stats(limit: int = 200) -> dict[str, Any]:
    """Summarize recent manual_run success and fallback usage."""
    return await tools.manual_stats(limit=limit)


@mcp.tool()
async def desktop_open_app(app_name: str) -> dict[str, Any]:
    """Reserved desktop primitive for Windows-MCP/UIA integration."""
    return await tools.desktop_open_app(app_name)


@mcp.tool()
async def desktop_click_element(element: str) -> dict[str, Any]:
    """Reserved desktop primitive for clicking a UIA element."""
    return await tools.desktop_click_element(element)


@mcp.tool()
async def desktop_type_text(text: str, element: str | None = None) -> dict[str, Any]:
    """Reserved desktop primitive for typing into a UIA element."""
    return await tools.desktop_type_text(text=text, element=element)


@mcp.tool()
async def desktop_observe() -> dict[str, Any]:
    """Reserved desktop primitive for returning a UI tree."""
    return await tools.desktop_observe()


@mcp.tool()
async def vision_screenshot(output_path: str | None = None) -> dict[str, Any]:
    """Reserved visual fallback screenshot primitive."""
    return await tools.vision_screenshot(output_path=output_path)


@mcp.tool()
async def vision_locate_text(text: str) -> dict[str, Any]:
    """Reserved visual fallback text-location primitive."""
    return await tools.vision_locate_text(text)


@mcp.tool()
async def vision_click_coordinates(x: int, y: int) -> dict[str, Any]:
    """Reserved visual fallback coordinate-click primitive."""
    return await tools.vision_click_coordinates(x=x, y=y)


@mcp.tool()
async def vision_analyze_screen(instruction: str | None = None) -> dict[str, Any]:
    """Reserved visual fallback screen-analysis primitive."""
    return await tools.vision_analyze_screen(instruction=instruction)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manual-Augmented Desktop/Web MCP Server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
    )
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--user-data-dir")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    return parser.parse_args()


def main() -> None:
    global tools
    args = parse_args()
    config = ToolRuntimeConfig(
        headless=args.headless,
        user_data_dir=args.user_data_dir or ToolRuntimeConfig().user_data_dir,
        timeout_ms=args.timeout_ms,
    )
    tools = ManualAgentTools(config=config)
    if args.transport == "stdio":
        mcp.run()
    else:
        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
