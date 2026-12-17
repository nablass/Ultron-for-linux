"""Instant local commands (no model call).

Only tools that work on Wayland are used: wpctl/pactl (PipeWire audio),
playerctl (media), brightnessctl, loginctl, systemctl. Applications are launched
only if they have a .desktop entry, so a stray voice cannot run arbitrary programs.
Power actions need a spoken "yes".
"""
from __future__ import annotations

import datetime
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

SINK = "@DEFAULT_AUDIO_SINK@"


@dataclass
class Action:
    kind: str                       # short label, used for logs and tests
    say: str                        # what to say (the confirm prompt if confirm=True)
    run: Callable[[], Optional[str]]  # does the work, returns what to say afterwards
    confirm: bool = False           # True = ask for a spoken "yes" before run()


# ---------------------------------------------------------------- helpers

def normalize(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"[?!.,;:]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:please|can you|could you|would you|will you)\s+", "", t)
    t = re.sub(r"\s+please$", "", t)
    return t


_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
         "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def parse_number(s: str) -> Optional[int]:
    s = s.strip().lower().replace("-", " ").replace("%", "").replace("percent", "").strip()
    if s.isdigit():
        return int(s)
    total, seen = 0, False
    for w in s.split():
        if w in _UNITS:
            total += _UNITS[w]; seen = True
        elif w in _TENS:
            total += _TENS[w]; seen = True
        elif w == "hundred":
            total = (total or 1) * 100; seen = True
        elif w == "and":
            continue
        else:
            return None
    return total if seen else None


def _sh(args: list[str], timeout: int = 8) -> tuple[bool, str]:
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return False, f"{args[0]} is not installed"
    except subprocess.TimeoutExpired:
        return False, f"{args[0]} timed out"
    return p.returncode == 0, (p.stdout or p.stderr).strip()


# ---------------------------------------------------------------- audio

def set_volume(pct: int) -> str:
    pct = max(0, min(100, pct))
    ok, _ = _sh(["wpctl", "set-volume", SINK, f"{pct}%"])
    if not ok:
        ok, _ = _sh(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"])
    return f"Volume {pct} percent." if ok else "I could not change the volume."


def change_volume(delta: int) -> str:
    sign = "+" if delta > 0 else "-"
    amt = abs(delta)
    ok, _ = _sh(["wpctl", "set-volume", "-l", "1.0", SINK, f"{amt}%{sign}"])
    if not ok:
        ok, _ = _sh(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{amt}%"])
    return "Done." if ok else "I could not change the volume."


def set_mute(mute: bool) -> str:
    v = "1" if mute else "0"
    ok, _ = _sh(["wpctl", "set-mute", SINK, v])
    if not ok:
        ok, _ = _sh(["pactl", "set-sink-mute", "@DEFAULT_SINK@", v])
    if not ok:
        return "I could not change the mute setting."
    return "Muted." if mute else "Unmuted."


def media(cmd: str) -> str:
    ok, out = _sh(["playerctl", cmd])
    if ok:
        return "Done."
    if "No players" in out:
        return "No media player is running."
    return "I could not control the media player."


# ---------------------------------------------------------------- screen / session

def set_brightness(arg: str) -> str:
    ok, _ = _sh(["brightnessctl", "set", arg])
    return "Done." if ok else ("I could not change the brightness. "
                               "You may need to be in the video group.")


def lock_screen() -> str:
    ok, _ = _sh(["loginctl", "lock-session"])
    return "Locking." if ok else "I could not lock the screen."


def power(cmd: str) -> str:
    ok, _ = _sh(["systemctl", cmd], timeout=15)
    return "Done." if ok else "That did not work."


# ---------------------------------------------------------------- apps

APP_DIRS = [
    Path("/usr/share/applications"),
    Path("/usr/local/share/applications"),
    Path("/var/lib/snapd/desktop/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
    Path.home() / ".local/share/applications",
    Path.home() / ".local/share/flatpak/exports/share/applications",
]

_ALIASES = {
    "browser": ["web browser", "firefox", "chromium", "google chrome"],
    "web browser": ["web browser", "firefox", "chromium", "google chrome"],
    "files": ["file manager", "dolphin"],
    "file manager": ["file manager", "dolphin"],
    "terminal": ["terminal", "konsole"],
    "console": ["terminal", "konsole"],
    "settings": ["system settings", "systemsettings"],
    "text editor": ["text editor", "kate"],
    "calculator": ["calculator", "kcalc"],
}


def _parse_desktop(text: str) -> dict:
    entry: dict = {}
    in_section = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            in_section = line == "[Desktop Entry]"
            continue
        if in_section and "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            entry.setdefault(k.strip(), v.strip())
    return entry


def find_desktop_exec(name: str) -> Optional[str]:
    want = name.lower()
    for d in APP_DIRS:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.desktop")):
            try:
                entry = _parse_desktop(f.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            if entry.get("Type") != "Application" or not entry.get("Exec"):
                continue
            if entry.get("NoDisplay", "").lower() == "true" or entry.get("Hidden", "").lower() == "true":
                continue
            names = {
                f.stem.lower(),
                f.stem.lower().split(".")[-1],
                entry.get("Name", "").lower(),
                entry.get("GenericName", "").lower(),
            }
            if want in names:
                return entry["Exec"]
    return None


def launch(name: str) -> str:
    for cand in _ALIASES.get(name, [name]):
        exec_line = find_desktop_exec(cand)
        if not exec_line:
            continue
        cleaned = re.sub(r"%[A-Za-z]", "", exec_line).strip()
        try:
            argv = shlex.split(cleaned)
            subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError):
            return f"I could not start {name}."
        return f"Opening {name}."
    return f"I could not find an application called {name}."


# ---------------------------------------------------------------- matching

_TIME = re.compile(r"^(?:what(?:'s| is) the time|what time is it|tell me the time|current time)(?: now| right now)?$")
_DATE = re.compile(r"^(?:what(?:'s| is) (?:the )?(?:date|day)(?: today)?|what day is it(?: today)?|today's date|what(?:'s| is) today's date)$")
_VOL_SET = re.compile(r"^(?:(?:turn|set|put) )?(?:the )?(?:volume|sound)(?: level)?(?: to| at)? (.+?)(?: percent|%)?$")
_VOL_UP = re.compile(r"^(?:volume up|turn (?:the )?volume up|turn it up|louder|make it louder|raise (?:the )?volume|increase (?:the )?volume)$")
_VOL_DOWN = re.compile(r"^(?:volume down|turn (?:the )?volume down|turn it down|quieter|make it quieter|lower (?:the )?volume|decrease (?:the )?volume)$")
_MUTE = re.compile(r"^mute(?: the)?(?: volume| sound| audio| speakers?)?$")
_UNMUTE = re.compile(r"^unmute(?: the)?(?: volume| sound| audio| speakers?)?$")
_PAUSE = re.compile(r"^pause(?: the)?(?: music| media| video| song| playback)?$")
_PLAY = re.compile(r"^(?:resume|continue|play)(?: the)?(?: music| media| video| song| playback)?$")
_NEXT = re.compile(r"^(?:next|skip|next (?:song|track)|skip (?:this |the )?(?:song|track)|play (?:the )?next (?:song|track))$")
_PREV = re.compile(r"^(?:previous|go back|previous (?:song|track)|last (?:song|track)|go back a (?:song|track)|play (?:the )?previous (?:song|track))$")
_BRIGHT_SET = re.compile(r"^(?:(?:set|turn|put) )?(?:the )?(?:screen )?brightness(?: level)?(?: to| at)? (.+?)(?: percent|%)?$")
_BRIGHT_UP = re.compile(r"^(?:brighter|increase (?:the )?brightness|brightness up|turn (?:the )?brightness up|raise (?:the )?brightness)$")
_BRIGHT_DOWN = re.compile(r"^(?:dimmer|darker|decrease (?:the )?brightness|brightness down|lower (?:the )?brightness|turn (?:the )?brightness down)$")
_LOCK = re.compile(r"^(?:lock(?: the| my)?(?: screen| computer| pc| session)?|lock it|lock up)$")
_SHUTDOWN = re.compile(r"^(?:shut ?down|power off|turn off)(?: the| my)?(?: computer| pc| machine| system)?$")
_RESTART = re.compile(r"^(?:restart|reboot)(?: the| my)?(?: computer| pc| machine| system)?$")
_SUSPEND = re.compile(r"^(?:suspend|go to sleep|sleep|put (?:the |my )?(?:computer|pc) to sleep)(?: the| my)?(?: computer| pc)?$")
_OPEN = re.compile(r"^(?:open|launch)(?: up)? (?:the )?(.+)$")
_YES = re.compile(r"^(?:yes|yeah|yep|yup|confirm|confirmed|do it|go ahead|affirmative|proceed)\b")


def is_yes(text: str) -> bool:
    return bool(_YES.match(normalize(text)))


def _A(kind: str, fn: Callable[[], Optional[str]], say: str = "", confirm: bool = False) -> Action:
    return Action(kind, say, fn, confirm)


def _time(t):
    if _TIME.match(t):
        return _A("time", lambda: datetime.datetime.now().strftime("It is %-I:%M %p."))


def _date(t):
    if _DATE.match(t):
        return _A("date", lambda: datetime.datetime.now().strftime("Today is %A, %-d %B %Y."))


def _volume(t):
    m = _VOL_SET.match(t)
    if m:
        n = parse_number(m.group(1))
        if n is not None:
            n = min(n, 100)
            return _A(f"volume_set:{n}", lambda: set_volume(n))
    if _UNMUTE.match(t):
        return _A("unmute", lambda: set_mute(False))
    if _MUTE.match(t):
        return _A("mute", lambda: set_mute(True))
    if _VOL_UP.match(t):
        return _A("volume_up", lambda: change_volume(10))
    if _VOL_DOWN.match(t):
        return _A("volume_down", lambda: change_volume(-10))


def _media(t):
    for rx, cmd in ((_PAUSE, "pause"), (_PLAY, "play"), (_NEXT, "next"), (_PREV, "previous")):
        if rx.match(t):
            return _A(f"media:{cmd}", lambda c=cmd: media(c))


def _brightness(t):
    m = _BRIGHT_SET.match(t)
    if m:
        n = parse_number(m.group(1))
        if n is not None:
            n = max(5, min(100, n))  # never go fully black
            return _A(f"brightness_set:{n}", lambda: set_brightness(f"{n}%"))
    if _BRIGHT_UP.match(t):
        return _A("brightness_up", lambda: set_brightness("+10%"))
    if _BRIGHT_DOWN.match(t):
        return _A("brightness_down", lambda: set_brightness("10%-"))


def _lock(t):
    if _LOCK.match(t):
        return _A("lock", lock_screen)


def _power(t):
    if _SHUTDOWN.match(t):
        return _A("shutdown", lambda: power("poweroff"), "Shut down the computer? Say yes to confirm.", True)
    if _RESTART.match(t):
        return _A("restart", lambda: power("reboot"), "Restart the computer? Say yes to confirm.", True)
    if _SUSPEND.match(t):
        return _A("suspend", lambda: power("suspend"), "Put the computer to sleep? Say yes to confirm.", True)


def _open_app(t):
    m = _OPEN.match(t)
    if not m:
        return None
    name = m.group(1).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9 ._+-]{0,40}", name) or len(name.split()) > 3:
        return None
    if name.split()[0] in {"a", "an", "my", "some", "this", "that", "new", "up"}:
        return None
    return _A(f"open:{name}", lambda: launch(name))


def handle(text: str) -> Optional[Action]:
    """Return an Action if the sentence is a local command, else None (ask the model)."""
    t = normalize(text)
    if not t:
        return None
    for fn in (_time, _date, _volume, _media, _brightness, _lock, _power, _open_app):
        a = fn(t)
        if a:
            return a
    return None
