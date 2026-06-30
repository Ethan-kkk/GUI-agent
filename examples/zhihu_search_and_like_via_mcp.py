from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from manual_agent.tool_runtime import ManualAgentTools, ToolRuntimeConfig


async def run(args: argparse.Namespace) -> int:
    tools = ManualAgentTools(
        ToolRuntimeConfig(
            user_data_dir=args.user_data_dir,
            headless=args.headless,
            timeout_ms=args.timeout_ms,
        )
    )
    try:
        search = await tools.zhihu_search(args.keyword)
        open_result = await tools.zhihu_open_article(args.article)
        favorite = await tools.zhihu_favorite_current_article(
            dry_run=args.dry_run,
            confirm=args.confirm_social,
        )
        like = await tools.zhihu_like_current_article(
            dry_run=args.dry_run,
            confirm=args.confirm_social,
        )
        print(
            {
                "search_result_count": len(search.get("results", [])),
                "opened": open_result,
                "favorite": favorite,
                "like": like,
            }
        )
        return 0
    finally:
        await tools.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compose MCP-style tools: zhihu_search -> zhihu_open_article -> favorite/like."
    )
    parser.add_argument("--keyword", default="AI Agent")
    parser.add_argument("--article", default=1)
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
