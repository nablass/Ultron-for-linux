"""Start Ultron at login (KDE/XDG autostart) and add an application-menu entry."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import List


def _cfg_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def autostart_path() -> Path:
    return _cfg_home() / "autostart" / "ultron.desktop"


def menu_path() -> Path:
    return _data_home() / "applications" / "ultron.desktop"


def _q(path: str) -> str:
    return f'"{path}"' if " " in path else path


def desktop_text(python: str, autostart: bool) -> str:
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Ultron",
        "Comment=Local voice assistant",
        f"Exec={_q(python)} -m ultron.app --tray",
        "Icon=audio-input-microphone",
        "Terminal=false",
        "Categories=Utility;AudioVideo;",
    ]
    if autostart:
        lines += ["X-GNOME-Autostart-enabled=true", "X-KDE-autostart-after=panel"]
    return "\n".join(lines) + "\n"


def install() -> List[Path]:
    out = []
    for path, auto in ((autostart_path(), True), (menu_path(), False)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(desktop_text(sys.executable, auto), encoding="utf-8")
        out.append(path)
    return out


def remove() -> List[Path]:
    gone = []
    for path in (autostart_path(), menu_path()):
        try:
            path.unlink()
            gone.append(path)
        except OSError:
            pass
    return gone


def installed() -> bool:
    return autostart_path().exists()
