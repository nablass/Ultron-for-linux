"""Voice ID: only obey the enrolled speaker.

Uses a small speaker-embedding model through sherpa-onnx (runs locally, CPU). Your voiceprint
is a list of numbers saved in ~/.local/share/ultron/voiceprint.json and never leaves the machine.
"""
from __future__ import annotations

import json
import math
import os
import urllib.request
from typing import List, Optional, Sequence, Tuple

import numpy as np

from .config import Config, data_dir

RATE = 16000
MODEL_FILE = "wespeaker_en_voxceleb_resnet34.onnx"
MODEL_URLS = [
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL_FILE,
    "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/" + MODEL_FILE,
]
ENROLL_SENTENCES = [
    "The quick brown fox jumps over the lazy dog.",
    "Ultron, what time is it today?",
    "Open the file manager and turn the volume down.",
    "I am the only voice this assistant should obey.",
    "Tell me something interesting about the planet Mars.",
]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    a = np.asarray(a, dtype="float64")
    b = np.asarray(b, dtype="float64")
    d = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / d) if d > 0 else 0.0


def leave_one_out_scores(embs: Sequence[np.ndarray]) -> List[float]:
    """How similar each enrollment clip is to the average of the others."""
    scores = []
    for i, e in enumerate(embs):
        others = [x for j, x in enumerate(embs) if j != i]
        scores.append(cosine(e, np.mean(others, axis=0)))
    return scores


def auto_threshold(loo: Sequence[float]) -> float:
    """Pick an acceptance threshold from how consistent the owner's own clips are."""
    m = float(np.mean(loo))
    s = float(np.std(loo))
    return float(min(0.6, max(0.35, m - 2.5 * s)))


class VoiceID:
    def __init__(self, cfg: Optional[Config] = None):
        self.cfg = cfg or Config()
        self.model_path = self.cfg.models_dir / MODEL_FILE
        self.print_path = data_dir() / "voiceprint.json"
        self._extractor = None

    # -- state

    def enrolled(self) -> bool:
        return self.print_path.exists()

    def unavailable(self) -> Optional[str]:
        """None if voice ID can run, else the reason why not."""
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            return "sherpa-onnx is not installed (pip install sherpa-onnx)"
        if not self.model_path.exists():
            return f"model file missing: {self.model_path} (run ultron --enroll-voice to download it)"
        return None

    def ensure_model(self) -> bool:
        if self.model_path.exists():
            return True
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.model_path.with_suffix(".part")
        for url in MODEL_URLS:
            try:
                print(f"Downloading speaker model from {url} ...")
                urllib.request.urlretrieve(url, tmp)
                os.replace(tmp, self.model_path)
                return True
            except Exception as e:  # noqa: BLE001
                print(f"  failed: {e}")
        return False

    # -- embeddings

    def _get_extractor(self):
        if self._extractor is None:
            import sherpa_onnx
            conf = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(self.model_path), num_threads=2, debug=False, provider="cpu")
            if hasattr(conf, "validate") and not conf.validate():
                raise RuntimeError(f"invalid speaker model: {self.model_path}")
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(conf)
        return self._extractor

    def embed(self, audio: np.ndarray) -> np.ndarray:
        ex = self._get_extractor()
        stream = ex.create_stream()
        stream.accept_waveform(sample_rate=RATE, waveform=audio.astype("float32"))
        stream.input_finished()
        return np.asarray(ex.compute(stream), dtype="float32")

    # -- enrol / verify

    def enroll(self, clips: Sequence[np.ndarray]) -> dict:
        embs = [self.embed(c) for c in clips]
        loo = leave_one_out_scores(embs)
        info = {
            "embedding": np.mean(embs, axis=0).tolist(),
            "threshold": auto_threshold(loo),
            "samples": len(embs),
            "self_scores": [round(x, 3) for x in loo],
            "model": MODEL_FILE,
        }
        self.print_path.parent.mkdir(parents=True, exist_ok=True)
        self.print_path.write_text(json.dumps(info), encoding="utf-8")
        try:
            os.chmod(self.print_path, 0o600)
        except OSError:
            pass
        return info

    def _load(self) -> Optional[dict]:
        try:
            return json.loads(self.print_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def threshold(self) -> float:
        if self.cfg.voiceid_threshold:
            return self.cfg.voiceid_threshold
        vp = self._load() or {}
        return float(vp.get("threshold", 0.45))

    def score(self, audio: np.ndarray) -> float:
        vp = self._load()
        if not vp:
            return 0.0
        return cosine(self.embed(audio), vp["embedding"])

    def verify(self, audio: np.ndarray, relaxed: bool = False) -> Tuple[bool, float]:
        """(is_owner, score). Not enrolled means everyone passes. Very short clips cannot be judged."""
        if not self.enrolled():
            return True, 1.0
        if len(audio) < 0.5 * RATE:
            return False, 0.0
        sc = self.score(audio)
        thr = self.threshold() * (0.85 if relaxed else 1.0)
        return sc >= thr, sc

    def forget(self) -> bool:
        try:
            self.print_path.unlink()
            return True
        except OSError:
            return False
