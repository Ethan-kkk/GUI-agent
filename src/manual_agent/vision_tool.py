"""VisionAgent — vision-driven desktop automation sub-agent for apps without UIA/DOM.

Powered by Doubao Seed 2.1 vision model via Ark API (ByteDance).
Aligns with seed_cua_best_practice's xml65 Computer-Use format and uses the
official ui-tars action parser (ui_tars.action_parser).

Architecture:
    VisionAgent.run() is a self-contained CUA sub-agent. It handles the full
    observe→think→act loop internally, using multi-turn conversation history
    (matching both seed_cua and UI-TARS-desktop patterns).

    The main Agent delegates entire tasks to VisionAgent.run() for apps
    without UIA/DOM trees (WeChat, QQ, Electron, etc.):
        Stage 1 (Zhihu/Web)    → BrowserTool (Playwright)
        Stage 2 (WPS/Client)   → DesktopTool (UIA)
        Stage 3 (WeChat/Client) → VisionAgent (vision, no UIA tree)

Usage:
    agent = VisionAgent()
    result = agent.run("在微信中搜索'火眼审阅'服务号，关注后发消息'你好'")
"""

from __future__ import annotations

import base64, ctypes, io, json, os, re, time
from pathlib import Path
from typing import Any

import win32con, win32gui

# ═══════════════════════════════════════════════════════════════════════════════
# Doubao Seed 2.1 — Ark API configuration
# ═══════════════════════════════════════════════════════════════════════════════

ARK_BASE_URL = os.environ.get("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")
ARK_MODEL = os.environ.get("ARK_MODEL", "doubao-seed-2-1-turbo-260628")
DEFAULT_TIMEOUT = int(os.environ.get("ARK_TIMEOUT", "120"))

# ═══════════════════════════════════════════════════════════════════════════════
# Prompt templates — exact copy from seed_cua_best_practice
# (examples/pure_gui_desktop_cua.py)
# ═══════════════════════════════════════════════════════════════════════════════

# Sentinel token separating reasoning from answer in xml65 format.
THINK_TOKEN = "think_never_used_51bce0c785ca2f68081bfa7d91973934"

# ── Task framework ──

CUA_TASK_SP = (
    "You are provided with a task description, a history of previous actions, "
    "and corresponding screenshots. Your goal is to perform the next action to "
    "complete the task. Please note that if performing the same action multiple "
    "times results in a static screen with no changes, you should attempt a "
    "modified or alternative action."
)

# ── Action space (pure GUI — from seed_cua_best_practice, no finished action) ──

PURE_GUI_FUNCTIONS = """{"name": "click", "description": "Mouse left single click action.", "parameters": {"type": "object", "properties": {"point": {"type": "string", "description": "Click coordinates. The format is: <point>x y</point>"}}, "required": ["point"]}}
{"name": "drag", "description": "Mouse left button drag action.", "parameters": {"type": "object", "properties": {"start_point": {"type": "string", "description": "Drag start point. The format is: <point>x y</point>"}, "end_point": {"type": "string", "description": "Drag end point. The format is: <point>x y</point>"}}, "required": ["start_point", "end_point"]}}
{"name": "hotkey", "description": "Press hotkey.", "parameters": {"type": "object", "properties": {"key": {"type": "string", "description": "Hotkeys you want to press. Split keys with a space and use lowercase."}}, "required": ["key"]}}
{"name": "left_double", "description": "Mouse left double click action.", "parameters": {"type": "object", "properties": {"point": {"type": "string", "description": "Click coordinates. The format is: <point>x y</point>"}}, "required": ["point"]}}
{"name": "right_single", "description": "Mouse right single click action.", "parameters": {"type": "object", "properties": {"point": {"type": "string", "description": "Click coordinates. The format is: <point>x y</point>"}}, "required": ["point"]}}
{"name": "scroll", "description": "Scroll action.", "parameters": {"type": "object", "properties": {"point": {"type": "string", "description": "Scroll start position. If not specified, default to execute on the current mouse position. The format is: <point>x y</point>"}, "direction": {"type": "string", "description": "Scroll direction.", "enum": ["up", "down", "left", "right"]}}, "required": ["direction", "point"]}}
{"name": "type", "description": "Type content.", "parameters": {"type": "object", "properties": {"content": {"type": "string", "description": "Type content. If you want to submit your input, use \\n at the end of content."}}, "required": ["content"]}}
{"name": "wait", "description": "Wait for a while.", "parameters": {"type": "object", "properties": {"time": {"type": "integer", "description": "Wait time in seconds."}}, "required": []}}"""

CUA_FUNCTION_SP = f"""## Function Definition

- You have access to the following functions:
{PURE_GUI_FUNCTIONS}


- To call a function, use the following structure without any suffix:

<{THINK_TOKEN}> reasoning process </{THINK_TOKEN}>
<seed:tool_call><function name="example_function_name"><parameter name="example_parameter_1" string="false|true">value_1</parameter></function></seed:tool_call>

## Important Notes
- All required parameters must be explicitly provided.
- The string attribute within the parameter tag specifies the type of the parameter value. For instance, if the value is an integer, number, or boolean, set string="false". If the value is a string, set string="true". Example:
<parameter name="parameter1" string="false">1</parameter>
<parameter name="parameter1" string="false">1.0</parameter>
<parameter name="parameter2" string="false">true</parameter>
<parameter name="parameter3" string="true">This is a test 1.</parameter>
- For complex parameter types, such as lists or objects, set string="false" and provide the parameter value in JSON format. Example:
<parameter name="parameter4" string="false">{{"key1": "value1", "key2": "value2"}}</parameter>
<parameter name="parameter5" string="false">[1, 2, 3]</parameter>"""

# ═══════════════════════════════════════════════════════════════════════════════
# Official ui-tars action parser + tool schemas
# ═══════════════════════════════════════════════════════════════════════════════

# Parse the function definitions into schema list for the official parser.
def _functions_block_to_schemas(functions_block: str) -> list[dict]:
    return [json.loads(line) for line in functions_block.strip().splitlines() if line.strip()]

PURE_GUI_SCHEMAS = _functions_block_to_schemas(PURE_GUI_FUNCTIONS)

# ═══════════════════════════════════════════════════════════════════════════════
# Client singleton
# ═══════════════════════════════════════════════════════════════════════════════

_ark_client = None


def _get_ark_client() -> "OpenAI":
    global _ark_client
    if _ark_client is None:
        from openai import OpenAI
        api_key = os.getenv("ARK_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ARK_API_KEY is required. Set in .env or environment.")
        _ark_client = OpenAI(base_url=ARK_BASE_URL, api_key=api_key, timeout=DEFAULT_TIMEOUT)
    return _ark_client


# ═══════════════════════════════════════════════════════════════════════════════
# Image utilities
# ═══════════════════════════════════════════════════════════════════════════════

GROUNDING_INPUT_SIZE = (1280, 720)


def _encode_image(image: "Image.Image", resize: bool = True) -> tuple[str, int, int]:
    from PIL import Image
    orig_w, orig_h = image.size
    if resize and image.size != GROUNDING_INPUT_SIZE:
        image = image.resize(GROUNDING_INPUT_SIZE, Image.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/png;base64,{b64}", orig_w, orig_h


# ═══════════════════════════════════════════════════════════════════════════════
# Official action parsing via ui-tars package
# ═══════════════════════════════════════════════════════════════════════════════

def _parse_actions(content: str) -> list[dict]:
    """Parse model output using official ui-tars xml65 parser.

    Falls back to regex-based parser if ui-tars package is not installed.
    Returns list of {"function": name, "parameters": {key: value}, ...}.
    Empty list = no actions = model considers task complete.
    """
    try:
        from ui_tars.action_parser import parse_xml_action_65_with_validate_soft
        return parse_xml_action_65_with_validate_soft(content, PURE_GUI_SCHEMAS)
    except ImportError:
        return _parse_actions_fallback(content)


def _extract_point(value: str) -> tuple[float, float] | None:
    """Extract (x, y) from '<point>x y</point>' in 0-1000 space."""
    if not isinstance(value, str):
        return None
    inner = value.replace("<point>", "").replace("</point>", "").strip()
    parts = inner.split()
    if len(parts) == 2:
        try:
            return float(parts[0]), float(parts[1])
        except ValueError:
            return None
    return None


def _rel_to_pixel(point: tuple[float, float], image_size: tuple[int, int]) -> tuple[int, int]:
    """Map 0-1000 relative coords to real screen pixels."""
    x, y = point
    w, h = image_size
    return round(x / 1000.0 * w), round(y / 1000.0 * h)


# ═══════════════════════════════════════════════════════════════════════════════
# Low-level input primitives
# ═══════════════════════════════════════════════════════════════════════════════

_KEY_MAP: dict[str, int] = {
    "enter": win32con.VK_RETURN, "return": win32con.VK_RETURN,
    "escape": win32con.VK_ESCAPE, "esc": win32con.VK_ESCAPE,
    "tab": win32con.VK_TAB, "backspace": win32con.VK_BACK,
    "delete": win32con.VK_DELETE, "space": win32con.VK_SPACE,
    "home": win32con.VK_HOME, "end": win32con.VK_END,
    "up": win32con.VK_UP, "down": win32con.VK_DOWN,
    "left": win32con.VK_LEFT, "right": win32con.VK_RIGHT,
    "pageup": win32con.VK_PRIOR, "pagedown": win32con.VK_NEXT,
    "ctrl": win32con.VK_CONTROL, "alt": win32con.VK_MENU, "shift": win32con.VK_SHIFT,
    "win": win32con.VK_LWIN,
    "a": 65, "b": 66, "c": 67, "d": 68, "e": 69, "f": 70, "g": 71, "h": 72,
    "i": 73, "j": 74, "k": 75, "l": 76, "m": 77, "n": 78, "o": 79, "p": 80,
    "q": 81, "r": 82, "s": 83, "t": 84, "u": 85, "v": 86, "w": 87, "x": 88,
    "y": 89, "z": 90,
}


def _click_screen(sx: int, sy: int) -> None:
    ctypes.windll.user32.SetCursorPos(sx, sy)
    time.sleep(0.08)
    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.02)
    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP


def _keybd_hotkey(*vk_codes: int) -> None:
    if not vk_codes:
        return
    mods, key = vk_codes[:-1], vk_codes[-1]
    for m in mods:
        ctypes.windll.user32.keybd_event(m, 0, 0, 0); time.sleep(0.02)
    ctypes.windll.user32.keybd_event(key, 0, 0, 0); time.sleep(0.05)
    ctypes.windll.user32.keybd_event(key, 0, 0x0002, 0)
    for m in reversed(mods):
        ctypes.windll.user32.keybd_event(m, 0, 0x0002, 0)


def _set_clipboard(text: str) -> None:
    import win32clipboard
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


def _paste_clipboard() -> None:
    _keybd_hotkey(win32con.VK_CONTROL, 65)  # Ctrl+A
    time.sleep(0.03)
    _keybd_hotkey(win32con.VK_CONTROL, 86)  # Ctrl+V
    time.sleep(0.3)


# ═══════════════════════════════════════════════════════════════════════════════
# Focus management (kept for individual tool methods, NOT used by run())
# ═══════════════════════════════════════════════════════════════════════════════

def _force_foreground(hwnd: int) -> bool:
    import win32process
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    time.sleep(0.1)
    try:
        fg = win32gui.GetForegroundWindow()
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        tgt_tid, _ = win32process.GetWindowThreadProcessId(hwnd)
        fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
            ctypes.windll.user32.AttachThreadInput(cur_tid, tgt_tid, True)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
            if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
                ctypes.windll.user32.AttachThreadInput(cur_tid, tgt_tid, False)
    except Exception:
        pass
    time.sleep(0.25)
    return win32gui.GetForegroundWindow() == hwnd


# ═══════════════════════════════════════════════════════════════════════════════
# VisionTool
# ═══════════════════════════════════════════════════════════════════════════════

class _LoopAbortError(Exception):
    """Raised when the agent is stuck in a click loop."""


class VisionTool:
    """Vision-driven desktop automation sub-agent (doubao-seed-2.1).

    Self-contained CUA agent loop. Does NOT use target_hwnd — operates on
    full screen screenshots and the model decides which windows to interact
    with.

    Individual tool methods (act, describe, type_text, press_key) accept an
    optional target_hwnd for re-focus, for use by the main Executor pipeline.
    """

    MAX_CONVERSATION_IMAGES = 5
    LOOP_TOLERANCE = 15
    LOOP_WARN_COUNT = 3
    LOOP_ABORT_COUNT = 6

    def __init__(self, target_hwnd: int | None = None):
        self.target_hwnd = target_hwnd

    # ── Individual tool methods (for executor pipeline) ─────────────────────

    def act(self, target: str) -> dict[str, Any]:
        """Ground a natural-language description to screen coords and click."""
        from PIL import ImageGrab
        from ui_tars.action_parser import parse_xml_action_65_with_validate_soft

        client = _get_ark_client()
        img = ImageGrab.grab(all_screens=True)
        sw, sh = img.size
        data_url, _, _ = _encode_image(img, resize=True)

        t0 = time.time()
        try:
            resp = client.chat.completions.create(
                model=ARK_MODEL,
                messages=[
                    {"role": "system", "content": CUA_TASK_SP},
                    {"role": "system", "content": CUA_FUNCTION_SP},
                    {"role": "user", "content": [
                        {"type": "text",
                         "text": f"Task: {target}\n\nLocate this element on the screen and output a click action."},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ]},
                ],
                max_tokens=500,
            )
        except Exception as exc:
            return {"ok": False, "error": f"Grounding failed: {exc}"}
        elapsed = time.time() - t0

        content = resp.choices[0].message.content or ""
        actions = parse_xml_action_65_with_validate_soft(content, PURE_GUI_SCHEMAS)
        if not actions:
            return {"ok": False, "error": f"act('{target[:60]}') — model returned no action"}

        params = actions[0].get("parameters", {})
        pt = _extract_point(params.get("point", ""))
        if pt is None:
            return {"ok": False, "error": f"act('{target[:60]}') — no valid point in output"}

        sx, sy = _rel_to_pixel(pt, (sw, sh))

        if self.target_hwnd:
            _force_foreground(self.target_hwnd)
            time.sleep(0.15)
        _click_screen(sx, sy)

        return {"ok": True, "screen_xy": (sx, sy), "screen_size": f"{sw}x{sh}",
                "elapsed_s": round(elapsed, 2), "backend": "doubao-seed-2.1"}

    def describe(self, question: str = "Describe what's on the screen.") -> dict[str, Any]:
        from PIL import ImageGrab
        client = _get_ark_client()

        if self.target_hwnd:
            _force_foreground(self.target_hwnd)
            time.sleep(0.2)

        img = ImageGrab.grab(all_screens=True)
        sw, sh = img.size
        data_url, _, _ = _encode_image(img, resize=True)

        t0 = time.time()
        resp = client.chat.completions.create(
            model=ARK_MODEL,
            messages=[
                {"role": "system", "content": CUA_TASK_SP},
                {"role": "system", "content": CUA_FUNCTION_SP},
                {"role": "user", "content": [
                    {"type": "text",
                     "text": f"Task: Observe the screen and answer: {question} Then output any click action (the click is a formality — we need your observation)."},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ]},
            ],
            max_tokens=500,
        )
        elapsed = time.time() - t0

        msg = resp.choices[0].message
        reasoning = getattr(msg, "reasoning_content", None) or ""
        content = msg.content or ""
        usage = {
            "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0),
            "completion_tokens": getattr(resp.usage, "completion_tokens", 0),
            "total_tokens": getattr(resp.usage, "total_tokens", 0),
        }

        return {"description": reasoning or content, "screen_size": f"{sw}x{sh}",
                "elapsed_s": round(elapsed, 2), "usage": usage}

    def type_text(self, text: str) -> dict[str, Any]:
        if self.target_hwnd:
            _force_foreground(self.target_hwnd)
            time.sleep(0.1)
        _set_clipboard(text)
        time.sleep(0.05)
        _paste_clipboard()
        return {"ok": True, "text": text, "chars": len(text)}

    def press_key(self, keys: str) -> dict[str, Any]:
        if self.target_hwnd:
            _force_foreground(self.target_hwnd)
            time.sleep(0.1)
        parts = keys.lower().replace(" ", "").split("+")
        vk_codes = []
        for p in parts:
            code = _KEY_MAP.get(p)
            if code is None and len(p) == 1:
                code = ord(p.upper())
            if code is None:
                return {"ok": False, "error": f"Unknown key: '{p}' in '{keys}'"}
            vk_codes.append(code)
        if vk_codes:
            _keybd_hotkey(*vk_codes)
        return {"ok": True, "keys": keys}

    def wait(self, seconds: float = 1.0) -> dict[str, Any]:
        s = max(0.1, float(seconds))
        time.sleep(s)
        return {"ok": True, "seconds": s}

    # ═══════════════════════════════════════════════════════════════════════════
    # Conversation history management (image pruning)
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _count_images(messages: list[dict]) -> int:
        n = 0
        for m in messages:
            c = m.get("content")
            if isinstance(c, list):
                n += sum(1 for p in c if isinstance(p, dict) and p.get("type") == "image_url")
        return n

    @staticmethod
    def _prune_conversation_images(messages: list[dict]) -> None:
        kept = 0
        for m in reversed(messages):
            c = m.get("content")
            if not isinstance(c, list):
                continue
            for part in c:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    if kept >= VisionTool.MAX_CONVERSATION_IMAGES:
                        part.clear()
                        part["type"] = "text"
                        part["text"] = "[Image omitted to conserve context]"
                    else:
                        kept += 1

    # ═══════════════════════════════════════════════════════════════════════════
    # Loop detection
    # ═══════════════════════════════════════════════════════════════════════════

    def _check_loop(self, steps: list[dict]) -> str | None:
        clicks = [
            s for s in steps[-self.LOOP_ABORT_COUNT:]
            if s.get("action") in ("click", "left_double")
            and s.get("screen_xy") is not None
        ]
        if len(clicks) < self.LOOP_WARN_COUNT:
            return None
        recent = clicks[-self.LOOP_WARN_COUNT:]
        positions = [c["screen_xy"] for c in recent]
        cx, cy = positions[0]
        same_spot = all(
            abs(p[0] - cx) <= self.LOOP_TOLERANCE
            and abs(p[1] - cy) <= self.LOOP_TOLERANCE
            for p in positions
        )
        if not same_spot:
            return None
        if len(clicks) >= self.LOOP_ABORT_COUNT:
            raise _LoopAbortError(
                f"Agent clicked ({cx},{cy}) {len(clicks)} times. Task stuck."
            )
        return (
            f"You have clicked near ({cx},{cy}) {len(clicks)} times "
            f"without visible progress. Try a COMPLETELY DIFFERENT approach."
        )

    # ═══════════════════════════════════════════════════════════════════════════
    # run — full CUA agent loop (self-contained sub-agent)
    # ═══════════════════════════════════════════════════════════════════════════

    def run(self, task: str, max_steps: int = 15) -> dict[str, Any]:
        """Run the full CUA agent loop.

        Matches seed_cua_best_practice's xml65 format + multi-turn pattern:
        - No target_hwnd — full-screen screenshots, model decides what to click.
        - Messages accumulate: system + [user(screenshot), assistant(raw_xml), ...]
        - Completion detected when model returns no <seed:tool_call> (pure text).
        - Official ui-tars action parser (parse_xml_action_65_with_validate_soft).
        """
        from PIL import ImageGrab

        client = _get_ark_client()
        steps: list[dict] = []
        token_usage: dict[str, int] = {"prompt": 0, "completion": 0, "total": 0}

        messages: list[dict] = [
            {"role": "system", "content": CUA_TASK_SP},
            {"role": "system", "content": CUA_FUNCTION_SP},
        ]

        for i in range(max_steps):

            # ── Screenshot ──
            img = ImageGrab.grab(all_screens=True)
            sw, sh = img.size
            data_url, _, _ = _encode_image(img, resize=True)

            # ── Build user message for this turn ──
            if i == 0:
                user_text = task
            else:
                loop_hint = self._check_loop(steps)
                last = steps[-1]
                status = "OK" if last.get("ok") else f"FAILED: {last.get('error', '')}"
                user_text = (
                    f"## Task\n{task}\n\n"
                    f"## Last Action: {last.get('action', '?')} → {status}\n\n"
                )
                if loop_hint:
                    user_text += f"## ⚠️\n{loop_hint}\n\n"
                user_text += (
                    f"## Current Screenshot\n"
                    f"Continue the task. What is the NEXT step?\n"
                    f"If the task is complete, just describe what was done "
                    f"(do NOT output any <seed:tool_call>)."
                )

            # ── Prune old images ──
            self._prune_conversation_images(messages)

            # ── Append user message with screenshot ──
            messages.append({"role": "user", "content": [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]})

            # ── Call model ──
            t0 = time.time()
            try:
                resp = client.chat.completions.create(
                    model=ARK_MODEL, messages=messages, max_tokens=2048)
            except Exception as exc:
                return {"ok": False, "error": f"Step {i}: {exc}", "steps": steps,
                        "token_usage": token_usage}
            elapsed = time.time() - t0

            # Track token usage per call
            try:
                usage = getattr(resp, "usage", None)
                if usage:
                    p = getattr(usage, "prompt_tokens", 0) or 0
                    c = getattr(usage, "completion_tokens", 0) or 0
                    token_usage["prompt"] += p
                    token_usage["completion"] += c
                    token_usage["total"] += p + c
            except Exception:
                pass

            msg = resp.choices[0].message
            reasoning = getattr(msg, "reasoning_content", None) or ""
            content = msg.content or ""

            # ── Preserve raw model output as assistant message in history ──
            messages.append({"role": "assistant", "content": content})

            print(f"\n─── Step {i} (msgs={len(messages)}, imgs={self._count_images(messages)}) ───")
            print(f"reasoning: {reasoning[:300]}")
            print(f"content:   {content[:500]}")

            # ── Parse with official ui-tars parser ──
            actions = _parse_actions(content)

            if not actions:
                # No <seed:tool_call> = model considers task done (pure text response)
                steps.append({"step": i, "action": "done", "ok": True,
                              "reasoning": reasoning[:300],
                              "final_text": content[:500],
                              "elapsed_s": round(elapsed, 2)})
                return {"ok": True, "steps": steps,
                        "done_reason": "Task complete (no tool call)",
                        "final_message": content[:500],
                        "token_usage": token_usage}

            # ── Execute actions ──
            try:
                for act in actions:
                    si = self._execute_action(act, sw, sh, reasoning, elapsed)
                    si["step"] = i
                    steps.append(si)
            except _LoopAbortError as le:
                return {"ok": False, "error": str(le), "steps": steps,
                        "done_reason": "Dead loop detected",
                        "token_usage": token_usage}

            time.sleep(0.5)  # 500ms post-action delay (matches UI-TARS-desktop)

        return {"ok": False, "error": f"Max steps ({max_steps})", "steps": steps,
                "token_usage": token_usage}

    # ── Action execution ────────────────────────────────────────────────────

    def _execute_action(self, act: dict, sw: int, sh: int,
                        reasoning: str = "", elapsed: float = 0) -> dict:
        """Execute a single parsed action dict from the official parser.

        Official parser returns: {"function": name, "parameters": {key: value}}
        """
        name = act.get("function", act.get("name", ""))
        params = act.get("parameters", act.get("params", {}))
        step = {
            "action": name, "params": params,
            "reasoning": reasoning[:300],
            "elapsed_s": round(elapsed, 2),
        }

        try:
            if name == "click":
                pt = _extract_point(params.get("point", ""))
                if pt:
                    sx, sy = _rel_to_pixel(pt, (sw, sh))
                    _click_screen(sx, sy)
                    step["ok"] = True
                    step["screen_xy"] = (sx, sy)
                else:
                    step["ok"] = False
                    step["error"] = f"Could not parse point from: {params.get('point')}"

            elif name == "left_double":
                pt = _extract_point(params.get("point", ""))
                if pt:
                    sx, sy = _rel_to_pixel(pt, (sw, sh))
                    _click_screen(sx, sy)
                    time.sleep(0.05)
                    _click_screen(sx, sy)
                    step["ok"] = True
                    step["screen_xy"] = (sx, sy)
                else:
                    step["ok"] = False

            elif name == "right_single":
                pt = _extract_point(params.get("point", ""))
                if pt:
                    sx, sy = _rel_to_pixel(pt, (sw, sh))
                    ctypes.windll.user32.SetCursorPos(sx, sy)
                    time.sleep(0.08)
                    ctypes.windll.user32.mouse_event(0x0008, 0, 0, 0, 0)
                    ctypes.windll.user32.mouse_event(0x0010, 0, 0, 0, 0)
                    step["ok"] = True
                    step["screen_xy"] = (sx, sy)
                else:
                    step["ok"] = False

            elif name == "type":
                text = params.get("content", "")
                if text:
                    _set_clipboard(text)
                    time.sleep(0.05)
                    _paste_clipboard()
                    step["ok"] = True
                    step["text"] = text
                else:
                    step["ok"] = False

            elif name == "hotkey":
                key_str = params.get("key", "")
                if key_str:
                    parts = key_str.lower().strip().replace("+", " ").split()
                    vk_codes = []
                    for p in parts:
                        p = p.strip()
                        if not p:
                            continue
                        code = _KEY_MAP.get(p)
                        if code is None and len(p) == 1:
                            code = ord(p.upper())
                        if code is not None:
                            vk_codes.append(code)
                        else:
                            step["ok"] = False
                            step["error"] = f"Unknown key: '{p}' in '{key_str}'"
                            break
                    else:
                        if vk_codes:
                            _keybd_hotkey(*vk_codes)
                            step["ok"] = True
                            step["key"] = key_str
                        else:
                            step["ok"] = False
                else:
                    step["ok"] = False

            elif name == "scroll":
                direction = params.get("direction", "down")
                amount = 3
                delta = 120 if direction in ("up", "left") else -120
                for _ in range(amount):
                    ctypes.windll.user32.mouse_event(0x0800, 0, 0, delta, 0)
                    time.sleep(0.03)
                step["ok"] = True

            elif name == "wait":
                wait_time = min(5, max(1, int(params.get("time", 1) or 1)))
                time.sleep(wait_time)
                step["ok"] = True

            elif name == "drag":
                start_pt = _extract_point(params.get("start_point", ""))
                end_pt = _extract_point(params.get("end_point", ""))
                if start_pt and end_pt:
                    sx0, sy0 = _rel_to_pixel(start_pt, (sw, sh))
                    sx1, sy1 = _rel_to_pixel(end_pt, (sw, sh))
                    ctypes.windll.user32.SetCursorPos(sx0, sy0)
                    time.sleep(0.05)
                    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)
                    time.sleep(0.05)
                    ctypes.windll.user32.SetCursorPos(sx1, sy1)
                    time.sleep(0.05)
                    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)
                    step["ok"] = True
                else:
                    step["ok"] = False

            else:
                step["ok"] = False
                step["error"] = f"Unknown action: {name}"

        except Exception as exc:
            step["ok"] = False
            step["error"] = str(exc)

        return step


# Backward-compatible alias
VisionAgent = VisionTool
