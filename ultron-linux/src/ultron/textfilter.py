"""Filters for speech-recognition junk, for Ultron hearing its own voice, and for model output."""
from __future__ import annotations

import re

# Phrases Whisper invents out of silence or noise. Deliberately excludes yes/no/okay,
# which are valid answers when Ultron asks for confirmation.
_HALLUCINATIONS = {
    "you", "thank you", "thanks", "thank you very much", "thanks for watching",
    "thank you for watching", "bye", "bye bye", "please subscribe", "subscribe",
    "like and subscribe", "so", "oh", "uh", "um", "hmm", "mm", "mhm", "the", "i", "a",
    "amara org", "subtitles by the amara org community", "music", "applause", "laughter",
    "silence", "blank audio", "you you", "see you next time",
}


def strip_annotations(text: str) -> str:
    """Remove [BLANK_AUDIO], (music), *laughs* and music notes."""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", text or "")
    t = re.sub(r"[♪♫♬]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def looks_like_junk(text: str) -> bool:
    t = strip_annotations(text)
    if not t:
        return True
    if sum(c.isalpha() for c in t) < 2:
        return True
    if sum(ord(c) > 127 for c in t) / len(t) > 0.2:
        return True
    words = re.findall(r"[a-z']+", t.lower())
    if not words:
        return True
    if " ".join(words) in _HALLUCINATIONS:
        return True
    if len(words) >= 4 and len(set(words)) == 1:
        return True
    if len(words) >= 6 and len(set(words)) <= max(1, len(words) // 4):
        return True
    return any(len(w) > 24 for w in words)


def _tokens(s: str) -> list:
    return re.findall(r"[a-z']+", (s or "").lower())


def is_echo(heard: str, spoken: str, min_tokens: int = 3, ratio: float = 0.7) -> bool:
    """True if `heard` is mostly made of words Ultron itself just said."""
    h = _tokens(heard)
    if len(h) < min_tokens or not spoken:
        return False
    s = set(_tokens(spoken))
    return sum(1 for w in h if w in s) / len(h) >= ratio


# ---------------------------------------------------------------- model output

_SPECIAL = re.compile(r"<\|[^|>]*\|>|<\/?s>|\[\/?INST\]|<<\/?SYS>>")


def sanitize_reply(text: str, max_chars: int = 600) -> str:
    """Make a model reply safe to speak: no special tokens, no runaway repeats,
    no half sentence left dangling after the token limit cut it off."""
    t = _SPECIAL.sub(" ", text or "")
    t = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    sentences = re.split(r"(?<=[.!?])\s+", t)
    kept, seen_run = [], 0
    for s in sentences:
        if kept and s.strip().lower() == kept[-1].strip().lower():
            seen_run += 1
            if seen_run >= 1:
                continue
        else:
            seen_run = 0
        kept.append(s)
    t = " ".join(kept)
    if len(t) > max_chars:
        t = t[:max_chars]
    if t and t[-1] not in ".!?\"')":
        cut = max(t.rfind(". "), t.rfind("! "), t.rfind("? "))
        if cut > 20:
            t = t[: cut + 1]
        elif len(t) > 20:
            t = t.rstrip(" ,;:-") + "."
    return t.strip()
