"""The Esc menu, sized by what matters: the rooms as big cards, family rooms as
small pills under them, then what you can do in the room you're in, led by a
wide Code card (colors, Time Travel, Save, Open, Print, Clear follow, only the
ones it has; a family room has Take Picture, Pictures, Print and Start Over). The computer's Volume and printer sit in the top corners."""

import pygame

from . import palette as P
from . import printing
from .constants import ICON_BROOM, ICON_ROBOT, ICON_VOLUME_HIGH, ICON_VOLUME_OFF
from .keyboard import CharacterAction, ControlAction, NavigationAction
from . import color_wheel, key_save
from .paper import can_print
from .rooms.family_room import room_icon
from .library import words
from .panels import ICON_TIME_TRAVEL
from .ui import (BACK, DOWN, KEEP, KEY_RE, LEFT, RIGHT, UP, Dialog, Overlay, Picker, arrow_keys_size, draw_arrow_keys, draw_fill_pill, draw_key_hint,
                 draw_scrim, key_cap, key_hint_width)

ICON_PRINTER = "\U000F042A"  # nf-md-printer
KEYS = {"volume": "v", "clear": "c", "time_travel": "t", "save": "s", "open": "o", "print": "p",
        "colors": color_wheel.OPEN_KEY, "restart": "c"}
PRINTER_LABELS = {printing.NONE: "No Printer", printing.SETTING_UP: "Starting Up", printing.BROKEN: "Can't Print"}
VOLUME, ROWS, FAMILY, HERE = "volume", "rooms", "family", "here"
FAMILY_KEYS = "67890"  # fixed, so turning a built-in room off never renumbers a family room
MAX_FAMILY_ROOMS = len(FAMILY_KEYS)
FAMILY_LABEL_CHARS = 12
# Geometry in em, (width, gap): rooms are the biggest cards, Code the widest tool.
ROOM_CARD, TOOL_CARD, FAMILY_PILL = (10.6, 1.1), (7.8, 0.8), (12.0, 1.0)
CARD_H, TOOL_H, PILL_H, CODE_W = 7.8, 7.0, 2.6, 15.6
FAMILY_TOOL_W = 9.4  # a family room's few tools are wider, to fit "Take Picture"
MAX_TOOLS = 7
PILL_W = 17.0


def family_rooms() -> list:
    """Rooms from installed packs that a parent turned on, unchanged since."""
    from .content import get_content
    from .settings import get_rooms_on
    on = get_rooms_on()
    return [r for r in get_content().rooms if on.get(r.key) == r.digest][:MAX_FAMILY_ROOMS]


def short_title(title: str) -> str:
    return title if len(title) <= FAMILY_LABEL_CHARS else title[:FAMILY_LABEL_CHARS - 1] + "…"


def cards(n: int, card) -> tuple:
    """(widths, gap) for a row of n same-size cards."""
    return [card[0]] * n, card[1]


def row_width(widths: list, gap: float) -> float:
    return sum(widths) + max(0, len(widths) - 1) * gap


def row_centers(widths: list, gap: float, inner_w: float) -> list:
    """Each card's center x in em from the inner left edge, so up and down land on the card nearest above or below."""
    x, centers = (inner_w - row_width(widths, gap)) / 2, []
    for w in widths:
        centers.append(x + w / 2)
        x += w + gap
    return centers


def nearest(centers: list, x: float) -> int:
    return min(range(len(centers)), key=lambda c: abs(centers[c] - x))


def draw_card(g, r, icon, label, lines=(), selected=False, dim=False, lit=False, badge=""):
    """Glyph above name, short lines beneath. Selected is filled, lit is outlined and shaded, dim is quiet.
    Rows sit a fixed em apart, centered as one stack, so a shorter card never crowds them; a wide card puts the glyph beside them."""
    em = g.em
    if selected:
        g.rect(P.PRIMARY, r, radius=em(0.6))
    elif lit:
        g.rect(P.FIELD, r, radius=em(0.6))
    if not selected:
        g.rect(P.LINE if lit else P.HAIR, r, width=1, radius=em(0.6))
    fg = P.ON_PRIMARY if selected else (P.DIM if dim else P.TEXT)
    ink = fg if (selected or dim) else P.ACCENT
    rows = [(label, em(1.0), "mono-bold", fg)] + [(t, _fit(g, t, em(0.9), r.w - em(1.2)), "mono", fg if selected else P.MUTED)
                                                 for t in lines]
    if r.w > 2 * r.h:
        return _draw_beside(g, r, icon, ink, rows, selected)
    ys = [0.0, 2.0]
    for text, *_ in rows[1:2]:
        ys.append(ys[-1] + (2.1 if KEY_RE.search(text) else 1.6))
    at = lambda v: r.centery - em(ys[-1]) // 2 + em(v)
    if icon == "colors":
        dot = color_wheel.disc(round(em(1.75)))
        g.surface.blit(dot, dot.get_rect(center=(r.centerx, at(0))))
    else:
        g.draw_text(icon, em(1.75), r.centerx, at(0), "nerd", ink, anchor="center")
    if badge:
        g.draw_text(badge, em(1.1), r.right - em(1.0), r.y + em(1.0), "nerd", fg if selected else P.ACCENT, anchor="center")
    for (text, px, face, color), y in zip(rows, ys[1:]):
        _draw_part(g, text, px, face, color, r.centerx, at(y), "center", selected)


def _part_width(g, text, px, face) -> int:
    """A mono part is a key hint: its {Key}s draw as keycaps."""
    return key_hint_width(g, text, px) if face == "mono" else g.measure(text, px, face)[0]


def _draw_part(g, text, px, face, color, x, y, anchor, on):
    if face == "mono":
        return draw_key_hint(g, text, px, x, y, color, anchor, on)
    return g.draw_text(text, px, x, y, face, color, anchor=anchor)


def _fit(g, text, px, w) -> int:
    return min(px, px * w // max(1, key_hint_width(g, text, px)))


def _draw_beside(g, r, icon, ink, rows, selected):
    """A wide card: the glyph, then its rows left-aligned beside it, centered as one group."""
    em = g.em
    icon_w = g.measure(icon, em(2.2), "nerd")[0]
    text_w = max(_part_width(g, t, px, face) for t, px, face, _ in rows)
    x = r.centerx - (icon_w + em(1.1) + text_w) // 2
    g.draw_text(icon, em(2.2), x, r.centery, "nerd", ink, anchor="midleft")
    step = em(2.2) if any(KEY_RE.search(t) for t, *_ in rows) else em(1.25)
    y = r.centery - step * (len(rows) - 1) // 2
    for i, (text, px, face, color) in enumerate(rows):
        _draw_part(g, text, px, face, color, x + icon_w + em(1.1), y + i * step, "midleft", selected)


def draw_section(g, icon, label, x0, x1, cy):
    """A hairline with a glyph and name in its middle."""
    em = g.em
    icon_w = g.measure(icon, em(1.1), "nerd")[0]
    text_w = g.measure(label, em(0.95), "mono-bold")[0]
    left = (x0 + x1 - icon_w - em(0.5) - text_w) // 2
    g.draw_text(icon, em(1.1), left, cy, "nerd", P.ACCENT, anchor="midleft")
    right = g.draw_text(label, em(0.95), left + icon_w + em(0.5), cy, "mono-bold", P.MUTED, anchor="midleft").right
    g.rect(P.HAIR, pygame.Rect(x0, cy, left - em(1.0) - x0, 1))
    g.rect(P.HAIR, pygame.Rect(right + em(1.0), cy, x1 - right - em(1.0), 1))


def draw_pill(g, r, parts, on):
    """One line in a rounded pill: (text, px, face, color) parts, color None for the default
    (accent glyph, text label). Picked fills it, like a picked card."""
    if on:
        g.rect(P.PRIMARY, r, radius=r.h // 2)
    else:
        g.rect(P.HAIR, r, width=1, radius=r.h // 2)
    parts = [(t, px, face, P.ON_PRIMARY if on else color or (P.ACCENT if face == "nerd" else P.TEXT))
             for t, px, face, color in parts if t]
    space = g.em(0.7)
    x = r.centerx - (sum(_part_width(g, t, px, face) for t, px, face, _ in parts) + space * (len(parts) - 1)) // 2
    for text, px, face, color in parts:
        x = _draw_part(g, text, px, face, color, x, r.centery, "midleft", on).right + space


class RoomPicker(Overlay):
    def __init__(self, app):
        super().__init__(app)
        self.options = [app.rooms[r] for r in app.kid_rooms]
        self.family = family_rooms()
        here = app.family_room
        names = [r.name for r in self.family]
        if here and here.room.name in names:
            self.row, self.col = FAMILY, names.index(here.room.name)
        else:
            self.row, self.col = ROWS, app.kid_rooms.index(app.active_room)
        code = app.room.has_code_panel and (app._code_panel_active or app._code_panel_enabled)
        mine = [] if here else (["code"] if code else []) + (["colors"] if color_wheel.can_open(app.room) else []) + ["time_travel"]
        self.tools = mine + ["save", "open"] + (["print"] if self._printable() else []) + ["restart" if here else "clear"]
        self.rows = [VOLUME, ROWS] + ([FAMILY] if self.family else []) + ([HERE] if self.tools else [])
        self.inner_w = max(row_width(*self._widths(r)) for r in (ROWS, FAMILY))
        self.inner_w = max(self.inner_w, row_width([CODE_W] + [TOOL_CARD[0]] * (MAX_TOOLS - 1), TOOL_CARD[1]))

    def _printable(self) -> bool:
        return printing.status() == printing.READY and can_print(self.app.making)

    def _items(self, row) -> list:
        return {VOLUME: ["volume"], ROWS: self.options, FAMILY: self.family, HERE: self.tools}[row]

    def _widths(self, row):
        """(card widths, gap) in em for a row."""
        if row == HERE:
            tool_w = FAMILY_TOOL_W if self.app.family_room else TOOL_CARD[0]
            return [CODE_W if t == "code" else tool_w for t in self.tools], TOOL_CARD[1]
        return cards(len(self._items(row)), FAMILY_PILL if row == FAMILY else ROOM_CARD)

    def _centers(self, row) -> list:
        if row == VOLUME:
            return [self.inner_w - PILL_W / 2]
        return row_centers(*self._widths(row), self.inner_w)

    def _disabled_volume(self):
        """Icon + label for the Volume pill when the keys are dead: Silent Mode or no audio."""
        if self.app._volume_lock == 0:
            icon, _, label = self.app._volume_badge()
            return icon, label
        if self.app.audio_ok is False:
            return ICON_VOLUME_OFF, "No Sound"
        return None

    async def handle(self, action):
        if isinstance(action, NavigationAction):
            if not action.is_repeat:
                self._move(action.direction)
            return
        if isinstance(action, CharacterAction):
            if action.is_repeat:
                return
            ch = action.char.lower()
            if ch.isdigit() and 0 < int(ch) <= len(self.options):
                return self.close({"room": self.options[int(ch) - 1].name})
            if ch in FAMILY_KEYS[:len(self.family)]:
                return self.close({"family": self.family[FAMILY_KEYS.index(ch)].name})
            if ch == KEYS["print"] and "print" not in self.tools:
                return self._print()
            item = next((k for k, v in KEYS.items() if v == ch and k in self.tools + ["volume"]), None)
            if item:
                self.row = VOLUME if item == "volume" else HERE
                self.col = self._items(self.row).index(item)
                return self._activate()
            return self.close(None)
        if isinstance(action, ControlAction):
            a = action.action
            if a in ("volume_mute", "volume_down", "volume_up") and action.is_down:
                getattr(self.app, f"action_{a}")()
            elif a == "escape" and not action.is_down:
                self.close(None)  # on release, so a hold falls through to the app's timer
            elif a == "space" and action.is_down and not action.is_repeat and "code" in self.tools:
                self._toggle_code()
            elif a == "enter" and action.is_down and not action.is_repeat:
                self._activate()

    def _move(self, d):
        if d in ("left", "right"):
            self.col = (self.col + (1 if d == "right" else -1)) % len(self._items(self.row))
        else:
            x = self._centers(self.row)[self.col]
            i = self.rows.index(self.row) + (1 if d == "down" else -1)
            self.row = self.rows[max(0, min(len(self.rows) - 1, i))]
            self.col = nearest(self._centers(self.row), x)
        self.app.invalidate()

    def _activate(self):
        if self.row == ROWS:
            return self.close({"room": self.options[self.col].name})
        if self.row == FAMILY:
            return self.close({"family": self.family[self.col].name})
        {"volume": self._open_volume, "clear": self._confirm_clear, "restart": self._confirm_restart,
         "code": self._toggle_code,
         "colors": lambda: self.close({"colors": True}),
         "time_travel": lambda: self.close({"time_travel": True}),
         "save": self._save,
         "open": lambda: self.close({"open": True}),
         "print": self._print}[self._items(self.row)[self.col]]()

    def _toggle_code(self):
        self.close({"close_code": True} if self.app._code_panel_active else {"open_code": True})

    def _open_volume(self):
        if not self.app.volume_disabled:
            self.app.push(VolumeModal(self.app))

    def _save(self):
        if not key_save.unavailable():
            self.close({"save": True})

    def _print(self):
        why = printing.why_not()
        if why:
            self.app.notify(why, timeout=4)
        elif can_print(self.app.making):
            self.close({"print": True})

    def _confirm_clear(self):
        room = self.app.active_room
        self._confirm("clear_room", room, "Clear a Room", f"Clear {self.app.rooms[room].label} Room")

    def _confirm_restart(self):
        self._confirm("restart", True, "Start Over", f"Start {self.app.making.label} Over")

    def _confirm(self, result, value, title, label):
        self.app.push(ConfirmFresh(self.app, value, title, label), on_close=lambda r: r and self.close({result: r}))

    def draw(self, g):
        """A modal over the dimmed room: room cards under the title, family pills
        under them, a labelled section of this room's tools, then the Parent Menu
        hint and the arrow keys. Volume and the printer take the top corners."""
        draw_scrim(g)
        em = g.em
        pad = em(2.0)
        head_h = g.line_height(em(1.15), "mono-bold")
        section_h = g.line_height(em(0.95), "mono-bold")
        arrows_h = arrow_keys_size(g, em(0.9))[1]
        family_h = em(1.2) + em(PILL_H) if self.family else 0
        tools_h = em(1.6) + section_h + em(1.0) + em(TOOL_H) if self.tools else 0
        box = pygame.Rect(0, 0, em(self.inner_w) + 2 * pad, pad + head_h + em(1.5) + em(CARD_H) + family_h
                          + tools_h + em(1.6) + arrows_h + pad)
        box.center = (g.w // 2, g.h // 2)
        g.rect(P.SURFACE, box, radius=em(1.0))
        g.rect(P.LINE, box, width=1, radius=em(1.0))
        y = box.y + pad
        g.draw_text("Pick a room", em(1.15), box.centerx, y, "mono-bold", P.TEXT, anchor="midtop", track=0.06)
        self._volume_pill(g, box.x + pad, y + head_h // 2)
        self._printer_status(g, box.x + pad, y + head_h // 2)
        y += head_h + em(1.5)
        self._card_row(g, ROWS, [(r.icon, r.label, str(i + 1), False) for i, r in enumerate(self.options)],
                       box.x + pad, y, CARD_H)
        y += em(CARD_H)
        if self.family:
            y += em(1.2)
            for col, (center, room) in enumerate(zip(self._centers(FAMILY), self.family)):
                r = pygame.Rect(0, y, em(FAMILY_PILL[0]), em(PILL_H))
                r.centerx = box.x + pad + em(center)
                on = (self.row, self.col) == (FAMILY, col)
                draw_pill(g, r, [(room_icon(room), em(1.1), "nerd", None), (short_title(room.title), em(0.95), "mono-bold", None),
                                 (FAMILY_KEYS[col], em(0.85), "mono", P.DIM)], on)
            y += em(PILL_H)
        if self.tools:
            y += em(1.6)
            here = self.app.making
            draw_section(g, here.icon, f"In {here.label}", box.x + pad, box.right - pad, y + section_h // 2)
            y += section_h + em(1.0)
            self._card_row(g, HERE, [self._tool(t) for t in self.tools], box.x + pad, y, TOOL_H)
        self._draw_footer(g, box.centerx, box.bottom - pad - arrows_h // 4)

    def _card_row(self, g, row, cells, x0, y, h):
        em = g.em
        for col, (center, w, cell) in enumerate(zip(self._centers(row), self._widths(row)[0], cells)):
            r = pygame.Rect(0, y, em(w), em(h))
            r.centerx = x0 + em(center)
            self._cell(g, r, *cell, on=(self.row, self.col) == (row, col))

    def _cell(self, g, r, icon, label, key, disabled, lit=False, on=False):
        """The key's cap beneath the name, "or Enter" on the picked one. Lit (code that's on) says the key closes it."""
        enter = ("or {Enter}" if key else "" if disabled else "{Enter}") if on else ""
        press = key and (f"{key_cap(key)} closes it" if lit else f"{{{key}}}")
        lines = [t for t in (press, enter) if t]
        if len(lines) > 1 and r.w <= 2 * r.h:   # a narrow card fits one line under its name
            lines = ["{Enter}"]
        draw_card(g, r, icon, label, lines, on, disabled, lit)

    def _tool(self, tool):
        """Icon, label, key, disabled (and lit, for Code) for one of this room's tools."""
        if tool == "code":
            on = self.app._code_panel_active
            return ICON_ROBOT, "Code is on" if on else "Code", "Space", False, on
        w = words(self.app)
        if tool == "save":
            why = key_save.unavailable()
            return (w.save_icon, why, "", True) if why else (w.save_icon, w.save, "S", False)
        return {"colors": ("colors", "Colors", KEYS["colors"], False),
                "time_travel": (ICON_TIME_TRAVEL, "Time Travel", "T", False),
                "open": (w.open_icon, w.open, "O", False),
                "print": (ICON_PRINTER, "Print", "P", False),
                "clear": (ICON_BROOM, "Clear", "C", False),
                "restart": (ICON_BROOM, "Start Over", "C", False)}[tool]

    def _printer_status(self, g, x0, cy):
        """Quiet text in the corner while there's no printer to use: what the printer is doing."""
        now = printing.status()
        if now == printing.READY:
            return
        x = g.draw_text(ICON_PRINTER, g.em(1.1), x0 + g.em(0.4), cy, "nerd", P.DIM, anchor="midleft").right + g.em(0.6)
        g.draw_text(PRINTER_LABELS[now], g.em(0.9), x, cy, "mono", P.DIM, anchor="midleft")

    def _volume_pill(self, g, x0, cy):
        """The computer's Volume, apart from the rooms: icon, name and key on one line."""
        em = g.em
        on = self.row == VOLUME
        locked = self._disabled_volume()
        icon, label = locked or (ICON_VOLUME_HIGH, "Volume")
        r = pygame.Rect(0, 0, em(PILL_W), em(PILL_H))
        r.center = (x0 + em(self._centers(VOLUME)[0]), cy)
        hint = "" if locked else ("{V} or {Enter}" if on else "{V}")
        draw_pill(g, r, [(icon, em(1.2), "nerd", P.DIM if locked else None), (label, em(0.95), "mono-bold", P.DIM if locked else None),
                         (hint, em(0.85), "mono", P.MUTED)], on)

    def _draw_footer(self, g, cx, y):
        """Back, the Parent Menu hold (a filling pill while Esc is held, in the hint's place), then the arrows."""
        px, gap = g.em(0.9), "        "
        parts = [f"{{Esc}} {BACK}{gap}", "Hold {Esc} for Parent Menu", f"{gap}Arrows move"]
        widths = [key_hint_width(g, t, px) for t in parts]
        x = cx - (sum(widths) + g.em(0.9) + arrow_keys_size(g, px)[0]) // 2
        hold = self.app.hold_progress()
        for i, (text, w) in enumerate(zip(parts, widths)):
            if i == 1 and hold and hold[0] > 0:
                draw_fill_pill(g, pygame.Rect(x, y - round(px * 1.2), w, round(px * 2.4)), *hold[:2])
            else:
                draw_key_hint(g, text, px, x, y)
            x += w
        draw_arrow_keys(g, px, x + g.em(0.9), y, color=P.ACCENT)


class VolumeModal(Dialog):
    title = "Volume"
    hint = f"{LEFT} {RIGHT} {UP} {DOWN} adjust   {{Enter}} {KEEP}"
    width_pct = 48

    def body_height(self, g):
        return g.vh(6)

    def draw_body(self, g, rect):
        self.app.draw_volume(g, g.em(1.3), *rect.center)

    async def handle(self, action):
        if isinstance(action, NavigationAction):
            if action.direction in ("up", "right"):
                self.app.action_volume_up()
            elif action.direction in ("down", "left"):
                self.app.action_volume_down()
            self.app.clear_notifications()
        elif isinstance(action, ControlAction) and action.is_down and action.action in ("enter", "escape", "tab"):
            self.close()
        elif isinstance(action, CharacterAction):
            self.close()


class ConfirmFresh(Picker):
    def __init__(self, app, value, title, label):
        self.title = title
        super().__init__(app, [(value, label), (None, "Go Back")])
