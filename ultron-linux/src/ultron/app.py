"""Ultron for Linux: assistant loop, text mode, training tools and self-check."""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import os
import re
import shutil
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from . import autostart, commands, textfilter, wake
from .brain import Brain
from .config import USER_KEYS, Config, config_dir, data_dir, save_user_config, state_dir
from .events import Events
from .speech import Speaker
from .tools import Reminders, ToolBox, desktop_notify, spoken_for
from .voiceid import ENROLL_SENTENCES, VoiceID

_EXIT = re.compile(r"^(?:quit|exit|goodbye|stop listening|shut ?down ultron)$")
RATE = 16000


def log_action(kind: str, text: str) -> None:
    try:
        d = state_dir()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "actions.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')}\t{kind}\t{text}\n")
    except OSError:
        pass


class Assistant:
    def __init__(self, cfg: Config, speak: bool = True, events: Optional[Events] = None,
                 stop: Optional[threading.Event] = None, mic_muted: Optional[threading.Event] = None):
        self.cfg = cfg
        self.events = events or Events()
        self.stop = stop or threading.Event()
        self.mic_muted = mic_muted or threading.Event()
        self.speaker = Speaker(cfg, enabled=speak, events=self.events)
        self.brain = Brain(cfg)
        self.reminders = Reminders(self._on_reminder)
        self.tools = ToolBox(cfg, self.brain, self.reminders)
        self.voiceid = VoiceID(cfg)
        self.voiceid_active = False
        self.learned = wake.load_learned()

    # ------------------------------------------------------------ shared

    def _on_reminder(self, item: dict) -> None:
        self.speaker.say(spoken_for(item))
        desktop_notify("Ultron", item.get("text") or spoken_for(item))

    def _idle(self) -> None:
        self.events.state("muted" if self.mic_muted.is_set() else "idle")

    def respond(self, text: str, ask_confirm: Callable[[], str]) -> None:
        action = commands.handle(text) or self.tools.match(text)
        self.events.state("thinking")
        try:
            if action is None:
                self.speaker.say(self.brain.ask(text))
                return
            log_action(action.kind, text)
            if action.confirm:
                self.speaker.say(action.say)
                if commands.is_yes(ask_confirm()):
                    self.speaker.say(action.run() or "Done.")
                else:
                    self.speaker.say("Cancelled.")
                return
            if action.say:                      # e.g. "One moment." before a slow action
                self.speaker.say(action.say)
            self.speaker.say(action.run() or "Done.")
        finally:
            self._idle()

    # ------------------------------------------------------------ text mode

    def run_text(self) -> None:
        self.reminders.start()
        print("Text mode. Type a command or question. 'quit' to leave.")
        while not self.stop.is_set():
            try:
                text = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not text:
                continue
            if _EXIT.match(commands.normalize(text)):
                break
            self.respond(text, lambda: input("Confirm (yes/no): "))
        self.reminders.stop()

    # ------------------------------------------------------------ voice mode

    def _owner(self, audio) -> bool:
        if not self.voiceid_active:
            return True
        ok, score = self.voiceid.verify(audio)
        if not ok:
            msg = f"voice not recognised ({score:.2f} below {self.voiceid.threshold():.2f})"
            print(f"[{msg}]")
            self.events.transcript("system", msg)
        return ok

    def _confirm_voice(self, listener) -> str:
        audio = listener.listen_audio(timeout=8)
        if audio is None:
            return ""
        if self.voiceid_active and not self.voiceid.verify(audio, relaxed=True)[0]:
            return ""
        return listener.transcribe(audio, accurate=True)

    def run_voice(self) -> None:
        from .listen import Listener

        self.events.state("loading")
        print("Loading speech models and calibrating the microphone (stay quiet for a second)...")
        listener = Listener(self.cfg, pause=[self.speaker.busy, self.mic_muted],
                            stop=self.stop, events=self.events)
        self.reminders.start()
        if self.voiceid.enrolled():
            reason = self.voiceid.unavailable()
            if reason:
                print(f"WARNING: voice ID is enrolled but unavailable ({reason}). Accepting any voice.")
            else:
                self.voiceid_active = True
                print(f"Voice ID active (threshold {self.voiceid.threshold():.2f}).")
        print(f"Voice engine: {self.speaker.engine}. Wake-word variants learned: {len(self.learned)}.")
        self.speaker.say("Online and listening.")   # deliberately not containing the wake word
        self._idle()
        try:
            while not self.stop.is_set():
                audio = listener.listen_audio()
                if audio is None:
                    continue
                self.events.state("thinking")
                heard = listener.transcribe(audio)
                if textfilter.looks_like_junk(heard) or self.speaker.is_echo(heard):
                    self._idle()
                    continue
                print(f"[heard] {heard}")
                woke, rest = wake.split_wake(heard, self.learned)
                if not woke:
                    self._idle()
                    continue
                if rest and listener.has_accurate:
                    better = listener.transcribe(audio, accurate=True)
                    w2, r2 = wake.split_wake(better, self.learned)
                    if w2 and r2 and not textfilter.looks_like_junk(r2):
                        rest = r2
                if rest and not self._owner(audio):
                    self._idle()
                    continue
                if not rest:
                    self.events.transcript("you", "Ultron")
                    self.speaker.say("Yes?")
                    audio2 = listener.listen_audio(timeout=6)
                    if audio2 is None:
                        self._idle()
                        continue
                    self.events.state("thinking")
                    rest = listener.transcribe(audio2, accurate=True)
                    if textfilter.looks_like_junk(rest) or self.speaker.is_echo(rest):
                        self._idle()
                        continue
                    print(f"[heard] {rest}")
                    if not self._owner(audio2):
                        self._idle()
                        continue
                self.events.transcript("you", rest)
                if _EXIT.match(commands.normalize(rest)):
                    self.speaker.say("Goodbye.")
                    return
                self.respond(rest, lambda: self._confirm_voice(listener))
        except KeyboardInterrupt:
            print()
        finally:
            self.reminders.stop()


# ====================================================================== tools run from the CLI

def train_wake(cfg: Config, rounds: int = 8) -> None:
    """Learn how the recogniser hears YOUR 'Ultron' on THIS microphone."""
    from .listen import Listener

    prompts = ["Ultron", "Hey Ultron", "Ultron, what time is it", "Ultron", "Okay Ultron",
               "Ultron, open Firefox", "Ultron", "Hey Ultron, lock the screen"][:rounds]
    print("Loading speech model...")
    listener = Listener(cfg)
    learned = wake.load_learned()
    heard_all, matched, added = [], 0, set()
    for i, phrase in enumerate(prompts, 1):
        input(f"\n[{i}/{len(prompts)}] Press Enter, then say:  \"{phrase}\"  ")
        audio = listener.listen_audio(timeout=8)
        if audio is None:
            print("  (nothing heard, skipped)")
            continue
        text = listener.transcribe(audio)
        print(f"  heard: {text!r}")
        if not text or textfilter.looks_like_junk(text):
            continue
        heard_all.append(text)
        ok, _ = wake.split_wake(text, learned)
        matched += ok
        if not ok:
            for cand in wake.candidates_from_heard(text):
                if wake.acceptable_variant(cand):
                    added.add(cand)
    if added:
        wake.save_learned(learned | added)
    print(f"\nRecognised by the rules already: {matched} of {len(heard_all)}.")
    print(f"Learned new variants: {', '.join(sorted(added)) or 'none needed'}")
    print("Run  ultron --reset-wake  to forget learned variants.")


def enroll_voice(cfg: Config) -> None:
    from .listen import Listener

    vid = VoiceID(cfg)
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        print("sherpa-onnx is not installed. Run: .venv/bin/pip install sherpa-onnx  (or ./setup.sh)")
        return
    if not vid.ensure_model():
        print("Could not download the speaker model. Check your internet connection.")
        return
    print("Loading speech model...")
    listener = Listener(cfg)
    clips = []
    for sentence in ENROLL_SENTENCES:
        for attempt in range(3):
            input(f"\nPress Enter, then read aloud:\n    \"{sentence}\"\n")
            audio = listener.listen_audio(timeout=10, max_seconds=12)
            if audio is not None and len(audio) >= 1.5 * RATE:
                clips.append(audio)
                break
            print("  Too short or nothing heard. Try again.")
        else:
            print("Giving up: microphone problem? Try ultron --mic-test.")
            return
    info = vid.enroll(clips)
    print(f"\nVoiceprint saved from {info['samples']} clips.")
    print(f"Consistency scores: {info['self_scores']}  ->  threshold {info['threshold']:.2f}")
    print("Check it with:  ultron --voiceid-test   (you should pass, other people should not).")


def voiceid_test(cfg: Config) -> None:
    from .listen import Listener

    vid = VoiceID(cfg)
    if not vid.enrolled():
        print("No voiceprint yet. Run: ultron --enroll-voice")
        return
    reason = vid.unavailable()
    if reason:
        print(f"Voice ID unavailable: {reason}")
        return
    listener = Listener(cfg)
    print(f"Threshold: {vid.threshold():.2f}. Speak a sentence each time; try other people too.")
    for _ in range(6):
        input("\nPress Enter, then speak... ")
        audio = listener.listen_audio(timeout=8)
        if audio is None:
            print("  nothing heard")
            continue
        ok, score = vid.verify(audio)
        print(f"  score {score:.2f}  ->  {'ACCEPTED (you)' if ok else 'rejected'}")
    print("\nIf you are rejected too often, lower the threshold:  export ULTRON_VOICE_THRESHOLD=0.35")


def mic_test(cfg: Config) -> None:
    import numpy as np
    import sounddevice as sd

    dev = int(cfg.mic) if cfg.mic and cfg.mic.isdigit() else cfg.mic
    print("Speak normally for 5 seconds. Level bars should rise when you talk.")
    with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=1600, device=dev) as s:
        for _ in range(50):
            data, _ = s.read(1600)
            level = float(np.sqrt(np.mean(data.astype("float64") ** 2)))
            print(f"\r{'#' * min(60, int(level * 600)):<60} {level:.4f}", end="", flush=True)
    print()


def list_voices(cfg: Config) -> None:
    have = sorted(p.stem for p in cfg.voice_dir.glob("*.onnx")) if cfg.voice_dir.is_dir() else []
    print(f"Installed voices in {cfg.voice_dir}:")
    for v in have:
        print(f"  {v}{'   <- current' if v == cfg.voice else ''}")
    if not have:
        print("  none")
    print("\nSee every available voice:   .venv/bin/python -m piper.download_voices")
    print(f"Install one:                 .venv/bin/python -m piper.download_voices --data-dir {cfg.voice_dir} en_GB-alan-medium")
    print("Use it:                      ultron --set voice en_GB-alan-medium   then   ultron --voice-test")


def voice_test(cfg: Config, name: Optional[str] = None) -> None:
    if name:
        cfg.voice = name
    sp = Speaker(cfg)
    print(f"Voice engine: {sp.engine}  (pitch {cfg.voice_pitch}, effect {'on' if cfg.voice_fx else 'off'})")
    for line in ["I am Ultron. All systems are online.",
                 "It is a quarter past three. Example City is eighteen degrees and partly cloudy.",
                 "Shall I lock the screen? Say yes to confirm."]:
        sp.say(line)


def _has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def doctor(cfg: Config) -> None:
    print(f"Session type : {os.environ.get('XDG_SESSION_TYPE', 'unknown')}")
    print("System tools:")
    for tool in ("espeak-ng", "wpctl", "pactl", "playerctl", "brightnessctl", "loginctl", "systemctl",
                 "spectacle", "tesseract", "notify-send"):
        print(f"  {tool:14} {'found' if shutil.which(tool) else 'MISSING'}")
    print("Python packages:")
    for label, mod in (("faster-whisper", "faster_whisper"), ("sounddevice", "sounddevice"),
                       ("piper-tts", "piper"), ("sherpa-onnx", "sherpa_onnx"), ("ddgs", "ddgs"),
                       ("pillow", "PIL"), ("PySide6", "PySide6")):
        print(f"  {label:14} {'installed' if _has(mod) else 'MISSING'}")
    print("Voice:")
    model = cfg.voice_dir / f"{cfg.voice}.onnx"
    print(f"  {cfg.voice}: {'installed' if model.exists() else 'NOT installed (falls back to espeak-ng)'}")
    print("Wake word:")
    print(f"  learned variants: {len(wake.load_learned())}   (run  ultron --train-wake  to tune it)")
    print("Voice ID:")
    vid = VoiceID(cfg)
    print(f"  enrolled: {vid.enrolled()}   model present: {vid.model_path.exists()}")
    print("Settings:")
    print(f"  home city: {cfg.home_city or 'NOT SET (ultron --set home_city Example City)'}   units: {cfg.units}")
    print(f"  autostart at login: {autostart.installed()}")
    print("Microphones:")
    try:
        import sounddevice as sd
        default_in = sd.default.device[0]
        found = False
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                found = True
                print(f"  [{i}] {d['name']}{'  <- default' if i == default_in else ''}")
        if not found:
            print("  none found")
    except Exception as e:  # noqa: BLE001
        print(f"  could not query audio devices: {e}")
    print("Local models (Ollama):")
    try:
        import requests
        from .vision import pick_vision_model
        r = requests.get(f"{cfg.ollama_url}/api/tags", timeout=4)
        names = [m.get("name", "") for m in r.json().get("models", [])]
        ok = cfg.llm_model in names or f"{cfg.llm_model}:latest" in names
        print(f"  chat model {cfg.llm_model}: {'installed' if ok else 'NOT installed: ollama pull ' + cfg.llm_model}")
        vm = pick_vision_model(names, cfg.vision_model)
        print(f"  vision model: {vm or 'none (screen reading will use tesseract OCR instead)'}")
    except Exception as e:  # noqa: BLE001
        print(f"  cannot reach Ollama at {cfg.ollama_url}: {e}")


def run_tray_mode(cfg: Config, speak: bool) -> None:
    try:
        from . import ui
    except Exception as e:  # noqa: BLE001
        print(f"Tray/orb needs PySide6 ({e}). Running without it.")
        Assistant(cfg, speak=speak).run_voice()
        return

    def factory(events, stop, muted):
        return Assistant(cfg, speak=speak, events=events, stop=stop, mic_muted=muted).run_voice

    sys.exit(ui.run_tray(factory))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="ultron", description="Ultron voice assistant for Linux")
    ap.add_argument("--text", action="store_true", help="type instead of speaking (no microphone needed)")
    ap.add_argument("--tray", action="store_true", help="run with a system-tray icon and floating orb")
    ap.add_argument("--no-speak", action="store_true", help="print replies without speaking them")
    ap.add_argument("--mic", help="microphone device number or name (see --doctor)")
    ap.add_argument("--doctor", action="store_true", help="check tools, packages, microphone and models")
    ap.add_argument("--mic-test", action="store_true", help="show microphone level for 5 seconds")
    ap.add_argument("--train-wake", action="store_true", help="teach it how your microphone hears 'Ultron'")
    ap.add_argument("--reset-wake", action="store_true", help="forget learned wake-word variants")
    ap.add_argument("--enroll-voice", action="store_true", help="record your voiceprint (voice ID)")
    ap.add_argument("--voiceid-test", action="store_true", help="test voice ID scores")
    ap.add_argument("--forget-voice", action="store_true", help="delete your voiceprint")
    ap.add_argument("--voice-test", nargs="?", const="", metavar="VOICE", help="speak sample lines (optionally with a voice name)")
    ap.add_argument("--list-voices", action="store_true", help="list installed voices")
    ap.add_argument("--install-autostart", action="store_true", help="start Ultron at login (tray mode)")
    ap.add_argument("--remove-autostart", action="store_true", help="stop starting Ultron at login")
    ap.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"),
                    help="save a setting: " + ", ".join(USER_KEYS))
    args = ap.parse_args(argv)

    cfg = Config()
    if args.mic:
        cfg.mic = args.mic
    if args.set:
        key, value = args.set
        if key not in USER_KEYS:
            ap.error(f"unknown setting '{key}'. Choose from: {', '.join(USER_KEYS)}")
        print(f"Saved to {save_user_config({key: value})}")
    elif args.doctor:
        doctor(cfg)
    elif args.mic_test:
        mic_test(cfg)
    elif args.train_wake:
        train_wake(cfg)
    elif args.reset_wake:
        wake.clear_learned()
        print("Learned wake-word variants cleared.")
    elif args.enroll_voice:
        enroll_voice(cfg)
    elif args.voiceid_test:
        voiceid_test(cfg)
    elif args.forget_voice:
        print("Voiceprint deleted." if VoiceID(cfg).forget() else "No voiceprint found.")
    elif args.voice_test is not None:
        voice_test(cfg, args.voice_test or None)
    elif args.list_voices:
        list_voices(cfg)
    elif args.install_autostart:
        for p in autostart.install():
            print(f"Wrote {p}")
    elif args.remove_autostart:
        gone = autostart.remove()
        print("Removed: " + ", ".join(map(str, gone)) if gone else "Nothing to remove.")
    elif args.text:
        Assistant(cfg, speak=not args.no_speak).run_text()
    elif args.tray:
        run_tray_mode(cfg, speak=not args.no_speak)
    else:
        Assistant(cfg, speak=not args.no_speak).run_voice()


if __name__ == "__main__":
    main()
