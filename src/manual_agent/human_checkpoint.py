from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


VERIFICATION_KEYWORDS = [
    "安全验证",
    "验证码",
    "请输入验证码",
    "请完成验证",
    "拖动滑块",
    "滑块验证",
    "人机验证",
    "访问异常",
    "环境异常",
    "网络环境异常",
    "系统监测到",
    "账号存在风险",
    "网络环境存在风险",
    "请点击下方按钮进行验证",
    "verify you are human",
    "captcha",
    "unusual traffic",
]

LOGIN_KEYWORDS = [
    "扫码登录",
    "密码登录",
    "账号密码登录",
    "请登录",
    "未登录",
    "登录后",
    "登录/注册",
    "注册/登录",
    "登录探索",
    "登录查看",
    "登录后才能",
    "sign in",
    "log in",
    "please login",
]

# App download / redirect popups that block normal page interaction.
# Common on mobile-first sites (Xiaohongshu, Douyin, etc.) when accessed via desktop.
APP_REDIRECT_KEYWORDS = [
    "打开App",
    "打开看看",
    "下载App",
    "App内打开",
    "在App中查看",
    "在App内",
    "去App",
    "app内打开",
]


@dataclass
class HumanBlockerResult:
    needs_human: bool
    reason: str | None = None
    category: str | None = None
    matched_texts: list[str] = field(default_factory=list)
    resume_hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_human_blocker(
    snapshot: dict[str, Any],
    extra_keywords: list[str] | None = None,
) -> HumanBlockerResult:
    """Detect login, captcha, and anti-bot states from a compact DOM snapshot."""

    text = _snapshot_text(snapshot)
    matched_verification = _matched_keywords(text, VERIFICATION_KEYWORDS + (extra_keywords or []))
    if matched_verification:
        return HumanBlockerResult(
            needs_human=True,
            reason="verification_required",
            category="verification",
            matched_texts=matched_verification,
            resume_hint="请在当前浏览器中完成验证码/安全验证，然后重新调用 manual_run 继续。",
        )

    matched_login = _matched_keywords(text, LOGIN_KEYWORDS)
    if matched_login:
        return HumanBlockerResult(
            needs_human=True,
            reason="login_required",
            category="login",
            matched_texts=matched_login,
            resume_hint="请在当前浏览器中完成登录，然后重新调用 manual_run 继续。",
        )

    matched_app_redirect = _matched_keywords(text, APP_REDIRECT_KEYWORDS)
    if matched_app_redirect:
        return HumanBlockerResult(
            needs_human=True,
            reason="app_redirect_popup",
            category="app_redirect",
            matched_texts=matched_app_redirect,
            resume_hint="页面弹出了 App 下载/打开引导弹窗，请在浏览器中手动关闭弹窗或绕过，然后重新调用 manual_run 继续。",
        )

    return HumanBlockerResult(needs_human=False)


def _snapshot_text(snapshot: dict[str, Any]) -> str:
    parts: list[str] = [
        str(snapshot.get("url") or ""),
        str(snapshot.get("title") or ""),
        str(snapshot.get("body_text") or ""),
    ]
    parts.extend(str(item) for item in snapshot.get("modals") or [])
    for element in snapshot.get("interactive_elements") or []:
        if isinstance(element, dict):
            parts.extend(
                str(element.get(key) or "")
                for key in ("text", "aria_label", "placeholder", "title")
            )
    return "\n".join(parts).lower()


def _matched_keywords(text: str, keywords: list[str]) -> list[str]:
    matches: list[str] = []
    for keyword in keywords:
        if keyword.lower() in text:
            matches.append(keyword)
    return matches
