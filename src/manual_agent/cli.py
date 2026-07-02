"""CLI entry point for the Manual-Augmented Browser Agent.

Usage:
    python -m manual_agent.cli "在知乎搜索AI Agent"
    python -m manual_agent.cli --dry-run "在知乎搜索AI Agent"
    python -m manual_agent.cli --headless "在知乎搜索AI Agent并收藏第一篇文章"
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from manual_agent.agent import Agent, AgentOptions, CliInteraction


async def main():
    parser = argparse.ArgumentParser(
        description="Manual-Augmented Browser Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m manual_agent.cli "在知乎搜索AI Agent"
  python -m manual_agent.cli --dry-run "在知乎搜索AI Agent并收藏第一篇文章"
  python -m manual_agent.cli --explicit-publish --no-dry-run "在知乎发布一篇关于AI的文章"
  python -m manual_agent.cli --headless "打开GitHub"
""",
    )
    parser.add_argument("task", nargs="*", help="自然语言任务描述")
    parser.add_argument("--dry-run", action="store_true", default=True,
                        help="只观察不执行副作用（默认开启）")
    parser.add_argument("--no-dry-run", action="store_true",
                        help="允许执行副作用")
    parser.add_argument("--explicit-publish", action="store_true",
                        help="允许真实发布文章")
    parser.add_argument("--confirm-comment", action="store_true",
                        help="允许真实发表评论")
    parser.add_argument("--confirm-social", action="store_true",
                        help="允许真实点赞/收藏/赞同")
    parser.add_argument("--headless", action="store_true",
                        help="无头模式（不显示浏览器窗口）")
    parser.add_argument("--user-data-dir", default=None,
                        help="浏览器用户数据目录（持久化登录态）")
    parser.add_argument("--timeout-ms", type=int, default=60000,
                        help="操作超时（毫秒）")
    parser.add_argument("--max-rounds", type=int, default=10,
                        help="最大对话轮数")
    parser.add_argument("--no-manual", action="store_true",
                        help="忽略所有手册，纯 ReAct 模式（用于对照实验）")

    args = parser.parse_args()

    task = " ".join(args.task) if args.task else input("请输入任务描述: ").strip()
    if not task:
        print("错误：未提供任务描述。")
        sys.exit(1)

    dry_run = not args.no_dry_run

    options = AgentOptions(
        dry_run=dry_run,
        explicit_publish=args.explicit_publish,
        confirm_comment=args.confirm_comment,
        confirm_social=args.confirm_social,
        headless=args.headless,
        user_data_dir=args.user_data_dir or Path(".browser-data/manual-agent"),
        timeout_ms=args.timeout_ms,
        max_rounds=args.max_rounds,
        interaction=CliInteraction(),
        no_manual=args.no_manual,
    )

    agent = Agent(options)
    try:
        mode_desc = 'dry-run (只读)' if args.dry_run else '正式执行'
        if args.no_manual:
            mode_desc += ' | 纯 ReAct（无手册）'
        print(f"\n任务: {task}")
        print(f"模式: {mode_desc}")
        print()
        result = await agent.run(task)
        print(f"\n{'='*60}")
        print(f"状态: {'成功' if result.success else '失败' if result.errors else '需要人工'}")
        print(f"轮数: {result.rounds}")
        print(f"耗时: {result.duration_seconds:.1f}s")
        if result.token_usage:
            print(f"Token: {result.token_usage.get('total', 0)}")
        if result.selectors_used:
            print(f"使用的选择器: {', '.join(result.selectors_used[:10])}")
        if result.errors:
            for e in result.errors[-3:]:
                msg = e.get('error', '')[:200]
                if msg:
                    print(f"错误: {msg}")
        print(f"{'='*60}")
    finally:
        await agent.close()


if __name__ == "__main__":
    asyncio.run(main())
