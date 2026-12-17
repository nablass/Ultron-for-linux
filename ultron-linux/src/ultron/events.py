"""Tiny pub/sub so the assistant core can drive a tray/orb UI without importing Qt."""
from __future__ import annotations


class Events:
    """States: loading, idle, listening, thinking, speaking, muted, error."""

    def __init__(self):
        self._state, self._text, self._level = [], [], []
        self.current_state = "idle"

    def on_state(self, fn):
        self._state.append(fn)

    def on_transcript(self, fn):
        self._text.append(fn)

    def on_level(self, fn):
        self._level.append(fn)

    @staticmethod
    def _call(fns, *args):
        for fn in list(fns):
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 - UI problems must never break the assistant
                pass

    def state(self, name: str) -> None:
        self.current_state = name
        self._call(self._state, name)

    def transcript(self, who: str, text: str) -> None:
        self._call(self._text, who, text)

    def level(self, value: float) -> None:
        self._call(self._level, float(value))
