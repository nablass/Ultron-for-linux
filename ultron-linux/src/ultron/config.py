"""Settings. Order of precedence: environment variable, then ~/.config/ultron/config.json, then default."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional


def _xdg(env: str, fallback: str) -> Path:
    v = os.environ.get(env)
    return Path(v) if v else Path.home() / fallback


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "ultron"


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "ultron"


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / "ultron"


USER_KEYS = ("home_city", "units", "voice", "voice_pitch", "voice_fx", "vision_model",
             "llm_model", "stt_model", "wake_model")


def load_user_config() -> dict:
    try:
        d = json.loads((config_dir() / "config.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_user_config(values: dict) -> Path:
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    cur = load_user_config()
    cur.update(values)
    p = d / "config.json"
    p.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    return p


def _float(v, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _flag(env: str, default: bool = True) -> bool:
    v = os.environ.get(env)
    if v is None:
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


class Config:
    def __init__(self) -> None:
        u = load_user_config()

        def pick(env: str, key: str, default: str = "") -> str:
            return os.environ.get(env) or str(u.get(key) or "") or default

        # speech recognition: a fast model hears the wake word, a better one hears the command
        self.wake_model = pick("ULTRON_WAKE_MODEL", "wake_model", "base.en")
        self.stt_model = pick("ULTRON_STT_MODEL", "stt_model", "small.en")
        # Whisper is told these words exist, which helps it spell "Ultron" correctly.
        # (Deliberately not a sentence, so a hallucinated echo can never trigger the wake word.)
        self.stt_prompt = os.environ.get("ULTRON_STT_PROMPT", "Names: Ultron, Firefox, Dolphin, Konsole, Plasma.")

        self.llm_model = pick("ULTRON_LLM_MODEL", "llm_model", "llama3.2:3b")
        self.vision_model = pick("ULTRON_VISION_MODEL", "vision_model", "")
        self.ollama_url = os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434"

        self.mic: Optional[str] = os.environ.get("ULTRON_MIC") or None
        self.vad_ratio = _float(os.environ.get("ULTRON_VAD_RATIO"), 3.0)
        self.min_threshold = _float(os.environ.get("ULTRON_MIN_THRESHOLD"), 0.008)

        self.voice = pick("ULTRON_VOICE", "voice", "en_US-ryan-high")
        self.voice_pitch = _float(pick("ULTRON_VOICE_PITCH", "voice_pitch", "0.92"), 0.92)
        self.voice_fx = pick("ULTRON_VOICE_FX", "voice_fx", "1").strip().lower() not in ("0", "false", "no", "off")
        self.voice_dir = Path(os.environ.get("ULTRON_VOICE_DIR") or data_dir() / "voices")
        self.models_dir = Path(os.environ.get("ULTRON_MODELS_DIR") or data_dir() / "models")

        self.home_city = pick("ULTRON_HOME_CITY", "home_city", "")
        self.units = pick("ULTRON_UNITS", "units", "metric")
        self.web = _flag("ULTRON_WEB", True)

        thr = os.environ.get("ULTRON_VOICE_THRESHOLD")
        self.voiceid_threshold: Optional[float] = _float(thr, 0.0) or None if thr else None
