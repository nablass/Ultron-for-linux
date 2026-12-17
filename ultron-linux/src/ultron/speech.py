"""Text-to-speech: Piper neural voice with an 'Ultron' effect, espeak-ng as fallback."""
from __future__ import annotations

import collections
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

import numpy as np

from .config import Config
from .events import Events
from .textfilter import is_echo

OUT_RATE = 48000


def clean_for_speech(text: str, limit: int = 500) -> str:
    t = re.sub(r"<\|[^|>]*\|>", " ", text)
    t = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", t)
    t = re.sub(r"```.*?```", " code omitted ", t, flags=re.S)
    t = re.sub(r"https?://\S+", " link ", t)
    t = re.sub(r"^\s*[-•*]\s+", "", t, flags=re.M)
    t = re.sub(r"[*`#>~|]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        idx = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = cut[: idx + 1] if idx > 100 else cut
    return t


# ---------------------------------------------------------------- audio effects (numpy only)

def resample(x: np.ndarray, src_rate: float, dst_rate: float) -> np.ndarray:
    """Linear-interpolation resampler. Treating audio recorded at `src_rate` as if it were
    recorded at a lower rate and playing it at `dst_rate` lowers the pitch."""
    if x.size == 0:
        return x.astype("float32")
    n_out = max(1, int(round(len(x) * dst_rate / src_rate)))
    pos = np.linspace(0, len(x) - 1, n_out)
    return np.interp(pos, np.arange(len(x)), x).astype("float32")


def metallic(y: np.ndarray, rate: int) -> np.ndarray:
    """Short comb echoes give a metallic ring; an FFT shelf adds low-end weight."""
    out = y.astype("float64").copy()
    for delay_s, gain in ((0.0045, 0.30), (0.0091, 0.18)):
        d = int(delay_s * rate)
        if 0 < d < len(y):
            out[d:] += gain * y[:-d]
    if len(out) > 8:
        spec = np.fft.rfft(out)
        freqs = np.fft.rfftfreq(len(out), 1.0 / rate)
        spec *= 1.0 + 0.6 * np.exp(-((freqs / 220.0) ** 2))
        out = np.fft.irfft(spec, n=len(out))
    return out.astype("float32")


def process_voice(x: np.ndarray, sr: int, pitch: float = 0.92, out_rate: int = OUT_RATE,
                  fx: bool = True) -> np.ndarray:
    """Pitch down, add the metallic colour, normalise and softly saturate."""
    pitch = min(max(pitch, 0.6), 1.4)
    y = resample(x, sr * pitch, out_rate)
    if fx:
        y = metallic(y, out_rate)
    peak = float(np.max(np.abs(y))) if y.size else 0.0
    if peak > 0:
        y = y / peak * 0.85
    y = np.tanh(1.25 * y) / np.tanh(1.25)
    return y.astype("float32")


# ---------------------------------------------------------------- speaker

class Speaker:
    def __init__(self, cfg: Config | None = None, enabled: bool = True, events: Events | None = None):
        self.cfg = cfg or Config()
        self.events = events or Events()
        self.busy = threading.Event()  # set while speaking so the microphone ignores us
        self._lock = threading.Lock()
        self._recent = collections.deque(maxlen=8)  # (time, text) of what we said
        self.enabled = enabled
        self.voice = None
        self.syn_cfg = None
        self.has_espeak = shutil.which("espeak-ng") is not None
        if enabled:
            self._load_piper()
            if self.voice is None and not self.has_espeak:
                print("(no voice engine found: replies will be text only)")
                self.enabled = False

    @property
    def engine(self) -> str:
        if not self.enabled:
            return "text only"
        if self.voice is not None:
            return f"piper:{self.cfg.voice}"
        return "espeak-ng"

    def _load_piper(self) -> None:
        path = self.cfg.voice_dir / f"{self.cfg.voice}.onnx"
        if not path.exists():
            print(f"(Piper voice '{self.cfg.voice}' not installed, using espeak-ng. "
                  f"Install: python -m piper.download_voices --data-dir {self.cfg.voice_dir} {self.cfg.voice})")
            return
        try:
            from piper import PiperVoice
            self.voice = PiperVoice.load(str(path))
        except Exception as e:  # noqa: BLE001
            print(f"(could not load Piper voice: {e}; using espeak-ng)")
            self.voice = None
            return
        try:
            from piper import SynthesisConfig
            # Speak slightly faster/slower to cancel the speed change caused by the pitch shift.
            self.syn_cfg = SynthesisConfig(length_scale=min(max(self.cfg.voice_pitch, 0.6), 1.4))
        except Exception:  # noqa: BLE001
            self.syn_cfg = None

    def recent_text(self, window: float = 20.0) -> str:
        now = time.monotonic()
        return " ".join(t for ts, t in self._recent if now - ts <= window)

    def is_echo(self, heard: str) -> bool:
        """True if the microphone just picked up our own voice."""
        return is_echo(heard, self.recent_text())

    def say(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        print(f"Ultron: {text}", flush=True)
        self._recent.append((time.monotonic(), text))
        self.events.transcript("ultron", text)
        if not self.enabled:
            return
        spoken = clean_for_speech(text)
        if not spoken:
            return
        with self._lock:
            self.busy.set()
            self.events.state("speaking")
            try:
                if self.voice is not None and self._say_piper(spoken):
                    return
                self._say_espeak(spoken)
            finally:
                self._recent.append((time.monotonic(), text))
                time.sleep(0.6)  # let the room echo die before the mic reopens
                self.busy.clear()
                self.events.level(0.0)
                self.events.state("idle")

    # -- Piper

    def _synth(self, text: str):
        try:
            it = (self.voice.synthesize(text, syn_config=self.syn_cfg)
                  if self.syn_cfg is not None else self.voice.synthesize(text))
        except TypeError:
            it = self.voice.synthesize(text)
        for chunk in it:
            a = np.frombuffer(chunk.audio_int16_bytes, dtype=np.int16).astype("float32") / 32768.0
            yield a, int(chunk.sample_rate)

    def _say_piper(self, text: str) -> bool:
        """Synthesise sentence by sentence in a thread while playing the previous one."""
        import sounddevice as sd

        q: "queue.Queue" = queue.Queue()

        def producer():
            try:
                for item in self._synth(text):
                    q.put(item)
            except Exception as e:  # noqa: BLE001
                q.put(e)
            finally:
                q.put(None)

        threading.Thread(target=producer, daemon=True).start()
        played = False
        try:
            with sd.OutputStream(samplerate=OUT_RATE, channels=1, dtype="float32") as out:
                while True:
                    item = q.get()
                    if item is None:
                        break
                    if isinstance(item, Exception):
                        raise item
                    audio, sr = item
                    y = process_voice(audio, sr, self.cfg.voice_pitch, OUT_RATE, self.cfg.voice_fx)
                    for i in range(0, len(y), 2048):
                        blk = y[i:i + 2048]
                        out.write(blk.reshape(-1, 1))
                        self.events.level(float(np.sqrt(np.mean(blk ** 2))) * 3.0)
                    played = True
        except Exception as e:  # noqa: BLE001
            print(f"[speech error] {e}", file=sys.stderr)
            return played
        return True

    # -- espeak-ng fallback

    def _say_espeak(self, text: str) -> None:
        if not self.has_espeak:
            return
        for voice in ("en-gb+m3", "en"):
            try:
                p = subprocess.run(
                    ["espeak-ng", "-v", voice, "-p", "30", "-s", "150", "--stdin"],
                    input=text.encode("utf-8"), capture_output=True, timeout=120,
                )
            except (subprocess.TimeoutExpired, OSError):
                return
            if p.returncode == 0:
                return
