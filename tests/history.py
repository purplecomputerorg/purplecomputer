"""Helpers for the Time Travel history tests: a second, plain reading of the day files to check the real one against."""

import gzip
import json
from datetime import datetime

from purplecomputer.timeline import RoomTimeline
from scripts.bench_history import Painter  # noqa: F401

NOW = datetime(2026, 10, 13, 15, 0).timestamp()
DAY = 86400


def names(h, room="art") -> list:
    folder = h.dir / room
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def read(path) -> bytes:
    data = path.read_bytes()
    return gzip.decompress(data) if path.suffix == ".gz" else data


def replay(h, room="art") -> list:
    """Every step's state across all of a room's day files, oldest first, by parsing every line in full."""
    states = []
    for path in sorted((h.dir / room).iterdir(), key=lambda p: int(p.name.split("-")[0])):
        state, started = {}, False
        for raw in read(path).split(b"\n"):
            try:
                step = json.loads(raw)
            except ValueError:
                continue
            if "s" in step:
                state, started = dict(step["s"]), True
            elif started and ("d" in step or "r" in step):
                state = {k: v for k, v in {**state, **step.get("d", {})}.items() if k not in step.get("r", [])}
            else:
                continue
            states.append(dict(state))
    return states


def walk(h, room="art") -> list:
    """Every step's state as Time Travel reaches it: the newest day, then each one before it."""
    live = RoomTimeline(room)
    day, days = live, []
    while day is not None:
        days.append([day.state_at(i) for i in range(len(day))])
        day = live.beside(day, -1)
    return [state for states in reversed(days) for state in states]


def play(tl, h, steps, gap=1.0, pad=0):
    """Record `steps` more steps `gap` seconds apart, each a state that differs from the last."""
    start = (tl.tip() or {}).get("n", -1) + 1
    for n in range(start, start + steps):
        tl.record({"n": n, **{f"c:{i},0": ["x", "#fff", None, 1] for i in range(pad)}})
        h.now += gap
    return tl
