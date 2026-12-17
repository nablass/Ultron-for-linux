#!/usr/bin/env bash
# Installs Ultron for Linux (design target: Kubuntu / Ubuntu 26.04, Wayland).
# Optional parts (voice, tray, search, voice ID) are installed one by one so one failure never
# blocks the rest.
set -euo pipefail
cd "$(dirname "$0")"

MODEL="${ULTRON_LLM_MODEL:-llama3.2:3b}"
VOICE="${ULTRON_VOICE:-en_US-ryan-high}"
FALLBACK_VOICE="en_GB-alan-medium"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/ultron"
say()  { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
ask()  { local a; read -r -p "$1 " a || a=""; a="${a:-$2}"; [[ "$a" =~ ^[Yy] ]]; }

if [ "$(id -u)" -eq 0 ]; then
  echo "Run this as your normal user, not root. It uses sudo only where needed." >&2
  exit 1
fi

say "Installing system packages (asks for your password)"
sudo apt-get update
sudo apt-get install -y libportaudio2 espeak-ng curl
for p in alsa-utils playerctl brightnessctl pulseaudio-utils wireplumber libnotify-bin \
         tesseract-ocr libxcb-cursor0 libegl1 libgl1; do
  sudo apt-get install -y "$p" || warn "optional package '$p' could not be installed"
done
command -v spectacle >/dev/null 2>&1 || sudo apt-get install -y spectacle \
  || sudo apt-get install -y kde-spectacle || warn "Spectacle not installed: screen reading will not work"

if ! id -nG "$USER" | tr ' ' '\n' | grep -qx video; then
  say "Adding you to the 'video' group so brightness control works"
  sudo usermod -aG video "$USER" || warn "could not add you to the video group"
  echo "(Log out and back in once for this to take effect.)"
fi

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv (Python manager)"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

say "Creating a Python 3.12 environment"
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e .
for extra in voice tray search voiceid; do
  say "Installing optional part: $extra"
  uv pip install --python .venv/bin/python -e ".[$extra]" || warn "optional part '$extra' failed; Ultron still works without it"
done

say "Downloading the voice: $VOICE"
mkdir -p "$DATA/voices"
if ! .venv/bin/python -m piper.download_voices --data-dir "$DATA/voices" "$VOICE"; then
  warn "could not get $VOICE, trying $FALLBACK_VOICE"
  if .venv/bin/python -m piper.download_voices --data-dir "$DATA/voices" "$FALLBACK_VOICE"; then
    .venv/bin/ultron --set voice "$FALLBACK_VOICE"
  else
    warn "no Piper voice available: Ultron will use the basic espeak-ng voice"
  fi
fi

say "Downloading the voice-ID model (about 26 MB)"
.venv/bin/python -c "from ultron.voiceid import VoiceID; from ultron.config import Config; VoiceID(Config()).ensure_model()" \
  || warn "voice-ID model not downloaded; 'ultron --enroll-voice' will retry"

if ! command -v ollama >/dev/null 2>&1; then
  if ask "Ollama (local AI runner) is not installed. Install it with the official script? [Y/n]" Y; then
    curl -fsSL https://ollama.com/install.sh | sh
  else
    warn "Skipping Ollama. Ultron will have no brain until you install it."
  fi
fi
if command -v ollama >/dev/null 2>&1; then
  say "Waiting for the Ollama service"
  for _ in $(seq 1 20); do
    curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
    sleep 1
  done
  say "Downloading chat model: $MODEL"
  ollama pull "$MODEL" || warn "Could not download $MODEL. Run 'ollama pull $MODEL' later."
  if ask "Also download a vision model for reading your screen (about 3 GB)? [y/N]" N; then
    ollama pull qwen3-vl:4b || warn "vision model download failed (screen reading falls back to OCR)"
  fi
fi

say "Downloading speech-recognition models"
.venv/bin/python - <<'PY'
from faster_whisper import WhisperModel
from ultron.config import Config
c = Config()
for name in dict.fromkeys([c.wake_model, c.stt_model]):
    WhisperModel(name, device="cpu", compute_type="int8")
    print("speech model ready:", name)
PY

read -r -p "Your city for weather (e.g. Example City; press Enter to skip): " city || city=""
if [[ -n "${city//[[:space:]]/}" ]]; then
  .venv/bin/ultron --set home_city "$city"
fi

if ask "Start Ultron automatically at login with a tray icon? [Y/n]" Y; then
  .venv/bin/ultron --install-autostart
fi

say "Done. Next steps (in this order):"
echo "  .venv/bin/ultron --doctor        check everything"
echo "  .venv/bin/ultron --mic-test      check the microphone"
echo "  .venv/bin/ultron --voice-test    hear the new voice"
echo "  .venv/bin/ultron --train-wake    teach it how your mic hears 'Ultron' (1 minute)"
echo "  .venv/bin/ultron --enroll-voice  optional: only obey your voice"
echo "  .venv/bin/ultron --tray          run with tray icon and orb"
