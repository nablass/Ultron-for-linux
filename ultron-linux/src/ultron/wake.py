"""Forgiving wake-word matching on transcribed text (pure Python, no audio).

Speech recognition often mishears "Ultron". Three layers catch that:
  1. a list of known mishearings,
  2. a consonant-skeleton rule ("altron", "alter on", "all turn" and "ultran" all reduce to "ltrn"),
  3. fuzzy string similarity,
plus variants learned on THIS microphone by `ultron --train-wake`.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Iterable, List, Set, Tuple

from .config import config_dir

TARGET = "ultron"
_BUILTIN = {
    "ultron", "altron", "oltron", "ulltron", "ultrin", "ultran", "ultren", "ultrawn",
    "ulthron", "alltron", "oultron", "ultrone", "ultrun", "altran", "altren",
}
# Words allowed before the wake word ("hey ultron", "okay so ultron").
_FILLERS = {"hey", "hi", "hello", "okay", "ok", "yo", "so", "and", "um", "uh", "there", "well", "right", "now"}
# Never learn these as wake-word variants (common Whisper hallucinations and short words).
_STOP = {
    "the", "you", "thank", "thanks", "thankyou", "this", "that", "what", "yes", "yeah", "okay", "hello",
    "hey", "and", "for", "with", "have", "your", "bye", "music", "please", "subscribe",
}
_STRIP = " ,.!?;:-\t\n"


def skeleton(word: str) -> str:
    """Consonant skeleton: lowercase, vowels and repeats removed. 'ultron' -> 'ltrn'."""
    w = re.sub(r"[^a-z]", "", word.lower())
    w = re.sub(r"[aeiouy]", "", w)
    return re.sub(r"(.)\1+", r"\1", w)


def _norm_tok(tok: str) -> str:
    tok = re.sub(r"'s$", "", tok.lower())
    return re.sub(r"[^a-z]", "", tok)


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def is_wake_token(tok: str, learned: Iterable[str] = ()) -> bool:
    t = _norm_tok(tok)
    if len(t) < 4:
        return False
    learned = set(learned)
    if t in _BUILTIN or t in learned:
        return True
    if skeleton(t) == "ltrn":
        return True
    if _similar(t, TARGET) >= 0.8:
        return True
    return any(len(v) >= 4 and _similar(t, v) >= 0.88 for v in learned)


def split_wake(text: str, learned: Iterable[str] = ()) -> Tuple[bool, str]:
    """Return (heard_wake_word, rest_of_sentence).

    The wake word must open the sentence (after up to three filler words), so ordinary
    talk that merely mentions Ultron does not trigger it. Two-word mishearings such as
    "alter on" or "ultra on" are also accepted.
    """
    learned = set(learned)
    t = (text or "").strip()
    words = list(re.finditer(r"[A-Za-z']+", t))
    i = 0
    while i < len(words) and i < 3 and _norm_tok(words[i].group()) in _FILLERS:
        i += 1
    if i >= len(words):
        return False, ""
    if is_wake_token(words[i].group(), learned):
        end = words[i].end()
    elif i + 1 < len(words) and is_wake_token(words[i].group() + words[i + 1].group(), learned):
        end = words[i + 1].end()
    else:
        return False, ""
    return True, t[end:].strip(_STRIP)


# ------------------------------------------------------------ learning

def _learned_path():
    return config_dir() / "wake_variants.json"


def load_learned() -> Set[str]:
    try:
        data = json.loads(_learned_path().read_text(encoding="utf-8"))
        return {str(v) for v in data.get("variants", []) if isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return set()


def save_learned(variants: Iterable[str]) -> None:
    p = _learned_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"variants": sorted(set(variants))}, indent=2), encoding="utf-8")


def clear_learned() -> None:
    try:
        _learned_path().unlink()
    except OSError:
        pass


def candidates_from_heard(text: str) -> List[str]:
    """What the recogniser produced for the wake word: first word, and first two words joined."""
    words = [_norm_tok(w) for w in re.findall(r"[A-Za-z']+", text or "")]
    words = [w for w in words if w]
    while words and words[0] in _FILLERS:
        words.pop(0)
    words = words[:2]
    out: List[str] = []
    if words:
        out.append(words[0])
    if len(words) == 2:
        out.append(words[0] + words[1])
    return out


def acceptable_variant(v: str) -> bool:
    """Only learn things that plausibly sound like Ultron, never common words."""
    return len(v) >= 4 and v not in _STOP and _similar(v, TARGET) >= 0.45
