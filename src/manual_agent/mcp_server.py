from __future__ import annotations

import argparse
from typing import Any

from mcp.server.fastmcp import FastMCP

from manual_agent.tool_runtime import ManualAgentTools, ToolRuntimeConfig
from manual_agent.zhihu_workflow import DEFAULT_COMMENT_TEXT
from manual_agent.zhihu_writer import DEFAULT_ARTICLE_BODY, DEFAULT_ARTICLE_TITLE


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
async def browser_screenshot(path: str | None = None, full_page: bool = True) -> dict[str, Any]:
    """Capture a browser screenshot."""
    return await tools.browser_screenshot(path=path, full_page=full_page)


@mcp.tool()
async def manual_list() -> dict[str, Any]:
    """List available operation manuals."""
    return await tools.manual_list()


@mcp.tool()
async def manual_get(name: str) -> dict[str, Any]:
    """Read a manual by name, for example zhihu."""
    return await tools.manual_get(name)


@mcp.tool()
async def manual_run(name: str, args: dict[str, Any] | None = None, dry_run: bool = True) -> dict[str, Any]:
    """Run a manual-defined workflow."""
    return await tools.manual_run(name=name, args=args or {}, dry_run=dry_run)


@mcp.tool()
async def zhihu_search(keyword: str) -> dict[str, Any]:
    """Search Zhihu content and return compact result candidates."""
    return await tools.zhihu_search(keyword)


@mcp.tool()
async def zhihu_open_article(title_or_index: str | int = 1) -> dict[str, Any]:
    """Open a Zhihu article from current search results by index or title."""
    return await tools.zhihu_open_article(title_or_index)


@mcp.tool()
async def zhihu_like_current_article(dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
    """Detect or click the current article's like button."""
    return await tools.zhihu_like_current_article(dry_run=dry_run, confirm=confirm)


@mcp.tool()
async def zhihu_favorite_current_article(dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
    """Detect or click the current article's favorite button."""
    return await tools.zhihu_favorite_current_article(dry_run=dry_run, confirm=confirm)


@mcp.tool()
async def zhihu_upvote_current_article(dry_run: bool = True, confirm: bool = False) -> dict[str, Any]:
    """Detect or click the current article's upvote/赞同 button."""
    return await tools.zhihu_upvote_current_article(dry_run=dry_run, confirm=confirm)


@mcp.tool()
async def zhihu_comment_current_article(
    text: str = DEFAULT_COMMENT_TEXT,
    dry_run: bool = True,
    confirm: bool = False,
) -> dict[str, Any]:
    """Detect or submit a comment on the current article."""
    return await tools.zhihu_comment_current_article(text=text, dry_run=dry_run, confirm=confirm)


@mcp.tool()
async def zhihu_open_editor() -> dict[str, Any]:
    """Open the Zhihu article editor."""
    return await tools.zhihu_open_editor()


@mcp.tool()
async def zhihu_fill_article(
    title: str = DEFAULT_ARTICLE_TITLE,
    body: str = DEFAULT_ARTICLE_BODY,
    image_path: str | None = None,
) -> dict[str, Any]:
    """Fill current Zhihu editor with title/body and optional/generated image."""
    return await tools.zhihu_fill_article(title=title, body=body, image_path=image_path)


@mcp.tool()
async def zhihu_publish_current_article(
    dry_run: bool = True,
    explicit_publish: bool = False,
) -> dict[str, Any]:
    """Detect or click the current Zhihu editor publish button."""
    return await tools.zhihu_publish_current_article(
        dry_run=dry_run,
        explicit_publish=explicit_publish,
    )


@mcp.tool()
async def zhihu_run_full_benchmark(
    title: str = DEFAULT_ARTICLE_TITLE,
    body: str = DEFAULT_ARTICLE_BODY,
    comment_text: str = DEFAULT_COMMENT_TEXT,
    dry_run: bool = True,
    explicit_publish: bool = False,
    confirm_comment: bool = False,
    confirm_social: bool = False,
    target_url: str | None = None,
    skip_publish: bool = False,
) -> dict[str, Any]:
    """Run the Zhihu benchmark by composing domain tools."""
    return await tools.zhihu_run_full_benchmark(
        title=title,
        body=body,
        comment_text=comment_text,
        dry_run=dry_run,
        explicit_publish=explicit_publish,
        confirm_comment=confirm_comment,
        confirm_social=confirm_social,
        target_url=target_url,
        skip_publish=skip_publish,
    )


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
