"""WPS stage-2 benchmark via intent manuals.

二阶段目标：打开 WPS → 新建文字 → 写基础报告 → 段落编辑/格式设置 → 保存 docx → 导出 PDF → OOXML 验证。
不经过 Planner（0 Token），直接串联 WPS intent 手册。

Usage:

  set PYTHONPATH=src
  python experiments/wps_stage2_run.py --list-only
  python experiments/wps_stage2_run.py --basename stage2_report_v1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from manual_agent.desktop_tool import DesktopTool, DesktopToolConfig  # noqa: E402
from manual_agent.manual_executor import ManualRunner, ManualRunConfig  # noqa: E402
from manual_agent.manual_manager import ManualManager  # noqa: E402
from wps_report_basics_benchmark import (  # noqa: E402
    build_pipeline,
    clean_basename,
    evaluate_docx,
    failed_check_names,
    inspect_docx,
    remove_existing_file,
    validate_pdf,
)


def kill_wps_processes() -> None:
    subprocess.run(
        ["taskkill", "/IM", "wps.exe", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    time.sleep(1.0)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WPS stage-2 report benchmark")
    parser.add_argument("--dry-run", action="store_true", help="Run manuals with dry_run=True; save/export skipped by manuals")
    parser.add_argument("--list-only", action="store_true", help="Print pipeline and exit")
    parser.add_argument("--overwrite", action="store_true", help="Delete existing target docx/pdf before running")
    parser.add_argument("--fresh-wps", action="store_true", help="Close existing wps.exe before running to avoid multi-tab contamination")
    parser.add_argument("--basename", default="stage2_report")
    parser.add_argument("--save-dir", default="artifacts/wps")
    parser.add_argument("--exe", default=None, help="Optional wps.exe path")
    parser.add_argument("--json-out", default="logs/wps_stage2_result.json")
    parser.add_argument("--steps-log", default="logs/wps_stage2_steps.jsonl")
    return parser.parse_args()


async def main_async(args: argparse.Namespace) -> int:
    out = Path(args.json_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        basename = clean_basename(args.basename)
    except ValueError as exc:
        message = str(exc)
        if not args.list_only:
            out.write_text(json.dumps({"success": False, "status": "failed", "error_message": message}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(message)
        return 3
    save_dir = Path(args.save_dir)
    save_path = (save_dir / f"{basename}.docx").resolve()
    pdf_path = (save_dir / f"{basename}.pdf").resolve()
    pipeline = build_pipeline(str(save_path), str(pdf_path), args.exe, profile="full")

    if args.list_only:
        print("Pipeline steps:")
        for index, (name, manual, manual_args) in enumerate(pipeline, 1):
            print(f"  {index:2}. {name:22} -> {manual}")
            if manual_args:
                print(f"      args: {manual_args}")
        return 0

    Path("logs").mkdir(exist_ok=True)
    Path("logs/screenshots").mkdir(parents=True, exist_ok=True)
    save_dir.mkdir(parents=True, exist_ok=True)
    for path in (save_path, pdf_path):
        if path.exists() and not args.overwrite and not args.dry_run:
            message = f"target exists: {path}; pass --overwrite or choose --basename"
            out.write_text(json.dumps({"success": False, "status": "failed", "error_message": message}, ensure_ascii=False, indent=2), encoding="utf-8")
            print(message)
            return 3

    if args.fresh_wps:
        kill_wps_processes()

    for path in (save_path, pdf_path):
        if path.exists() and args.overwrite and not args.dry_run:
            message = remove_existing_file(path)
            if message:
                out.write_text(json.dumps({"success": False, "status": "failed", "error_message": message}, ensure_ascii=False, indent=2), encoding="utf-8")
                print(message)
                return 3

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
            step_log_path=Path(args.steps_log),
            detect_human_blockers=False,
        ),
    )

    t0 = time.perf_counter()
    steps_out: list[dict[str, Any]] = []
    manual_success = True
    failed_step = None
    error_message = None

    for step_name, manual_name, manual_args in pipeline:
        try:
            result = await runner.run(manual_name, args=manual_args, dry_run=args.dry_run)
            step_success = result.success
            step_status = result.status
            step_error = result.error_message
            step_failed = result.failed_step
            skipped_steps = result.skipped_steps
        except Exception as exc:
            step_success = False
            step_status = "failed"
            step_error = f"{type(exc).__name__}: {exc}"
            step_failed = None
            skipped_steps = []
        steps_out.append(
            {
                "step_name": step_name,
                "manual": manual_name,
                "args": manual_args,
                "success": step_success,
                "status": step_status,
                "skipped_steps": skipped_steps,
                "error_message": step_error,
                "failed_step": step_failed,
            }
        )
        print(f"[{'OK' if step_success else 'FAIL'}] {step_name} ({manual_name})")
        if not step_success:
            manual_success = False
            failed_step = step_name
            error_message = step_error or step_status
            break

    checks: list[dict[str, Any]] = []
    ooxml_success: bool | None = None
    note: str | None = None
    if args.dry_run:
        ooxml_success = None
        if manual_success:
            note = "dry_run completed; OOXML/PDF checks skipped"
    elif manual_success and save_path.is_file():
        try:
            ooxml = inspect_docx(save_path)
            checks = evaluate_docx(ooxml, profile="full")
            ooxml_success = all(check.get("ok") for check in checks)
            if not ooxml_success:
                failed = failed_check_names(checks)
                error_message = error_message or f"OOXML checks failed ({len(failed)}/{len(checks)}): {', '.join(failed)}"
        except Exception as exc:
            ooxml_success = False
            error_message = f"OOXML check failed: {type(exc).__name__}: {exc}"
    elif manual_success:
        ooxml_success = False
        error_message = f"saved docx not found: {save_path}"

    pdf_check = None if args.dry_run else validate_pdf(pdf_path)
    if not args.dry_run and manual_success and ooxml_success and not (pdf_check or {}).get("ok"):
        error_message = error_message or f"PDF validation failed: {pdf_check}"
    success = bool(
        manual_success
        and (args.dry_run or ooxml_success)
        and (args.dry_run or (pdf_check or {}).get("ok"))
    )
    elapsed = time.perf_counter() - t0
    metrics: dict[str, Any] = {
        "success": success,
        "status": "success" if success else "failed",
        "manual_success": manual_success,
        "ooxml_success": ooxml_success,
        "pdf_success": None if args.dry_run else bool((pdf_check or {}).get("ok")),
        "dry_run": args.dry_run,
        "benchmark": "experiments/wps_stage2_run.py",
        "failed_step": failed_step,
        "error_message": error_message,
        "note": note,
        "elapsed_s": round(elapsed, 3),
        "step_count": len(steps_out),
        "llm_tokens": 0,
        "save_path": str(save_path),
        "pdf_path": str(pdf_path),
        "docx_exists": save_path.is_file(),
        "pdf_exists": pdf_path.is_file(),
        "pdf_check": pdf_check,
        "check_ok_count": sum(1 for check in checks if check.get("ok")),
        "check_count": len(checks),
        "checks": checks,
        "steps": steps_out,
    }
    out.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: metrics[k] for k in metrics if k not in ("steps", "checks")}, ensure_ascii=False, indent=2))
    print(f"\nWrote {out}")
    return 0 if metrics["success"] else 1


def main() -> int:
    return asyncio.run(main_async(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
