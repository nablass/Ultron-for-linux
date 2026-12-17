"""Screen reading: screenshot with Spectacle (works on Wayland), then a local vision model or OCR."""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional, Sequence

from .config import Config

SCREEN_RE = re.compile(
    r"^(?:what(?:'s| is) on (?:my |the )?screen|what(?:'s| is) on my display|read (?:my |the )?screen|"
    r"look at (?:my |the )?screen|describe (?:my |the )?screen|summari[sz]e (?:my |the )?screen|"
    r"what am i looking at|what does (?:my |the )?screen say|what(?:'s| is) on my monitor)$"
)

_VISION_PATTERNS = [
    r"qwen3-vl", r"qwen2\.5vl", r"llama3\.2-vision", r"minicpm-v", r"llava", r"granite3\.2-vision",
    r"ministral-3", r"gemma3:(?:4b|12b|27b)", r"moondream",
]


def pick_vision_model(installed: Sequence[str], preferred: str = "") -> Optional[str]:
    names = list(installed)
    if preferred:
        for n in names:
            if n == preferred or n == f"{preferred}:latest":
                return n
        return None
    for pat in _VISION_PATTERNS:
        for n in names:
            if re.search(pat, n):
                return n
    return None


def installed_models(cfg: Config) -> list:
    import requests
    try:
        r = requests.get(f"{cfg.ollama_url}/api/tags", timeout=4)
        return [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:  # noqa: BLE001
        return []


def capture_screen() -> Path:
    if not shutil.which("spectacle"):
        raise RuntimeError("Spectacle is not installed, so I cannot take a screenshot.")
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    path = base / f"ultron-screen-{os.getpid()}-{int(time.time())}.png"
    try:
        subprocess.run(["spectacle", "-b", "-n", "-f", "-o", str(path)],
                       capture_output=True, text=True, timeout=25)
    except subprocess.TimeoutExpired:
        raise RuntimeError("The screenshot timed out.")
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError("The screenshot failed. On Wayland, Spectacle may need permission once.")
    return path


def prepare_image(path: Path, max_side: int = 1280) -> bytes:
    """Downscale and compress so the model works faster."""
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=80)
        return buf.getvalue()


def ocr(path: Path) -> str:
    if not shutil.which("tesseract"):
        return ""
    try:
        p = subprocess.run(["tesseract", str(path), "stdout", "-l", "eng"],
                           capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return ""
    return re.sub(r"\n{3,}", "\n\n", p.stdout).strip()


def ask_vision(cfg: Config, model: str, path: Path) -> str:
    import requests
    b64 = base64.b64encode(prepare_image(path)).decode("ascii")
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": ("Describe what is on this computer screen in two or three short sentences for "
                        "someone listening. Mention the main application and any important text."),
            "images": [b64],
        }],
        "stream": False,
        "think": False,
        "options": {"num_predict": 220, "temperature": 0.3},
    }
    r = requests.post(f"{cfg.ollama_url}/api/chat", json=payload, timeout=300)
    if r.status_code == 400 and "think" in r.text.lower():
        payload.pop("think")
        r = requests.post(f"{cfg.ollama_url}/api/chat", json=payload, timeout=300)
    r.raise_for_status()
    text = r.json().get("message", {}).get("content", "")
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def describe_screen(cfg: Config, brain) -> str:
    try:
        path = capture_screen()
    except RuntimeError as e:
        return str(e)
    try:
        model = pick_vision_model(installed_models(cfg), cfg.vision_model)
        if model:
            try:
                return ask_vision(cfg, model, path) or "The vision model returned nothing."
            except Exception as e:  # noqa: BLE001
                return f"The vision model failed: {e}"
        text = ocr(path)
        if text:
            return brain.ask("In two short sentences, say what is on my screen, based on this text "
                             "that was read from it.", context=text[:3000])
        return ("I need either a vision model in Ollama, or tesseract-ocr installed, "
                "to read the screen.")
    finally:
        try:
            path.unlink()
        except OSError:
            pass
