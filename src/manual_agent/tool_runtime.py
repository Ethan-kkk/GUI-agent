from __future__ import annotations

import inspect
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.evaluator import StepLogger, ToolCallLogger
from manual_agent.logger import setup_logger
from manual_agent.manual_candidate import ManualCandidateManager
from manual_agent.manual_executor import ManualRunConfig, ManualRunner, validate_manual_data
from manual_agent.manual_manager import ManualManager
from manual_agent.vision_tool import VisionTool
from manual_agent.windows_tool import WindowsTool


PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class ToolRuntimeConfig:
    user_data_dir: str | Path = PROJECT_ROOT / ".browser-data" / "manual-agent"
    headless: bool = False
    slow_mo_ms: int = 50
    timeout_ms: int = 60000
    wait_until: str = "domcontentloaded"
    logs_dir: Path = PROJECT_ROOT / "logs"
    manual_dir: Path = PROJECT_ROOT / "manuals"


class ManualAgentTools:
    """Generic tool runtime used by the MCP server and local examples."""

    def __init__(self, config: ToolRuntimeConfig | None = None, run_id: str | None = None) -> None:
        self.config = config or ToolRuntimeConfig()
        self.run_id = run_id or str(uuid.uuid4())
        self.browser = BrowserTool(
            BrowserToolConfig(
                headless=self.config.headless,
                user_data_dir=self.config.user_data_dir,
                slow_mo_ms=self.config.slow_mo_ms,
                default_timeout_ms=self.config.timeout_ms,
            )
        )
        self.manual_manager = ManualManager(self.config.manual_dir)
        self.candidate_manager = ManualCandidateManager(
            log_path=self.config.logs_dir / "manual_candidates.jsonl",
            status_path=self.config.logs_dir / "manual_candidate_status.json",
            manual_manager=self.manual_manager,
        )
        self.windows_tool = WindowsTool()
        self.vision_tool = VisionTool()
        self.tool_logger = ToolCallLogger(self.config.logs_dir / "tool_calls.jsonl")
        self.logger = setup_logger(__name__)

    async def close(self) -> None:
        await self.browser.close()

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        operation: Callable[[], Awaitable[dict[str, Any]] | dict[str, Any]],
    ) -> dict[str, Any]:
        record = self.tool_logger.start_call(self.run_id, tool_name, arguments)
        try:
            result = operation()
            if inspect.isawaitable(result):
                result = await result
            skipped = bool(result.get("skipped"))
            self.tool_logger.finish_call(
                record,
                success=True,
                skipped=skipped,
                metadata=result,
            )
            return result
        except Exception as exc:
            screenshot_path = await self._capture_tool_failure(tool_name)
            self.tool_logger.finish_call(
                record,
                success=False,
                error_message=str(exc),
                screenshot_on_failure=str(screenshot_path) if screenshot_path else None,
            )
            raise

    async def browser_open_url(self, url: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_open_url",
            {"url": url},
            lambda: self._browser_open_url(url),
        )

    async def _browser_open_url(self, url: str) -> dict[str, Any]:
        await self.browser.start()
        opened_url = await self.browser.open_page(
            url,
            wait_until=self.config.wait_until,
            timeout_ms=self.config.timeout_ms,
        )
        return {"url": opened_url}

    async def browser_observe(self, max_text_chars: int = 1200, max_elements: int = 40) -> dict[str, Any]:
        return await self.call_tool(
            "browser_observe",
            {"max_text_chars": max_text_chars, "max_elements": max_elements},
            lambda: self._browser_observe(max_text_chars, max_elements),
        )

    async def _browser_observe(self, max_text_chars: int = 1200, max_elements: int = 40) -> dict[str, Any]:
        await self.browser.start()
        return await self.browser.observe(max_text_chars=max_text_chars, max_elements=max_elements)

    async def browser_detect_blockers(
        self,
        max_text_chars: int = 2000,
        max_elements: int = 80,
        extra_keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "browser_detect_blockers",
            {
                "max_text_chars": max_text_chars,
                "max_elements": max_elements,
                "extra_keywords": extra_keywords or [],
            },
            lambda: self._browser_detect_blockers(max_text_chars, max_elements, extra_keywords),
        )

    async def _browser_detect_blockers(
        self,
        max_text_chars: int = 2000,
        max_elements: int = 80,
        extra_keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        await self.browser.start()
        return await self.browser.detect_blockers(
            max_text_chars=max_text_chars,
            max_elements=max_elements,
            extra_keywords=extra_keywords,
        )

    async def browser_get_element_state(
        self,
        selector: str,
        attributes: list[str] | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "browser_get_element_state",
            {"selector": selector, "attributes": attributes or [], "timeout_ms": timeout_ms},
            lambda: self._browser_get_element_state(selector, attributes, timeout_ms),
        )

    async def _browser_get_element_state(
        self,
        selector: str,
        attributes: list[str] | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        await self.browser.start()
        return await self.browser.get_element_state(
            selector,
            attributes=attributes,
            timeout_ms=timeout_ms or self.config.timeout_ms,
        )

    async def browser_click_text(self, text: str, exact: bool = False) -> dict[str, Any]:
        return await self.call_tool(
            "browser_click_text",
            {"text": text, "exact": exact},
            lambda: self._browser_click_text(text=text, exact=exact),
        )

    async def _browser_click_text(self, text: str, exact: bool = False) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.page.get_by_text(text, exact=exact).first.click(
            timeout=self._interaction_timeout_ms()
        )
        return {"selector_used": f"get_by_text:{text}", "exact": exact}

    async def browser_click_selector(self, selector: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_click_selector",
            {"selector": selector},
            lambda: self._browser_click_selector(selector),
        )

    async def _browser_click_selector(self, selector: str) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.click(selector, timeout_ms=self._interaction_timeout_ms())
        return {"selector_used": selector}

    async def browser_fill_selector(self, selector: str, value: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_fill_selector",
            {"selector": selector, "value": value},
            lambda: self._browser_fill_selector(selector, value),
        )

    async def _browser_fill_selector(self, selector: str, value: str) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.fill(selector, value, timeout_ms=self.config.timeout_ms)
        return {"selector_used": selector, "text_length": len(value)}

    async def browser_press(self, key: str) -> dict[str, Any]:
        return await self.call_tool(
            "browser_press",
            {"key": key},
            lambda: self._browser_press(key),
        )

    async def _browser_press(self, key: str) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.press(key)
        return {"key": key}

    async def browser_wait_for_selector(
        self,
        selector: str,
        state: str = "visible",
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "browser_wait_for_selector",
            {"selector": selector, "state": state, "timeout_ms": timeout_ms},
            lambda: self._browser_wait_for_selector(selector, state, timeout_ms),
        )

    async def _browser_wait_for_selector(
        self,
        selector: str,
        state: str = "visible",
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        await self.browser.start()
        await self.browser.wait_for(
            selector,
            timeout_ms=timeout_ms or self.config.timeout_ms,
            state=state,
        )
        return {"selector_used": selector, "state": state}

    async def browser_screenshot(self, path: str | None = None, full_page: bool = True) -> dict[str, Any]:
        return await self.call_tool(
            "browser_screenshot",
            {"path": path, "full_page": full_page},
            lambda: self._browser_screenshot(path=path, full_page=full_page),
        )

    async def _browser_screenshot(self, path: str | None = None, full_page: bool = True) -> dict[str, Any]:
        await self.browser.start()
        target = Path(path) if path else self._screenshot_path("browser_screenshot")
        screenshot_path = await self.browser.screenshot(target, full_page=full_page)
        return {"path": str(screenshot_path)}

    async def manual_list(self) -> dict[str, Any]:
        return await self.call_tool("manual_list", {}, self._manual_list)

    def _manual_list(self) -> dict[str, Any]:
        manuals: list[dict[str, Any]] = []
        for path in self.manual_manager.list_manuals():
            name = path.relative_to(self.config.manual_dir).with_suffix("").as_posix()
            item: dict[str, Any] = {"name": name, "path": str(path)}
            try:
                data = self.manual_manager.read_manual(path)
                item["task_name"] = data.get("task_name")
                item["description"] = data.get("description")
            except Exception as exc:
                item["error"] = str(exc)
            manuals.append(item)
        return {"manuals": manuals}

    async def manual_get(self, name: str) -> dict[str, Any]:
        return await self.call_tool(
            "manual_get",
            {"name": name},
            lambda: {"name": name, "manual": self.manual_manager.read_manual(name)},
        )

    async def manual_validate(self, name: str) -> dict[str, Any]:
        return await self.call_tool(
            "manual_validate",
            {"name": name},
            lambda: validate_manual_data(name, self.manual_manager.read_manual(name)),
        )

    async def manual_run(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "manual_run",
            {"name": name, "args": args or {}, "dry_run": dry_run},
            lambda: self._manual_run(name=name, args=args or {}, dry_run=dry_run),
        )

    async def _manual_run(self, name: str, args: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        await self.browser.start()
        config = ManualRunConfig(
            timeout_ms=int(args.get("timeout_ms", self.config.timeout_ms)),
            wait_until=args.get("wait_until", self.config.wait_until),
            screenshot_dir=self.config.logs_dir / "screenshots",
            step_log_path=self.config.logs_dir / "manual_steps.jsonl",
            detect_human_blockers=bool(args.get("detect_human_blockers", True)),
        )
        runner = ManualRunner(
            browser=self.browser,
            manual_manager=self.manual_manager,
            step_logger=StepLogger(config.step_log_path),
            candidate_manager=self.candidate_manager,
            config=config,
        )
        result = await runner.run(name, args=args, dry_run=dry_run)
        return result.to_dict()

    async def manual_candidate_list(self, include_resolved: bool = False) -> dict[str, Any]:
        return await self.call_tool(
            "manual_candidate_list",
            {"include_resolved": include_resolved},
            lambda: {"candidates": self.candidate_manager.list(include_resolved=include_resolved)},
        )

    async def manual_candidate_create(
        self,
        target_manual: str,
        summary: str,
        proposed_patch: dict[str, Any],
        evidence: dict[str, Any] | None = None,
        confidence: float = 0.0,
        fingerprint: str | None = None,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "manual_candidate_create",
            {
                "target_manual": target_manual,
                "summary": summary,
                "proposed_patch": proposed_patch,
                "evidence": evidence or {},
                "confidence": confidence,
                "fingerprint": fingerprint,
            },
            lambda: self.candidate_manager.create(
                target_manual=target_manual,
                summary=summary,
                proposed_patch=proposed_patch,
                evidence=evidence or {},
                confidence=confidence,
                fingerprint=fingerprint,
            ).to_dict(),
        )

    async def manual_candidate_get(self, candidate_id: str) -> dict[str, Any]:
        return await self.call_tool(
            "manual_candidate_get",
            {"candidate_id": candidate_id},
            lambda: self.candidate_manager.get(candidate_id),
        )

    async def manual_candidate_apply(self, candidate_id: str) -> dict[str, Any]:
        return await self.call_tool(
            "manual_candidate_apply",
            {"candidate_id": candidate_id},
            lambda: self.candidate_manager.apply(candidate_id),
        )

    async def manual_candidate_reject(
        self,
        candidate_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "manual_candidate_reject",
            {"candidate_id": candidate_id, "reason": reason},
            lambda: self.candidate_manager.reject(candidate_id, reason=reason),
        )

    async def log_recent_tool_calls(self, limit: int = 20) -> dict[str, Any]:
        return await self.call_tool(
            "log_recent_tool_calls",
            {"limit": limit},
            lambda: {"records": self._tail_jsonl(self.config.logs_dir / "tool_calls.jsonl", limit)},
        )

    async def log_failure_screenshots(self, limit: int = 20) -> dict[str, Any]:
        return await self.call_tool(
            "log_failure_screenshots",
            {"limit": limit},
            lambda: {"screenshots": self._list_failure_screenshots(limit)},
        )

    async def manual_stats(self, limit: int = 200) -> dict[str, Any]:
        return await self.call_tool(
            "manual_stats",
            {"limit": limit},
            lambda: self._manual_stats(limit),
        )

    async def desktop_open_app(self, app_name: str) -> dict[str, Any]:
        return await self.call_tool(
            "desktop_open_app",
            {"app_name": app_name},
            lambda: self.windows_tool.open_app(app_name),
        )

    async def desktop_click_element(self, element: str) -> dict[str, Any]:
        return await self.call_tool(
            "desktop_click_element",
            {"element": element},
            lambda: self.windows_tool.click_element(element),
        )

    async def desktop_type_text(self, text: str, element: str | None = None) -> dict[str, Any]:
        return await self.call_tool(
            "desktop_type_text",
            {"text": text, "element": element},
            lambda: self.windows_tool.type_text(text=text, element=element),
        )

    async def desktop_observe(self) -> dict[str, Any]:
        return await self.call_tool(
            "desktop_observe",
            {},
            lambda: self.windows_tool.get_ui_tree(),
        )

    async def vision_screenshot(self, output_path: str | None = None) -> dict[str, Any]:
        return await self.call_tool(
            "vision_screenshot",
            {"output_path": output_path},
            lambda: self.vision_tool.screenshot(output_path),
        )

    async def vision_locate_text(self, text: str) -> dict[str, Any]:
        return await self.call_tool(
            "vision_locate_text",
            {"text": text},
            lambda: self.vision_tool.locate_element_by_text(text),
        )

    async def vision_click_coordinates(self, x: int, y: int) -> dict[str, Any]:
        return await self.call_tool(
            "vision_click_coordinates",
            {"x": x, "y": y},
            lambda: self.vision_tool.click_by_coordinates(x, y),
        )

    async def vision_analyze_screen(self, instruction: str | None = None) -> dict[str, Any]:
        return await self.call_tool(
            "vision_analyze_screen",
            {"instruction": instruction},
            lambda: self.vision_tool.analyze_screen(instruction),
        )

    async def _capture_tool_failure(self, tool_name: str) -> Path | None:
        if not self.browser.page:
            return None
        try:
            return await self.browser.screenshot(self._screenshot_path(tool_name))
        except Exception:
            return None

    def _tail_jsonl(self, path: Path, limit: int) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()[-max(limit, 0):]
        records: list[dict[str, Any]] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                records.append({"raw": line})
        return records

    def _list_failure_screenshots(self, limit: int) -> list[dict[str, Any]]:
        screenshot_dir = self.config.logs_dir / "screenshots"
        if not screenshot_dir.exists():
            return []
        files = sorted(
            screenshot_dir.glob("*.png"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        return [
            {
                "path": str(path),
                "name": path.name,
                "size_bytes": path.stat().st_size,
                "modified_at": path.stat().st_mtime,
            }
            for path in files[:limit]
        ]

    def _manual_stats(self, limit: int) -> dict[str, Any]:
        records = self._tail_jsonl(self.config.logs_dir / "tool_calls.jsonl", limit)
        manual_runs = [record for record in records if record.get("tool_name") == "manual_run"]
        fallback_count = 0
        skipped_count = 0
        for record in manual_runs:
            metadata = record.get("metadata") or {}
            for step in metadata.get("steps") or []:
                if step.get("fallback_index", 0) > 0:
                    fallback_count += 1
                if step.get("skipped"):
                    skipped_count += 1
        successes = sum(1 for record in manual_runs if record.get("success"))
        return {
            "sample_size": len(manual_runs),
            "success_count": successes,
            "success_rate": round(successes / len(manual_runs), 4) if manual_runs else None,
            "fallback_count": fallback_count,
            "skipped_step_count": skipped_count,
        }

    def _screenshot_path(self, tool_name: str) -> Path:
        safe_name = "".join(char if char.isalnum() else "_" for char in tool_name).strip("_")
        return self.config.logs_dir / "screenshots" / f"{safe_name}_{uuid.uuid4().hex[:8]}.png"

    def _interaction_timeout_ms(self) -> int:
        return min(self.config.timeout_ms, 5000)
