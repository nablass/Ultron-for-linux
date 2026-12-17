"""Weather, web search, reminders/timers and screen reading.

Weather and web search go to the internet (Open-Meteo, DuckDuckGo via ddgs, Wikipedia).
Everything else stays on this machine. The language model never triggers actions itself:
only the patterns below can, so text found online cannot make Ultron do anything.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple
from urllib.parse import quote

from . import vision
from .commands import Action, normalize, parse_number
from .config import Config, data_dir

UA = {"User-Agent": "Ultron-Linux/0.2 (personal voice assistant)"}

# ====================================================================== weather

WMO = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}


def pick_geocode(results: list, country_hint: str = "") -> Optional[dict]:
    if not results:
        return None
    hint = country_hint.strip().lower()
    if hint:
        for r in results:
            fields = [str(r.get(k, "")).lower() for k in ("country", "admin1", "country_code")]
            if hint in fields:
                return r
    return results[0]


def geocode_attempts(place: str) -> list:
    """(name, country_hint) tries. Speech drops commas, so 'examplecity exampleland' is also tried as
    name 'examplecity' with hint 'exampleland'."""
    name, comma, hint = place.partition(",")
    attempts = [(name.strip(), hint.strip())]
    words = name.split()
    if not comma and len(words) > 1:
        for k in range(len(words) - 1, 0, -1):
            attempts.append((" ".join(words[:k]), " ".join(words[k:])))
    return attempts


def geocode(place: str) -> Optional[dict]:
    import requests
    for name, hint in geocode_attempts(place):
        r = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                         params={"name": name, "count": 10, "language": "en", "format": "json"},
                         headers=UA, timeout=10)
        g = pick_geocode(r.json().get("results") or [], hint)
        if g:
            return {"name": g.get("name") or name, "lat": g["latitude"], "lon": g["longitude"]}
    return None


def fetch_weather(lat: float, lon: float, units: str = "metric") -> dict:
    import requests
    params = {
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 3,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    }
    if units == "imperial":
        params["temperature_unit"] = "fahrenheit"
        params["wind_speed_unit"] = "mph"
    r = requests.get("https://api.open-meteo.com/v1/forecast", params=params, headers=UA, timeout=10)
    r.raise_for_status()
    return r.json()


def format_weather(place: str, data: dict, when: str = "today") -> str:
    cur = data.get("current") or {}
    daily = data.get("daily") or {}

    def day(key: str, idx: int):
        vals = daily.get(key) or []
        return vals[idx] if len(vals) > idx else None

    idx = 1 if when == "tomorrow" else 0
    hi, lo, pop = day("temperature_2m_max", idx), day("temperature_2m_min", idx), day("precipitation_probability_max", idx)
    parts = []
    if hi is not None and lo is not None:
        parts.append(f"high {round(hi)}, low {round(lo)}")
    if pop is not None:
        parts.append(f"{round(pop)} percent chance of rain")
    tail = ", ".join(parts)
    if when == "tomorrow":
        desc = WMO.get(day("weather_code", 1), "unsettled weather")
        return f"Tomorrow in {place}: {desc}" + (f", {tail}." if tail else ".")
    temp = cur.get("temperature_2m")
    if temp is None:
        desc = WMO.get(day("weather_code", 0), "unsettled weather")
        return f"Today in {place}: {desc}" + (f", {tail}." if tail else ".")
    desc = WMO.get(cur.get("weather_code"), "unsettled weather")
    feels = cur.get("apparent_temperature")
    s = f"{place}: {round(temp)} degrees and {desc}"
    if feels is not None and abs(feels - temp) >= 2:
        s += f", feels like {round(feels)}"
    s += "."
    if tail:
        s += f" Today {tail}."
    return s


_WEATHER_STRONG = re.compile(r"\b(?:weather|forecast|raining|umbrella|rain)\b")
_WEATHER_WEAK = re.compile(r"\b(?:temperature|hot|cold|sunny|warm)\b")
_WEATHER_CTX = re.compile(r"\b(?:outside|today|tomorrow|tonight|right now|now)\b")
_WEATHER_START = re.compile(r"^(?:what(?:'s| is| will)|how(?:'s| is)|tell me|give me|will it|is it|is there|do i need|should i)\b")
_PLACE = re.compile(r"\b(?:in|for|at) ([a-z][a-z .'-]*?)(?: (?:today|tomorrow|tonight|now|right now|this weekend|please))*$")


def parse_weather(t: str) -> Optional[Tuple[str, str]]:
    """Return (place or '', when) if this sentence asks about the weather."""
    if len(t.split()) > 12 or not _WEATHER_START.match(t):
        return None
    strong = bool(_WEATHER_STRONG.search(t))
    place_m = _PLACE.search(t)
    place = place_m.group(1).strip() if place_m else ""
    if place.startswith("the ") or place in {"my area", "here", "my city"}:
        place = ""
    weak = bool(_WEATHER_WEAK.search(t)) and (bool(_WEATHER_CTX.search(t)) or bool(place))
    if not (strong or weak):
        return None
    when = "tomorrow" if "tomorrow" in t else "today"
    return place, when


# ====================================================================== web search

def format_results(results: list, limit: int = 1500) -> str:
    lines = []
    for r in results or []:
        title = str(r.get("title", "")).strip()
        body = str(r.get("body", "")).strip()
        if title or body:
            lines.append(f"- {title}: {body}")
    return "\n".join(lines)[:limit]


def ddg_search(query: str, max_results: int = 5) -> list:
    from ddgs import DDGS
    return list(DDGS().text(query, max_results=max_results) or [])


def wikipedia_summary(query: str) -> str:
    import requests
    r = requests.get("https://en.wikipedia.org/w/api.php",
                     params={"action": "opensearch", "search": query, "limit": 1, "format": "json"},
                     headers=UA, timeout=10)
    data = r.json()
    titles = data[1] if len(data) > 1 else []
    if not titles:
        return ""
    s = requests.get("https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(titles[0].replace(" ", "_")),
                     headers=UA, timeout=10)
    return (s.json().get("extract") or "")[:1500]


_SEARCH = re.compile(
    r"^(?:search(?: the)?(?: web| internet| online)?(?: for)?|google|look up|look online for|find out(?: about)?) (.+)$")
_NEWS = re.compile(r"^(?:what(?:'s| is) the )?latest (?:news )?(?:on|about) (.+)$")


def parse_search(t: str) -> Optional[str]:
    m = _NEWS.match(t)
    if m:
        return "latest news " + m.group(1)
    m = _SEARCH.match(t)
    return m.group(1).strip() if m else None


# ====================================================================== reminders

_NUM = r"(?:\d+(?:\.\d+)?|a|an|[a-z]+(?: [a-z]+)?)"
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)"
_DUR_ITEM = re.compile(rf"({_NUM})\s+({_UNIT})\b")
_REL = re.compile(rf"\bin ((?:{_NUM}\s+{_UNIT}(?:\s+and)?\s*)+)")


def _light(text: str) -> str:
    """Lowercase, 'p.m.' -> 'pm', drop punctuation except ':'."""
    s = (text or "").lower()
    s = re.sub(r"\b([ap])\.?\s?m\b\.?", r"\1m", s)
    s = re.sub(r"[?!.,;]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _num(word: str) -> Optional[float]:
    w = word.strip()
    if w in ("a", "an"):
        return 1.0
    try:
        return float(w)
    except ValueError:
        n = parse_number(w)
        return float(n) if n is not None else None


def parse_duration(text: str) -> Optional[int]:
    s = (text or "").lower()
    for a, b in (("half an hour", "30 minutes"), ("quarter of an hour", "15 minutes"),
                 ("an hour and a half", "90 minutes"), ("a minute and a half", "90 seconds")):
        s = s.replace(a, b)
    total, found = 0.0, False
    for m in _DUR_ITEM.finditer(s):
        n = _num(m.group(1))
        if n is None:
            continue
        u = m.group(2)
        mult = 1 if u.startswith("sec") else 60 if u.startswith("min") else 3600 if u.startswith(("hour", "hr")) else 86400
        total += n * mult
        found = True
    return int(total) if found and total > 0 else None


def _resolve_clock(now: dt.datetime, h: int, mm: int, ap: Optional[str], day_offset: int) -> dt.datetime:
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    options = [h] if (ap or h > 12 or h == 0) else [h, (h + 12) % 24]
    best = None
    for hh in options:
        cand = now.replace(hour=hh % 24, minute=mm, second=0, microsecond=0) + dt.timedelta(days=day_offset)
        if cand <= now:
            cand += dt.timedelta(days=1)
        if best is None or cand < best:
            best = cand
    return best


def _parse_clock(rest: str, now: dt.datetime) -> Tuple[Optional[dt.datetime], str]:
    day_offset = 0
    tonight = False
    if re.search(r"\btomorrow\b", rest):
        day_offset = 1
        rest = re.sub(r"\btomorrow\b", " ", rest)
    if re.search(r"\btonight\b", rest):
        tonight = True
        rest = re.sub(r"\btonight\b", " ", rest)
    rest = re.sub(r"\btoday\b", " ", rest)

    m = re.search(r"\bat (noon|midnight)\b", rest)
    if m:
        h = 12 if m.group(1) == "noon" else 0
        return _resolve_clock(now, h, 0, "am" if h == 0 else "pm", day_offset), rest[:m.start()] + " " + rest[m.end():]
    m = re.search(r"\b(?:at )?(\d{1,2}):(\d{2}) ?(am|pm)?\b", rest)
    if m and int(m.group(1)) <= 24 and int(m.group(2)) < 60:
        return (_resolve_clock(now, int(m.group(1)), int(m.group(2)), m.group(3), day_offset),
                rest[:m.start()] + " " + rest[m.end():])
    m = re.search(r"\bat ([a-z]+|\d{1,2})(?: (thirty|fifteen|forty five|forty-five|twenty|ten|five))?(?: ?(am|pm))?\b", rest)
    if m:
        h = parse_number(m.group(1))
        if h is not None and 0 < h <= 24:
            mm = parse_number(m.group(2)) if m.group(2) else 0
            return (_resolve_clock(now, h, mm or 0, m.group(3), day_offset),
                    rest[:m.start()] + " " + rest[m.end():])
    m = re.search(r"\b(\d{1,2}) ?(am|pm)\b", rest)
    if m and 0 < int(m.group(1)) <= 12:
        return (_resolve_clock(now, int(m.group(1)), 0, m.group(2), day_offset),
                rest[:m.start()] + " " + rest[m.end():])
    if tonight:
        return _resolve_clock(now, 8, 0, "pm", 0), rest
    if day_offset:
        return _resolve_clock(now, 9, 0, "am", 1), rest
    return None, rest


def _clean_message(rest: str) -> str:
    msg = re.sub(r"\s+", " ", rest).strip()
    msg = re.sub(r"^(?:to|that|about|of)\s+", "", msg)
    msg = re.sub(r"\s+(?:please|thanks)$", "", msg)
    return msg or "your reminder"


def parse_reminder(text: str, now: Optional[dt.datetime] = None) -> Optional[Tuple[dt.datetime, str]]:
    """'remind me in ten minutes to call a family member' -> (due datetime, 'call a family member')."""
    now = now or dt.datetime.now()
    s = _light(text)
    m = re.match(r"^remind me (.+)$", s)
    if not m:
        return None
    rest = m.group(1)
    rel = _REL.search(rest)
    if rel:
        secs = parse_duration(rel.group(1))
        if secs:
            return now + dt.timedelta(seconds=secs), _clean_message(rest[:rel.start()] + " " + rest[rel.end():])
    due, rest = _parse_clock(rest, now)
    return (due, _clean_message(rest)) if due else None


def parse_timer(text: str, now: Optional[dt.datetime] = None) -> Optional[Tuple[dt.datetime, str, str]]:
    """'set a timer for 5 minutes' / 'set an alarm for 7 am' -> (due, label, kind)."""
    now = now or dt.datetime.now()
    s = _light(text)
    m = re.match(r"^(?:set |start |make )?(?:a |an )?(?:timer|alarm)(?: for| of| at)? (.+)$", s)
    is_alarm = bool(re.match(r"^(?:set |make )?(?:a |an )?alarm\b", s))
    arg = None
    if m:
        arg = m.group(1)
    else:
        m = re.match(r"^(?:set |start |make )?(?:a |an )?(.+?) (?:timer|alarm)$", s)
        if m:
            arg = m.group(1)
            is_alarm = s.endswith("alarm")
    if not arg:
        return None
    secs = parse_duration(arg)
    if secs and not is_alarm:
        return now + dt.timedelta(seconds=secs), "timer", "timer"
    clock_arg = arg if re.match(r"^(?:at|tomorrow)\b", arg) else "at " + arg
    due, _ = _parse_clock(clock_arg, now)
    if due:
        return due, "alarm", "alarm"
    if secs:
        return now + dt.timedelta(seconds=secs), "timer", "timer"
    return None


def when_phrase(due: dt.datetime, now: Optional[dt.datetime] = None) -> str:
    now = now or dt.datetime.now()
    secs = (due - now).total_seconds()
    if secs < 90:
        return f"in {max(1, round(secs))} seconds"
    if secs < 90 * 60:
        return f"in {round(secs / 60)} minutes"
    clock = due.strftime("%-I:%M %p")
    if due.date() == now.date():
        return f"at {clock}"
    if due.date() == (now + dt.timedelta(days=1)).date():
        return f"tomorrow at {clock}"
    return f"on {due.strftime('%A')} at {clock}"


class Reminders:
    """Persistent reminders. A background thread fires them; survives restarts."""

    def __init__(self, notify: Callable[[dict], None], path: Optional[Path] = None):
        self.notify = notify
        self.path = path or (data_dir() / "reminders.json")
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._items = self._load()

    def _load(self) -> List[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [d for d in data if isinstance(d, dict) and "due" in d and "text" in d]
        except (OSError, ValueError, TypeError):
            return []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, due: dt.datetime, text: str, kind: str = "reminder") -> dict:
        with self._lock:
            new_id = max([int(time.time() * 1000)] + [i["id"] + 1 for i in self._items if "id" in i])
            item = {"id": new_id, "due": due.timestamp(), "text": text, "kind": kind}
            self._items.append(item)
            self._save()
            return item

    def pending(self) -> List[dict]:
        with self._lock:
            return sorted(self._items, key=lambda d: d["due"])

    def cancel_all(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items = []
            self._save()
            return n

    def due_items(self, now: Optional[float] = None) -> List[dict]:
        now = time.time() if now is None else now
        with self._lock:
            due = [dict(i, late=(now - i["due"] > 90)) for i in self._items if i["due"] <= now]
            if due:
                ids = {i["id"] for i in due}
                self._items = [i for i in self._items if i["id"] not in ids]
                self._save()
            return due

    def start(self) -> None:
        if self._thread:
            return

        def loop():
            while not self._stop.is_set():
                for item in self.due_items():
                    try:
                        self.notify(item)
                    except Exception:  # noqa: BLE001
                        pass
                self._stop.wait(1.0)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def spoken_for(item: dict) -> str:
    kind = item.get("kind", "reminder")
    late = " Missed: " if item.get("late") else ""
    if kind == "timer":
        return "Your timer is done."
    if kind == "alarm":
        return "Alarm."
    return f"Reminder.{late} {item.get('text', '')}".strip()


def desktop_notify(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        try:
            subprocess.run(["notify-send", "-a", "Ultron", title, body], timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


# ====================================================================== the toolbox

_LIST_RE = re.compile(r"^(?:(?:list|show|what are)(?: me)?(?: my| the)? (?:reminders|timers|alarms)|what reminders do i have)$")
_CANCEL_RE = re.compile(r"^(?:cancel|clear|delete|remove)(?: all)?(?: of)?(?: my| the)? (?:reminders|timers|alarms)$")


class ToolBox:
    def __init__(self, cfg: Config, brain, reminders: Reminders):
        self.cfg, self.brain, self.reminders = cfg, brain, reminders

    def match(self, text: str) -> Optional[Action]:
        t = normalize(text)
        if not t:
            return None
        for fn in (self._reminders, self._screen, self._weather, self._search):
            a = fn(text, t)
            if a:
                return a
        return None

    # -- reminders and timers
    def _reminders(self, text: str, t: str) -> Optional[Action]:
        if _LIST_RE.match(t):
            return Action("reminders_list", "", self._list)
        if _CANCEL_RE.match(t):
            return Action("reminders_cancel", "", self._cancel)
        if t.startswith("remind me"):
            parsed = parse_reminder(text)
            if not parsed:
                return Action("remind_notime", "", lambda: "When should I remind you? For example, say: "
                              "remind me in ten minutes to stretch.")
            due, msg = parsed
            return Action("remind", "", lambda: self._add(due, msg, "reminder"))
        if re.search(r"\b(?:timer|alarm)\b", t):
            parsed = parse_timer(text)
            if parsed:
                due, label, kind = parsed
                return Action(kind, "", lambda: self._add(due, label, kind))
        return None

    def _add(self, due: dt.datetime, msg: str, kind: str) -> str:
        self.reminders.add(due, msg, kind)
        when = when_phrase(due)
        if kind == "timer":
            return f"Timer set {when}."
        if kind == "alarm":
            return f"Alarm set {when}."
        return f"Okay. I will remind you {when}" + ("." if msg == "your reminder" else f" to {msg}.")

    def _cancel(self) -> str:
        n = self.reminders.cancel_all()
        return "You have nothing to cancel." if n == 0 else f"Cancelled {n} reminder{'s' if n != 1 else ''}."

    def _list(self) -> str:
        items = self.reminders.pending()
        if not items:
            return "You have no reminders."
        now = dt.datetime.now()
        parts = [f"{i['text']} {when_phrase(dt.datetime.fromtimestamp(i['due']), now)}" for i in items[:5]]
        return f"You have {len(items)}: " + "; ".join(parts) + "."

    # -- screen
    def _screen(self, text: str, t: str) -> Optional[Action]:
        if vision.SCREEN_RE.match(t):
            return Action("screen", "One moment.", lambda: vision.describe_screen(self.cfg, self.brain))
        return None

    # -- weather
    def _weather(self, text: str, t: str) -> Optional[Action]:
        parsed = parse_weather(t)
        if not parsed:
            return None
        place, when = parsed
        return Action("weather", "", lambda: self._weather_run(place, when))

    def _weather_run(self, place: str, when: str) -> str:
        place = place or self.cfg.home_city
        if not place:
            return ("I do not know your city. Ask like: weather in Example City, "
                    "or run: ultron --set home_city Example City.")
        try:
            g = geocode(place)
            if not g:
                return f"I could not find a place called {place}."
            return format_weather(g["name"], fetch_weather(g["lat"], g["lon"], self.cfg.units), when)
        except Exception:  # noqa: BLE001
            return "I could not reach the weather service."

    # -- web search
    def _search(self, text: str, t: str) -> Optional[Action]:
        q = parse_search(t)
        if not q:
            return None
        return Action("search", "Searching.", lambda: self._search_run(q))

    def _search_run(self, query: str) -> str:
        if not self.cfg.web:
            return "Web search is turned off."
        context = ""
        try:
            context = format_results(ddg_search(query))
        except Exception:  # noqa: BLE001
            pass
        if not context:
            try:
                context = wikipedia_summary(query)
            except Exception:  # noqa: BLE001
                pass
        if not context:
            return "I could not find anything online for that."
        return self.brain.ask(query, context=context)
