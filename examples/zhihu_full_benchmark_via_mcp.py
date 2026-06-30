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
        if args.skip_publish:
            result = await tools.zhihu_run_full_benchmark(
                title=args.title,
                body=args.body,
                comment_text=args.comment_text,
                dry_run=args.dry_run,
                confirm_comment=args.confirm_comment,
                confirm_social=args.confirm_social,
                target_url=args.target_url,
                skip_publish=True,
            )
        else:
            await tools.zhihu_open_editor()
            await tools.zhihu_fill_article(title=args.title, body=args.body)
            publish = await tools.zhihu_publish_current_article(
                dry_run=args.dry_run,
                explicit_publish=args.explicit_publish,
            )
            if args.dry_run and not publish.get("url"):
                result = {
                    "success": True,
                    "dry_run": True,
                    "publish": publish,
                    "skipped_downstream": True,
                    "reason": "No real article URL is available in dry-run mode.",
                }
            else:
                if publish.get("url"):
                    await tools.browser_open_url(publish["url"])
                else:
                    await tools.zhihu_search(args.title)
                    await tools.zhihu_open_article(args.title)
                comment = await tools.zhihu_comment_current_article(
                    text=args.comment_text,
                    dry_run=args.dry_run,
                    confirm=args.confirm_comment,
                )
                like = await tools.zhihu_like_current_article(
                    dry_run=args.dry_run,
                    confirm=args.confirm_social,
                )
                favorite = await tools.zhihu_favorite_current_article(
                    dry_run=args.dry_run,
                    confirm=args.confirm_social,
                )
                upvote = await tools.zhihu_upvote_current_article(
                    dry_run=args.dry_run,
                    confirm=args.confirm_social,
                )
                result = {
                    "success": True,
                    "publish": publish,
                    "comment": comment,
                    "like": like,
                    "favorite": favorite,
                    "upvote": upvote,
                }
        print(result)
        return 0
    finally:
        await tools.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compose MCP-style Zhihu tools into the full benchmark."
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
