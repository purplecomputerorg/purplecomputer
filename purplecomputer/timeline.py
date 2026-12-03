"""Time Travel timeline: each room's history, one append-only file per day, which doubles as persistence.

A room's state is a flat JSON dict (str keys). A step is one NDJSON line: a full
snapshot {"s": {...}} or a delta {"d": {changed}, "r": [removed]} against the step
before, stamped with the wall-clock second it was taken ("t"). A {"k": tag} line
tags the step before it (a save's digest, so Time Travel can show which moments
were saved). A snapshot is written once the deltas since the last one outweigh it,
which bounds replay cost without a big picture's copies filling the file.

timeline/<room>/<counter>-<date>.jsonl is one day, and starts with a snapshot. The
counter orders the files, since these laptops' clocks can't be trusted; the date is
a label. Replaying the newest file from its last snapshot is how a room is restored
after a restart. tidy() gzips finished days and, over budget, drops the oldest.

Lines are kept as written and parsed only when replayed. One that doesn't parse
(power loss mid-append) is skipped, and the next append starts on a fresh line.
In dev mode (PURPLE_DEV_MODE=1) the timeline is RAM-only unless PURPLE_TIMELINE_DIR
points somewhere. Design: docs/plans/time-travel-history.md
"""

import gzip
import json
import math
import os
import re
import shutil
import threading
import time
import zlib
from datetime import date, datetime
from pathlib import Path

SESSION_GAP_S = 20 * 60           # a pause this long ends a play session
HISTORY_BUDGET = 32_000_000       # finished days an installed laptop keeps, every kid and room together (bytes on disk)
KEY_HISTORY_BUDGET = 4_000_000    # a live Key rewrites its whole folder on every save
_GONE = object()
_DAY_FILE = re.compile(r"(\d+)-(\d{4}-\d{2}-\d{2})\.jsonl(\.gz)?")
_STAMP = re.compile(rb',"t":(\d+)\}$')
_SNAPSHOT = b'{"s":{'
_WRITTEN_HERE = (_SNAPSHOT, b'{"d":{')


def state_dir(name: str, env: str) -> Path | None:
    """~/.config/purple/<name>, the `env` override, or None for RAM-only (dev mode without an override)."""
    override = os.environ.get(env)
    if override:
        return Path(override)
    if os.environ.get("PURPLE_DEV_MODE") == "1":
        return None
    from .settings import kid_path
    return kid_path(Path.home() / ".config" / "purple" / name)


def timeline_dir() -> Path | None:
    return state_dir("timeline", "PURPLE_TIMELINE_DIR")


def timeline_dirs() -> list:
    """Every kid's timeline folder."""
    override = os.environ.get("PURPLE_TIMELINE_DIR")
    if override:
        return [Path(override)]
    if os.environ.get("PURPLE_DEV_MODE") == "1":
        return []
    root = Path.home() / ".config" / "purple"
    return [root / "timeline", *sorted(root.glob("kids/*/timeline"))]


def day_files(folder: Path | None) -> list:
    """A room's day files, oldest first by counter. A compressed day wins over a plain copy of itself."""
    found = {}
    try:
        names = os.listdir(folder) if folder else []
    except OSError:
        names = []
    for name in names:
        m = _DAY_FILE.fullmatch(name)
        if m and (m[3] or int(m[1]) not in found):
            found[int(m[1])] = folder / name
    return [found[n] for n in sorted(found)]


def _counter(path: Path) -> int:
    return int(_DAY_FILE.fullmatch(path.name)[1])


def _day_of(t: float) -> str:
    return date.fromtimestamp(t).isoformat()


def _noon(path: Path | None) -> float | None:
    """Noon of the day a file is named for."""
    try:
        return datetime.fromisoformat(_DAY_FILE.fullmatch(path.name)[2]).timestamp() + 12 * 3600
    except (AttributeError, TypeError, ValueError):
        return None


def _read(path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        if path.suffix == ".gz":
            raise
        path = path.with_name(path.name + ".gz")    # tidy compressed it since the folder was listed
        data = path.read_bytes()
    return gzip.decompress(data) if path.suffix == ".gz" else data


def _loads(raw: bytes):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _line(step: dict) -> bytes:
    body = {"s": step["s"]} if "s" in step else {"d": step.get("d", {}), "r": step.get("r", [])}
    if isinstance(step.get("t"), (int, float)):
        body["t"] = round(step["t"])
    return json.dumps(body, separators=(",", ":")).encode()


def _is_step(step) -> bool:
    if not isinstance(step, dict):
        return False
    if "s" in step:
        return isinstance(step["s"], dict)
    return ("d" in step or "r" in step) and isinstance(step.get("d", {}), dict) and isinstance(step.get("r", []), list)


def _parse(data: bytes) -> tuple:
    """(lines, times, tags) of the steps in a file's bytes, from its first snapshot on."""
    lines, times, tags = [], [], []
    for raw in data.split(b"\n"):
        if not raw:
            continue
        if raw.startswith(b'{"k"'):
            tag = _loads(raw)
            if lines and isinstance(tag, dict) and isinstance(tag.get("k"), str) and tag["k"] not in tags[-1]:
                tags[-1].append(tag["k"])
            continue
        stamp = _STAMP.search(raw)
        if stamp and raw.startswith(_WRITTEN_HERE):
            t = int(stamp[1])
        else:                       # not as this code writes them (an older build, or damage): read it in full
            step = _loads(raw)
            if not _is_step(step):
                continue
            raw = _line(step)
            stamp = _STAMP.search(raw)
            t = int(stamp[1]) if stamp else None
        if lines or raw.startswith(_SNAPSHOT):
            lines.append(raw)
            times.append(t)
            tags.append([])
    return lines, times, tags


def _apply(state: dict, step) -> dict:
    if not _is_step(step):
        return state                # a line that looked whole but isn't
    if "s" in step:
        return dict(step["s"])
    state.update(step.get("d", {}))
    for key in step.get("r", []):
        state.pop(key, None)
    return state


class RoomTimeline:
    """A day of one room's steps: the newest, which play appends to, or an older one (`path`) to look at."""

    def __init__(self, room: str, path: Path | None = None):
        self._room = room
        self._live = path is None
        self._file = path
        self._lines: list = []      # each step as written
        self._times: list = []
        self._tags: list = []
        self._tip: dict | None = None  # state after the last step
        self._loaded = False
        self._snap_bytes = self._since_snap = 0  # size of the last snapshot line, and of the deltas after it
        self._appendable = False    # _file is the room's newest and plain
        self._torn = False          # the file may end mid-line, or lack a step this has in memory

    def _folder(self) -> Path | None:
        base = timeline_dir()
        return base / self._room if base else None

    def load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._live:
            self._take(self._file)
            return
        self._file, folder = None, self._folder()
        if folder is None:
            return
        migrate(folder)
        files = day_files(folder)
        for path in reversed(files):
            if self._take(path):
                self._file = path
                self._appendable = path == files[-1] and path.suffix != ".gz"
                break

    def _take(self, path: Path) -> bool:
        try:
            data = _read(path)
        except (OSError, EOFError, zlib.error):
            return False
        self._lines, self._times, self._tags = _parse(data)
        if not self._lines:
            return False
        for line in self._lines:
            self._count(line)
        self._tip = self.state_at(len(self._lines) - 1)
        self._torn = not data.endswith(b"\n")
        return True

    def __len__(self) -> int:
        self.load()
        return len(self._lines)

    def tip(self) -> dict | None:
        self.load()
        return dict(self._tip) if self._tip is not None else None

    def times(self) -> list:
        """When each step was taken (epoch seconds), None for steps from before stamping."""
        self.load()
        return self._times

    def tags(self) -> list:
        self.load()
        return self._tags

    def day(self) -> float | None:
        """Noon of the day this file is named for, None without a file."""
        self.load()
        return _noon(self._file)

    def _at(self) -> float:
        return _counter(self._file) if self._file else math.inf

    def beside(self, day: "RoomTimeline", delta: int) -> "RoomTimeline | None":
        """The nearest day with steps before (-1) or after (+1) `day`. The newest is this timeline itself."""
        self.load()
        files = [p for p in day_files(self._folder()) if (_counter(p) - day._at()) * delta > 0 and _counter(p) < self._at()]
        for path in files if delta > 0 else reversed(files):
            other = RoomTimeline(self._room, path)
            if len(other):
                return other
        return self if delta > 0 and day is not self else None

    def days_around(self, day: "RoomTimeline") -> tuple:
        """When the days before and after `day` were, read off their file names."""
        self.load()
        others = [p for p in day_files(self._folder()) if _counter(p) < self._at()]
        after = [_noon(p) for p in others if _counter(p) > day._at()] + ([] if day is self else [self.day()])
        return [_noon(p) for p in others if _counter(p) < day._at()], after

    def mark(self, tag: str) -> None:
        """Tag the newest step."""
        self.load()
        if not self._lines:
            return
        self._open_day(None)
        if not self._lines:         # the step is in a day that can't be added to: carry it into a new one
            self._push({"s": dict(self._tip), "t": time.time()})
        if tag not in self._tags[-1]:
            self._tags[-1].append(tag)
            self._append(json.dumps({"k": tag}, separators=(",", ":")).encode())

    def state_at(self, index: int) -> dict:
        """Replay to the state after step `index` (from the nearest snapshot)."""
        self.load()
        start = index
        while start > 0 and not self._lines[start].startswith(_SNAPSHOT):
            start -= 1
        state = {}
        for line in self._lines[max(start, 0):index + 1]:
            state = _apply(state, _loads(line))
        return state

    def record(self, state: dict) -> bool:
        """Append `state` as a new step if it differs from the tip."""
        self.load()
        if self._tip is not None and state == self._tip:
            return False
        now = time.time()
        self._open_day(_day_of(now))
        tip = self._tip or {}
        changed = {k for k in state.keys() | tip.keys() if state.get(k, _GONE) != tip.get(k, _GONE)}
        whole = not self._lines or self._torn or self._since_snap >= self._snap_bytes
        self._tip = dict(state)
        self._push({"s": dict(state), "t": now} if whole else
                   {"d": {k: state[k] for k in changed if k in state}, "r": [k for k in changed if k not in state], "t": now})
        return True

    def _open_day(self, day: str | None) -> None:
        """Point appends at the room's newest file: a new one when that isn't `day`'s (None: any day's) or can't be added to."""
        folder = self._folder()
        if folder is None or (self._appendable and day in (None, _DAY_FILE.fullmatch(self._file.name)[2])):
            return
        counter = max((_counter(p) for p in day_files(folder)), default=0) + 1
        self._file = folder / f"{counter:04d}-{day or _day_of(time.time())}.jsonl"
        self._lines, self._times, self._tags = [], [], []
        self._snap_bytes = self._since_snap = 0
        self._appendable, self._torn = True, False

    def _count(self, line: bytes) -> None:
        if line.startswith(_SNAPSHOT):
            self._snap_bytes, self._since_snap = len(line), 0
        else:
            self._since_snap += len(line)

    def _push(self, step: dict) -> None:
        line = _line(step)
        self._count(line)
        self._lines.append(line)
        self._times.append(round(step["t"]))
        self._tags.append([])
        self._append(line)

    def _append(self, line: bytes) -> None:
        if self._file is None:
            return
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            with open(self._file, "ab") as f:
                f.write((b"\n" if self._torn else b"") + line + b"\n")
            self._torn = False
        except OSError:
            self._torn = True


# ------------------------------------------------------------------ the single file a room's history used to be

def _split_days(lines: list, times: list, tags: list, fallback: str) -> tuple:
    """([(day, file bytes)], last state): the steps grouped by the day they were taken, each group opening on a snapshot."""
    days, state, current = [], {}, None
    for line, t, marks in zip(lines, times, tags):
        step = _loads(line)
        state = _apply(state, step)
        day = _day_of(t) if t is not None else None
        if not days or (day and current and day != current):
            days.append([day, []])
            line = _line({"s": state, "t": t})
        current = day or current
        days[-1][0] = days[-1][0] or day
        days[-1][1] += [line] + [json.dumps({"k": k}, separators=(",", ":")).encode() for k in marks]
    return [(day or fallback, b"".join(row + b"\n" for row in rows)) for day, rows in days], state


def migrate(folder: Path) -> None:
    """Turn <room>.jsonl beside `folder` into day files inside it. Run again after an interruption, it finishes the job."""
    old = folder.with_name(folder.name + ".jsonl")
    if not old.is_file():
        return
    try:
        days, tip = _split_days(*_parse(old.read_bytes()), _day_of(old.stat().st_mtime))
        if not days:
            old.rename(old.with_name(old.name + ".unread"))
            return
        existing = day_files(folder)
        newest = next((tl for p in reversed(existing) if len(tl := RoomTimeline(folder.name, p))), None)
        if newest is None or newest.tip() != tip:       # else an earlier run got as far as the day files
            tmp = folder.with_name(folder.name + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            first = max((_counter(p) for p in existing), default=0) + 1
            for i, (day, data) in enumerate(days):
                (tmp / f"{first + i:04d}-{day}.jsonl").write_bytes(data)
            if folder.exists():                         # an older build wrote the single file again: its days go on the end
                for path in sorted(tmp.iterdir()):
                    path.rename(folder / path.name)
                tmp.rmdir()
            else:
                tmp.rename(folder)
        old.unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ keeping history small

def _try(action, *args):
    try:
        return action(*args)
    except OSError:
        return None


def _compress(path: Path) -> Path:
    if path.suffix == ".gz":
        return path
    packed, tmp = path.with_name(path.name + ".gz"), path.with_name(path.name + ".gz.tmp")
    try:
        tmp.write_bytes(gzip.compress(path.read_bytes(), 6, mtime=0))
        tmp.replace(packed)
    except OSError:
        return path
    _try(path.unlink)
    return packed


def tidy(budget: int) -> bool:
    """Compress every finished day, then drop the oldest days of the biggest history until they all fit `budget`.
    A room's newest file is never touched, so this can run while the kid plays. True when anything changed."""
    histories, changed = [], False
    for base in timeline_dirs():
        for folder in sorted(p for p in _try(lambda: list(base.iterdir())) or [] if p.is_dir() and p.suffix != ".tmp"):
            files = day_files(folder)
            for name in _try(os.listdir, folder) or []:
                twin = folder / (name + ".gz")
                if name.endswith(".gz.tmp") or (_DAY_FILE.fullmatch(name) and twin in files):
                    _try((folder / name).unlink)        # half a compression, or the plain copy of a finished one
                    changed = True
            finished = [_compress(p) for p in files[:-1]]
            changed = changed or finished != files[:-1]
            histories.append([[p, _try(lambda p=p: p.stat().st_size) or 0] for p in finished])
    weigh = lambda history: sum(size for _, size in history)
    while sum(map(weigh, histories)) > budget:
        path, _ = max(histories, key=weigh).pop(0)
        _try(path.unlink)
        changed = True
    return changed


def tidy_in_background(budget: int, done=lambda changed: None) -> threading.Thread:
    def work():
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)   # this thread only: play comes first
        except (OSError, AttributeError):
            pass
        done(tidy(budget))
    thread = threading.Thread(target=work, daemon=True, name="timeline-tidy")
    thread.start()
    return thread
