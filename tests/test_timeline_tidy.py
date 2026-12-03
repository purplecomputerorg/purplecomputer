"""Keeping Time Travel history small and carrying old history over: compressing finished days, the budget,
migration from the single file a room used to have, and long runs of all of it together.
Day files and scrubbing: tests/test_timeline.py. Design: docs/plans/time-travel-history.md"""

import importlib.util
import json
import pathlib
import random
import threading
from pathlib import Path

import pytest

from purplecomputer import settings
from purplecomputer import timeline as timeline_mod
from purplecomputer.harness import make_app, run
from purplecomputer.timeline import HISTORY_BUDGET, KEY_HISTORY_BUDGET, RoomTimeline, day_files, tidy
from tests.history import DAY, NOW, Painter, names, play, read, replay, walk

ROOT = Path(__file__).resolve().parent.parent
BIG = 10**9


def days(h, n, room="art", steps=4, pad=30):
    """`n` days of play in a room, one after another, ending on h.now's day."""
    tl = RoomTimeline(room)
    h.now -= (n - 1) * DAY
    for i in range(n):
        play(tl, h, steps, pad=pad)
        h.now += DAY - steps
    h.now -= DAY - steps
    return tl


def sizes(h, room="art"):
    return [p.stat().st_size for p in day_files(h.dir / room)]


# ---------------------------------------------------------------------------
# Compressing finished days
# ---------------------------------------------------------------------------

class TestCompress:
    def test_every_finished_day_is_compressed_and_the_newest_never_is(self, history):
        days(history, 4)
        plain = {p.name: p.read_bytes() for p in day_files(history.dir / "art")}
        assert tidy(BIG) is True
        assert [n.endswith(".gz") for n in names(history)] == [True, True, True, False]
        for path in day_files(history.dir / "art"):
            assert read(path) == plain[path.name.removesuffix(".gz")], "line for line what it replaced"
        assert tidy(BIG) is False, "a second pass has nothing to do"

    def test_a_newest_file_months_old_is_still_left_alone(self, history):
        days(history, 1, room="blocks")
        history.now += 200 * DAY
        days(history, 3)
        tidy(0)
        assert names(history, "blocks") == ["0001-2026-10-13.jsonl"]

    def test_compressed_days_shrink_and_read_back_the_same_through_time_travel(self, history):
        tl, painter = RoomTimeline("art"), Painter()
        history.now -= DAY
        states = []
        for _ in range(300):
            states.append(painter.stroke(8))
            tl.record(states[-1])
            history.now += 1
        history.now += DAY
        tl.record({"today": 1})
        before = sizes(history)[0]
        tidy(BIG)
        assert sizes(history)[0] < before / 4
        assert walk(history) == states + [{"today": 1}] == replay(history)

    def test_a_plain_copy_left_beside_a_compressed_day_is_removed(self, history):
        days(history, 3)
        first = day_files(history.dir / "art")[0]
        plain = first.read_bytes()
        tidy(BIG)
        first.write_bytes(plain)                                    # the power went between the rename and the remove
        assert tidy(BIG) is True and not first.exists()
        assert [s["n"] for s in walk(history)] == list(range(12))

    def test_half_a_compression_is_cleaned_up(self, history):
        days(history, 3)
        folder = history.dir / "art"
        leftover = folder / (names(history)[0] + ".gz.tmp")
        leftover.write_bytes(b"half")
        assert tidy(BIG) is True and not leftover.exists()
        assert [n.endswith(".gz") for n in names(history)] == [True, True, False]
        assert [s["n"] for s in walk(history)] == list(range(12))

    def test_a_crash_at_any_point_loses_nothing(self, history, monkeypatch):
        """Stop tidy dead after each file operation in turn; the next run finishes the job."""
        class PowerCut(BaseException):
            pass
        days(history, 4)
        want = replay(history)
        real = {name: getattr(pathlib.Path, name) for name in ("write_bytes", "replace", "unlink")}
        for cut_at in range(1, 30):
            done = [0]

            def cutting(name):
                def op(self, *a, **kw):
                    done[0] += 1
                    if done[0] == cut_at:
                        raise PowerCut
                    return real[name](self, *a, **kw)
                return op
            for path in day_files(history.dir / "art"):             # back to four plain days
                if path.suffix == ".gz":
                    path.with_suffix("").write_bytes(read(path))
                    path.unlink()
            with monkeypatch.context() as m:
                for name in real:
                    m.setattr(pathlib.Path, name, cutting(name))
                try:
                    tidy(BIG)
                    finished = True
                except PowerCut:
                    finished = False
            assert replay(history)[-1] == want[-1] and RoomTimeline("art").tip() == want[-1]
            tidy(BIG)
            assert walk(history) == want, f"after a cut at operation {cut_at}"
            assert [n.endswith(".gz") for n in names(history)] == [True, True, True, False]
            if finished:
                break
        assert finished and cut_at > 6, "every operation was cut once"

    def test_a_file_that_will_not_compress_does_not_stop_the_rest(self, history, monkeypatch):
        days(history, 4)
        stuck = names(history)[1]
        write = pathlib.Path.write_bytes

        def flaky(self, data):
            if self.name.startswith(stuck):
                raise OSError(28, "No space left on device")
            return write(self, data)
        monkeypatch.setattr(pathlib.Path, "write_bytes", flaky)
        tidy(BIG)
        assert [n.endswith(".gz") for n in names(history)] == [True, False, True, False]
        assert [s["n"] for s in walk(history)] == list(range(16))

    def test_a_folder_that_cannot_be_listed_or_does_not_exist_is_fine(self, history):
        assert tidy(BIG) is False
        history.dir.mkdir()
        (history.dir / "art.jsonl").write_text("{}")
        (history.dir / "art.tmp").mkdir()
        assert tidy(0) is False and (history.dir / "art.tmp").is_dir()


# ---------------------------------------------------------------------------
# The budget
# ---------------------------------------------------------------------------

class TestBudget:
    def test_under_budget_nothing_is_deleted_however_old(self, history):
        history.now -= 400 * DAY
        days(history, 5)
        history.now += 400 * DAY
        play(RoomTimeline("art"), history, 1)
        tidy(BIG)
        assert len(names(history)) == 6 and [s["n"] for s in walk(history)][-1] == 20

    def test_over_budget_the_oldest_days_go_one_at_a_time(self, history):
        days(history, 6)
        tidy(BIG)
        finished = sizes(history)[:-1]
        tidy(sum(finished) - 1)
        assert len(names(history)) == 5 and names(history)[0].startswith("0002")
        tidy(sum(finished[3:]))
        assert [n[:4] for n in names(history)] == ["0004", "0005", "0006"]
        assert [s["n"] for s in walk(history)] == list(range(12, 24))

    def test_the_newest_file_is_outside_the_budget_and_never_goes(self, history):
        tl = days(history, 3, steps=50)
        assert tidy(0) is True
        assert names(history) == ["0003-2026-10-13.jsonl"] and RoomTimeline("art").tip() == tl.tip()
        assert tidy(0) is False, "it ends once only newest files are left"

    def test_a_room_with_one_file_is_untouched(self, history):
        days(history, 1, steps=200)
        before = (history.dir / "art" / names(history)[0]).read_bytes()
        assert tidy(0) is False and (history.dir / "art" / names(history)[0]).read_bytes() == before

    def test_the_biggest_history_gives_first(self, history):
        days(history, 6, room="art", pad=200)
        days(history, 6, room="blocks", pad=2)
        tidy(BIG)
        small = sum(sizes(history, "blocks")[:-1])
        tidy(small + sizes(history)[-2] + 1)
        assert len(names(history, "blocks")) == 6, "the small room keeps everything"
        assert [n[:4] for n in names(history)] == ["0005", "0006"]

    def test_every_kids_history_shares_the_one_budget(self, history, monkeypatch, tmp_path):
        monkeypatch.delenv("PURPLE_TIMELINE_DIR")
        monkeypatch.delenv("PURPLE_DEV_MODE", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / ".config/purple/settings.json")
        leo = settings.add_kid()
        history.dir = tmp_path / ".config/purple/timeline"
        days(history, 4, pad=5)
        settings.set_kid(leo)
        history.dir = tmp_path / ".config/purple/kids" / leo / "timeline"
        heavy = days(history, 4, pad=300)
        saves = tmp_path / ".config/purple/saves/art"
        saves.mkdir(parents=True)
        (saves / "1-abc.json").write_text("x" * 5000)
        settings.set_kid("")
        tidy(BIG)
        tidy(sizes(history)[-2] + 400)
        assert [n[:4] for n in names(history)] == ["0003", "0004"], "the second kid's heavy history is the one trimmed"
        history.dir = tmp_path / ".config/purple/timeline"
        assert len(names(history)) == 4 and all(n.endswith(".gz") for n in names(history)[:-1])
        assert (saves / "1-abc.json").read_text() == "x" * 5000, "saves are never counted or touched"
        settings.set_kid(leo)
        assert RoomTimeline("art").tip() == heavy.tip()

    def test_a_day_that_will_not_delete_does_not_loop_forever(self, history, monkeypatch):
        days(history, 4)
        monkeypatch.setattr(pathlib.Path, "unlink", lambda self, *a, **kw: (_ for _ in ()).throw(OSError(30, "Read-only file system")))
        assert tidy(0) is True and len(names(history)) >= 4
        assert [s["n"] for s in walk(history)] == list(range(16))

    @pytest.mark.parametrize("live,budget", [(True, KEY_HISTORY_BUDGET), (False, HISTORY_BUDGET)])
    def test_the_key_and_an_installed_laptop_each_get_their_budget(self, history, monkeypatch, live, budget):
        from purplecomputer import app as app_mod
        seen = []
        monkeypatch.setattr(app_mod, "is_live_boot", lambda: live)
        monkeypatch.setattr(app_mod, "tidy_in_background", lambda budget, done: seen.append((budget, done)))

        async def go():
            app = make_app()
            app._tidy_history()
            assert seen == [], "previews and tests leave history alone"
            monkeypatch.setenv("PURPLE_DEV_MODE", "0")
            app._tidy_history()
            saved = []
            monkeypatch.setattr(app.key_save, "changed", lambda: saved.append(1))
            monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
            seen[0][1](False)
            assert saved == []
            seen[0][1](True)
            assert saved == [1], "what tidy changed goes to the Key"
        run(go())
        assert [b for b, _ in seen] == [budget] and KEY_HISTORY_BUDGET < HISTORY_BUDGET

    def test_tidy_in_the_background_reports_when_it_is_done(self, history):
        days(history, 3)
        done = []
        timeline_mod.tidy_in_background(BIG, done.append).join(10)
        assert done == [True] and names(history)[0].endswith(".gz")


# ---------------------------------------------------------------------------
# Tidy behind play
# ---------------------------------------------------------------------------

class TestBehindPlay:
    def test_play_and_new_days_while_tidy_runs_lose_nothing(self, history):
        tl, stop, errors = days(history, 3), threading.Event(), []

        def keep_tidying():
            while not stop.is_set():
                try:
                    tidy(BIG)
                except Exception as e:      # noqa: BLE001
                    errors.append(e)
        worker = threading.Thread(target=keep_tidying)
        worker.start()
        try:
            for _ in range(12):
                history.now += DAY
                play(tl, history, 10, pad=30)
                tl.mark("saved")
        finally:
            stop.set()
            worker.join(10)
        tidy(BIG)
        assert not errors and [s["n"] for s in walk(history)] == list(range(132)) == [s["n"] for s in replay(history)]
        assert [n.endswith(".gz") for n in names(history)] == [True] * 14 + [False]
        assert RoomTimeline("art").tags()[-1] == ["saved"]

    def test_walking_back_while_tidy_compresses_and_trims_never_breaks(self, history):
        days(history, 30)
        live, stop = RoomTimeline("art"), threading.Event()
        worker = threading.Thread(target=lambda: [tidy(b) for b in (BIG, 3000, 1500, 0)] and stop.set())
        seen, day = [], live
        worker.start()
        while day is not None:
            seen += [day.state_at(i)["n"] for i in reversed(range(len(day)))]
            day = live.beside(day, -1)
        worker.join(10)
        assert stop.is_set() and seen[:4] == [119, 118, 117, 116]
        assert seen == sorted(seen, reverse=True), "whatever was still there came in order"


# ---------------------------------------------------------------------------
# Migration from one file per room
# ---------------------------------------------------------------------------

def old_file(h, steps, room="art"):
    """Write <room>.jsonl as builds before day files did: `steps` are (state, t or None, tags)."""
    h.dir.mkdir(parents=True, exist_ok=True)
    rows, tip, since, snap = [], None, 0, 0
    for state, t, tags in steps:
        if tip is None or since >= snap:
            row = {"s": state}
        else:
            row = {"d": {k: v for k, v in state.items() if tip.get(k, rows) != v}, "r": [k for k in tip if k not in state]}
        if t is not None:
            row["t"] = round(t)
        line = json.dumps(row, separators=(",", ":"))
        snap, since = (len(line), 0) if "s" in row else (snap, since + len(line))
        rows += [line] + [json.dumps({"k": tag}) for tag in tags]
        tip = state
    path = h.dir / f"{room}.jsonl"
    path.write_text("".join(row + "\n" for row in rows))
    return path


def three_days(pad=10):
    cells = {f"c:{i},0": ["x", "#fff", None, 1] for i in range(pad)}
    return [({"n": n, **cells}, NOW - (2 - n // 5) * DAY + n, ["saved"] if n in (4, 5) else []) for n in range(15)]


class TestMigration:
    def test_one_old_file_becomes_a_file_per_day(self, history):
        old = old_file(history, three_days())
        tl = RoomTimeline("art")
        assert tl.tip()["n"] == 14 and not old.exists()
        assert names(history) == ["0001-2026-10-11.jsonl", "0002-2026-10-12.jsonl", "0003-2026-10-13.jsonl"]
        for name in names(history):
            assert (history.dir / "art" / name).read_bytes().startswith(b'{"s":{')
        assert [s["n"] for s in walk(history)] == list(range(15)) == [s["n"] for s in replay(history)]
        assert walk(history)[7] == three_days()[7][0]

    def test_tags_stay_on_their_steps_even_at_a_day_boundary(self, history):
        old_file(history, three_days())
        live = RoomTimeline("art")
        middle = live.beside(live, -1)
        first = live.beside(middle, -1)
        assert first.tags() == [[], [], [], [], ["saved"]] and middle.tags() == [["saved"], [], [], [], []]
        assert not any(live.tags())

    def test_times_survive(self, history):
        old_file(history, three_days())
        live = RoomTimeline("art")
        assert live.times() == [round(NOW + n) for n in range(10, 15)]

    def test_unstamped_steps_go_in_the_first_file_and_read_as_earlier(self, history):
        from purplecomputer import panels
        steps = [({"n": 0}, None, []), ({"n": 1}, None, ["saved"]), ({"n": 2}, NOW - DAY, []), ({"n": 3}, None, []), ({"n": 4}, NOW, [])]
        old_file(history, steps)
        live = RoomTimeline("art")
        first = live.beside(live, -1)
        assert names(history) == ["0001-2026-10-12.jsonl", "0002-2026-10-13.jsonl"]
        assert first.times() == [None, None, round(NOW - DAY), None] and first.tags()[1] == ["saved"]
        assert panels.time_ago(first.times()[0], NOW) == "Earlier" and [s["n"] for s in walk(history)] == [0, 1, 2, 3, 4]

    def test_a_file_with_no_times_at_all_is_one_day(self, history):
        old_file(history, [({"n": n}, None, []) for n in range(4)])
        assert RoomTimeline("art").tip() == {"n": 3} and len(names(history)) == 1
        assert [s["n"] for s in walk(history)] == [0, 1, 2, 3]

    def test_a_clock_that_went_backwards_keeps_the_order_of_writing(self, history):
        stamps = [NOW, NOW + 1, NOW - 4000 * DAY, NOW - 4000 * DAY + 1, NOW + 5]
        old_file(history, [({"n": n}, t, []) for n, t in enumerate(stamps)])
        assert RoomTimeline("art").tip() == {"n": 4}
        assert [n[5:15] for n in names(history)] == ["2026-10-13", "2015-10-31", "2026-10-13"]
        assert [s["n"] for s in walk(history)] == [0, 1, 2, 3, 4]

    def test_a_torn_tail_migrates_everything_before_it(self, history):
        old = old_file(history, three_days())
        old.write_bytes(old.read_bytes() + b'{"d": {"n": 99')
        assert RoomTimeline("art").tip()["n"] == 14 and [s["n"] for s in walk(history)] == list(range(15))

    def test_a_bad_line_in_the_middle_is_skipped_not_the_end_of_history(self, history):
        old = old_file(history, three_days(pad=0))
        rows = old.read_bytes().split(b"\n")
        rows[3] = b'{"d":{"n":'
        old.write_bytes(b"\n".join(rows))
        assert [s["n"] for s in walk(history)] == [0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]

    @pytest.mark.parametrize("content", [b"", b"\n\n", b'{"d":{"a":1},"r":[]}\n', b"\0\0\0", b"not json\n"])
    def test_an_old_file_with_nothing_usable_makes_no_folder_and_is_kept_aside(self, history, content):
        history.dir.mkdir(parents=True)
        (history.dir / "art.jsonl").write_bytes(content)
        tl = RoomTimeline("art")
        assert tl.tip() is None and not (history.dir / "art").exists()
        assert (history.dir / "art.jsonl.unread").read_bytes() == content
        play(tl, history, 2)
        assert RoomTimeline("art").tip() == {"n": 1}

    def test_an_interrupted_migration_runs_again_to_the_same_result(self, history):
        old_file(history, three_days())
        tmp = history.dir / "art.tmp"
        tmp.mkdir()
        (tmp / "0001-2026-10-11.jsonl").write_bytes(b'{"s":{"half":1},"t":5}\n')
        RoomTimeline("art").load()
        assert not tmp.exists() and [s["n"] for s in walk(history)] == list(range(15))

    def test_killed_after_the_rename_the_old_file_just_goes(self, history):
        old = old_file(history, three_days())
        before = old.read_bytes()
        RoomTimeline("art").load()
        old.write_bytes(before)                           # as if the delete never happened
        files = names(history)
        RoomTimeline("art").load()
        assert not old.exists() and names(history) == files and len(walk(history)) == 15

    def test_work_an_older_build_added_after_a_downgrade_is_kept_on_the_end(self, history):
        tl = days(history, 2)
        made_before = [s["n"] for s in walk(history)]
        old_file(history, [({"n": 100 + n}, NOW + DAY + n, []) for n in range(3)])
        fresh = RoomTimeline("art")
        assert fresh.tip() == {"n": 102} != tl.tip()
        assert [s["n"] for s in walk(history)] == made_before + [100, 101, 102]
        assert not (history.dir / "art.jsonl").exists() and names(history)[-1] == "0003-2026-10-14.jsonl"

    def test_each_room_and_each_kid_migrates_when_it_is_opened(self, history, monkeypatch, tmp_path):
        monkeypatch.delenv("PURPLE_TIMELINE_DIR")
        monkeypatch.delenv("PURPLE_DEV_MODE", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / ".config/purple/settings.json")
        leo = settings.add_kid()
        mine, theirs = tmp_path / ".config/purple/timeline", tmp_path / ".config/purple/kids" / leo / "timeline"
        for folder, base in ((mine, 0), (theirs, 50)):
            history.dir = folder
            old_file(history, [({"n": base + n}, NOW + n, []) for n in range(3)])
            old_file(history, [({"n": base + n}, NOW + n, []) for n in range(2)], room="blocks")
        assert RoomTimeline("art").tip() == {"n": 2} and (mine / "blocks.jsonl").exists()
        assert (theirs / "art.jsonl").exists(), "another kid's history waits until they play"
        settings.set_kid(leo)
        assert RoomTimeline("art").tip() == {"n": 52} and RoomTimeline("blocks").tip() == {"n": 51}
        assert not list(theirs.glob("*.jsonl"))
        tidy(BIG)
        assert (mine / "blocks.jsonl").exists(), "tidy leaves a file nobody has opened yet"

    def test_a_migrated_history_over_budget_is_trimmed_and_still_opens(self, history):
        old_file(history, three_days(pad=200))
        tl = RoomTimeline("art")
        assert len(tl) == 5
        tidy(0)
        assert names(history) == ["0003-2026-10-13.jsonl"] and RoomTimeline("art").tip() == tl.tip()

    def test_a_file_the_old_compaction_had_been_through(self, history):
        """What a busy room's file really looked like: thinned steps, a snapshot wherever deltas outweighed the last."""
        painter, steps, t = Painter(seed=4), [], NOW - 13 * DAY
        for i in range(1500):
            t += 2 if i % 40 else 30000
            if i % 3 == 0 or i > 1300:
                steps.append((painter.stroke(12), t, ["saved"] if i % 400 == 0 else []))
            else:
                painter.stroke(12)
        old = old_file(history, steps)
        size = old.stat().st_size
        assert size > 500_000
        live = RoomTimeline("art")
        assert live.tip() == steps[-1][0] and walk(history) == [state for state, _, _ in steps]
        assert len(names(history)) > 10
        assert sum(sizes(history)) < size * 1.5, "a snapshot a day does not blow the history up"


# ---------------------------------------------------------------------------
# The Key
# ---------------------------------------------------------------------------

def _key_save():
    spec = importlib.util.spec_from_file_location("key_save", ROOT / "scripts" / "purple-key-save.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _paint_days(history, n, strokes, room="art", seed=1):
    tl, painter = RoomTimeline(room), Painter(seed)
    history.now -= n * DAY
    for _ in range(n):
        history.now += DAY - strokes
        for _ in range(strokes):
            tl.record(painter.stroke(10))
            history.now += 1
    return tl


class TestKey:
    def test_a_key_at_its_budget_with_a_heavy_day_and_many_saves_fits_its_slot(self, history, tmp_path):
        k = _key_save()
        history.dir = tmp_path / "config/timeline"
        import os
        os.environ["PURPLE_TIMELINE_DIR"] = str(history.dir)
        _paint_days(history, 1, 700)
        folder = history.dir / "art"
        one_day = (folder / names(history)[0]).read_bytes()
        for n in range(2, 72):                                      # ten weeks of days like it
            (folder / f"{n:04d}-2026-{1 + n // 28:02d}-{1 + n % 28:02d}.jsonl").write_bytes(one_day)
        newest = day_files(folder)[-1]
        while newest.stat().st_size < 10_000_000:                   # and an extreme day, still being played
            with open(newest, "ab") as f:
                f.write(one_day)
        tidy(BIG)
        assert sum(sizes(history)[:-1]) > KEY_HISTORY_BUDGET, "more history than the Key keeps"
        tidy(KEY_HISTORY_BUDGET)
        assert KEY_HISTORY_BUDGET * 0.8 < sum(sizes(history)[:-1]) <= KEY_HISTORY_BUDGET
        saves = tmp_path / "config/saves/art"
        saves.mkdir(parents=True)
        rnd = random.Random(2)
        for i in range(100):
            (saves / f"{i}-abc.json").write_bytes(json.dumps(Painter(i).stroke(1500)).encode() + rnd.randbytes(20_000))
        packed = k.pack(str(tmp_path / "config"))
        assert len(packed) < (k.SLOT_BYTES - k.SLOT_HEAD) / 2, f"{len(packed)} bytes of a {k.SLOT_BYTES} byte slot"

    def test_a_tidied_folder_packs_and_unpacks_to_rooms_that_open_the_same(self, history, tmp_path, monkeypatch):
        k = _key_save()
        history.dir = tmp_path / "config/timeline"
        monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(history.dir))
        tl = _paint_days(history, 6, 60)
        blocks = play(RoomTimeline("blocks"), history, 3)
        tidy(sum(sizes(history)[2:-1]) + sum(sizes(history)[2:4]))
        want = walk(history)
        packed = k.pack(str(tmp_path / "config"))
        restored = tmp_path / "restored/purple"
        monkeypatch.setattr(k.os, "lchown", lambda *a: None)
        k.unpack(packed, str(restored), 0)
        monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(restored / "timeline"))
        history.dir = restored / "timeline"
        assert RoomTimeline("art").tip() == tl.tip() and RoomTimeline("blocks").tip() == blocks.tip()
        assert walk(history) == want

    def test_history_in_the_old_layout_restored_from_a_key_migrates_and_packs_in_the_new(self, history, tmp_path, monkeypatch):
        k = _key_save()
        history.dir = tmp_path / "config/timeline"
        monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(history.dir))
        old_file(history, three_days())
        RoomTimeline("art").load()
        tidy(KEY_HISTORY_BUDGET)
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(k.pack(str(tmp_path / "config"))), mode="r:gz") as tar:
            packed = sorted(m.name for m in tar.getmembers() if m.isfile())
        assert packed == ["./timeline/art/0001-2026-10-11.jsonl.gz", "./timeline/art/0002-2026-10-12.jsonl.gz",
                          "./timeline/art/0003-2026-10-13.jsonl"]

    def test_a_full_key_does_not_stop_recording(self, history, monkeypatch):
        from purplecomputer import key_save

        async def go():
            app = make_app()
            app.key_save._done(key_save.FULL)
            assert app.key_save.full
            app.action_switch_room("art")
            app.rooms["art"].paint_at(3, 3, "f")
            assert app.timeline_capture_now("art") is True
            shown = []
            monkeypatch.setattr(app, "notify", lambda text, **kw: shown.append(text))
            app.save_now()
            assert shown and "The USB is full" in shown[0]
        run(go())
        assert RoomTimeline("art").tip()


# ---------------------------------------------------------------------------
# All of it together, for a long time
# ---------------------------------------------------------------------------

def _model_step(model, state, tag=None):
    model.append([dict(state), [tag] if tag else []])


@pytest.mark.parametrize("seed", range(60))
def test_random_play_always_matches_a_plain_model(history, seed):
    """Whatever mix of play, saves, new days, wrong clocks, restarts, power cuts and tidying:
    the room opens to the last thing made, and Time Travel shows every kept step, in order, exactly."""
    rnd = random.Random(seed)
    tl, model, n, torn, budget = RoomTimeline("art"), [], 0, 0, BIG
    for _ in range(150):
        move = rnd.choices(["play", "tag", "day", "clock", "restart", "cut", "tidy", "trim", "idle"],
                           [40, 8, 8, 3, 10, 5, 8, 3, 15])[0]
        if move == "play":
            for _ in range(rnd.randint(1, 12)):
                n += 1
                state = {"n": n, **{f"c:{i}": rnd.random() for i in range(rnd.randint(0, 12))}}
                if tl.record(state):
                    _model_step(model, state)
                history.now += rnd.choice([1, 1, 2, 30, 4000])
        elif move == "tag" and model:
            tag = rnd.choice(["saved", "jump", f"digest{n}"])
            tl.mark(tag)
            if tag not in model[-1][1]:
                model[-1][1].append(tag)
        elif move == "day":
            history.now += rnd.choice([DAY, DAY, 3 * DAY, 40 * DAY])
        elif move == "clock":
            history.now = NOW + rnd.choice([-4000, -1, 0, 1, 500]) * DAY
        elif move == "restart":
            tl = RoomTimeline("art")
        elif move == "cut" and day_files(history.dir / "art"):
            newest = day_files(history.dir / "art")[-1]
            if newest.suffix != ".gz":
                with open(newest, "ab") as f:
                    f.write(rnd.choice([b'{"d":{"n":', b'{"s":{"n":5', b"\0\0", b'{"k":"sa']))
                torn += 1
                tl = RoomTimeline("art")                      # the power went: a new run reads the file
        elif move == "tidy":
            tidy(budget)
        elif move == "trim" and len(day_files(history.dir / "art")) > 3:
            tidy(BIG)
            kept = sizes(history)[:-1]
            budget = sum(kept[len(kept) // 2:])
            tidy(budget)
        elif move == "idle":
            assert tl.record(dict(model[-1][0])) is False if model else True

        if model:
            assert tl.tip() == model[-1][0], f"seed {seed}: the room holds the last thing made"
            assert RoomTimeline("art").tip() == model[-1][0], f"seed {seed}: and opens to it"
    if not model:
        return
    seen = walk(history)
    made = [state for state, _ in model]
    assert seen[-1] == made[-1]
    # a step carried into a new day (a tag on a day that could not be added to) shows twice; nothing else differs
    distinct = [s for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
    assert distinct == made[len(made) - len(distinct):], f"seed {seed}: every kept step, in order, exactly"
    tidy(BIG)
    assert walk(history) == seen
    live = RoomTimeline("art")
    assert set(live.tags()[-1]) >= set(model[-1][1]), f"seed {seed}: the newest step keeps its tags"


@pytest.mark.parametrize("budget,kids", [(HISTORY_BUDGET // 100, 1), (KEY_HISTORY_BUDGET // 100, 1), (HISTORY_BUDGET // 100, 2)])
def test_three_months_of_daily_play_stays_in_budget_and_no_room_ever_opens_empty(history, monkeypatch, tmp_path, budget, kids):
    """A quarter of a year, tidied at every start. Budgets are scaled down with the play so the test stays quick."""
    monkeypatch.delenv("PURPLE_TIMELINE_DIR")
    monkeypatch.delenv("PURPLE_DEV_MODE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / ".config/purple/settings.json")
    who = [""] + [settings.add_kid() for _ in range(kids - 1)]
    rooms = ["art", "blocks", "play", "music", "write"]
    root = tmp_path / ".config/purple"
    painters = {(kid, room): Painter(hash((kid, room)) % 1000) for kid in who for room in rooms}
    tips, rnd, deleted_days, start = {}, random.Random(7), 0, history.now
    history.now -= 90 * DAY
    for day in range(90):
        history.now = start - (89 - day) * DAY
        files_before = {p for p in root.rglob("*.jsonl*")}
        tidy(budget)
        deleted_days += len(files_before - {p for p in root.rglob("*.jsonl*")} - {p for p in files_before if p.suffix != ".gz"})
        finished = [p for base in timeline_mod.timeline_dirs() for room in base.glob("*/") for p in day_files(room)[:-1]]
        assert sum(p.stat().st_size for p in finished) <= budget, f"day {day}"
        assert all(p.suffix == ".gz" for p in finished), "every finished day is compressed, none is thinned"
        for kid in who:
            settings.set_kid(kid)
            for room in rooms:
                tl = RoomTimeline(room)
                if (kid, room) in tips:
                    assert tl.tip() == tips[kid, room], f"day {day}: {room} opens to where it was left"
                if room == "blocks" and day > 5:
                    continue                              # a room nobody goes back to
                for _ in range(rnd.randint(0, 25) if room != "art" else rnd.randint(20, 60)):
                    tl.record(painters[kid, room].stroke(6))
                    history.now += 2
                if tl.tip() is not None:
                    tips[kid, room] = tl.tip()
    assert deleted_days > 20, "the budget really was reached"
    settings.set_kid("")
    live = RoomTimeline("art")
    back, day = 0, live
    while (day := live.beside(day, -1)) is not None:
        back += 1
        assert len(day) and day.state_at(len(day) - 1)
    assert back >= 2, "and days of history are still there to travel through"
    assert RoomTimeline("blocks").tip() == tips["", "blocks"]
