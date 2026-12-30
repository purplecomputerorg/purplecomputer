"""Studio shows pictures of starter rooms; they have to be drawn again when a starter changes."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_studio_shows_the_starter_rooms_as_they_are_now():
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "room_picture.py"), "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
