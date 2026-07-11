"""WPS stage-2 benchmark via intent manuals (not a manuals/ orchestration YAML).

Chains: open_writer → new_document → write_content → format intents → save → export PDF.
Lives in experiments/ so manuals/ only holds one-intent units for Agent matching.

Usage (conda env manual-agent):

  set PYTHONPATH=src
  python experiments/wps_stage2_run.py --dry-run
  python experiments/wps_stage2_run.py
  python experiments/wps_stage2_run.py --basename my_article --save-dir artifacts/wps
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.manual_executor import ManualRunner, ManualRunConfig  # noqa: E402
from manual_agent.manual_manager import ManualManager  # noqa: E402

DEFAULT_TITLE = "AI Agent 如何改变桌面自动化"
DEFAULT_BODY = """这是一篇由操作手册增强型 GUI Agent 自动填写的测试文章。

它用于验证桌面自动化、操作手册执行、日志记录和安全 dry-run 机制。

主要内容包括：
手册优先执行路径
键盘与 UIA 组合策略
保存与导出 PDF"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="WPS stage-2 experiment benchmark")
    p.add_argument("--dry-run", action="store_true", help="Skip real save/export")
    p.add_argument("--title", default=None)
    p.add_argument("--body", default=None)
    p.add_argument("--basename", default="stage2_demo")
    p.add_argument("--save-dir", default="artifacts/wps")
    p.add_argument("--exe", default=None, help="Optional wps.exe path")
    p.add_argument(
        "--json-out",
        default="logs/wps_stage2_result.json",
        help="Write run metrics JSON here",
    )
    return p.parse_args()


async def main_async(args: argparse.Namespace) -> int:
    save_dir = Path(args.save_dir)
    save_dir.mkdir(parents=True, exist_ok=True)
    Path("logs").mkdir(exist_ok=True)
    Path("logs/screenshots").mkdir(parents=True, exist_ok=True)

    save_path = str((save_dir / f"{args.basename}.docx").resolve())
    pdf_path = str((save_dir / f"{args.basename}.pdf").resolve())
    title = args.title or DEFAULT_TITLE
    body = args.body or DEFAULT_BODY

    desktop = DesktopTool(
        DesktopToolConfig(
            observe_max_depth=12,
            observe_max_controls=2000,
            screenshot_dir=Path("logs/screenshots"),
        )
    )
    runner = ManualRunner(
        browser=None,
        desktop=desktop,
        manual_manager=ManualManager(manual_dir=ROOT / "manuals"),
        config=ManualRunConfig(
            screenshot_dir=Path("logs/screenshots"),
            step_log_path=Path("logs/wps_stage2_steps.jsonl"),
            detect_human_blockers=False,
        ),
    )

    dry_run = bool(args.dry_run)
    pipeline = [
        ("open_writer", "wps/open_writer", {"exe": args.exe} if args.exe else {}),
        ("new_document", "wps/new_document", {}),
        ("write_content", "wps/write_content", {"title": title, "body": body}),
        ("apply_bold_title", "wps/apply_bold", {"line": 1}),
        ("set_center_line3", "wps/set_alignment", {"line": 3, "alignment": "center"}),
        ("apply_list_line4", "wps/apply_list", {"line": 4}),
        ("grow_font_line2", "wps/grow_font", {"line": 2}),
        (
            "save_document",
            "wps/save_document",
            {"save_path": save_path, "file_type": "docx"},
        ),
        (
            "export_pdf",
            "wps/export_pdf",
            {"pdf_path": pdf_path, "file_type": "pdf"},
        ),
    ]

    t0 = time.perf_counter()
    steps_out: list[dict] = []
    failed_step = None
    error_message = None
    success = True

    for step_name, manual_name, manual_args in pipeline:
        # dry-run: still open/write/format; skip only save/export side effects via manual safety
        result = await runner.run(manual_name, args=manual_args, dry_run=dry_run)
        steps_out.append(
            {
                "step_name": step_name,
                "manual": manual_name,
                "success": result.success,
                "status": result.status,
                "skipped_steps": result.skipped_steps,
                "error_message": result.error_message,
                "failed_step": result.failed_step,
            }
        )
        if not result.success:
            success = False
            failed_step = step_name
            error_message = result.error_message or result.status
            break

    elapsed = time.perf_counter() - t0
    metrics = {
        "success": success,
        "status": "success" if success else "failed",
        "dry_run": dry_run,
        "benchmark": "experiments/wps_stage2_run.py",
        "failed_step": failed_step,
        "error_message": error_message,
        "elapsed_s": round(elapsed, 3),
        "step_count": len(steps_out),
        "llm_tokens": 0,
        "save_path": save_path,
        "pdf_path": pdf_path,
        "docx_exists": Path(save_path).is_file(),
        "pdf_exists": Path(pdf_path).is_file(),
        "steps": steps_out,
    }
    out = Path(args.json_out)
    out.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print(f"\nWrote {out}")
    if success:
        print("PASS: stage-2 experiment benchmark succeeded")
        return 0
    print(f"FAIL: {error_message}")
    return 1


def main() -> int:
    return asyncio.run(main_async(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
