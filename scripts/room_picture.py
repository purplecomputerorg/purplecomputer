#!/usr/bin/env python3
"""The pictures of starter rooms on Studio's home and New Rooms pages, drawn by Purple itself.

    just room-picture            # draw them again, after a starter or how rooms draw changed
    just room-picture --check    # fail if a starter no longer looks like its picture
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
from purplecomputer.rooms.family_room import SIZE  # noqa: E402

ASSETS = ROOT / "studio" / "src" / "assets"
WIDTH = 840                             # pixels across a picture, 16 by 10
# Each starter's keys to press first, and the part of the room to show: left, top, and width in room units.
PICTURES = {
    "explore": ("", (93.75, 32.875, 105)),
    "memory": ("qesjf", (39, 34.75, 92)),
    "story": (" ", (24, 0, 192)),
}
SEED = "import random\nrandom.seed(1)\n"  # the same shuffle every time


async def _settled(room):
    while room._busy or room._pending is not None or not room.scene:
        if room.fault:
            raise SystemExit(f"{room.room.name} stopped: {room.fault}")
        await asyncio.sleep(0.02)


async def _picture(app, name: str):
    """The starter as Purple draws it: a stamp of its scene, so --check needs no pixels, and its picture."""
    keys, (x, y, w) = PICTURES[name]
    app.open_family_room(name)
    room = app.top
    await _settled(room)
    for key in keys:
        room._send({"ev": "key", "key": "space" if key == " " else key, "char": key})
        await _settled(room)
    stamp = hashlib.sha256(json.dumps([room.scene, x, y, w, WIDTH]).encode()).hexdigest()
    k = WIDTH / w
    whole = room._render(room.scene, (round(SIZE[0] * k), round(SIZE[1] * k)))
    room.close()
    return stamp, whole.subsurface((round(x * k), round(y * k), WIDTH, WIDTH * 10 // 16))


async def _pictures(tmp: Path) -> dict:
    settings.SETTINGS_FILE = tmp / "settings.json"
    os.environ["PURPLE_ROOMS_DIR"] = str(tmp / "kept")
    for path in (make_pack(tmp / "packs" / PACK_ID) / "content" / "rooms").glob("*.py"):
        path.write_text(SEED + path.read_text())
    packs = content.ContentManager(packs_dir=tmp / "packs")
    packs.load_all()
    content._content = packs
    app = make_app()
    return {name: await _picture(app, name) for name in PICTURES}


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        pictures = run(_pictures(Path(tmp)))
    for name, (stamp, picture) in pictures.items():
        path = ASSETS / f"{name}-room.png"
        kept = path.with_suffix(".sha256")
        if "--check" not in sys.argv:
            pygame.image.save(picture, str(path))
            kept.write_text(stamp + "\n")
            print(f"wrote {path.relative_to(ROOT)}")
        elif not kept.exists() or kept.read_text().strip() != stamp:
            raise SystemExit(f"The {name} starter changed, so Studio's picture of it is old: run `just room-picture`.")


if __name__ == "__main__":
    main()
