"""CLI entry point for the Manual-Augmented Browser Agent.

Usage:
    python -m manual_agent.cli "在知乎搜索AI Agent"
    python -m manual_agent.cli --dry-run "在知乎搜索AI Agent"
    python -m manual_agent.cli --headless "在知乎搜索AI Agent并收藏第一篇文章"
    python -m manual_agent.cli candidates list
    python -m manual_agent.cli candidates apply <id>
    python -m manual_agent.cli candidates apply-all
    python -m manual_agent.cli candidates reject <id>
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from manual_agent.agent import Agent, AgentOptions, CliInteraction, CallbackInteraction


def _add_task_args(parser: argparse.ArgumentParser) -> None:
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
    parser.add_argument("--max-rounds", type=int, default=20,
                        help="最大对话轮数")
    parser.add_argument("--no-manual", action="store_true",
                        help="忽略所有手册，纯 ReAct 模式（用于对照实验）")
    parser.add_argument("--keep-open", action="store_true",
                        help="任务结束后保持浏览器打开，方便观察结果")
    parser.add_argument("--auto-apply-manuals", action="store_true",
                        help="任务成功后自动沉淀手册（仅新手册，不覆盖已有手册）")
    parser.add_argument("--non-interactive", action="store_true",
                        help="无人值守：验证码/暂停时不等待 stdin（自动化跑批用）")
    parser.add_argument("--desktop", action="store_true",
                        help="启用桌面应用自动化（Windows UIA，如 WPS Office）")


async def _run_task(args: argparse.Namespace) -> None:
    task = " ".join(args.task) if args.task else input("请输入任务描述: ").strip()
    if not task:
        print("错误：未提供任务描述。")
        sys.exit(1)

    dry_run = not args.no_dry_run

    interaction = CallbackInteraction(
        on_pause=lambda msg, path=None: None,
        on_ask=lambda q: "",
    ) if getattr(args, "non_interactive", False) else CliInteraction()

    options = AgentOptions(
        dry_run=dry_run,
        explicit_publish=args.explicit_publish,
        confirm_comment=args.confirm_comment,
        confirm_social=args.confirm_social,
        headless=args.headless,
        user_data_dir=args.user_data_dir or Path(".browser-data/manual-agent"),
        timeout_ms=args.timeout_ms,
        max_rounds=args.max_rounds,
        interaction=interaction,
        no_manual=args.no_manual,
        auto_apply_manuals=args.auto_apply_manuals,
        enable_desktop=args.desktop,
        keep_open=args.keep_open,
    )

    agent = Agent(options)
    try:
        mode_desc = 'dry-run (只读)' if dry_run else '正式执行'
        if args.no_manual:
            mode_desc += ' | 纯 ReAct（无手册）'
        print(f"\n任务: {task}")
        print(f"模式: {mode_desc}")
        print()
        result = await agent.run(task)
        print(f"\n{'='*60}")
        if result.success:
            status_line = "成功"
        elif result.status == "max_rounds":
            status_line = f"未完全完成（已达 {result.rounds} 轮上限）"
        elif result.errors:
            status_line = "失败"
        else:
            status_line = "未完全完成"
        print(f"状态: {status_line}")
        print(f"轮数: {result.rounds}")
        print(f"耗时: {result.duration_seconds:.1f}s")
        if result.token_usage:
            print(f"Token: {result.token_usage.get('total', 0)}")
        if result.selectors_used:
            print(f"使用的选择器: {', '.join(result.selectors_used[:10])}")
        if result.mode.startswith("capability:") and result.results:
            data = (result.results[0] or {}).get("data") or {}
            docx_path = data.get("docx_path")
            pdf_path = data.get("pdf_path")
            result_path = data.get("result_path")
            if docx_path:
                print(f"DOCX: {docx_path}")
            if pdf_path:
                print(f"PDF: {pdf_path}")
            if result_path:
                print(f"结果JSON: {result_path}")
        if result.candidates_created:
            print(f"\n沉淀了 {len(result.candidates_created)} 个手册候选：")
            for c in result.candidates_created:
                name = c.get("target_manual", "?")
                summary = c.get("summary", "")[:60]
                cid = c.get("candidate_id", "")[:8]
                print(f"  - {name}: {summary}  (id: {cid})")
            if not args.auto_apply_manuals:
                print("  运行 'python -m manual_agent.cli candidates list' 查看详情")
        if result.errors:
            for e in result.errors[-3:]:
                msg = e.get('error', '')[:200]
                if msg:
                    print(f"错误: {msg}")
        print(f"{'='*60}")
    finally:
        if args.keep_open:
            input("浏览器保持打开中，按 Enter 退出程序（浏览器窗口不会被关闭）...")
        await agent.close()


def _candidates_list(manager) -> None:
    candidates = manager.list(include_resolved=False)
    if not candidates:
        print("没有待处理的手册候选。")
        return
    print(f"共 {len(candidates)} 个待处理候选:\n")
    for c in candidates:
        cid = c["candidate_id"][:8]
        name = c.get("target_manual", "?")
        summary = c.get("summary", "")[:60]
        conf = c.get("confidence", 0)
        print(f"  [{cid}] {name}  (置信度: {conf:.0%})")
        print(f"    {summary}")
    print(f"\n使用 'python -m manual_agent.cli candidates apply <id>' 应用")
    print(f"使用 'python -m manual_agent.cli candidates apply-all' 应用全部")


def _candidates_apply(manager, candidate_id_prefix: str) -> None:
    candidates = manager.list(include_resolved=True)
    matches = [c for c in candidates if c["candidate_id"].startswith(candidate_id_prefix)]
    if not matches:
        print(f"未找到 ID 以 '{candidate_id_prefix}' 开头的候选。")
        sys.exit(1)
    if len(matches) > 1:
        print(f"ID 前缀 '{candidate_id_prefix}' 匹配到多个候选，请提供更长的前缀。")
        sys.exit(1)
    candidate = matches[0]
    if candidate["status"] != "pending":
        print(f"候选 {candidate_id_prefix} 状态为 {candidate['status']}，无法应用。")
        sys.exit(1)
    result = manager.apply(candidate["candidate_id"])
    path = result.get("applied_path", "?")
    if isinstance(path, list):
        print(f"已应用 {len(path)} 个手册:")
        for p in path:
            print(f"  - {p}")
    else:
        print(f"已应用: {path}")


def _candidates_apply_all(manager) -> None:
    candidates = manager.list(include_resolved=False)
    if not candidates:
        print("没有待处理的候选。")
        return
    applied = 0
    for c in candidates:
        try:
            result = manager.apply(c["candidate_id"])
            path = result.get("applied_path", "?")
            if isinstance(path, list):
                print(f"  [{c['candidate_id'][:8]}] 已应用 {len(path)} 个手册")
                for p in path:
                    print(f"    - {p}")
            else:
                print(f"  [{c['candidate_id'][:8]}] 已应用: {path}")
            applied += 1
        except Exception as e:
            print(f"  [{c['candidate_id'][:8]}] 失败: {e}")
    print(f"\n共应用 {applied}/{len(candidates)} 个候选。")


def _candidates_reject(manager, candidate_id_prefix: str, reason: str | None = None) -> None:
    candidates = manager.list(include_resolved=True)
    matches = [c for c in candidates if c["candidate_id"].startswith(candidate_id_prefix)]
    if not matches:
        print(f"未找到 ID 以 '{candidate_id_prefix}' 开头的候选。")
        sys.exit(1)
    if len(matches) > 1:
        print(f"ID 前缀 '{candidate_id_prefix}' 匹配到多个候选，请提供更长的前缀。")
        sys.exit(1)
    candidate = matches[0]
    if candidate["status"] != "pending":
        print(f"候选 {candidate_id_prefix} 状态为 {candidate['status']}，无法拒绝。")
        sys.exit(1)
    manager.reject(candidate["candidate_id"], reason)
    print(f"已拒绝: {candidate_id_prefix}")


async def main():
    # Check if the first real argument is "candidates" — if so, route to the
    # candidates subcommand.  Otherwise parse as a normal task run.
    raw_args = sys.argv[1:]
    is_candidates = len(raw_args) > 0 and raw_args[0] == "candidates"

    if is_candidates:
        parser = argparse.ArgumentParser(description="手册候选管理")
        sub = parser.add_subparsers(dest="action")
        sub.add_parser("list", help="列出待处理候选")
        ap = sub.add_parser("apply", help="应用一个候选")
        ap.add_argument("id", help="候选 ID（前缀匹配）")
        sub.add_parser("apply-all", help="应用所有待处理候选")
        rj = sub.add_parser("reject", help="拒绝一个候选")
        rj.add_argument("id", help="候选 ID（前缀匹配）")
        rj.add_argument("--reason", default=None, help="拒绝原因")

        args = parser.parse_args(raw_args[1:])

        from manual_agent.manual_candidate import ManualCandidateManager
        from manual_agent.manual_manager import ManualManager
        from manual_agent.agent import PROJECT_ROOT
        manager = ManualCandidateManager(
            log_path=PROJECT_ROOT / "logs" / "manual_candidates.jsonl",
            status_path=PROJECT_ROOT / "logs" / "manual_candidate_status.json",
            manual_manager=ManualManager(PROJECT_ROOT / "manuals"),
        )
        if args.action == "list":
            _candidates_list(manager)
        elif args.action == "apply":
            _candidates_apply(manager, args.id)
        elif args.action == "apply-all":
            _candidates_apply_all(manager)
        elif args.action == "reject":
            _candidates_reject(manager, args.id, args.reason)
        else:
            parser.print_help()
        return

    # Normal task runner
    parser = argparse.ArgumentParser(
        description="Manual-Augmented Browser Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m manual_agent.cli "在知乎搜索AI Agent"
  python -m manual_agent.cli --dry-run "在知乎搜索AI Agent并收藏第一篇文章"
  python -m manual_agent.cli --explicit-publish --no-dry-run "在知乎发布一篇关于AI的文章"
  python -m manual_agent.cli --headless "打开GitHub"
  python -m manual_agent.cli candidates list
  python -m manual_agent.cli candidates apply-all
""",
    )
    _add_task_args(parser)
    args = parser.parse_args(raw_args)
    await _run_task(args)


if __name__ == "__main__":
    asyncio.run(main())
