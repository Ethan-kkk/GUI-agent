from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from manual_agent.logger import setup_logger


@dataclass
class PopupAction:
    name: str
    action: str
    success: bool
    selector_used: str | None = None
    error_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PopupHandler:
    """Best-effort DOM popup handler for web automation flows."""

    def __init__(self, page: Any, timeout_ms: int = 3000) -> None:
        self.page = page
        self.timeout_ms = timeout_ms
        self.logger = setup_logger(__name__)

    async def handle_known_popups(self, phase: str = "unknown") -> list[dict[str, Any]]:
        actions: list[PopupAction] = []
        actions.extend(await self._wait_for_transient_loading())
        actions.extend(await self._confirm_draft_loading_warning())
        actions.extend(await self._click_known_safe_buttons())
        actions.extend(await self._close_blocking_modal())

        if actions:
            self.logger.info(
                "Handled %s popup action(s) during %s: %s",
                len(actions),
                phase,
                [action.to_dict() for action in actions],
            )
        return [action.to_dict() for action in actions]

    async def modal_is_blocking(self) -> bool:
        for selector in (".Modal-backdrop", ".Modal-content", '[role="dialog"]'):
            locator = self.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
                return True
            except Exception:
                continue
        return False

    async def modal_text(self) -> str:
        for selector in (".Modal-content", '[role="dialog"]', ".Modal"):
            locator = self.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
                return (await locator.inner_text(timeout=1000)).strip()
            except Exception:
                continue
        return ""

    async def _wait_for_transient_loading(self) -> list[PopupAction]:
        actions: list[PopupAction] = []
        loading_selectors = [
            "text=草稿加载中",
            "text=正在加载草稿",
            "text=加载草稿",
            "text=加载中",
            "text=正在加载",
        ]
        for selector in loading_selectors:
            locator = self.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
            except Exception:
                continue

            try:
                await locator.wait_for(state="hidden", timeout=self.timeout_ms)
                actions.append(
                    PopupAction(
                        name="transient_loading",
                        action="wait_until_hidden",
                        selector_used=selector,
                        success=True,
                    )
                )
            except Exception as exc:
                text = await self.modal_text()
                actions.append(
                    PopupAction(
                        name="transient_loading",
                        action="wait_until_hidden",
                        selector_used=selector,
                        success=False,
                        error_message=str(exc),
                        metadata={"modal_text": text},
                    )
                )
            break
        return actions

    async def _confirm_draft_loading_warning(self) -> list[PopupAction]:
        actions: list[PopupAction] = []
        modal_text = await self.modal_text()
        if "草稿加载中" not in modal_text and "正在加载草稿" not in modal_text:
            return actions

        for selector in ('button:has-text("确定")', 'button:has-text("知道了")'):
            locator = self.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
                await locator.click(timeout=1500)
                await self.page.wait_for_timeout(1000)
                actions.append(
                    PopupAction(
                        name="draft_loading_warning",
                        action="confirm",
                        selector_used=selector,
                        success=True,
                        metadata={"modal_text": modal_text},
                    )
                )
                return actions
            except Exception:
                continue

        actions.append(
            PopupAction(
                name="draft_loading_warning",
                action="confirm",
                success=False,
                metadata={"modal_text": modal_text},
            )
        )
        return actions

    async def _click_known_safe_buttons(self) -> list[PopupAction]:
        actions: list[PopupAction] = []
        safe_button_selectors = [
            'button:has-text("继续编辑")',
            'button:has-text("继续写作")',
            'button:has-text("知道了")',
            'button:has-text("我知道了")',
            'button:has-text("不再提醒")',
            'button:has-text("取消")',
        ]
        for selector in safe_button_selectors:
            locator = self.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
                await locator.click(timeout=1500)
                actions.append(
                    PopupAction(
                        name="known_safe_button",
                        action="click",
                        selector_used=selector,
                        success=True,
                    )
                )
                await self.page.wait_for_timeout(500)
            except Exception:
                continue
        return actions

    async def _close_blocking_modal(self) -> list[PopupAction]:
        actions: list[PopupAction] = []
        if not await self.modal_is_blocking():
            return actions

        modal_text = await self.modal_text()
        close_selectors = [
            ".Modal-closeButton",
            ".Modal-closeButton button",
            'button[aria-label*="关闭"]',
            '[aria-label*="关闭"]',
            'button[title*="关闭"]',
            '[title*="关闭"]',
            'button:has-text("关闭")',
            'button:has-text("取消")',
            'button:has-text("知道了")',
            'button:has-text("我知道了")',
        ]

        # Share/success modals can contain words like "发布", but closing them is safe.
        safe_close_only_modal = any(
            marker in modal_text
            for marker in (
                "发布成功",
                "转发到想法",
                "复制链接",
                "生成分享图",
                "开启「送礼物」",
                "送礼物",
            )
        )
        if safe_close_only_modal:
            for selector in close_selectors + ['button:has-text("不再提醒")']:
                locator = self.page.locator(selector).first
                try:
                    await locator.wait_for(state="visible", timeout=500)
                    await locator.click(timeout=1500)
                    await self.page.wait_for_timeout(500)
                    actions.append(
                        PopupAction(
                            name="blocking_modal",
                            action="safe_close",
                            selector_used=selector,
                            success=True,
                            metadata={"modal_text": modal_text},
                        )
                    )
                    return actions
                except Exception:
                    continue

        # Do not auto-confirm destructive publish/leave/delete prompts.
        risky_words = ["发布", "删除", "离开", "放弃", "清空"]
        if any(word in modal_text for word in risky_words):
            actions.append(
                PopupAction(
                    name="blocking_modal",
                    action="skip_risky_modal",
                    success=False,
                    metadata={"modal_text": modal_text},
                )
            )
            return actions

        for selector in close_selectors:
            locator = self.page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=500)
                await locator.click(timeout=1500)
                await self.page.wait_for_timeout(500)
                actions.append(
                    PopupAction(
                        name="blocking_modal",
                        action="close",
                        selector_used=selector,
                        success=True,
                        metadata={"modal_text": modal_text},
                    )
                )
                return actions
            except Exception:
                continue

        try:
            await self.page.keyboard.press("Escape")
            await self.page.wait_for_timeout(500)
            still_blocking = await self.modal_is_blocking()
            actions.append(
                PopupAction(
                    name="blocking_modal",
                    action="press_escape",
                    success=not still_blocking,
                    metadata={"modal_text": modal_text},
                )
            )
        except Exception as exc:
            actions.append(
                PopupAction(
                    name="blocking_modal",
                    action="press_escape",
                    success=False,
                    error_message=str(exc),
                    metadata={"modal_text": modal_text},
                )
            )
        return actions
