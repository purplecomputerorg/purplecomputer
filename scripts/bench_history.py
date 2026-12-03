#!/usr/bin/env python3
"""How big Time Travel history gets and how long its work takes, measured through the real code.

    just python scripts/bench_history.py                    # the whole table (a few minutes)
    just python scripts/bench_history.py --only opening     # one part: see PARTS
    just python scripts/bench_history.py --json now.json    # and save it
    just python scripts/bench_history.py --compare old.json # and show what moved since

Run it after changing the step format, the budgets or anything in purplecomputer/timeline.py, and on
the slowest laptop to hand. tests/test_history_speed.py runs the same functions small, as a guard.
What the numbers decided: docs/plans/time-travel-history.md
"""

import argparse
import asyncio
import gzip
import importlib.util
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _k, _v in {"PURPLE_NO_EVDEV": "1", "PURPLE_DEV_MODE": "1", "PURPLE_NO_AUDIO": "1", "SDL_VIDEODRIVER": "dummy",
               "SDL_AUDIODRIVER": "dummy"}.items():
    os.environ.setdefault(_k, _v)

from purplecomputer import timeline  # noqa: E402
from purplecomputer.timeline import KEY_HISTORY_BUDGET, RoomTimeline, day_files, tidy  # noqa: E402

MB = 1_000_000
DAY = 86400
START = 1_792_000_000        # a fixed afternoon, so every run names its files the same
# cells a step, seconds between steps, seconds a burst of play lasts, seconds of rest after it
PATTERNS = {"extreme": (30, 1.0, 40, 6),     # held-key strokes nearly nonstop
            "normal": (6, 1.0, 15, 15),      # dabs and short strokes, half the time resting
            "light": (2, 1.5, 8, 40)}        # a few keys, long looks


class Painter:
    """Art-like play: a brush wandering a 70 by 30 grid, the state shaped like art_room's."""

    def __init__(self, seed=1):
        self.rnd, self.grid, self.at = random.Random(seed), {}, (35, 15)
        self.palette = ["#%06x" % self.rnd.randrange(1 << 24) for _ in range(12)]

    def stroke(self, cells: int) -> dict:
        x, y = self.at
        for _ in range(cells):
            dx, dy = self.rnd.choice([(1, 0), (1, 0), (-1, 0), (0, 1), (0, -1)])
            x, y = (x + dx) % 70, (y + dy) % 30
            self.grid[(x, y)] = [self.rnd.choice(" abcdefgh"), self.rnd.choice(self.palette), self.rnd.choice(self.palette), 1]
        self.at = (x, y)
        if self.rnd.random() < 0.002:
            self.grid.clear()
        return {**{f"c:{a},{b}": v for (a, b), v in self.grid.items()},
                "cursor": [x, y], "paint": True, "color": self.palette[0], "ink": None, "grid": [70, 30]}


class History:
    """A scratch timeline folder with its own clock, as the tests' `history` fixture gives."""

    def __init__(self, folder: Path, now: float = START):
        self.dir, self.now = Path(folder), now
        os.environ["PURPLE_TIMELINE_DIR"] = str(self.dir)
        timeline.time = SimpleNamespace(time=lambda: self.now)

    def play(self, room: str, pattern: str, seconds: float = 0, until_bytes: int = 0, seed: int = 1) -> RoomTimeline:
        """Play in `room` for `seconds` of its clock, or until its newest file is `until_bytes`."""
        cells, gap, burst, rest = PATTERNS[pattern]
        tl, painter, rnd, end = RoomTimeline(room), Painter(seed), random.Random(seed), self.now + seconds
        size = lambda: tl._file.stat().st_size if tl._file and tl._file.exists() else 0
        while self.now < end or size() < until_bytes:
            stop = self.now + rnd.uniform(0.5, 1.5) * burst
            while self.now < stop:
                tl.record(painter.stroke(max(1, round(rnd.uniform(0.5, 1.5) * cells))))
                self.now += gap
            self.now += rnd.uniform(0.5, 1.5) * rest
        return tl

    def newest(self, room: str) -> Path:
        return day_files(self.dir / room)[-1]

    def days_of(self, room: str, data: bytes, count: int) -> None:
        """`count` finished days holding `data`, one a day up to yesterday, then today's (also `data`)."""
        folder = self.dir / room
        folder.mkdir(parents=True, exist_ok=True)
        for n in range(1, count + 2):
            day = timeline._day_of(self.now - (count + 1 - n) * DAY)
            (folder / f"{n:04d}-{day}.jsonl").write_bytes(data)


def ms(fn, repeat=5) -> float:
    """The quickest of `repeat` runs, in milliseconds."""
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - start)
    return best * 1000


def timed(fn) -> tuple:
    """(wall ms, CPU ms of this process) for one run."""
    wall, cpu = time.perf_counter(), time.process_time()
    fn()
    return (time.perf_counter() - wall) * 1000, (time.process_time() - cpu) * 1000


def open_room(room: str) -> dict:
    return RoomTimeline(room).tip()


def sizes(h: History, hours: float = 2.0) -> dict:
    """How much a kind of play writes, and how well it compresses."""
    out = {}
    for pattern in PATTERNS:
        h.now = START
        tl = h.play(pattern, pattern, seconds=hours * 3600)
        data = h.newest(pattern).read_bytes()
        packed = len(gzip.compress(data, 6))
        out |= {f"{pattern}: MB per hour": len(data) / hours / MB, f"{pattern}: MB per hour compressed": packed / hours / MB,
                f"{pattern}: times smaller compressed": len(data) / packed, f"{pattern}: steps per hour": len(tl) / hours}
    return out


def opening(h: History, big_mb: float = 10, small_mb: float = 1, files: int = 90) -> dict:
    """Opening a room, stepping through a day, and reaching into a compressed one."""
    out = {}
    for label, size in (("small", small_mb), ("big", big_mb)):
        h.now = START
        h.play(label, "extreme", until_bytes=int(size * MB))
        out[f"open a room, newest day {size:g} MB (ms)"] = ms(lambda: open_room(label))
    day = h.newest("small").read_bytes()
    h.days_of("many", day, files)
    out[f"open a room with {files} older days (ms)"] = ms(lambda: open_room("many"))
    big = RoomTimeline("big")
    out[f"read a {big_mb:g} MB day's steps for Time Travel (ms)"] = ms(lambda: len(RoomTimeline("big")))
    picks = random.Random(1).sample(range(len(big)), min(200, len(big)))
    each = [ms(lambda i=i: big.state_at(i), repeat=1) for i in picks]
    out[f"show one step of a {big_mb:g} MB day, typical (ms)"] = statistics.median(each)
    out[f"show one step of a {big_mb:g} MB day, slowest (ms)"] = max(each)
    for label, size in (("small", small_mb), ("big", big_mb)):
        packed = timeline._compress(Path(shutil.copy(h.newest(label), h.dir / f"reach-{label}.jsonl")))
        out[f"first reach into a compressed {size:g} MB day (ms)"] = ms(
            lambda: (tl := RoomTimeline(label, packed)).state_at(len(tl) - 1))
    return out


def tidying(h: History, big_mb: float = 10, small_mb: float = 1, files: int = 90) -> dict:
    """Compressing days, a whole tidy pass, migrating an old file, and packing a Key."""
    out = {}
    for label, size in (("small", small_mb), ("big", big_mb)):
        if not (h.dir / label).is_dir():
            h.now = START
            h.play(label, "extreme", until_bytes=int(size * MB))
        copy = Path(shutil.copy(h.newest(label), h.dir / f"squeeze-{label}.jsonl"))
        wall, cpu = timed(lambda: timeline._compress(copy))
        out |= {f"compress a {size:g} MB day (ms)": wall, f"compress a {size:g} MB day, CPU (ms)": cpu}
    day = h.newest("small").read_bytes()
    with tempfile.TemporaryDirectory() as scratch:
        inner = History(scratch, h.now)
        inner.days_of("art", day, files)
        out[f"tidy {files} finished {small_mb:g} MB days (ms)"] = timed(lambda: tidy(10**12))[0]
        out["tidy with nothing to do (ms)"] = ms(lambda: tidy(10**12))
        old = inner.dir / "old.jsonl"
        old.write_bytes(day * 2)
        out[f"migrate a {len(day) * 2 / MB:.1f} MB single-file history (ms)"] = timed(lambda: timeline.migrate(inner.dir / "old"))[0]
        tidy(KEY_HISTORY_BUDGET)
        (inner.dir / "art" / "9999-2026-10-13.jsonl").write_bytes(h.newest("big").read_bytes())
        spec = importlib.util.spec_from_file_location("key_save", ROOT / "scripts" / "purple-key-save.py")
        key_save = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(key_save)
        packed = []
        out["pack a Key at its budget plus a big day in play (ms)"] = timed(lambda: packed.append(key_save.pack(scratch)))[0]
        out["that pack (MB)"] = len(packed[0]) / MB
        out["a Key slot (MB)"] = key_save.SLOT_BYTES / MB
    History(h.dir, h.now)
    return out


def _frames(app, count: int, until=lambda: True) -> list:
    """Paint, record a step and draw, `count` times (and on until `until`): each frame's milliseconds."""
    art, rnd, took = app.rooms["art"], random.Random(3), []
    while len(took) < count or not until():
        start = time.perf_counter()
        art.paint_at(rnd.randrange(70), rnd.randrange(30), rnd.choice("asdfjkl"))
        app.timeline_capture_now("art")
        app._draw()
        took.append((time.perf_counter() - start) * 1000)
        time.sleep(max(0.0, 1 / 60 - took[-1] / 1000))        # play leaves the CPU idle between frames; so does this
        if len(took) > count * 20:
            break
    return took


def frames(h: History, big_mb: float = 10, days: int = 6, count: int = 150, one_cpu: bool = False) -> dict:
    """How long frames take while tidy compresses big days behind play, next to how long they take alone."""
    from purplecomputer.harness import make_app
    if not (h.dir / "big").is_dir():
        h.play("big", "extreme", until_bytes=int(big_mb * MB))
    day = h.newest("big").read_bytes()
    out, allowed = {}, os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
    if one_cpu and allowed:
        os.sched_setaffinity(0, {min(allowed)})

    async def scenario():
        with tempfile.TemporaryDirectory() as scratch:
            inner = History(scratch, h.now)
            inner.days_of("bulk", day, days)
            app = make_app()
            app.action_switch_room("art")
            _frames(app, 20)                                    # warm the caches
            alone = _frames(app, count)
            done = []
            worker = timeline.tidy_in_background(10**12, done.append)
            busy = _frames(app, count, until=lambda: bool(done))
            worker.join()
            where = " on one CPU" if one_cpu else ""
            for label, took in (("alone", alone), ("while tidy compresses", busy)):
                took.sort()
                out[f"frame {label}{where}, typical (ms)"] = statistics.median(took)
                out[f"frame {label}{where}, 99th percentile (ms)"] = took[int(len(took) * 0.99) - 1]
                out[f"frame {label}{where}, slowest (ms)"] = took[-1]
    try:
        asyncio.run(scenario())
    finally:
        if one_cpu and allowed:
            os.sched_setaffinity(0, allowed)
        History(h.dir, h.now)
    return out


def hold(h: History, days: int = 90, minutes: float = 20) -> dict:
    """Holding the left arrow in Time Travel from now back through `days` days of play."""
    from purplecomputer.harness import make_app
    out = {}

    async def scenario():
        with tempfile.TemporaryDirectory() as scratch:
            inner = History(scratch, h.now)
            inner.now -= DAY
            inner.play("day", "normal", seconds=minutes * 60)
            inner.now = h.now
            inner.days_of("art", inner.newest("day").read_bytes(), days)
            app = make_app()
            app.action_switch_room("art")
            app._keyboard_state_machine.all_held_arrows = lambda: {"left"}
            ticks = []
            start = time.perf_counter()
            app._start_time_travel()
            out["open Time Travel (ms)"] = (time.perf_counter() - start) * 1000
            app._press_time_travel("left")
            while app._time_travel["before"] or app._time_travel["index"]:
                held = app._time_travel["hold"]
                held["since"], held["wait"], held["last"] = time.monotonic() - 60, 0, time.monotonic() - 1
                start = time.perf_counter()
                app._scrub_tick()
                app._draw()
                ticks.append((time.perf_counter() - start) * 1000)
            out.update({f"hold back through {days} days: stops": len(ticks),
                        f"hold back through {days} days: work, all told (ms)": sum(ticks),
                        f"hold back through {days} days: slowest stop (ms)": max(ticks)})
            app._cancel_time_travel()
    try:
        asyncio.run(scenario())
    finally:
        History(h.dir, h.now)
    return out


def throttled(quota: str = "25%") -> dict:
    """The one-CPU frame test again in a process held to `quota` of a CPU, standing in for a slow laptop."""
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "-p", f"CPUQuota={quota}", sys.executable, __file__, "--only", "frames-one-cpu", "--json", "-"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        rows = json.loads(result.stdout[result.stdout.index("{"):])
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        print(f"(no CPU quota run: {type(e).__name__})", file=sys.stderr)
        return {}
    return {name.replace("on one CPU", f"on {quota} of one CPU"): value for name, value in rows.items()}


PARTS = {"sizes": sizes, "opening": opening, "tidying": tidying, "hold": hold, "frames": frames,
         "frames-one-cpu": lambda h: frames(h, one_cpu=True), "throttled": lambda h: throttled()}


def show(rows: dict, before: dict | None = None) -> None:
    width = max(map(len, rows))
    for name, value in rows.items():
        was = before.get(name) if before else None
        moved = f"   was {was:10.2f}  ({(value - was) / was:+.0%})" if was else ""
        print(f"{name:<{width}}  {value:10.2f}{moved}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--only", action="append", choices=list(PARTS), help="just these parts (repeat for more)")
    parser.add_argument("--json", metavar="FILE", help="save the numbers ('-' prints them as JSON and nothing else)")
    parser.add_argument("--compare", metavar="FILE", help="show each number next to an earlier --json run's")
    args = parser.parse_args()
    rows = {}
    with tempfile.TemporaryDirectory() as scratch:
        h = History(scratch)
        for part in args.only or PARTS:
            rows |= PARTS[part](h)
    if args.json == "-":
        print(json.dumps(rows))
        return
    show(rows, json.loads(Path(args.compare).read_text()) if args.compare else None)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
