"""Tests for the Time Travel timeline: day files, bad data, the bar's track, and scrubbing in the app.
Compression, the budget and migration: tests/test_timeline_tidy.py. Design: docs/plans/time-travel-history.md"""

import json
import random
import time
from types import SimpleNamespace

import pytest

from purplecomputer import panels
from purplecomputer import timeline as timeline_mod
from purplecomputer.app import JUMP_TAG
from purplecomputer.harness import make_app, press, run, type_text
from purplecomputer.press import ARROWS, CONTROL_KEYS
from purplecomputer.rooms import ROOM_NAMES
from purplecomputer.timeline import RoomTimeline, day_files
from tests.history import DAY, NOW, names, play, replay, walk

TODAY, YESTERDAY = "2026-10-13", "2026-10-12"


def lines(h, name, room="art"):
    return (h.dir / room / name).read_bytes().split(b"\n")[:-1]


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

class TestSteps:
    def test_record_and_tip(self, history):
        tl = RoomTimeline("art")
        assert tl.record({"a": 1}) is True
        assert tl.record({"a": 1, "b": 2}) is True
        assert tl.tip() == {"a": 1, "b": 2}
        assert len(tl) == 2

    def test_unchanged_state_is_not_recorded(self, history):
        tl = RoomTimeline("art")
        tl.record({"a": 1})
        assert tl.record({"a": 1}) is False
        assert len(tl) == 1

    def test_state_at_replays_deltas_and_removals(self, history):
        tl = RoomTimeline("art")
        tl.record({"a": 1, "b": 2})
        tl.record({"a": 5})          # b removed, a changed
        tl.record({"a": 5, "c": 3})  # c added
        assert [tl.state_at(i) for i in range(3)] == [{"a": 1, "b": 2}, {"a": 5}, {"a": 5, "c": 3}]

    def test_state_at_across_snapshot_boundary(self, history):
        tl = RoomTimeline("art")
        big = {f"c:{i}": "x" for i in range(50)}
        for i in range(200):
            tl.record({**big, "n": i})
        snapshots = sum(line.startswith(b'{"s"') for line in lines(history, f"0001-{TODAY}.jsonl"))
        assert 1 < snapshots < 20       # a snapshot once the deltas since the last outweigh it
        for i in range(200):
            assert tl.state_at(i) == {**big, "n": i}
        assert [s["n"] for s in replay(history)] == list(range(200))

    def test_reload_from_disk(self, history):
        tl = RoomTimeline("music")
        tl.record({"a": 1})
        tl.record({"a": 2, "b": [1, 2]})
        fresh = RoomTimeline("music")
        assert fresh.tip() == {"a": 2, "b": [1, 2]}
        assert len(fresh) == 2

    def test_tags_survive_reload(self, history):
        tl = RoomTimeline("art")
        tl.record({"n": 0})
        tl.mark("first")
        tl.mark("first")
        play(tl, history, 3)
        tl.mark("late")
        assert RoomTimeline("art").tags() == [["first"], [], [], ["late"]]

    def test_a_dense_picture_keeps_hours_of_steps(self, history):
        tl = RoomTimeline("art")
        cells = {}
        for i in range(3000):
            cells[f"c:{i % 120},{i // 120 % 30}"] = [" ", None, "#e74c3c" if i % 2 else "#3498db", 1]
            tl.record(dict(cells))
        assert (history.dir / "art" / f"0001-{TODAY}.jsonl").stat().st_size < 2_000_000
        assert len(RoomTimeline("art")) == 3000

    def test_dev_mode_without_override_writes_no_files(self, monkeypatch, tmp_path):
        monkeypatch.delenv("PURPLE_TIMELINE_DIR", raising=False)
        monkeypatch.setenv("PURPLE_DEV_MODE", "1")
        monkeypatch.setenv("HOME", str(tmp_path))
        tl = RoomTimeline("art")
        tl.record({"a": 1})
        tl.record({"a": 2})
        tl.mark("x")
        assert tl.tip() == {"a": 2} and len(tl) == 2
        assert not list(tmp_path.rglob("*.jsonl")) and tl.beside(tl, -1) is None and tl.day() is None

    def test_lines_are_one_snapshot_then_deltas_each_stamped(self, history):
        tl = RoomTimeline("art")
        tl.record({"a": 1})
        tl.record({"b": 2})
        first, second = map(json.loads, lines(history, f"0001-{TODAY}.jsonl"))
        assert first == {"s": {"a": 1}, "t": round(NOW)}
        assert second == {"d": {"b": 2}, "r": ["a"], "t": round(NOW)}

    @pytest.mark.parametrize("value", [',"t":5}', '{"s":{', 'x\n{"s":{}}', "\u2028", '"k"'])
    def test_no_value_confuses_the_reader(self, history, value):
        """A step's time is read off the end of its line and snapshots are found by how a line starts."""
        tl = RoomTimeline("play")
        states = [{"a": value}, {"a": value, value: 1}, {value: [value]}, {"t": 5}, {"a": 1, "t": 5}]
        for state in states:
            tl.record(state)
            history.now += 7
        fresh = RoomTimeline("play")
        assert [fresh.state_at(i) for i in range(len(fresh))] == states
        assert fresh.times() == [round(NOW) + 7 * i for i in range(len(states))]


# ---------------------------------------------------------------------------
# Day files
# ---------------------------------------------------------------------------

class TestDayFiles:
    def test_a_day_is_one_file_that_starts_with_a_snapshot(self, history):
        tl = play(RoomTimeline("art"), history, 5)
        history.now += 3600
        play(tl, history, 5)
        assert names(history) == [f"0001-{TODAY}.jsonl"]
        assert json.loads(lines(history, names(history)[0])[0])["s"] == {"n": 0}

    def test_a_new_day_starts_the_next_file_with_the_whole_state(self, history):
        tl = play(RoomTimeline("art"), history, 5, pad=3)
        history.now += DAY
        play(tl, history, 2, pad=3)
        assert names(history) == [f"0001-{TODAY}.jsonl", "0002-2026-10-14.jsonl"]
        assert json.loads(lines(history, "0002-2026-10-14.jsonl")[0])["s"] == tl.state_at(0)
        assert len(tl) == 2 and tl.tip()["n"] == 6
        assert [s["n"] for s in replay(history)] == list(range(7)) == [s["n"] for s in walk(history)]

    def test_looking_on_a_new_day_creates_nothing(self, history):
        play(RoomTimeline("art"), history, 3)
        history.now += DAY
        tl = RoomTimeline("art")
        assert tl.tip() == {"n": 2} and tl.record({"n": 2}) is False
        assert names(history) == [f"0001-{TODAY}.jsonl"]

    def test_a_restart_the_same_day_carries_on_in_the_same_file(self, history):
        play(RoomTimeline("art"), history, 3, pad=5)
        play(RoomTimeline("art"), history, 3, pad=5)
        assert names(history) == [f"0001-{TODAY}.jsonl"]
        assert sum(line.startswith(b'{"s"') for line in lines(history, names(history)[0])) == 1
        assert [s["n"] for s in replay(history)] == list(range(6))

    def test_play_across_midnight_splits_at_midnight(self, history):
        history.now = NOW + 9 * 3600 - 2          # two seconds before midnight
        tl = play(RoomTimeline("art"), history, 4)
        assert names(history) == [f"0001-{TODAY}.jsonl", "0002-2026-10-14.jsonl"]
        assert [len(lines(history, n)) for n in names(history)] == [2, 2]
        assert [s["n"] for s in walk(history)] == [0, 1, 2, 3] and tl.tip() == {"n": 3}

    def test_a_tag_on_a_new_day_goes_in_the_newest_file(self, history):
        tl = play(RoomTimeline("art"), history, 3)
        history.now += DAY
        RoomTimeline("art").mark("saved")
        assert names(history) == [f"0001-{TODAY}.jsonl"]
        assert RoomTimeline("art").tags()[-1] == ["saved"] and tl.tip() == {"n": 2}

    def test_the_counter_never_reuses_a_number(self, history):
        tl = RoomTimeline("art")
        for _ in range(3):
            play(tl, history, 1)
            history.now += DAY
        for name in names(history)[:2]:
            (history.dir / "art" / name).unlink()
        play(RoomTimeline("art"), history, 1)
        assert [n[:4] for n in names(history)] == ["0003", "0004"]

    def test_stray_files_are_ignored_and_left_alone(self, history):
        folder = history.dir / "art"
        (folder / "sub").mkdir(parents=True)
        for stray in ("notes.txt", "0009.jsonl", "0009-2026-13-99.jsonl", "abc-2026-10-01.jsonl", "0001-2026-10-01.jsonl.bak"):
            (folder / stray).write_text("hello")
        tl = play(RoomTimeline("art"), history, 2)
        assert tl.tip() == {"n": 1} and len(RoomTimeline("art")) == 2
        assert "0010-2026-10-13.jsonl" in names(history)      # above the highest counter there, readable or not
        timeline_mod.tidy(0)
        assert {"sub", "notes.txt", "0009.jsonl", "abc-2026-10-01.jsonl", "0001-2026-10-01.jsonl.bak"} <= set(names(history))

    @pytest.mark.parametrize("content", [b"", b'{"d":{"n":9},"r":[],"t":5}\n', b"\0\0\0", b'{"s":{"n"'])
    def test_an_unusable_newest_file_falls_back_to_the_day_before(self, history, content):
        play(RoomTimeline("art"), history, 3)
        (history.dir / "art" / f"0002-{TODAY}.jsonl").write_bytes(content)
        tl = RoomTimeline("art")
        assert tl.tip() == {"n": 2} and len(tl) == 3
        play(tl, history, 2)
        assert names(history)[-1] == f"0003-{TODAY}.jsonl"
        assert json.loads(lines(history, names(history)[-1])[0])["s"] == {"n": 3}
        assert RoomTimeline("art").tip() == {"n": 4} and [s["n"] for s in walk(history)] == [0, 1, 2, 3, 4]

    def test_a_compressed_newest_file_is_read_but_never_added_to(self, history):
        play(RoomTimeline("art"), history, 3)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        timeline_mod._compress(path)
        tl = RoomTimeline("art")
        assert tl.tip() == {"n": 2}
        tl.mark("saved")
        play(tl, history, 1)
        assert names(history) == [f"0001-{TODAY}.jsonl.gz", f"0002-{TODAY}.jsonl"]
        fresh = RoomTimeline("art")
        assert fresh.tags() == [["saved"], []] and [s["n"] for s in walk(history)] == [0, 1, 2, 2, 3]

    def test_a_plain_copy_beside_a_compressed_day_is_not_read(self, history):
        play(RoomTimeline("art"), history, 3)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        plain = path.read_bytes()
        timeline_mod._compress(path)
        path.write_bytes(plain + b'{"d":{"n":99},"r":[],"t":5}\n')
        assert [p.name for p in day_files(history.dir / "art")] == [f"0001-{TODAY}.jsonl.gz"]
        assert RoomTimeline("art").tip() == {"n": 2}


# ---------------------------------------------------------------------------
# Clocks: these laptops have no network and often a dead clock battery
# ---------------------------------------------------------------------------

class TestClocks:
    def test_a_clock_that_jumps_back_still_writes_the_newest_file(self, history):
        play(RoomTimeline("art"), history, 3)
        history.now = NOW - 4000 * DAY
        tl = play(RoomTimeline("art"), history, 2)
        assert names(history) == [f"0001-{TODAY}.jsonl", "0002-2015-10-31.jsonl"]
        assert [p.name[:4] for p in day_files(history.dir / "art")] == ["0001", "0002"]
        assert RoomTimeline("art").tip() == tl.tip() == {"n": 4}
        assert [s["n"] for s in walk(history)] == list(range(5))

    def test_back_then_forward_again_keeps_the_order_things_were_made_in(self, history):
        for now in (NOW, NOW - 4000 * DAY, NOW + DAY, NOW - 4000 * DAY):
            history.now = now
            play(RoomTimeline("art"), history, 2)
        assert [p.name[:4] for p in day_files(history.dir / "art")] == ["0001", "0002", "0003", "0004"]
        assert [s["n"] for s in walk(history)] == list(range(8))

    def test_the_budget_drops_the_first_made_not_the_earliest_dated(self, history):
        for now in (NOW, NOW - 4000 * DAY, NOW + DAY):
            history.now = now
            play(RoomTimeline("art"), history, 2, pad=30)
        timeline_mod.tidy(1)
        assert [n[:4] for n in names(history)] == ["0003"]      # 2015's file went second, not first
        assert RoomTimeline("art").tip()["n"] == 5

    def test_two_files_for_one_day_both_show(self, history):
        for _ in range(2):
            play(RoomTimeline("art"), history, 2)
            history.now = NOW - 4000 * DAY
            play(RoomTimeline("art"), history, 1)
            history.now = NOW
        assert [n[5:15] for n in names(history)] == [TODAY, "2015-10-31", TODAY, "2015-10-31"]
        assert [s["n"] for s in walk(history)] == list(range(6))

    def test_times_that_go_backwards_inside_a_file_do_not_break_the_bar(self, history):
        tl = RoomTimeline("art")
        for offset in (0, 50, 10, -3000, 20):       # same day, out of order
            history.now = NOW + offset
            play(tl, history, 1)
        runs = panels.sessions(tl.times(), NOW)
        assert runs[0][0] == 0 and runs[-1][1] == 5
        assert panels.landmarks(runs)[-1] == 4
        assert panels.track(tl.times(), 2, [1], NOW, tl.day())

    def test_a_day_dated_in_the_future_gets_a_sane_label(self, history):
        assert panels.day_label(NOW + 400 * DAY, NOW) == "Today"
        assert panels.track([NOW], 0, [], NOW, NOW + 400 * DAY, [NOW - DAY], [])[-1][0] == "Today"


# ---------------------------------------------------------------------------
# Power cuts and bad data
# ---------------------------------------------------------------------------

TORN = [b'{"d": {"a"', b'{"d":{"n":7},"r":[],"t":17', "{\"d\":{\"é".encode()[:-1], b"\0" * 64, b'{"k":', b'{"s":{"n":']


class TestBadData:
    @pytest.mark.parametrize("torn", TORN)
    def test_a_torn_last_line_costs_only_that_step(self, history, torn):
        play(RoomTimeline("art"), history, 3)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        before = path.read_bytes() + torn
        path.write_bytes(before)
        fresh = RoomTimeline("art")
        assert len(fresh) == 3 and fresh.tip() == {"n": 2}
        assert path.read_bytes() == before, "loading never changes a file"

    @pytest.mark.parametrize("torn", TORN)
    def test_steps_recorded_after_a_torn_line_are_all_kept(self, history, torn):
        play(RoomTimeline("art"), history, 3, pad=4)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        path.write_bytes(path.read_bytes() + torn)
        tl = play(RoomTimeline("art"), history, 5, pad=4)
        tl.mark("saved")
        fresh = RoomTimeline("art")
        assert [fresh.state_at(i)["n"] for i in range(len(fresh))] == list(range(8))
        assert fresh.tip() == tl.tip() and fresh.tags()[-1] == ["saved"]
        assert [s["n"] for s in replay(history)] == list(range(8))

    def test_an_append_starts_a_fresh_line_only_when_it_has_to(self, history):
        play(RoomTimeline("art"), history, 2)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        play(RoomTimeline("art"), history, 1)
        assert b"\n\n" not in path.read_bytes()
        path.write_bytes(path.read_bytes()[:-1])        # the last newline never made it
        play(RoomTimeline("art"), history, 1)
        assert b"\n\n" not in path.read_bytes() and len(RoomTimeline("art")) == 4

    def test_a_bad_line_in_the_middle_is_skipped(self, history):
        tl = RoomTimeline("art")
        big = {f"c:{i}": "x" for i in range(30)}
        for n in range(120):
            tl.record({**big, "n": n})
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        rows = path.read_bytes().split(b"\n")
        snaps = [i for i, row in enumerate(rows) if row.startswith(b'{"s"')]
        rows[snaps[1] + 2] = b'{"d":{"n":'
        path.write_bytes(b"\n".join(rows))
        fresh = RoomTimeline("art")
        assert len(fresh) == 119
        ns = [fresh.state_at(i)["n"] for i in range(119)]
        assert ns[:snaps[1] + 2] == list(range(snaps[1] + 2))
        assert ns[snaps[2] - 1:] == list(range(snaps[2], 120)), "exact again from the next snapshot"
        assert fresh.tip() == {**big, "n": 119}

    def test_two_steps_glued_into_one_line_never_reach_the_room(self, history):
        play(RoomTimeline("art"), history, 3)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        path.write_bytes(path.read_bytes() + b'{"d":{"n":{"d":{"n":8},"r":[],"t":9}\n{"d":{"x":1},"r":[],"t":10}\n')
        fresh = RoomTimeline("art")
        assert len(fresh) == 5      # the glued line looks whole until it is replayed
        assert fresh.state_at(3) == {"n": 2} and fresh.tip() == {"n": 2, "x": 1}

    @pytest.mark.parametrize("line", [b"[1,2]", b'"s"', b"7", b'{"s":[1]}', b'{"d":5,"t":3}', b'{"x":1}', b'{"k":7}', b"null"])
    def test_lines_that_parse_but_are_not_steps_are_skipped(self, history, line):
        play(RoomTimeline("art"), history, 2)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        path.write_bytes(path.read_bytes() + line + b"\n")
        tl = play(RoomTimeline("art"), history, 1)
        assert [tl.state_at(i) for i in range(len(tl))] == [{"n": 0}, {"n": 1}, {"n": 2}] and tl.tags() == [[], [], []]

    def test_lines_an_older_build_wrote_still_read(self, history):
        folder = history.dir / "art"
        folder.mkdir(parents=True)
        (folder / f"0001-{TODAY}.jsonl").write_text(
            '{"d": {"lost": 1}}\n{"t": 50, "s": {"a": 1}}\n{"k": "saved"}\n{"r": ["a"], "d": {"b": 2}}\n')
        tl = RoomTimeline("art")
        assert [tl.state_at(i) for i in range(len(tl))] == [{"a": 1}, {"b": 2}]
        assert tl.times() == [50, None] and tl.tags() == [["saved"], []]

    def test_a_failed_append_does_not_stop_play_or_spoil_the_file(self, history, monkeypatch):
        tl = play(RoomTimeline("art"), history, 2, pad=3)
        real, failing = open, [True]

        def flaky(path, mode="r", *a, **kw):
            if "a" in mode and failing[0]:
                raise OSError(28, "No space left on device")
            return real(path, mode, *a, **kw)
        monkeypatch.setattr("builtins.open", flaky)
        play(tl, history, 2, pad=3)
        assert tl.tip()["n"] == 3 and len(tl) == 4
        failing[0] = False
        play(tl, history, 2, pad=3)
        fresh = RoomTimeline("art")
        assert fresh.tip() == tl.tip()
        assert [fresh.state_at(i)["n"] for i in range(len(fresh))] == [0, 1, 4, 5], "the step after a failure is a whole snapshot"

    def test_half_a_write_then_more_writes_still_opens(self, history):
        tl = play(RoomTimeline("art"), history, 2)
        path = history.dir / "art" / f"0001-{TODAY}.jsonl"
        with open(path, "ab") as f:
            f.write(b'{"d":{"n":2},"r"')       # the disk filled part way through a line
        tl._torn = True                          # which the writer saw as an error
        play(tl, history, 2)
        fresh = RoomTimeline("art")
        assert fresh.tip() == {"n": 3} and len(fresh) == 4

    @pytest.mark.parametrize("cut", [0, 5, -10])
    def test_a_damaged_compressed_day_is_skipped_and_its_neighbours_show(self, history, cut):
        tl = RoomTimeline("art")
        for _ in range(3):
            play(tl, history, 2)
            history.now += DAY
        timeline_mod.tidy(10**9)
        middle = history.dir / "art" / names(history)[1]
        before = middle.read_bytes()[:cut] if cut else b"not gzip at all"
        middle.write_bytes(before)
        assert [s["n"] for s in walk(history)] == [0, 1, 4, 5]
        timeline_mod.tidy(10**9)
        assert middle.read_bytes() == before, "only the budget ever deletes a day"


# ---------------------------------------------------------------------------
# Opening a room
# ---------------------------------------------------------------------------

class TestOpening:
    def _days(self, history, days=5):
        tl = RoomTimeline("art")
        for _ in range(days):
            play(tl, history, 40, pad=20)
            history.now += DAY
        return tl

    def test_only_the_newest_file_is_read(self, history, monkeypatch):
        tl = self._days(history)
        for name in names(history)[:-1]:
            (history.dir / "art" / name).write_bytes(b"unreadable")
        read, seen = timeline_mod._read, []
        monkeypatch.setattr(timeline_mod, "_read", lambda path: (seen.append(path.name), read(path))[1])
        assert RoomTimeline("art").tip() == tl.tip()
        assert seen == [names(history)[-1]]

    def test_only_the_lines_after_the_last_snapshot_are_parsed(self, history, monkeypatch):
        tl = self._days(history, days=1)
        rows = lines(history, names(history)[0])
        last = max(i for i, row in enumerate(rows) if row.startswith(b'{"s"'))
        assert 0 < last < len(rows) - 1
        loads, parsed = timeline_mod._loads, []
        monkeypatch.setattr(timeline_mod, "_loads", lambda raw: (parsed.append(raw), loads(raw))[1])
        assert RoomTimeline("art").tip() == tl.tip()
        assert len(parsed) == len(rows) - last

    def test_a_room_untouched_for_months_still_opens(self, history):
        play(RoomTimeline("blocks"), history, 3)
        tl = RoomTimeline("art")
        for _ in range(100):
            history.now += DAY
            play(tl, history, 3, pad=40)
        timeline_mod.tidy(2000)
        assert RoomTimeline("blocks").tip() == {"n": 2} and names(history, "blocks") == [f"0001-{TODAY}.jsonl"]
        assert len(names(history)) < 100 and RoomTimeline("art").tip() == tl.tip()


# ---------------------------------------------------------------------------
# Time Travel bar track
# ---------------------------------------------------------------------------

class TestTimeTravelTrack:
    def test_a_long_pause_ends_a_session_but_not_the_days_stretch(self):
        times = [NOW - 3600, NOW - 3590, NOW - 60, NOW - 50, NOW - 40]
        assert panels.sessions(times, NOW) == [[0, 2, "Today"], [2, 5, "Today"]]
        assert [run[0] for run in panels.track(times, 4, [], NOW)] == ["Today"]

    def test_a_new_day_starts_a_new_stretch(self):
        assert [run[0] for run in panels.track([NOW - DAY, NOW - 10], 1, [], NOW)] == ["Yesterday", "Today"]
        assert [run[0] for run in panels.track([NOW - 10], 0, [], NOW, NOW, [NOW - DAY])] == ["Yesterday", "Today"]

    def test_unstamped_steps_are_one_old_stretch(self):
        assert [run[0] for run in panels.track([None, None, NOW], 2, [], NOW)] == ["Earlier", "Today"]

    def test_the_knob_and_stars_sit_along_their_stretch(self):
        [(label, weight, knob, stars)] = panels.track([NOW - 9 + i for i in range(5)], 1, [0, 4, 2], NOW, NOW)
        assert (label, weight, knob, stars) == ("Today", 2, 0.25, [0, 1, 0.5])
        assert panels.track([NOW], 0, [0], NOW, NOW) == [["Today", 2, 0.5, [0.5]]]

    def test_today_is_twice_as_wide_and_other_days_do_not_change_with_their_size(self):
        runs = panels.track([NOW] * 500, 3, [], NOW, NOW, [NOW - 2 * DAY, NOW - DAY])
        assert [(label, weight) for label, weight, *_ in runs] == [("2 days ago", 1), ("Yesterday", 1), ("Today", 2)]
        assert [knob for *_, knob, _ in runs] == [None, None, 3 / 499]

    def test_days_that_read_the_same_share_a_stretch_and_the_knob_moves_through_it(self):
        weeks = [NOW - (15 + i) * DAY for i in range(4, -1, -1)]      # five days, all "2 weeks ago"
        knobs = []
        for i in range(5):
            runs = panels.track([weeks[i]] * 3, 1, [], NOW, weeks[i], weeks[:i], weeks[i + 1:] + [NOW])
            assert [run[0] for run in runs] == ["2 weeks ago", "Today"] and runs[0][1] == 1 + 2.321928094887362
            knobs.append(runs[0][2])
        assert knobs == sorted(knobs) and len(set(knobs)) == 5 and 0 < knobs[0] and knobs[-1] < 1

    @pytest.mark.parametrize("days", [1, 2, panels.MAX_STRETCHES, 90])
    def test_any_number_of_days_is_at_most_the_cap_with_the_oldest_merged(self, days):
        before = [NOW - i * DAY for i in range(days - 1, 0, -1)]
        runs = panels.track([NOW], 0, [0], NOW, NOW, before)
        assert len(runs) <= panels.MAX_STRETCHES and runs[-1][0] == "Today" and runs[-1][2] == 0.5
        assert sum(knob is not None for _, _, knob, _ in runs) == 1
        if days == 90:
            assert runs[0][0] == "Earlier"
            oldest = panels.track([before[0]], 0, [], NOW, before[0], [], before[1:] + [NOW])
            assert oldest[0][0] == "Earlier" and oldest[0][2] is not None

    def test_time_ago_words(self):
        assert panels.time_ago(NOW - 20, NOW) == "Just now"
        assert panels.time_ago(NOW - 60, NOW) == "1 minute ago"
        assert panels.time_ago(NOW - 5 * 3600, NOW) == "5 hours ago"
        assert panels.time_ago(NOW - 3 * DAY, NOW) == "3 days ago"
        assert panels.time_ago(NOW - 20 * DAY, NOW) == "2 weeks ago"
        assert panels.time_ago(NOW - 100 * DAY, NOW) == "3 months ago"
        assert panels.time_ago(None, NOW) == "Earlier"

    def test_landmarks_are_each_session_end_extras_and_the_oldest_days_start(self):
        runs = panels.sessions([NOW - DAY] * 40 + [NOW - 30] * 6, NOW)
        assert panels.landmarks(runs, [17]) == [0, 17, 39, 45]
        assert panels.landmarks(runs, [17], start=False) == [17, 39, 45]
        assert panels.landmarks(runs, [0], start=False) == [0, 39, 45]

    @pytest.mark.parametrize("size", [(640, 400), (1024, 600), (1920, 1080)])
    def test_draws_any_history(self, size):
        async def scenario():
            app = make_app(size=size)
            cases = [(0, [NOW], [], [], []), (3, [None] * 5 + [NOW - DAY * 2, NOW - 100, NOW], [], [], []),
                     (1, [NOW - 30 * DAY] * 3, [NOW - 40 * DAY], [NOW - i * DAY for i in range(90)], [1, 2])]
            for index, times, day, before, saved in cases:
                runs = panels.track(times, index, saved, NOW, day and day[0], before, [NOW] if day else [])
                bar = panels.TimeTravelBar(SimpleNamespace(_lit_arrow=None, time_travel_position=lambda: (index, times, saved),
                                                           time_travel_track=lambda: (runs, bool(before), bool(day)),
                                                           time_travel_fast=lambda: bool(saved)))
                bar.draw(app.g, app._viewport_rect())
        run(scenario())


def test_art_state_round_trip():
    async def scenario():
        app = make_app()
        app.action_switch_room("art")
        art = app.rooms["art"]
        art.paint_at(3, 2, "f")
        art.paint_at(4, 2, "c")
        art.type_char("h")
        state = art.timeline_state()
        grid_before = dict(art._grid)
        painted_before = set(art._painted_positions)
        art.clear()
        assert not art._grid
        art.restore_timeline_state(state)
        assert art._grid == grid_before
        assert art._painted_positions == painted_before
        assert art.timeline_state() == state
    run(scenario())


def test_music_state_round_trip_and_reset():
    async def scenario():
        app = make_app()
        app.action_switch_room("music")
        music = app.rooms["music"]
        music.next_color("A")
        music.next_color("A")
        music.next_color("5")
        music.instrument_index = 2
        music.letters_mode = True
        state = music.timeline_state()
        music.clear()
        assert music.timeline_state() != state
        music.restore_timeline_state(state)
        assert music.timeline_state() == state
        assert music.instrument_index == 2
        assert music.letters_mode is True
    run(scenario())


def test_play_entries_replay_and_clear_records_steps(monkeypatch, tmp_path):
    monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(tmp_path))

    async def scenario():
        app = make_app(room="play")
        play = app.rooms["play"]
        await type_text(app, "2 + 2", enter=True)
        await type_text(app, "3 + 3", enter=True)
        tl = app._timelines["play"]
        state = tl.tip()
        assert sorted(state.values()) == ["2 + 2", "3 + 3"]
        steps_before_clear = len(tl)
        app._start_fresh("play")
        assert play.timeline_state() == {}
        assert tl.tip() == {}
        assert len(tl) > steps_before_clear
        play.restore_timeline_state(state)
        assert play.timeline_state() == state
        assert play.history
    run(scenario())


def test_room_state_survives_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(tmp_path))

    async def first_boot():
        app = make_app()
        app.action_switch_room("art")
        app.rooms["art"].paint_at(7, 4, "f")
        app.timeline_capture_now("art")
        return dict(app.rooms["art"]._grid)

    async def second_boot():
        app = make_app()
        app.action_switch_room("art")
        return dict(app.rooms["art"]._grid)
    painted = run(first_boot())
    assert painted
    assert run(second_boot()) == painted


# ---------------------------------------------------------------------------
# Time Travel in the app
# ---------------------------------------------------------------------------

def _two_paints(app):
    app.action_switch_room("art")
    art, tl = app.rooms["art"], app._timelines["art"]
    art.paint_at(1, 1, "f")
    app.timeline_capture_now("art")
    art.paint_at(2, 1, "c")
    app.timeline_capture_now("art")
    return art, tl


def test_scrub_previews_and_escape_restores(history):
    async def scenario():
        app = make_app()
        art, tl = _two_paints(app)
        total = len(tl)
        assert total >= 3  # baseline + two paints
        app._start_time_travel()
        assert app._time_travel is not None
        app._step_time_travel(-1)
        assert (2, 1) not in art._grid  # previewing the earlier step
        app._step_time_travel(-1)
        app._cancel_time_travel()
        assert app._time_travel is None
        assert (2, 1) in art._grid  # tip restored
        assert len(tl) == total  # cancel adds nothing
    run(scenario())


def test_time_travel_keeps_the_room_full_size(history):
    async def scenario():
        app = make_app()
        _two_paints(app)
        vp = app._viewport_rect()
        app._start_time_travel()
        assert app.content_rect(vp) == vp
        app._draw()
    run(scenario())


@pytest.mark.parametrize("room", ["art", "blocks", "music"])
def test_time_travel_keeps_the_room_in_place(history, monkeypatch, room):
    async def scenario():
        app = make_app()
        app.action_switch_room(room)
        r = app.rooms[room]
        grids = []
        if room == "music":
            draw_grid = r._draw_grid
            monkeypatch.setattr(r, "_draw_grid", lambda g, rect, **kw: (grids.append(rect.copy()), draw_grid(g, rect, **kw)))
        where = lambda: grids[-1] if grids else r._origin
        app._draw()
        before = where()
        app._start_time_travel()
        app._draw()
        assert where() == before
    run(scenario())


def test_scrub_land_appends_instead_of_truncating(history):
    async def scenario():
        app = make_app()
        art, tl = _two_paints(app)
        total = len(tl)
        app._start_time_travel()
        app._step_time_travel(-1)
        app._land_time_travel()
        assert app._time_travel is None
        assert len(tl) == total + 1  # landed state appended, nothing lost
        assert (2, 1) not in art._grid
        assert tl.state_at(total - 1) != tl.tip()  # old tip still reachable
    run(scenario())


def test_the_moment_before_a_clear_is_a_landmark(history):
    async def scenario():
        app = make_app()
        art, tl = _two_paints(app)
        before = len(tl) - 1
        app._start_fresh("art")
        app._start_time_travel()
        assert before in app._time_travel["landmarks"]
        app._cancel_time_travel()
    run(scenario())


def test_typing_keeps_the_moment_and_carries_on(history):
    async def scenario():
        app = make_app()
        art, tl = _two_paints(app)
        left_at = len(tl) - 1
        app._start_time_travel()
        app._step_time_travel(-1)
        shown = dict(art._grid)
        await press(app, "a")
        assert app._time_travel is None
        assert (2, 1) not in art._grid                    # still the earlier picture,
        assert art._grid != shown                         # with the key's paint on it
        assert JUMP_TAG in tl.tags()[left_at + 1]          # where they left from is a landmark
    run(scenario())


# --- across days --------------------------------------------------------------

def _cell(n):
    return {f"c:{n % 70},{n // 70}": ["x", "#ffffff", "#e74c3c", 1], "grid": [70, 30]}


def _past(history, days, gap=3.0, room="art"):
    """A history of one-cell pictures numbered from 0: `days` lists each day's sessions (steps in each),
    oldest first and ending today. Returns the number of the last picture of every session."""
    tl, n, ends = RoomTimeline(room), 0, []
    for back, sittings in zip(range(len(days) - 1, -1, -1), days):
        history.now = NOW - back * DAY - 6 * 3600
        for steps in sittings:
            for _ in range(steps):
                tl.record(_cell(n))
                n += 1
                history.now += gap
            ends.append(n - 1)
            history.now += 2 * timeline_mod.SESSION_GAP_S
    history.now = NOW
    return ends


def _shown(app, room="art"):
    [(x, y)] = app.rooms[room]._grid
    return x + 70 * y


def _travel(history, days, **kw):
    ends = _past(history, days, **kw)
    app = make_app()
    app.action_switch_room("art")
    app._start_time_travel()      # which records the room as it opened: the last picture again, one step on
    return app, ends


def _held(app, monkeypatch, arrows):
    monkeypatch.setattr(app._keyboard_state_machine, "all_held_arrows", lambda: set(arrows))


def _tick_after(app, seconds):
    """Run one scrub tick with any rest already over and `seconds` passed since the last tick."""
    hold, now = app._time_travel["hold"], time.monotonic()
    hold["wait"], hold["last"] = min(hold["wait"], now), now - seconds
    app._scrub_tick()


def _hold(app, monkeypatch, direction, ticks, seconds=1.0, big=True):
    """Press and hold an arrow (with Shift unless `big` is off) for `ticks` ticks with every rest already over:
    the picture after each."""
    _held(app, monkeypatch, {direction})
    app._press_time_travel(direction, big)
    seen = [_shown(app)]
    for _ in range(ticks):
        _tick_after(app, seconds)
        seen.append(_shown(app))
    return seen


def test_taps_walk_every_step_through_every_day_and_back(history):
    async def scenario():
        app, _ = _travel(history, [[3], [2, 2], [4]])
        back = [_shown(app)]
        for _ in range(14):
            app._step_time_travel(-1)
            back.append(_shown(app))
        assert back == [10, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0, 0, 0, 0], "left at the very first step stays there"
        assert [s[f"c:{n},0"] for n, s in enumerate(walk(history)[:11])]      # the same states a plain replay gives
        forward = []
        for _ in range(13):
            app._step_time_travel(1)
            forward.append(_shown(app))
        assert forward == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 10, 10], "right at now stays there"
        assert app._time_travel["day"] is app._timelines["art"]
        app._cancel_time_travel()
    run(scenario())


def test_looking_back_changes_nothing_on_disk(history):
    async def scenario():
        app, _ = _travel(history, [[3], [3], [3]])
        folder = history.dir / "art"
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        for _ in range(12):
            app._step_time_travel(-1)
        app._draw()
        app._cancel_time_travel()
        assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
        assert _shown(app) == 8
    run(scenario())


def test_only_the_newest_day_and_the_one_on_show_are_held(history, monkeypatch):
    async def scenario():
        app, _ = _travel(history, [[2]] * 12)
        held = []
        take = RoomTimeline._take
        monkeypatch.setattr(RoomTimeline, "_take", lambda self, path: (held.append(self), take(self, path))[1])
        for _ in range(30):
            app._step_time_travel(-1)
        import gc
        import weakref
        refs = [weakref.ref(tl) for tl in held]
        del held[:]
        gc.collect()
        assert sum(ref() is not None for ref in refs) <= 2
    run(scenario())


@pytest.mark.parametrize("key", ["enter", "a"])
def test_keeping_an_old_days_moment_adds_it_to_today(history, key):
    async def scenario():
        app, _ = _travel(history, [[3], [3]])
        tl = app._timelines["art"]
        for _ in range(5):
            app._step_time_travel(-1)
        assert _shown(app) == 1 and app._time_travel["day"] is not tl
        old = {p.name: p.read_bytes() for p in (history.dir / "art").iterdir() if YESTERDAY in p.name}
        await press(app, key)
        assert app._time_travel is None and JUMP_TAG in tl.tags()[-1]
        assert "c:1,0" in tl.tip() and "c:5,0" not in tl.tip()
        assert "c:5,0" in tl.state_at(len(tl) - 2), "what was there is one step back"
        assert {p.name: p.read_bytes() for p in (history.dir / "art").iterdir() if YESTERDAY in p.name} == old
        assert RoomTimeline("art").tip() == tl.tip()
    run(scenario())


def test_escape_from_an_old_day_puts_now_back(history):
    async def scenario():
        app, _ = _travel(history, [[3], [3]])
        tl = app._timelines["art"]
        total = len(tl)
        for _ in range(6):
            app._step_time_travel(-1)
        await press(app, "escape")
        assert app._time_travel is None and _shown(app) == 5 and len(tl) == total
    run(scenario())


def test_a_day_that_vanishes_or_is_compressed_mid_travel_is_walked_past(history):
    async def scenario():
        app, _ = _travel(history, [[2], [2], [2], [2]])
        folder = history.dir / "art"
        app._step_time_travel(-1)
        app._step_time_travel(-1)
        files = day_files(folder)
        timeline_mod._compress(files[2])          # tidy got to yesterday's file
        files[1].unlink()                         # and the budget took the day before
        seen = []
        for _ in range(6):
            app._step_time_travel(-1)
            seen.append(_shown(app))
        assert seen == [5, 4, 1, 0, 0, 0]
        app._cancel_time_travel()
    run(scenario())


def test_stars_show_in_old_days_only_for_saves_still_kept(history):
    from purplecomputer import saves

    async def scenario(monkeypatch_dir):
        _past(history, [[3], [2]])
        app = make_app()
        app.action_switch_room("art")
        app.save_room()
        app._start_time_travel()
        assert app.time_travel_position()[2] == [len(app._timelines["art"]) - 1]
        app._cancel_time_travel()
        history.now += DAY
        app.rooms["art"].paint_at(9, 9, "f")
        app.timeline_capture_now("art")
        app._start_time_travel()
        assert app.time_travel_position()[2] == []
        app._step_time_travel(-1)
        index, times, saved = app.time_travel_position()
        assert saved == [index] == [len(times) - 1], "yesterday's save has its star in yesterday's file"
        runs, older, newer = app.time_travel_track()
        assert [bool(stars) for *_, stars in runs][-2:] == [True, False] and older and newer
        app._cancel_time_travel()
        saves.delete(saves.list_saves("art")[0])
        app._start_time_travel()
        app._step_time_travel(-1)
        assert app.time_travel_position()[2] == []
        app._cancel_time_travel()
    run(scenario(None))


def test_the_track_follows_the_days_and_the_arrows_say_what_is_left(history):
    async def scenario():
        app, _ = _travel(history, [[2], [2], [2]])
        knobs, ends = [], []
        for _ in range(7):
            runs, older, newer = app.time_travel_track()
            assert len(runs) == 3 and sum(knob is not None for _, _, knob, _ in runs) == 1
            knobs.append(next((i, knob) for i, (_, _, knob, _) in enumerate(runs) if knob is not None))
            ends.append((older, newer))
            app._draw()
            app._step_time_travel(-1)
        assert knobs == sorted(knobs, reverse=True), "the knob only ever moves left"
        assert ends[0] == (True, False) and ends[-1] == (False, True) and set(ends[1:-1]) == {(True, True)}
        app._cancel_time_travel()
    run(scenario())


def test_blocks_can_still_be_turned_in_an_old_day(history):
    async def scenario():
        tl = RoomTimeline("blocks")
        tl.record({"b:1,1,0": "#ff0000"})
        history.now += DAY
        app = make_app()
        app.action_switch_room("blocks")
        app.rooms["blocks"]._blocks[(2, 2, 0)] = "#00ff00"
        app.timeline_capture_now("blocks")
        app._start_time_travel()
        app._step_time_travel(-1)
        app._step_time_travel(-1)
        assert app._time_travel["day"] is not app._timelines["blocks"]
        await press(app, "tab")
        app._draw()
        assert app._time_travel is not None
        app._cancel_time_travel()
    run(scenario())


# --- any key, any room -----------------------------------------------------------

_KEYS = ([(k, {}) for k in sorted(CONTROL_KEYS | ARROWS)] + [(k, {"is_repeat": True}) for k in sorted(CONTROL_KEYS | ARROWS)]
         + [(k, {"shifted": True}) for k in sorted(ARROWS)] + [(k, {"shift_held": True, "ctrl_held": True}) for k in sorted(ARROWS)]
         + [(k, {}) for k in ("a", "A", "7", "\\", "=", ".")])


def _played(history, room, days=2):
    """An app in `room` with a few steps on each of `days` days, the last of them today."""
    app = make_app()
    app._rooms_off.discard(room)
    app.action_switch_room(room)

    async def play():
        for back in range(days - 1, -1, -1):
            history.now = NOW - back * DAY - 3600
            for ch in "pur":
                await press(app, ch)
                history.now += 5
                app.timeline_capture_now(room)
        history.now = NOW
    return app, play


def _settle(app):
    """Draw, let a hold tick once, and leave Time Travel if the key did not."""
    app._draw()
    if app._time_travel and app._time_travel["hold"]:
        app._scrub_tick()
    app._draw()
    if app._time_travel:
        app._cancel_time_travel()
    app._draw()


@pytest.mark.parametrize("room", ROOM_NAMES)
@pytest.mark.parametrize("back", [0, 2, 9])
def test_every_key_is_safe_in_time_travel_in_every_room(history, room, back):
    """`back` steps before now: 9 is in an older day. No key may raise, whatever the room does with it outside."""
    async def scenario():
        app, play = _played(history, room)
        await play()
        for key, kw in _KEYS:
            app._start_time_travel()
            if app._time_travel is None:
                continue
            for _ in range(back):
                app._step_time_travel(-1)
            await press(app, key, **kw)
            _settle(app)
    run(scenario())


@pytest.mark.parametrize("room", ROOM_NAMES)
def test_mashing_in_and_out_of_time_travel_never_raises(history, room):
    async def scenario():
        app, play = _played(history, room, days=3)
        await play()
        rnd = random.Random(room)
        for n in range(400):
            if app._time_travel is None and rnd.random() < 0.3:
                app._start_time_travel()
            key, kw = rnd.choice(_KEYS)
            await press(app, key, **kw)
            if app._time_travel and app._time_travel["hold"] and rnd.random() < 0.5:
                app._scrub_tick()
            history.now += rnd.choice([0, 1, 700])
            if n % 20 == 0:
                app._draw()
        _settle(app)
    run(scenario())


@pytest.mark.parametrize("room", ["art", "music", "play", "write"])
def test_tab_in_time_travel_does_nothing_outside_blocks(history, room):
    async def scenario():
        app = make_app()
        app._rooms_off.discard(room)
        app.action_switch_room(room)
        app._start_time_travel()
        await press(app, "tab")
        app._draw()
        assert app._time_travel is not None
        app._cancel_time_travel()
    run(scenario())


# --- holding an arrow ----------------------------------------------------------

def test_a_hold_rewinds_to_the_first_landmark_then_goes_landmark_to_landmark(history, monkeypatch):
    async def scenario():
        app, ends = _travel(history, [[5, 5], [6], [4, 7, 30]])
        seen = _hold(app, monkeypatch, "left", 9)
        assert seen[0] == ends[-1], "the press itself is one step"
        assert seen[1] == ends[-2], "it rewinds through the session it started in and rests on how the one before ended"
        assert seen[2:] == [ends[3], ends[2], ends[1], ends[0], 0, 0, 0, 0], "then never shows a step between two landmarks"
        _held(app, monkeypatch, set())
        app._scrub_tick()
        assert app._time_travel["hold"] is None     # letting go stops right there
        app._cancel_time_travel()
    run(scenario())


def test_a_hold_rests_between_moves_and_the_rest_shrinks_to_a_floor(history, monkeypatch):
    async def scenario():
        app, ends = _travel(history, [[2]] * 14 + [[20]])
        _held(app, monkeypatch, {"left"})
        app._press_time_travel("left", big=True)
        rests = [round(app._time_travel["hold"]["wait"] - time.monotonic(), 2)]
        for _ in range(13):
            _tick_after(app, 1.0)
            shown = _shown(app)
            app._scrub_tick()
            assert _shown(app) == shown, "still resting"
            rests.append(round(app._time_travel["hold"]["wait"] - time.monotonic(), 2))
        assert rests == sorted(rests, reverse=True)
        assert rests[0] == panels.SCRUB_REST_S and rests[-1] == rests[-2] == panels.SCRUB_REST_MIN_S
        assert len(set(rests)) > 4
        app._cancel_time_travel()
    run(scenario())


def test_a_hold_never_rests_twice_on_the_same_picture_at_a_day_boundary(history, monkeypatch):
    async def scenario():
        app, ends = _travel(history, [[3], [3], [3], [3]])
        seen = _hold(app, monkeypatch, "left", 6)
        assert seen == [11, 8, 5, 2, 0, 0, 0]
        app._cancel_time_travel()
    run(scenario())


def test_holding_right_from_an_old_day_comes_back_landmark_by_landmark_and_stops_at_now(history, monkeypatch):
    async def scenario():
        app, ends = _travel(history, [[5, 5], [6], [4, 7]])
        for _ in range(40):
            app._step_time_travel(-1)
        assert _shown(app) == 0
        seen = _hold(app, monkeypatch, "right", 8)
        assert seen == [ends[0], ends[1], ends[2], ends[3], ends[4], ends[4], ends[4], ends[4], ends[4]]
        assert app._time_travel["day"] is app._timelines["art"]
        app._cancel_time_travel()
    run(scenario())


def test_a_plain_hold_steps_at_a_steady_pace_and_crosses_days(history, monkeypatch):
    async def scenario():
        app, ends = _travel(history, [[6], [40]])
        _held(app, monkeypatch, {"left"})
        app._press_time_travel("left")
        assert _shown(app) == ends[-1]
        app._scrub_tick()
        assert _shown(app) == ends[-1], "a tap's worth of time is still one step"
        seen = []
        for _ in range(3):
            _tick_after(app, 1.0)
            seen.append(_shown(app))
        step = round(panels.SCRUB_STEPS_S)
        assert seen == [ends[-1] - step, ends[-1] - 2 * step, ends[-1] - 3 * step], "no speeding up, no resting on landmarks"
        for _ in range(4):
            _tick_after(app, 1.0)
        assert _shown(app) < ends[0] and app._time_travel["day"] is not app._timelines["art"]
        app._cancel_time_travel()
    run(scenario())


def test_shift_pressed_during_a_hold_jumps_and_letting_it_go_steps_again(history, monkeypatch):
    async def scenario():
        from purplecomputer.keyboard import ShiftAction
        app, ends = _travel(history, [[5], [6], [4, 9]])
        _hold(app, monkeypatch, "left", 0, big=False)
        at = _shown(app)
        await app._dispatch_action(ShiftAction(is_down=True))
        assert _shown(app) == ends[-2] and app._time_travel["hold"]["big"], "Shift going down jumps right away"
        assert app.time_travel_fast()
        _tick_after(app, 1.0)
        assert _shown(app) == ends[-3] < at
        await app._dispatch_action(ShiftAction(is_down=False))
        assert _shown(app) == ends[-3] and not app._time_travel["hold"]["big"], "letting Shift go moves nothing"
        assert not app.time_travel_fast()
        _tick_after(app, 1 / panels.SCRUB_STEPS_S)
        assert _shown(app) == ends[-3] - 1, "then the hold steps one at a time"
        app._cancel_time_travel()
    run(scenario())


def test_shift_with_an_arrow_jumps_and_a_plain_arrow_steps(history):
    async def scenario():
        app, ends = _travel(history, [[5], [6, 9]])
        await press(app, "left", shifted=True)
        await press(app, "left", shift_held=True)
        app._stop_scrub()
        assert _shown(app) == ends[-2], "each Shift press is one landmark"
        await press(app, "left")
        app._stop_scrub()
        assert _shown(app) == ends[-2] - 1
        app._cancel_time_travel()
    run(scenario())


def test_saved_and_cleared_moments_in_old_days_are_stops(history, monkeypatch):
    async def scenario():
        _past(history, [[10], [3]])
        day = RoomTimeline("art", day_files(history.dir / "art")[0])
        folder = history.dir / "art"
        rows = day_files(folder)[0].read_bytes().split(b"\n")
        rows.insert(4, json.dumps({"k": "saved-once"}).encode())       # picture 3 was saved
        rows.insert(8, json.dumps({"k": JUMP_TAG}).encode())           # picture 6 replaced the room, so 5 is a stop
        day_files(folder)[0].write_bytes(b"\n".join(rows))
        monkeypatch.setattr("purplecomputer.saves.list_saves", lambda room: [SimpleNamespace(digest="saved-once")])
        app = make_app()
        app.action_switch_room("art")
        app._start_time_travel()
        assert _hold(app, monkeypatch, "left", 5) == [12, 9, 5, 3, 0, 0]
        assert len(day) == 10
        app._cancel_time_travel()
    run(scenario())


@pytest.mark.parametrize("days", [[[1]], [[1], [1]], [[1], [1], [1]]])
def test_one_step_days_and_single_landmarks_do_not_stall_or_divide_by_zero(history, monkeypatch, days):
    async def scenario():
        app, ends = _travel(history, days)
        assert _hold(app, monkeypatch, "left", 5)[-1] == 0
        assert _hold(app, monkeypatch, "right", 5)[-1] == ends[-1]
        app._draw()
        app._cancel_time_travel()
    run(scenario())


def test_letting_go_mid_rest_leaves_the_picture_on_show(history, monkeypatch):
    async def scenario():
        app, ends = _travel(history, [[5], [5]])
        _hold(app, monkeypatch, "left", 1)
        shown = _shown(app)
        _held(app, monkeypatch, set())
        app._scrub_tick()
        assert app._time_travel["hold"] is None and _shown(app) == shown == ends[0]
        app._cancel_time_travel()
    run(scenario())


def test_repeats_do_not_step_while_a_hold_drives(history):
    async def scenario():
        app, _ = _travel(history, [[3], [3]])
        await press(app, "left")
        for _ in range(3):
            await press(app, "left", is_repeat=True)
        assert _shown(app) == 5 and app._time_travel["index"] == len(app._timelines["art"]) - 2
        await press(app, "up")
        assert app._time_travel["index"] == len(app._timelines["art"]) - 2
        app._cancel_time_travel()
    run(scenario())


def test_a_tap_is_one_step_in_an_old_day_too(history):
    async def scenario():
        app, _ = _travel(history, [[6], [2]])
        for _ in range(4):
            app._step_time_travel(-1)
        assert _shown(app) == 4
        await press(app, "left")
        app._stop_scrub()
        assert _shown(app) == 3
        await press(app, "right")
        app._stop_scrub()
        assert _shown(app) == 4
        app._cancel_time_travel()
    run(scenario())


# --- a day rolling over under the app -------------------------------------------

def test_clearing_or_landing_on_a_new_day_still_marks_the_jump(history):
    async def scenario():
        app = make_app()
        art, tl = _two_paints(app)
        history.now += DAY
        app._start_fresh("art")
        assert len(names(history)) == 2 and JUMP_TAG in tl.tags()[-1]
        assert len(tl) == 1, "the newest day holds only what happened in it"
        app._start_time_travel()
        app._step_time_travel(-1)
        assert (2, 1) in art._grid, "yesterday's picture is one step back"
        history.now += DAY
        app._land_time_travel()
        assert len(names(history)) == 3 and JUMP_TAG in tl.tags()[-1] and (2, 1) in art._grid
        assert RoomTimeline("art").tip() == tl.tip()
    run(scenario())


def test_saving_unchanged_work_on_a_new_day_tags_where_it_was_made(history):
    async def scenario():
        app = make_app()
        _two_paints(app)
        history.now += DAY
        app.save_room()
        assert len(names(history)) == 1 and RoomTimeline("art").tags()[-1]
    run(scenario())
