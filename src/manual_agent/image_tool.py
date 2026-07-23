"""ImageTool — 通过 OpenAI 兼容 Images API 生成配图。

用于知乎发文等需要配图的场景。使用 .env 中已有的 OPENAI_API_KEY
和 MANUAL_AGENT_BASE_URL（一级路径：https://aiping.cn/api/）。

API: POST {base_url}/v1/images/generations  （OpenAI Images API 兼容）

Usage:
    tool = ImageTool()
    result = tool.generate_image("一幅描绘AI自动化桌面的插画")
    # → {"ok": True, "path": "logs/artifacts/ai_generated_xxx.png", ...}
"""

from __future__ import annotations

import base64
import hashlib
import os
import time
from pathlib import Path
from typing import Any

# Auto-load .env from project root (if python-dotenv is installed)
try:
    from dotenv import load_dotenv

    _env_path = Path(__file__).resolve().parents[2] / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass

from manual_agent.logger import setup_logger

# ── Config from env ───────────────────────────────────────────────────────────

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
MANUAL_AGENT_BASE_URL = os.environ.get("MANUAL_AGENT_BASE_URL", "https://aiping.cn/api/")
# 图像生成模型名（可通过 IMAGE_GEN_MODEL 覆盖）
IMAGE_GEN_MODEL = os.environ.get("IMAGE_GEN_MODEL", "Qwen-Image")

DEFAULT_SIZE = "1024x1024"
DEFAULT_QUALITY = "standard"
DEFAULT_N = 1

ARTIFACTS_DIR = Path("logs/artifacts")


# ── ImageTool ─────────────────────────────────────────────────────────────────


class ImageTool:
    """通过 OpenAI 兼容 Images API 生成图像。"""

    def __init__(self) -> None:
        self.logger = setup_logger(__name__)
        self._api_key = OPENAI_API_KEY
        base = MANUAL_AGENT_BASE_URL.rstrip("/")
        self._images_url = f"{base}/v1/images/generations"
        self._model = IMAGE_GEN_MODEL

    # ── public API ─────────────────────────────────────────────────────────

    def generate_image(
        self,
        prompt: str,
        *,
        size: str = DEFAULT_SIZE,
        quality: str = DEFAULT_QUALITY,
        n: int = DEFAULT_N,
        output_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """生成图像并保存到本地（同步，可在 asyncio.to_thread 中安全调用）。

        Args:
            prompt: 图像描述（中文/英文均可）
            size: 图像尺寸，如 "1024x1024", "1792x1024"
            quality: "standard" 或 "hd"
            n: 生成数量（通常 1）
            output_path: 指定输出路径；不指定则自动生成到 logs/artifacts/

        Returns:
            {"ok": True, "path": "logs/artifacts/xxx.png", "prompt": ...}
            或 {"ok": False, "error": "..."}
        """
        import json as _json
        import urllib.request as _urllib

        if not self._api_key:
            return {"ok": False, "error": "OPENAI_API_KEY not configured in .env"}

        t0 = time.time()
        payload: dict[str, Any] = {
            "model": self._model,
            "prompt": prompt,
            "n": n,
            "size": size,
            "quality": quality,
        }

        self.logger.info(
            "Generating image: model=%s size=%s prompt=%s...",
            self._model,
            size,
            prompt[:60],
        )

        # ── API call ────────────────────────────────────────────────────────
        try:
            req = _urllib.Request(
                self._images_url,
                data=_json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._api_key}",
                },
            )
            with _urllib.urlopen(req, timeout=120) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            self.logger.error("Image generation request failed: %s", exc)
            return {"ok": False, "error": str(exc)}

        # ── Save image ──────────────────────────────────────────────────────
        saved_paths: list[str] = []
        try:
            image_data_list = data.get("data", [])
            for i, img_obj in enumerate(image_data_list):
                b64 = img_obj.get("b64_json", "")
                if not b64:
                    url = img_obj.get("url", "")
                    if url:
                        req2 = _urllib.Request(url)
                        with _urllib.urlopen(req2, timeout=30) as img_resp:
                            img_bytes = img_resp.read()
                    else:
                        continue
                else:
                    img_bytes = base64.b64decode(b64)

                # Determine output path
                if output_path:
                    path = Path(output_path)
                    if n > 1:
                        path = path.parent / f"{path.stem}_{i}{path.suffix}"
                else:
                    path = _auto_path(prompt, i, n)

                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(img_bytes)
                saved_paths.append(str(path))
                self.logger.info("Image saved: %s (%d bytes)", path, len(img_bytes))
        except Exception as exc:
            self.logger.error("Failed to save image: %s", exc)
            return {"ok": False, "error": f"Save failed: {exc}"}

        elapsed = time.time() - t0

        return {
            "ok": True,
            "path": saved_paths[0] if len(saved_paths) == 1 else saved_paths,
            "paths": saved_paths,
            "prompt": prompt,
            "size": size,
            "model": self._model,
            "elapsed_s": round(elapsed, 2),
        }


# ── helpers ───────────────────────────────────────────────────────────────────


def _auto_path(prompt: str, index: int = 0, n: int = 1) -> Path:
    """Derive a stable filename based on prompt hash and timestamp."""
    ts = int(time.time())
    slug = hashlib.sha256(prompt.encode()).hexdigest()[:12]
    suffix = f"_{index}" if n > 1 else ""
    return ARTIFACTS_DIR / f"ai_generated_{slug}{suffix}_{ts}.png"


# ── singleton ─────────────────────────────────────────────────────────────────

_image_tool: ImageTool | None = None


def get_image_tool() -> ImageTool:
    global _image_tool
    if _image_tool is None:
        _image_tool = ImageTool()
    return _image_tool
