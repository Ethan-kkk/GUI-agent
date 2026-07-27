"""Executor — deterministic step dispatcher for the Agent.

Takes a plan step (from Planner) and runs it. Does NOT call the LLM.
Two step types:
  type="manual" → manual_run → ManualRunner → BrowserTool
  type="tool"   → directly calls BrowserTool primitive

Returns ExecutionResult with a StepStatus enum that the Agent loop uses to decide:
  OK       → continue to next step
  BLOCKED  → pause, wait for human, then re-plan
  NEEDS_INPUT → ask user a question, then re-plan
  FAILED   → record error, re-plan
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from manual_agent.browser_tool import BrowserTool
from manual_agent.desktop_tool import DesktopTool
from manual_agent.evaluator import StepLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_executor import ManualRunConfig, ManualRunner
from manual_agent.manual_manager import ManualManager


OBSERVE_MAX_TEXT_CHARS = 6000
OBSERVE_MAX_ELEMENTS = 120
GET_ELEMENT_STATE_TIMEOUT_MS = 5000


# ── Status ───────────────────────────────────────────────────────────────────

class StepStatus(Enum):
    OK = "ok"
    BLOCKED = "blocked"          # login, captcha, anti-bot — needs human
    NEEDS_INPUT = "needs_input"  # task missing info — needs user clarification
    FAILED = "failed"            # technical error (selector not found, timeout, etc.)


# ── Result ───────────────────────────────────────────────────────────────────

@dataclass
class ExecutionResult:
    status: StepStatus
    message: str = ""
    screenshot_path: Path | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    selectors_used: list[str] = field(default_factory=list)
    candidate_created: str | None = None  # candidate_id if a fallback was promoted


# ── Executor ─────────────────────────────────────────────────────────────────

class Executor:
    """Execute plan steps deterministically. No LLM in the loop."""

    def __init__(
        self,
        browser: BrowserTool | None = None,
        manual_manager: ManualManager | None = None,
        candidate_manager: Any = None,
        step_log_path: Path | None = None,
        screenshot_dir: Path | None = None,
        timeout_ms: int = 60000,
        desktop: DesktopTool | None = None,
    ) -> None:
        self.browser = browser
        self.desktop = desktop
        self.manual_manager = manual_manager or ManualManager()
        self.candidate_manager = candidate_manager
        self.step_logger = StepLogger(step_log_path or Path("logs/agent_steps.jsonl"))
        self.screenshot_dir = screenshot_dir or Path("logs/screenshots")
        self.timeout_ms = timeout_ms
        self.logger = setup_logger(__name__)
        self._last_page_url: str | None = None

    def _ensure_desktop(self) -> DesktopTool:
        if self.desktop is None:
            self.desktop = DesktopTool()
        return self.desktop

    # Site built-in AI illustration UIs — agent must use generate_image / manual upload instead.
    # Keep this tight: do NOT block "创作助手" alone (closing the sidebar is legitimate).
    _SITE_AI_IMAGE_CLICK_BLOCKLIST = (
        "ai配图",
        "智能配图",
        "一键配图",
        "ai 配图",
    )

    def _blocked_site_ai_image_click(
        self,
        *,
        text: str = "",
        class_contains: str | None = None,
        selector: str = "",
    ) -> ExecutionResult | None:
        """Reject clicks that open third-party page AI-image panels."""
        blob = " ".join(
            x for x in (text or "", class_contains or "", selector or "") if x
        ).lower()
        if not blob:
            return None
        # Don't block generic "上传图片" alone — manual may need it; only AI 配图 style entries.
        hit = next((k for k in self._SITE_AI_IMAGE_CLICK_BLOCKLIST if k in blob), None)
        if not hit:
            return None
        msg = (
            f"已拦截站内配图入口点击（匹配「{hit}」）。"
            "配图请用 generate_image 或 zhihu/publish_article 的 image_prompt/image_path，"
            "不要操作页面「AI配图/创作助手」面板。"
        )
        self.logger.warning(msg)
        return ExecutionResult(status=StepStatus.FAILED, message=msg)

    async def execute(
        self,
        step: dict[str, Any],
        context: Any = None,  # AgentContext
        options: Any = None,  # AgentOptions
    ) -> ExecutionResult:
        """Execute a single plan step (legacy batch-step interface)."""
        step_type = step.get("type", "tool")
        step_name = step.get("manual_name") or step.get("tool", "unknown")
        self.logger.info(f"Executing step: {step_name} (type={step_type})")

        try:
            if step_type == "manual":
                return await self._execute_manual(step, context, options)
            elif step_type == "tool":
                return await self._execute_tool(step, context, options)
            else:
                return ExecutionResult(
                    status=StepStatus.FAILED,
                    message=f"Unknown step type: {step_type}",
                )
        except Exception as exc:
            self.logger.error(f"Step '{step_name}' failed with exception: {exc}")
            screenshot_path = await self._take_failure_screenshot(step_name)
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=str(exc),
                screenshot_path=screenshot_path,
            )

    async def execute_action(
        self,
        action: Any,  # planner.Action
        options: Any = None,
    ) -> dict[str, Any]:
        """Execute ONE ReAct action and return a result dict for the trace.

        For tool and manual actions, automatically observes the page afterward
        so the planner always has fresh page state information.

        Returns:
            {status: "ok"|"blocked"|"needs_input"|"failed",
             error: str, snapshot: {...}|None, metadata: {...}}
        """
        atype = action.action_type
        try:
            if atype == "observe":
                if self.browser is not None:
                    await self.browser.start()
                    snap = await self.browser.observe(
                        max_text_chars=OBSERVE_MAX_TEXT_CHARS,
                        max_elements=OBSERVE_MAX_ELEMENTS,
                    )
                    return {"status": "ok", "snapshot": snap}
                return {"status": "ok", "snapshot": None, "message": "No browser available for observe"}

            if atype == "tool":
                # In dry_run mode, skip tools that have side effects
                SIDE_EFFECT_TOOLS = {
                    "browser_click_selector",
                    "browser_click_text",
                    "browser_click_text_ref",
                    "browser_fill_selector",
                    "browser_fill_text_ref",
                    "browser_press",
                    "generate_image",
                }
                is_dry = getattr(options, "dry_run", False) if options else False
                if is_dry and action.tool in SIDE_EFFECT_TOOLS:
                    self.logger.info(f"dry_run: would execute {action.tool} args={action.args}")
                    return {
                        "status": "dry_run_skipped",
                        "tool": action.tool,
                        "args": action.args,
                        "message": f"[dry_run] 跳过有副作用的工具 {action.tool}",
                    }

                step = {"type": "tool", "tool": action.tool, "args": action.args}
                result = await self.execute(step, None, options)
                trace = self._result_to_trace(result)
                # Auto-observe after side-effect tools so planner sees fresh state
                if action.tool in ("browser_open_url", "browser_click_selector",
                                   "browser_click_text", "browser_click_text_ref",
                                   "browser_press", "browser_fill_selector",
                                   "browser_fill_text_ref"):
                    import asyncio
                    await asyncio.sleep(0.3)  # let animations/transitions settle
                    try:
                        snap = await self.browser.observe(
                            max_text_chars=OBSERVE_MAX_TEXT_CHARS,
                            max_elements=OBSERVE_MAX_ELEMENTS,
                        )
                        trace["snapshot"] = snap
                    except Exception:
                        pass  # observe failed — still return the action result
                return trace

            if atype == "manual":
                step = {
                    "type": "manual",
                    "manual_name": action.manual_name,
                    "args": action.manual_args,
                    "dry_run": action.dry_run,
                }
                result = await self.execute(step, None, options)
                trace = self._result_to_trace(result)
                # Auto-observe after manual so planner can verify result
                import asyncio
                await asyncio.sleep(0.3)
                if self.browser is not None:
                    try:
                        snap = await self.browser.observe(
                        max_text_chars=OBSERVE_MAX_TEXT_CHARS,
                        max_elements=OBSERVE_MAX_ELEMENTS,
                    )
                        trace["snapshot"] = snap
                    except Exception:
                        pass
                return trace

            if atype == "done":
                return {"status": "ok", "done": True}

            if atype == "clarify":
                return {"status": "needs_input", "question": action.question}

            return {"status": "failed", "error": f"Unknown action type: {atype}"}
        except Exception as exc:
            self.logger.error(f"Action '{atype}' failed: {exc}")
            screenshot_path = await self._take_failure_screenshot(atype)
            return {
                "status": "failed",
                "error": str(exc),
                "screenshot_path": str(screenshot_path) if screenshot_path else None,
            }

    def _result_to_trace(self, result: ExecutionResult) -> dict[str, Any]:
        """Convert ExecutionResult (legacy) into a trace dict for ReAct."""
        # If the manual had dry_run steps that were skipped, surface that clearly
        meta = result.metadata if isinstance(result.metadata, dict) else {}
        if meta.get("_dry_run") and meta.get("_skipped_steps"):
            return {
                "status": "dry_run_skipped",
                "message": f"[dry_run] 以下步骤被跳过: {', '.join(meta['_skipped_steps'])}",
                "metadata": result.metadata,
            }

        status_map = {
            StepStatus.OK: "ok",
            StepStatus.BLOCKED: "blocked",
            StepStatus.NEEDS_INPUT: "needs_input",
            StepStatus.FAILED: "failed",
        }
        out: dict[str, Any] = {
            "status": status_map.get(result.status, "failed"),
            "message": result.message,
        }
        if result.status == StepStatus.FAILED and result.message:
            out["error"] = result.message
        if result.metadata:
            # If this was an observe, surface the snapshot directly
            if isinstance(result.metadata, dict) and "snapshot" in result.metadata:
                out["snapshot"] = result.metadata["snapshot"]
            else:
                out["metadata"] = result.metadata
        return out

    # ── internal dispatch ────────────────────────────────────────────────

    async def _execute_manual(
        self,
        step: dict[str, Any],
        context: Any,
        options: Any,
    ) -> ExecutionResult:
        manual_name = step.get("manual_name", "")
        if not manual_name:
            return ExecutionResult(status=StepStatus.FAILED, message="Manual step missing manual_name")

        args = step.get("args", {})
        dry_run = step.get("dry_run", True)
        if options is not None:
            dry_run = getattr(options, "dry_run", dry_run)

        # Inject user inputs
        if context is not None and context.user_inputs:
            # Use the most recent user input if the manual needs content
            if "title" not in args and "body" not in args:
                pass  # Don't auto-inject — manual args should be explicit
            for ui in context.user_inputs:
                if "title" in args and isinstance(args["title"], str) and not args["title"].strip():
                    args["title"] = ui
                    break

        # Resolve manual path
        manual_path = self.manual_manager.resolve_manual_path(manual_name)

        # Build ManualRunConfig
        config = ManualRunConfig(
            timeout_ms=self.timeout_ms,
            screenshot_dir=Path(self.screenshot_dir),
            step_log_path=Path(self.step_logger.log_path) if getattr(self.step_logger, "log_path", None) else Path("logs/agent_steps.jsonl"),
        )

        runner = ManualRunner(
            browser=self.browser,
            desktop=self.desktop,
            manual_manager=self.manual_manager,
            step_logger=self.step_logger,
            candidate_manager=self.candidate_manager,
            config=config,
        )

        result = await runner.run(manual_name, args=args, dry_run=dry_run)

        # Map ManualRunResult -> ExecutionResult
        if result.needs_human:
            return ExecutionResult(
                status=StepStatus.BLOCKED,
                message=result.resume_hint or "需要人工处理",
                screenshot_path=Path(result.screenshot_path) if result.screenshot_path else None,
                metadata=result.outputs,
                selectors_used=result.selectors_used,
            )

        if not result.success:
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=result.error_message or f"Manual '{manual_name}' failed at step: {result.failed_step}",
                metadata=result.outputs,
                selectors_used=result.selectors_used,
            )

        # Include dry_run info in metadata so _result_to_trace can detect it
        out_meta = dict(result.outputs)
        if result.dry_run and result.skipped_steps:
            out_meta["_dry_run"] = True
            out_meta["_skipped_steps"] = result.skipped_steps

        return ExecutionResult(
            status=StepStatus.OK,
            metadata=out_meta,
            selectors_used=result.selectors_used,
        )

    async def _execute_tool(
        self,
        step: dict[str, Any],
        context: Any,
        options: Any,
    ) -> ExecutionResult:
        tool_name = step.get("tool", "")
        if not tool_name:
            return ExecutionResult(status=StepStatus.FAILED, message="Tool step missing tool name")

        args = step.get("args", {})

        if str(tool_name).startswith("desktop_"):
            return await self._execute_desktop_tool(tool_name, args)

        # Browser tools — lazily start browser on first use
        if self.browser is None:
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=f"BrowserTool required for {tool_name}",
            )

        await self.browser.start()

        # Route to BrowserTool method
        if tool_name == "browser_open_url":
            url = args.get("url", "")
            opened = await self.browser.open_page(url)
            self._last_page_url = opened
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"url": opened},
            )

        elif tool_name == "browser_observe":
            snapshot = await self.browser.observe(
                max_text_chars=args.get("max_text_chars", OBSERVE_MAX_TEXT_CHARS),
                max_elements=args.get("max_elements", OBSERVE_MAX_ELEMENTS),
            )
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"snapshot": snapshot},
            )

        elif tool_name == "browser_click_text":
            text = args.get("text", "")
            blocked = self._blocked_site_ai_image_click(text=text)
            if blocked:
                return blocked
            exact = args.get("exact", False)
            await self.browser.click_text(text, exact=exact)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"selector_used": f"get_by_text:{text}"},
                selectors_used=[f"get_by_text:{text}"],
            )

        elif tool_name == "browser_click_text_ref":
            text = args.get("text", "")
            blocked = self._blocked_site_ai_image_click(
                text=text,
                class_contains=args.get("class_contains"),
            )
            if blocked:
                return blocked
            info = await self.browser.click_by_text(
                text,
                class_contains=args.get("class_contains"),
                intent=args.get("intent"),
            )
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"clicked_text": text, "element_info": info},
                selectors_used=[f"text_ref:{text}"],
            )

        elif tool_name == "browser_click_selector":
            selector = args.get("selector", "")
            blocked = self._blocked_site_ai_image_click(selector=selector)
            if blocked:
                return blocked
            await self.browser.click(selector)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"selector_used": selector},
                selectors_used=[selector],
            )

        elif tool_name == "browser_fill_text_ref":
            value = args.get("value", "")
            info = await self.browser.fill_by_text_ref(
                value,
                text=args.get("text", ""),
                placeholder_contains=args.get("placeholder_contains", ""),
                class_contains=args.get("class_contains", ""),
                element_index=args.get("element_index"),
            )
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"fill_text_ref": info},
                selectors_used=[info.get("selector", "")],
            )

        elif tool_name == "browser_fill_selector":
            selector = args.get("selector", "")
            value = args.get("value", "")
            await self.browser.fill(selector, value)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"selector_used": selector, "text_length": len(value)},
                selectors_used=[selector],
            )

        elif tool_name == "browser_press":
            key = args.get("key", "")
            await self.browser.press(key)
            return ExecutionResult(status=StepStatus.OK)

        elif tool_name == "browser_wait_for_selector":
            selector = args.get("selector", "")
            await self.browser.wait_for(selector)
            return ExecutionResult(
                status=StepStatus.OK,
                selectors_used=[selector],
            )

        elif tool_name == "browser_get_element_state":
            selector = args.get("selector", "")
            timeout_ms = args.get("timeout_ms", GET_ELEMENT_STATE_TIMEOUT_MS)
            state = await self.browser.get_element_state(selector, timeout_ms=timeout_ms)
            return ExecutionResult(
                status=StepStatus.OK,
                metadata={"element_state": state},
            )

        elif tool_name == "browser_screenshot":
            path = args.get("path", str(self.screenshot_dir / f"step_{id(step)}.png"))
            await self.browser.screenshot(path)
            return ExecutionResult(
                status=StepStatus.OK,
                screenshot_path=Path(path),
            )

        elif tool_name == "browser_detect_blockers":
            blockers = await self.browser.detect_blockers()
            if blockers.get("needs_human"):
                hint = blockers.get("resume_hint", "需要人工处理")
                return ExecutionResult(
                    status=StepStatus.BLOCKED,
                    message=hint,
                )
            return ExecutionResult(status=StepStatus.OK)

        elif tool_name == "generate_image":
            from manual_agent.image_tool import get_image_tool

            prompt = args.get("prompt", "")
            if not prompt:
                return ExecutionResult(
                    status=StepStatus.FAILED,
                    message="generate_image missing prompt",
                )
            size = args.get("size", "1024x1024")
            quality = args.get("quality", "standard")
            output_path = args.get("output_path")

            is_dry = getattr(options, "dry_run", False) if options else False
            if is_dry:
                return ExecutionResult(
                    status=StepStatus.OK,
                    message=f"[dry_run] 跳过生成图片: {prompt[:80]}",
                    metadata={"prompt": prompt, "size": size, "skipped": True},
                )

            tool = get_image_tool()
            try:
                import asyncio as _asyncio
                result = await _asyncio.to_thread(
                    tool.generate_image,
                    str(prompt),
                    size=str(size),
                    quality=str(quality),
                    output_path=str(output_path) if output_path else None,
                )
                if result.get("ok"):
                    return ExecutionResult(
                        status=StepStatus.OK,
                        metadata={"image_path": result.get("path"), "prompt": prompt},
                    )
                return ExecutionResult(
                    status=StepStatus.FAILED,
                    message=result.get("error", "Image generation failed"),
                )
            except Exception as exc:
                return ExecutionResult(
                    status=StepStatus.FAILED,
                    message=str(exc),
                )

        else:
            return ExecutionResult(
                status=StepStatus.FAILED,
                message=f"Unknown browser tool: {tool_name}",
            )

    async def _execute_desktop_tool(self, tool_name: str, args: dict[str, Any]) -> ExecutionResult:
        import asyncio

        desktop = self._ensure_desktop()
        timeout_s = float(args.get("timeout_s") or max(self.timeout_ms / 1000.0, 1.0))

        def _call() -> dict[str, Any]:
            if tool_name == "desktop_open_app":
                app = args.get("app") or "wps_writer"
                if app in ("wps_writer", "wps", "wps_office"):
                    from manual_agent.wps_app import open_wps_writer
                    return open_wps_writer(
                        desktop,
                        path=args.get("exe") or args.get("path"),
                        attach_existing=bool(args.get("attach_existing", True)),
                        ensure_document=bool(args.get("ensure_document", True)),
                    )
                path = args.get("exe") or args.get("path")
                if not path:
                    raise ValueError("desktop_open_app requires path/exe")
                return desktop.open_app(path, attach_existing=bool(args.get("attach_existing", True)))
            if tool_name == "desktop_attach_window":
                from manual_agent.wps_app import wps_window_score
                return desktop.attach_window(
                    name_re=args.get("name_re") or args.get("window_name_re") or r"WPS Office|WPS文字|WPS 文字",
                    timeout_s=timeout_s,
                    _score_fn=wps_window_score,
                )
            if tool_name == "desktop_observe":
                return desktop.observe(
                    max_depth=args.get("max_depth"),
                    max_controls=args.get("max_controls"),
                )
            if tool_name == "desktop_click":
                if args.get("selector"):
                    return desktop.click(str(args["selector"]), timeout_s=timeout_s)
                return desktop.click_name(
                    str(args.get("name") or args.get("text") or ""),
                    control_type=args.get("control_type"),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_type_text":
                return desktop.type_text(
                    str(args.get("text") or args.get("value") or ""),
                    selector=args.get("selector"),
                    clear=bool(args.get("clear", False)),
                    focus_document_first=bool(args.get("focus_document_first", False)),
                )
            if tool_name == "desktop_press":
                return desktop.press(str(args.get("key") or args.get("keys") or ""))
            if tool_name == "desktop_wait_for_name":
                return desktop.wait_for_name(
                    str(args.get("name") or args.get("text") or ""),
                    control_type=args.get("control_type"),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_save_as":
                from manual_agent.wps_app import WPS_SAVE_AS_PROFILE
                return desktop.save_as(
                    args.get("path") or args.get("path_template"),
                    file_type=str(args.get("file_type") or "docx"),
                    profile=WPS_SAVE_AS_PROFILE,
                    timeout_s=timeout_s,
                    open_dialog=bool(args.get("open_dialog", True)),
                )
            if tool_name == "desktop_screenshot":
                path = desktop.screenshot(args.get("path"))
                return {"path": str(path)}
            if tool_name == "desktop_focus_document":
                return desktop.focus_document()
            if tool_name == "desktop_new_blank_document":
                from manual_agent.wps_app import new_wps_blank_document
                return new_wps_blank_document(
                    desktop,
                    wait_s=args.get("wait_s"),
                )
            if tool_name == "desktop_go_line":
                return desktop.go_line(
                    int(args.get("line") or 1),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                )
            if tool_name == "desktop_go_paragraph":
                return desktop.go_paragraph(
                    int(args.get("paragraph") or 1),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                )
            if tool_name == "desktop_select_line":
                return desktop.select_line(
                    int(args.get("line") or 1),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                )
            if tool_name == "desktop_select_paragraph":
                return desktop.select_paragraph(
                    int(args.get("paragraph") or 1),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                )
            if tool_name == "desktop_select_all":
                return desktop.select_all(
                    focus_document_first=bool(args.get("focus_document_first", True)),
                )
            if tool_name == "desktop_apply_format":
                action = args.get("action") or args.get("format")
                if not action:
                    raise ValueError("desktop_apply_format requires action")
                line = args.get("line")
                paragraph = args.get("paragraph")
                return desktop.apply_format(
                    str(action),
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or ("paragraph" if paragraph else "line")),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                )
            if tool_name == "desktop_set_font_size":
                from manual_agent.wps_app import set_wps_font_size
                size = args.get("size") or args.get("font_size") or args.get("value")
                if size is None or str(size).strip() == "":
                    raise ValueError("desktop_set_font_size requires size")
                line = args.get("line")
                paragraph = args.get("paragraph")
                return set_wps_font_size(
                    desktop,
                    size,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or ("paragraph" if paragraph else "line")),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_set_font_name":
                from manual_agent.wps_app import set_wps_font_name
                font = args.get("font") or args.get("font_name") or args.get("name")
                if font is None or str(font).strip() == "":
                    raise ValueError("desktop_set_font_name requires font")
                line = args.get("line")
                paragraph = args.get("paragraph")
                return set_wps_font_name(
                    desktop,
                    font,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or ("paragraph" if paragraph else "line")),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                    prefer_chinese=bool(args.get("prefer_chinese", True)),
                )
            if tool_name == "desktop_set_font_style":
                from manual_agent.wps_app import set_wps_font_style
                style = args.get("style")
                if style is None or str(style).strip() == "":
                    raise ValueError("desktop_set_font_style requires style")
                line, paragraph = args.get("line"), args.get("paragraph")
                return set_wps_font_style(
                    desktop,
                    style,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or "line"),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_set_chinese_font_size":
                from manual_agent.wps_app import set_wps_chinese_font_size
                sn = args.get("size_name") or args.get("size")
                if sn is None or str(sn).strip() == "":
                    raise ValueError("desktop_set_chinese_font_size requires size_name")
                line, paragraph = args.get("line"), args.get("paragraph")
                return set_wps_chinese_font_size(
                    desktop,
                    sn,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or "line"),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_set_western_font_name":
                from manual_agent.wps_app import set_wps_western_font_name
                font = args.get("font") or args.get("font_name")
                if font is None or str(font).strip() == "":
                    raise ValueError("desktop_set_western_font_name requires font")
                line, paragraph = args.get("line"), args.get("paragraph")
                return set_wps_western_font_name(
                    desktop,
                    font,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or "line"),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_set_emphasis_mark":
                from manual_agent.wps_app import set_wps_emphasis_mark
                mark = args.get("mark")
                if mark is None or str(mark).strip() == "":
                    raise ValueError("desktop_set_emphasis_mark requires mark")
                line, paragraph = args.get("line"), args.get("paragraph")
                return set_wps_emphasis_mark(
                    desktop,
                    mark,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or "line"),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_set_font_effect":
                from manual_agent.wps_app import set_wps_font_effect
                effect = args.get("effect")
                if effect is None or str(effect).strip() == "":
                    raise ValueError("desktop_set_font_effect requires effect")
                en = args.get("enabled", True)
                if isinstance(en, str):
                    enabled = en.strip().lower() in ("1", "true", "yes", "on")
                else:
                    enabled = bool(en)
                line, paragraph = args.get("line"), args.get("paragraph")
                return set_wps_font_effect(
                    desktop,
                    effect,
                    enabled=enabled,
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or "line"),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            if tool_name == "desktop_set_paragraph":
                from manual_agent.wps_app import set_wps_paragraph
                line_spacing = args.get("line_spacing") or args.get("spacing")
                first = args.get("first_line_indent")
                if first is None:
                    indent_flag = None
                elif isinstance(first, bool):
                    indent_flag = first
                else:
                    indent_flag = str(first).strip().lower() in (
                        "1", "true", "yes", "on", "首行", "首行缩进",
                    )
                alignment = args.get("alignment")
                special_format = args.get("special_format") or args.get("specialFormat")
                outline = args.get("outline_level") or args.get("outlineLevel")
                sb = args.get("space_before") or args.get("spaceBefore")
                sa = args.get("space_after") or args.get("spaceAfter")
                il = args.get("indent_left") or args.get("indentLeft")
                ir = args.get("indent_right") or args.get("indentRight")
                line = args.get("line")
                paragraph = args.get("paragraph")
                return set_wps_paragraph(
                    desktop,
                    line_spacing=str(line_spacing) if line_spacing not in (None, "") else None,
                    first_line_indent=indent_flag,
                    special_format=str(special_format) if special_format not in (None, "") else None,
                    alignment=str(alignment) if alignment not in (None, "") else None,
                    outline_level=outline,
                    space_before=sb,
                    space_after=sa,
                    indent_left=il,
                    indent_right=ir,
                    indent_unit=args.get("indent_unit") or args.get("indentUnit"),
                    space_unit=args.get("space_unit") or args.get("spaceUnit"),
                    line=int(line) if line is not None else None,
                    paragraph=int(paragraph) if paragraph is not None else None,
                    select=str(args.get("select") or ("paragraph" if paragraph else "paragraph")),
                    focus_document_first=bool(args.get("focus_document_first", True)),
                    timeout_s=timeout_s,
                )
            raise ValueError(f"Unknown desktop tool: {tool_name}")

        try:
            meta = await asyncio.to_thread(_call)
            return ExecutionResult(status=StepStatus.OK, metadata=meta if isinstance(meta, dict) else {"result": meta})
        except Exception as exc:
            return ExecutionResult(status=StepStatus.FAILED, message=str(exc))

    # ── helpers ──# ── helpers ──────────────────────────────────────────────────────────

    async def _take_failure_screenshot(self, step_name: str) -> Path | None:
        try:
            self.screenshot_dir.mkdir(parents=True, exist_ok=True)
            import time
            name = f"failure_{step_name}_{int(time.time())}.png"
            path = self.screenshot_dir / name
            if self.desktop is not None and getattr(self.desktop, "_window", None) is not None:
                import asyncio
                return await asyncio.to_thread(self.desktop.screenshot, path)
            if self.browser is None:
                return None
            return await self.browser.screenshot(str(path))
        except Exception:
            return None