"""Power button handling over the parent terminal and the sleep screen."""

from purplecomputer.harness import make_app, run
from purplecomputer.rooms.parent_menu import TerminalScreen
from purplecomputer.rooms.sleep_screen import NoKeyboardScreen, ShutdownConfirmScreen, SleepScreen
from purplecomputer.input import PowerButtonEvent


class FakeProc:
    terminated = False

    def terminate(self):
        self.terminated = True


def test_power_tap_closes_terminal_and_confirms(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)

    async def go():
        app = make_app()
        term = TerminalScreen(app)
        app.push(term)
        term._proc, term._running = FakeProc(), True
        await app._handle_power_button_event(PowerButtonEvent("tap", 0.0))
        assert term._proc.terminated
        assert app.has_overlay(ShutdownConfirmScreen)
    run(go())


def test_power_tap_on_sleep_screen_confirms_then_wakes(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)

    async def go():
        app = make_app()
        app._show_sleep_screen()
        await app._handle_power_button_event(PowerButtonEvent("tap", 0.0))
        assert app.has_overlay(ShutdownConfirmScreen) and not app.has_overlay(SleepScreen)
        app.top._cancel()
        assert not app.has_overlay((ShutdownConfirmScreen, SleepScreen))
    run(go())


def test_cancelled_confirm_with_lid_closed_goes_back_to_sleep(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)

    async def go():
        app = make_app()
        app._lid_close_time = 1.0
        app._show_sleep_screen()
        await app._handle_power_button_event(PowerButtonEvent("tap", 0.0))
        app.top._cancel()
        assert app.has_overlay(SleepScreen) and not app.has_overlay(ShutdownConfirmScreen)
    run(go())


class FakeReader:
    def __init__(self, missing=True):
        self.missing = missing

    def keyboard_missing(self):
        return self.missing


def test_no_keyboard_screen_shows_and_goes_when_a_keyboard_appears():
    async def go():
        app = make_app()
        app._evdev_reader = FakeReader(missing=False)
        app._check_keyboard()
        assert not app.has_overlay(NoKeyboardScreen)
        app._evdev_reader.missing = True
        app._check_keyboard()
        assert app.has_overlay(NoKeyboardScreen)
        app.top.tick()
        assert app.has_overlay(NoKeyboardScreen)
        app._evdev_reader.missing = False
        app.top.tick()
        assert not app.has_overlay(NoKeyboardScreen)
    run(go())


def test_power_tap_with_no_keyboard_turns_off_without_asking_twice(monkeypatch):
    async def go():
        app = make_app()
        app._evdev_reader = FakeReader()
        app._check_keyboard()
        shown = []
        monkeypatch.setattr(app, "_show_bye_screen", lambda: shown.append("bye"))
        await app._handle_power_button_event(PowerButtonEvent("tap", 0.0))
        assert shown == ["bye"] and not app.has_overlay(ShutdownConfirmScreen)
    run(go())


def test_keyboard_missing_means_only_keyd_and_no_key_yet():
    from types import SimpleNamespace
    from purplecomputer.input import EvdevReader
    reader = EvdevReader(callback=None)
    keyd, real = SimpleNamespace(name="keyd virtual keyboard"), SimpleNamespace(name="AT Translated Set 2 keyboard")
    reader._devices = [keyd]
    assert reader.keyboard_missing()
    reader._devices = [keyd, real]
    assert not reader.keyboard_missing()
    reader._devices, reader._got_first_event = [keyd], True
    assert not reader.keyboard_missing()
