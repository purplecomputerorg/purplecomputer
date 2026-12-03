"""Guards on how fast Time Travel history stays, run small with roomy limits so only a real regression fails.
The same measurements at full size, as a table: `just python scripts/bench_history.py`."""

import pathlib

import pytest

from purplecomputer import timeline
from purplecomputer.timeline import HISTORY_BUDGET, KEY_HISTORY_BUDGET, RoomTimeline, tidy
from scripts import bench_history as bench

MB = bench.MB


@pytest.fixture
def h(monkeypatch, tmp_path):
    monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(tmp_path))
    monkeypatch.setattr(timeline, "time", timeline.time)      # History swaps these two; this puts them back after
    return bench.History(tmp_path / "timeline")


def test_the_budgets_still_hold_months_of_play(h):
    """If a step grows or compresses worse, the budgets in timeline.py need another look."""
    rows = bench.sizes(h, hours=0.25)
    for pattern in bench.PATTERNS:
        assert rows[f"{pattern}: times smaller compressed"] > 4, rows
    assert rows["extreme: MB per hour"] < 8 and rows["normal: MB per hour"] < 1.5, rows
    hours = lambda budget: budget / MB / rows["normal: MB per hour compressed"]
    assert hours(HISTORY_BUDGET) > 150 and hours(KEY_HISTORY_BUDGET) > 20, rows


def test_opening_a_room_does_not_slow_down_with_history(h):
    rows = bench.opening(h, big_mb=2, small_mb=0.3, files=60)
    small, many = rows["open a room, newest day 0.3 MB (ms)"], rows["open a room with 60 older days (ms)"]
    assert many < small * 4 + 20, rows
    assert rows["open a room, newest day 2 MB (ms)"] < 250, rows
    assert rows["show one step of a 2 MB day, slowest (ms)"] < 100, rows
    assert rows["first reach into a compressed 2 MB day (ms)"] < 500, rows


def test_tidying_and_packing_stay_cheap(h):
    rows = bench.tidying(h, big_mb=2, small_mb=0.3, files=20)
    assert rows["tidy with nothing to do (ms)"] < 50, rows
    assert rows["compress a 2 MB day (ms)"] < 2000, rows
    assert rows["that pack (MB)"] < rows["a Key slot (MB)"] / 2, rows


def test_tidy_with_nothing_to_do_reads_no_file(h, monkeypatch):
    h.play("art", "normal", seconds=120)
    h.days_of("blocks", h.newest("art").read_bytes(), 10)
    tidy(10**12)
    read = []
    monkeypatch.setattr(pathlib.Path, "read_bytes", lambda self: read.append(self) or b"")
    assert tidy(10**12) is False and read == []


def test_frames_keep_coming_while_tidy_compresses_on_one_cpu(h):
    rows = bench.frames(h, big_mb=2, days=6, count=60, one_cpu=True)
    alone, busy = (rows[f"frame {what} on one CPU, 99th percentile (ms)"] for what in ("alone", "while tidy compresses"))
    assert busy < max(alone * 10, 100), rows


def test_a_long_hold_never_stalls_on_a_day(h):
    rows = bench.hold(h, days=20, minutes=3)
    assert rows["hold back through 20 days: stops"] <= 2 * 21, rows
    assert rows["hold back through 20 days: slowest stop (ms)"] < 250, rows
    assert rows["open Time Travel (ms)"] < 250, rows


def test_the_bench_leaves_the_timeline_where_it_found_it(h):
    bench.tidying(h, big_mb=0.2, small_mb=0.1, files=3)
    assert RoomTimeline("small").tip() and timeline.timeline_dir() == h.dir
