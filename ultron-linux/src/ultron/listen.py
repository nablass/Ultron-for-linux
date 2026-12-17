"""Microphone capture, utterance segmentation and local speech-to-text (faster-whisper)."""
from __future__ import annotations

import collections
import threading
import time
from typing import Iterable, Optional

import numpy as np

from .config import Config
from .events import Events

RATE = 16000
BLOCK_SEC = 0.03
MIN_SEC = 0.4


class Segmenter:
    """Turns a stream of audio blocks into whole utterances (energy based). Pure and testable."""

    def __init__(self, block_sec: float = BLOCK_SEC, preroll_blocks: int = 10, start_blocks: int = 3,
                 end_silence: float = 0.8, max_seconds: float = 15.0):
        self.block_sec = block_sec
        self.preroll_blocks = preroll_blocks
        self.start_blocks = start_blocks
        self.end_blocks = max(1, int(end_silence / block_sec))
        self.max_seconds = max_seconds
        self.reset()

    def reset(self) -> None:
        self.pre = collections.deque(maxlen=self.preroll_blocks)
        self.frames: list = []
        self.active = False
        self.loud = 0
        self.quiet = 0

    def feed(self, block: np.ndarray, rms: float, thr: float) -> Optional[np.ndarray]:
        """Feed one block. Returns the finished utterance when speech ends, else None."""
        if not self.active:
            self.pre.append(block)
            self.loud = self.loud + 1 if rms > thr else 0
            if self.loud >= self.start_blocks:
                self.active = True
                self.frames = list(self.pre)
                self.quiet = 0
            return None
        self.frames.append(block)
        self.quiet = self.quiet + 1 if rms < thr else 0
        if self.quiet >= self.end_blocks or len(self.frames) * self.block_sec > self.max_seconds:
            audio = np.concatenate(self.frames)
            self.reset()
            return audio
        return None


class Listener:
    def __init__(self, cfg: Config, pause: Iterable[threading.Event] = (),
                 stop: Optional[threading.Event] = None, events: Optional[Events] = None):
        import sounddevice as sd
        from faster_whisper import WhisperModel

        self.sd, self.cfg = sd, cfg
        self.pause = list(pause)          # while any is set, audio is discarded (speaking / muted)
        self.stop = stop or threading.Event()
        self.events = events or Events()
        self.block = int(RATE * BLOCK_SEC)
        self.wake_model = WhisperModel(cfg.wake_model, device="cpu", compute_type="int8")
        self.cmd_model = (self.wake_model if cfg.stt_model == cfg.wake_model
                          else WhisperModel(cfg.stt_model, device="cpu", compute_type="int8"))
        self.has_accurate = self.cmd_model is not self.wake_model
        mic = cfg.mic
        self.device = int(mic) if mic is not None and mic.isdigit() else mic
        self.noise = 0.003
        self.calibrate()

    # -- audio helpers

    def _stream(self):
        return self.sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                                   blocksize=self.block, device=self.device)

    @staticmethod
    def _rms(block: np.ndarray) -> float:
        return float(np.sqrt(np.mean(block.astype("float64") ** 2)))

    def _paused(self) -> bool:
        return any(e.is_set() for e in self.pause)

    def calibrate(self, seconds: float = 1.0) -> None:
        levels = []
        with self._stream() as s:
            for _ in range(int(seconds / BLOCK_SEC)):
                data, _ = s.read(self.block)
                levels.append(self._rms(data))
        if levels:
            self.noise = max(sum(levels) / len(levels), 0.001)

    def threshold(self) -> float:
        return max(self.cfg.min_threshold, self.noise * self.cfg.vad_ratio)

    # -- capture

    def listen_audio(self, timeout: Optional[float] = None, max_seconds: float = 15.0) -> Optional[np.ndarray]:
        """Wait for one spoken phrase. Returns 16 kHz mono audio, or None on timeout/stop."""
        seg = Segmenter(max_seconds=max_seconds)
        t0 = time.monotonic()
        announced = False
        was_paused = False
        holdoff_until = 0.0
        with self._stream() as s:
            while not self.stop.is_set():
                if timeout and not seg.active and time.monotonic() - t0 > timeout:
                    return None
                data, _ = s.read(self.block)
                block = data[:, 0] if data.ndim > 1 else data
                rms = self._rms(block)
                if self._paused():
                    seg.reset()
                    announced = False
                    was_paused = True
                    continue
                if was_paused:  # just finished speaking: ignore the echo tail for a moment
                    was_paused = False
                    holdoff_until = time.monotonic() + 0.4
                if time.monotonic() < holdoff_until:
                    continue
                self.events.level(min(1.0, rms * 8))
                thr = self.threshold()
                if not seg.active and rms <= thr:
                    self.noise = 0.95 * self.noise + 0.05 * rms
                audio = seg.feed(block, rms, thr)
                if seg.active and not announced:
                    announced = True
                    self.events.state("listening")
                if audio is not None:
                    if len(audio) >= MIN_SEC * RATE:
                        return audio
                    announced = False
        return None

    def transcribe(self, audio: np.ndarray, accurate: bool = False) -> str:
        model = self.cmd_model if accurate else self.wake_model
        kwargs = dict(language="en", beam_size=3 if accurate else 1, vad_filter=True,
                      condition_on_previous_text=False, temperature=0.0)
        if self.cfg.stt_prompt:
            kwargs["initial_prompt"] = self.cfg.stt_prompt
        segments, _ = model.transcribe(audio.astype("float32"), **kwargs)
        kept = []
        for seg in segments:
            logprob = getattr(seg, "avg_logprob", 0.0)
            nospeech = getattr(seg, "no_speech_prob", 0.0)
            compression = getattr(seg, "compression_ratio", 1.0)
            # Standard Whisper heuristics for text it made up from noise.
            if (nospeech > 0.6 and logprob < -0.8) or logprob < -1.6 or compression > 2.4:
                continue
            kept.append(seg.text.strip())
        return " ".join(kept).strip()

    def listen(self, timeout: Optional[float] = None, accurate: bool = False) -> str:
        audio = self.listen_audio(timeout=timeout)
        return self.transcribe(audio, accurate) if audio is not None else ""
