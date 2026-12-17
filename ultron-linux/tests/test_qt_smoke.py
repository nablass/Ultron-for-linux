"""Run this ON YOUR MACHINE (needs PySide6; no display needed):
    QT_QPA_PLATFORM=offscreen .venv/bin/python tests/test_qt_smoke.py
Draws the orb in every state and the tray icons, and checks nothing crashes.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("SKIP: PySide6 is not installed")
    sys.exit(0)

from ultron import ui  # noqa: E402

app = QApplication([])
orb = ui.OrbWidget(lambda: None, lambda: None)
for state in ui.STATE_COLORS:
    orb.set_state(state)
    orb.set_level(0.7)
    orb.add_transcript("you", "open firefox")
    orb.add_transcript("ultron", "Opening firefox.")
    pm = orb.grab()
    assert not pm.isNull() and pm.width() == 280, state
    assert not ui.make_icon(ui.STATE_COLORS[state]).isNull(), state
print("PASS qt smoke: orb and icons drew in all", len(ui.STATE_COLORS), "states")
