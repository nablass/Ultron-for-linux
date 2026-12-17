# Ultron for Linux (v0.2)

A local-first voice assistant for Kubuntu / Ubuntu 26.04 on Wayland. Say "Ultron", then a command or question.
Original code; nothing is copied from other projects.

## Install

    cd ultron-linux
    ./setup.sh

Run as your normal user. It installs system packages, a Python 3.12 environment, an Ollama chat model,
the Piper voice, speech models, and asks about your city, a vision model and start-at-login.
Optional parts install one by one, so a failure in one never blocks the rest.

## First run: do these in order

    .venv/bin/ultron --doctor        # shows what is installed / missing
    .venv/bin/ultron --mic-test      # level bars should rise when you talk
    .venv/bin/ultron --voice-test    # hear the voice
    .venv/bin/ultron --train-wake    # 1 minute: teaches it how YOUR mic hears "Ultron"
    .venv/bin/ultron --tray          # tray icon + floating orb  (or just: .venv/bin/ultron)
    .venv/bin/ultron --text          # no microphone needed, for testing commands

## What is new in v0.2

**Wake word that forgives mishearings.** "Altron", "Alter on", "All turn", "Ultra on", "Ultran" and similar
all work, while "Ultra HD" and "electron" do not. `--train-wake` then learns the exact mishearings your
microphone produces. Two speech models are used: a fast one for the wake word and a more accurate one for the
command. Whisper is also told "Ultron" is a real word.

**No more gibberish.** Two causes are fixed:
1. Ultron hearing itself. The old greeting contained "Ultron", so it could trigger itself and answer its own
   echo in a loop. Now the mic is deaf while it speaks (plus a short tail), anything that matches what it just
   said is dropped, and the greeting no longer contains the wake word.
2. Recogniser junk. Text Whisper invents from noise ("Thank you.", "[BLANK_AUDIO]", repeated words, foreign
   characters, low-confidence segments) is discarded before it can trigger anything. Model replies are also
   cleaned: special tokens stripped, repeated sentences removed, cut-off sentences trimmed.

**Better voice.** Piper neural voice (default `en_US-ryan-high`) lowered in pitch with a metallic effect.
Tune it: `ultron --set voice_pitch 0.85`, `ultron --set voice_fx 0` (effect off), `ultron --list-voices`,
`ultron --voice-test en_GB-alan-medium`. Falls back to espeak-ng if Piper is missing.

**Tray icon, orb and autostart.** `--tray` shows a tray icon (colour = state) and a floating orb with live
transcript. Drag it, double-click to hide, right-click for the menu (mute microphone, quit).
`--install-autostart` starts it at login.

**Weather, search, reminders.**

| Say | Does |
|---|---|
| "what's the weather", "weather in Example City tomorrow", "will it rain" | Open-Meteo forecast (internet) |
| "search for ...", "look up ...", "latest news on ..." | DuckDuckGo (or Wikipedia), summarised by the local model (internet) |
| "remind me in ten minutes to call a family member", "remind me at 5 pm to ...", "remind me tomorrow at 9 to ..." | saved to disk, survives restarts, spoken plus desktop notification |
| "set a timer for 5 minutes", "set an alarm for 7 am" | same |
| "list my reminders", "cancel all reminders" | |

**Screen reading.** "What's on my screen?" takes a Spectacle screenshot (works on Wayland) and describes it
with a local vision model if you have one, otherwise reads it with tesseract OCR. Nothing leaves your machine.

**Voice ID.** `--enroll-voice` records five sentences and saves a voiceprint. After that Ultron ignores other
voices (and the TV). `--voiceid-test` shows scores so you can tune it; `--forget-voice` deletes it.

## Everything from v0.1 still works

Time/date, volume, mute, media keys, brightness, lock screen, open apps (only apps with a .desktop entry),
shut down / restart / sleep (asks for a spoken "yes" first), anything else goes to the local model.
Actions are logged to `~/.local/state/ultron/actions.log`.

## Privacy: what leaves your computer

| Feature | Sent to the internet |
|---|---|
| Voice, wake word, commands, chat, reminders, screen reading, voice ID | nothing |
| Weather | your city name and coordinates, to Open-Meteo |
| "search for ..." | your query, to DuckDuckGo / Wikipedia |
| Setup downloads | models and packages, once |

Set `ULTRON_WEB=0` to turn off web search (weather still uses the internet). The language model cannot trigger actions: only the
fixed patterns in the code can, so text found online or on screen cannot make Ultron do anything.
Your voiceprint is a list of numbers in `~/.local/share/ultron/voiceprint.json`; it is never uploaded.

## Settings

`ultron --set KEY VALUE` (saved in `~/.config/ultron/config.json`) for: `home_city`, `units` (metric/imperial),
`voice`, `voice_pitch`, `voice_fx`, `vision_model`, `llm_model`, `stt_model`, `wake_model`.
Environment variables override them: `ULTRON_MIC`, `ULTRON_VAD_RATIO`, `ULTRON_VOICE_THRESHOLD`, `ULTRON_WEB`,
`ULTRON_STT_PROMPT`, `OLLAMA_URL`, and the upper-case form of any key above (e.g. `ULTRON_HOME_CITY`).

## Troubleshooting

- **It still hears junk or triggers by itself.** Use headphones or lower the speaker volume to test.
  Raise the sensitivity bar: `export ULTRON_VAD_RATIO=4.5`. Look at the `[heard]` lines and tell me an example.
- **It does not react to "Ultron".** Run `--train-wake`. Check `--mic-test`. Try `--mic N` with a number from `--doctor`.
- **Voice ID rejects you.** Run `--voiceid-test`, then lower it: `export ULTRON_VOICE_THRESHOLD=0.35`, or re-enrol in a quiet room.
- **No orb or tray.** Run `QT_QPA_PLATFORM=offscreen .venv/bin/python tests/test_qt_smoke.py`. If the orb shows
  but never moves or stays on top, that is Wayland: the compositor controls window position and stacking.
  `QT_QPA_PLATFORM=xcb .venv/bin/ultron --tray` runs it through XWayland instead.
- **Slow replies.** `ultron --set llm_model llama3.2:1b`, `ultron --set stt_model base.en`.
- **Brightness fails.** Log out and back in after setup (video group).

## Tests

    python3 tests/test_offline.py                 # no hardware needed (parsing, filters, reminders, voice effect, ...)
    QT_QPA_PLATFORM=offscreen .venv/bin/python tests/test_qt_smoke.py   # orb drawing, needs PySide6
