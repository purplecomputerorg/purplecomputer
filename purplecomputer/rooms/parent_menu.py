"""Parent Menu: hold Esc. Install, Littles Mode, code and looping toggles,
ALL CAPS, sound lock, display, PIN, terminal, support, shut down."""

import asyncio
import json
import math
import os
import re
import select
import subprocess
import threading
import time
from pathlib import Path

import pygame

from .. import boot_log, diagnostics, i18n
from ..backlight import set_level as set_backlight_level
from .. import palette as P
from ..gfx import FONT_DIR, mix
from ..audio import VOLUME_TOP, adjacent_volume, lock_badge, volume_badge, volume_step
from ..tts import VOICE_NAMES, VOICE_NATURAL, VOICE_QUICK, natural_voice_available
from ..constants import (
    DISK_BY_LABEL_DIR, PAYLOAD_DIR, REBOOT_BIN, SUPPORT_EMAIL, USB_LABELS,
    is_debug, is_live_boot, is_usb_cached, is_usb_needed, is_usb_present, is_usb_reinserted,
)
from ..input import KeyCode, PowerButtonEvent, RawKeyEvent
from ..keyboard import CharacterAction, ControlAction, NavigationAction
from ..ui import (CANCELLED, DOWN, LEFT, RIGHT, UP, Confirm, Dialog, Overlay, Picker, draw_field, draw_fill_pill, draw_key_hint,
                  draw_key_lines, draw_scrim, draw_setting_rows, draw_text_caret, draw_window, field_height, window_title_height)
from .rooms_screen import RoomsScreen, rooms_label
from .sleep_screen import FullScreen
from ..kids import KidsScreen, computer_name, many, write_computer_name
from .. import old_install
from ..old_install import PAYLOAD_PATH
from ..settings import adopt as adopt_settings

DEFAULT_COMPUTER_NAME = "My Purple Computer"
CREDITS = "Credits: purplecomputer.org/licenses"

# ---------------------------------------------------------------------------
# Display settings (xrandr brightness / gamma)
# ---------------------------------------------------------------------------
DISPLAY_SETTINGS_FILE = Path.home() / ".config" / "purple" / "display.json"
BRIGHTNESS_MIN, BRIGHTNESS_MAX, BRIGHTNESS_STEP, BRIGHTNESS_DEFAULT = 0.5, 1.0, 0.1, 1.0
CONTRAST_MIN, CONTRAST_MAX, CONTRAST_STEP, CONTRAST_DEFAULT = 0.7, 1.3, 0.1, 1.0


def load_display_settings() -> dict:
    try:
        if DISPLAY_SETTINGS_FILE.exists():
            data = json.loads(DISPLAY_SETTINGS_FILE.read_text())
            return {"brightness": float(data.get("brightness", BRIGHTNESS_DEFAULT)),
                    "contrast": float(data.get("contrast", CONTRAST_DEFAULT))}
    except Exception:
        pass
    return {"brightness": BRIGHTNESS_DEFAULT, "contrast": CONTRAST_DEFAULT}


def save_display_settings(settings: dict) -> bool:
    try:
        DISPLAY_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        DISPLAY_SETTINGS_FILE.write_text(json.dumps(settings, indent=2))
        return True
    except Exception:
        return False


_cached_xrandr_outputs = None


def _get_xrandr_outputs() -> list:
    global _cached_xrandr_outputs
    if _cached_xrandr_outputs is not None:
        return _cached_xrandr_outputs
    try:
        result = subprocess.run(["xrandr", "--query"], capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            return []
        _cached_xrandr_outputs = [line.split()[0] for line in result.stdout.splitlines() if " connected" in line]
        return _cached_xrandr_outputs
    except Exception:
        return []


def _check_xrandr_works() -> bool:
    outputs = _get_xrandr_outputs()
    if not outputs:
        return False
    try:
        result = subprocess.run(["xrandr", "--output", outputs[0], "--brightness", "1.0", "--gamma", "1.0:1.0:1.0"],
                                capture_output=True, text=True, timeout=5)
        out = result.stdout + result.stderr
        if "need crtc" in out or "not found" in out:
            return False
        return result.returncode == 0
    except Exception:
        return False


_display_control_available = None


def display_control_available() -> bool:
    global _display_control_available
    if _display_control_available is None:
        _display_control_available = _check_xrandr_works()
    return _display_control_available


def apply_display_settings(brightness: float, contrast: float) -> bool:
    brightness = max(BRIGHTNESS_MIN, min(BRIGHTNESS_MAX, brightness))
    contrast = max(CONTRAST_MIN, min(CONTRAST_MAX, contrast))
    # A real backlight dims the panel (and saves power); xrandr then stays at full
    if set_backlight_level(brightness):
        brightness = 1.0
    if not display_control_available():
        return False
    outputs = _get_xrandr_outputs()
    if not outputs:
        return False
    gamma = 2.0 - contrast
    gamma_str = f"{gamma:.1f}:{gamma:.1f}:{gamma:.1f}"
    try:
        for output in outputs:
            subprocess.Popen(["xrandr", "--output", output, "--brightness", str(brightness), "--gamma", gamma_str],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def apply_saved_display_settings():
    s = load_display_settings()
    if s["brightness"] != BRIGHTNESS_DEFAULT or s["contrast"] != CONTRAST_DEFAULT:
        apply_display_settings(s["brightness"], s["contrast"])
    else:
        # Undo a dimmed sleep screen if the app restarted while it was up
        set_backlight_level(BRIGHTNESS_DEFAULT)


class DisplaySettingsScreen(Dialog):
    title = "Display"
    hint = f"{UP} {DOWN} choose   {LEFT} {RIGHT} change   {{Esc}} done"
    width_pct = 50

    def __init__(self, app):
        super().__init__(app)
        s = load_display_settings()
        self._brightness, self._contrast = s["brightness"], s["contrast"]
        self._focus = 0

    def body_height(self, g):
        return 2 * g.em(2.7)

    def draw_body(self, g, rect):
        rows = [("Brightness", self._brightness, BRIGHTNESS_MIN, BRIGHTNESS_MAX, BRIGHTNESS_STEP, BRIGHTNESS_MAX),
                ("Contrast", self._contrast, CONTRAST_MIN, CONTRAST_MAX, CONTRAST_STEP, 1.0)]
        draw_setting_rows(g, rect, [(label, "Normal" if (offset := round((value - normal) / step)) == 0 else f"{offset:+d}",
                                     (value - lo) / (hi - lo), True) for label, value, lo, hi, step, normal in rows],
                          self._focus, "Normal")

    def _save_and_apply(self):
        apply_display_settings(self._brightness, self._contrast)
        save_display_settings({"brightness": self._brightness, "contrast": self._contrast})

    async def handle(self, action):
        if isinstance(action, NavigationAction):
            d = action.direction
            if d in ("up", "down"):
                self._focus = 0 if d == "up" else 1
            elif d in ("left", "right"):
                sign = 1 if d == "right" else -1
                if self._focus == 0:
                    self._brightness = max(BRIGHTNESS_MIN, min(BRIGHTNESS_MAX, self._brightness + sign * BRIGHTNESS_STEP))
                else:
                    self._contrast = max(CONTRAST_MIN, min(CONTRAST_MAX, self._contrast + sign * CONTRAST_STEP))
                self._save_and_apply()
            self.app.invalidate()
        elif isinstance(action, ControlAction) and action.is_down and action.action in ("enter", "escape"):
            self.close(True)


# ---------------------------------------------------------------------------
# Pickers
# ---------------------------------------------------------------------------


class LittlesExitScreen(Picker):
    title = "Exit Littles Mode?"
    OPTIONS = [("exit", "Yes, exit"), ("go_back", "No, go back"), ("switch", "Switch activity"), ("parent", "Parent Menu")]
    default_selected = 1
    escape_value = "go_back"


class LittlesModeScreen(Picker):
    title = "Littles Mode"
    DESCRIPTION = "One activity, no menus, no switching"
    OPTIONS = [(None, "Off", "All rooms, full experience"),
               ("music", "Music", "Every key plays a sound and shows a color"),
               ("music_noscreen", "No-Screen Music", "Sounds only, screen stays dark"),
               ("art", "Art", "Every key puts color on the canvas")]
    escape_value = CANCELLED

    def __init__(self, app):
        super().__init__(app)
        from ..settings import get_littles_mode
        current = get_littles_mode()
        self.selected = next((i for i, o in enumerate(self.OPTIONS) if o[0] == current), 0)

    def _on_confirm(self, value):
        from ..settings import set_littles_mode
        set_littles_mode(value)
        self.close(value)


def littles_name(mode) -> str:
    return next((o[1] for o in LittlesModeScreen.OPTIONS if o[0] == mode), str(mode).title())


class _YesNo(Picker):
    OPTIONS = [(True, "Yes"), (False, "No")]
    escape_value = CANCELLED
    getter = None

    def __init__(self, app):
        super().__init__(app)
        self.selected = 0 if self.getter() else 1


FEATURES = {  # key: (name, what it does, setting, app flag, undo when turned off)
    "code": ("Code Space", "Write code in Music, Art and Blocks",
             "code_panel", "_code_panel_enabled", lambda app: app.room.close_code_panel()),
    "looping": ("Music Looping", "Hold Enter in Music to loop what was just played",
                "music_looping", "_music_looping_enabled", lambda app: app.rooms["music"].stop_sound()),
    "notes": ("Note Names", "Hold Shift in Music and press C to play the note C",
              "music_note_names", "_music_note_names_enabled", lambda app: None),
}


def _feature_on(key) -> bool:
    from .. import settings
    return getattr(settings, f"get_{FEATURES[key][2]}")()


def _yes(on) -> str:
    return "Yes" if on else "No"


def _features_label() -> str:
    return f"Features: {sum(map(_feature_on, FEATURES))} of {len(FEATURES)} On"


class FeaturesScreen(Picker):
    title = "Features"
    DESCRIPTION = "Extras for older kids"
    hint = f"{UP} {DOWN} choose   {{Enter}} turn on or off   {{Esc}} back"

    def __init__(self, app):
        super().__init__(app, self._options())

    def _options(self) -> list:
        return [(k, f"{name}: {_yes(_feature_on(k))}", desc) for k, (name, desc, *_) in FEATURES.items()] + [(None, "Done")]

    def _on_confirm(self, key):
        if key is None:
            return self.close(True)
        from .. import settings
        _, _, setting, flag, undo = FEATURES[key]
        on = not _feature_on(key)
        getattr(settings, f"set_{setting}")(on)
        setattr(self.app, flag, on)
        if not on:
            undo(self.app)
        self.options = self._options()
        self.app.invalidate()


class PurplePacksScreen(Picker):
    """Each Purple Pack added from a USB drive, and the ones put off for later. Opening it reads a
    plugged-in drive again, for a pack that wasn't offered when the drive went in."""
    title = "Purple Packs"
    DESCRIPTION = "Pictures, words, and sounds from Purple Studio."

    def __init__(self, app):
        super().__init__(app, self._options())

    def on_open(self):
        self.app.look_for_packs(self._looked)

    def _looked(self, note):
        self.DESCRIPTION = note or type(self).DESCRIPTION
        self.app.invalidate()

    def on_packs_changed(self):
        self.options = self._options()
        self.selected = min(self.selected, len(self.options) - 1)
        self.app.invalidate()

    def _options(self) -> list:
        from ..pack_arrivals import later
        from ..pack_manager import get_installer
        return ([(p["id"], p["name"], _pack_for(p["id"]) if many() else "{Enter} to remove") for p in get_installer().list_installed()]
                + [(("add", d, m), m["name"], "Not added yet · {Enter} to add") for d, m in later()] + [(None, "Done")])

    def _on_confirm(self, pack_id):
        if pack_id is None:
            return self.close(True)
        if isinstance(pack_id, tuple):
            return self.app.add_waiting_packs([pack_id[1:]])
        name = self.options[self.selected][1]
        if not many():
            return self._ask_remove(pack_id, name)
        from ..settings import get_kids
        picker = Picker(self.app, [(("for", None), "For everyone")] + [(("for", k), f"Just {computer_name(k)}") for k in get_kids()]
                        + [("remove", f"Remove {name}"), (None, "Never mind")])
        picker.title, picker.dim_values = name, {"remove"}
        self.app.push(picker, on_close=lambda choice: self._chose(pack_id, name, choice))

    def _chose(self, pack_id, name, choice):
        from ..settings import set_pack_kid
        if choice == "remove":
            self._ask_remove(pack_id, name)
        elif choice:
            set_pack_kid(pack_id, choice[1])
            self.app.refresh_packs()
            self.options = self._options()

    def _ask_remove(self, pack_id, name):
        self.app.push(Confirm(self.app, f"Remove {name}?", "Plug in a USB drive with it to add it again.",
                              yes="Remove", no="Keep"), on_close=lambda yes: yes is True and self._remove(pack_id))

    def _remove(self, pack_id: str):
        from ..pack_manager import get_installer
        from ..settings import set_pack_added, set_pack_kid
        if get_installer().uninstall_pack(pack_id)[0]:
            set_pack_added(pack_id, None)
            set_pack_kid(pack_id, None)
            self.app.refresh_packs()
        self.options = self._options()
        self.selected = min(self.selected, len(self.options) - 1)
        self.app.invalidate()


def _purple_packs_label() -> str:
    from ..pack_manager import get_installer
    return f"Purple Packs: {len(get_installer().list_installed())}"


def _has_purple_packs() -> bool:
    from ..pack_arrivals import later
    from ..pack_manager import get_installer
    return bool(get_installer().list_installed() or later())


def _pack_for(pack_id: str) -> str:
    from ..settings import get_pack_kid
    kid = get_pack_kid(pack_id)
    return "For everyone" if kid is None else f"Just {computer_name(kid)}"


def _kids_need_install() -> bool:
    from .. import key_save
    return is_live_boot() and not key_save.active()


def _kids_label() -> str:
    from ..settings import get_kids
    if _kids_need_install():
        return "Kid Profiles (install Purple first)"
    return f"Kid Profiles: {len(get_kids())}" if many() else "Kid Profiles"


class AllCapsScreen(_YesNo):
    title = "ALL CAPS"
    DESCRIPTION = "Show every letter as a capital letter"
    OPTIONS = [(True, "On"), (False, "Off")]

    @staticmethod
    def getter():
        from ..settings import get_all_caps
        return get_all_caps()


class VoiceScreen(Picker):
    """Pick the synthesizer: Piper (Natural) or flite (Quick)."""
    title = "Voice"
    DESCRIPTION = "The voice Purple speaks with"
    OPTIONS = [(VOICE_NATURAL, "Natural", "Smoother, but slower on older laptops"),
               (VOICE_QUICK, "Quick", "Simpler, and never keeps a kid waiting")]
    escape_value = CANCELLED

    def __init__(self, app):
        super().__init__(app)
        from ..settings import get_voice
        self.selected = next((i for i, opt in enumerate(self.OPTIONS) if opt[0] == get_voice()), 0)


class LanguageScreen(Picker):
    title = "Language"
    DESCRIPTION = "The language Purple's menus, messages, and voice are in"
    escape_value = CANCELLED

    def __init__(self, app):
        langs = i18n.languages().values()
        super().__init__(app, [(i18n.ENGLISH, "English")] + [(lang.code, lang.name, lang.english_name) for lang in langs])
        current = i18n.interface_language()
        self.selected = next((i for i, o in enumerate(self.options) if current and o[0] == current.code), 0)


class SecondLanguageScreen(Picker):
    title = "Second Language"
    DESCRIPTION = "Play shows and says words in this language too"
    escape_value = CANCELLED

    def __init__(self, app):
        main = i18n.interface_language()
        langs = ([i18n.ENGLISH_LANGUAGE] if main else []) + [lang for lang in i18n.languages().values() if lang is not main]
        super().__init__(app, [(None, "Off")] + [(lang.code, lang.name, lang.english_name) for lang in langs])
        current = i18n.second_language()
        self.selected = next((i for i, o in enumerate(self.options) if current and o[0] == current.code), 0)


def _language_menu_label() -> str:
    lang = i18n.interface_language()
    return f"Language: {lang.name if lang else 'English'}"


def _second_language_menu_label() -> str:
    lang = i18n.second_language()
    return f"Second Language: {lang.name if lang else 'Off'}"


def _voice_menu_label(pref: str) -> str:
    return f"Voice: {VOICE_NAMES.get(pref, VOICE_NAMES[VOICE_NATURAL])}"


class FakeKeyScreen(Picker):
    """Dev and debug only: hardware keys a VM can't pass through (UTM drops Mac media keys)."""
    title = "Press a Key"
    DESCRIPTION = "Sent to Purple once this menu closes"
    OPTIONS = [(KeyCode.KEY_VOLUMEUP, "Volume Up"), (KeyCode.KEY_VOLUMEDOWN, "Volume Down"), (KeyCode.KEY_MUTE, "Mute"),
               (KeyCode.KEY_BRIGHTNESSUP, "Brightness Up"), (KeyCode.KEY_CAPSLOCK, "Caps Lock"),
               ("tap", "Power Button")]
    escape_value = CANCELLED


def send_fake_key(app, key):
    async def send():
        if key == "tap":
            await app._handle_power_button_event(PowerButtonEvent(key, time.monotonic()))
            return
        for down in (True, False):
            await app._handle_raw_key_event(RawKeyEvent(key, down, time.monotonic()))
    # Wait out the Enter release so the key lands on the room, not mid-chord.
    app.timers.after(0.4, lambda: asyncio.ensure_future(send()))


class PinActionScreen(Picker):
    title = "Parent PIN"
    OPTIONS = [("change", "Change PIN"), ("clear", "Turn Off")]


class InstallConfirmScreen(Picker):
    title = "Install Purple Computer"
    DESCRIPTION = ("This will set up Purple Computer\non this laptop.\n\n"
                   f"[bold {P.DANGER}]Everything on this computer\nwill be erased.[/]")
    OPTIONS = [(True, "Yes, install"), (False, "No, go back")]
    default_selected = 1
    escape_value = False

    async def handle(self, action):
        if isinstance(action, CharacterAction) and not action.is_repeat:
            return self.close(False)
        await super().handle(action)


class _UpdateScreen(InstallConfirmScreen):
    title = "Update Purple Computer"
    KEEPS = ""

    def __init__(self, app):
        super().__init__(app)
        self.DESCRIPTION = f"{old_install.key_has()}\n{self.KEEPS}"


class ReinstallConfirmScreen(_UpdateScreen):
    KEEPS = "Updating keeps your kid's work\nand settings."
    OPTIONS = [("keep", "Update and keep everything"), (False, "No, go back"), ("fresh", "Update and start fresh")]
    dim_values = {"fresh"}
    default_selected = 0

    def _on_confirm(self, value):
        if value == "fresh":
            self.app.push(StartFreshConfirmScreen(self.app), on_close=lambda ok: ok and self.close(True))
        else:
            self.close(value)


class _QuietAtFirst:
    """Opened by a keypress on the welcome screen: a second quick press, or that key repeating, doesn't answer it."""
    QUIET_S = 1.0

    def on_open(self):
        super().on_open()
        self._quiet_until = time.monotonic() + self.QUIET_S

    async def handle(self, action):
        if time.monotonic() >= self._quiet_until:
            await super().handle(action)


class InstallOverScreen(_QuietAtFirst, ReinstallConfirmScreen):
    """After the live welcome screen, on a laptop that already has Purple."""
    title = "Update Purple on this laptop?"
    OPTIONS = [("keep", "Update and keep everything"), ("fresh", "Update and start fresh"),
               (False, "Just play for now", "What's made now won't be kept when you update")]
    default_selected = 2
    gap_before = {False}


class EmptyUpdateScreen(_UpdateScreen):
    """A laptop whose Purple has settings but no work (v1): the Key's work comes over whole."""
    KEEPS = "Updating keeps its settings and PIN."
    OPTIONS = [(True, "Update"), (False, "No, go back")]
    default_selected = 0


class EmptyInstallOverScreen(_QuietAtFirst, EmptyUpdateScreen):
    title = InstallOverScreen.title
    OPTIONS = [(True, "Update"), (False, "Just play for now")]
    default_selected = 1


class StartFreshConfirmScreen(InstallConfirmScreen):
    title = "Start Fresh"
    DESCRIPTION = f"[bold {P.DANGER}]This erases everything your kid\nsaved on this laptop.[/]"
    OPTIONS = [(True, "Erase and update"), (False, "Go back")]


class UnreadableReinstallScreen(InstallConfirmScreen):
    DESCRIPTION = ("Purple is already set up on this laptop,\nbut what it saved could not be read.\n\n"
                   f"[bold {P.DANGER}]Installing will erase it.[/]\n\n"
                   "(Technical: the old Purple partition\ncould not be mounted or copied.)")
    OPTIONS = [(True, "Install anyway"), (False, "No, go back")]


# ---------------------------------------------------------------------------
# Sound: volume + lock + test tone
# ---------------------------------------------------------------------------
def _volume_menu_label(lock) -> str:
    return "Sound" if lock is None else f"Sound: {lock_badge(lock)[2]}"


class ParentVolumeModal(Dialog):
    """With Limit on, the slider edits the ceiling and the kid's keys keep
    working below it; a limit at 0 is Silent Mode."""
    title = "Volume"
    width_pct = 50

    def __init__(self, app):
        super().__init__(app)
        self._focus = "volume"

    hint = f"{UP} {DOWN} choose   {LEFT} {RIGHT} change   {{Space}} hear it   {{Esc}} done"

    def _note(self):
        return "The kid can't go louder than this. 0 is silent." if self.app._volume_lock is not None else \
            "Turn Limit on to cap how loud the kid can turn it up."

    def body_height(self, g):
        return 2 * g.em(2.7) + g.em(1.2) + g.markup_size(self._note(), g.em(0.85), "mono", self.inner_width(g))[1]

    def _slider_level(self) -> int:
        lock = self.app._volume_lock
        return self.app.volume_level if lock is None else lock

    def draw_body(self, g, rect):
        level, limited = self._slider_level(), self.app._volume_lock is not None
        y = draw_setting_rows(g, rect, [("Volume", "Silent Mode" if level == 0 else volume_badge(level)[2], volume_step(level) / VOLUME_TOP, True),
                                        ("Limit", "On" if limited else "Off", float(limited), False)],
                              ["volume", "lock"].index(self._focus), "Silent Mode")
        g.draw_markup(self._note(), g.em(0.85), rect.x, y + g.em(0.3), "mono", P.MUTED, rect.w, "center", P.SURFACE)

    async def handle(self, action):
        if isinstance(action, NavigationAction):
            d = action.direction
            if d == "down":
                self._focus = "lock"
            elif d == "up":
                self._focus = "volume"
            elif d in ("left", "right") and self._focus == "volume":
                self._adjust(d == "right")
            elif d in ("left", "right") and (d == "right") != (self.app._volume_lock is not None):
                self._toggle_lock()
            self.app.invalidate()
            return
        if isinstance(action, ControlAction) and action.is_down and not action.is_repeat:
            if action.action == "space":
                self._play_test_sound()
            elif action.action == "enter" and self._focus == "lock":
                self._toggle_lock()
            elif action.action in ("enter", "escape"):
                self.app._apply_volume_system()
                self.close(None)

    def _adjust(self, up: bool):
        cur = self._slider_level()
        new = adjacent_volume(cur, up)
        if new == cur:
            return
        if self.app._volume_lock is None:
            self.app.volume_level = new
        else:
            self._write_lock(new)
        self.app._apply_volume()

    def _toggle_lock(self):
        self._write_lock(None if self.app._volume_lock is not None else self.app.volume_level)
        self.app._apply_volume()

    def _write_lock(self, level):
        from ..settings import set_volume_lock
        set_volume_lock(level)
        self.app._volume_lock = level

    def _play_test_sound(self):
        level = self._slider_level()
        if level == 0:
            return
        from ..audio import set_system_volume
        set_system_volume(level, wait=True)
        try:
            from ..audio import play_safe
            from ..mixer import warm_mixer
            if not warm_mixer():
                return
            from ..sounds import core_sounds
            path = core_sounds() / "glockenspiel" / "c5.ogg"
            if path.exists():
                sound = pygame.mixer.Sound(str(path))
                sound.set_volume(level / 100)
                play_safe(sound)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# PIN and name entry
# ---------------------------------------------------------------------------


class _Entry(Dialog):
    """A dialog with a description and a boxed field below it; an error
    takes the description's place."""

    hint = "{Enter} confirm   {Esc} cancel"
    width_pct = 46

    def __init__(self, app, title, description):
        super().__init__(app)
        self.title = title
        self._description = description
        self._error = ""

    def _field_y(self, g):
        return g.markup_size(self._description, g.em(0.92), "mono", self.inner_width(g), g.vh(0.4))[1] + g.em(1.4)

    def body_height(self, g):
        return self._field_y(g) + field_height(g.em(1.05)) + g.em(0.8)

    def fill_field(self, g, box, px):
        pass

    def draw_body(self, g, rect):
        desc = self._error or self._description
        g.draw_markup(desc, g.em(0.92), rect.x, rect.y, "mono", P.DANGER if self._error else P.MUTED, rect.w, "center", P.SURFACE, g.vh(0.4))
        px = g.em(1.05)
        self.fill_field(g, pygame.Rect(rect.x, rect.y + self._field_y(g), rect.w, field_height(px)), px)


class PinEntry(_Entry):
    _LEN = 4

    def __init__(self, app, title="Enter PIN", description="Type 4 digits.\nForgot it? Reinstall from USB to reset.",
                 verify=None, error_message="Wrong PIN, try again."):
        super().__init__(app, title, description)
        self._verify = verify
        self._error_message = error_message
        self._pin = ""
        self._ignore_keys = {"escape"}   # the parent may still be holding Esc from opening this

    def fill_field(self, g, box, px):
        """One small box per digit; the caret waits in the next empty one."""
        side, gap = box.h, round(px * 0.6)
        x = box.centerx - (self._LEN * side + (self._LEN - 1) * gap) // 2
        lh = g.line_height(px, "mono")
        for i in range(self._LEN):
            slot = pygame.Rect(x + i * (side + gap), box.y, side, side)
            draw_field(g, slot, px)
            if i < len(self._pin):
                g.draw_text("●", px, slot.centerx, slot.centery, "mono", P.TEXT, anchor="center")
            elif i == len(self._pin):
                draw_text_caret(g, slot.centerx - max(2, int(px * 0.55)) // 2, slot.centery - lh // 2, px)

    def _submit(self):
        if len(self._pin) != self._LEN:
            self._error = "Type 4 digits."
        elif self._verify is not None and not self._verify(self._pin):
            self._pin, self._error = "", self._error_message
        else:
            return self.close(self._pin)
        self.app.invalidate()

    async def handle(self, action):
        if isinstance(action, ControlAction):
            key = action.action
            if not action.is_down:
                self._ignore_keys.discard(key)
                return
            if key in self._ignore_keys:
                return
            if key == "escape":
                self.close(None)
            elif key == "enter":
                self._submit()
            elif key == "backspace" and self._pin:
                self._pin, self._error = self._pin[:-1], ""
                self.app.invalidate()
        elif isinstance(action, CharacterAction) and not action.is_repeat:
            ch = action.char
            if ch and ch.isdigit() and len(self._pin) < self._LEN:
                self._pin += ch
                self._error = ""
                self.app.invalidate()
                if len(self._pin) == self._LEN:
                    self._submit()


_NAME_MAX = 24


class ComputerNameScreen(_Entry):
    """Returns the trimmed name (maybe empty) or CANCELLED."""

    _MIN_LEN = 3

    def __init__(self, app, title="Name this computer", description="Optional. Leave blank to skip.", initial="", taken=()):
        super().__init__(app, title, description)
        self._name = initial
        self._taken = taken

    def fill_field(self, g, box, px):
        draw_field(g, box, px)
        x = box.x + round(px * 0.7)
        y = box.centery - g.line_height(px, "mono") // 2
        if self._name:
            x = g.draw_text(self._name, px, x, y, "mono", P.TEXT).right
        else:
            g.draw_text(DEFAULT_COMPUTER_NAME, px, x + px, y, "mono", P.DIM)
        draw_text_caret(g, x, y, px)

    async def handle(self, action):
        if isinstance(action, ControlAction) and action.is_down:
            key = action.action
            if key == "escape":
                return self.close(CANCELLED)
            if key == "enter":
                trimmed = self._name.strip()
                if not self._name:
                    return self.close("")
                if len(trimmed) < self._MIN_LEN:
                    self._error = f"Use {self._MIN_LEN}+ letters or leave blank."
                elif trimmed[:_NAME_MAX] in self._taken:
                    self._error = "Another computer here has that name."
                else:
                    return self.close(trimmed[:_NAME_MAX])
            elif key == "backspace" and self._name:
                self._name, self._error = self._name[:-1], ""
            elif key == "space" and len(self._name) < _NAME_MAX:
                self._name, self._error = self._name + " ", ""
            self.app.invalidate()
        elif isinstance(action, CharacterAction) and not action.is_repeat and action.char and len(self._name) < _NAME_MAX:
            self._name, self._error = self._name + action.char, ""
            self.app.invalidate()


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------
_ANSI_ESCAPE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
_NOMINAL_WRITE_SECS = 420.0
_INSTALL_STAGES = [
    ("Detecting internal disk",       5,  "Getting started...",            4,   False),
    ("Found internal disk",           8,  "Getting started...",            3,   False),
    ("Writing Purple Computer",       10, "Setting up Purple Computer...", _NOMINAL_WRITE_SECS, True),
    ("Reloading partition table",     70, "Double-checking everything...", 8,   False),
    ("Verifying disk write",          72, "Double-checking everything...", 180, True),
    ("Disk verification passed",      85, "Double-checking everything...", 3,   False),
    ("Rebuilding partition table",    86, "Almost ready...",               8,   False),
    ("Waiting for partition devices", 88, "Almost ready...",               10,  False),
    ("Checking root filesystem",      90, "Almost ready...",               25,  False),
    ("Growing root filesystem",       92, "Almost ready...",               25,  False),
    ("Setting up boot",               94, "Almost ready...",               50,  False),
    ("Boot setup complete",           98, "Almost ready...",               5,   False),
]


def _build_eta_curve():
    pts = [(_INSTALL_STAGES[0][1], 0.0)]
    cum = 0.0
    for i, (_, pct, _disp, nominal, _pv) in enumerate(_INSTALL_STAGES):
        cum += nominal
        nxt = _INSTALL_STAGES[i + 1][1] if i + 1 < len(_INSTALL_STAGES) else 100
        pts.append((nxt, cum))
    return pts, cum


_ETA_CURVE, _ETA_TOTAL_SECS = _build_eta_curve()
_SENTINEL = Path('/run/purple-install-complete')


def _bios_steps(intro, steps, outro):
    """Centered text with the numbered steps padded to one width, so they stay in a column."""
    return (intro + "\n\n" + "\n".join(step.ljust(44) for step in steps) + "\n\n" + outro
            + f"\n\nStuck? Contact us: {SUPPORT_EMAIL}")


# install.sh markers for failures with a known cause, and what to tell the parent.
_KNOWN_FAILURES = {
    "[PURPLE-CORRUPT-KEY]": (
        "It looks like the installation data on\nthis Purple Key got damaged. This computer\n"
        "is fine, and Purple still works from the\nUSB without installing.\n\n"
        f"Email us for a replacement Key:\n{SUPPORT_EMAIL}"),
    "[PURPLE-DELL-RAID-ON]": _bios_steps(
        "A setting on this Dell hides its drive from Purple.",
        ("1. Restart and keep tapping F2.",
         "2. Find SATA Operation.",
         "3. Change RAID On to AHCI, then save.",
         "4. Start from the Purple Key, install again."),
        "Dell may warn that Windows will not start.\nThat is OK: installing Purple replaces Windows."),
    # guides/hidden-ahci-switch.md
    "[PURPLE-AHCI-SWITCH]": _bios_steps(
        "A setting on this Dell hides its drive from Purple.",
        ("1. Restart and keep tapping F2.",
         "2. Set SATA Operation to RAID On.",
         "3. Turn Secure Boot off, then save.",
         "4. Start from the Purple Key, holding P.",
         "5. Pick the Dell line, then install again."),
        "After this Windows will not start. That is OK."),
}


class InstallProgressScreen(FullScreen):
    """Runs install.sh on a thread, streams its [PURPLE] lines into a progress
    bar with a speed-calibrated ETA, then hands off to the reboot screen or
    shows the failure page with a scrollable diagnostics report."""

    _SCROLL_DELAY = 0.25
    _SCROLL_VISIBLE = 25
    tick_s = 0.5

    def __init__(self, app, computer_name: str = "", keep: bool = False):
        super().__init__(app)
        self._keep = keep
        self._progress = 0
        self._status = "Starting..."
        self._phase = "installing"
        self._log_lines: list = []
        self._known_failure = ""
        self._diag_lines: list = []
        self._diag_scroll_pos = 0
        self._scroll_timer = None
        self._scrolling = False
        self._computer_name = computer_name
        self._start_time = None
        self._creep_t0 = 0.0
        self._creep_lo = self._creep_hi = 0
        self._creep_tau = 1.0
        self._write_t0 = None
        self._k = 1.0

    def on_open(self):
        super().on_open()
        self.app.inhibit_idle("install")
        self._start_time = time.monotonic()
        threading.Thread(target=self._run_install_thread, daemon=True).start()

    def on_close(self):
        super().on_close()
        self.app.uninhibit_idle("install")
        self._stop_diag_scroll()

    # --- ETA (unchanged math) ---
    def _time_fraction(self, pct: int) -> float:
        if pct <= _ETA_CURVE[0][0]:
            return 0.0
        prev_p, prev_c = _ETA_CURVE[0]
        for p, c in _ETA_CURVE[1:]:
            if pct <= p:
                return (prev_c + (c - prev_c) * (pct - prev_p) / (p - prev_p)) / _ETA_TOTAL_SECS
            prev_p, prev_c = p, c
        return 1.0

    def _nominal_remaining_secs(self) -> float:
        total = 0.0
        n = len(_INSTALL_STAGES)
        for i, (_, pct, _disp, nominal, _pv) in enumerate(_INSTALL_STAGES):
            hi = _INSTALL_STAGES[i + 1][1] if i + 1 < n else 100
            if self._progress >= hi:
                continue
            total += nominal if self._progress <= pct else nominal * (hi - self._progress) / (hi - pct)
        return total * self._k

    def _eta_hint(self) -> str:
        if self._progress < 20 or self._start_time is None:
            return "This usually takes 10 to 15 minutes"
        f = self._time_fraction(self._progress)
        if f <= 0:
            return "This usually takes 10 to 15 minutes"
        elapsed = time.monotonic() - self._start_time
        remaining = max(elapsed * (1 - f) / f, self._nominal_remaining_secs())
        if self._progress >= 96 or remaining < 45:
            return "Almost done"
        minutes = max(1, math.ceil(remaining / 60))
        return f"About {minutes} {'minute' if minutes == 1 else 'minutes'} left"

    def _set_progress(self, pct: int, status: str):
        if pct > self._progress:
            self._progress, self._status = pct, status
            self.app.invalidate()

    def _start_creep_band(self, lo: int, hi: int, nominal_secs: float, pv_driven: bool):
        self._creep_t0 = time.monotonic()
        self._creep_lo = max(lo, self._progress)
        self._creep_hi = self._creep_lo if pv_driven else hi
        self._creep_tau = max(0.5, nominal_secs * self._k / 3.0)

    def tick(self):
        if self._phase != "installing" or self._creep_hi <= self._creep_lo:
            return
        t = time.monotonic() - self._creep_t0
        pct = self._creep_lo + int((self._creep_hi - self._creep_lo) * (1.0 - math.exp(-t / self._creep_tau)))
        if pct < self._creep_hi:
            self._set_progress(pct, self._status)
        self.app.invalidate()

    # --- install subprocess (thread; UI updates hop back to the loop) ---
    def install_env(self) -> dict:
        from ..settings import SETTINGS_FILE
        return {**os.environ, "PURPLE_PAYLOAD_DIR": PAYLOAD_DIR, "PURPLE_COMPUTER_NAME": self._computer_name,
                "PURPLE_LIVE_AUDIO_OK": "1" if self.app.audio_ok is True else "0",
                "PURPLE_LIVE_SETTINGS": str(SETTINGS_FILE),
                "PURPLE_LIVE_CONFIG": str(SETTINGS_FILE.parent),  # copied into the installed system
                **({"PURPLE_KEEP_DIR": str(old_install.KEEP_DIR)} if self._keep else {})}

    def _run_install_thread(self):
        proc = subprocess.Popen(["sudo", "-E", "bash", "/cdrom/purple/install.sh"], stderr=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, env=self.install_env())
        buf = b""

        def emit(line: bytes):
            self.app.call_from_thread(self._handle_line, line.decode("utf-8", errors="replace"))
        while proc.poll() is None and not _SENTINEL.exists():
            if select.select([proc.stderr], [], [], 0.1)[0]:
                chunk = proc.stderr.read(256)
                if chunk:
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        emit(line)
        try:
            buf += proc.stderr.read() or b""
        except Exception:
            pass
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            emit(line)
        if buf.strip():
            emit(buf)
        self.app.call_from_thread(self._on_install_complete, _SENTINEL.exists() or proc.poll() == 0)

    def _on_install_complete(self, success: bool):
        if success and os.path.isfile(REBOOT_BIN):
            self._phase = "done"
            self.app.push(InstallDoneScreen(self.app))
            return
        self._phase = "error"
        self.app.invalidate()

    def _handle_line(self, text: str):
        clean = _ANSI_ESCAPE.sub("", text).strip()
        if clean:
            self._log_lines.append(clean)
        for tag, lo, span in (("[PURPLE-PV]", 10, 60), ("[PURPLE-PV2]", 72, 13)):
            if clean.startswith(tag):
                try:
                    pv = max(0, min(100, int(clean[len(tag):].strip())))
                except ValueError:
                    return
                return self._set_progress(lo + int(pv * span / 100), self._status)
        if clean.startswith("[PURPLE-RETRY]"):
            self._status = "Double-checking with a backup copy..."
            return self.app.invalidate()
        marker = clean.split(" ", 1)[0]
        if marker in _KNOWN_FAILURES:
            self._known_failure = _KNOWN_FAILURES[marker]
            return
        if not clean.startswith("[PURPLE]"):
            return
        msg = clean[8:].strip()
        for i, (keyword, pct, display, nominal, pv_driven) in enumerate(_INSTALL_STAGES):
            if keyword in msg and pct > self._progress:
                if keyword == "Writing Purple Computer":
                    self._write_t0 = time.monotonic()
                elif self._write_t0 is not None and pct >= 70:
                    self._k = min(6.0, max(0.25, (time.monotonic() - self._write_t0) / _NOMINAL_WRITE_SECS))
                    self._write_t0 = None
                self._set_progress(pct, display)
                hi = _INSTALL_STAGES[i + 1][1] if i + 1 < len(_INSTALL_STAGES) else 100
                self._start_creep_band(pct, hi, nominal, pv_driven)
                return

    def _get_error_summary(self) -> str:
        for tags, prefixes in ((("[ERROR]", "[PURPLE ERROR]"), ("[PURPLE ERROR] ", "[ERROR] ")),
                               (("[WARN]", "[PURPLE WARN]"), ("[PURPLE WARN] ", "[WARN] "))):
            for line in reversed(self._log_lines):
                if any(t in line for t in tags):
                    for prefix in prefixes:
                        if prefix in line:
                            return f"(Technical: {line.split(prefix, 1)[-1]})"
                    return f"(Technical: {line})"
        return ""

    def _collect_diagnostics(self) -> list:
        lines: list = []

        def section(title):
            lines.extend(["", f"=== {title} ==="])

        def cmd(label, command, max_lines=20):
            try:
                result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=5)
                output = (result.stdout + result.stderr).strip()
                lines.extend(f"  {ln}" for ln in output.splitlines()[:max_lines]) if output else lines.append(f"  ({label}: no output)")
            except Exception:
                lines.append(f"  ({label}: failed)")

        def file_info(label, path):
            try:
                p = Path(path)
                if p.is_file():
                    lines.append(f"  {label}: {path} ({p.stat().st_size} bytes)")
                elif p.is_dir():
                    lines.append(f"  {label}: {path} (directory)")
                else:
                    lines.append(f"  {label}: {path} NOT FOUND")
            except Exception:
                lines.append(f"  {label}: {path} (check failed)")
        section("Install log (last 40 lines)")
        lines.extend(f"  {ln}" for ln in self._log_lines[-40:]) if self._log_lines else lines.append("  (no log output captured)")
        section("Device")
        try:
            lines.extend(f"  {ln}" for ln in diagnostics.device_summary_lines())
        except Exception:
            lines.append("  (device info failed)")
        section("USB / source media")
        file_info("Golden image", f"{PAYLOAD_DIR}/purple-os.img.zst")

        file_info("Install script", "/cdrom/purple/install.sh")
        file_info("/cdrom mount", "/cdrom")
        cmd("cdrom contents", "ls /cdrom/purple/ 2>&1", 10)
        cmd("USB device", "blkid -L PURPLE_INSTALLER 2>&1", 3)
        section("Memory")
        cmd("meminfo", "free -h 2>&1", 5)
        section("Block devices")
        cmd("lsblk", "lsblk -o NAME,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINT 2>&1")
        section("Partition IDs")
        cmd("blkid", "blkid 2>&1")
        section("/proc/partitions")
        cmd("partitions", "cat /proc/partitions 2>&1")
        section("Device-mapper")
        cmd("dmsetup", "dmsetup ls 2>&1")
        section("Mounts (non-virtual)")
        cmd("mounts", ("mount | grep -v -e 'type proc' -e 'type sys' -e 'type devpts' -e 'type tmpfs' -e 'type cgroup'"
                       " -e 'type securityfs' -e 'type debugfs' -e 'type pstore' -e 'type fusectl' -e 'type configfs'"
                       " -e 'type bpf' -e 'type efivarfs' -e 'type hugetlbfs' -e 'type mqueue' -e 'type tracefs' 2>&1"))
        section("EFI boot entries")
        cmd("efibootmgr", "efibootmgr -v 2>&1", 15)
        section("EFI partition contents")
        cmd("efi-ls", ("for d in /mnt/efi /boot/efi; do  [ -d \"$d/EFI\" ] && find \"$d/EFI\" -type f 2>&1 && break;"
                       "done || echo '  (EFI partition not mounted)'"), 15)
        section("Kernel")
        cmd("uname", "uname -r 2>&1", 3)
        cmd("cmdline", "cat /proc/cmdline 2>&1", 5)
        section("Input devices")
        cmd("evdev-diag", "cat /tmp/evdev-diag.log 2>&1", 10)
        section("Kernel messages (errors)")
        cmd("dmesg-errors", "dmesg | grep -iE 'error|fail|oom|kill|nvme|usb.*disconnect|I/O|blk|reset' | tail -25 2>&1", 25)
        try:
            Path("/tmp/purple-install-diag.txt").write_text("\n".join(lines) + "\n")
        except Exception:
            pass
        return lines

    def _start_diag_scroll(self):
        self._stop_diag_scroll()
        self._diag_lines = self._collect_diagnostics()
        self._diag_scroll_pos = 0
        self._scrolling = True
        self._scroll_timer = self.app.timers.every(self._SCROLL_DELAY, self._scroll_tick)
        self.app.invalidate()

    def _scroll_tick(self):
        self._diag_scroll_pos += 1
        if self._diag_scroll_pos > len(self._diag_lines):
            self._stop_diag_scroll()
        self.app.invalidate()

    def _stop_diag_scroll(self):
        if self._scroll_timer is not None:
            self._scroll_timer.stop()
            self._scroll_timer = None
        self._scrolling = False

    async def handle(self, action):
        if self._phase != "error" or not isinstance(action, ControlAction) or not action.is_down:
            return
        if self._scrolling:
            self._stop_diag_scroll()
        elif action.action == "enter":
            self._start_diag_scroll()
        elif action.action == "escape":
            if self._diag_lines:
                self._diag_lines = []
            else:
                self.close()
        self.app.invalidate()

    def draw(self, g):
        g.fill(P.BG)
        if self._phase == "error" and (self._scrolling or self._diag_lines):
            y = g.sy(3) + g.draw_markup(f"Please record this with your phone and send to {SUPPORT_EMAIL}",
                                        g.vh(2.4), g.sx(4), g.sy(3), "mono-bold", P.PRIMARY, g.vw(92), "left", P.BG)
            keys = draw_key_hint(g, "{Esc} go back   {Enter} replay", g.vh(2.2), g.sx(4), y + g.vh(1), P.PRIMARY, "topleft")
            end = self._diag_scroll_pos if self._scrolling else len(self._diag_lines)
            visible = self._diag_lines[max(0, end - self._SCROLL_VISIBLE):end]
            y = keys.bottom + g.vh(1.5)
            for line in visible:
                g.draw_text(line or " ", g.vh(2.4), g.sx(4), y, "mono", P.TEXT)
                y += g.vh(3.2)
            return
        cx = g.w // 2
        if self._phase == "error":
            g.draw_text("Setup did not finish.", g.vh(4), cx, g.sy(22), "mono-heavy", P.PRIMARY, anchor="center")
            summary = (self._known_failure
                       or f"{self._get_error_summary()}\n\nIf this keeps happening,\ncontact us: {SUPPORT_EMAIL}")
            g.draw_markup(summary, g.vh(2.6), g.sx(10), g.sy(30), "mono", P.TEXT, g.vw(80), "center", P.BG, g.vh(0.6))
            draw_key_lines(g, "Press {Enter} for technical details.\n{Esc} to go back. Power button to turn off.", g.vh(2.2),
                           cx, g.sy(78), g.vw(80), P.MUTED, P.BG)
            return
        bot = g.image("bot.png", g.vh(20))
        g.surface.blit(bot, bot.get_rect(midbottom=(cx, g.sy(33))))
        g.draw_text("Installing Purple Computer", g.vh(4), cx, g.sy(40), "mono-heavy", P.PRIMARY, anchor="center")
        g.draw_text(self._status, g.vh(2.6), cx, g.sy(47.5), "mono-bold", P.TEXT, anchor="center")
        pill = pygame.Rect(0, 0, min(g.vw(60), g.vh(80)), g.vh(5.6))
        pill.center = (cx, g.sy(56))
        draw_fill_pill(g, pill, self._progress / 100, f"{self._progress}%")
        g.draw_text(self._eta_hint(), g.vh(2.4), cx, g.sy(64), "mono", P.MUTED, anchor="center")
        g.draw_text("Keep the Purple Key plugged in until it's done.", g.vh(2.1), cx, g.sy(90), "mono", P.DIM, anchor="center")


class InstallDoneScreen(FullScreen):
    """The install finished; the USB can come out. Enter restarts through the
    static purple-reboot binary, which lives on tmpfs so it survives removal."""

    image = "bot.png"
    face = ["All done!"]
    message = "\nPurple Computer is installed.\nYou can take out the Purple Key now."
    hint = "Press {Enter} to restart"
    status = ("If it doesn't restart, hold the power button for\nabout ten seconds, until the screen goes dark.\n"
              "Then press it once to start Purple.")

    async def handle(self, action):
        if isinstance(action, ControlAction) and action.action == "enter" and action.is_down and self.hint != "Restarting...":
            self.hint = "Restarting..."
            self.app.invalidate()
            self.app.timers.after(0.2, self._reboot)  # a beat so Restarting... reaches the screen first

    def _reboot(self):
        if self.app._evdev_reader:
            self.app._evdev_reader.release_grab()
        os.execv(REBOOT_BIN, [REBOOT_BIN])


# ---------------------------------------------------------------------------
# Terminal (an xterm on the same screen; VT switch stays as last-resort escape)
# ---------------------------------------------------------------------------

def _term_rc() -> str:
    installed = Path("/opt/purple/parent-shell-rc.sh")
    if installed.exists():
        return str(installed)
    return str(Path(__file__).resolve().parents[2] / "scripts" / "parent-shell-rc.sh")


def _xterm_cmd() -> list:
    return [
        "xterm",
        "-fa", "IBM Plex Mono", "-fs", "18",
        "-bg", P.BG, "-fg", "#ffffff", "-b", "24",
        "-title", "Purple Terminal",
        "-e", "bash", "--rcfile", _term_rc(),
    ]


def _xterm_env() -> dict:
    # Point fontconfig at Purple's bundled fonts so xterm resolves "IBM Plex
    # Mono" everywhere (dev and ISO), even where the family isn't installed
    # system-wide. Without this xterm falls back to a font with no glyphs and
    # shows an advancing cursor but no letters. fontconfig scans
    # $XDG_DATA_HOME/fonts, and FONT_DIR's parent holds that fonts/ dir.
    return {**os.environ, "XDG_DATA_HOME": str(FONT_DIR.parent)}


class TerminalScreen(FullScreen):
    message = "Terminal"
    hint = "Type exit and press {Enter} to go back to Purple."

    def on_open(self):
        self._proc = None
        self._running = False
        self.status = _boot_mode_hint()
        if is_debug():
            self.status += ("\n\nDisplay checkerboard? Run:\n/opt/purple/scripts/debug-display.sh   (state + verdict)\n"
                            "/opt/purple/scripts/debug-display.sh repro   (reproduce it)\n"
                            "/opt/purple/scripts/debug-display.sh compositor off|on   (A/B the fix)")
        if not self.app.demo_running and os.environ.get("DISPLAY"):
            self._running = True
            asyncio.ensure_future(self._run_terminal())

    async def _run_terminal(self):
        reader = self.app._evdev_reader  # None in dev mode (SDL keyboard, no grab)
        try:
            self._proc = subprocess.Popen(_xterm_cmd(), env=_xterm_env())
        except OSError as e:
            self.message = "Terminal unavailable"
            self.hint = f"Could not open a terminal.\nPress {{Enter}} to go back.\n(Technical: {e})"
            self._running = False
            self.app.invalidate()
            return
        # If the terminal never takes focus, Ctrl+Alt+F1 closes it (rescue), so
        # a parent can't get stuck. Normal exit is typing exit in the shell.
        boot_log.heartbeat("terminal: xterm opened")
        if reader is not None:
            reader.suspend_for_x_terminal(on_rescue=self._proc.terminate)
        try:
            await asyncio.get_running_loop().run_in_executor(None, self._proc.wait)
        finally:
            boot_log.heartbeat(f"terminal: xterm exited ({self._proc.returncode})")
            if reader is not None:
                reader.resume_from_x_terminal()
            self._running = False
            self.app.note_next_frame("after terminal")
            self.close()
            self.app.invalidate()

    def close_terminal(self):
        if self._running and self._proc:
            self._proc.terminate()

    async def handle(self, action):
        if self._running:
            return
        if isinstance(action, ControlAction) and action.is_down and action.action in ("escape", "enter"):
            self.close()


# ---------------------------------------------------------------------------
# Menu
# ---------------------------------------------------------------------------
_CONFIRM_SCREENS = {None: InstallConfirmScreen, "found": ReinstallConfirmScreen, "empty": EmptyUpdateScreen,
                    "unreadable": UnreadableReinstallScreen}
POPUP_SCREENS = {"found": InstallOverScreen, "empty": EmptyInstallOverScreen}


def _boot_mode_hint() -> str:
    from .. import key_save
    if not is_live_boot():
        return "Installed on this computer."
    if old_install.known()[0] in old_install.UPDATES:
        return "Running from USB.\nPurple is also on this laptop.\nThis Key can update it."
    if key_save.active() and is_usb_cached():
        if is_usb_reinserted():
            return "Running from USB. Not yet installed.\nUSB was unplugged: restart to save again.\nInstall to keep it without the USB."
        if not is_usb_present():
            return "Running from USB. Not yet installed.\nUSB removed: new work won't be kept.\nInstall to keep it without the USB."
        return "Running from USB. Not yet installed.\nKeep the USB in to save your kid's work.\nInstall to keep it without the USB."
    if is_usb_cached() and not (is_usb_present() or is_usb_reinserted()):
        return "Running from USB. Not yet installed.\nReinsert after restart.\nInstall to keep it without the USB."
    if is_usb_cached():
        return "Running from USB. Not yet installed.\nOK to remove USB. Reinsert after restart.\nInstall to keep it without the USB."
    if is_usb_needed():
        return "Running from USB. Not yet installed.\nKeep the USB in while you play.\nInstall to keep it without the USB."
    return "Running from USB. Not yet installed.\n\nInstall to keep it without the USB."


def _install_label(available: bool) -> str:
    verb = "Update Purple" if old_install.known()[0] in old_install.UPDATES else "Install"
    return f"{verb} on this Computer" if available else f"{verb} (Reinsert USB)"


def _find_usb_device():
    for label in USB_LABELS:
        link = Path(DISK_BY_LABEL_DIR, label)
        if link.exists():
            try:
                return str(link.resolve())
            except OSError:
                pass
    return None


def _try_remount_usb(dev: str) -> bool:
    try:
        subprocess.run(["sudo", "umount", "-l", "/cdrom"], capture_output=True, timeout=5)
        subprocess.run(["sudo", "mount", "-o", "ro,nosuid,nodev", dev, "/cdrom"], capture_output=True, timeout=5)
        return PAYLOAD_PATH.exists()
    except (subprocess.TimeoutExpired, OSError):
        return False


def _is_usb_payload_available() -> bool:
    if os.environ.get("PURPLE_FAKE_USB", "") in ("caching", "cached"):
        return True
    dev = _find_usb_device()
    if dev is None:
        return False
    return PAYLOAD_PATH.exists() or _try_remount_usb(dev)


def _is_dev_environment() -> bool:
    return bool(os.environ.get("PURPLE_TEST_BATTERY")) or (Path(__file__).parents[2] / ".git").is_dir()


def _rename_label(app) -> str:
    return "Rename this Computer" if app.computer_name() != DEFAULT_COMPUTER_NAME else "Name this Computer"


def _get_menu_items(app) -> list:
    """(id, label) rows; ids starting with sec- are section headers."""
    from ..settings import get_all_caps, get_littles_mode, get_parent_pin, get_voice, get_volume_lock
    items = [("menu-help", "Help & Share What They Made")]
    if is_live_boot():
        items.append(("menu-install", _install_label(_is_usb_payload_available())))
    else:
        items.append(("menu-rename", _rename_label(app)))
    items.append(("menu-kids", _kids_label()))
    items.append(("sec-kid", "Activities"))
    items.append(("menu-rooms", rooms_label(app)))
    if not get_littles_mode():
        items.append(("menu-features", _features_label()))
    if _has_purple_packs():
        items.append(("menu-purple-packs", _purple_packs_label()))
    items.append(("menu-all-caps", "ALL CAPS: On" if get_all_caps() else "ALL CAPS: Off"))
    if i18n.languages():
        items.append(("menu-second-language", _second_language_menu_label()))
        items.append(("menu-language", _language_menu_label()))
    items.append(("menu-export", "Copy Saved Work to USB"))
    items.append(("sec-av", "Sound & Display"))
    items.append(("menu-volume", _volume_menu_label(get_volume_lock())))
    if natural_voice_available():
        items.append(("menu-voice", _voice_menu_label(get_voice())))
    if display_control_available():
        items.append(("menu-display", "Display"))
    items.append(("sec-advanced", "Advanced"))
    items.append(("menu-parent-pin", "Parent PIN: On" if get_parent_pin() else "Parent PIN: Off"))
    items.append(("menu-shell", "Open Terminal"))
    items.append(("menu-support", "Support Info"))
    if _is_dev_environment():
        items.append(("menu-demo", "Start Demo"))
        items.append(("menu-bash", "Exit to Bash"))
    if is_debug() or _is_dev_environment():
        items.append(("menu-fake-key", "Press a Key"))
    if is_debug():
        items.append(("menu-system", "Exit to System"))
    items.append(("menu-shutdown", "Shut Down"))
    return items


class ParentMenu(Overlay):
    def __init__(self, app):
        super().__init__(app)
        self.items = _get_menu_items(app)
        self.selected = self._next_selectable(-1, 1)
        self._ignore_until_released = {"escape"}
        self._usb_remount_attempted = False
        self._probing = False
        self._timer = None
        self._typed = ""

    def on_open(self):
        if is_live_boot():
            self._timer = self.app.timers.every(0.5, self._refresh_install_item)

    def on_close(self):
        if self._timer:
            self._timer.stop()

    def _is_section(self, idx) -> bool:
        return self.items[idx][0].startswith("sec-")

    def _next_selectable(self, start, direction) -> int:
        n = len(self.items)
        idx = start
        for _ in range(n):
            idx = (idx + direction) % n
            if not self._is_section(idx):
                return idx
        return 0

    def _disabled(self, item_id) -> bool:
        if item_id == "menu-install":
            return self.items[[i for i, _ in self.items].index(item_id)][1] == _install_label(False)
        return item_id == "menu-volume" and self.app.audio_ok is False or item_id == "menu-kids" and _kids_need_install()

    def _refresh_install_item(self):
        dev = _find_usb_device()
        if dev is None:
            available, self._usb_remount_attempted = False, False
        elif PAYLOAD_PATH.exists():
            available, self._usb_remount_attempted = True, False
        elif not self._usb_remount_attempted:
            self._usb_remount_attempted = True
            available = _try_remount_usb(dev)
        else:
            available = False
        if os.environ.get("PURPLE_FAKE_USB", "") in ("caching", "cached"):
            available = True
        label = _install_label(available)
        for i, (item_id, old) in enumerate(self.items):
            if item_id == "menu-install" and old != label:
                self.items[i] = (item_id, label)
                self.app.invalidate()

    def _relabel(self, item_id, label):
        for i, (iid, _) in enumerate(self.items):
            if iid == item_id:
                self.items[i] = (iid, label)
        self.app.invalidate()

    def selected_item_label(self):
        return self.items[self.selected][1]

    async def handle(self, action):
        if isinstance(action, NavigationAction):
            if action.direction == "up":
                self.selected = self._next_selectable(self.selected, -1)
            elif action.direction == "down":
                self.selected = self._next_selectable(self.selected, 1)
            self.app.invalidate()
        elif isinstance(action, ControlAction):
            key = action.action
            if not action.is_down:
                self._ignore_until_released.discard(key)
                return
            if key in self._ignore_until_released:
                return
            if key == "enter":
                self._activate()
            elif key == "escape":
                self.close()
        elif isinstance(action, CharacterAction):
            self._secret_word(action.char.lower())

    def _secret_word(self, ch: str):
        from .admin_menu import AdminMenu, WORDS
        self._typed = (self._typed + ch)[-max(map(len, WORDS)):]
        if any(self._typed.endswith(w) for w in WORDS):
            self._typed = ""
            self.app.push(AdminMenu(self.app), on_close=lambda result: result == "leave" and self.close())

    def _activate(self):
        item_id = self.items[self.selected][0]
        if self._disabled(item_id):
            return
        handler = {
            "menu-features": lambda: self.app.push(FeaturesScreen(self.app), on_close=lambda _: self._relabel("menu-features", _features_label())),
            "menu-rooms": self._open_rooms,
            "menu-purple-packs": lambda: self.app.push(PurplePacksScreen(self.app), on_close=lambda _: self._relabel("menu-purple-packs", _purple_packs_label())),
            "menu-all-caps": self._open_all_caps,
            "menu-parent-pin": self._open_parent_pin, "menu-display": lambda: self.app.push(DisplaySettingsScreen(self.app)),
            "menu-volume": self._open_volume, "menu-voice": self._open_voice,
            "menu-language": self._open_language, "menu-second-language": self._open_second_language,
            "menu-install": self._install_to_disk, "menu-rename": self._rename_computer,
            "menu-kids": lambda: self.app.push(KidsScreen(self.app), on_close=lambda _: (
                self._relabel("menu-kids", _kids_label()), self._relabel("menu-rename", _rename_label(self.app)))),
            "menu-export": lambda: self.app.push(__import__("purplecomputer.rooms.save_export", fromlist=["SaveExportScreen"]).SaveExportScreen(self.app)),
            "menu-shell": lambda: (self.close(), self.app.push(TerminalScreen(self.app))),
            "menu-fake-key": self._open_fake_key,
            "menu-demo": lambda: (self.close(), self.app.start_demo()),
            "menu-bash": lambda: (self.close(), self.app.exit()), "menu-system": lambda: (self.close(), self.app.exit()),
            "menu-help": lambda: self.app.push(__import__("purplecomputer.rooms.help_videos", fromlist=["HelpVideosScreen"]).HelpVideosScreen(self.app)),
            "menu-support": lambda: self.app.push(__import__("purplecomputer.rooms.support_info", fromlist=["SupportInfoScreen"]).SupportInfoScreen(self.app)),
            "menu-shutdown": lambda: (self.close(), self.app._show_bye_screen()),
        }.get(item_id)
        if handler:
            handler()

    # --- item handlers ---
    def _open_rooms(self):
        self.app.push(RoomsScreen(self.app), on_close=lambda _: self._refresh_items())

    def _refresh_items(self):
        """Littles Mode may have changed under the Rooms screen, which hides or shows other rows."""
        current = self.items[self.selected][0]
        self.items = _get_menu_items(self.app)
        self.selected = next(i for i, (iid, _) in enumerate(self.items) if iid == current)
        self.app.invalidate()

    def _open_all_caps(self):
        def apply(v):
            if v is CANCELLED:
                return
            from ..settings import set_all_caps
            set_all_caps(v)
            self.app.g.all_caps = v
            self._relabel("menu-all-caps", "ALL CAPS: On" if v else "ALL CAPS: Off")
        self.app.push(AllCapsScreen(self.app), on_close=apply)

    def _open_parent_pin(self):
        from ..settings import get_parent_pin
        if get_parent_pin() is None:
            return self._start_set_pin_flow()

        def on_action(result):
            if result == "change":
                self._start_set_pin_flow()
            elif result == "clear":
                self._save_pin(None)
        self.app.push(PinActionScreen(self.app), on_close=on_action)

    def _start_set_pin_flow(self):
        def on_first(first):
            if first is None:
                return
            self.app.push(PinEntry(self.app, "Confirm New PIN", verify=lambda p: p == first, error_message="Didn't match, try again."),
                          on_close=lambda second: second is not None and self._save_pin(first))
        self.app.push(PinEntry(self.app, "Enter New PIN"), on_close=on_first)

    def _save_pin(self, pin):
        from ..settings import set_parent_pin
        set_parent_pin(pin)
        self._relabel("menu-parent-pin", "Parent PIN: On" if pin else "Parent PIN: Off")

    def _open_volume(self):
        self.app.push(ParentVolumeModal(self.app), on_close=lambda _: self._relabel("menu-volume", _volume_menu_label(self.app._volume_lock)))

    def _open_language(self):
        def apply(code):
            if code is not CANCELLED:
                second = i18n.second_language()
                self._set_languages(code, second.code if second else None)
        self.app.push(LanguageScreen(self.app), on_close=apply)

    def _open_second_language(self):
        def apply(code):
            if code is not CANCELLED:
                interface = i18n.interface_language()
                self._set_languages(interface.code if interface else i18n.ENGLISH, code)
        self.app.push(SecondLanguageScreen(self.app), on_close=apply)

    def _set_languages(self, interface, second):
        i18n.set_languages(interface, second)
        self._relabel("menu-language", _language_menu_label())
        self._relabel("menu-second-language", _second_language_menu_label())
        self.app.invalidate()

    def _open_fake_key(self):
        def apply(key):
            if key is not CANCELLED:
                self.close()
                send_fake_key(self.app, key)
        self.app.push(FakeKeyScreen(self.app), on_close=apply)

    def _open_voice(self):
        def apply(v):
            if v is CANCELLED:
                return
            from .. import tts
            tts.set_voice(v)
            self._relabel("menu-voice", _voice_menu_label(v))
        self.app.push(VoiceScreen(self.app), on_close=apply)


    def _install_to_disk(self, picked=None):
        """picked: keep or fresh, when the parent already chose on InstallOverScreen."""
        if self._probing:
            return
        self._probing = True
        threading.Thread(target=lambda: self.app.call_from_thread(self._ask_install, *old_install.probe(), picked),
                         daemon=True).start()

    def _ask_install(self, old, old_name, picked=None):
        self._probing = False

        def on_name(name):
            if name is CANCELLED:
                return

            def on_confirm(choice):
                if choice:
                    if old == "empty":
                        adopt_settings(old_install.KEEP_DIR / "config/settings.json")
                    write_computer_name(name or "", "")  # the live settings come over whole, name included
                    self.close()
                    self.app._timeline_flush()  # the installer copies the live history
                    self.app.push(InstallProgressScreen(self.app, computer_name=name or "", keep=choice == "keep"))
            if picked:
                return on_confirm(picked)
            self.app.push(_CONFIRM_SCREENS[old](self.app), on_close=on_confirm)
        live_name = computer_name("")
        initial = old_name or ("" if live_name == DEFAULT_COMPUTER_NAME else live_name)
        self.app.push(ComputerNameScreen(self.app, initial=initial), on_close=on_name)

    def _rename_computer(self):
        current = self.app.computer_name()
        current = "" if current == DEFAULT_COMPUTER_NAME else current
        title = "Rename this computer" if current else "Name this computer"
        desc = "Leave blank to remove the name." if current else "Optional. Leave blank to skip."

        def on_name(name):
            if name is not CANCELLED:
                write_computer_name(name or "")
                self.app.set_computer_name(name or DEFAULT_COMPUTER_NAME)
                self._relabel("menu-rename", "Rename this Computer" if name else "Name this Computer")
        self.app.push(ComputerNameScreen(self.app, title=title, description=desc, initial=current), on_close=on_name)

    # --- drawing ---
    def draw(self, g):
        """A centered modal over the room, like the terminal UI's: one column
        with air before each section, the hints and the version at the foot."""
        draw_scrim(g)
        em = g.em
        live_h = g.vh(9) if is_live_boot() else 0
        n_gaps = sum(1 for i in range(len(self.items)) if self._is_section(i)) + 1
        pad, head_h, foot_h = em(1.0), window_title_height(g, "Parent Menu"), em(7.4)
        avail = g.h - g.vh(4) - 2 * pad - head_h - live_h - foot_h
        row_h = min(em(1.9), int(avail / (len(self.items) + n_gaps * 0.8)))
        gap_h = int(row_h * 0.8)
        col_w = em(24)
        box = pygame.Rect(0, 0, col_w + em(5), 2 * pad + head_h + live_h + len(self.items) * row_h + n_gaps * gap_h + foot_h)
        box.center = (g.w // 2, g.h // 2)
        x0 = box.centerx - col_w // 2
        y = draw_window(g, box, "Parent Menu") + pad
        if live_h:
            g.draw_markup(_boot_mode_hint(), g.vh(1.9), box.x + em(1), y, "mono", P.MUTED, box.w - em(2), "center", P.SURFACE)
            y += live_h
        px = min(em(0.98), int(row_h * 0.68))
        for i, (item_id, label) in enumerate(self.items):
            if self._is_section(i) or item_id == "menu-shutdown":
                y += gap_h
            if self._is_section(i):
                g.draw_text(label, px, x0, y + row_h // 2, "mono-italic", P.DIM, anchor="midleft")
                y += row_h
                continue
            if item_id in ("menu-support", "menu-volume") and self.app.audio_ok is False:
                label = f"{label}   (audio not working)"
            on = i == self.selected
            disabled = self._disabled(item_id)
            r = pygame.Rect(x0 - em(0.6), y, col_w + em(1.2), row_h - em(0.13))
            if on:
                g.rect(P.PRIMARY, r, radius=em(0.35))
            fg = P.ON_PRIMARY if on else (P.DIM if disabled else P.TEXT)
            name, sep, value = (re.split("(: |：)", i18n.translate(label), maxsplit=1) + ["", ""])[:3]
            drawn = g.draw_text(name + sep, px, x0, r.centery, "mono", fg, anchor="midleft", tr=False)
            if value:
                g.draw_text(value, px, drawn.right, r.centery, "mono",
                            P.ON_PRIMARY if on else (P.DIM if disabled else P.ACCENT), anchor="midleft", tr=False)
            y += row_h
        foot = box.bottom - pad - foot_h
        draw_key_hint(g, f"{UP} {DOWN} choose   {{Enter}} open   {{Esc}} close", em(0.92), box.centerx, foot + em(1.3), anchor="center")
        g.draw_markup("Purple is keyboard only, on purpose.\nKids explore by typing.", em(0.85), box.x, foot + em(2.8),
                      "mono", P.DIM, box.w, "center", P.SURFACE)
        version = diagnostics.get_version_label()
        g.rect(mix(P.HAIR, P.LINE, 0.45), (x0, foot + em(5.9), col_w, max(1, g.vh(0.15))))
        g.draw_text(f"{version} · {CREDITS}" if version else CREDITS, em(0.72), box.centerx, foot + em(6.8), "mono", P.DIM, anchor="center")
