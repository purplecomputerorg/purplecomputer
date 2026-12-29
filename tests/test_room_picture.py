"""Studio's New Rooms card shows a picture of the Explore starter room; it has to be drawn again when Explore changes."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_new_rooms_card_shows_explore_as_it_is_now():
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "room_picture.py"), "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
