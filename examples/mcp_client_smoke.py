from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def content_to_plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, list):
        return [content_to_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: content_to_plain(item) for key, item in value.items()}
    return value


async def run(args: argparse.Namespace) -> int:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[item for item in [
            "-m",
            "manual_agent.mcp_server",
            "--headless" if args.headless else None,
            "--timeout-ms",
            str(args.timeout_ms),
        ] if item is not None],
        cwd=str(PROJECT_ROOT),
    )
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            tool_names = sorted(tool.name for tool in tools.tools)
            required = {
                "browser_open_url",
                "browser_observe",
                "browser_detect_blockers",
                "browser_get_element_state",
                "browser_wait_for_selector",
                "manual_list",
                "manual_get",
                "manual_run",
                "manual_validate",
                "manual_candidate_list",
                "manual_candidate_create",
                "log_recent_tool_calls",
                "desktop_observe",
                "vision_analyze_screen",
            }
            missing = sorted(required - set(tool_names))
            if missing:
                raise RuntimeError(f"MCP server missing expected tool(s): {missing}")
            leaked_domain_tools = [name for name in tool_names if name.startswith(("zhihu_", "wps_", "wechat_"))]
            if leaked_domain_tools:
                raise RuntimeError(f"MCP server exposes domain-specific tools: {leaked_domain_tools}")

            manual_list = await session.call_tool("manual_list", {})
            if manual_list.isError:
                raise RuntimeError(content_to_plain(manual_list.content))
            result: dict[str, Any] = {
                "tool_count": len(tool_names),
                "sample_tools": tool_names[:12],
                "manual_list": content_to_plain(manual_list.content),
            }

            if args.with_browser:
                observe = await session.call_tool(
                    "browser_observe",
                    {"max_text_chars": 200, "max_elements": 5},
                )
                if observe.isError:
                    raise RuntimeError(content_to_plain(observe.content))
                result["browser_observe"] = content_to_plain(observe.content)

            print(result)
            return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Smoke-test the MCP server via stdio client.")
    parser.add_argument("--with-browser", action="store_true")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
