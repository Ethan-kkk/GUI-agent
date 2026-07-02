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
    "sign in",
    "log in",
    "please login",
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
