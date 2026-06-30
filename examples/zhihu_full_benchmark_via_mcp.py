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
from manual_agent.zhihu_workflow import DEFAULT_COMMENT_TEXT
from manual_agent.zhihu_writer import DEFAULT_ARTICLE_BODY, DEFAULT_ARTICLE_TITLE


async def run(args: argparse.Namespace) -> int:
    tools = ManualAgentTools(
        ToolRuntimeConfig(
            user_data_dir=args.user_data_dir,
            headless=args.headless,
            timeout_ms=args.timeout_ms,
        )
    )
    try:
        result = await tools.manual_run(
            "zhihu/full_benchmark",
            args={
                "title": args.title,
                "body": args.body,
                "comment_text": args.comment_text,
                "target_url": args.target_url or "",
                "skip_publish": args.skip_publish,
                "explicit_publish": args.explicit_publish,
                "confirm_comment": args.confirm_comment,
                "confirm_social": args.confirm_social,
            },
            dry_run=args.dry_run,
        )
        print(result)
        return 0 if result.get("success") else 1
    finally:
        await tools.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Zhihu benchmark through manual_run instead of zhihu_* MCP tools."
    )
    parser.add_argument("--title", default=DEFAULT_ARTICLE_TITLE)
    parser.add_argument("--body", default=DEFAULT_ARTICLE_BODY)
    parser.add_argument("--comment-text", default=DEFAULT_COMMENT_TEXT)
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--explicit-publish", action="store_true")
    parser.add_argument("--confirm-comment", action="store_true")
    parser.add_argument("--confirm-social", action="store_true")
    parser.add_argument("--skip-publish", action="store_true")
    parser.add_argument("--target-url")
    parser.add_argument("--user-data-dir", default=str(PROJECT_ROOT / ".browser-data" / "zhihu"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout-ms", type=int, default=60000)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(parse_args())))
