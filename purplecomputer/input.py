"""
Purple Computer: Direct Keyboard Input via evdev

Reads keyboard events directly from Linux evdev, bypassing the terminal.
This gives us true key up/down events, precise timing, and access to all keys
including media keys (volume).

The window is display-only. Keyboard input flows:
  evdev → EvdevReader → RawKeyEvent → App

IMPORTANT: Purple Computer requires Linux with evdev. macOS is not supported.
See guides/keyboard-architecture.md for details.
"""

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Awaitable

from . import diag_log
from .constants import SUPPORT_EMAIL, is_debug

logger = logging.getLogger(__name__)


# =============================================================================
# keyd integration
# =============================================================================
# keyd is a kernel keymap daemon shipped in the golden image. It grabs every
# matching physical keyboard via EVIOCGRAB and re-emits remapped events
# through a single uinput virtual device. See config/keyd/default.conf.

KEYD_VIRTUAL_NAME = "keyd virtual keyboard"
KEYD_CONFIG_PATH = Path("/etc/keyd/default.conf")
KEYD_WAIT_SECS = 10.0

# Hotplug watch. Polling the /dev/input path set is a glob plus a stat per
# node with no opens, so this can run for the life of the session; the real
# scan only happens when the set changes.
DEVICE_POLL_SECS = 2.0
SILENT_RESCAN_FIRST_SECS = 5
NO_KEYBOARD_SCREEN_SECS = 10.0

# Diag log paths. /var/log/purple is on the writable partition of the installed
# system (same convention as purplecomputer/boot_log.py) and survives reboot.
DIAG_LOG_PATHS = ("/tmp/evdev-diag.log", "/var/log/purple/evdev.log")


def _list_input_paths() -> set:
    """Current /dev/input event nodes. Cheap: a glob and a stat per node."""
    import evdev
    try:
        return set(evdev.list_devices())
    except OSError:
        return set()


def keys_held_now() -> set:
    """Key codes currently held on any keyboard: one ioctl per device, no
    event reading, so it is safe before the reader starts and while it runs."""
    import evdev
    held = set()
    for path in _list_input_paths():
        try:
            dev = evdev.InputDevice(path)
            held.update(dev.active_keys())
            dev.close()
        except OSError:
            continue
    return held


# =============================================================================
# Key Codes (subset of Linux input-event-codes.h)
# =============================================================================

class KeyCode:
    """Linux key codes. See /usr/include/linux/input-event-codes.h"""
    # Row 1: numbers
    KEY_ESC = 1
    KEY_1 = 2
    KEY_2 = 3
    KEY_3 = 4
    KEY_4 = 5
    KEY_5 = 6
    KEY_6 = 7
    KEY_7 = 8
    KEY_8 = 9
    KEY_9 = 10
    KEY_0 = 11
    KEY_MINUS = 12
    KEY_EQUAL = 13
    KEY_BACKSPACE = 14

    # Row 2: QWERTY top
    KEY_TAB = 15
    KEY_Q = 16
    KEY_W = 17
    KEY_E = 18
    KEY_R = 19
    KEY_T = 20
    KEY_Y = 21
    KEY_U = 22
    KEY_I = 23
    KEY_O = 24
    KEY_P = 25
    KEY_LEFTBRACE = 26
    KEY_RIGHTBRACE = 27
    KEY_ENTER = 28

    # Row 3: home row
    KEY_LEFTCTRL = 29
    KEY_A = 30
    KEY_S = 31
    KEY_D = 32
    KEY_F = 33
    KEY_G = 34
    KEY_H = 35
    KEY_J = 36
    KEY_K = 37
    KEY_L = 38
    KEY_SEMICOLON = 39
    KEY_APOSTROPHE = 40
    KEY_GRAVE = 41
    KEY_102ND = 86  # ISO "non-US backslash"; some Apple keyboards send this for grave

    # Row 4: bottom row
    KEY_LEFTSHIFT = 42
    KEY_BACKSLASH = 43
    KEY_Z = 44
    KEY_X = 45
    KEY_C = 46
    KEY_V = 47
    KEY_B = 48
    KEY_N = 49
    KEY_M = 50
    KEY_COMMA = 51
    KEY_DOT = 52
    KEY_SLASH = 53
    KEY_RIGHTSHIFT = 54

    # Function keys
    KEY_F1 = 59
    KEY_F2 = 60

    # Spacebar and modifiers
    KEY_LEFTALT = 56
    KEY_SPACE = 57
    KEY_CAPSLOCK = 58

    # Arrow keys
    KEY_UP = 103
    KEY_LEFT = 105
    KEY_RIGHT = 106
    KEY_DOWN = 108

    # Modifier keys
    KEY_RIGHTCTRL = 97
    KEY_RIGHTALT = 100
    KEY_LEFTMETA = 125   # Cmd on Mac keyboards, the Windows key elsewhere
    KEY_RIGHTMETA = 126

    # Editing keys
    KEY_HOME = 102
    KEY_PAGEUP = 104
    KEY_END = 107
    KEY_PAGEDOWN = 109

    # Media keys (hardware volume buttons)
    KEY_MUTE = 113
    KEY_VOLUMEDOWN = 114
    KEY_VOLUMEUP = 115

    # Compose/Menu key (right of right Alt on many keyboards)
    KEY_COMPOSE = 127

    # Power/system keys
    KEY_POWER = 116

    # Brightness keys
    KEY_BRIGHTNESSDOWN = 224
    KEY_BRIGHTNESSUP = 225


# Held while Purple starts, any of these skips the first-boot chime (a quiet
# room, a sleeping kid): the mute or volume-down key, or M on keyboards without them.
CHIME_SKIP_KEYS = frozenset({KeyCode.KEY_MUTE, KeyCode.KEY_VOLUMEDOWN, 50})  # 50 = KEY_M


def chime_skip_key_held() -> bool:
    try:
        return bool(CHIME_SKIP_KEYS & keys_held_now())
    except Exception:
        return False


# Keycode to character mapping (printable keys only)
KEYCODE_TO_CHAR: dict[int, str] = {
    KeyCode.KEY_1: '1', KeyCode.KEY_2: '2', KeyCode.KEY_3: '3',
    KeyCode.KEY_4: '4', KeyCode.KEY_5: '5', KeyCode.KEY_6: '6',
    KeyCode.KEY_7: '7', KeyCode.KEY_8: '8', KeyCode.KEY_9: '9',
    KeyCode.KEY_0: '0', KeyCode.KEY_MINUS: '-', KeyCode.KEY_EQUAL: '=',
    KeyCode.KEY_Q: 'q', KeyCode.KEY_W: 'w', KeyCode.KEY_E: 'e',
    KeyCode.KEY_R: 'r', KeyCode.KEY_T: 't', KeyCode.KEY_Y: 'y',
    KeyCode.KEY_U: 'u', KeyCode.KEY_I: 'i', KeyCode.KEY_O: 'o',
    KeyCode.KEY_P: 'p', KeyCode.KEY_LEFTBRACE: '[', KeyCode.KEY_RIGHTBRACE: ']',
    KeyCode.KEY_A: 'a', KeyCode.KEY_S: 's', KeyCode.KEY_D: 'd',
    KeyCode.KEY_F: 'f', KeyCode.KEY_G: 'g', KeyCode.KEY_H: 'h',
    KeyCode.KEY_J: 'j', KeyCode.KEY_K: 'k', KeyCode.KEY_L: 'l',
    KeyCode.KEY_SEMICOLON: ';', KeyCode.KEY_APOSTROPHE: "'",
    KeyCode.KEY_BACKSLASH: '\\', KeyCode.KEY_Z: 'z', KeyCode.KEY_X: 'x',
    KeyCode.KEY_C: 'c', KeyCode.KEY_V: 'v', KeyCode.KEY_B: 'b',
    KeyCode.KEY_N: 'n', KeyCode.KEY_M: 'm', KeyCode.KEY_COMMA: ',',
    KeyCode.KEY_DOT: '.', KeyCode.KEY_SLASH: '/', KeyCode.KEY_SPACE: ' ',
}

# Keycode to name mapping (special keys)
KEYCODE_TO_NAME: dict[int, str] = {
    KeyCode.KEY_ESC: 'escape',
    KeyCode.KEY_BACKSPACE: 'backspace',
    KeyCode.KEY_TAB: 'tab',
    KeyCode.KEY_ENTER: 'enter',
    KeyCode.KEY_LEFTCTRL: 'ctrl',
    KeyCode.KEY_LEFTSHIFT: 'shift',
    KeyCode.KEY_RIGHTSHIFT: 'shift',
    KeyCode.KEY_SPACE: 'space',
    KeyCode.KEY_CAPSLOCK: 'caps_lock',
    KeyCode.KEY_MUTE: 'mute', KeyCode.KEY_VOLUMEDOWN: 'volume_down',
    KeyCode.KEY_VOLUMEUP: 'volume_up',
    KeyCode.KEY_BRIGHTNESSDOWN: 'brightness_down',
    KeyCode.KEY_BRIGHTNESSUP: 'brightness_up',
    KeyCode.KEY_UP: 'up', KeyCode.KEY_DOWN: 'down',
    KeyCode.KEY_LEFT: 'left', KeyCode.KEY_RIGHT: 'right',
}


# =============================================================================
# RawKeyEvent
# =============================================================================

@dataclass
class RawKeyEvent:
    """
    A single keyboard event from evdev.

    Attributes:
        keycode: Linux key code (KEY_SPACE, KEY_A, etc.)
        is_down: True for key press, False for key release
        timestamp: Monotonic timestamp in seconds
        scancode: Hardware scancode, 0 if unavailable
        is_repeat: True if this is a key repeat event (key held down)
    """
    keycode: int
    is_down: bool
    timestamp: float
    scancode: int = 0
    is_repeat: bool = False

    @property
    def char(self) -> Optional[str]:
        """Get the character for this key, or None if not printable."""
        return KEYCODE_TO_CHAR.get(self.keycode)

    @property
    def name(self) -> str:
        """Get a name for this key (e.g., 'space', 'escape', 'a')."""
        if self.keycode in KEYCODE_TO_NAME:
            return KEYCODE_TO_NAME[self.keycode]
        if self.keycode in KEYCODE_TO_CHAR:
            return KEYCODE_TO_CHAR[self.keycode]
        return f"key_{self.keycode}"

    def __repr__(self) -> str:
        arrow = "↓" if self.is_down else "↑"
        return f"RawKeyEvent({self.name} {arrow} @{self.timestamp:.3f})"


# =============================================================================
# EvdevReader
# =============================================================================

# Event type constants (from linux/input-event-codes.h)
EV_KEY = 1
EV_SW = 5    # Switch events (lid, headphone jack, etc.)
EV_MSC = 4
MSC_SCAN = 4
SW_LID = 0   # Lid switch code


class EvdevReader:
    """
    Reads keyboard events directly from evdev.

    This gives us:
    - True key down/up events (value=1/0)
    - Precise timestamps
    - All keycodes (no terminal filtering)
    - Scancodes

    Usage:
        async def handle_key(event: RawKeyEvent):
            print(f"{event.name} {'down' if event.is_down else 'up'}")

        reader = EvdevReader(handle_key)
        await reader.start()
        # ... later ...
        await reader.stop()
    """

    def __init__(
        self,
        callback: Callable[[RawKeyEvent], Awaitable[None]],
        device_path: Optional[str] = None,
        grab: bool = True,
        on_ignored_key: Optional[Callable[[], None]] = None,
    ):
        """
        Initialize the evdev reader.

        Args:
            callback: Async function called for each RawKeyEvent
            device_path: Path to input device, or None to auto-detect
            grab: If True, grab device exclusively (other apps won't see keys)
            on_ignored_key: Called on key down while keys go to a terminal or
                another VT instead of Purple, so idle timing still sees typing
        """
        self._callback = callback
        self._on_ignored_key = on_ignored_key
        self._device_path = device_path
        self._grab = grab
        self._devices: list = []  # All keyboard evdev devices
        self._running = False
        self._pending_scancodes: dict = {}  # Per-device pending scancodes
        self._tasks: list[asyncio.Task] = []
        self._logged_keycodes: set = set()  # Keycodes logged to diag (first-occurrence)
        self._logged_scan_lines: set = set()  # Scan diag lines already written
        self._got_first_event = False
        self._watcher_task: Optional[asyncio.Task] = None
        self._known_device_paths: set = set()
        self._seen_path_sets: set = set()  # Device sets already logged, so a flap can't repeat
        self._grabs_released = False
        self._keyd_timed_out = False
        self._rescan_wanted = False  # Consumed by _watch_devices

        # Emergency VT switch: Ctrl+\ held 3s or Ctrl+Alt+F2 → chvt 2
        self._ctrl_held = False
        self._alt_held = False
        self._ctrl_backslash_start: float | None = None
        self._vt_switch_fired = False
        self._vt_away = False  # True while switched away to another VT
        self._vt_away_time: float = 0  # When _vt_away was set (for chvt race guard)

        # True while a same-screen X terminal (xterm) is focused: grab is
        # released so X delivers keys to it, and we drop every event so Purple
        # stays inert underneath. No VT switch. Rescue closes it (see below).
        self._suspended = False
        self._on_terminal_rescue = None

    @property
    def _device(self):
        """Primary device (for backward compat with logging)."""
        return self._devices[0] if self._devices else None

    @staticmethod
    def _diag(msg):
        """Append to tmpfs + persistent log so silent-keyboard reports survive reboot."""
        diag_log.append(DIAG_LOG_PATHS, f"{msg}\n", "purple-evdev")
        logger.info(msg)

    def _diag_once(self, msg: str) -> None:
        """Log a scan line the first time only. A device that flaps in place is
        rescanned every couple of seconds; `_logged_scan_lines` is cleared when
        the device set really changes, so the log keeps one inventory per real
        event instead of one per scan."""
        if msg in self._logged_scan_lines:
            return
        self._logged_scan_lines.add(msg)
        self._diag(msg)

    def _grab_device(self, dev) -> None:
        """Grab exclusively. A failed grab is not cosmetic: another process
        (keyd) holds the device, so our fd stays open and silent forever.

        Skipped while grabs are deliberately released (VT switch, shutdown):
        a device adopted in that window must not re-take the keyboard.
        """
        if not self._grab or self._grabs_released:
            return
        try:
            dev.grab()
            self._diag_once(f"KBD GRAB: {dev.path} ok")
        except (IOError, OSError) as e:
            self._diag_once(f"KBD GRAB: {dev.path} FAILED ({e}), grabbed elsewhere, will be silent")

    async def start(self) -> None:
        """Start reading keyboard events in background."""
        from evdev import InputDevice

        self._diag("EvdevReader.start() called")

        # Find or open devices
        if self._device_path:
            self._devices = [InputDevice(self._device_path)]
        else:
            await self._await_keyd_virtual()
            # Snapshot before the scan, never after: a keyboard that enumerates
            # while we scan would otherwise land in the baseline as already
            # known, and the watcher would never adopt it.
            self._known_device_paths = self._device_paths()
            self._devices = list(self._find_keyboards())

        if not self._devices:
            self._diag("ERROR: no keyboard found")
            raise RuntimeError(
                "Could not find your keyboard.\n"
                "Please make sure a keyboard is connected.\n\n"
                f"If this keeps happening, contact {SUPPORT_EMAIL}"
            )

        for dev in self._devices:
            self._diag(f"EvdevReader: using {dev.path} ({dev.name})")

        for dev in self._devices:
            self._grab_device(dev)

        self._running = True
        for dev in self._devices:
            self._tasks.append(asyncio.create_task(self._read_loop(dev)))

        # An explicit device_path means "read exactly this one", so no watcher:
        # it would adopt every other keyboard on the machine.
        if not self._device_path:
            self._watcher_task = asyncio.create_task(self._watch_devices())

    async def stop(self) -> None:
        """Stop reading and release all devices."""
        self._running = False

        if self._watcher_task:
            self._watcher_task.cancel()
            try:
                await asyncio.wait_for(self._watcher_task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            self._watcher_task = None

        # Close all devices first to unblock async_read_loop() immediately.
        # Virtual devices (UTM, QEMU) may not wake up on cancel alone.
        for dev in self._devices:
            if self._grab:
                try:
                    dev.ungrab()
                except (IOError, OSError):
                    pass
            try:
                dev.close()
            except Exception:
                pass
        self._devices = []

        for task in self._tasks:
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        self._tasks = []

        logger.info("EvdevReader: stopped")

    @property
    def away(self) -> bool:
        """Keys are going to a terminal or another VT, not to Purple."""
        return self._suspended or self._vt_away

    @staticmethod
    def _is_on_tty1() -> bool:
        """Check if tty1 is the active virtual terminal."""
        try:
            with open("/sys/class/tty/tty0/active") as f:
                return f.read().strip() == "tty1"
        except Exception:
            return True  # Assume tty1 if we can't tell

    def suspend_for_x_terminal(self, on_rescue) -> None:
        """Release the grab and stop forwarding events so an X client on the
        same screen (xterm) receives the keyboard. No VT switch.

        on_rescue() is invoked if the parent presses Ctrl+Alt+F1: it must close
        the terminal so resume_from_x_terminal() runs, guaranteeing no one can
        get stuck if the terminal never took focus.
        """
        if self._suspended:
            return
        self._suspended = True
        self._on_terminal_rescue = on_rescue
        self.release_grab()

    def resume_from_x_terminal(self) -> None:
        if not self._suspended:
            return
        self._suspended = False
        self._on_terminal_rescue = None
        self.reacquire_grab()

    def _switch_to_tty2(self) -> None:
        """Switch to tty2, which already has an autologin shell.

        The image runs an autologin agetty on tty2 from sysinit.target. Spawning
        a second login here (openvt -f) left two processes reading one tty, so
        each got a fraction of the keystrokes and neither shell was usable.

        ChromeOS has no chvt: on a debug install, leaving Purple is the way
        to a shell (the launcher brings the console back).
        """
        if shutil.which("chvt") is None:
            if is_debug():
                os.kill(os.getpid(), signal.SIGTERM)
            return
        subprocess.Popen(["sudo", "chvt", "2"])

    def release_grab(self) -> None:
        """
        Temporarily release the keyboard grab.

        Call this before suspending the app to allow terminal input
        (e.g., for input() to receive keystrokes).
        Call reacquire_grab() after resuming.
        """
        if not self._grab:
            return

        self._grabs_released = True
        for dev in self._devices:
            try:
                dev.ungrab()
                logger.info(f"EvdevReader: released grab on {dev.path}")
            except (IOError, OSError) as e:
                logger.warning(f"EvdevReader: could not release grab on {dev.path}: {e}")

    def reacquire_grab(self) -> None:
        """
        Re-acquire the keyboard grab after suspend.

        Call this after the terminal session ends and before
        Purple resumes normal operation.
        """
        import select

        if not self._grab:
            return

        self._wait_for_keys_up()
        self._grabs_released = False
        for dev in self._devices:
            # Flush any pending events before reacquiring grab
            try:
                flush_deadline = time.monotonic() + 1.0
                while time.monotonic() < flush_deadline:
                    readable, _, _ = select.select([dev.fd], [], [], 0)
                    if not readable:
                        break
                    dev.read_one()
            except Exception:
                pass

            self._grab_device(dev)

    def _wait_for_keys_up(self, timeout: float = 2.0) -> None:
        """Grabbing mid-press hides the release from X, which then auto-repeats
        that key (the Enter that closed the terminal) into the pty until reboot."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if not any(dev.active_keys() for dev in self._devices):
                    return
            except OSError:
                return
            time.sleep(0.02)
        self._diag("KBD GRAB: a key is still held, grabbing anyway")

    async def _read_loop(self, device) -> None:
        """Main event reading loop for one keyboard device."""
        dev_path = device.path
        self._diag(f"Read loop started: {dev_path} ({device.name})")
        try:
            async for event in device.async_read_loop():
                if not self._running:
                    break

                # Capture scancode (arrives before key event), tracked per-device
                if event.type == EV_MSC and event.code == MSC_SCAN:
                    self._pending_scancodes[dev_path] = event.value
                    continue

                # Process key events: 0=up, 1=down, 2=repeat
                if event.type == EV_KEY and event.value in (0, 1, 2):
                    self._got_first_event = True
                    keycode = event.code
                    is_down = event.value in (1, 2)

                    # Log first occurrence of each unmapped keycode with its
                    # scancode to help debug keys that send unexpected codes.
                    if is_down and keycode not in self._logged_keycodes:
                        self._logged_keycodes.add(keycode)
                        if keycode not in KEYCODE_TO_CHAR and keycode not in KEYCODE_TO_NAME:
                            scancode = self._pending_scancodes.get(dev_path, 0)
                            self._diag(
                                f"Unmapped keycode={keycode} "
                                f"scancode=0x{scancode:x} on {dev_path}"
                            )

                    # Emergency VT switch: Ctrl+\ held 3s or Ctrl+Alt+F2 → chvt 2
                    # Runs at evdev level so it works even when the app is hung.
                    if keycode in (KeyCode.KEY_LEFTCTRL, KeyCode.KEY_RIGHTCTRL):
                        self._ctrl_held = is_down
                        if not is_down:
                            self._ctrl_backslash_start = None
                            self._vt_switch_fired = False
                    if keycode in (KeyCode.KEY_LEFTALT, KeyCode.KEY_RIGHTALT):
                        self._alt_held = is_down

                    # Ctrl+Alt+F2: VT switch (keyd only sends it after a 3s hold)
                    # Ctrl+Alt+F1: immediate switch back
                    if keycode == KeyCode.KEY_F2 and is_down and self._ctrl_held and self._alt_held:
                        if not self._vt_away:
                            self._vt_switch_fired = True
                            self._vt_away = True
                            self._vt_away_time = time.monotonic()
                            self.release_grab()
                            logger.warning("Emergency VT switch: Ctrl+Alt+F2, switching to tty2")
                            self._switch_to_tty2()
                    if keycode == KeyCode.KEY_F1 and is_down and self._ctrl_held and self._alt_held:
                        if self._vt_away:
                            self._vt_switch_fired = True
                            logger.warning("Emergency VT switch: Ctrl+Alt+F1, switching back to tty1")
                            subprocess.Popen(["sudo", "chvt", "1"])
                            self._vt_away = False
                            if not self._suspended:
                                self.reacquire_grab()
                        elif self._suspended and self._on_terminal_rescue is not None:
                            logger.warning("Terminal rescue: Ctrl+Alt+F1, closing same-screen terminal")
                            self._on_terminal_rescue()

                    # Ctrl+\ held 3s: toggle VT switch
                    if keycode == KeyCode.KEY_BACKSLASH:
                        if is_down and self._ctrl_held and not self._vt_switch_fired:
                            if self._ctrl_backslash_start is None:
                                self._ctrl_backslash_start = time.monotonic()
                            elif time.monotonic() - self._ctrl_backslash_start >= 3.0:
                                self._vt_switch_fired = True
                                self._ctrl_backslash_start = None
                                if self._vt_away:
                                    logger.warning("Emergency VT switch: Ctrl+\\ held 3s, switching back to tty1")
                                    subprocess.Popen(["sudo", "chvt", "1"])
                                    self._vt_away = False
                                    if not self._suspended:
                                        self.reacquire_grab()
                                else:
                                    logger.warning("Emergency VT switch: Ctrl+\\ held 3s, switching to tty2")
                                    self._vt_away = True
                                    self._vt_away_time = time.monotonic()
                                    self.release_grab()
                                    self._switch_to_tty2()
                        if not is_down:
                            self._ctrl_backslash_start = None
                            self._vt_switch_fired = False

                    # While switched away to another VT, check if user
                    # returned to tty1 (via Ctrl+Alt+F1 on tty2). Reacquire
                    # grab and resume normal operation.
                    # Guard: chvt is async (Popen), so key-up events from
                    # the switch combo arrive before chvt completes. Without
                    # this cooldown, _is_on_tty1() returns True (still on
                    # tty1), causing an immediate grab reacquire that blocks
                    # tty2 input once chvt finishes.
                    if self._vt_away and time.monotonic() - self._vt_away_time > 0.5 and self._is_on_tty1():
                        logger.info("VT switch: back on tty1, reacquiring grab")
                        self._vt_away = False
                        if not self._suspended:
                            self.reacquire_grab()

                    # Away on another VT, or a same-screen X terminal is focused
                    # (X delivers keys to it; Ctrl+Alt+F1 above is the rescue
                    # out): Purple ignores the key.
                    if self._vt_away or self._suspended:
                        if is_down and self._on_ignored_key:
                            self._on_ignored_key()
                        continue

                    scancode = self._pending_scancodes.pop(dev_path, 0)

                    raw_event = RawKeyEvent(
                        keycode=keycode,
                        is_down=is_down,
                        timestamp=event.timestamp(),
                        scancode=scancode,
                        is_repeat=(event.value == 2),
                    )

                    await self._callback(raw_event)

        except asyncio.CancelledError:
            self._diag(f"Read loop cancelled: {dev_path}")
            return  # Clean shutdown, no reconnect
        except OSError as e:
            if self._running:
                self._diag(f"Read loop LOST DEVICE: {dev_path}: {e}")
            else:
                self._diag(f"Read loop stopped: {dev_path}")
                return  # Clean shutdown, no reconnect
        except Exception as e:
            self._diag(f"Read loop ERROR: {dev_path}: {e}")
            logger.error(f"EvdevReader error on {dev_path}: {e}")

        # Device lost while we're still supposed to be running. USB devices
        # disappear briefly during bus resets and the kernel re-creates the node
        # quickly, so hand it to the watcher rather than starting a private
        # retry loop here: a device that dies without its node disappearing is
        # invisible to the path-set check, and this flag is what covers it.
        if self._running:
            self._devices = [d for d in self._devices if d.path != dev_path]
            try:
                device.close()
            except Exception:
                pass
            self._rescan_wanted = True

    _device_paths = staticmethod(_list_input_paths)

    async def _watch_devices(self) -> None:
        """Adopt keyboards that appear after startup.

        Covers a keyboard that enumerates late (Surface Type Cover, slow keyd)
        and one a parent plugs in mid-session, which nothing else recovers once
        every read loop is healthy. Watching the path set rather than rescanning
        on a timer keeps the poll free and the pickup near-immediate.

        Until the first key event, prolonged silence also forces a rescan
        (with doubling backoff, since the scan is a synchronous sweep of every
        input node on the UI's event loop): a keyboard the boot scan misjudged,
        e.g. capabilities still enumerating, sits behind a stable node set that
        the path watch alone would never look at again. A device we already
        opened but that stays silent (keyd grabbing it from under us) is not
        recovered here: adoption skips paths already being read.
        """
        warned = False
        interval = SILENT_RESCAN_FIRST_SECS
        deadline = time.monotonic() + interval
        try:
            while self._running:
                await asyncio.sleep(DEVICE_POLL_SECS)
                if not self._running:
                    return

                if not self._got_first_event and time.monotonic() >= deadline:
                    deadline = time.monotonic() + interval
                    interval *= 2
                    self._rescan_wanted = True
                    if not warned:
                        warned = True
                        self._diag(
                            f"WATCHDOG: no key events {SILENT_RESCAN_FIRST_SECS}s "
                            "after start, rescanning until one arrives"
                        )

                # This is the only thing watching for a keyboard that shows up
                # late, so it has to survive a bad scan. Letting one exception
                # out would end the task and the session's last recovery path.
                try:
                    await self._poll_devices()
                except Exception as e:
                    # _poll_devices consumes both triggers before it scans, so
                    # put one back: the path set may never change again, and
                    # this flag is all that reopens the gate on the next tick.
                    self._rescan_wanted = True
                    self._diag_once(f"KBD WATCHER: poll failed: {e}")
        except asyncio.CancelledError:
            return

    async def _poll_devices(self) -> None:
        """One watcher tick: adopt whatever we are not already reading."""
        paths = self._device_paths()
        changed = paths != self._known_device_paths
        if not changed and not self._rescan_wanted:
            return

        self._known_device_paths = paths
        self._rescan_wanted = False

        # A failing device flaps between two path sets. The adopt below still
        # has to run on every flip, but re-logging the whole inventory each time
        # would grow the log for as long as the hardware is bad, so only a set
        # we have never seen starts a fresh episode.
        key = frozenset(paths)
        if changed and key not in self._seen_path_sets:
            self._seen_path_sets.add(key)
            self._logged_scan_lines.clear()
            self._diag(f"KBD HOTPLUG: /dev/input changed, {len(paths)} nodes")

        await self._await_keyd_virtual()
        self._adopt_new_keyboards()

    def _adopt_new_keyboards(self) -> int:
        """Open and start reading every keyboard we aren't already reading.

        Deliberately free of `await`: nothing can interleave between reading the
        active paths and appending, so two callers cannot both adopt the same
        device and deliver every keypress twice.
        """
        active_paths = {d.path for d in self._devices}
        found = self._find_keyboards()

        new_devices = [d for d in found if d.path not in active_paths]
        for d in found:
            if d.path in active_paths:
                d.close()  # Already being read on another handle

        self._tasks = [t for t in self._tasks if not t.done()]
        for dev in new_devices:
            self._diag_once(f"KBD ADOPT: {dev.path} ({dev.name})")
            self._grab_device(dev)
            self._devices.append(dev)
            self._tasks.append(asyncio.create_task(self._read_loop(dev)))
        return len(new_devices)

    @staticmethod
    def _keyd_virtual_present() -> bool:
        import evdev
        from evdev import InputDevice

        for path in evdev.list_devices():
            try:
                dev = InputDevice(path)
            except (PermissionError, OSError):
                continue
            try:
                if KEYD_VIRTUAL_NAME in dev.name.lower():
                    return True
            finally:
                dev.close()
        return False

    async def _await_keyd_virtual(self) -> None:
        """Wait for keyd's uinput device before scanning.

        purple-x11.service has After=keyd.service, but keyd is Type=simple, so
        "started" means "forked", not "uinput device ready". Without this we
        race keyd's device creation and open a physical keyboard keyd grabs a
        moment later, which leaves us reading a device that emits nothing.
        Async, because this also runs on the event loop on every later rescan,
        where blocking would freeze the UI and the power button with it.
        """
        # Paid once. If keyd is configured but dead, re-waiting would add 10s to
        # every rescan; the watcher picks its device up from the path set if it
        # ever does appear.
        if self._keyd_timed_out or not KEYD_CONFIG_PATH.exists():
            return
        deadline = time.monotonic() + KEYD_WAIT_SECS
        while not self._keyd_virtual_present():
            if time.monotonic() >= deadline:
                self._keyd_timed_out = True
                self._diag("KBD SCAN: keyd virtual keyboard never appeared")
                return
            await asyncio.sleep(0.1)

    def _find_keyboards(self):
        """Find all real keyboard input devices.

        Some laptops expose two keyboard devices (e.g. AT Translated Set 2
        keyboard on two different event nodes). Which one delivers key events
        can change when USB devices are plugged/unplugged, so listen on all
        of them, just like PowerButtonReader listens on all power buttons.

        Must not be fooled by USB flash drives that expose HID interfaces with
        partial keyboard capabilities.

        A real keyboard has: all 26 letter keys, Enter, Space, at least one
        Shift, and EV_REP (auto-repeat). USB drive HID interfaces typically
        report some key capabilities but lack the full set or EV_REP.
        """
        import evdev
        from evdev import InputDevice

        _diag = self._diag_once

        letter_keys = set(range(KeyCode.KEY_A, KeyCode.KEY_Z + 1))
        required_keys = letter_keys | {
            KeyCode.KEY_ENTER,
            KeyCode.KEY_SPACE,
            KeyCode.KEY_LEFTSHIFT,
        }

        def _is_real_keyboard(dev):
            caps = dev.capabilities()
            key_caps = set(caps.get(evdev.ecodes.EV_KEY, []))
            return required_keys.issubset(key_caps) and evdev.ecodes.EV_REP in caps

        def _has_letter_keys(dev):
            return letter_keys.issubset(set(dev.capabilities().get(evdev.ecodes.EV_KEY, [])))

        def _gather(predicate, label):
            """Iterate by-id first (stable names), then all event nodes.

            Returns every device passing `predicate`. The keyd virtual keyboard
            is matched by the same strict predicate as any physical keyboard,
            so there is no keyd-specific branch here. Devices keyd has grabbed
            via EVIOCGRAB emit no events to other readers, so opening them
            alongside the virtual device is harmless: no key press can emerge
            from two paths at once.
            """
            found = []
            seen_paths = set()

            by_id = Path("/dev/input/by-id")
            if by_id.exists():
                for link in sorted(by_id.iterdir()):
                    name = link.name.lower()
                    if "kbd" not in name and "keyboard" not in name:
                        continue
                    try:
                        real_path = str(link.resolve())
                        if real_path in seen_paths:
                            continue
                        dev = InputDevice(real_path)
                    except (PermissionError, OSError):
                        continue
                    if predicate(dev):
                        _diag(f"KBD SCAN: {label} via by-id: {real_path} ({dev.name})")
                        found.append(dev)
                        seen_paths.add(real_path)
                    else:
                        dev.close()

            for dev_path in sorted(evdev.list_devices()):
                if dev_path in seen_paths:
                    continue
                try:
                    dev = InputDevice(dev_path)
                except (PermissionError, OSError):
                    continue
                if predicate(dev):
                    _diag(f"KBD SCAN: {label} via scan: {dev_path} ({dev.name})")
                    found.append(dev)
                    seen_paths.add(dev_path)
                else:
                    # Only keyboard-ish rejects are worth a line. Logging every
                    # touchpad and lid switch would push the real answer out of
                    # the parent menu's diagnostics view, which shows 10 lines.
                    try:
                        if _has_letter_keys(dev):
                            _diag(f"KBD SCAN: rejected {dev_path} ({dev.name})")
                    except OSError:
                        pass  # Node vanished mid-scan; still needs the close below
                    dev.close()

            return found

        found = _gather(_is_real_keyboard, "strict")
        if found:
            _diag(f"KBD SCAN: listening on {len(found)} keyboard device(s)")
            self._warn_if_virtual_only(found)
            return found

        # Loose fallback: some keyboards (e.g. Apple SPI in Touch Bar Macs)
        # lack EV_REP but are still the user's only keyboard.
        _diag("KBD SCAN: no strict matches, falling back to loose match")
        found = _gather(_has_letter_keys, "loose")
        if found:
            _diag(f"KBD SCAN: {len(found)} device(s) via loose match")
            self._warn_if_virtual_only(found)
        return found

    @staticmethod
    def _has_physical(devices) -> bool:
        return any(KEYD_VIRTUAL_NAME not in d.name.lower() for d in devices)

    def keyboard_missing(self) -> bool:
        """No key has ever arrived and only keyd's own device is open."""
        return not self._got_first_event and not self._has_physical(self._devices)

    def _warn_if_virtual_only(self, found) -> None:
        """keyd's uinput device passes every keyboard check even when no
        physical keyboard exists, so a scan can look healthy on a machine that
        can never receive a keypress. Record it: nothing else would show it."""
        if self._has_physical(found):
            return
        self._diag_once(
            "KBD SCAN: WARNING only the keyd virtual keyboard found, "
            "no physical keyboard enumerated"
        )


# =============================================================================
# PowerButtonReader
# =============================================================================


@dataclass
class PowerButtonEvent:
    """A high-level power button event.

    Attributes:
        action: "tap" (short press) or "hold" (held for threshold)
        timestamp: Monotonic timestamp of the original press
    """
    action: str  # "tap" or "hold"
    timestamp: float


class PowerButtonReader:
    """
    Reads power button events from evdev and detects tap vs hold.

    Some firmware reports one press on both ACPI buttons, or twice on one
    (HP Stream 11), so presses closer than PRESS_DEBOUNCE_SECS count once;
    otherwise the second copy confirms the shutdown prompt the first opened.

    Hold detection uses asyncio timers, independent of the app's render loop.
    This ensures reliable detection even if the app is stalled.

    Usage:
        async def handle_power(event: PowerButtonEvent):
            print(f"Power {event.action}")

        reader = PowerButtonReader(handle_power, hold_seconds=3)
        await reader.start()
    """

    def __init__(self, callback: Callable[[PowerButtonEvent], Awaitable[None]],
                 hold_seconds: float = 3, on_down: Optional[Callable[[], None]] = None):
        self._callback = callback
        self._on_down = on_down
        self.hold_seconds = hold_seconds
        self.held_since: Optional[float] = None  # time.time() of a press still short of a hold
        self._devices: list = []  # All power button evdev devices
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._watcher_task: Optional[asyncio.Task] = None
        self._known_device_paths: set = set()
        self._rescan_wanted = False  # Consumed by _watch_devices
        self._logged_once: set = set()  # Diag lines already written
        self._hold_task: Optional[asyncio.Task] = None
        self._press_time: Optional[float] = None
        self._last_press = float("-inf")

    PRESS_DEBOUNCE_SECS = 1.0

    _device_paths = staticmethod(_list_input_paths)

    def _diag_once(self, msg: str) -> None:
        """Log identical diag lines once. The log is always-on to disk and a
        flapping node re-runs scans every couple of seconds, so repeats would
        grow it unbounded for as long as the hardware is bad."""
        from .power_manager import _power_log
        if msg not in self._logged_once:
            self._logged_once.add(msg)
            _power_log(msg)

    @property
    def _device(self):
        """Primary device (for backward compat with init logging)."""
        return self._devices[0] if self._devices else None

    async def start(self) -> None:
        """Start reading power button events in background."""
        # Snapshot before the scan, never after: a device that enumerates
        # while we scan must not land in the baseline as already known.
        self._known_device_paths = self._device_paths()
        # list() so appends can't mutate a scan result the caller still holds
        self._devices = list(self._find_power_buttons())

        if not self._devices:
            logger.info("PowerButtonReader: no power button device found yet "
                        "(OK on desktops), watching for one")

        for dev in self._devices:
            logger.info(f"PowerButtonReader: listening on {dev.path} ({dev.name})")

        self._running = True
        for dev in self._devices:
            self._tasks.append(asyncio.create_task(self._read_loop(dev)))
        self._watcher_task = asyncio.create_task(self._watch_devices())

    async def stop(self) -> None:
        """Stop reading and release all devices."""
        self._running = False
        self._cancel_hold_task()

        if self._watcher_task:
            self._watcher_task.cancel()
            try:
                await asyncio.wait_for(self._watcher_task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            self._watcher_task = None

        # Close all devices first to unblock async_read_loop()
        for dev in self._devices:
            try:
                dev.close()
            except Exception:
                pass
        self._devices = []

        for task in self._tasks:
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        self._tasks = []

        logger.info("PowerButtonReader: stopped")

    async def _watch_devices(self) -> None:
        """Adopt power buttons that appear after startup.

        The ACPI button devices (LNXPWRBN, PNP0C0C) can enumerate or become
        readable after our one startup scan, leaving the power menu dead for
        the whole session. Same failure class the keyboard watcher covers.

        A path-set change triggers a rescan. While we hold no device at all,
        rescans also fire on a doubling backoff (a present-but-unreadable node
        sits behind a stable path set the watch alone would never revisit);
        unbounded doubling keeps a desktop with no power button near-silent.
        """
        interval = SILENT_RESCAN_FIRST_SECS
        deadline = time.monotonic() + interval
        try:
            while self._running:
                await asyncio.sleep(DEVICE_POLL_SECS)
                if not self._running:
                    return

                if not self._devices and time.monotonic() >= deadline:
                    deadline = time.monotonic() + interval
                    interval *= 2
                    self._rescan_wanted = True

                paths = self._device_paths()
                if paths != self._known_device_paths:
                    self._known_device_paths = paths
                    self._rescan_wanted = True

                if not self._rescan_wanted:
                    continue
                self._rescan_wanted = False
                try:
                    self._adopt_new_buttons()
                except Exception as e:
                    # The flag is all that reopens the gate if the path set
                    # never changes again, so put it back on failure.
                    self._rescan_wanted = True
                    self._diag_once(f"POWER WATCHER: adopt failed: {e}")
        except asyncio.CancelledError:
            return

    def _adopt_new_buttons(self) -> None:
        """Open and start reading every power button we aren't already reading."""
        active_paths = {d.path for d in self._devices}
        found = self._find_power_buttons()

        new_devices = [d for d in found if d.path not in active_paths]
        for d in found:
            if d.path in active_paths:
                d.close()  # Already being read on another handle

        self._tasks = [t for t in self._tasks if not t.done()]
        for dev in new_devices:
            self._diag_once(f"POWER ADOPT: {dev.path} ({dev.name})")
            logger.info(f"PowerButtonReader: adopted {dev.path} ({dev.name})")
            self._devices.append(dev)
            self._tasks.append(asyncio.create_task(self._read_loop(dev)))

    def _cancel_hold_task(self) -> None:
        self.held_since = None
        if self._hold_task and not self._hold_task.done():
            self._hold_task.cancel()
        self._hold_task = None

    async def _hold_timer(self) -> None:
        """Wait for hold threshold, then emit hold event."""
        try:
            await asyncio.sleep(self.hold_seconds)
            # Held long enough: emit hold
            self.held_since = None
            if self._press_time is not None:
                await self._callback(PowerButtonEvent(
                    action="hold",
                    timestamp=self._press_time,
                ))
                self._press_time = None  # Prevent tap on late release
        except asyncio.CancelledError:
            pass

    async def _read_loop(self, device) -> None:
        """Main event reading loop for one power button device."""
        from .power_manager import _power_log
        self._diag_once(f"POWER READ LOOP: starting on {device.path} ({device.name})")
        event_count = 0
        try:
            async for event in device.async_read_loop():
                if not self._running:
                    self._diag_once("POWER READ LOOP: stopped (_running=False)")
                    break

                event_count += 1
                # Log first few events to confirm device is alive
                if event_count <= 5:
                    _power_log(f"POWER READ LOOP: event #{event_count} type={event.type} "
                               f"code={event.code} value={event.value}")

                if event.type == EV_KEY and event.code == KeyCode.KEY_POWER:
                    _power_log(f"POWER KEY: {device.path} value={event.value} (1=press, 0=release)")
                    if event.value == 1:  # press
                        if event.timestamp() - self._last_press < self.PRESS_DEBOUNCE_SECS:
                            _power_log("POWER KEY: ignored, same press as the last one")
                            continue
                        self._last_press = event.timestamp()
                        self._press_time = event.timestamp()
                        self._cancel_hold_task()
                        self._hold_task = asyncio.create_task(self._hold_timer())
                        self.held_since = time.time()
                        if self._on_down:
                            self._on_down()
                    elif event.value == 0:  # release
                        if self._hold_task and not self._hold_task.done():
                            # Released before hold threshold: tap
                            self._cancel_hold_task()
                            if self._press_time is not None:
                                await self._callback(PowerButtonEvent(
                                    action="tap",
                                    timestamp=self._press_time,
                                ))
                        self._press_time = None

        except asyncio.CancelledError:
            self._diag_once("POWER READ LOOP: cancelled")
        except OSError as e:
            self._diag_once(f"POWER READ LOOP: OSError (device closed?): {e}")
        except Exception as e:
            self._diag_once(f"POWER READ LOOP: unexpected error: {e}")
            logger.error(f"PowerButtonReader error: {e}")
        else:
            self._diag_once(f"POWER READ LOOP: exited normally after {event_count} events")

        # Device lost while we're still supposed to be running: hand it to the
        # watcher so a recreated node is re-adopted (same pattern as EvdevReader).
        if self._running:
            self._devices = [d for d in self._devices if d.path != device.path]
            try:
                device.close()
            except Exception:
                pass
            self._rescan_wanted = True
            self._diag_once(f"POWER READ LOOP: {device.path} lost, watcher will rescan")

    def _find_power_buttons(self):
        """Find all dedicated power button input devices.

        Linux often exposes two ACPI power buttons (LNXPWRBN and PNP0C0C).
        Only one receives the physical press, but which one varies by hardware.
        Listen on all dedicated ones to be safe.
        """
        import evdev
        from evdev import InputDevice

        dedicated = []   # Few keys (dedicated power button devices)
        keyboards = []   # Many keys (keyboards that also have KEY_POWER)

        for dev_path in sorted(evdev.list_devices()):
            try:
                dev = InputDevice(dev_path)
                caps = dev.capabilities().get(evdev.ecodes.EV_KEY, [])
                if evdev.ecodes.KEY_POWER in caps:
                    n_keys = len(caps)
                    self._diag_once(f"POWER SCAN: {dev_path} name={dev.name!r} keys={n_keys}")
                    if n_keys < 20:
                        dedicated.append(dev)
                    else:
                        keyboards.append(dev)
                else:
                    dev.close()
            except (PermissionError, OSError) as e:
                self._diag_once(f"POWER SCAN: {dev_path} error: {e}")
                continue

        if not dedicated and not keyboards:
            self._diag_once("POWER SCAN: no devices with KEY_POWER found")
            return []

        # Use all dedicated power button devices (listen on all of them).
        # Only fall back to keyboards if no dedicated device exists.
        if dedicated:
            for dev in keyboards:
                dev.close()
            chosen = dedicated
        else:
            chosen = keyboards

        for dev in chosen:
            self._diag_once(f"POWER SCAN: will listen on {dev.path} ({dev.name})")

            # Test if another process has an exclusive grab
            try:
                import fcntl
                EVIOCGRAB = 0x40044590
                fcntl.ioctl(dev.fd, EVIOCGRAB, 1)
                fcntl.ioctl(dev.fd, EVIOCGRAB, 0)
                self._diag_once(f"POWER GRAB TEST: {dev.path} NOT grabbed")
            except OSError as e:
                self._diag_once(f"POWER GRAB TEST: {dev.path} IS grabbed: {e}")

        return chosen


# =============================================================================
# Lid Switch Reader (evdev)
# =============================================================================

@dataclass
class LidSwitchEvent:
    """A lid switch event.

    Attributes:
        is_open: True if lid was opened, False if closed
        timestamp: Monotonic timestamp of the event
    """
    is_open: bool
    timestamp: float


class LidSwitchReader:
    """
    Reads lid switch events from evdev for instant lid open/close detection.

    Uses the kernel's SW_LID switch event (same mechanism systemd-logind uses).
    Falls back gracefully if no lid switch device is found (desktops, some hardware).

    Also reads the initial lid state on start so we don't miss a lid that's
    already closed when the app launches.

    Usage:
        async def handle_lid(event: LidSwitchEvent):
            if event.is_open:
                wake_up()
            else:
                show_sleep_face()

        reader = LidSwitchReader(handle_lid)
        await reader.start()
    """

    def __init__(self, callback: Callable[[LidSwitchEvent], Awaitable[None]]):
        self._callback = callback
        self._device = None
        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        """Start reading lid switch events in background."""
        self._device = self._find_lid_switch()

        if self._device is None:
            logger.info("LidSwitchReader: no lid switch device found (OK on desktops)")
            return

        logger.info(f"LidSwitchReader: using {self._device.path} ({self._device.name})")

        # Read initial state so we catch "lid already closed at boot"
        try:
            import fcntl
            # EVIOCGSW(len) = _IOC(_IOC_READ, 'E', 0x1b, len)
            EVIOCGSW = 0x8001451b  # _IOR('E', 0x1b, 1 byte)
            buf = bytearray(1)
            fcntl.ioctl(self._device.fd, EVIOCGSW, buf)
            lid_closed = bool(buf[0] & (1 << SW_LID))
            if lid_closed:
                await self._callback(LidSwitchEvent(
                    is_open=False,
                    timestamp=time.monotonic(),
                ))
        except Exception:
            pass  # Non-critical, we'll get events going forward

        self._running = True
        self._task = asyncio.create_task(self._read_loop())

    async def stop(self) -> None:
        """Stop reading and release the device."""
        self._running = False

        if self._task:
            self._task.cancel()
            if self._device:
                self._device.close()
                self._device = None
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            self._task = None
        elif self._device:
            self._device.close()
            self._device = None

        logger.info("LidSwitchReader: stopped")

    async def _read_loop(self) -> None:
        """Main event reading loop."""
        try:
            async for event in self._device.async_read_loop():
                if not self._running:
                    break

                if event.type == EV_SW and event.code == SW_LID:
                    # value 1 = lid closed, value 0 = lid open
                    await self._callback(LidSwitchEvent(
                        is_open=(event.value == 0),
                        timestamp=event.timestamp(),
                    ))

        except asyncio.CancelledError:
            pass
        except OSError:
            # Device was closed (normal during shutdown)
            pass
        except Exception as e:
            logger.error(f"LidSwitchReader error: {e}")

    def _find_lid_switch(self):
        """Find the lid switch input device."""
        import evdev
        from evdev import InputDevice

        for dev_path in sorted(evdev.list_devices()):
            try:
                dev = InputDevice(dev_path)
                sw_caps = dev.capabilities().get(evdev.ecodes.EV_SW, [])
                if evdev.ecodes.SW_LID in sw_caps:
                    return dev
            except (PermissionError, OSError):
                continue

        return None


# =============================================================================
# Utility
# =============================================================================

def check_evdev_available() -> None:
    """
    Verify evdev is available. Raises RuntimeError with helpful message if not.

    Call this at app startup to fail fast with a clear error.
    """
    try:
        import evdev
    except ImportError as e:
        logger.error(f"evdev import failed: {e}")
        raise RuntimeError(
            "Purple Computer needs to be set up before it can run.\n\n"
            f"Please contact {SUPPORT_EMAIL} for help.\n\n"
            "(Technical: evdev library not installed)"
        )

    try:
        devices = evdev.list_devices()
    except PermissionError as e:
        logger.error(f"Permission denied accessing input devices: {e}")
        raise RuntimeError(
            "Purple Computer doesn't have permission to use the keyboard.\n\n"
            "Please restart your Purple Computer. If this keeps happening,\n"
            f"contact {SUPPORT_EMAIL}\n\n"
            "(Technical: user not in 'input' group)"
        )

    if not devices:
        logger.error("No input devices found")
        raise RuntimeError(
            "Could not find your keyboard.\n"
            "Please make sure a keyboard is connected.\n\n"
            f"If this keeps happening, contact {SUPPORT_EMAIL}"
        )
