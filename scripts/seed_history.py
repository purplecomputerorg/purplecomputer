#!/usr/bin/env python3
"""Three months of made-up Time Travel history, typed through the real rooms, so there are days to travel
through in dev mode, which otherwise keeps history in RAM.

    just seed-history            # into ~/.purple-dev-history, unless it already holds history (test-vm-setup's `run`)
    just seed-history --fresh    # throw away what's there first
    PURPLE_TIMELINE_DIR=~/.purple-dev-history just run-dev      # play with it (`run` does this)

Today is left empty: it is whatever gets played next.
"""

import argparse
import os
import random
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from purplecomputer import timeline  # noqa: E402
from purplecomputer.harness import make_app, press, run  # noqa: E402
from purplecomputer.rooms import ROOM_NAMES  # noqa: E402

DAY = 86400
DAYS_AGO = (88, 87, 71, 60, 59, 58, 44, 31, 30, 22, 15, 9, 8, 5, 3, 2, 1)   # runs of days, lone days and long gaps
WORDS = "cat dog sun moon tree fish bird star cake rain purple".split()
# What gets typed in a room: a word, then one of the keys. Rooms not named here get MOVES.
MOVES = (WORDS, ["right", "right", "down", "left", "up"])
TYPED = {"play": (["2+3", "10-4", "3*4", "cat", "dog", "red+blue", "7+7"], ["enter"]),
         "write": (WORDS, ["space", "space", "space", "enter"])}


async def play(app, clock, room: str, rnd) -> None:
    """One session in `room`, a step a key, the clock moving a kid's pace."""
    words, keys = TYPED.get(room, MOVES)
    for _ in range(rnd.randrange(6, 25)):
        for key in [*rnd.choice(words), rnd.choice(keys)]:
            await press(app, key)
            clock.now += rnd.uniform(0.5, 3)
            app.timeline_capture_now(room)


async def seed(seed: int) -> dict:
    """Play every day in DAYS_AGO, most rooms each day, in sessions far enough apart to be Time Travel's big moments."""
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    morning = lambda ago: midnight - ago * DAY + rnd.uniform(9, 12) * 3600
    rnd = random.Random(seed)
    clock = SimpleNamespace(now=morning(DAYS_AGO[0]))
    timeline.time = SimpleNamespace(time=lambda: clock.now)
    app = make_app()
    app._rooms_off = set()       # here only: a room a parent turned off gets its history too, for when it's turned on
    for ago in DAYS_AGO:
        for room in ROOM_NAMES:
            if rnd.random() < 0.25:
                continue
            clock.now = morning(ago)     # before going in: a room's first step is taken as it opens
            app.action_switch_room(room)
            if rnd.random() < 0.3:
                app.rooms[room].clear()
            for _ in range(rnd.randrange(1, 4)):
                await play(app, clock, room, rnd)
                clock.now += timeline.SESSION_GAP_S + rnd.uniform(5, 60) * 60
    timeline.time = time
    timeline.tidy(10**12)        # finished days compressed, as Purple leaves them outside dev mode
    return {room: len(timeline.day_files(timeline.timeline_dir() / room)) for room in ROOM_NAMES}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--fresh", action="store_true", help="throw away the history already there")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    folder = os.environ.get("PURPLE_TIMELINE_DIR")
    if not folder:
        sys.exit("Set PURPLE_TIMELINE_DIR to the folder the history goes in, and run Purple with the same one.")
    folder = Path(folder)
    if args.fresh:
        shutil.rmtree(folder, ignore_errors=True)
    if any(timeline.day_files(folder / room) for room in ROOM_NAMES):
        print(f"Time Travel history in {folder} kept (--fresh to make it again)")
        return
    days = run(seed(args.seed))
    print(f"Time Travel history in {folder}: " + ", ".join(f"{room} {n} days" for room, n in days.items()))


if __name__ == "__main__":
    main()
