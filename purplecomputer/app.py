"""Purple Computer: the app shell.

One asyncio loop runs everything: the evdev readers, the timers, the demo
player, and a render task that repaints the whole screen whenever something
invalidated it (at most 60 times a second, usually zero). Input arrives as
KeyActions from KeyboardStateMachine and is dispatched to the top overlay if
any, else to the active room. Rooms and overlays are plain objects with
``handle(action)`` and ``draw(g, rect)``; there is no widget tree.
"""

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import pygame

from . import boot_log
from .frame_stats import FrameStats
from . import palette as P
from . import printing, stay_awake
from .constants import (
    CANVAS_COLS, CANVAS_ROWS, GROWNUP_HOLD_S, ICON_GROWNUPS, ICON_POWER, ICON_BATTERY_CHARGING, ICON_BATTERY_EMPTY, ICON_BATTERY_FULL,
    ICON_BATTERY_HIGH, ICON_BATTERY_LOW, ICON_BATTERY_MED, ICON_COMPUTER, ICON_MENU,
    ICON_USB, ICON_VOLUME_OFF, LIVE_AUDIO_MARKER, STICKY_SHIFT_GRACE,
    UI_READY_MARKER, VOLUME_DEFAULT, is_debug, is_live_boot,
    is_usb_cached, is_usb_needed, is_usb_present, is_usb_reinserted,
)
from .gfx import Gfx, _Cache, rgb
from .press import ARROWS
from .rooms import ROOM_CLASSES, ROOM_NAMES
from .input import EvdevReader, LidSwitchReader, PowerButtonReader, RawKeyEvent, check_evdev_available, chime_skip_key_held
from .keyboard import (
    CharacterAction, ControlAction, InputFloodGuard, KeyboardStateMachine, NavigationAction, RoomAction,
    ShiftAction,
    detect_keyboard_mode,
)
from .palette import ASDF_ROW, QWERTY_ROW, ZXCV_ROW, get_key_color
from .timeline import HISTORY_BUDGET, KEY_HISTORY_BUDGET, RoomTimeline, tidy_in_background
from .audio import VOLUME_TOP, adjacent_volume, effective_volume, snap_volume, volume_badge, volume_step
from .color_recipe import draw_color_cap
from .ui import (CANCELLED, DOWN, LEFT, RIGHT, UP, HOLD_BAR_EM, HOLD_NUDGE_SECONDS, KID_MATH_REMAP, Overlay, Timers, Toast, draw_arrow_chip, draw_hold_bar,
                 draw_key, draw_keycap, draw_label, draw_level)

PRINTER_CHECK_S = 2.0  # one stat of the setup script's status file
PRINTER_NEWS = {printing.NONE: "Printer unplugged", printing.SETTING_UP: "Getting the printer ready",
                printing.READY: "The printer is ready. Press Esc, then P"}
ARROW_GLYPHS = {"left": LEFT, "up": UP, "down": DOWN, "right": RIGHT}
ARROW_LIT_S = 0.35            # outlasts the 250ms key-repeat delay, so a held arrow stays lit
_EDIT_KEYS = {"home", "end", "page_up", "page_down"}
LETTER_HOLD = 0.5             # a letter held this long shows the mix badge
GROWNUP_BAR_AFTER_S = 1.5     # a grown-up hold's bar waits past a kid's press, then shows a parent it's working
CARET_BLINK_S = 0.53          # the classic terminal half-second
FRAME_S = 1 / 60
IDLE_POLL_S = 0.1             # an idle screen still answers window events (the parent terminal closing) this fast
FRAME_GAP_VH = 0.8            # gap between the viewport units and the frame line
SIDE_MARGIN_VW = 6            # air beside the frame
TITLE_STRIP_VH = 8            # air above the frame: computer name, title, battery
STATUS_STRIP_VH = 12          # air below the frame: keyboard note, room tabs, code panel arrow hint
STATUS_TEXT_VH = 4.5          # the status strip hugs the bottom edge
TIMELINE_DEBOUNCE_S = 0.5     # a Time Travel step once play pauses this long,
TIMELINE_MAX_WAIT_S = 2.0     # or this often through steady play
LEGEND_KEY_VH = 1.3           # key size on the sticker keyboard in the bottom-left corner
LEGEND_POP_VH = 1.67          # letter size on the last key pressed, which pops out to fit it
LEGEND_POP_S = 2.0            # a popped key that isn't the loaded color drops back after this
LEGEND_ROWS = ((list("1234567890-="), 0), (QWERTY_ROW, 0.5), (ASDF_ROW, 1), (ZXCV_ROW, 1.5))   # even half-key stagger
JUMP_TAG = "jump"             # tags a step that replaced the room in one go (clear, open, a Time Travel landing)
SCRUB_TICK_S = 1 / 30
MAX_CODE_LINES = 200          # code lines kept with a room's state (Time Travel, saves)
SAVE_FLASH_S = 0.45           # the camera-flash fade over the frame when a save lands
SAVE_THUMB_VH = 7             # height of the saved picture in its toast


def _key_for_color(color: str | None) -> str | None:
    """Looked up live: a family theme recolors the keys after import."""
    return next((k for row, _ in LEGEND_ROWS for k in row if color and get_key_color(k).lower() == color.lower()), None)


def _battery_icon(pct: int, charging: bool) -> str:
    if charging:
        return ICON_BATTERY_CHARGING
    for level, icon in ((70, ICON_BATTERY_FULL), (50, ICON_BATTERY_HIGH), (30, ICON_BATTERY_MED),
                        (10, ICON_BATTERY_LOW)):
        if pct >= level:
            return icon
    return ICON_BATTERY_EMPTY


def _is_shortcut(action) -> bool:
    """A Ctrl or Cmd letter, or Home, End and the Page keys: only a room that edits text takes them."""
    if isinstance(action, CharacterAction):
        return action.ctrl_held or action.cmd_held
    return isinstance(action, ControlAction) and action.action in _EDIT_KEYS


class _Offscreen:
    """The app as an off-screen copy of a room sees it, so drawing a save never touches the screen's panels or legend."""

    active_room = None

    def __init__(self, app):
        self._app = app

    def __getattr__(self, name):
        return getattr(self._app, name)

    def invalidate(self, *_):
        pass

    def repaint(self, fn):
        pass

    def set_panel(self, panel):
        pass

    def set_legend(self, *_, **__):
        pass


class PurpleApp:
    def __init__(self, headless=False, windowed=False, size=None):
        boot_log.heartbeat("PurpleApp.__init__ begin")
        self.g = Gfx(size=size, headless=headless, windowed=windowed)
        self.timers = Timers()
        self.running = True
        self.headless = headless
        self.audio_ok = None
        self.volume_level = VOLUME_DEFAULT
        self._volume_before_mute = VOLUME_DEFAULT
        self._volume_chosen = True  # False only until the first boot's sound check, or a person, settles the volume
        self._sound_check_running = False
        self._volume_lock = None
        self._toasts: list[Toast] = []
        self._hold_nudge = None
        self._hold_nudge_timer = None
        self._overlays: list[Overlay] = []
        self.partial_redraws = False    # animations redraw only their part of the screen: off until measured (guides/admin-menu.md)
        self._family_rooms: dict = {}  # room key -> its FamilyRoom, kept running while hidden
        self._littles_mode = None
        self._code_panel_enabled = True
        self._code_panel_active = False
        self._music_looping_enabled = True
        self._music_note_names_enabled = True
        self._escape_consumed_by_mode = False
        self._escape_triggered_long_hold = False
        self._escape_pressed_on = None  # the overlay on top when Esc went down
        self._escape_hold_timer = None
        self._escape_down_at = None
        self._backslash_hold_timer = self._grownup_ring = None
        self._lit_arrow = self._lit_arrow_timer = None
        self._held_char = self.held_letter = self._letter_hold_timer = None
        self._sticky_shift_timer = None
        self._evdev_reader = self._power_button_reader = self._lid_switch_reader = None
        self._frame_stats = FrameStats(self.g)
        self._wake = self._loop_thread = None   # set by the render loop; invalidate() wakes it
        self._lid_close_time = None
        self._lid_was_closed_for = 0
        self._bye_screen_active = False
        self._app_suspended = False
        self._idle_inhibitors: set = set()
        self._stay_awake = False
        self._idle_timer = self._audio_idle_timer = None
        self._demo_player = self._demo_task = None
        self._code_task = None
        self._timelines = {r: RoomTimeline(r) for r in ROOM_NAMES}
        self._code_lines = {r: [] for r in ROOM_NAMES}
        from .key_save import KeySave
        self.key_save = KeySave(self)
        self._usb_gone_noted = False
        self._timeline_pending: dict = {}
        self._timeline_timer = None
        self._timeline_restored: set = set()
        self._time_travel = None
        self._saved_digest: dict = {}  # room -> digest of what's on screen while it is still the saved work
        self._save_flash_at = None
        self.save_pictures = _Cache(limit=48)  # Open's pictures; saves never change, the theme only when packs do
        self._last_evdev_time = time.monotonic()
        self._keyboard_state_machine = KeyboardStateMachine(edit_keys=True)
        self._keyboard_state_machine.on_sticky_shift_change(self._on_sticky_shift_change)
        self._input_flood_guard = InputFloodGuard(repeats_only=True)
        if os.environ.get("PURPLE_NO_EVDEV") != "1":
            detect_keyboard_mode()
        from . import pack_arrivals
        pack_arrivals.settle()
        self._arrivals_seen = None
        self._offering_packs = self._reading_packs = self._looking_for_packs = False
        from . import theme
        theme.apply(theme.find())
        self.rooms = {c.name: c(self) for c in ROOM_CLASSES}
        self._panel = None          # bottom panel: code / loop inside the viewport, time in the status strip
        self._legend_key = self._legend_fade = None
        self._legend_visible = True
        self._computer_name = None
        self._frame_note = None
        self._printer_seen = (None, printing.status())  # (file stamp, status) from the last check
        self._load_settings()
        boot_log.heartbeat("PurpleApp.__init__ complete")

    # ------------------------------------------------------------------ settings
    def _load_settings(self):
        from .settings import (get_all_caps, get_code_panel, get_littles_mode, get_music_looping, get_music_note_names,
                               get_rooms_off, get_volume_level, get_volume_lock)
        self.g.all_caps = get_all_caps()
        self._rooms_off = set(get_rooms_off(tuple(c.name for c in ROOM_CLASSES if c.STARTS_OFF)))
        saved_volume = get_volume_level()
        self._volume_chosen = saved_volume is not None
        self.volume_level = VOLUME_DEFAULT if saved_volume is None else snap_volume(saved_volume)
        self._volume_lock = get_volume_lock()
        saved = get_littles_mode()
        if saved:
            self._littles_mode = saved
            self._code_panel_enabled = self._music_looping_enabled = self._music_note_names_enabled = False
            self.active_room = {"music": "music", "music_noscreen": "music", "art": "art"}.get(saved, "music")
        else:
            self._code_panel_enabled = get_code_panel()
            self._music_looping_enabled = get_music_looping()
            self._music_note_names_enabled = get_music_note_names()
            self.active_room = self.kid_rooms[0]

    # ------------------------------------------------------------------ lifecycle
    def run(self):
        asyncio.run(self._main())

    async def _main(self):
        self.timers.bind(asyncio.get_running_loop())
        boot_log.heartbeat("main loop begin")
        from .power_manager import set_logind_power_key
        set_logind_power_key("ignore")
        self.room.on_enter()
        self.timeline_restore(self.active_room)
        self._apply_volume_system()
        from . import tts
        tts.set_muted(self._effective_volume() == 0)
        await self._start_readers()
        if self._evdev_reader:
            from .input import NO_KEYBOARD_SCREEN_SECS
            self.timers.after(NO_KEYBOARD_SCREEN_SECS, self._check_keyboard)
        if os.environ.get("PURPLE_DEV_MODE") != "1":
            demo = os.environ.get("PURPLE_SLEEP_DEMO")
            self._idle_timer = self.timers.every(1.0 if demo else 5.0, self._check_idle_state)
            if demo:
                from .power_manager import (BATTERY_IDLE_SHUTDOWN, BATTERY_IDLE_SLEEP, CHARGER_IDLE_SHUTDOWN,
                                            CHARGER_IDLE_SLEEP)
                self.notify(f"Demo: sleep@{BATTERY_IDLE_SLEEP}s/{CHARGER_IDLE_SLEEP}s, "
                            f"shutdown@{BATTERY_IDLE_SHUTDOWN}s/{CHARGER_IDLE_SHUTDOWN}s", timeout=5)
        self._arm_audio_idle_timer()
        if "purple.inputtest=1" in _read("/proc/cmdline"):
            self._debug_no_input_received = False
            self.timers.after(60.0, self._debug_exit_on_no_input)
        if os.environ.get("PURPLE_DEMO_AUTOSTART"):
            default_preroll = "0" if os.environ.get("PURPLE_RECORD_GO_FILE") else "5"
            self.timers.after(float(os.environ.get("PURPLE_DEMO_PREROLL", default_preroll)), self.start_demo)
        if is_live_boot():
            from . import old_install
            old_install.start()
        self._tidy_history()
        if os.environ.get("PURPLE_DEV_MODE") != "1" and is_live_boot():
            from .rooms.sleep_screen import LiveBootSplash
            self.push(LiveBootSplash(self))
        if not is_live_boot():
            from . import kids
            kids.ask_at_boot(self)
        self._screenshot_timer = None
        if os.environ.get("PURPLE_DEV_MODE") == "1":
            self._screenshot_timer = self.timers.every(0.2, self._check_screenshot_trigger)
        if os.environ.get("PURPLE_NO_AUDIO") == "1":
            self.audio_ok = False
        else:
            self._start_mixer_warmup()
            self._start_sound_check()
        if not is_live_boot() and os.path.exists(LIVE_AUDIO_MARKER):
            self.timers.after(30.0, self._check_first_boot_audio)
        self.timers.every(PRINTER_CHECK_S, self._check_printer)
        self.timers.every(1.0, self._check_pack_arrivals)
        self._usb_text = None
        self._usb_timer = self.timers.every(1.0, self._tick_usb) if is_live_boot() else None
        self._battery_timer = self.timers.every(30.0, self.invalidate)
        self.timers.every(CARET_BLINK_S / 4, lambda: self.g.blink(CARET_BLINK_S))
        boot_log.heartbeat("main loop ready")
        try:
            await self._render_loop()
        finally:
            await self._shutdown()

    async def _start_readers(self):
        if os.environ.get("PURPLE_NO_EVDEV") == "1":
            return
        from .power_manager import POWER_HOLD_SHUTDOWN, _power_log
        self._evdev_reader = EvdevReader(callback=self._handle_raw_key_event, grab=not is_debug(),
                                         on_ignored_key=self._record_user_activity)
        await self._evdev_reader.start()
        try:
            self._power_button_reader = PowerButtonReader(callback=self._handle_power_button_event,
                                                          hold_seconds=POWER_HOLD_SHUTDOWN, on_down=self._watch_grownup_hold)
            await self._power_button_reader.start()
            for dev in self._power_button_reader._devices:
                _power_log(f"POWER BUTTON INIT: listening on {dev.path} ({dev.name})")
        except Exception as e:
            _power_log(f"POWER BUTTON INIT: start failed: {e}")
            self._power_button_reader = None
        try:
            self._lid_switch_reader = LidSwitchReader(callback=self._handle_lid_switch_event)
            await self._lid_switch_reader.start()
        except Exception:
            self._lid_switch_reader = None

    async def _render_loop(self):
        from .sdl_input import pump
        self._wake, self._loop_thread = asyncio.Event(), threading.get_ident()
        first = True
        while self.running:
            tick = time.monotonic()
            for raw in pump(self.g):
                if raw is None:
                    self.exit()
                elif self._sdl_is_keyboard:
                    await self._handle_raw_key_event(raw)
            if self._expire_toasts():
                self.g.dirty = True
            if self._save_flash_at is not None:
                self.g.dirty = True
            patches, self.g.patches = self.g.patches, []
            if self.g.dirty or patches:
                full, self.g.dirty = self.g.dirty, False   # before drawing, so a request made mid-frame gets its own frame
                start = time.monotonic()
                if full:
                    self._draw()
                else:
                    rects = [r for r in (fn() for fn in patches) if r]
                drawn = time.monotonic()
                if full:
                    self.g.present()
                elif rects:
                    self.g.present(rects[0].unionall(rects[1:]))
                self._frame_stats.frame(start, drawn, time.monotonic(), self.room.name if full else f"{self.room.name}:part")
                if self._frame_note:
                    boot_log.heartbeat(f"frame drawn {self._frame_note}")
                    self._frame_note = None
                if first:
                    first = False
                    self._mark_ui_ready()
            await asyncio.sleep(max(0.0, FRAME_S - (time.monotonic() - tick)))
            await self._idle(tick)

    async def _idle(self, since: float):
        """Sleep until something asks for a frame, a toast is due to go, or the next window-event poll."""
        self._wake.clear()
        if self.g.dirty or self.g.patches or self._save_flash_at is not None or not self.running:
            return
        until = since + (FRAME_S if self._sdl_is_keyboard else IDLE_POLL_S)
        if self._toasts:
            until = min(until, min(t.expires for t in self._toasts))
        wait = until - time.monotonic()
        if wait <= 0:
            return
        try:
            await asyncio.wait_for(self._wake.wait(), wait)
        except asyncio.TimeoutError:
            pass

    @property
    def _sdl_is_keyboard(self) -> bool:
        """Without evdev, keys arrive through SDL's window events (dev machines)."""
        return self._evdev_reader is None

    def _wake_loop(self):
        if self._wake is None:
            return
        if threading.get_ident() == self._loop_thread:
            self._wake.set()
        else:
            self.timers.call_from_thread(self._wake.set)

    def note_next_frame(self, why: str):
        """Log the next frame that reaches the screen (screen-went-black reports)."""
        self._frame_note = why
        self.invalidate()

    def _mark_ui_ready(self):
        boot_log.mark_first_render()
        try:
            Path(UI_READY_MARKER).touch()
        except OSError:
            pass
        ready_file = os.environ.get("PURPLE_RECORD_READY_FILE")
        if ready_file:
            try:
                Path(ready_file).write_text("ready")
            except OSError:
                pass
        from .rooms.parent_menu import apply_saved_display_settings
        self.timers.after(0.5, apply_saved_display_settings)

    def exit(self):
        self.running = False
        if self._wake is not None:   # signal handlers run on the loop thread mid-poll: only the threadsafe path interrupts it
            self.timers.call_from_thread(self._wake.set)

    async def _shutdown(self):
        self._timeline_flush()
        self.timers.stop_all()   # the loop keeps running while readers stop: a tick would draw on a closed display
        for reader in (self._evdev_reader, self._power_button_reader, self._lid_switch_reader):
            if reader:
                try:
                    await reader.stop()
                except Exception:
                    pass
        try:
            if pygame.mixer.get_init():
                t = threading.Thread(target=pygame.mixer.quit, daemon=True)
                t.start()
                t.join(timeout=1.0)
        except Exception:
            pass
        pygame.display.quit()

    def invalidate(self, *_):
        self.g.dirty = True
        self._wake_loop()

    def repaint(self, fn, over=None):
        """Redraw only what `fn()` paints, the screen rect it returns, instead of the whole screen: for a room
        animating inside itself, or `over` it (an overlay, or "hold" for the hold bar). Anything else drawn over
        it, or a full redraw already due, redraws it all."""
        if (self.g.dirty or any(o.covers_room for o in self._overlays if o is not over) or self._toasts
                or self._save_flash_at is not None or (over != "hold" and (self.hold_progress() or self._hold_nudge
                                                                           or self._panel is not None or self.viewport_panel()))):
            return self.invalidate()
        self.g.patches.append(fn)
        self._wake_loop()

    def animate(self, fn, over=None):
        """An animation's next frame: `repaint(fn, over)` while partial redraws are on, else the whole screen."""
        if self.partial_redraws:
            return self.repaint(fn, over)
        self.invalidate()

    def room_patch(self):
        """The room's part of the screen alone, for repaint: all an animation inside the room changes."""
        g, vp = self.g, self._viewport_rect()
        content = self.content_rect(vp)
        g.surface.set_clip(content.clip(self._frame_rect(vp).inflate(-4, -4)))
        g.rect(P.SURFACE, content)
        self.room.draw(g, content)
        self._draw_arrow_chip()
        g.surface.set_clip(None)
        return content

    def _hold_bar(self):
        """(strip, progress, label) of the hold bar while it shows: over the open panel, or the room's whole footer
        (at least the bar's own height, so it is one size in every room), down to the frame's border so it sits
        centered between its line and the border."""
        hold = self.hold_progress()
        bar = hold[:2] if hold and hold[0] > 0 else \
            (0, self._hold_nudge) if self._hold_nudge and not hold else None
        if not bar:
            return None
        vp = self._viewport_rect()
        top = self.content_rect(vp).bottom if self.viewport_panel() else vp.bottom - max(self.room.footer_h(self.g), self.g.em(HOLD_BAR_EM))
        return pygame.Rect(vp.x, top, vp.w, self._frame_rect(vp).inflate(-4, -4).bottom - top), *bar

    def hold_bar_patch(self):
        """The hold bar alone, for repaint, as it fills."""
        bar = self._hold_bar()
        if bar is None:
            return None
        draw_hold_bar(self.g, *bar)
        return bar[0]

    def call_from_thread(self, fn, *args):
        self.timers.call_from_thread(fn, *args)

    # ------------------------------------------------------------------ overlays / toasts
    @property
    def top(self):
        return self._overlays[-1] if self._overlays else None

    def push(self, overlay: Overlay, on_close=None):
        overlay._on_close, overlay.closed = on_close, False
        self._overlays.append(overlay)
        overlay.on_open()
        self.invalidate()

    def pop(self, overlay: Overlay, result=None):
        if overlay in self._overlays:
            self._overlays.remove(overlay)
            overlay.on_close()
            if overlay._on_close:
                overlay._on_close(result)
            self.invalidate()

    def has_overlay(self, cls) -> bool:
        return any(isinstance(o, cls) for o in self._overlays)

    def notify(self, text: str, timeout: float = 1.5, title: str = "", picture=None, replaces=None) -> Toast:
        """replaces: an earlier toast this one takes the place of, so repeated switches don't stack."""
        if replaces in self._toasts:
            self._toasts.remove(replaces)
        toast = Toast(text, timeout, picture)
        self._toasts.append(toast)
        self.invalidate()
        return toast

    def _expire_toasts(self) -> bool:
        """Drop toasts whose time is up; True when any went."""
        now = time.monotonic()
        live = [t for t in self._toasts if t.expires > now]
        gone, self._toasts = len(live) != len(self._toasts), live
        return gone

    def clear_notifications(self):
        self._toasts.clear()
        self.invalidate()

    # ------------------------------------------------------------------ rooms
    @property
    def room(self):
        return self.rooms[self.active_room]

    @property
    def kid_rooms(self) -> list:
        """Room names a kid can go to, in tab order. Littles Mode's one room ignores what a parent turned off."""
        rooms = [r for r in self.rooms if self._littles_mode or r not in self._rooms_off]
        return rooms or list(self.rooms)

    def set_room_off(self, name: str, off: bool):
        from .settings import set_room_off
        set_room_off(name, off)
        self._rooms_off = self._rooms_off - {name} | ({name} if off else set())
        self._leave_closed_room()

    def _leave_closed_room(self):
        if self.active_room not in self.kid_rooms:
            self.action_switch_room(self.kid_rooms[0])

    def action_switch_room(self, room_name: str):
        if room_name not in self.kid_rooms:
            room_name = self.kid_rooms[0]
        if self._time_travel is not None:
            self._cancel_time_travel()
        if room_name == self.active_room:
            return
        self._timeline_flush()
        self._silence_music()
        self.room.on_leave()
        self.clear_notifications()
        self.active_room = room_name
        self._panel = None
        self.room.on_enter()
        self.timeline_restore(room_name)
        if self._code_panel_active:
            if self.room.has_code_panel:
                self.room.open_code_panel()
            else:
                self._code_panel_active = False
        self.set_legend(None, self.room.shows_legend)
        self._update_shift_indicator()
        self.invalidate()

    def set_panel(self, panel):
        """Bottom panel (code line, loop station, time travel) or None."""
        self._panel = panel
        self._code_panel_active = panel is not None and getattr(panel, "kind", "") == "code"
        self.invalidate()

    def set_legend(self, color: str | None, visible: bool = True, fade: bool = False):
        if self._legend_fade:
            self._legend_fade.stop()
        self._legend_visible = visible
        self._legend_key = _key_for_color(color)
        self._legend_fade = self.timers.after(LEGEND_POP_S, self._unpop_legend) if fade and self._legend_key else None
        self.invalidate()

    def _unpop_legend(self):
        self._legend_key = self._legend_fade = None
        self.invalidate()

    def _silence_music(self):
        self._stop_code_execution()
        self.room.stop_sound()

    def _stop_code_execution(self) -> bool:
        if self._code_task and not self._code_task.done():
            self._code_task.cancel()
            self._code_task = None
            return True
        return False

    def run_code(self, room: str, lines: list):
        """Run code-panel lines against a room; the last correction lands in the panel's recall hint."""
        self._stop_code_execution()
        self.add_code_lines(room, lines)
        # Eager: a typo fix is recorded before Enter returns, so no frame shows the typo first.
        self._code_task = asyncio.Task(self.rooms[room].run_code(lines), loop=asyncio.get_running_loop(), eager_start=True)

    def add_code_lines(self, room: str, lines: list):
        """A line just like the newest one isn't kept twice, so ↑ never repeats itself."""
        kept = self._code_lines[room]
        for line in lines:
            if not kept or kept[-1] != line:
                kept = kept + [line]
        self._code_lines[room] = kept[-MAX_CODE_LINES:]

    def code_lines(self, room: str) -> list:
        return self._code_lines[room]

    def room_state(self, room: str) -> dict:
        """The room's own state plus the code typed in it, as Time Travel and saves keep it."""
        state = self.rooms[room].timeline_state()
        state.update({f"code:{i}": line for i, line in enumerate(self._code_lines[room])})
        return state

    def save_state(self, room: str) -> dict:
        return self.room_state(room) | self.rooms[room].save_extras()

    def apply_room_state(self, room: str, state: dict):
        self.rooms[room].restore_timeline_state(state)
        code = sorted((int(k[5:]), v) for k, v in state.items() if k.startswith("code:"))
        self._code_lines[room] = [line for _, line in code]

    def _start_fresh(self, room: str | None = None):
        def wipe(r):
            self.rooms[r].clear()
            self._code_lines[r] = []
        for r in ([room] if room else list(self.rooms)):
            self._replace_room(r, lambda: wipe(r))
        self.invalidate()

    def clear_all_state(self):
        self._start_fresh()

    # ------------------------------------------------------------------ input
    async def _handle_raw_key_event(self, event: RawKeyEvent):
        self._debug_no_input_received = True
        self._record_user_activity()
        now = time.monotonic()
        if now - self._last_evdev_time > 5.0:
            from . import tts
            tts.stop()
            self._input_flood_guard.reset()
        self._last_evdev_time = now
        for action in self._keyboard_state_machine.process(event):
            if self._input_flood_guard.should_drop(action):
                continue
            await self._dispatch_keyboard_action(action)
        if not event.is_down and (key := event.char or (event.name if event.name in ARROWS else None)):
            self.release_key(key)
        sm = self._keyboard_state_machine
        if sm.backslash_held and self._backslash_hold_timer is None:
            self._backslash_hold_timer = self.timers.after(GROWNUP_HOLD_S, self._check_backslash_hold)
        elif not sm.backslash_held and self._backslash_hold_timer is not None:
            self._backslash_hold_timer.stop()
            self._backslash_hold_timer = None
        if sm.held_char != self._held_char:
            self._track_letter_hold(sm.held_char)
        self._watch_grownup_hold()

    def release_key(self, key: str):
        if self.top:
            self.top.released(key)

    def _track_letter_hold(self, char):
        """`held_letter` is the character key down for LETTER_HOLD or longer, else None."""
        if self._letter_hold_timer:
            self._letter_hold_timer.stop()
        self._held_char, self.held_letter = char, None
        self._letter_hold_timer = self.timers.after(LETTER_HOLD, self._letter_held) if char else None
        self.invalidate()

    def _letter_held(self):
        self.held_letter, self._letter_hold_timer = self._held_char, None
        self.invalidate()

    async def _dispatch_keyboard_action(self, action):
        before = self.hold_progress()
        await self._dispatch_action(action)
        if before and before[0] > 0 and before[2] and self.hold_progress() is None and \
                isinstance(action, ControlAction) and action.action in ("space", "enter", "tab", "backspace") and not action.is_down:
            self.show_hold_nudge(before[2])

    def show_hold_nudge(self, text):
        """A hold let go after its bar showed: say what holding on would have done."""
        if self._hold_nudge_timer:
            self._hold_nudge_timer.stop()
        self._hold_nudge = text
        self._hold_nudge_timer = self.timers.after(HOLD_NUDGE_SECONDS, self._clear_hold_nudge)
        self.invalidate()

    def _clear_hold_nudge(self):
        self._hold_nudge = self._hold_nudge_timer = None
        self.invalidate()

    async def _dispatch_action(self, action):
        self._frame_stats.key()
        self._record_user_activity()
        if (self._overlays or self._panel is not None or self._time_travel is not None or self._littles_mode
                or not self.room.redraws_itself(action)):
            self.invalidate()
        if isinstance(action, NavigationAction):
            self._light_arrow(action.direction)
        if isinstance(action, RoomAction):
            if action.room == "parent":
                self.action_parent_menu()
            else:
                self.action_switch_room(action.room)
            return
        editing = self.room.edits_text and not self._overlays
        if _is_shortcut(action) and not editing:
            return
        if isinstance(action, ControlAction) and action.action == "escape":
            if action.is_down and not action.is_repeat:
                self._escape_triggered_long_hold = False
                self._escape_consumed_by_mode = False
                if self.demo_running and not action.synthetic:
                    self.cancel_demo()
                    self._escape_consumed_by_mode = True
                if self._stop_code_execution():
                    self._escape_consumed_by_mode = True
                self._escape_pressed_on = self.top
                self._start_escape_hold_timer()
            elif not action.is_down:
                self._cancel_escape_hold_timer()
                consumed = self._escape_consumed_by_mode
                self._escape_consumed_by_mode = False
                if not self._escape_triggered_long_hold and self._escape_pressed_on is None and not consumed:
                    if not self._overlays and not self._littles_mode:
                        self._show_room_picker()
                        return
        if self._esc_space_chord(action):
            return
        if isinstance(action, ControlAction) and action.is_down and not self._littles_mode:
            handler = {"volume_mute": self.action_volume_mute, "volume_down": self.action_volume_down,
                       "volume_up": self.action_volume_up, "brightness_hint": self._show_brightness_hint,
                       "caps_hint": self._show_caps_hint}.get(action.action)
            if handler:
                handler()
                return
        if isinstance(action, CharacterAction) and action.char in KID_MATH_REMAP and not editing:
            action = CharacterAction(char=KID_MATH_REMAP[action.char], shifted=action.shifted,
                                     shift_held=action.shift_held, is_repeat=action.is_repeat,
                                     arrow_held=action.arrow_held)
        if self._overlays:
            await self.top.handle(action)
            return
        if self._time_travel is not None and self._time_travel_consumes(action):
            return
        if self._littles_mode and isinstance(action, ControlAction) and action.action == "tab":
            return
        await self.room.handle(action)
        self._timeline_touch()

    def _light_arrow(self, direction):
        if self._lit_arrow_timer:
            self._lit_arrow_timer.stop()
        self._lit_arrow = direction
        self._lit_arrow_timer = self.timers.after(ARROW_LIT_S, self._unlight_arrow)

    def _unlight_arrow(self):
        self._lit_arrow = self._lit_arrow_timer = None
        self.invalidate()

    def _esc_space_chord(self, action) -> bool:
        """Space while Esc is held opens the code panel (the same place Esc then Space reaches), or closes it."""
        if not (isinstance(action, ControlAction) and action.action == "space" and action.is_down and not action.is_repeat):
            return False
        if self._escape_down_at is None or self._escape_pressed_on is not None or self._overlays or self._littles_mode:
            return False
        if not (self.room.has_code_panel and self._code_panel_enabled):
            return False
        self._cancel_escape_hold_timer()
        self._escape_consumed_by_mode = True
        if getattr(self.room, "code_panel", None) is None:
            self.room.open_code_panel()
        else:
            self.room.close_code_panel()
        return True

    def _start_escape_hold_timer(self):
        self._cancel_escape_hold_timer()
        self._escape_down_at = time.monotonic()
        self._escape_hold_timer = self.timers.after(GROWNUP_HOLD_S, self._check_escape_hold)

    def _cancel_escape_hold_timer(self):
        if self._escape_hold_timer:
            self._escape_hold_timer.stop()
            self._escape_hold_timer = None
        self._escape_down_at = None

    def _check_escape_hold(self):
        self._escape_hold_timer = None
        if self._keyboard_state_machine.check_escape_hold():
            self._escape_triggered_long_hold = True
            self._cancel_escape_hold_timer()
            from .room_picker import RoomPicker
            for o in list(self._overlays):
                if isinstance(o, RoomPicker):
                    o.close(None)
            self.action_parent_menu()

    def _check_backslash_hold(self):
        self._backslash_hold_timer = None
        if self._keyboard_state_machine.check_backslash_hold():
            self.action_parent_menu()

    def hold_progress(self):
        """(fraction, label, hint) for the hold gesture in flight, else None."""
        return self._grownup_hold() or self.room.hold_progress()

    def _grownup_hold(self):
        """Esc or backslash held alone, or the power button: its bar fills only after GROWNUP_BAR_AFTER_S,
        and letting go early leaves no hint, so kids aren't taught it."""
        power = self._power_button_reader
        for since, total, label in ((self._keyboard_state_machine.grownup_hold_since(), GROWNUP_HOLD_S, f"{ICON_GROWNUPS} Parent Menu"),
                                    (power and power.held_since, power and power.hold_seconds, f"{ICON_POWER} Turning off")):
            if since is not None:
                shown = (time.time() - since - GROWNUP_BAR_AFTER_S) / (total - GROWNUP_BAR_AFTER_S)
                return min(1.0, max(0.0, shown)), label, None
        return None

    def _watch_grownup_hold(self):
        if self._grownup_ring is None and self._grownup_hold():
            self._grownup_ring = self.timers.every(1 / 30, self._tick_grownup_hold)

    def _tick_grownup_hold(self):
        if hold := self._grownup_hold():
            if hold[0] > 0:
                self.animate(self.hold_bar_patch, "hold")
            return
        self._grownup_ring.stop()
        self._grownup_ring = None
        self.invalidate()

    # ------------------------------------------------------------------ room picker / parent menu
    def _show_room_picker(self):
        from .room_picker import RoomPicker
        self.push(RoomPicker(self), on_close=self._on_room_picked)

    def _on_room_picked(self, result):
        if not result:
            return
        if "room" in result:
            if here := self.family_room:
                here.close()
            self.action_switch_room(result["room"])
        elif "family" in result:
            self.open_family_room(result["family"])
        elif result.get("close_code"):
            self.room.close_code_panel()
        elif result.get("open_code"):
            self.room.open_code_panel()
        elif "clear_room" in result:
            self._start_fresh(result["clear_room"])
        elif result.get("restart") and (here := self.family_room):
            here._start()
        elif result.get("time_travel"):
            self._start_time_travel()
        elif result.get("save"):
            self.save_now()
        elif result.get("open"):
            from .library import Library
            self.push(Library(self))
        elif result.get("print"):
            self.action_print()
        elif result.get("colors"):
            from .color_wheel import open_on
            open_on(self.room)

    @property
    def family_room(self):
        """The family room the kid is in: an overlay, so the room under it waits as it was."""
        from .rooms.family_room import FamilyRoom
        return next((o for o in self._overlays if isinstance(o, FamilyRoom)), None)

    @property
    def making(self):
        """Where the kid is: the family room when one is open, else the room. Save, Open and Print act on it."""
        return self.family_room or self.room

    def open_family_room(self, name: str):
        from .content import get_content
        from .rooms.family_room import FamilyRoom
        here = self.family_room
        room = next((r for r in get_content().rooms if r.name == name), None)
        if room is None or (here and here.room.name == name):
            return
        if here:
            here.close()
        self._silence_music()
        if room.key not in self._family_rooms:
            self._family_rooms[room.key] = FamilyRoom(self, room)
        self.push(self._family_rooms[room.key])

    def _end_family_rooms(self):
        """The packs changed: hidden family rooms end now, the one on screen when the kid leaves it."""
        rooms, self._family_rooms = self._family_rooms, {}
        for room in rooms.values():
            if room.closed:
                room._stop()

    def _check_pack_arrivals(self):
        from . import pack_arrivals
        stamp = pack_arrivals.stamp()
        if stamp == self._arrivals_seen or self._offering_packs or self._looking_for_packs:
            return
        self._arrivals_seen = stamp
        if pack_arrivals.reading():
            if not self._reading_packs:
                self._reading_packs = True
                self.notify("Reading the Purple Pack...", timeout=60)
            return
        was_reading, self._reading_packs = self._reading_packs, False
        installed, known, offer = pack_arrivals.settle()
        if installed:
            self.refresh_packs()
        if was_reading:
            self.clear_notifications()
        if notes := pack_arrivals.skipped_notes(pack_arrivals.take_skipped()):
            self._offering_packs = True
            self._tell_skipped(notes, offer)
        elif offer:
            self._offer_packs(offer)
        elif was_reading:
            self.notify("Already added. You can unplug the USB drive now." if known
                        else "Couldn't read that Purple Pack. Try downloading it from Purple Studio again.", timeout=4)

    def look_for_packs(self, then):
        """Read a plugged-in drive's Purple Packs again, as plugging it in does, for when that
        didn't offer them. then(note) on the UI thread: what to tell the parent, or None."""
        if self._looking_for_packs:
            return
        self._looking_for_packs = True
        threading.Thread(target=self._look_for_packs, args=(then,), daemon=True, name="pack-look").start()

    def _look_for_packs(self, then):
        import subprocess
        from . import pack_arrivals
        from .rooms.save_export import PACK_FILESYSTEMS, find_stick
        dev = find_stick(PACK_FILESYSTEMS)[0] if pack_arrivals.UPDATE_SERVICE.exists() else None
        before, failed = pack_arrivals.stamp(), False
        if dev:
            self.call_from_thread(then, "Looking at the USB drive...")
            try:
                failed = subprocess.run(["sudo", "systemctl", "start", f"purple-usb-update@{os.path.basename(dev)}.service"],
                                        capture_output=True, timeout=90).returncode != 0
            except (OSError, subprocess.SubprocessError):
                failed = True
        self.call_from_thread(self._looked_for_packs, then, dev, failed, pack_arrivals.stamp() != before)

    def _looked_for_packs(self, then, dev, failed, read):
        self._looking_for_packs = False
        if read:
            self._reading_packs, self._arrivals_seen = True, None
            self._check_pack_arrivals()
        then(None if read or not dev else "Couldn't read the USB drive. Try another one." if failed
             else "No Purple Pack on the USB drive. Copy the .purplepack file from Purple Studio onto it, not inside a folder.")

    def _tell_skipped(self, notes, offer):
        """Each kind of pack the drive brought that Purple couldn't take, then the ones it can."""
        from .ui import Notice
        if not notes:
            self._offering_packs = False
            return self._offer_packs(offer) if offer else None
        self.push(Notice(self, *notes[0]), on_close=lambda _: self._tell_skipped(notes[1:], offer))

    def _offer_packs(self, waiting):
        from . import pack_arrivals
        from .ui import Confirm
        body = "\n".join(m["name"] for _, m in waiting) + "\nPictures, words, and sounds from Purple Studio."
        if pack_arrivals.has_rooms(waiting):
            body += "\nNext, you pick which of its rooms to turn on."
        body += "\nYou can unplug the USB drive now."
        self._offering_packs = True
        self.push(Confirm(self, "New Purple Pack", body, yes="Add", no="Not now", default_no=False),
                  on_close=lambda yes: self._answer_packs(waiting, yes))

    def _answer_packs(self, waiting, yes):
        from .rooms.parent_menu import ParentMenu
        if yes and self.has_overlay(ParentMenu):
            self._settle_offer(waiting, True)
        elif yes:
            self.with_parent_pin(lambda: self._settle_offer(waiting, True), cancelled=lambda: self._settle_offer(waiting, False))
        else:
            self._settle_offer(waiting, False)

    def _settle_offer(self, waiting, add):
        """A pack added again keeps who it's for; new ones ask, once there's more than one kid."""
        from .pack_manager import get_installer
        from . import kids
        new = [m["id"] for _, m in waiting if not (get_installer().packs_dir / m["id"]).exists()]
        if add and new and kids.many():
            self.push(kids.WhoGetsIt(self), on_close=lambda kid: self._add_packs(waiting, kid, new))
        else:
            self._add_packs(waiting, None if add else CANCELLED, new)

    def _add_packs(self, waiting, kid, new):
        from . import pack_arrivals
        from .settings import set_pack_kid
        self._offering_packs = False
        if kid is CANCELLED:
            pack_arrivals.decline(waiting)
            return self._packs_changed()
        failed = pack_arrivals.add(waiting)
        added = [m for _, m in waiting if m["name"] not in failed]
        for m in added:
            if m["id"] in new:
                set_pack_kid(m["id"], kid)
        self.refresh_packs()
        self.notify(f"Couldn't add {', '.join(failed)}" if failed else f"Added {', '.join(m['name'] for m in added)}", timeout=3)
        self._packs_changed()
        self._pick_new_rooms({m["id"] for m in added})

    def add_waiting_packs(self, waiting):
        self._settle_offer(waiting, True)

    def _packs_changed(self):
        for overlay in list(self._overlays):
            overlay.on_packs_changed()

    def _pick_new_rooms(self, packs):
        from .content import get_content
        from .rooms.rooms_screen import RoomsScreen
        if any(r.pack in packs for r in get_content().rooms):
            self.push(RoomsScreen(self, packs))

    def refresh_packs(self, reread=True):
        """The packs changed under a running Purple: read them again, and redo what was drawn or
        loaded from the old ones."""
        from . import i18n
        from .content import reload_content
        from . import theme
        if reread:
            i18n.reload()
            reload_content()
        theme.apply(theme.find())
        self._end_family_rooms()
        self.rooms["art"]._repaint_all()  # its cached canvas only repaints cells that changed
        self.save_pictures.clear()
        for room in self.rooms.values():
            if sounds := getattr(room, "sounds", None):
                sounds.clear()
        self.invalidate()

    def _check_printer(self):
        """A toast when a printer is plugged in, gets ready, turns out not to work, or goes."""
        stamp, was = self._printer_seen
        now_stamp = printing.state_stamp()
        if now_stamp == stamp:
            return
        now = printing.status()
        self._printer_seen = (now_stamp, now)
        if stamp is not None and now != was:
            self.notify(PRINTER_NEWS.get(now) or printing.why_not(), timeout=4)

    def action_print(self):
        from .paper import pages
        self._print_pages(pages(self.making, self.g, self.computer_name()))

    def print_save(self, save):
        from .paper import pages
        self._print_pages(self._from_save(save, lambda room: pages(room, self.g, self.computer_name())))

    def offscreen(self, room: str):
        """A copy of the room that draws nowhere, for redrawing work without touching the screen."""
        return type(self.rooms[room])(_Offscreen(self))

    def _from_save(self, save, make):
        """make(room) on an off-screen copy of the save's room holding it (a family room's save
        is its picture), or None if that fails."""
        from .rooms.family_room import saved_picture
        try:
            scratch = saved_picture(self, save)
            if scratch is None:
                scratch = self.offscreen(save.room)
                scratch.restore_timeline_state(save.state)
            return make(scratch)
        except Exception:
            return None

    def save_artwork(self, save, on_screen=False, size=None):
        """A save's work at page size (screen shape on_screen), or to fit size."""
        from .paper import artwork, screen_size
        size = size or (screen_size(self.g) if on_screen else None)
        return self._from_save(save, lambda room: artwork(room, self.g, size, on_screen))

    def save_text(self, save) -> str:
        return self._from_save(save, lambda room: room.plain_text()) or ""

    def _print_pages(self, made, tell=None, ended=lambda printed: None) -> bool:
        """tell(text) hears what happens, toasts by default; ended(printed) when it's over.
        Returns whether printing started."""
        if made is None:
            return False
        tell = tell or (lambda text: self.notify(text, timeout=4))
        wait = printing.ready_in()
        if wait:
            tell("That's lots of printing for today" if wait == float("inf") else "The printer is still busy")
            return False
        if printing.FAKE:
            from .print_preview import PrintPreview
            self.push(PrintPreview(self, made[0]))
        asyncio.ensure_future(printing.print_pages(*made, tell, ended))
        return True

    def action_parent_menu(self):
        self._cancel_escape_hold_timer()
        self._keyboard_state_machine.reset()
        self.clear_notifications()
        self.with_parent_pin(self._open_parent_menu_after_pin)

    def with_parent_pin(self, then, cancelled=None):
        """then() now, or once the parent PIN is typed when one is set."""
        from .settings import get_parent_pin
        pin = get_parent_pin()
        if not pin:
            return then()
        from .rooms.parent_menu import PinEntry
        self.push(PinEntry(self, "Enter Parent PIN", verify=lambda p: p == pin),
                  on_close=lambda ok: then() if ok is not None else cancelled and cancelled())

    def _open_parent_menu_after_pin(self):
        from .rooms.parent_menu import LittlesExitScreen, ParentMenu
        if self._littles_mode:
            self.push(LittlesExitScreen(self), on_close=self._on_littles_exit_dismissed)
        else:
            self.push(ParentMenu(self), on_close=self._on_parent_menu_dismissed)

    def _on_littles_exit_dismissed(self, result):
        from .rooms.parent_menu import LittlesModeScreen, ParentMenu
        if result == "exit":
            from .settings import set_littles_mode
            set_littles_mode(None)
            self._apply_littles_mode(None)
        elif result == "switch":
            self.push(LittlesModeScreen(self), on_close=self.choose_littles_mode)
        elif result == "parent":
            self.push(ParentMenu(self), on_close=self._on_parent_menu_dismissed)

    def _on_parent_menu_dismissed(self, result):
        self.clear_notifications()
        self.key_save.changed()  # settings live on the Key too

    def choose_littles_mode(self, mode):
        """Picked from a menu: a mode closes every menu and starts right away."""
        if mode is CANCELLED:
            return
        self._apply_littles_mode(mode)
        if mode:
            from .rooms.parent_menu import littles_name
            for o in reversed(list(self._overlays)):
                o.close()
            self.notify(f"Littles Mode: {littles_name(mode)}. Hold Esc to exit.", timeout=4)

    def _apply_littles_mode(self, mode):
        self._littles_mode = mode
        if mode:
            self._code_panel_enabled = self._music_looping_enabled = self._music_note_names_enabled = False
            self._code_panel_active = False
            room = {"music": "music", "music_noscreen": "music", "art": "art"}.get(mode, "music")
            self.action_switch_room(room)
            self.room.close_code_panel()
        else:
            from .settings import get_code_panel, get_music_looping, get_music_note_names
            self._code_panel_enabled = get_code_panel()
            self._music_looping_enabled = get_music_looping()
            self._music_note_names_enabled = get_music_note_names()
            self._leave_closed_room()
        self.rooms["music"].on_littles_change()
        self.invalidate()

    # ------------------------------------------------------------------ timeline / time travel
    def _tidy_history(self):
        """Compress finished days and drop the oldest past the budget, behind play (timeline.tidy)."""
        if os.environ.get("PURPLE_DEV_MODE") != "1":
            tidy_in_background(KEY_HISTORY_BUDGET if is_live_boot() else HISTORY_BUDGET,
                               lambda changed: changed and self.call_from_thread(self.key_save.changed))

    def timeline_restore(self, room: str):
        if room in self._timeline_restored:
            return
        self._timeline_restored.add(room)
        try:
            tip = self._timelines[room].tip()
            if tip:
                self.apply_room_state(room, tip)
            else:
                self._timelines[room].record(self.room_state(room))
        except Exception:
            pass

    def timeline_capture_now(self, room: str) -> bool:
        """True when what's in the room became a new step."""
        self._timeline_pending.pop(room, None)
        self._check_still_saved(room)
        if self._time_travel is not None:
            return False
        try:
            if self._timelines[room].record(self.room_state(room)):
                self.key_save.changed()
                return True
        except Exception:
            pass
        return False

    def _timeline_touch(self):
        if self._time_travel is not None:
            return
        self._check_still_saved(self.active_room)
        now = time.monotonic()
        first, _ = self._timeline_pending.get(self.active_room, (now, now))
        self._timeline_pending[self.active_room] = (first, now)
        if self._timeline_timer is None:
            self._timeline_timer = self.timers.every(TIMELINE_DEBOUNCE_S / 2, self._timeline_tick)

    def _timeline_tick(self):
        now = time.monotonic()
        for room, (first, last) in list(self._timeline_pending.items()):
            if now - last >= TIMELINE_DEBOUNCE_S or now - first >= TIMELINE_MAX_WAIT_S:
                self.timeline_capture_now(room)
        if not self._timeline_pending and self._timeline_timer is not None:
            self._timeline_timer.stop()
            self._timeline_timer = None

    def _timeline_flush(self):
        for room in list(self._timeline_pending):
            self.timeline_capture_now(room)

    def save_room(self):
        """Save what's on screen: the new Save, None when it was already saved, False when there is nothing yet."""
        from . import saves
        from .paper import artwork
        here = self.family_room
        if artwork(here or self.room, self.g) is None:
            return False
        if here:
            made = saves.add(here.saves_room, here.save_state(), here.LANDSCAPE)
        else:
            room, state = self.active_room, self.save_state(self.active_room)
            made = saves.add(room, state, self.room.LANDSCAPE)
            self.timeline_capture_now(room)
            self._timelines[room].mark(saves.digest(state))
            self._saved_digest[room] = saves.digest(state)
        if made:
            self.key_save.changed()
        return made

    def save_now(self):
        """Esc, S: save what's on screen and say so."""
        from .library import words
        w = words(self)
        if self.key_save.full:
            return self.notify("The USB is full. Open your saves and hold Backspace on old ones to make room", timeout=4)
        result = self.save_room()
        if result is False:
            return self.notify(w.nothing_yet, timeout=3)
        if result:
            self._save_flash_at = time.monotonic()
        self.notify(f"{w.save_icon}  {w.saved if result else w.already}", timeout=2.5,
                    picture=self._save_thumb())

    def _save_thumb(self):
        from .paper import screen_artwork
        from .saves import fit
        g = self.g
        work = screen_artwork(self.making, g)
        if work is None:
            return None
        thumb = fit(work, g.vh(SAVE_THUMB_VH) * 2, g.vh(SAVE_THUMB_VH))
        framed = pygame.Surface(thumb.get_rect().inflate(2, 2).size)
        framed.fill(rgb(P.LINE))
        framed.blit(thumb, (1, 1))
        return framed

    def _check_still_saved(self, room: str):
        """The Saved star stays only while what's on screen is the saved work."""
        from .saves import digest
        if room in self._saved_digest and digest(self.save_state(room)) != self._saved_digest[room]:
            del self._saved_digest[room]
            self.invalidate()

    def delete_save(self, save):
        from . import saves
        saves.delete(save)
        self.key_save.changed()

    def flush_for_power_off(self):
        """Everything onto the Key before the computer turns off (live boots; a no-op otherwise)."""
        self._timeline_flush()
        self.key_save.flush()

    def _replace_room(self, room: str, change):
        """Make a change that replaces the room in one go. If it changed anything, the step
        it replaced becomes a Time Travel landmark, so a held arrow rests on what was there."""
        self.timeline_capture_now(room)
        change()
        if self.timeline_capture_now(room):
            self._timelines[room].mark(JUMP_TAG)

    def open_save(self, save):
        """Load a save into its room as a new Time Travel step, so what was there stays one step back."""
        room = self.active_room
        self.room.close_code_panel()
        self._silence_music()
        self._timeline_flush()
        try:
            self._replace_room(room, lambda: self.apply_room_state(room, save.state))
        except Exception:
            return
        self.room.on_open_save()
        self.invalidate()

    def _start_time_travel(self):
        room = self.active_room
        self.room.close_code_panel()
        self._silence_music()
        self._timeline_flush()
        self.timeline_capture_now(room)
        tl = self._timelines[room]
        if len(tl) == 0:
            return
        from . import saves
        from .panels import TimeTravelBar
        self._time_travel = {"room": room, "kept": {s.digest for s in saves.list_saves(room)}, "hold": None}
        self._view(tl, len(tl) - 1)
        self.set_panel(TimeTravelBar(self))
        self.invalidate()

    def _view(self, day, index: int):
        """Put `day` (the room's newest, or an older day's file) on show at step `index`."""
        from .panels import landmarks, sessions
        tt = self._time_travel
        tags = day.tags()
        saved = [i for i, t in enumerate(tags) if tt["kept"].intersection(t)]
        jumped = [i - 1 for i, t in enumerate(tags) if i and JUMP_TAG in t]
        runs = sessions(day.times(), time.time())
        before, after = self._timelines[tt["room"]].days_around(day)
        # an older day ends on the picture this one starts from, so only the oldest day's start is a landmark
        tt.update(day=day, index=index, saved=saved, sessions=runs, before=before, after=after,
                  landmarks=landmarks(runs, saved + jumped, start=not before))

    def _end_time_travel(self):
        self._stop_scrub()
        self._time_travel = None
        self.set_panel(None)

    def _cancel_time_travel(self):
        tt = self._time_travel
        tl = self._timelines[tt["room"]]
        if tt["day"] is not tl or tt["index"] != len(tl) - 1:
            try:
                self.apply_room_state(tt["room"], tl.tip())
            except Exception:
                pass
        self._end_time_travel()

    def _land_time_travel(self):
        self._replace_room(self._time_travel["room"], self._end_time_travel)

    def _show_step(self, index: int):
        """Show step `index` of the day on show. Past either end is the next day that way, if there is one."""
        tt = self._time_travel
        day = tt["day"]
        if not 0 <= index < len(day):
            back = index < 0
            other = self._timelines[tt["room"]].beside(day, -1 if back else 1)
            if other is not None:
                day, index = other, len(other) - 1 if back else 0
                self._view(day, index)
        tt["index"] = index = min(max(index, 0), len(day) - 1)
        try:
            self.apply_room_state(tt["room"], day.state_at(index))
        except Exception:
            pass
        self.invalidate()

    def _step_time_travel(self, delta: int):
        self._show_step(self._time_travel["index"] + delta)

    def _press_time_travel(self, direction: str, big=False, move=True):
        """A tap moves one step, and held on it keeps stepping at a steady pace. With Shift (`big`) a tap
        goes to the next landmark, and held on it goes from landmark to landmark. `move` off only sets the pace."""
        from .panels import SCRUB_HOLD_S, SCRUB_REST_S
        self._stop_scrub()
        delta = -1 if direction == "left" else 1
        if move:
            (self._to_landmark if big else self._step_time_travel)(delta)
        now = time.monotonic()
        self._time_travel["hold"] = {"direction": direction, "big": big, "wait": now + (SCRUB_REST_S if big else SCRUB_HOLD_S),
                                     "jumps": 1, "last": now, "carry": 0.0, "timer": self.timers.every(SCRUB_TICK_S, self._scrub_tick)}

    def _stop_scrub(self):
        tt = self._time_travel
        if tt and tt["hold"]:
            tt["hold"]["timer"].stop()
            tt["hold"] = None
            self.invalidate()

    def _scrub_tick(self):
        from .panels import SCRUB_REST_MIN_S, SCRUB_REST_S, SCRUB_REST_SHRINK, SCRUB_STEPS_S
        tt, now = self._time_travel, time.monotonic()
        hold = tt["hold"]
        if hold["direction"] not in self._keyboard_state_machine.all_held_arrows():
            return self._stop_scrub()
        dt, hold["last"] = now - hold["last"], now
        if now < hold["wait"]:
            return
        delta = -1 if hold["direction"] == "left" else 1
        if hold["big"]:
            self._to_landmark(delta)
            hold["wait"] = now + max(SCRUB_REST_MIN_S, SCRUB_REST_S * SCRUB_REST_SHRINK ** hold["jumps"])
            hold["jumps"] += 1
            return
        hold["carry"] += SCRUB_STEPS_S * dt
        steps, hold["carry"] = int(hold["carry"]), hold["carry"] % 1
        if steps:
            self._step_time_travel(delta * steps)

    def _to_landmark(self, delta: int):
        tt = self._time_travel
        index, day = tt["index"], tt["day"]
        ahead = [m for m in tt["landmarks"] if (m - index) * delta > 0]
        if ahead:
            return self._show_step(min(ahead, key=lambda m: abs(m - index)))
        self._show_step(-1 if delta < 0 else len(day))
        if delta > 0 and tt["day"] is not day:
            self._show_step(tt["landmarks"][0])

    def time_travel_fast(self) -> bool:
        """An arrow goes landmark to landmark: Shift is down, a tap of it is waiting, or the held arrow began with one."""
        hold = self._time_travel and self._time_travel["hold"]
        return self._keyboard_state_machine.shift_active or bool(hold and hold["big"])

    def time_travel_position(self):
        """The step on show, when each step of its day was taken, and which of them were saved."""
        tt = self._time_travel
        return (tt["index"], tt["day"].times(), tt["saved"]) if tt else (0, [], [])

    def time_travel_track(self):
        """The bar's stretches (panels.track), and whether there is anything further back or further on."""
        from .panels import track
        tt = self._time_travel
        if not tt:
            return [], False, False
        day, index = tt["day"], tt["index"]
        runs = track(day.times(), index, tt["saved"], time.time(), day.day(), tt["before"], tt["after"])
        return runs, index > 0 or bool(tt["before"]), index < len(day) - 1 or day is not self._timelines[tt["room"]]

    def _time_travel_consumes(self, action) -> bool:
        """Arrows travel, Enter keeps, Esc goes back to now. Typing, Space and Backspace
        keep the moment on show and carry on from it, so they fall through to the room."""
        if isinstance(action, CharacterAction) or (
                isinstance(action, ControlAction) and action.is_down and action.action in ("space", "backspace")):
            self._land_time_travel()
            return False
        if isinstance(action, NavigationAction):
            if action.direction in ("left", "right") and not action.is_repeat:
                self._press_time_travel(action.direction, big=action.with_shift)
        elif isinstance(action, ShiftAction) and (hold := self._time_travel["hold"]):
            self._press_time_travel(hold["direction"], big=action.is_down, move=action.is_down)   # Shift mid-hold changes the pace
        elif isinstance(action, ControlAction) and action.is_down and not action.is_repeat:
            if action.action == "enter":
                self._land_time_travel()
            elif action.action == "escape":
                self._escape_consumed_by_mode = True
                self._cancel_time_travel()
            elif action.action == "tab" and (look := getattr(self.rooms[self._time_travel["room"]], "turn_view", None)):
                look()                          # a view, not history: look at any moment from any side
        return True

    # ------------------------------------------------------------------ volume
    def _effective_volume(self) -> int:
        return effective_volume(self.volume_level, self._volume_lock)

    @property
    def volume_disabled(self) -> bool:
        """Volume keys are dead: audio isn't working, or Silent Mode is on."""
        return self.audio_ok is False or self._volume_lock == 0

    def _volume_badge(self) -> tuple[str, str, str]:
        return volume_badge(self._effective_volume(), self._volume_lock)

    def draw_volume(self, g, px: int, cx: int, cy: int, ink=None) -> pygame.Rect:
        icon, _, label = self._volume_badge()
        return draw_level(g, px, cx, cy, icon, volume_step(self._effective_volume()), VOLUME_TOP, label, ink)

    def _notify_volume(self):
        g = self.g
        sheet = pygame.Surface((g.w, g.vh(8)), pygame.SRCALPHA)
        with g.drawing_on(sheet):
            drawn = self.draw_volume(g, g.vh(2.4), g.w // 2, sheet.get_height() // 2, P.ON_PRIMARY)
        self.clear_notifications()
        self.notify("", picture=sheet.subsurface(drawn.clip(sheet.get_rect())).copy())

    def _apply_volume_system(self):
        from .audio import set_system_volume
        if not self._sound_check_running:  # the chime owns the sink until its verdict lands, which reapplies
            set_system_volume(self._effective_volume())

    def _start_sound_check(self):
        """First boot only: the startup chime doubles as a loudness check
        (sound_check.py) and its verdict becomes the saved volume, so later boots
        are quiet and a chosen volume is never touched. Silent Mode and a saved
        mute skip it. Runs alongside the mixer warmup, not after it: it only
        needs pactl, and waits for a sound card that enumerates late."""
        if self._volume_chosen or self._effective_volume() == 0:
            return
        if chime_skip_key_held():
            boot_log.heartbeat("chime skipped: mute key held at start")
            self._apply_volume()
            return
        self._sound_check_running = True

        def _work():
            from . import sound_check
            try:
                result = sound_check.run(wait=5.0)
                boot_log.heartbeat(result.summary())
                self.call_from_thread(self._apply_sound_check, sound_check.default_volume(result))
            except Exception:
                self._sound_check_running = False  # a wedged flag would keep the sink frozen all session

        threading.Thread(target=_work, daemon=True, name="sound-check").start()

    def _apply_sound_check(self, level):
        self._sound_check_running = False
        if level is not None and not self._volume_chosen:
            self.volume_level = level
        self._apply_volume()  # saved either way: the first boot settles the volume and later boots don't chime

    def _apply_volume(self):
        from . import tts
        from .settings import set_volume_level
        if self._volume_lock:
            self.volume_level = self._effective_volume()  # every writer converges under a limit; Silent Mode keeps the kid's level
        set_volume_level(self.volume_level)
        self._volume_chosen = True
        vol = self._effective_volume()
        tts.set_muted(vol == 0)
        self._apply_volume_system()
        self._notify_volume()

    def _notify_volume_lock_blocked(self) -> bool:
        """Silent Mode swallows the volume keys; flash its badge so the press isn't a mystery."""
        if self._volume_lock == 0:
            self._notify_volume()
            return True
        return False

    def action_volume_mute(self):
        if self._notify_volume_lock_blocked():
            return
        if self.volume_level > 0:
            self._volume_before_mute = self.volume_level
            self.volume_level = 0
        else:
            self.volume_level = self._volume_before_mute if self._volume_before_mute > 0 else VOLUME_DEFAULT
        self._apply_volume()

    def action_volume_down(self):
        if self._notify_volume_lock_blocked():
            return
        self.volume_level = adjacent_volume(self._effective_volume(), up=False)
        self._apply_volume()

    def action_volume_up(self):
        if self._notify_volume_lock_blocked():
            return
        self.volume_level = adjacent_volume(self._effective_volume(), up=True)
        self._apply_volume()

    def _hint(self, text: str):
        """A 3 second toast that a held or mashed key doesn't restart."""
        now = time.monotonic()
        if not any(t.text == text and t.expires > now for t in self._toasts):
            self.notify(text, timeout=3)

    def _show_brightness_hint(self):
        self._hint("Go to the Parent Menu to change brightness")

    def _show_caps_hint(self):
        if not self.g.all_caps:
            self._hint("Press Shift for a big letter")

    # ------------------------------------------------------------------ shift indicator
    def _update_shift_indicator(self):
        self.invalidate()

    def _on_sticky_shift_change(self, active: bool):
        if self._sticky_shift_timer:
            self._sticky_shift_timer.stop()
            self._sticky_shift_timer = None
        self.invalidate()
        if active:
            self._sticky_shift_timer = self.timers.after(STICKY_SHIFT_GRACE, self.invalidate)

    # ------------------------------------------------------------------ power / idle
    def inhibit_idle(self, reason: str):
        self._idle_inhibitors.add(reason)

    def uninhibit_idle(self, reason: str):
        self._idle_inhibitors.discard(reason)
        # Inhibited time was not idle; otherwise the next tick sleeps at once.
        from .power_manager import get_power_manager
        get_power_manager().record_activity()

    def _record_user_activity(self):
        if self._lid_close_time is not None:
            # Typing proves the lid is open: some firmware reports it closed at
            # boot and never sends the open event, which would power off mid-use.
            from .power_manager import _power_log
            _power_log("LID COUNTDOWN cancelled: key pressed")
            self._lid_close_time = None
        try:
            from .power_manager import get_power_manager
            get_power_manager().record_activity()
        except Exception:
            pass
        self._arm_audio_idle_timer()

    def _is_sleep_or_bye_active(self) -> bool:
        from .rooms.sleep_screen import ByeScreen, ShutdownConfirmScreen, SleepScreen
        return self._bye_screen_active or self.has_overlay((SleepScreen, ShutdownConfirmScreen, ByeScreen))

    def _check_idle_state(self):
        try:
            from .power_manager import LID_SHUTDOWN_DELAY, _power_log, get_power_manager
            pm = get_power_manager()
            charger = pm.is_on_charger()
            if self._lid_switch_reader is None:
                lid_open = pm.get_lid_state()
                if lid_open is False and self._lid_close_time is None:
                    _power_log("LID CLOSED (polled /proc/acpi fallback)")
                    self._lid_close_time = time.time()
                    if not self._is_sleep_or_bye_active():
                        self._show_sleep_screen()
                elif lid_open is not False and self._lid_close_time is not None:
                    self._lid_was_closed_for = time.time() - self._lid_close_time
                    _power_log(f"LID OPENED (polled /proc/acpi fallback), was closed for {self._lid_was_closed_for:.1f}s")
                    self._lid_close_time = None
                    self._record_user_activity()
            if self._lid_close_time is not None:
                elapsed = time.time() - self._lid_close_time
                if elapsed >= LID_SHUTDOWN_DELAY:
                    _power_log(f"LID SHUTDOWN: lid closed for {elapsed:.0f}s >= {LID_SHUTDOWN_DELAY}s, shutting down")
                    self._show_bye_screen()
                elif int(elapsed) % 30 == 0:
                    _power_log(f"TICK: lid closed {elapsed:.0f}s/{LID_SHUTDOWN_DELAY}s, charger={charger}")
                return
            if stay_awake.is_on() != self._stay_awake:
                self._stay_awake = not self._stay_awake
                _power_log(f"STAY AWAKE: {'on' if self._stay_awake else 'off'}")
            if self._stay_awake:
                pm.record_activity()
                return
            if self._is_sleep_or_bye_active() or self._idle_inhibitors:
                return
            idle = pm.get_idle_seconds()
            away = self._evdev_reader is not None and self._evdev_reader.away
            if not away and idle >= pm.get_idle_sleep_threshold():
                _power_log(f"IDLE SLEEP: idle {idle:.0f}s >= {pm.get_idle_sleep_threshold()}s, charger={charger}")
                self._show_sleep_screen()
                return
            shutdown = pm.get_idle_shutdown_threshold(away)
            if away and int(idle) % 60 < 5:
                _power_log(f"TICK: away idle {idle:.0f}s/{shutdown}s")
            if idle >= shutdown:
                _power_log(f"IDLE SHUTDOWN: idle {idle:.0f}s >= {shutdown}s, charger={charger}, away={away}")
                self._show_bye_screen()
        except Exception:
            pass

    def _show_sleep_screen(self):
        if self._is_sleep_or_bye_active():
            return
        self._silence_music()
        from .rooms.sleep_screen import SleepScreen
        self.push(SleepScreen(self))

    def _close_overlays(self, classes):
        for o in list(self._overlays):
            if isinstance(o, classes):
                o.close()

    def _show_shutdown_confirm(self):
        from .rooms.sleep_screen import ByeScreen, ShutdownConfirmScreen, SleepScreen
        if self._bye_screen_active or self.has_overlay((ShutdownConfirmScreen, ByeScreen)):
            return
        self._close_overlays(SleepScreen)
        self._silence_music()
        self.push(ShutdownConfirmScreen(self))

    def _show_bye_screen(self):
        if self._bye_screen_active:
            return
        from .rooms.sleep_screen import ByeScreen, ShutdownConfirmScreen, SleepScreen
        self._close_overlays((SleepScreen, ShutdownConfirmScreen))
        if self._evdev_reader:
            self._evdev_reader.release_grab()
        self._silence_music()
        self._bye_screen_active = True
        self.push(ByeScreen(self))

    async def _handle_lid_switch_event(self, event):
        from .power_manager import _power_log
        if self._bye_screen_active:
            _power_log(f"LID EVENT ignored: bye screen active, is_open={event.is_open}")
            return
        if not event.is_open:
            _power_log("LID CLOSED (evdev)")
            self._lid_close_time = time.time()
            if not self._is_sleep_or_bye_active():
                self._show_sleep_screen()
        else:
            self._lid_was_closed_for = time.time() - self._lid_close_time if self._lid_close_time else 0
            _power_log(f"LID OPENED (evdev), was closed for {self._lid_was_closed_for:.1f}s")
            self._lid_close_time = None
            self._record_user_activity()
        self.invalidate()

    async def _handle_power_button_event(self, event):
        from .power_manager import _power_log
        _power_log(f"POWER BUTTON: action={event.action}, suspended={self._app_suspended}, bye_active={self._bye_screen_active}")
        if self._app_suspended or self._bye_screen_active:
            return
        # The fullscreen xterm would hide the confirm screen
        from .rooms.parent_menu import TerminalScreen
        for o in self._overlays:
            if isinstance(o, TerminalScreen):
                o.close_terminal()
        if event.action == "tap":
            from .rooms.sleep_screen import NoKeyboardScreen, ShutdownConfirmScreen
            if self.has_overlay((ShutdownConfirmScreen, NoKeyboardScreen)):
                self._show_bye_screen()
            else:
                self._show_shutdown_confirm()
        elif event.action == "hold":
            self._show_bye_screen()

    def _check_keyboard(self):
        from .rooms.sleep_screen import NoKeyboardScreen
        if self._evdev_reader.keyboard_missing():
            boot_log.heartbeat("no keyboard found, showing the turn off and on screen")
            self.push(NoKeyboardScreen(self))

    def _debug_exit_on_no_input(self):
        if not self._debug_no_input_received:
            self.exit()

    # ------------------------------------------------------------------ audio lifecycle
    def _start_mixer_warmup(self):

        def _warm():
            from . import cras
            from .mixer import _reset_mixer_state, warm_mixer
            cras.start()
            ok = False
            try:
                if warm_mixer():
                    ok = True
                    boot_log.heartbeat("mixer ok (attempt 1)")
                else:
                    for delay in [0.5, 1, 2]:
                        if not _reset_mixer_state():
                            boot_log.heartbeat("mixer unusable, not retrying (hw broken or silent codec)")
                            break
                        boot_log.heartbeat(f"mixer probe failed, retrying in {delay}s")
                        time.sleep(delay)
                        if warm_mixer():
                            ok = True
                            boot_log.heartbeat("mixer ok (retry)")
                            break
                    else:
                        boot_log.heartbeat("mixer warmup failed")
            except Exception as e:
                boot_log.heartbeat(f"mixer warmup error: {e!r}")
            self._mixer_recovered(ok)
            self._start_audio_hotplug()
            self._start_audio_retry_poll()
        threading.Thread(target=_warm, daemon=True, name="mixer-warmup").start()

    def _mixer_recovered(self, ok: bool):
        """Worker-thread follow-up to a mixer warm-up or reinit: a new or restarted
        sink boots at its own level, and the voice can load once sound is ready."""
        if ok:
            self._apply_volume_system()
            from . import tts
            tts.preload()
        self.call_from_thread(setattr, self, "audio_ok", ok)
        self.call_from_thread(self.invalidate)

    def _check_first_boot_audio(self):
        from .rooms.sleep_screen import FirstBootPowerCycleScreen, first_boot_power_cycle_needed
        if self.audio_ok is None:
            self.timers.after(10.0, self._check_first_boot_audio)
            return
        offer = first_boot_power_cycle_needed(self.audio_ok)
        if self.audio_ok or offer:
            try:
                os.unlink(LIVE_AUDIO_MARKER)
            except OSError:
                pass
        if offer:
            boot_log.heartbeat("first boot: no sound card, offering power cycle")
            self.push(FirstBootPowerCycleScreen(self))

    def _start_audio_hotplug(self):
        from . import audio_hotplug

        def _on_event(action: str):
            boot_log.heartbeat(f"audio hotplug: {action}")
            from .mixer import reinit_mixer_after_hotplug
            from .tts import _dbg
            _dbg(f"audio hotplug event: {action}")
            ok = reinit_mixer_after_hotplug()
            self._mixer_recovered(ok)
            boot_log.heartbeat(f"audio hotplug reinit -> ok={ok}")
        audio_hotplug.start(_on_event)

    def _arm_audio_idle_timer(self):
        if self._audio_idle_timer is None and self.audio_ok is not False and self.timers.loop:
            self._audio_idle_timer = self.timers.every(30.0, self._check_audio_idle)

    def _check_audio_idle(self):
        from . import tts
        from .mixer import AUDIO_IDLE_SECONDS, mixer_is_open, request_idle_release
        from .power_manager import get_power_manager
        if not mixer_is_open():
            if self._audio_idle_timer is not None:
                self._audio_idle_timer.stop()
                self._audio_idle_timer = None
            return
        if self.room.keeps_audio_awake or tts._current_channel is not None \
                or get_power_manager().get_idle_seconds() < AUDIO_IDLE_SECONDS:
            return
        request_idle_release()

    def _start_audio_retry_poll(self):

        def _poll():
            from .mixer import reinit_mixer_after_hotplug
            from .power_manager import get_power_manager
            from .tts import _dbg
            delay = 5
            deadline = time.monotonic() + 600
            while delay <= 80 and time.monotonic() < deadline:
                time.sleep(delay)
                if self.audio_ok:
                    return
                try:
                    if get_power_manager().get_idle_seconds() < 10:
                        continue
                except Exception:
                    pass
                _dbg(f"audio retry poll: probing (next delay {delay * 2}s)")
                if reinit_mixer_after_hotplug():
                    self._mixer_recovered(True)
                    boot_log.heartbeat("audio retry poll: mixer came up")
                    return
                delay *= 2
            _dbg("audio retry poll: giving up until an audio hotplug event")
        threading.Thread(target=_poll, daemon=True, name="audio-retry-poll").start()

    # ------------------------------------------------------------------ demo
    def start_demo(self):
        from .demo import DemoPlayer, get_demo_script, get_speed_multiplier
        self.cancel_demo()
        self._demo_player = DemoPlayer(
            dispatch_action=self._dispatch_keyboard_action,
            speed_multiplier=get_speed_multiplier(),
            clear_all=self.clear_all_state,
            clear_art=self.rooms["art"].clear,
            set_music_key_color=self.rooms["music"].set_color_index,
            is_art_paint_mode=lambda: self.rooms["art"].paint_mode,
            set_art_pen=self.rooms["art"].set_pen,
            get_selected_menu_label=self._selected_menu_label,
            get_cursor_position=self._get_cursor_position,
            zoom_events_file=os.environ.get("PURPLE_ZOOM_EVENTS"),
        )
        exit_after = os.environ.get("PURPLE_DEMO_AUTOSTART")

        async def run_demo():
            await self._demo_player.play(get_demo_script())
            self._demo_player = self._demo_task = None
            if exit_after:
                await asyncio.sleep(2.0)
                self.exit()
        self._demo_task = asyncio.create_task(run_demo())

    def _selected_menu_label(self):
        return self.top.selected_item_label() if self.top else None

    def _get_cursor_position(self):
        return self.room.cursor_fraction(self._viewport_rect())

    def cancel_demo(self):
        if self._demo_player:
            self._demo_player.cancel()
            self._demo_player = None
        if self._demo_task:
            self._demo_task.cancel()
            self._demo_task = None

    @property
    def demo_running(self) -> bool:
        return self._demo_player is not None and self._demo_player.is_running

    # ------------------------------------------------------------------ dev
    def _check_screenshot_trigger(self):
        d = os.environ.get("PURPLE_SCREENSHOT_DIR")
        if not d:
            return
        trigger = Path(d) / "trigger"
        if trigger.exists():
            try:
                trigger.unlink()
                n = len(list(Path(d).glob("screenshot_*.png")))
                path = Path(d) / f"screenshot_{n:04d}.png"
                self._draw()
                self.g.save(str(path))
                (Path(d) / "latest.txt").write_text(str(path))
            except OSError:
                pass

    def screenshot(self, path: str):
        self._expire_toasts()  # headless runs have no render loop to do it
        self._draw()
        self.g.save(path)

    # ------------------------------------------------------------------ USB / title
    def _tick_usb(self):
        text = self._boot_mode_text()
        if text != self._usb_text:
            self._usb_text = text
            self.invalidate()
        from . import key_save
        if key_save.active() and not is_usb_present() and not self._usb_gone_noted:
            self._usb_gone_noted = True
            self.notify("USB removed: new work won't be kept after turning off", timeout=6)

    def computer_name(self) -> str:
        if self._computer_name is None:
            from .kids import computer_name
            self._computer_name = computer_name()
        return self._computer_name

    def set_computer_name(self, name: str):
        self._computer_name = name
        self.invalidate()

    def _boot_mode_text(self) -> str:
        if not is_live_boot():
            return f"{ICON_COMPUTER} {self.computer_name()}"
        if is_usb_needed():
            if is_usb_present():
                return f"{ICON_USB} USB  Keep it in"
            return f"{ICON_USB} USB was unplugged  Turn off, then on" if is_usb_reinserted() \
                else f"{ICON_USB} USB removed  Turn off, put it back"
        if not is_usb_cached():
            return f"{ICON_USB} USB" if int(time.monotonic()) % 2 else "USB"
        from . import key_save
        if key_save.active():
            if is_usb_present():
                return f"{ICON_USB} USB  Keep it in to save"
            return f"{ICON_USB} USB was unplugged · Restart to save" if is_usb_reinserted() \
                else f"{ICON_USB} USB removed · Not saving"
        return f"{ICON_USB} USB  OK to remove • If restart, reinsert" if is_usb_present() or is_usb_reinserted() \
            else f"{ICON_USB} USB  If restart, reinsert"

    def _battery_text(self) -> str:
        from .power_manager import get_power_manager
        pm = get_power_manager()
        status = pm.get_battery_status() if pm.battery_available else None
        if not status and os.environ.get("PURPLE_TEST_BATTERY") == "1":
            status = (100, False)
        if not status:
            return ""
        pct, charging = status
        return f"{_battery_icon(pct, charging)} {pct}%"

    # ------------------------------------------------------------------ drawing
    def _viewport_rect(self) -> pygame.Rect:
        """The room area: CANVAS_COLS x CANVAS_ROWS square units, as large as
        fit inside the side margins and between the title and status strips,
        so every machine shows the same shape and the Art grid fills it edge
        to edge."""
        g, s = self.g, self.g.stage
        gap, title_h, status_h = g.vh(FRAME_GAP_VH), g.vh(TITLE_STRIP_VH), g.vh(STATUS_STRIP_VH)
        unit = max(4, min((s.w - 2 * (g.vw(SIDE_MARGIN_VW) + gap)) // CANVAS_COLS,
                          (s.h - title_h - status_h - 2 * gap) // CANVAS_ROWS))
        vp = pygame.Rect(0, 0, unit * CANVAS_COLS, unit * CANVAS_ROWS)
        vp.center = (s.centerx, s.y + (title_h - status_h + s.h) // 2)
        return vp

    @property
    def unit(self) -> int:
        """One viewport unit in pixels (an Art cell); panels size themselves in it."""
        return self._viewport_rect().w // CANVAS_COLS

    def _frame_rect(self, vp: pygame.Rect) -> pygame.Rect:
        return vp.inflate(2 * self.g.vh(FRAME_GAP_VH), 2 * self.g.vh(FRAME_GAP_VH))

    def viewport_panel(self):
        """The open panel when it sits inside the viewport rather than in the status strip."""
        return None if getattr(self._panel, "in_footer", False) else self._panel

    def content_rect(self, vp: pygame.Rect) -> pygame.Rect:
        """Room drawing area: the viewport minus any bottom panel and its side column."""
        inner = vp.copy()
        if self.viewport_panel() is not None:
            inner.height -= self._panel.height(self.g)
            inner.width -= getattr(self._panel, "side_width", lambda g: 0)(self.g)
        return inner

    def _draw(self):
        g = self.g
        g.caret = None
        g.fill(P.BG)
        vp = self._viewport_rect()
        frame = self._frame_rect(vp)
        self._draw_title(frame)
        g.rect(P.SURFACE, frame, radius=g.em(0.6))
        # a past moment gets an accent frame, so the whole screen reads as somewhere else
        travel = self._time_travel is not None
        g.rect(P.ACCENT if travel else P.LINE, frame, width=max(2, g.vh(0.35)) if travel else 1, radius=g.em(0.6))
        content = self.content_rect(vp)
        g.surface.set_clip(frame.inflate(-4, -4))
        self.room.draw(g, content)
        self._draw_arrow_chip()
        if panel := self.viewport_panel():
            panel.draw(g, pygame.Rect(vp.x, content.bottom, vp.w, panel.height(g)))
            if content.w < vp.w:
                panel.draw_side(g, pygame.Rect(content.right, content.y, vp.right - content.right, content.h))
        if bar := self._hold_bar():
            draw_hold_bar(g, *bar)
        self._draw_save_flash(frame)
        g.surface.set_clip(None)
        if self._panel is not None and self.viewport_panel() is None:
            self._panel.draw(g, pygame.Rect(frame.x, frame.bottom, frame.w, g.stage.bottom - frame.bottom))
        else:
            self._draw_footer(frame)
        for o in self._overlays:
            o.draw(g)
        self._draw_toasts()

    def arrow_chip_hint(self) -> str:
        """The room's arrow hint for its header row; the code panel says its own under its input."""
        return "" if self._littles_mode or self._code_panel_active or self._time_travel else self.room.arrow_hint()

    def _draw_arrow_chip(self):
        if (row := self.room.header_row) and (hint := self.arrow_chip_hint()):
            draw_arrow_chip(self.g, hint, row.right, row.centery, ARROW_GLYPHS.get(self._lit_arrow))

    def _draw_footer(self, frame):
        """The status strip and, beside it, the sticker keyboard: the same under every room."""
        esc_pill = self._draw_status(frame, left="" if self._legend_visible else None)
        if self._legend_visible and not self._code_panel_active:   # keys type code there, not colors
            self._draw_legend(frame, esc_pill.bottom if esc_pill else self.g.stage.bottom - self.g.vh(2))

    def _draw_title(self, frame, title=None):
        """The strip above the frame: computer name, screen title, battery.
        The Parent Menu reuses it with its own title."""
        g = self.g
        y = frame.y - g.vh(TITLE_STRIP_VH) // 2
        px = g.em(1.0)
        g.draw_text(self._boot_mode_text(), px, frame.x, y, "mono", P.MUTED, anchor="midleft")
        saved = title is None and self._time_travel is None and self.active_room in self._saved_digest
        from .panels import ICON_STAR, ICON_TIME_TRAVEL
        if title is None:
            title = f"{ICON_TIME_TRAVEL} Time Travel" if self._time_travel else f"{self.room.icon} {self.room.label}"
        r = g.draw_text(title, px, frame.centerx, y, "mono-bold", P.ACCENT, anchor="center", track=0.04)
        if saved:
            g.draw_text(f"{ICON_STAR} Saved", round(px * 0.85), r.right + px, y, "mono", P.MUTED, anchor="midleft")
        right, x = self._battery_text(), frame.right
        if self._effective_volume() == 0:
            right = f"{ICON_VOLUME_OFF}  {right}".strip()
        if right:
            x = g.draw_text(right, px, x, y, "mono", P.MUTED, anchor="midright").x - px
        sm = self._keyboard_state_machine
        if sm.shift_held or (sm.sticky_shift and self.room.uses_sticky_shift):
            draw_key(g, "⇧ Shift", round(px * 0.85), x, y, anchor="midright", fill=P.PRIMARY, ink=P.ON_PRIMARY)

    def _legend_metrics(self) -> tuple:
        """(key size, key pitch, outline pad) of the sticker keyboard."""
        g = self.g
        size = g.vh(LEGEND_KEY_VH)
        return size, size + max(2, g.vh(0.25)), g.vh(0.6)

    def _legend_width(self) -> int:
        size, pitch, pad = self._legend_metrics()
        return round(12.5 * pitch) - (pitch - size) + 2 * pad

    def _draw_legend(self, frame, bottom: int):
        """A tiny keyboard in the sticker colors, so a kid without stickers can
        find a color before pressing; only the last key, popped out bigger,
        shows its letter. Its
        outline's bottom edge sits at `bottom`."""
        g = self.g
        size, pitch, pad = self._legend_metrics()
        board = pygame.Rect(frame.x + pad, 0, round(12.5 * pitch) - (pitch - size), 4 * pitch - (pitch - size))
        board.bottom = bottom - pad
        g.rect(P.HAIR, board.inflate(2 * pad, 2 * pad), width=1, radius=pad + size // 4)
        popped = None
        for r, (row, stagger) in enumerate(LEGEND_ROWS):
            for i, key in enumerate(row):
                cap = pygame.Rect(board.x + round((stagger + i) * pitch), board.y + r * pitch, size, size)
                if key == self._legend_key:
                    popped = key, cap
                else:
                    g.rect(get_key_color(key), cap, radius=size // 5)
        if popped:
            key, cap = popped
            px = g.vh(LEGEND_POP_VH)
            big = pygame.Rect(0, 0, round(px * 1.35), round(px * 1.35))
            big.center = cap.center
            g.rect(P.BG, big.inflate(4, 4), radius=big.w // 4)
            draw_color_cap(g, KID_MATH_REMAP.get(key, key).upper(), get_key_color(key), big, px, radius=big.w // 5)

    def _draw_status(self, frame, left=None, tabs=True):
        """The strip under the viewport: keyboard note, the Esc pill and room
        names (active one in inverse video); a family room's name, lit, in the right corner."""
        g = self.g
        y = g.stage.bottom - g.vh(STATUS_TEXT_VH)
        if self._littles_mode:
            g.draw_text("Littles Mode · Hold Esc to exit", g.em(0.92), frame.centerx, y, "mono", P.MUTED, anchor="center")
            return
        left = left if left is not None else "Keyboard only, on purpose"
        family = self.family_room if tabs else None
        px, parts = self._status_layout(frame, left, tabs)
        g.draw_text(left, px, frame.x, y, "mono", P.DIM, anchor="midleft")
        esc_pill = draw_keycap(g, f"Esc {ICON_MENU}", px, parts["esc"].x, y)
        here = self.family_room or self.active_room
        for rid, label, r in parts["tabs"]:
            draw_label(g, label, px, r.centerx, y, P.MUTED, anchor="center", on=rid == here)
        if family:
            draw_label(g, family.tab, px, frame.right, y, anchor="midright", on=True)
        return esc_pill

    def _status_layout(self, frame, left: str, tabs: bool = True):
        """(px, {left, esc, tabs, right} rects) for the status strip: the
        largest text up to em(0.92) at which the corners and the centered Esc
        pill and room tabs fit the frame side by side."""
        g = self.g
        names = [(rid, f"{self.rooms[rid].icon} {self.rooms[rid].label}") for rid in self.kid_rooms] if tabs else []
        family = self.family_room if tabs else None
        reserve = self._legend_width() if self._legend_visible and not self._code_panel_active else 0

        def widths(px):
            pad, gap = round(px * 1.4), round(px * 0.55)
            mid = [g.measure(f"Esc {ICON_MENU}", px, "mono")[0] + pad] + \
                  [g.measure(t, px, "mono-bold")[0] + pad for _, t in names]
            rw = g.measure(family.tab, px, "mono-bold")[0] + pad if family else 0
            return gap, mid, max(reserve, g.measure(left, px, "mono")[0]), rw

        def need(px):
            gap, mid, lw, rw = widths(px)
            return sum(mid) + gap * (len(mid) + 3) + 2 * max(lw, rw)

        px = g.em(0.92)
        if need(px) > frame.w:
            px = max(6, px * frame.w // need(px))
            while px > 6 and need(px) > frame.w:
                px -= 1
        gap, mid, lw, rw = widths(px)
        x = frame.centerx - (sum(mid) + gap * (len(mid) - 1)) // 2
        rects = []
        for w in mid:
            rects.append(pygame.Rect(x, 0, w, 1))
            x += w + gap
        return px, {"left": pygame.Rect(frame.x, 0, lw, 1), "esc": rects[0],
                    "tabs": [(rid, t, r) for (rid, t), r in zip(names, rects[1:])],
                    "right": pygame.Rect(frame.right - rw, 0, rw, 1)}

    def _draw_save_flash(self, frame):
        """A camera flash over the frame that fades out, so a save is seen on the work itself."""
        t = (time.monotonic() - self._save_flash_at) / SAVE_FLASH_S if self._save_flash_at is not None else 1
        if t >= 1:
            self._save_flash_at = None
            return
        veil = pygame.Surface(frame.size)
        veil.fill((255, 255, 255))
        veil.set_alpha(round(200 * (1 - t) ** 2))
        self.g.surface.blit(veil, frame)

    def _draw_toasts(self):
        """A light centered pill above the status strip, stacking upward, so a
        transient message stands apart from the dark chrome and never lands on
        the room's content. A toast's picture sits left of its text."""
        g = self.g
        pad = g.vh(1.1)
        y = g.stage.bottom - g.vh(11)
        for t in reversed(self._toasts[-3:]):
            parts = [s for s in (t.picture, t.text and g.text(t.text, g.vh(2.4), "mono-bold", P.ON_PRIMARY)) if s]
            w = sum(s.get_width() for s in parts) + pad * (len(parts) - 1)
            pill = pygame.Rect(0, 0, w, max(s.get_height() for s in parts)).inflate(pad * 2, pad * 2)
            pill.midbottom = (g.w // 2, y + pad)
            g.rect(P.ACCENT, pill, radius=g.em(0.5))
            x = pill.x + pad
            for s in parts:
                x = g.surface.blit(s, s.get_rect(midleft=(x, pill.centery))).right + pad
            y = pill.top - g.vh(1.4)


def _read(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


_CRASH_LOG_PATHS = ("/var/log/purple/crash.log", "/tmp/purple-crash.log")


def _write_crash(header: str, exc_type, exc_value, exc_tb):
    import traceback
    from datetime import datetime
    body = f"\n===== {datetime.now().isoformat(timespec='seconds')} {header} =====\n" \
           + "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    for path in _CRASH_LOG_PATHS:
        try:
            with open(path, "a") as f:
                f.write(body)
            return
        except OSError:
            continue


def _install_crash_logger():
    prev = sys.excepthook
    sys.excepthook = lambda t, v, tb: (_write_crash("uncaught exception", t, v, tb), prev(t, v, tb))
    prev_thread = threading.excepthook

    def _thread_hook(args):
        _write_crash(f"thread {args.thread.name if args.thread else '?'}", args.exc_type, args.exc_value, args.exc_traceback)
        prev_thread(args)
    threading.excepthook = _thread_hook


def main():
    import signal
    _install_crash_logger()
    if os.environ.get("PURPLE_NO_EVDEV") != "1":
        try:
            check_evdev_available()
        except RuntimeError as e:
            print(f"\n  Purple Computer cannot start:\n  {e}\n", file=sys.stderr)
            sys.exit(1)
    app = PurpleApp(windowed=os.environ.get("PURPLE_WINDOWED") == "1",
                    size=_env_size())
    signal.signal(signal.SIGTERM, lambda s, f: app.exit())
    signal.signal(signal.SIGINT, lambda s, f: app.exit())
    app.run()


def _env_size():
    v = os.environ.get("PURPLE_WINDOW_SIZE", "")
    if "x" in v:
        w, h = v.split("x", 1)
        return int(w), int(h)
    return None


if __name__ == "__main__":
    main()
