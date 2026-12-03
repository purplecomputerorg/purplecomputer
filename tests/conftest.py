import os
import threading

import pytest

from purplecomputer import diag_log

# A mounted app must not probe real audio: the probe subprocess, hotplug
# listener and retry poll outlive their test and rewrite the mixer flags.
os.environ.setdefault("PURPLE_NO_AUDIO", "1")


@pytest.fixture(autouse=True)
def _join_mixer_release_threads(monkeypatch):
    """Depends on monkeypatch so it tears down first: a release thread must
    finish before the mixer globals it writes are restored."""
    yield
    for t in threading.enumerate():
        if t.name == "mixer-idle-release":
            t.join(5)


@pytest.fixture(autouse=True)
def _no_journal(monkeypatch):
    """Keep diagnostic log lines out of the dev machine's journal."""
    monkeypatch.setattr(diag_log, "JOURNAL_SOCKET", "/nonexistent/purple-test-log")


@pytest.fixture(autouse=True)
def _drawing_never_asks_for_a_frame(monkeypatch):
    """The render loop sleeps until something asks for a frame, so a draw that asked for
    another would repaint an idle screen forever. Every canvas test that draws checks it."""
    from purplecomputer.app import PurpleApp
    real = PurpleApp._draw

    def checked(self):
        before, self.g.dirty = self.g.dirty, False
        real(self)
        asked = self.g.dirty
        self.g.dirty = before or asked
        assert not asked, "drawing asked for another frame, so an idle screen would never stop redrawing"

    monkeypatch.setattr(PurpleApp, "_draw", checked)


@pytest.fixture(autouse=True)
def _family_rooms_end_with_the_test(monkeypatch):
    """Leaving a family room keeps its process running for the kid's return; a test's end is the app's."""
    from purplecomputer.rooms.family_room import ProcessGuest
    started, real = [], ProcessGuest.__init__

    def init(self, *args):
        started.append(self)
        real(self, *args)

    monkeypatch.setattr(ProcessGuest, "__init__", init)
    yield
    for guest in started:
        guest.stop()


@pytest.fixture
def history(monkeypatch, tmp_path):
    """A timeline folder of its own, and one wall clock for the timeline, the app and the bar:
    set `history.now` to move it."""
    import time
    from types import SimpleNamespace

    from purplecomputer import app, panels, timeline
    from tests.history import NOW
    h = SimpleNamespace(dir=tmp_path / "timeline", now=NOW)
    clock = SimpleNamespace(**{**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")}, "time": lambda: h.now})
    monkeypatch.setenv("PURPLE_TIMELINE_DIR", str(h.dir))
    for module in (timeline, app, panels):
        monkeypatch.setattr(module, "time", clock)
    return h
