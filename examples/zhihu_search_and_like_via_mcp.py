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
        search = await tools.manual_run(
            "zhihu/search",
            args={"keyword": args.keyword},
            dry_run=True,
        )
        actions = None
        if args.target_url:
            await tools.browser_open_url(args.target_url)
            actions = await tools.manual_run(
                "zhihu/article_actions",
                args={"confirm_social": args.confirm_social},
                dry_run=args.dry_run,
            )
        print(
            {
                "search": search,
                "article_actions": actions,
                "note": "No zhihu_* MCP tool is used; the domain behavior comes from YAML manuals.",
            }
        )
        return 0
    finally:
        await tools.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Zhihu search/action examples through manual_run and generic browser tools."
    )
    parser.add_argument("--keyword", default="AI Agent")
    parser.add_argument("--target-url", help="Optional existing article URL for dry-run action detection.")
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
