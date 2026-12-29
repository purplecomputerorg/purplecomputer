#!/usr/bin/env python3
"""The picture on Studio's New Rooms card: a corner of the Explore starter room, drawn by Purple itself.

    just room-picture            # draw it again, after Explore or how rooms draw changed
    just room-picture --check    # fail if Explore no longer looks like the picture
"""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402

from example_rooms import PACK_ID, make_pack  # noqa: E402
from purplecomputer import content, settings  # noqa: E402
from purplecomputer.harness import make_app, run  # noqa: E402
from purplecomputer.roomkit import purple  # noqa: E402
from purplecomputer.rooms.family_room import SIZE  # noqa: E402

PICTURE = ROOT / "studio" / "src" / "assets" / "explore-room.png"
STAMP = PICTURE.with_suffix(".sha256")   # the scene the picture was drawn from, so --check needs no pixels
SCALE = 8                                # pixels a room unit: a square is 70 pixels
CORNER = (10, 2.5, 12, 7.5)              # squares from the left and top, across and down: the card's 16 by 10


async def _scene(tmp: Path):
    """Explore's first screen as Purple draws it: the scene's stamp, and its picture."""
    settings.SETTINGS_FILE = tmp / "settings.json"
    os.environ["PURPLE_ROOMS_DIR"] = str(tmp / "kept")
    make_pack(tmp / "packs" / PACK_ID)
    packs = content.ContentManager(packs_dir=tmp / "packs")
    packs.load_all()
    content._content = packs
    app = make_app()
    app.open_family_room("explore")
    room = app.top
    while not room.scene:
        await asyncio.sleep(0.02)
    stamp = hashlib.sha256(json.dumps([room.scene, CORNER, SCALE]).encode()).hexdigest()
    picture = room._render(room.scene, (SIZE[0] * SCALE, SIZE[1] * SCALE))
    room.close()
    return stamp, picture


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        stamp, picture = run(_scene(Path(tmp)))
    if "--check" in sys.argv:
        if STAMP.read_text().strip() != stamp:
            raise SystemExit("Explore changed, so the picture of it on Studio's New Rooms card is old: run `just room-picture`.")
        return
    left = (SIZE[0] - purple.W * purple.CELL) / 2
    x, y, w, h = (round(v * purple.CELL * SCALE) for v in CORNER)
    pygame.image.save(picture.subsurface((round(left * SCALE) + x, purple.TOP * SCALE + y, w, h)), str(PICTURE))
    STAMP.write_text(stamp + "\n")
    print(f"wrote {PICTURE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
