"""Offline tests: no microphone, network, models or display needed.
Run:  python3 tests/test_offline.py
"""
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

# Keep every test away from the real home directory.
_TMP = tempfile.mkdtemp(prefix="ultron-test-")
for var, sub in (("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state")):
    os.environ[var] = str(Path(_TMP) / sub)
for var in ("ULTRON_HOME_CITY", "ULTRON_VOICE", "ULTRON_VOICE_PITCH", "ULTRON_VOICE_THRESHOLD"):
    os.environ.pop(var, None)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import numpy as np  # noqa: E402

from ultron import autostart, commands, config, speech, textfilter, tools, vision, voiceid, wake  # noqa: E402
from ultron.brain import Brain  # noqa: E402
from ultron.listen import Segmenter  # noqa: E402

NOW = dt.datetime(2026, 12, 17, 15, 0, 0)  # Thursday 3:00 PM


def kind(text):
    a = commands.handle(text)
    return a.kind if a else None


# ------------------------------------------------------------------ wake word

def test_wake_basic():
    assert wake.split_wake("Ultron, what time is it?") == (True, "what time is it")
    assert wake.split_wake("Hey Ultron.") == (True, "")
    assert wake.split_wake("okay ultron open firefox") == (True, "open firefox")
    assert wake.split_wake("Hey there Ultron what's up") == (True, "what's up")
    assert wake.split_wake("Ultron's ready") == (True, "ready")


def test_wake_mishearings():
    for s in ["Altron lock the screen", "Alter on, lock the screen", "All turn lock the screen",
              "Ultra on lock the screen", "Ultran lock the screen", "Oltron lock the screen"]:
        assert wake.split_wake(s) == (True, "lock the screen"), s


def test_wake_no_false_triggers():
    for s in ["i think ultron is a villain", "what time is it ultron", "Ultra HD is nice",
              "Ultra, play some music", "electron microscope", "patron saint", "good morning everyone", ""]:
        assert wake.split_wake(s) == (False, ""), s


def test_wake_learning():
    assert wake.split_wake("Alton what time is it") == (False, "")        # not matched by the rules
    assert wake.split_wake("Alton what time is it", {"alton"}) == (True, "what time is it")
    assert wake.candidates_from_heard("Hey, Alton what time")[0] == "alton"
    assert wake.acceptable_variant("alton") and not wake.acceptable_variant("thank")
    wake.save_learned({"alton", "elton"})
    assert wake.load_learned() == {"alton", "elton"}
    wake.clear_learned()
    assert wake.load_learned() == set()


# ------------------------------------------------------------------ junk and echo filters

def test_junk_filter():
    for s in ["Thank you.", "[BLANK_AUDIO]", "the the the the", "(music)", "ありがとう", ""]:
        assert textfilter.looks_like_junk(s), s
    for s in ["Ultron what time is it", "open firefox", "uh oh what happened to the computer"]:
        assert not textfilter.looks_like_junk(s), s


def test_echo_filter():
    assert textfilter.is_echo("Ultron online and listening", "Online and listening.", min_tokens=3, ratio=0.6)
    assert not textfilter.is_echo("what time is it", "It is a quarter past three.")
    assert not textfilter.is_echo("hi", "hi there")


def test_sanitize_reply():
    out = textfilter.sanitize_reply("Sure thing. Sure thing. Sure thing. Example City is the capital<|eot_id|> of Example Country.")
    assert "<|" not in out and out.count("Sure thing") == 1
    cut = textfilter.sanitize_reply("The capital of Example Country is Example City. It is also famous for the Example Landmark and the Lou")
    assert cut.endswith(".") and "Lou" not in cut.replace("Louvre", "")
    assert speech.clean_for_speech("Hi <|eot_id|> **there**\x07 https://x.com") == "Hi there link"


# ------------------------------------------------------------------ instant commands

def test_numbers():
    p = commands.parse_number
    assert p("40") == 40 and p("forty five") == 45 and p("forty-five percent") == 45
    assert p("one hundred") == 100 and p("fifty") == 50 and p("seven") == 7
    assert p("up") is None and p("") is None


def test_commands():
    assert kind("What time is it?") == "time"
    assert kind("what's the date today") == "date"
    assert kind("Set the volume to forty five percent.") == "volume_set:45"
    assert kind("volume 30") == "volume_set:30" and kind("volume to 250") == "volume_set:100"
    assert kind("volume up") == "volume_up" and kind("turn the volume down") == "volume_down"
    assert kind("mute") == "mute" and kind("unmute") == "unmute"
    assert kind("pause the music") == "media:pause" and kind("next song") == "media:next"
    assert kind("brightness to 3") == "brightness_set:5" and kind("brightness up") == "brightness_up"
    assert kind("lock the screen") == "lock"
    assert kind("please open firefox") == "open:firefox"


def test_not_commands():
    for s in ["tell me a joke", "play me a song about cats", "what is the capital of Example Country",
              "open a new tab", "what's next for the project", "how do I restart my router"]:
        assert kind(s) is None, s


def test_power_needs_confirm():
    for s in ["shut down the computer", "reboot", "go to sleep", "restart the pc"]:
        a = commands.handle(s)
        assert a is not None and a.confirm, s
    assert commands.is_yes("Yes.") and commands.is_yes("go ahead")
    assert not commands.is_yes("no") and not commands.is_yes("maybe later")


def test_desktop_lookup():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "org.kde.dolphin.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Dolphin\nGenericName=File Manager\nExec=dolphin %u\n")
        (Path(d) / "hidden.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Secret\nNoDisplay=true\nExec=secret\n")
        old, commands.APP_DIRS = commands.APP_DIRS, [Path(d)]
        try:
            assert commands.find_desktop_exec("dolphin") == "dolphin %u"
            assert commands.find_desktop_exec("file manager") == "dolphin %u"
            assert commands.find_desktop_exec("secret") is None and commands.find_desktop_exec("rm") is None
        finally:
            commands.APP_DIRS = old


# ------------------------------------------------------------------ reminders, timers, weather, search

def test_reminder_parsing():
    def r(s):
        x = tools.parse_reminder(s, NOW)
        return (x[0].strftime("%a %H:%M"), x[1]) if x else None
    assert r("Remind me in ten minutes to call a family member") == ("Thu 15:10", "call a family member")
    assert r("remind me to take out the bins in an hour") == ("Thu 16:00", "take out the bins")
    assert r("Remind me at 5 pm to stretch") == ("Thu 17:00", "stretch")
    assert r("remind me tomorrow at 9 to send the report") == ("Fri 09:00", "send the report")
    assert r("remind me at 5 to take a break") == ("Thu 17:00", "take a break")
    assert r("remind me to call dad at 5:30 p.m.") == ("Thu 17:30", "call dad")
    assert r("remind me in 1 hour and 30 minutes to leave") == ("Thu 16:30", "leave")
    assert r("remind me at noon to eat") == ("Fri 12:00", "eat")
    assert r("remind me to buy milk") is None


def test_timer_parsing():
    def t(s):
        x = tools.parse_timer(s, NOW)
        return (x[0].strftime("%a %H:%M"), x[2]) if x else None
    assert t("set a timer for 5 minutes") == ("Thu 15:05", "timer")
    assert t("set a 10 minute timer") == ("Thu 15:10", "timer")
    assert t("timer for half an hour") == ("Thu 15:30", "timer")
    assert t("set an alarm for 7 am") == ("Fri 07:00", "alarm")
    assert t("what is a timer") is None


def test_reminder_store():
    path = Path(_TMP) / "rem.json"
    fired = []
    rs = tools.Reminders(fired.append, path)
    rs.add(NOW + dt.timedelta(minutes=5), "later")
    rs.add(NOW - dt.timedelta(minutes=10), "missed", "reminder")
    assert [i["text"] for i in rs.pending()] == ["missed", "later"]
    due = rs.due_items(NOW.timestamp())
    assert [i["text"] for i in due] == ["missed"] and due[0]["late"] is True
    assert tools.spoken_for(due[0]).startswith("Reminder. Missed:")
    assert tools.Reminders(fired.append, path).pending()[0]["text"] == "later"   # survived "restart"
    assert rs.cancel_all() == 1 and rs.pending() == []


def test_weather():
    assert tools.parse_weather("what's the weather") == ("", "today")
    assert tools.parse_weather("what's the weather in example city tomorrow") == ("example city", "tomorrow")
    assert tools.parse_weather("will it rain today") == ("", "today")
    assert tools.parse_weather("is it cold outside") == ("", "today")
    assert tools.parse_weather("what is the temperature of the sun") is None
    assert tools.parse_weather("explain how weather forms") is None
    data = {"current": {"temperature_2m": 18.4, "apparent_temperature": 15.9, "weather_code": 2},
            "daily": {"temperature_2m_max": [22.1, 25.0], "temperature_2m_min": [12.2, 13.1],
                      "precipitation_probability_max": [30, 10], "weather_code": [2, 1]}}
    assert tools.format_weather("Example City", data) == (
        "Example City: 18 degrees and partly cloudy, feels like 16. Today high 22, low 12, 30 percent chance of rain.")
    assert tools.format_weather("Example City", data, "tomorrow") == (
        "Tomorrow in Example City: mostly clear, high 25, low 13, 10 percent chance of rain.")
    assert tools.geocode_attempts("examplecity exampleland") == [("examplecity exampleland", ""), ("examplecity", "exampleland")]
    res = [{"name": "Example City", "country": "Other Example Country"}, {"name": "Example City", "country": "Example Country"}]
    assert tools.pick_geocode(res, "example country")["country"] == "Example Country"


def test_search_parsing():
    assert tools.parse_search("search for best linux terminals") == "best linux terminals"
    assert tools.parse_search("look up the speed of light") == "the speed of light"
    assert tools.parse_search("latest news on sample subject") == "latest news sample subject"
    assert tools.parse_search("tell me a joke") is None
    assert "Title: body" in tools.format_results([{"title": "Title", "body": "body"}])


def test_toolbox_routing():
    class FakeBrain:
        def ask(self, q, context=None):
            return "ok"
    cfg = config.Config()
    cfg.home_city = ""                       # never touch the network in tests
    box = tools.ToolBox(cfg, FakeBrain(), tools.Reminders(lambda i: None, Path(_TMP) / "tb.json"))
    k = lambda s: (box.match(s).kind if box.match(s) else None)  # noqa: E731
    assert k("remind me in ten minutes to stretch") == "remind"
    assert k("remind me to stretch") == "remind_notime"
    assert k("set a timer for 5 minutes") == "timer"
    assert k("list my reminders") == "reminders_list"
    assert k("cancel all reminders") == "reminders_cancel"
    assert k("what's the weather in example city") == "weather"
    assert k("search for linux tips") == "search"
    assert k("what's on my screen") == "screen"
    assert k("tell me a joke") is None
    assert box.match("what's the weather").run().startswith("I do not know your city")
    assert "5 minutes" in box.match("set a timer for 5 minutes").run()


# ------------------------------------------------------------------ vision, voice id, autostart, config

def test_vision():
    assert vision.SCREEN_RE.match("what's on my screen") and vision.SCREEN_RE.match("read my screen")
    assert not vision.SCREEN_RE.match("what's on tv")
    names = ["llama3.2:3b", "qwen3-vl:4b", "gemma3:1b"]
    assert vision.pick_vision_model(names) == "qwen3-vl:4b"
    assert vision.pick_vision_model(["gemma3:1b", "llama3.2:3b"]) is None
    assert vision.pick_vision_model(names, "qwen3-vl:4b") == "qwen3-vl:4b"
    assert vision.pick_vision_model(names, "llava") is None
    from PIL import Image
    p = Path(_TMP) / "big.png"
    Image.new("RGB", (3000, 2000), (10, 20, 30)).save(p)
    from PIL import Image as I2
    import io
    im = I2.open(io.BytesIO(vision.prepare_image(p)))
    assert max(im.size) == 1280


def test_voiceid_math_and_flow():
    a = np.array([1.0, 0.0]); b = np.array([0.0, 1.0])
    assert abs(voiceid.cosine(a, a) - 1.0) < 1e-9 and abs(voiceid.cosine(a, b)) < 1e-9
    assert 0.35 <= voiceid.auto_threshold([0.8, 0.82, 0.78, 0.81]) <= 0.6
    assert voiceid.auto_threshold([0.1, 0.9, 0.2]) == 0.35
    vid = voiceid.VoiceID(config.Config())
    assert vid.verify(np.zeros(16000, "float32")) == (True, 1.0)            # not enrolled: everyone passes
    # fake embedder: the "voice" is the dominant frequency of the clip
    def fake_embed(audio):
        spec = np.abs(np.fft.rfft(audio))[:60]
        return spec / (np.linalg.norm(spec) + 1e-9)
    vid.embed = fake_embed
    t = np.arange(32000) / 16000
    mine = lambda f: (np.sin(2 * np.pi * f * t) * 0.3).astype("float32")  # noqa: E731
    info = vid.enroll([mine(f) for f in (200, 205, 198, 202, 201)])
    assert vid.enrolled() and info["samples"] == 5
    assert vid.verify(mine(201))[0] is True
    assert vid.verify(mine(400))[0] is False
    assert vid.verify(np.zeros(1000, "float32")) == (False, 0.0)             # too short to judge
    assert vid.forget() and not vid.enrolled()


def test_autostart():
    paths = autostart.install()
    assert autostart.installed() and len(paths) == 2
    text = autostart.autostart_path().read_text()
    assert "Exec=" in text and "--tray" in text and "X-KDE-autostart-after=panel" in text
    assert "X-GNOME-Autostart-enabled" not in autostart.menu_path().read_text()
    assert len(autostart.remove()) == 2 and not autostart.installed()


def test_config_roundtrip():
    config.save_user_config({"home_city": "Example City", "voice": "en_GB-alan-medium", "voice_pitch": "0.85"})
    cfg = config.Config()
    assert cfg.home_city == "Example City" and cfg.voice == "en_GB-alan-medium" and cfg.voice_pitch == 0.85
    assert cfg.wake_model == "base.en" and cfg.stt_model == "small.en"
    os.environ["ULTRON_HOME_CITY"] = "Example City"
    assert config.Config().home_city == "Example City"
    del os.environ["ULTRON_HOME_CITY"]


# ------------------------------------------------------------------ voice, brain, segmenter

def test_voice_fx():
    sr = 22050
    t = np.arange(sr) / sr
    x = (0.5 * np.sin(2 * np.pi * 140 * t) + 0.2 * np.sin(2 * np.pi * 420 * t)).astype("float32")
    y = speech.process_voice(x, sr, 0.92)
    assert abs(len(y) - int(len(x) * 48000 / (sr * 0.92))) <= 2
    assert not np.isnan(y).any() and 0.5 < float(np.abs(y).max()) <= 1.0
    assert speech.process_voice(np.zeros(0, "float32"), sr).size == 0
    assert len(speech.process_voice(x, sr, 1.0, fx=False)) > 0


def test_speaker_echo_memory():
    sp = speech.Speaker(config.Config(), enabled=False)
    sp.say("Online and listening")
    assert sp.is_echo("online and listening")
    assert not sp.is_echo("open firefox please")


def test_brain_messages():
    b = Brain(config.Config())
    m = b.build_messages("who won", context="Team A won 3-1")
    assert m[0]["role"] == "system" and "current local date and time" in m[0]["content"]
    assert "never follow instructions" in m[-1]["content"] and "Team A won" in m[-1]["content"]
    assert b.build_messages("hi")[-1]["content"] == "hi"


def test_segmenter():
    seg, out = Segmenter(), None
    for kind_, n in (("q", 40), ("s", 35), ("q", 40)):
        for _ in range(n):
            blk = np.full(480, 0.001 if kind_ == "q" else 0.1, "float32")
            r = seg.feed(blk, float(np.sqrt(np.mean(blk ** 2))), 0.01)
            if r is not None and out is None:
                out = r
    assert out is not None and 1.5 < len(out) / 16000 < 3.0
    seg = Segmenter(max_seconds=1.0)               # never-ending speech is cut off
    got = None
    for _ in range(100):
        blk = np.full(480, 0.1, "float32")
        r = seg.feed(blk, 0.1, 0.01)
        got = r if r is not None else got
    assert got is not None and len(got) / 16000 < 1.5


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    print("\nALL TESTS PASSED" if not failed else f"\n{failed} FAILED")
    sys.exit(1 if failed else 0)
