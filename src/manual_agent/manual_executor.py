from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from string import Formatter
from typing import Any
from urllib.parse import quote

from manual_agent.browser_tool import BrowserTool
from manual_agent.desktop_tool import DesktopTool
from manual_agent.evaluator import StepLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_candidate import ManualCandidateManager
from manual_agent.manual_manager import ManualManager


SUPPORTED_MANUAL_TOOLS = {
    "browser_open_url",
    "browser_observe",
    "browser_click_selector",
    "browser_click_text",
    "browser_click_text_ref",
    "browser_fill_selector",
    "browser_press",
    "browser_wait_for_selector",
    "browser_get_element_state",
    "browser_ensure_element_state",
    "browser_screenshot",
    "browser_upload_file",
    "manual_run",
    "generate_image",
    "desktop_open_app",
    "desktop_kill_processes",
    "desktop_attach_window",
    "desktop_observe",
    "desktop_click",
    "desktop_dismiss_dialogs",
    "desktop_type_text",
    "desktop_press",
    "desktop_wait_for_name",
    "desktop_save_as",
    "desktop_screenshot",
    "desktop_focus_document",
    "desktop_new_blank_document",
    "desktop_go_line",
    "desktop_select_line",
    "desktop_go_paragraph",
    "desktop_select_paragraph",
    "desktop_select_all",
    "desktop_apply_format",
    "desktop_set_font_size",
    "desktop_set_font_name",
    "desktop_set_font_style",
    "desktop_set_chinese_font_size",
    "desktop_set_western_font_name",
    "desktop_set_emphasis_mark",
    "desktop_set_font_effect",
    "desktop_set_paragraph",
}

DESKTOP_MANUAL_TOOLS = {
    "desktop_open_app",
    "desktop_kill_processes",
    "desktop_attach_window",
    "desktop_observe",
    "desktop_click",
    "desktop_dismiss_dialogs",
    "desktop_type_text",
    "desktop_press",
    "desktop_wait_for_name",
    "desktop_save_as",
    "desktop_screenshot",
    "desktop_focus_document",
    "desktop_new_blank_document",
    "desktop_go_line",
    "desktop_select_line",
    "desktop_go_paragraph",
    "desktop_select_paragraph",
    "desktop_select_all",
    "desktop_apply_format",
    "desktop_set_font_size",
    "desktop_set_font_name",
    "desktop_set_font_style",
    "desktop_set_chinese_font_size",
    "desktop_set_western_font_name",
    "desktop_set_emphasis_mark",
    "desktop_set_font_effect",
    "desktop_set_paragraph",
}


@dataclass
class ManualRunConfig:
    timeout_ms: int = 60000
    wait_until: str = "domcontentloaded"
    screenshot_dir: Path = Path("logs/screenshots")
    step_log_path: Path = Path("logs/manual_steps.jsonl")
    max_observe_text_chars: int = 1200
    max_observe_elements: int = 40
    detect_human_blockers: bool = True
    screenshot_on_human_checkpoint: bool = True


@dataclass
class ManualRunResult:
    success: bool
    manual_name: str
    task_name: str
    status: str = "success"
    dry_run: bool = True
    outputs: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    failed_step: str | None = None
    error_message: str | None = None
    needs_human: bool = False
    human_reason: str | None = None
    resume_hint: str | None = None
    screenshot_path: str | None = None
    skipped_steps: list[str] = field(default_factory=list)
    selectors_used: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ManualValidationError(ValueError):
    pass


class _SafeFormatDict(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class ManualRunner:
    """Run executable YAML/JSON manuals with browser and/or desktop primitives."""

    def __init__(
        self,
        browser: BrowserTool | None = None,
        manual_manager: ManualManager | None = None,
        step_logger: StepLogger | None = None,
        candidate_manager: ManualCandidateManager | None = None,
        config: ManualRunConfig | None = None,
        desktop: DesktopTool | None = None,
    ) -> None:
        self.browser = browser
        self.desktop = desktop
        self.manual_manager = manual_manager or ManualManager()
        self.config = config or ManualRunConfig()
        self.step_logger = step_logger or StepLogger(self.config.step_log_path)
        self.candidate_manager = candidate_manager
        self.logger = setup_logger(__name__)

    def _ensure_desktop(self) -> DesktopTool:
        if self.desktop is None:
            self.desktop = DesktopTool()
        return self.desktop

    @staticmethod
    def _manual_uses_desktop(manual: dict[str, Any]) -> bool:
        if str(manual.get("platform") or "").lower() == "desktop":
            return True
        for step in manual.get("steps") or []:
            tool = str((step or {}).get("tool") or "")
            if tool in DESKTOP_MANUAL_TOOLS or tool.startswith("desktop_"):
                return True
        return False

    @staticmethod
    def _manual_uses_browser(manual: dict[str, Any]) -> bool:
        if str(manual.get("platform") or "").lower() == "desktop":
            for step in manual.get("steps") or []:
                tool = str((step or {}).get("tool") or "")
                if tool.startswith("browser_"):
                    return True
            return False
        for step in manual.get("steps") or []:
            tool = str((step or {}).get("tool") or "")
            if tool.startswith("browser_"):
                return True
        return not ManualRunner._manual_uses_desktop(manual)

    async def run(
        self,
        manual_name: str,
        args: dict[str, Any] | None = None,
        dry_run: bool = True,
    ) -> ManualRunResult:
        manual = self.manual_manager.read_manual(manual_name)
        validation = validate_manual_data(manual_name, manual)
        if validation["errors"]:
            raise ManualValidationError(
                f"Manual validation failed for {manual_name}: {validation['errors']}"
            )

        uses_browser = self._manual_uses_browser(manual)
        uses_desktop = self._manual_uses_desktop(manual)
        if uses_desktop:
            self._ensure_desktop()
        if uses_browser:
            if self.browser is None:
                raise RuntimeError(
                    f"Manual '{manual_name}' requires BrowserTool but none was provided"
                )
            await self.browser.start()

        context = self._build_context(manual, args or {}, dry_run)
        outputs: dict[str, Any] = {}
        steps: list[dict[str, Any]] = []
        skipped_steps: list[str] = []
        selectors_used: dict[str, str] = {}
        task_name = str(manual.get("task_name") or manual_name)

        try:
            for index, step in enumerate(manual.get("steps") or [], start=1):
                step_name = step.get("name") or f"step_{index}"
                result = await self._run_step(
                    manual_name=manual_name,
                    manual=manual,
                    step=step,
                    context=context,
                    outputs=outputs,
                    selectors_used=selectors_used,
                )
                steps.append({"step_name": step_name, **result})
                if result.get("skipped"):
                    skipped_steps.append(step_name)
                if result.get("success") is False:
                    return ManualRunResult(
                        success=False,
                        manual_name=manual_name,
                        task_name=task_name,
                        status="failed",
                        dry_run=dry_run,
                        outputs=outputs,
                        steps=steps,
                        failed_step=step_name,
                        error_message=result.get("error_message") or result.get("failed_condition"),
                        screenshot_path=result.get("screenshot_path"),
                        skipped_steps=skipped_steps,
                        selectors_used=selectors_used,
                    )
                if result.get("needs_human"):
                    human_checkpoint = result.get("human_checkpoint") or {}
                    resume = {
                        "manual_name": manual_name,
                        "task_name": task_name,
                        "current_step": step_name,
                        "suggested_next_step_index": index + 1,
                        "instruction": "人工完成登录/验证后，可让 agent 重新观察页面并继续调用后续 manual 或重试当前 manual。",
                    }
                    human_checkpoint["resume"] = resume
                    outputs["human_checkpoint"] = human_checkpoint
                    return ManualRunResult(
                        success=False,
                        manual_name=manual_name,
                        task_name=task_name,
                        status="needs_human",
                        dry_run=dry_run,
                        outputs=outputs,
                        steps=steps,
                        failed_step=step_name,
                        error_message=human_checkpoint.get("reason") or result.get("human_reason"),
                        needs_human=True,
                        human_reason=human_checkpoint.get("reason") or result.get("human_reason"),
                        resume_hint=human_checkpoint.get("resume_hint") or result.get("resume_hint"),
                        screenshot_path=human_checkpoint.get("screenshot_path"),
                        skipped_steps=skipped_steps,
                        selectors_used=selectors_used,
                    )

            return ManualRunResult(
                success=True,
                manual_name=manual_name,
                task_name=task_name,
                status="success",
                dry_run=dry_run,
                outputs=outputs,
                steps=steps,
                skipped_steps=skipped_steps,
                selectors_used=selectors_used,
            )
        except Exception as exc:
            failed_step = steps[-1]["step_name"] if steps else None
            if not failed_step:
                raw_steps = manual.get("steps") or []
                failed_step = raw_steps[len(steps)].get("name") if len(raw_steps) > len(steps) else None
            return ManualRunResult(
                success=False,
                manual_name=manual_name,
                task_name=task_name,
                status="failed",
                dry_run=dry_run,
                outputs=outputs,
                steps=steps,
                failed_step=failed_step,
                error_message=str(exc),
                skipped_steps=skipped_steps,
                selectors_used=selectors_used,
            )

    async def _run_step(
        self,
        manual_name: str,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        outputs: dict[str, Any],
        selectors_used: dict[str, str],
    ) -> dict[str, Any]:
        step_name = step.get("name") or "manual_step"
        tool_name = step.get("tool")
        if not tool_name:
            raise ValueError(f"Manual step missing tool: {step_name}")

        record = self.step_logger.start_step(
            step_name,
            metadata={"manual_name": manual_name, "tool": tool_name},
        )
        self.logger.info("Manual step started: %s tool=%s", step_name, tool_name)
        try:
            result = await self._dispatch_step(
                manual_name=manual_name,
                manual=manual,
                step=step,
                context=context,
                outputs=outputs,
                selectors_used=selectors_used,
            )
            if result.get("success") is False:
                self.step_logger.finish_step(
                    record,
                    success=False,
                    error_message=result.get("error_message") or result.get("failed_condition"),
                    selector_used=result.get("selector_used"),
                    metadata={key: value for key, value in result.items() if key != "selector_used"},
                )
                return {"tool": tool_name, **result}
            if result.get("skipped"):
                self.step_logger.finish_step(
                    record,
                    success=True,
                    selector_used=result.get("selector_used"),
                    metadata={key: value for key, value in result.items() if key != "selector_used"},
                )
                return {"tool": tool_name, "success": True, **result}
            await self._check_success_conditions(manual, step, context, outputs, result)
            candidate = self._maybe_create_fallback_candidate(
                manual_name=manual_name,
                manual=manual,
                step=step,
                context=context,
                result=result,
            )
            if candidate:
                result["manual_candidate"] = candidate
            human_checkpoint = await self._detect_human_checkpoint(manual, step, context)
            if human_checkpoint.get("needs_human"):
                result["needs_human"] = True
                result["human_reason"] = human_checkpoint.get("reason")
                result["resume_hint"] = human_checkpoint.get("resume_hint")
                result["human_checkpoint"] = human_checkpoint
            self.step_logger.finish_step(
                record,
                success=True,
                selector_used=result.get("selector_used"),
                metadata={key: value for key, value in result.items() if key != "selector_used"},
            )
            return {"tool": tool_name, "success": True, **result}
        except Exception as exc:
            screenshot_path = await self._capture_failure_screenshot(step_name, step)
            self.step_logger.finish_step(
                record,
                success=False,
                error_message=str(exc),
                metadata={"screenshot_path": str(screenshot_path) if screenshot_path else None},
            )
            self.logger.exception("Manual step failed: %s", step_name)
            raise

    async def _dispatch_step(
        self,
        manual_name: str,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        outputs: dict[str, Any],
        selectors_used: dict[str, str],
    ) -> dict[str, Any]:
        condition_skip = self._maybe_condition_skip(step, context)
        if condition_skip is not None:
            return condition_skip

        tool_name = step["tool"]
        if tool_name != "browser_ensure_element_state":
            safety_skip = await self._maybe_safety_skip(manual, step, context, selectors_used)
            if safety_skip is not None:
                return safety_skip

        if str(tool_name).startswith("desktop_"):
            return await self._dispatch_desktop_step(manual, step, context, outputs, selectors_used)

        if tool_name == "generate_image":
            from manual_agent.image_tool import get_image_tool

            prompt = self._step_arg(step, context, "prompt", "prompt_template", "keyword")
            if not prompt:
                raise ValueError(f"generate_image step missing prompt: {step.get('name')}")
            size = self._step_arg(step, context, "size") or "1024x1024"
            quality = self._step_arg(step, context, "quality") or "standard"
            output_path = self._step_arg(step, context, "output_path", "output")

            if context.get("dry_run", True):
                return {
                    "skipped": True,
                    "reason": "dry_run",
                    "prompt": str(prompt)[:120],
                    "size": str(size),
                }

            tool = get_image_tool()
            result = await asyncio.to_thread(
                tool.generate_image,
                str(prompt),
                size=str(size),
                quality=str(quality),
                output_path=str(output_path) if output_path else None,
            )
            if isinstance(result, dict) and result.get("ok"):
                img_path = result.get("path")
                if img_path:
                    outputs["image_path"] = str(img_path)
                    context["image_path"] = str(img_path)
                    if step.get("output_key"):
                        outputs[str(step["output_key"])] = str(img_path)
                return result
            raise RuntimeError(result.get("error", "Image generation failed"))

        if tool_name == "manual_run":
            nested_name = self._step_arg(step, context, "manual", "manual_name", "name")
            if not nested_name:
                raise ValueError(f"manual_run step missing manual name: {step.get('name')}")
            raw_nested_args = step.get("args") or {}
            parent_provided = {
                str(key)
                for key in (context.get("__provided_arg_keys") or ())
                if not str(key).startswith("__") and not str(key).endswith("_url") and str(key) != "dry_run"
            }
            nested_args = self._render_value(raw_nested_args, context)
            if not isinstance(nested_args, dict):
                nested_args = {}
            explicit_clean_keys: set[str] = set()
            raw_clean_args: dict[str, Any] = {}
            if isinstance(raw_nested_args, dict):
                raw_clean_args = {
                    key: value
                    for key, value in raw_nested_args.items()
                    if key not in {"manual", "manual_name", "name"}
                }
            else:
                source_key = self._placeholder_key(raw_nested_args)
                if source_key is None or source_key in parent_provided:
                    explicit_clean_keys.update(
                        str(key)
                        for key in nested_args
                        if not str(key).startswith("__") and not str(key).endswith("_url") and str(key) != "dry_run"
                    )
            clean_args = {
                key: value
                for key, value in nested_args.items()
                if key not in {"manual", "manual_name", "name"}
            }
            if isinstance(clean_args.get("args"), dict):
                inner_args = clean_args.pop("args")
                raw_inner_args = raw_clean_args.pop("args", None)
                clean_args = {**clean_args, **inner_args}
                if isinstance(raw_inner_args, dict):
                    raw_clean_args = {**raw_clean_args, **raw_inner_args}
                else:
                    source_key = self._placeholder_key(raw_inner_args)
                    if source_key is None or source_key in parent_provided:
                        explicit_clean_keys.update(
                            str(key)
                            for key in inner_args
                            if not str(key).startswith("__") and not str(key).endswith("_url") and str(key) != "dry_run"
                        )
            forwarded_provided: set[str] = set()
            for key, raw_value in raw_clean_args.items():
                key_text = str(key)
                if key_text.startswith("__") or key_text.endswith("_url") or key_text == "dry_run":
                    continue
                source_key = self._placeholder_key(raw_value)
                if source_key is None or source_key in parent_provided:
                    forwarded_provided.add(key_text)
            forwarded_provided.update(explicit_clean_keys)
            nested_provided_keys = tuple(sorted(forwarded_provided))
            nested_result = await self.run(
                str(nested_name),
                args={**context, **clean_args, "__provided_arg_keys": nested_provided_keys},
                dry_run=bool(context.get("dry_run", True)),
            )
            output_key = step.get("output_key") or str(nested_name).replace("/", "_")
            nested_result_dict = nested_result.to_dict()
            outputs[output_key] = nested_result_dict
            for key, value in nested_result.outputs.items():
                context.setdefault(key, value)
            if not nested_result.success:
                return {
                    "success": False,
                    "manual": nested_name,
                    "result": nested_result_dict,
                    "error_message": nested_result.error_message,
                    "failed_condition": nested_result.failed_step,
                }
            return {"manual": nested_name, "result": nested_result_dict}

        if self.browser is None:
            raise RuntimeError(f"Browser tool required for {tool_name}")

        if tool_name == "browser_open_url":
            url = self._step_arg(step, context, "url", "url_template")
            if not url:
                raise ValueError(f"browser_open_url step missing url: {step.get('name')}")
            opened_url = await self.browser.open_page(
                str(url),
                wait_until=str(step.get("wait_until") or self.config.wait_until),
                timeout_ms=int(step.get("timeout_ms") or self.config.timeout_ms),
            )
            outputs[step.get("output_key") or "current_url"] = opened_url
            return {"url": opened_url}

        if tool_name == "browser_observe":
            observe = await self.browser.observe(
                max_text_chars=int(step.get("max_text_chars") or self.config.max_observe_text_chars),
                max_elements=int(step.get("max_elements") or self.config.max_observe_elements),
            )
            output_key = step.get("output_key") or "observe"
            outputs[output_key] = observe
            result: dict[str, Any] = {"output_key": output_key, "observe": observe}
            selector_candidates = self._render_value(step.get("selector_candidates") or [], context)
            if selector_candidates:
                elements = await self._collect_elements(selector_candidates, step, context)
                result["results"] = elements
                results_key = step.get("results_key") or "results"
                outputs[results_key] = elements
            return result

        if tool_name == "browser_click_selector":
            selector, locator, fallback_index = await self._resolve_locator(manual, step, context)
            wait_enabled_ms = int(step.get("wait_enabled_ms") or 0)
            if wait_enabled_ms > 0:
                try:
                    # Prefer an enabled match of the same selector when possible.
                    enabled_sel = selector
                    if ":not([disabled])" not in selector and "button" in selector.lower():
                        enabled_sel = f"{selector}:not([disabled])"
                    await self.browser.page.locator(enabled_sel).first.wait_for(
                        state="visible",
                        timeout=wait_enabled_ms,
                    )
                    locator = self.browser.page.locator(enabled_sel).first
                    selector = enabled_sel
                except Exception:
                    # Button may stay disabled if content not recognized — still try robust click paths.
                    self.logger.warning(
                        "wait_enabled timed out for %s after %sms; continuing with robust click",
                        selector,
                        wait_enabled_ms,
                    )
            await self._click_locator_robust(locator, selector, step)
            if step.get("post_click_wait_ms"):
                await self.browser.page.wait_for_timeout(int(step["post_click_wait_ms"]))
            if step.get("output_key"):
                outputs[str(step["output_key"])] = self.browser.page.url
            self._remember_selector(step, selector, selectors_used)
            return {
                "selector_used": selector,
                "fallback_index": fallback_index,
                "current_url": self.browser.page.url,
            }

        if tool_name == "browser_click_text":
            text = self._step_arg(step, context, "text", "text_template")
            if not text:
                raise ValueError(f"browser_click_text step missing text: {step.get('name')}")
            exact = bool(step.get("exact", False))
            await self.browser.click_text(str(text), exact=exact, timeout_ms=self._interaction_timeout_ms(step))
            return {"selector_used": f"get_by_text:{text}", "exact": exact}

        if tool_name == "browser_click_text_ref":
            text = self._step_arg(step, context, "text", "text_template")
            if not text:
                raise ValueError(f"browser_click_text_ref step missing text: {step.get('name')}")
            # click_by_text needs a fresh observe() cache (same path as successful ReAct retries).
            if not getattr(self.browser, "_last_elements", None):
                await self.browser.observe(
                    max_text_chars=int(step.get("max_text_chars") or self.config.max_observe_text_chars),
                    max_elements=int(step.get("max_elements") or self.config.max_observe_elements),
                )
            info = await self.browser.click_by_text(
                str(text),
                class_contains=self._step_arg(step, context, "class_contains"),
                intent=self._step_arg(step, context, "intent"),
            )
            if step.get("post_click_wait_ms"):
                await self.browser.page.wait_for_timeout(int(step["post_click_wait_ms"]))
            if step.get("output_key"):
                outputs[str(step["output_key"])] = self.browser.page.url
            return {
                "selector_used": f"text_ref:{text}",
                "element_info": info,
                "current_url": self.browser.page.url,
            }

        if tool_name == "browser_fill_selector":
            selector, locator, fallback_index = await self._resolve_locator(manual, step, context)
            value = self._step_arg(step, context, "value", "value_template", "value_key", "value_arg")
            if value is None:
                value = ""
            await self._set_text(locator, str(value), step)
            self._remember_selector(step, selector, selectors_used)
            return {
                "selector_used": selector,
                "fallback_index": fallback_index,
                "text_length": len(str(value)),
            }

        if tool_name == "browser_press":
            key = self._step_arg(step, context, "key")
            if not key:
                raise ValueError(f"browser_press step missing key: {step.get('name')}")
            await self.browser.press(str(key))
            return {"key": key}

        if tool_name == "browser_wait_for_selector":
            selector, _, fallback_index = await self._resolve_locator(manual, step, context)
            self._remember_selector(step, selector, selectors_used)
            return {"selector_used": selector, "fallback_index": fallback_index}

        if tool_name == "browser_get_element_state":
            selector, state, fallback_index = await self._read_step_element_state(
                manual,
                step,
                context,
            )
            output_key = step.get("output_key") or f"{step.get('name', 'element')}_state"
            outputs[str(output_key)] = state
            self._remember_selector(step, selector, selectors_used)
            return {"selector_used": selector, "fallback_index": fallback_index, "state": state}

        if tool_name == "browser_ensure_element_state":
            return await self._ensure_element_state(manual, step, context, outputs, selectors_used)

        if tool_name == "browser_screenshot":
            path = self._step_arg(step, context, "path", "path_template")
            screenshot_path = await self.browser.screenshot(
                Path(path) if path else self._screenshot_path(step.get("name") or "manual_step"),
                full_page=bool(step.get("full_page", True)),
            )
            outputs[step.get("output_key") or "screenshot_path"] = str(screenshot_path)
            return {"path": str(screenshot_path)}

        if tool_name == "browser_upload_file":
            return await self._upload_file(manual, step, context, outputs, selectors_used)

        raise ValueError(f"Unsupported manual tool: {tool_name}")

    async def _dispatch_desktop_step(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        outputs: dict[str, Any],
        selectors_used: dict[str, str],
    ) -> dict[str, Any]:
        desktop = self._ensure_desktop()
        tool_name = step["tool"]
        timeout_s = float(step.get("timeout_s") or max(self.config.timeout_ms / 1000.0, 1.0))

        if tool_name == "desktop_kill_processes":
            names_value = self._step_arg(step, context, "names", "processes", "process_names")
            if names_value is None:
                name_value = self._step_arg(step, context, "name", "process", "process_name") or "wps.exe"
                names = [str(name_value)]
            elif isinstance(names_value, (list, tuple)):
                names = [str(name) for name in names_value]
            else:
                names = [part.strip() for part in str(names_value).split(",") if part.strip()]

            def _kill() -> dict[str, Any]:
                return desktop.kill_processes(names)

            result = await asyncio.to_thread(_kill)
            outputs[step.get("output_key") or "killed_processes"] = result
            return result

        if tool_name == "desktop_open_app":
            app = str(self._step_arg(step, context, "app") or "wps_writer")
            exe = self._step_arg(step, context, "exe", "path")
            if isinstance(exe, str) and (not exe.strip() or exe.strip() in ("{exe}", "{path}")):
                exe = None
            attach_existing = self._bool_value(step.get("attach_existing"), True)
            if "attach_existing" in (step.get("args") or {}):
                attach_existing = self._bool_value(self._step_arg(step, context, "attach_existing"), True)
            wait_s = self._step_arg(step, context, "wait_s")
            wait_val = float(wait_s) if wait_s is not None else None

            def _open() -> dict[str, Any]:
                ensure_document = True
                if "ensure_document" in (step.get("args") or {}):
                    ensure_document = self._bool_value(self._step_arg(step, context, "ensure_document"), True)
                elif "ensure_document" in step:
                    ensure_document = self._bool_value(step["ensure_document"], True)
                if app in ("wps_writer", "wps", "wps_office"):
                    from manual_agent.wps_app import open_wps_writer
                    return open_wps_writer(
                        desktop,
                        path=exe or None,
                        attach_existing=attach_existing,
                        wait_s=wait_val,
                        ensure_document=ensure_document,
                    )
                if not exe:
                    raise ValueError("desktop_open_app requires exe/path unless app=wps_writer")
                return desktop.open_app(
                    exe,
                    attach_existing=attach_existing,
                    wait_s=wait_val,
                    window_name_re=self._step_arg(step, context, "window_name_re"),
                )

            info = await asyncio.to_thread(_open)
            outputs[step.get("output_key") or "window"] = info
            return info

        if tool_name == "desktop_attach_window":
            name_re = self._step_arg(step, context, "name_re", "window_name_re") or r"WPS Office|WPS文字|WPS 文字"
            from manual_agent.wps_app import wps_window_score
            _score_fn = wps_window_score

            def _attach() -> dict[str, Any]:
                return desktop.attach_window(
                    name_re=str(name_re),
                    timeout_s=timeout_s,
                    _score_fn=_score_fn,
                )

            info = await asyncio.to_thread(_attach)
            outputs[step.get("output_key") or "window"] = info
            return info

        if tool_name == "desktop_observe":
            max_depth = step.get("max_depth")
            max_controls = step.get("max_controls")
            if step.get("args"):
                max_depth = step["args"].get("max_depth", max_depth)
                max_controls = step["args"].get("max_controls", max_controls)

            def _obs() -> dict[str, Any]:
                return desktop.observe(
                    max_depth=int(max_depth) if max_depth is not None else None,
                    max_controls=int(max_controls) if max_controls is not None else None,
                )

            observe = await asyncio.to_thread(_obs)
            output_key = step.get("output_key") or "observe"
            outputs[output_key] = observe
            return {"output_key": output_key, "observe": observe}

        if tool_name == "desktop_click":
            selector = self._step_arg(step, context, "selector")
            name = self._step_arg(step, context, "name", "text")
            control_type = self._step_arg(step, context, "control_type")
            if not selector and step.get("selector_key"):
                selectors = self._selectors_for(manual, step, context)
                selector = selectors[0] if selectors else None
            if not selector and not name:
                raise ValueError(f"desktop_click step missing selector/name: {step.get('name')}")

            def _click() -> dict[str, Any]:
                if selector:
                    return desktop.click(str(selector), timeout_s=timeout_s)
                return desktop.click_name(
                    str(name),
                    control_type=str(control_type) if control_type else None,
                    timeout_s=timeout_s,
                )

            result = await asyncio.to_thread(_click)
            if result.get("selector_used"):
                self._remember_selector(step, str(result["selector_used"]), selectors_used)
            return result

        if tool_name == "desktop_dismiss_dialogs":
            names_value = self._step_arg(step, context, "names", "buttons", "button_names")
            if names_value is None:
                names = ["关闭", "完成", "确定", "OK"]
            elif isinstance(names_value, (list, tuple)):
                names = [str(name) for name in names_value]
            else:
                names = [part.strip() for part in str(names_value).split(",") if part.strip()]
            attempts_raw = self._step_arg(step, context, "attempts")
            interval_raw = self._step_arg(step, context, "interval_s", "interval")
            press_esc_raw = self._step_arg(step, context, "press_esc")
            window_name_re = self._step_arg(step, context, "window_name_re", "name_re")
            attempts = int(attempts_raw) if attempts_raw is not None and str(attempts_raw).strip() else 3
            interval = float(interval_raw) if interval_raw is not None and str(interval_raw).strip() else 0.4
            press_esc = True if press_esc_raw is None else self._bool_value(press_esc_raw, True)

            def _dismiss() -> dict[str, Any]:
                return desktop.dismiss_dialogs(
                    names,
                    attempts=attempts,
                    interval_s=interval,
                    press_esc=press_esc,
                    window_name_re=str(window_name_re) if window_name_re else None,
                )

            result = await asyncio.to_thread(_dismiss)
            outputs[step.get("output_key") or "dismiss_dialogs"] = result
            return result

        if tool_name == "desktop_type_text":
            text = self._step_arg(step, context, "text", "value", "value_template", "value_key", "value_arg")
            if text is None:
                text = ""
            selector = self._step_arg(step, context, "selector")
            clear = bool(step.get("clear", False))
            if "clear" in (step.get("args") or {}):
                clear = bool(step["args"]["clear"])
            focus_doc = bool(step.get("focus_document_first", False))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _type() -> dict[str, Any]:
                return desktop.type_text(
                    str(text),
                    selector=str(selector) if selector else None,
                    clear=clear,
                    focus_document_first=focus_doc,
                )

            result = await asyncio.to_thread(_type)
            outputs[step.get("output_key") or "typed_length"] = result.get("text_length")
            return result

        if tool_name == "desktop_press":
            key = self._step_arg(step, context, "key", "keys")
            if not key:
                raise ValueError(f"desktop_press step missing key: {step.get('name')}")

            def _press() -> dict[str, Any]:
                return desktop.press(str(key))

            return await asyncio.to_thread(_press)

        if tool_name == "desktop_wait_for_name":
            name = self._step_arg(step, context, "name", "text")
            if not name:
                raise ValueError(f"desktop_wait_for_name missing name: {step.get('name')}")
            control_type = self._step_arg(step, context, "control_type")

            def _wait() -> dict[str, Any]:
                return desktop.wait_for_name(
                    str(name),
                    control_type=str(control_type) if control_type else None,
                    timeout_s=timeout_s,
                )

            result = await asyncio.to_thread(_wait)
            outputs[step.get("output_key") or "wait_control"] = result
            return result

        if tool_name == "desktop_save_as":
            path = self._step_arg(step, context, "path", "path_template")
            if not path:
                raise ValueError(f"desktop_save_as missing path: {step.get('name')}")
            file_type = self._step_arg(step, context, "file_type") or "docx"
            open_dialog = bool(step.get("open_dialog", True))
            if "open_dialog" in (step.get("args") or {}):
                open_dialog = bool(step["args"]["open_dialog"])

            from manual_agent.wps_app import WPS_SAVE_AS_PROFILE

            def _save() -> dict[str, Any]:
                return desktop.save_as(
                    path,
                    file_type=str(file_type),
                    profile=WPS_SAVE_AS_PROFILE,
                    timeout_s=timeout_s,
                    open_dialog=open_dialog,
                )

            result = await asyncio.to_thread(_save)
            outputs[step.get("output_key") or "saved_path"] = result.get("path")
            return result

        if tool_name == "desktop_screenshot":
            path = self._step_arg(step, context, "path", "path_template")

            def _shot() -> Path:
                return desktop.screenshot(
                    Path(path) if path else self._screenshot_path(step.get("name") or "desktop_step")
                )

            shot = await asyncio.to_thread(_shot)
            outputs[step.get("output_key") or "screenshot_path"] = str(shot)
            return {"path": str(shot)}

        if tool_name == "desktop_focus_document":
            result = await asyncio.to_thread(desktop.focus_document)
            outputs[step.get("output_key") or "focus"] = result
            return result

        if tool_name == "desktop_new_blank_document":
            wait_s = self._step_arg(step, context, "wait_s")
            wait_val = float(wait_s) if wait_s is not None else None

            from manual_agent.wps_app import new_wps_blank_document

            def _new_blank() -> dict[str, Any]:
                return new_wps_blank_document(
                    desktop,
                    wait_s=wait_val,
                )

            result = await asyncio.to_thread(_new_blank)
            outputs[step.get("output_key") or "new_document"] = result
            return result

        if tool_name == "desktop_go_line":
            line = self._step_arg(step, context, "line")
            line_n = int(line) if line is not None else 1
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _go() -> dict[str, Any]:
                return desktop.go_line(line_n, focus_document_first=focus_doc)

            result = await asyncio.to_thread(_go)
            outputs[step.get("output_key") or "go_line"] = result
            return result

        if tool_name == "desktop_select_line":
            line = self._step_arg(step, context, "line")
            line_n = int(line) if line is not None else 1
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _sel_line() -> dict[str, Any]:
                return desktop.select_line(line_n, focus_document_first=focus_doc)

            result = await asyncio.to_thread(_sel_line)
            outputs[step.get("output_key") or "selection"] = result
            return result

        if tool_name == "desktop_go_paragraph":
            paragraph = self._step_arg(step, context, "paragraph")
            para_n = int(paragraph) if paragraph is not None and str(paragraph).strip() not in ("", "{paragraph}") else 1
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _go_para() -> dict[str, Any]:
                return desktop.go_paragraph(para_n, focus_document_first=focus_doc)

            result = await asyncio.to_thread(_go_para)
            outputs[step.get("output_key") or "go_paragraph"] = result
            return result

        if tool_name == "desktop_select_paragraph":
            paragraph = self._step_arg(step, context, "paragraph")
            para_n = int(paragraph) if paragraph is not None and str(paragraph).strip() not in ("", "{paragraph}") else 1
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _sel_para() -> dict[str, Any]:
                return desktop.select_paragraph(para_n, focus_document_first=focus_doc)

            result = await asyncio.to_thread(_sel_para)
            outputs[step.get("output_key") or "selection"] = result
            return result

        if tool_name == "desktop_select_all":
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _sel_all() -> dict[str, Any]:
                return desktop.select_all(focus_document_first=focus_doc)

            result = await asyncio.to_thread(_sel_all)
            outputs[step.get("output_key") or "selection"] = result
            return result

        def _wps_selection_args(default_select: str = "line") -> tuple[int | None, int | None, str, bool, float]:
            select_mode = self._step_arg(step, context, "select") or default_select
            select_text = str(select_mode).strip().lower()
            line = self._step_arg(step, context, "line")
            paragraph = self._step_arg(step, context, "paragraph")
            line_n = int(line) if line is not None and str(line).strip() not in ("", "{line}") else None
            para_n = (
                int(paragraph)
                if paragraph is not None and str(paragraph).strip() not in ("", "{paragraph}")
                else None
            )
            provided = set(context.get("__provided_arg_keys") or ())

            def _value_is_blank(value: Any) -> bool:
                if value is None:
                    return True
                if isinstance(value, str) and (value.strip() == "" or (value.strip().startswith("{") and value.strip().endswith("}"))):
                    return True
                return False

            def _explicit_arg(name: str) -> bool:
                raw_args = step.get("args") or {}
                if name in step:
                    raw_value = step[name]
                elif isinstance(raw_args, dict) and name in raw_args:
                    raw_value = raw_args[name]
                else:
                    return name in provided and not _value_is_blank(context.get(name))
                rendered = self._render_value(raw_value, context)
                if _value_is_blank(rendered):
                    return False
                source_key = self._placeholder_key(raw_value)
                return source_key is None or source_key in provided

            paragraph_explicit = _explicit_arg("paragraph")
            line_explicit = _explicit_arg("line")
            select_explicit = _explicit_arg("select")
            if select_text == "line" and para_n is not None and paragraph_explicit and not select_explicit:
                # Several WPS font-dialog manuals default to line=1/select=line for
                # backward compatibility. If the caller supplies only paragraph=N,
                # prefer the requested paragraph instead of silently formatting line 1.
                if not line_explicit or line_n is None:
                    select_text = "paragraph"
                    line_n = None
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])
            timeout_override = self._step_arg(step, context, "timeout_s")
            timeout_val = float(timeout_override) if timeout_override is not None else timeout_s
            return line_n, para_n, select_text, focus_doc, timeout_val

        if tool_name == "desktop_apply_format":
            action = self._step_arg(step, context, "action", "format")
            if not action:
                raise ValueError(f"desktop_apply_format missing action: {step.get('name')}")
            select_mode = self._step_arg(step, context, "select") or "line"
            line = self._step_arg(step, context, "line")
            paragraph = self._step_arg(step, context, "paragraph")
            line_n = (
                int(line)
                if line is not None and str(line).strip() not in ("", "{line}")
                else None
            )
            para_n = (
                int(paragraph)
                if paragraph is not None and str(paragraph).strip() not in ("", "{paragraph}")
                else None
            )
            # Infer select=paragraph when only paragraph is provided
            if (
                str(select_mode).strip().lower() == "line"
                and para_n is not None
                and line_n is None
            ):
                select_mode = "paragraph"
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])

            def _fmt() -> dict[str, Any]:
                return desktop.apply_format(
                    str(action),
                    line=line_n,
                    paragraph=para_n,
                    select=str(select_mode),
                    focus_document_first=focus_doc,
                )

            result = await asyncio.to_thread(_fmt)
            outputs[step.get("output_key") or "format"] = result
            return result

        if tool_name == "desktop_set_font_size":
            size = self._step_arg(step, context, "size")
            if size is None or str(size).strip() == "":
                raise ValueError(f"desktop_set_font_size missing size: {step.get('name')}")
            line_n, para_n, select_mode, focus_doc, timeout_val = _wps_selection_args()

            from manual_agent.wps_app import set_wps_font_size

            def _set_size() -> dict[str, Any]:
                return set_wps_font_size(
                    desktop,
                    size,
                    line=line_n,
                    paragraph=para_n,
                    select=str(select_mode),
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )

            result = await asyncio.to_thread(_set_size)
            outputs[step.get("output_key") or "font_size"] = result
            return result

        if tool_name == "desktop_set_font_name":
            font = self._step_arg(step, context, "font", "font_name", "name")
            if font is None or str(font).strip() == "":
                raise ValueError(f"desktop_set_font_name missing font: {step.get('name')}")
            line_n, para_n, select_mode, focus_doc, timeout_val = _wps_selection_args()
            prefer_cn = True
            if "prefer_chinese" in (step.get("args") or {}):
                prefer_cn = bool(step["args"]["prefer_chinese"])
            elif "prefer_chinese" in step:
                prefer_cn = bool(step["prefer_chinese"])

            from manual_agent.wps_app import set_wps_font_name

            def _set_font() -> dict[str, Any]:
                return set_wps_font_name(
                    desktop,
                    font,
                    line=line_n,
                    paragraph=para_n,
                    select=str(select_mode),
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                    prefer_chinese=prefer_cn,
                )

            result = await asyncio.to_thread(_set_font)
            outputs[step.get("output_key") or "font_name"] = result
            return result

        def _wps_sel_args(step, context):
            return _wps_selection_args()

        if tool_name == "desktop_set_font_style":
            style = self._step_arg(step, context, "style")
            if style is None or str(style).strip() == "":
                raise ValueError(f"desktop_set_font_style missing style: {step.get('name')}")
            line_n, para_n, sel, focus_doc, timeout_val = _wps_sel_args(step, context)
            from manual_agent.wps_app import set_wps_font_style

            result = await asyncio.to_thread(
                lambda: set_wps_font_style(
                    desktop,
                    style,
                    line=line_n,
                    paragraph=para_n,
                    select=sel,
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )
            )
            outputs[step.get("output_key") or "font_style"] = result
            return result

        if tool_name == "desktop_set_chinese_font_size":
            size_name = self._step_arg(step, context, "size_name", "size")
            if size_name is None or str(size_name).strip() == "":
                raise ValueError(f"desktop_set_chinese_font_size missing size_name: {step.get('name')}")
            line_n, para_n, sel, focus_doc, timeout_val = _wps_sel_args(step, context)
            from manual_agent.wps_app import set_wps_chinese_font_size

            result = await asyncio.to_thread(
                lambda: set_wps_chinese_font_size(
                    desktop,
                    size_name,
                    line=line_n,
                    paragraph=para_n,
                    select=sel,
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )
            )
            outputs[step.get("output_key") or "chinese_font_size"] = result
            return result

        if tool_name == "desktop_set_western_font_name":
            font = self._step_arg(step, context, "font", "font_name", "name")
            if font is None or str(font).strip() == "":
                raise ValueError(f"desktop_set_western_font_name missing font: {step.get('name')}")
            line_n, para_n, sel, focus_doc, timeout_val = _wps_sel_args(step, context)
            from manual_agent.wps_app import set_wps_western_font_name

            result = await asyncio.to_thread(
                lambda: set_wps_western_font_name(
                    desktop,
                    font,
                    line=line_n,
                    paragraph=para_n,
                    select=sel,
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )
            )
            outputs[step.get("output_key") or "western_font"] = result
            return result

        if tool_name == "desktop_set_emphasis_mark":
            mark = self._step_arg(step, context, "mark")
            if mark is None or str(mark).strip() == "":
                raise ValueError(f"desktop_set_emphasis_mark missing mark: {step.get('name')}")
            line_n, para_n, sel, focus_doc, timeout_val = _wps_sel_args(step, context)
            from manual_agent.wps_app import set_wps_emphasis_mark

            result = await asyncio.to_thread(
                lambda: set_wps_emphasis_mark(
                    desktop,
                    mark,
                    line=line_n,
                    paragraph=para_n,
                    select=sel,
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )
            )
            outputs[step.get("output_key") or "emphasis"] = result
            return result

        if tool_name == "desktop_set_font_effect":
            effect = self._step_arg(step, context, "effect")
            if effect is None or str(effect).strip() == "":
                raise ValueError(f"desktop_set_font_effect missing effect: {step.get('name')}")
            line_n, para_n, sel, focus_doc, timeout_val = _wps_sel_args(step, context)
            enabled_raw = self._step_arg(step, context, "enabled")
            if enabled_raw is None or str(enabled_raw).strip() in ("", "{enabled}"):
                enabled = True
            elif isinstance(enabled_raw, bool):
                enabled = enabled_raw
            else:
                enabled = str(enabled_raw).strip().lower() in ("1", "true", "yes", "on")
            from manual_agent.wps_app import set_wps_font_effect

            result = await asyncio.to_thread(
                lambda: set_wps_font_effect(
                    desktop,
                    effect,
                    enabled=enabled,
                    line=line_n,
                    paragraph=para_n,
                    select=sel,
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )
            )
            outputs[step.get("output_key") or "font_effect"] = result
            return result

        if tool_name == "desktop_set_paragraph":
            line_spacing = self._step_arg(step, context, "line_spacing", "spacing", "lineSpacing")
            first_line_indent = self._step_arg(
                step, context, "first_line_indent", "firstLineIndent", "indent_first_line"
            )
            # treat unresolved placeholders as missing
            if isinstance(line_spacing, str) and line_spacing.strip() in (
                "",
                "{line_spacing}",
                "{spacing}",
            ):
                line_spacing = None
            indent_flag: bool | None
            if first_line_indent is None or (
                isinstance(first_line_indent, str)
                and first_line_indent.strip() in ("", "{first_line_indent}")
            ):
                indent_flag = None
            elif isinstance(first_line_indent, bool):
                indent_flag = first_line_indent
            else:
                indent_flag = str(first_line_indent).strip().lower() in (
                    "1",
                    "true",
                    "yes",
                    "on",
                    "首行",
                    "首行缩进",
                )
            alignment_arg = self._step_arg(step, context, "alignment")
            special_fmt = self._step_arg(step, context, "special_format", "specialFormat")
            outline = self._step_arg(step, context, "outline_level", "outlineLevel")
            sb = self._step_arg(step, context, "space_before", "spaceBefore")
            sa = self._step_arg(step, context, "space_after", "spaceAfter")
            il = self._step_arg(step, context, "indent_left", "indentLeft")
            ir = self._step_arg(step, context, "indent_right", "indentRight")
            iu = self._step_arg(step, context, "indent_unit", "indentUnit")
            su = self._step_arg(step, context, "space_unit", "spaceUnit")

            def _empty(v, *placeholders):
                if v is None:
                    return True
                if isinstance(v, str) and v.strip() in ("", *placeholders):
                    return True
                return False

            if isinstance(alignment_arg, str) and alignment_arg.strip() in ("", "{alignment}"):
                alignment_arg = None
            if isinstance(special_fmt, str) and special_fmt.strip() in ("", "{special_format}"):
                special_fmt = None
            if _empty(outline, "{outline_level}"):
                outline = None
            if _empty(sb, "{space_before}"):
                sb = None
            if _empty(sa, "{space_after}"):
                sa = None
            if _empty(il, "{indent_left}"):
                il = None
            if _empty(ir, "{indent_right}"):
                ir = None
            if (
                line_spacing is None
                and indent_flag is None
                and alignment_arg is None
                and special_fmt is None
                and outline is None
                and sb is None
                and sa is None
                and il is None
                and ir is None
            ):
                raise ValueError(
                    f"desktop_set_paragraph needs at least one paragraph attribute: {step.get('name')}"
                )
            select_mode = self._step_arg(step, context, "select") or "paragraph"
            line = self._step_arg(step, context, "line")
            paragraph = self._step_arg(step, context, "paragraph")
            line_n = int(line) if line is not None and str(line).strip() not in ("", "{line}") else None
            para_n = (
                int(paragraph)
                if paragraph is not None and str(paragraph).strip() not in ("", "{paragraph}")
                else None
            )
            focus_doc = bool(step.get("focus_document_first", True))
            if "focus_document_first" in (step.get("args") or {}):
                focus_doc = bool(step["args"]["focus_document_first"])
            timeout_override = self._step_arg(step, context, "timeout_s")
            timeout_val = float(timeout_override) if timeout_override is not None else timeout_s

            from manual_agent.wps_app import set_wps_paragraph

            def _set_para() -> dict[str, Any]:
                return set_wps_paragraph(
                    desktop,
                    line_spacing=str(line_spacing) if line_spacing is not None else None,
                    first_line_indent=indent_flag,
                    special_format=str(special_fmt) if special_fmt is not None else None,
                    alignment=str(alignment_arg) if alignment_arg is not None else None,
                    outline_level=outline,
                    space_before=sb,
                    space_after=sa,
                    indent_left=il,
                    indent_right=ir,
                    indent_unit=str(iu) if iu is not None and str(iu).strip() not in ("", "{indent_unit}") else None,
                    space_unit=str(su) if su is not None and str(su).strip() not in ("", "{space_unit}") else None,
                    line=line_n,
                    paragraph=para_n,
                    select=str(select_mode),
                    focus_document_first=focus_doc,
                    timeout_s=timeout_val,
                )

            result = await asyncio.to_thread(_set_para)
            outputs[step.get("output_key") or "paragraph"] = result
            return result

        raise ValueError(f"Unsupported desktop tool: {tool_name}")

    def _maybe_condition_skip(
        self,
        step: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any] | None:
        missing_arg = step.get("skip_if_missing_arg")
        if missing_arg and not context.get(str(missing_arg)):
            return {"skipped": True, "reason": f"missing_arg:{missing_arg}"}
        true_arg = step.get("skip_if_arg_true")
        if true_arg and bool(context.get(str(true_arg), False)):
            return {"skipped": True, "reason": f"arg_true:{true_arg}"}
        false_arg = step.get("skip_if_arg_false")
        if false_arg and not bool(context.get(str(false_arg), False)):
            return {"skipped": True, "reason": f"arg_false:{false_arg}"}
        dry_run_missing_arg = step.get("skip_if_dry_run_and_missing_arg")
        if (
            dry_run_missing_arg
            and context.get("dry_run", True)
            and not context.get(str(dry_run_missing_arg))
        ):
            return {"skipped": True, "reason": f"dry_run_missing_arg:{dry_run_missing_arg}"}
        # Generic URL gates (site-agnostic): skip secondary steps once navigation already happened.
        url_now = ""
        try:
            if self.browser and self.browser.page:
                url_now = self.browser.page.url or ""
        except Exception:
            url_now = ""
        if step.get("skip_if_url_contains") and str(step["skip_if_url_contains"]) in url_now:
            return {
                "skipped": True,
                "reason": f"url_contains:{step['skip_if_url_contains']}",
                "current_url": url_now,
            }
        if step.get("skip_if_url_not_contains") and str(step["skip_if_url_not_contains"]) not in url_now:
            return {
                "skipped": True,
                "reason": f"url_not_contains:{step['skip_if_url_not_contains']}",
                "current_url": url_now,
            }
        # Skip when current URL matches none of the listed substrings (still on target surface).
        need_any = step.get("skip_unless_url_contains_any")
        if need_any:
            needles = need_any if isinstance(need_any, list) else [need_any]
            if not any(str(n) in url_now for n in needles if n):
                return {
                    "skipped": True,
                    "reason": f"url_misses_all:{needles}",
                    "current_url": url_now,
                }
        return None

    async def _maybe_safety_skip(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        selectors_used: dict[str, str],
    ) -> dict[str, Any] | None:
        safety = step.get("safety") or {}
        reason: str | None = None
        if safety.get("skip_when_dry_run") and context.get("dry_run", True):
            reason = "dry_run"
        confirm_arg = safety.get("confirm_arg")
        if confirm_arg and not context.get(str(confirm_arg), False):
            reason = f"missing_confirm:{confirm_arg}"
        if not reason:
            return None

        selector_used: str | None = None
        fallback_index: int | None = None
        tool_name = str(step.get("tool") or "")
        if (
            safety.get("validate_selector_on_skip", True)
            and (step.get("selector") or step.get("selector_key"))
            and tool_name.startswith("browser_")
            and self.browser is not None
        ):
            selector_used, _, fallback_index = await self._resolve_locator(manual, step, context)
            self._remember_selector(step, selector_used, selectors_used)
        return {
            "skipped": True,
            "reason": reason,
            "selector_used": selector_used,
            "fallback_index": fallback_index,
        }

    async def _upload_file(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        outputs: dict[str, Any],
        selectors_used: dict[str, str],
    ) -> dict[str, Any]:
        if self.browser is None:
            raise RuntimeError("browser_upload_file requires BrowserTool")
        file_path_value = self._step_arg(step, context, "file_path", "file_path_template", "file_path_arg")
        if not file_path_value and step.get("skip_if_missing_arg"):
            return {"skipped": True, "reason": "missing_file_path"}
        if not file_path_value:
            raise ValueError(f"browser_upload_file step missing file path: {step.get('name')}")

        file_path = Path(str(file_path_value))
        if not file_path.exists():
            raise FileNotFoundError(f"Upload file not found: {file_path}")

        selector, locator, fallback_index = await self._resolve_locator(
            manual,
            step,
            context,
            state="attached",
        )
        if selector.startswith("button_then_input:"):
            button_selector, input_selector = self._split_button_then_input(selector)
            await self.browser.page.locator(button_selector).first.click(timeout=self._interaction_timeout_ms(step))
            locator = self.browser.page.locator(input_selector).first
            await locator.wait_for(state="attached", timeout=self._interaction_timeout_ms(step))
        await locator.set_input_files(str(file_path))
        outputs[step.get("output_key") or "uploaded_file"] = str(file_path)
        self._remember_selector(step, selector, selectors_used)
        return {
            "selector_used": selector,
            "fallback_index": fallback_index,
            "file_path": str(file_path),
        }

    async def _ensure_element_state(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        outputs: dict[str, Any],
        selectors_used: dict[str, str],
    ) -> dict[str, Any]:
        desired_state = self._render_value(step.get("desired_state") or step.get("state"), context)
        if not desired_state:
            raise ValueError(f"browser_ensure_element_state step missing desired_state: {step.get('name')}")

        selector, before_state, fallback_index = await self._read_step_element_state(
            manual,
            step,
            context,
            state_name=str(desired_state),
        )
        self._remember_selector(step, selector, selectors_used)

        before_match = self._state_matches(manual, str(desired_state), before_state)
        if before_match["matched"]:
            return {
                "skipped": True,
                "reason": "already_satisfied",
                "selector_used": selector,
                "fallback_index": fallback_index,
                "desired_state": desired_state,
                "before_state": before_state,
                "after_state": before_state,
                "action_taken": False,
                "state_match": before_match,
            }

        safety = step.get("safety") or {}
        confirm_arg = safety.get("confirm_arg")
        blocked_reason: str | None = None
        if context.get("dry_run", True):
            blocked_reason = "dry_run"
        elif confirm_arg and not context.get(str(confirm_arg), False):
            blocked_reason = f"missing_confirm:{confirm_arg}"
        if blocked_reason:
            return {
                "skipped": True,
                "reason": blocked_reason,
                "would_act": True,
                "selector_used": selector,
                "fallback_index": fallback_index,
                "desired_state": desired_state,
                "before_state": before_state,
                "after_state": before_state,
                "action_taken": False,
                "state_match": before_match,
            }

        corrective_action = step.get("corrective_action") or "click"
        if corrective_action not in ("click", "fill"):
            raise ValueError(f"Unsupported corrective_action for ensure state: {corrective_action}")

        _, locator, _ = await self._resolve_locator(manual, step, context)

        if corrective_action == "click":
            await locator.click(timeout=self._interaction_timeout_ms(step))
        elif corrective_action == "fill":
            value = step.get("corrective_value") or ""
            if not value:
                raise ValueError(f"corrective_action=fill requires corrective_value in step: {step.get('name')}")
            await self._set_text(locator, str(value), step)
        await locator.click(timeout=self._interaction_timeout_ms(step))
        if step.get("post_action_wait_ms"):
            await self.browser.page.wait_for_timeout(int(step["post_action_wait_ms"]))

        _, after_state, _ = await self._read_step_element_state(
            manual,
            step,
            context,
            state_name=str(desired_state),
        )
        after_match = self._state_matches(manual, str(desired_state), after_state)
        outputs[step.get("output_key") or f"{step.get('name', 'ensure')}_state"] = after_state
        if after_match["matched"]:
            return {
                "selector_used": selector,
                "fallback_index": fallback_index,
                "desired_state": desired_state,
                "before_state": before_state,
                "after_state": after_state,
                "action_taken": True,
                "state_match": after_match,
            }

        screenshot_path = await self._capture_failure_screenshot(
            step.get("name") or "ensure_element_state",
            step,
        )
        failed_condition = after_match.get("failed_condition") or f"state_is:{desired_state}"
        return {
            "success": False,
            "selector_used": selector,
            "fallback_index": fallback_index,
            "desired_state": desired_state,
            "before_state": before_state,
            "after_state": after_state,
            "action_taken": True,
            "failed_condition": failed_condition,
            "error_message": f"Element state did not reach desired state: {desired_state}",
            "screenshot_path": str(screenshot_path) if screenshot_path else None,
            "state_match": after_match,
        }

    async def _read_step_element_state(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        state_name: str | None = None,
    ) -> tuple[str, dict[str, Any], int]:
        if self.browser is None:
            raise RuntimeError("Element state reads require BrowserTool")
        state_definition = self._state_definition(manual, state_name) if state_name else {}
        step_with_state_selector = dict(step)
        if not step_with_state_selector.get("selector_key") and state_definition.get("selector_key"):
            step_with_state_selector["selector_key"] = state_definition["selector_key"]
        selector, _, fallback_index = await self._resolve_locator(
            manual,
            step_with_state_selector,
            context,
            state="attached",
        )
        attributes = step.get("attributes") or state_definition.get("attributes") or []
        state = await self.browser.get_element_state(
            selector,
            attributes=[str(item) for item in attributes],
            timeout_ms=self._interaction_timeout_ms(step),
        )
        return selector, state, fallback_index

    async def _resolve_locator(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        state: str = "visible",
    ) -> tuple[str, Any, int]:
        if self.browser is None:
            raise RuntimeError("Locator resolution requires BrowserTool")
        selectors = self._selectors_for(manual, step, context)
        if not selectors:
            raise ValueError(f"No selector defined for step: {step.get('name')}")

        timeout_ms = self._interaction_timeout_ms(step)
        last_error: Exception | None = None
        for index, selector in enumerate(selectors):
            try:
                locator_selector = selector
                target_state = state
                if selector.startswith("button_then_input:"):
                    _, locator_selector = self._split_button_then_input(selector)
                    target_state = "attached"
                locator = self.browser.page.locator(locator_selector).first
                await locator.wait_for(state=target_state, timeout=timeout_ms)
                return selector, locator, index
            except Exception as exc:
                last_error = exc
                continue
        raise RuntimeError(
            f"No selector matched for step {step.get('name')}: {selectors}. Last error: {last_error}"
        )

    def _selectors_for(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
    ) -> list[str]:
        selectors: list[str] = []
        if step.get("selector"):
            selectors.append(str(step["selector"]))
        selector_key = step.get("selector_key")
        if selector_key:
            selector_data = (manual.get("selectors") or {}).get(str(selector_key))
            if isinstance(selector_data, str):
                selectors.append(selector_data)
            elif isinstance(selector_data, list):
                selectors.extend(str(item) for item in selector_data)
            elif isinstance(selector_data, dict):
                primary = selector_data.get("primary")
                fallback = selector_data.get("fallback") or selector_data.get("fallback_selectors") or []
                if primary:
                    selectors.append(str(primary))
                selectors.extend(str(item) for item in fallback)
        selectors.extend(str(item) for item in step.get("fallback_selectors") or [])
        return [str(self._render_value(selector, context)) for selector in selectors if selector]

    async def _collect_elements(
        self,
        selectors: list[str],
        step: dict[str, Any],
        context: dict[str, Any],
    ) -> list[dict[str, Any]]:
        max_results = int(step.get("max_results") or 20)
        elements: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for selector in selectors:
            rendered_selector = str(self._render_value(selector, context))
            locator = self.browser.page.locator(rendered_selector)
            try:
                count = min(await locator.count(), max_results)
            except Exception:
                continue
            for index in range(count):
                item = locator.nth(index)
                try:
                    text = (await item.inner_text(timeout=1000)).strip()
                except Exception:
                    text = ""
                try:
                    href = await item.get_attribute("href", timeout=1000)
                except Exception:
                    href = None
                key = (text, href or "")
                if not text and not href:
                    continue
                if key in seen:
                    continue
                seen.add(key)
                elements.append(
                    {
                        "selector": rendered_selector,
                        "index": index,
                        "text": " ".join(text.split()),
                        "href": href,
                    }
                )
                if len(elements) >= max_results:
                    return elements
        return elements

    async def _set_text(self, locator: Any, text: str, step: dict[str, Any]) -> None:
        is_ce = False
        try:
            is_ce = await locator.evaluate(
                "el => el.contentEditable === 'true' || el.isContentEditable"
            )
        except Exception:
            pass

        if is_ce:
            await self.browser.fill_cdp(locator, text)
            # Nudge SPA editors (Draft.js etc.) so publish buttons leave disabled.
            try:
                await locator.evaluate(
                    """el => {
                      el.dispatchEvent(new InputEvent('input', {bubbles: true, data: el.innerText || ''}));
                      el.dispatchEvent(new Event('change', {bubbles: true}));
                      el.blur();
                    }"""
                )
            except Exception:
                pass
            settle_ms = int(step.get("post_fill_wait_ms") or 300)
            if settle_ms > 0 and self.browser and self.browser.page:
                await self.browser.page.wait_for_timeout(settle_ms)
            return

        try:
            await locator.fill(text, timeout=self._interaction_timeout_ms(step))
        except Exception:
            import sys
            select_all = "Meta+A" if sys.platform == "darwin" else "Control+A"
            await locator.click(timeout=self._interaction_timeout_ms(step))
            await self.browser.page.keyboard.press(select_all)
            await self.browser.page.keyboard.insert_text(text)
        try:
            await locator.evaluate(
                """el => {
                  el.dispatchEvent(new Event('input', {bubbles: true}));
                  el.dispatchEvent(new Event('change', {bubbles: true}));
                  el.blur();
                }"""
            )
        except Exception:
            pass
        settle_ms = int(step.get("post_fill_wait_ms") or 300)
        if settle_ms > 0 and self.browser and self.browser.page:
            await self.browser.page.wait_for_timeout(settle_ms)

    def _state_matches(
        self,
        manual: dict[str, Any],
        state_name: str,
        element_state: dict[str, Any],
    ) -> dict[str, Any]:
        state_definition = self._state_definition(manual, state_name)
        if not state_definition:
            return {
                "matched": False,
                "state_name": state_name,
                "failed_condition": f"unknown_state:{state_name}",
            }
        return self._conditions_match(
            state_definition,
            element_state,
            state_name=state_name,
        )

    def _state_definition(self, manual: dict[str, Any], state_name: str | None) -> dict[str, Any]:
        if not state_name:
            return {}
        state_definition = (manual.get("states") or {}).get(state_name)
        return state_definition if isinstance(state_definition, dict) else {}

    def _conditions_match(
        self,
        definition: dict[str, Any],
        element_state: dict[str, Any],
        state_name: str | None = None,
    ) -> dict[str, Any]:
        any_conditions = definition.get("any")
        all_conditions = definition.get("all")
        if any_conditions:
            failures: list[str] = []
            for condition in any_conditions:
                result = self._condition_matches(condition, element_state)
                if result["matched"]:
                    return {
                        "matched": True,
                        "state_name": state_name,
                        "matched_condition": condition,
                    }
                failures.append(result["failed_condition"])
            return {
                "matched": False,
                "state_name": state_name,
                "failed_condition": "; ".join(failures),
            }
        if all_conditions:
            for condition in all_conditions:
                result = self._condition_matches(condition, element_state)
                if not result["matched"]:
                    return {
                        "matched": False,
                        "state_name": state_name,
                        "failed_condition": result["failed_condition"],
                    }
            return {"matched": True, "state_name": state_name}

        simple_conditions = [
            {key: value}
            for key, value in definition.items()
            if key
            not in {
                "selector_key",
                "description",
                "attributes",
            }
        ]
        for condition in simple_conditions:
            result = self._condition_matches(condition, element_state)
            if not result["matched"]:
                return {
                    "matched": False,
                    "state_name": state_name,
                    "failed_condition": result["failed_condition"],
                }
        return {"matched": True, "state_name": state_name}

    def _condition_matches(self, condition: Any, element_state: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(condition, dict):
            return {"matched": False, "failed_condition": f"invalid_condition:{condition}"}
        if "any" in condition:
            failures: list[str] = []
            for item in condition["any"] or []:
                result = self._condition_matches(item, element_state)
                if result["matched"]:
                    return {"matched": True, "matched_condition": item}
                failures.append(result["failed_condition"])
            return {"matched": False, "failed_condition": "; ".join(failures)}
        if "all" in condition:
            for item in condition["all"] or []:
                result = self._condition_matches(item, element_state)
                if not result["matched"]:
                    return result
            return {"matched": True}
        if "attribute_equals" in condition:
            expected = condition["attribute_equals"]
            name = str(expected.get("name"))
            value = str(expected.get("value"))
            actual = str((element_state.get("attributes") or {}).get(name, ""))
            return {
                "matched": actual == value,
                "failed_condition": f"attribute_equals:{name}:{value}:actual={actual}",
            }
        if "attribute_contains" in condition:
            expected = condition["attribute_contains"]
            name = str(expected.get("name"))
            value = str(expected.get("value"))
            actual = str((element_state.get("attributes") or {}).get(name, ""))
            return {
                "matched": value in actual,
                "failed_condition": f"attribute_contains:{name}:{value}:actual={actual}",
            }
        if "text_contains" in condition:
            value = str(condition["text_contains"])
            actual = str(element_state.get("text") or "")
            return {
                "matched": value in actual,
                "failed_condition": f"text_contains:{value}:actual={actual}",
            }
        if "text_not_contains" in condition:
            value = str(condition["text_not_contains"])
            actual = str(element_state.get("text") or "")
            return {
                "matched": value not in actual,
                "failed_condition": f"text_not_contains:{value}:actual={actual}",
            }
        if "class_contains" in condition:
            value = str(condition["class_contains"])
            classes = [str(item) for item in element_state.get("classes") or []]
            return {
                "matched": value in classes,
                "failed_condition": f"class_contains:{value}:actual={' '.join(classes)}",
            }
        if "class_not_contains" in condition:
            value = str(condition["class_not_contains"])
            classes = [str(item) for item in element_state.get("classes") or []]
            return {
                "matched": value not in classes,
                "failed_condition": f"class_not_contains:{value}:actual={' '.join(classes)}",
            }
        for boolean_key in ("visible", "enabled", "checked", "selected"):
            if boolean_key in condition:
                expected_bool = bool(condition[boolean_key])
                actual = element_state.get(boolean_key)
                return {
                    "matched": actual == expected_bool,
                    "failed_condition": f"{boolean_key}:{expected_bool}:actual={actual}",
                }
        return {
            "matched": False,
            "failed_condition": f"unsupported_condition:{condition}",
        }

    async def _check_success_conditions(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        outputs: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        conditions = step.get("success_conditions", step.get("success_condition"))
        if not conditions:
            return
        if isinstance(conditions, dict):
            conditions = [conditions]
        for condition in conditions:
            if not isinstance(condition, dict):
                continue
            if "window_name_matches" in condition:
                pattern = str(self._render_value(condition["window_name_matches"], context))
                window_name = str(result.get("window_name") or "")
                if not window_name and self.desktop is not None:
                    try:
                        window_name = str(self.desktop.window_info().get("window_name") or "")
                    except Exception:
                        window_name = str((outputs.get("window") or {}).get("window_name") or "")
                if not re.search(pattern, window_name or ""):
                    raise RuntimeError(
                        f"window_name_matches failed: pattern={pattern!r} name={window_name!r}"
                    )
            if "control_name_exists" in condition:
                name = str(self._render_value(condition["control_name_exists"], context))
                if self.desktop is None:
                    raise RuntimeError("control_name_exists requires DesktopTool")
                try:
                    await asyncio.to_thread(
                        self.desktop.wait_for_name,
                        name,
                        timeout_s=float(condition.get("timeout_s") or 3.0),
                    )
                except Exception as exc:
                    raise RuntimeError(f"control_name_exists failed for {name!r}: {exc}") from exc
            if "file_exists" in condition:
                path_val = self._render_value(condition["file_exists"], context)
                if not path_val:
                    path_val = result.get("path") or outputs.get("saved_path")
                if not path_val or not Path(str(path_val)).is_file():
                    raise RuntimeError(f"file_exists failed: {path_val!r}")
            if "state_is" in condition:
                state_name = str(self._render_value(condition["state_is"], context))
                _, element_state, _ = await self._read_step_element_state(
                    manual,
                    {**step, **({"selector_key": condition["selector_key"]} if condition.get("selector_key") else {})},
                    context,
                    state_name=state_name,
                )
                match = self._state_matches(manual, state_name, element_state)
                if not match["matched"]:
                    raise RuntimeError(
                        f"Expected state {state_name}, failed: {match.get('failed_condition')}"
                    )
            if "state_is_not" in condition:
                state_name = str(self._render_value(condition["state_is_not"], context))
                _, element_state, _ = await self._read_step_element_state(
                    manual,
                    {**step, **({"selector_key": condition["selector_key"]} if condition.get("selector_key") else {})},
                    context,
                    state_name=state_name,
                )
                match = self._state_matches(manual, state_name, element_state)
                if match["matched"]:
                    raise RuntimeError(f"Expected state not to be {state_name}")
            if self._is_element_state_condition(condition):
                condition_step = dict(step)
                if condition.get("selector_key"):
                    condition_step["selector_key"] = condition["selector_key"]
                _, element_state, _ = await self._read_step_element_state(
                    manual,
                    condition_step,
                    context,
                )
                condition_without_selector = {
                    key: value for key, value in condition.items() if key != "selector_key"
                }
                match = self._condition_matches(condition_without_selector, element_state)
                if not match["matched"]:
                    raise RuntimeError(f"Element state condition failed: {match['failed_condition']}")
            if "url_contains" in condition:
                expected = str(self._render_value(condition["url_contains"], context))
                if self.browser is None or expected not in self.browser.page.url:
                    raise RuntimeError(
                        f"URL does not contain {expected}: {getattr(getattr(self.browser, 'page', None), 'url', None)}"
                    )
            if "min_results" in condition:
                min_results = int(condition["min_results"])
                results = result.get("results") or outputs.get(step.get("results_key") or "results") or []
                if len(results) < min_results:
                    raise RuntimeError(f"Expected at least {min_results} result(s), got {len(results)}")
            if "output_exists" in condition:
                key = str(condition["output_exists"])
                if not outputs.get(key) and not result.get(key):
                    raise RuntimeError(f"Expected output to exist: {key}")
            visible_value = condition.get("selector_visible") or condition.get("visible")
            selector_key = visible_value if not isinstance(visible_value, bool) else None
            if selector_key and self.browser is not None:
                selectors = self._selectors_for(manual, {"selector_key": selector_key}, context)
                if not selectors:
                    raise RuntimeError(f"Unknown selector key in success condition: {selector_key}")
                matched = False
                for selector in selectors:
                    try:
                        locator_selector = selector
                        state = "visible"
                        if selector.startswith("button_then_input:"):
                            _, locator_selector = self._split_button_then_input(selector)
                            state = "attached"
                        await self.browser.page.locator(locator_selector).first.wait_for(
                            state=state,
                            timeout=1000,
                        )
                        matched = True
                        break
                    except Exception:
                        continue
                if not matched:
                    raise RuntimeError(f"Success selector is not visible: {selector_key}")
            if "text_contains" in condition and not condition.get("selector_key"):
                expected_text = str(self._render_value(condition["text_contains"], context))
                body_text = outputs.get("observe", {}).get("body_text", "")
                snap = outputs.get("observe", {}).get("snapshot_text", "")
                if expected_text not in body_text and expected_text not in snap:
                    raise RuntimeError(f"Observed text does not contain: {expected_text}")

    def _is_element_state_condition(self, condition: dict[str, Any]) -> bool:
        if condition.get("selector_key") and len(condition) == 1:
            return False
        state_keys = {
            "attribute_equals",
            "attribute_contains",
            "text_not_contains",
            "class_contains",
            "class_not_contains",
            "enabled",
            "checked",
            "selected",
        }
        if any(key in condition for key in state_keys):
            return True
        if "text_contains" in condition and condition.get("selector_key"):
            return True
        return isinstance(condition.get("visible"), bool)

    def _build_context(
        self,
        manual: dict[str, Any],
        args: dict[str, Any],
        dry_run: bool,
    ) -> dict[str, Any]:
        explicit_provided = args.get("__provided_arg_keys")
        if explicit_provided is not None:
            provided_arg_keys = tuple(str(key) for key in explicit_provided)
        else:
            provided_arg_keys = tuple(
                str(key)
                for key in args
                if not str(key).startswith("__") and not str(key).endswith("_url") and str(key) != "dry_run"
            )
        context: dict[str, Any] = {}
        context.update(manual.get("defaults") or {})
        context.update(args)
        context["dry_run"] = dry_run
        for key, value in list(context.items()):
            context[f"{key}_url"] = quote(str(value))
        context["__provided_arg_keys"] = provided_arg_keys
        return context

    def _bool_value(self, value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in ("", "none", "null"):
            return default
        if text in ("1", "true", "yes", "on", "y"):
            return True
        if text in ("0", "false", "no", "off", "n"):
            return False
        return bool(value)

    def _step_arg(self, step: dict[str, Any], context: dict[str, Any], *keys: str) -> Any:
        args = step.get("args") or {}
        for key in keys:
            if key in step:
                value = step[key]
                if key.endswith("_key") or key.endswith("_arg"):
                    return context.get(str(value))
                return self._render_value(value, context)
            if key in args:
                value = args[key]
                if key.endswith("_key") or key.endswith("_arg"):
                    return context.get(str(value))
                return self._render_value(value, context)
        return None

    def _placeholder_key(self, value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        formatter = Formatter()
        parsed = list(formatter.parse(value))
        if len(parsed) != 1:
            return None
        literal, field_name, format_spec, conversion = parsed[0]
        if literal or not field_name or format_spec or conversion is not None:
            return None
        if value.strip() != "{" + field_name + "}":
            return None
        return field_name

    def _render_value(self, value: Any, context: dict[str, Any]) -> Any:
        if isinstance(value, str):
            formatter = Formatter()
            parsed_keys = [field_name for _, field_name, _, _ in formatter.parse(value) if field_name]
            if not parsed_keys:
                return value
            if len(parsed_keys) == 1 and value.strip() == "{" + parsed_keys[0] + "}":
                return context.get(parsed_keys[0], value)
            return value.format_map(_SafeFormatDict(context))
        if isinstance(value, list):
            return [self._render_value(item, context) for item in value]
        if isinstance(value, dict):
            return {key: self._render_value(item, context) for key, item in value.items()}
        return value

    def _remember_selector(
        self,
        step: dict[str, Any],
        selector: str,
        selectors_used: dict[str, str],
    ) -> None:
        selector_key = step.get("selector_key")
        if selector_key:
            selectors_used[str(selector_key)] = selector

    def _maybe_create_fallback_candidate(
        self,
        manual_name: str,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.candidate_manager:
            return None
        if result.get("skipped"):
            return None
        fallback_index = result.get("fallback_index")
        if not isinstance(fallback_index, int) or fallback_index <= 0:
            return None
        selector_key = step.get("selector_key")
        selector_used = result.get("selector_used")
        if not selector_key or not selector_used:
            return None

        proposed_selector = self._promote_selector_candidate(
            manual,
            str(selector_key),
            str(selector_used),
        )
        if not proposed_selector:
            return None

        step_name = step.get("name") or "manual_step"
        fingerprint = f"fallback-selector::{manual_name}::{selector_key}::{selector_used}"
        page_url = None
        if self.browser is not None and getattr(self.browser, "page", None) is not None:
            page_url = self.browser.page.url
        candidate = self.candidate_manager.create(
            target_manual=manual_name,
            summary=(
                f"步骤 {step_name} 成功命中 fallback selector，建议将 "
                f"{selector_key} 的 selector 优先级前移。"
            ),
            proposed_patch={
                "operation": "merge_selectors",
                "target_manual": manual_name,
                "selectors": {str(selector_key): proposed_selector},
            },
            evidence={
                "source": "manual_runner_fallback_hit",
                "manual_name": manual_name,
                "task_name": manual.get("task_name"),
                "step_name": step_name,
                "tool": step.get("tool"),
                "selector_key": selector_key,
                "selector_used": selector_used,
                "fallback_index": fallback_index,
                "url": page_url,
                "success_conditions": step.get("success_conditions", step.get("success_condition")),
                "dry_run": context.get("dry_run", True),
            },
            confidence=0.72,
            fingerprint=fingerprint,
        )
        return candidate.to_dict()

    def _promote_selector_candidate(
        self,
        manual: dict[str, Any],
        selector_key: str,
        selector_used: str,
    ) -> dict[str, Any] | None:
        selector_data = (manual.get("selectors") or {}).get(selector_key)
        if not selector_data:
            return None

        current_primary: str | None = None
        current_fallbacks: list[str] = []
        if isinstance(selector_data, str):
            current_primary = selector_data
        elif isinstance(selector_data, list):
            current_fallbacks = [str(item) for item in selector_data]
        elif isinstance(selector_data, dict):
            primary = selector_data.get("primary")
            if primary:
                current_primary = str(primary)
            fallback = selector_data.get("fallback") or selector_data.get("fallback_selectors") or []
            current_fallbacks = [str(item) for item in fallback]
        else:
            return None

        fallback_values = []
        if current_primary and current_primary != selector_used:
            fallback_values.append(current_primary)
        fallback_values.extend(item for item in current_fallbacks if item != selector_used)
        deduped_fallbacks = list(dict.fromkeys(fallback_values))
        return {"primary": selector_used, "fallback": deduped_fallbacks}

    async def _capture_failure_screenshot(self, step_name: str, step: dict[str, Any]) -> Path | None:
        handlers = step.get("failure_handlers") or step.get("failure_handling")
        if handlers and "screenshot" not in str(handlers):
            return None
        path = self._screenshot_path(step_name)
        if self.desktop is not None and getattr(self.desktop, "_window", None) is not None:
            try:
                return await asyncio.to_thread(self.desktop.screenshot, path)
            except Exception:
                pass
        if self.browser is None or not getattr(self.browser, "page", None):
            return None
        try:
            return await self.browser.screenshot(path)
        except Exception:
            return None

    async def _detect_human_checkpoint(
        self,
        manual: dict[str, Any],
        step: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.config.detect_human_blockers:
            return {"needs_human": False}
        if self.browser is None or not getattr(self.browser, "page", None):
            return {"needs_human": False}

        manual_config = manual.get("human_checkpoints") or {}
        if manual_config.get("enabled", True) is False:
            return {"needs_human": False}
        if step.get("human_checkpoint", True) is False:
            return {"needs_human": False}

        extra_keywords = manual_config.get("detect_texts") or []
        if step.get("human_checkpoint_detect_texts"):
            extra_keywords = [*extra_keywords, *step["human_checkpoint_detect_texts"]]

        result = await self.browser.detect_blockers(extra_keywords=extra_keywords)
        if not result.get("needs_human"):
            return result

        step_name = step.get("name") or "manual_step"
        screenshot_path: Path | None = None
        if self.config.screenshot_on_human_checkpoint and self.browser.page:
            try:
                screenshot_path = await self.browser.screenshot(
                    self._screenshot_path(f"{step_name}_needs_human")
                )
            except Exception:
                screenshot_path = None

        result.update(
            {
                "status": "needs_human",
                "step_name": step_name,
                "tool": step.get("tool"),
                "screenshot_path": str(screenshot_path) if screenshot_path else None,
                "resume_hint": result.get("resume_hint")
                or "请在当前浏览器中完成人工操作，然后重新调用 manual_run 继续。",
            }
        )
        self.logger.warning(
            "Manual run needs human intervention at step %s: %s",
            step_name,
            result.get("reason"),
        )
        return result

    def _screenshot_path(self, step_name: str) -> Path:
        safe_name = "".join(char if char.isalnum() else "_" for char in step_name).strip("_")
        return self.config.screenshot_dir / f"{safe_name}_{uuid.uuid4().hex[:8]}.png"

    def _interaction_timeout_ms(self, step: dict[str, Any] | None = None) -> int:
        if step and step.get("timeout_ms"):
            return int(step["timeout_ms"])
        return min(self.config.timeout_ms, 5000)

    async def _click_locator_robust(
        self,
        locator: Any,
        selector: str,
        step: dict[str, Any],
    ) -> None:
        """Click with normal → force → CDP fallbacks (disabled/overlay-prone buttons)."""
        timeout = self._interaction_timeout_ms(step)
        force = bool(step.get("force_click") or step.get("force"))
        last_exc: Exception | None = None
        try:
            await locator.click(timeout=timeout, force=force)
            return
        except Exception as exc:
            last_exc = exc
            self.logger.info("normal click failed for %s: %s", selector[:80], str(exc)[:120])
        if not force:
            try:
                await locator.click(timeout=min(timeout, 3000), force=True)
                return
            except Exception as exc:
                last_exc = exc
                self.logger.info("force click failed for %s: %s", selector[:80], str(exc)[:120])
        # CDP coordinate click bypasses Playwright actionability (disabled still may no-op site-side).
        try:
            await self.browser.click_element(selector)
            return
        except Exception as exc:
            last_exc = exc
        raise RuntimeError(
            f"All click strategies failed for {selector!r}: {last_exc}"
        ) from last_exc

    @staticmethod
    def _split_button_then_input(selector: str) -> tuple[str, str]:
        raw = selector.removeprefix("button_then_input:")
        if "->" not in raw:
            raise ValueError(f"Invalid button_then_input selector: {selector}")
        button_selector, input_selector = raw.split("->", 1)
        return button_selector.strip(), input_selector.strip()


def validate_manual_data(manual_name: str, manual: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not manual.get("task_name"):
        warnings.append("manual missing task_name")
    steps = manual.get("steps") or []
    if not isinstance(steps, list):
        errors.append("steps must be a list")
        steps = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            errors.append(f"step {index} must be a mapping")
            continue
        tool_name = step.get("tool")
        if not tool_name:
            errors.append(f"step {index} missing tool")
            continue
        if tool_name not in SUPPORTED_MANUAL_TOOLS:
            errors.append(f"step {index} uses unsupported tool: {tool_name}")
        if str(tool_name).startswith(("zhihu_", "wps_", "wechat_")):
            errors.append(f"step {index} uses domain-specific public tool: {tool_name}")
    return {
        "manual_name": manual_name,
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "supported_tools": sorted(SUPPORTED_MANUAL_TOOLS),
    }


# Backward-compatible names for older experiment imports.
ManualExecutionConfig = ManualRunConfig
ManualExecutionResult = ManualRunResult
ManualExecutor = ManualRunner
