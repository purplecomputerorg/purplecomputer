"""Small UI primitives shared by every screen: timers, a text field with
autocomplete, dialogs, pickers, toasts, and the hold bar.

Nothing here knows about rooms. Screens compose these and draw with Gfx.
"""

import asyncio
import functools
import re
import time

import pygame

from . import i18n
from . import palette as P
from .constants import KID_HOLD_S, ICON_ROBOT
from .gfx import Gfx, mix, rgb
from .keyboard import CharacterAction, ControlAction, HoldOrTap, NavigationAction

# nf-md-arrow_*_bold: big heads stay readable at hint size, unlike Plex's or DejaVu's arrows.
LEFT, UP, DOWN, RIGHT = "󰜱󰜷󰜮󰜴"
TURN = "\U000F0467"   # nf-md-rotate_right
MOVE_HINT = f"{LEFT} {UP} {DOWN} {RIGHT} move"
CLEAN_HINT = f"{LEFT} {UP} {DOWN} {RIGHT} clean"
PICK_HINT = "Type a letter: {pick}"  # while a tap of Shift waits: the letter's color becomes the brush ('[A] = ■', color_recipe)
KID_MATH_REMAP = {"=": "+", "/": "÷", "*": "×"}
KID_MATH_KEYS = {v: k for k, v in KID_MATH_REMAP.items() if k != "="}  # + is also its own key

# ----------------------------------------------------------------------------
# Timers (asyncio-backed; HoldOrTap needs an object with .stop())
# ----------------------------------------------------------------------------


class Handle:
    def __init__(self, timers, delay, fn, repeat):
        self._timers, self._delay, self._fn, self._repeat = timers, delay, fn, repeat
        self._h = None
        self._arm()

    def _arm(self):
        self._h = self._timers.loop.call_later(self._delay, self._fire)
        self._timers.active.add(self)

    def _fire(self):
        self._h = None
        if self._repeat:
            self._arm()
        else:
            self._timers.active.discard(self)
        self._fn()

    def stop(self):
        if self._h:
            self._h.cancel()
            self._h = None
        self._timers.active.discard(self)

    def reset(self):
        self.stop()
        self._arm()

    @property
    def active(self) -> bool:
        return self._h is not None


class Timers:
    def __init__(self):
        self.loop = None
        self.active: set = set()

    def bind(self, loop):
        self.loop = loop

    def after(self, delay: float, fn) -> Handle:
        return Handle(self, max(0.0, delay), fn, repeat=False)

    def every(self, period: float, fn) -> Handle:
        return Handle(self, period, fn, repeat=True)

    def stop_all(self):
        for h in list(self.active):
            h.stop()

    def intervals(self) -> list:
        """(period, callback name) for every repeating timer that is armed."""
        return [(h._delay, getattr(h._fn, "__qualname__", repr(h._fn))) for h in self.active if h._repeat]

    def call_from_thread(self, fn, *args):
        try:
            self.loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:  # the loop closed: a worker outlived the app and its reply has nowhere to go
            pass


# ----------------------------------------------------------------------------
# Text field with pluggable autocomplete (was CodeInput / InlineInput)
# ----------------------------------------------------------------------------

_COMMON_2CHAR = {'am', 'an', 'as', 'at', 'be', 'by', 'do', 'go', 'he', 'if', 'in', 'is', 'it', 'me', 'my',
                 'no', 'of', 'on', 'or', 'so', 'to', 'up', 'us', 'we', 'hi', 'oh', 'ok'}
MATH_OPERATORS = {'+', '-', '×', '÷'}
MAX_RECALL_LEN = 40
CANCELLED = object()  # a picker closed with Esc, distinct from choosing None


class TextField:
    """One-line editable text with a cursor, word underlining, and
    autocomplete suggestions of (word, color_hex, emoji)."""

    def __init__(self, autocomplete_fn=None, validator=None, context_autocomplete=False, marks=None, tints=None):
        self.value = ""
        self.cursor = 0
        self.selected = None   # (start, end) of the word the arrows picked; typing replaces it
        self._pad = None       # where the arrows opened a gap between words with an extra space
        self._autocomplete_fn = autocomplete_fn
        self._validator = validator
        self._context = context_autocomplete
        self._marks = marks  # value -> [(start, end)] spans drawn as accent pills
        self._tints = tints  # value -> [(start, end, hex)] spans underlined in that color
        self.matches: list = []
        self.match_index = 0
        self.exact_display = ""
        self.last_command = ""
        self._correction = None
        self.live = None   # a running line's corrections so far, while it runs

    # --- editing ---
    def set(self, value: str, cursor: int | None = None):
        self.value = value
        self.selected = self._pad = None
        self._correction = None
        self.cursor = len(value) if cursor is None else max(0, min(cursor, len(value)))
        self._check_autocomplete()

    def insert(self, text: str):
        a, b = self.selected or (self.cursor, self.cursor)
        self.set(self.value[:a] + text + self.value[b:], a + len(text))

    def insert_operator(self, ch: str):
        """Math operators get spaces around them unless one is already there."""
        before = self.value[:self.cursor]
        if before and before[-1] not in " +-×÷(":
            self.insert(f" {ch} ")
        else:
            self.insert(ch)

    def backspace(self):
        if self.selected:
            a, b = self.selected
            self.set(self.value[:a] + self.value[b:].removeprefix(" "), a)
        elif self.cursor > 0:
            self.set(self.value[:self.cursor - 1] + self.value[self.cursor:], self.cursor - 1)

    def move(self, delta: int):
        self.selected = None
        self.cursor = max(0, min(self.cursor + delta, len(self.value)))

    def jump(self, step: int):
        """Arrows a word at a time, stopping in the gap between two words too,
        where typing adds a new one; past the last word is the end again."""
        if self._pad is not None:
            self.set(self.value[:self._pad] + self.value[self._pad + 1:], self._pad)
        if self.selected == (0, len(self.value)):   # the whole line: step in from its far end
            self.selected, self.cursor = None, 0 if step > 0 else len(self.value)
        words = [m.span() for m in re.finditer(r"\S+", self.value)]
        gaps = [b for (_, b), _ in zip(words, words[1:])]
        stops = sorted([(a, (a, b)) for a, b in words] + [(g, None) for g in gaps + [len(self.value)]], key=lambda st: st[0])
        ends = {b for _, b in words}
        # a caret just after a word already sits in that word's gap
        at = self.selected[0] if self.selected else self.cursor - (self.cursor not in ends) / 2
        ahead = [st for st in stops if (st[0] - at) * step > 0]
        if not ahead:
            return
        pos, word = ahead[0] if step > 0 else ahead[-1]
        if pos in gaps:
            self.set(self.value[:pos] + " " + self.value[pos:], pos + 1)
            self._pad = pos
        else:
            self.selected, self.cursor = word, word[1] if word else pos

    def clear(self):
        self.set("")

    def take(self) -> str:
        """Return the value and clear the field (Enter)."""
        v = self.value
        self.clear()
        return v

    # --- recall hint (was RecallHint) ---
    def remember(self, command: str):
        self.last_command = command

    def set_correction(self, original: str, corrected: str):
        self._correction = (original, corrected)
        self.last_command = corrected

    def recall_text(self, keycap: bool = False) -> str:
        """Dim hint under an empty field; a correction shows until the next edit. keycap
        writes Enter as {Enter} for draw_key_hint. A running line's corrections show as
        they're made, so the typo is never offered to do again first."""
        if self.value or not self.last_command:
            return ""
        correction = self.live[-1] if self.live else self._correction
        if correction:
            return _truncate(" → ".join(correction))
        return f"{'{Enter}' if keycap else 'Enter to'} do it again: {_truncate(self.last_command)}"

    # --- autocomplete (logic unchanged from CodeInput) ---
    def _check_autocomplete(self):
        self.matches, self.match_index, self.exact_display = [], 0, ""
        if not self._autocomplete_fn or not self.value.strip():
            return
        text = self.value[:self.cursor].lower()
        m = re.search(r'([a-z]+)$', text)
        last_word = m.group(1) if m else ""
        if len(last_word) < 2 or last_word in _COMMON_2CHAR:
            results = self._autocomplete_fn(last_word, text) if self._context else []
            if not results:
                return
        else:
            results = self._autocomplete_fn(last_word, text)
        exact = [r for r in results if r[0] == last_word]
        if exact:
            _, color_hex, emoji = exact[0]
            parts = ([emoji] if emoji else []) + ([f"[{color_hex}]██[/]"] if color_hex else [])
            self.exact_display = " ".join(parts)
            return
        self.matches = [r for r in results if r[0] != last_word][:5]

    def accept_autocomplete(self) -> bool:
        if not self.matches:
            return False
        head, tail = self.value[:self.cursor], self.value[self.cursor:]
        if not head.endswith(" "):
            head = head[:len(head) - len(head.split()[-1])]
        head += self.matches[self.match_index][0] + " "
        self.set(head + tail.lstrip(), len(head))
        self.matches, self.exact_display = [], ""
        return True

    def sub_hint(self, *keys: str) -> tuple:
        """(lead markup, key hint) for the line under the field: the words Tab
        would finish, else what the typed word makes and what Enter brings back."""
        if self.matches:
            return self.match_words, "{Tab}"
        return self.exact_display, "   ".join(filter(None, [self.recall_text(keycap=True), *keys]))

    def draw_sub(self, g: Gfx, x: int, y: int, px: int, *keys: str, hint: tuple | None = None):
        """The line under the field; `hint` is a (lead, keys) pair in place of sub_hint's."""
        lead, keys = hint or self.sub_hint(*keys)
        if lead:
            g.draw_markup(lead, px, x, y, "mono", P.MUTED)
            x += g.markup_size(lead, px, "mono")[0] + 2 * px
        draw_key_hint(g, keys, px, x, y + g.line_height(px, "mono") // 2, color=P.MUTED)

    @property
    def match_words(self) -> str:
        parts = []
        for word, color_hex, emoji in self.matches:
            s = word
            if emoji:
                s += f" {emoji}"
            if color_hex:
                s += f" [{color_hex}]██[/]"
            parts.append(s)
        return "   ".join(parts)

    # --- drawing ---
    def text_x(self, g: Gfx, x: int, px: int, label: str = "Type", label_px: int | None = None,
               gap: int | None = None) -> int:
        """Where typed text starts, so hints under the field can line up with it."""
        lpx = label_px or px
        head = g.measure(f"{label} ", lpx, "mono-bold")[0] + g.measure("→", lpx, "mono-bold")[0]
        return x + head + (gap if gap is not None else px // 2)

    def draw(self, g: Gfx, x: int, y: int, width: int, px: int, label: str = "Type", label_px: int | None = None,
             gap: int | None = None, arrow: str = "→") -> pygame.Rect:
        """'Label →  text▌' in the mono face; returns the rect used.
        label_px lets the label sit a step larger than the typed text; gap
        sets the space between label and text (a boxed field needs more)."""
        mid = y + g.line_height(px, "mono") // 2
        lpx = label_px or px
        head = g.draw_text(f"{label} ", lpx, x, mid, "mono-bold", P.ACCENT, anchor="midleft").right
        cell = g.measure("→", lpx, "mono-bold")[0]
        apx = min(lpx, lpx * cell * 3 // 2 // max(1, g.measure(arrow, lpx, "mono-bold")[0]))
        g.draw_text(arrow, apx, head + cell // 2, mid, "mono-bold", P.ACCENT, anchor="center")
        tx = self.text_x(g, x, px, label, label_px, gap)
        shown, start = self._visible_slice(g, px, width - (tx - x) - px)
        before = shown[:self.cursor - start]
        g.draw_text(shown, px, tx, y, "mono", P.TEXT, tr=False)
        if self._validator or self._tints:
            self._underline(g, shown, start, px, tx, y)
        if self._marks:
            self._draw_marks(g, shown, start, px, tx, y, self._marks(self.value))
        if self.selected:
            self._draw_marks(g, shown, start, px, tx, y, [self.selected])
        else:
            draw_text_caret(g, tx + g.measure(before, px, "mono", tr=False)[0] if before else tx, y, px,
                            shown[len(before):len(before) + 1])
        return pygame.Rect(x, y, width, g.line_height(px, "mono"))

    def traced(self, ideas) -> str:
        """The first idea the text so far starts, if any."""
        v = self.value
        if not v or self.cursor != len(v):
            return ""
        return next((i for i in ideas if i.lower().startswith(v.lower())), "")

    def draw_boxed(self, g: Gfx, x: int, y: int, width: int, px: int, label: str, placeholder: str = "",
                   ideas: tuple = (), arrow: str = "→") -> pygame.Rect:
        """The label, then a box out to `width` holding the text, with
        `placeholder` faint inside while it is empty and `ideas` as chips on
        its right until the text reaches them; the chip being typed lights
        up as it is. Returns the box."""
        label_px, gap, pad = round(px * 1.15), round(px * 1.1), round(px * 0.55)
        tx = self.text_x(g, x, px, label, label_px, gap)
        box = pygame.Rect(tx - pad, y, x + width - tx + pad, field_height(px))
        draw_field(g, box, px)
        ty = box.centery - g.line_height(px, "mono") // 2
        right = box.right - pad
        if placeholder and not self.value:
            hx = tx + px
            g.draw_text(_fit(g, placeholder, px, right - hx), px, hx, ty, "mono", P.MUTED)
        self.draw(g, x, ty, right - x, px, label, label_px, gap, arrow)
        if ideas:
            self._draw_ideas(g, ideas, tx + g.measure(self.value, px, "mono", tr=False)[0] + px, box, right, px)
        return box

    def _draw_ideas(self, g: Gfx, ideas, left: int, box: pygame.Rect, right: int, px: int):
        """'Try' then the ideas as chips, flush against `right`; the first
        ones drop out as the text grows toward them, the one being typed last."""
        cpx = round(px * 0.75)
        cpad, gap = round(cpx * 0.7), round(cpx * 0.5)
        try_w = g.measure("Try", cpx, "mono-bold")[0]
        typing = self.traced(ideas)
        chips = [(i, g.measure(i, cpx, "mono")[0] + 2 * cpad) for i in sorted(ideas, key=lambda i: i == typing)]
        while chips and right - try_w - sum(w + gap for _, w in chips) < left:
            chips.pop(0)
        if not chips:
            return
        x = right - try_w - sum(w + gap for _, w in chips)
        g.draw_text("Try", cpx, x, box.centery, "mono-bold", P.DIM, anchor="midleft")
        x += try_w + gap
        h = round(cpx * 1.6)
        for idea, w in chips:
            chip = pygame.Rect(x, box.centery - h // 2, w, h)
            g.rect(P.SURFACE, chip, radius=h // 2)
            done = len(self.value) if idea == typing else 0
            tx = g.draw_text(idea[:done], cpx, chip.x + cpad, chip.centery, "mono", P.CARET, anchor="midleft").right if done else chip.x + cpad
            g.draw_text(idea[done:], cpx, tx, chip.centery, "mono", P.MUTED, anchor="midleft")
            x += w + gap

    def _visible_slice(self, g, px, avail):
        """Keep the cursor on screen for long lines by scrolling the start."""
        if g.measure(self.value, px, "mono", tr=False)[0] <= avail or not self.value:
            return self.value, 0
        cw = g.measure("M", px, "mono")[0] or 1
        fit = max(8, avail // cw)
        start = max(0, self.cursor - fit + 1)
        return self.value[start:start + fit], start

    def _draw_marks(self, g, shown, start, px, tx, y, spans):
        lh = g.line_height(px, "mono")
        for a, b in spans:
            a, b = max(a - start, 0), min(b - start, len(shown))
            if a < b:
                x0 = tx + g.measure(shown[:a], px, "mono", tr=False)[0]
                w = g.measure(shown[a:b], px, "mono", tr=False)[0]
                g.rect(mix(P.FIELD, P.PRIMARY, 0.35), (x0 - px // 12, y + lh // 10, w + px // 6, lh - lh // 5), radius=px // 6)
                g.draw_text(shown[a:b], px, x0, y, "mono", P.ACCENT, tr=False)

    def _underline(self, g, shown, start, px, tx, y):
        """Keywords get a thin muted line; tinted spans a thicker one in their own color."""
        lh, v = g.line_height(px, "mono"), self.value
        lines = [(m.start(), m.end(), P.MUTED, 2) for m in re.finditer(r'[a-z]+', v.lower())
                 if self._validator and self._validator(m.group())]
        lines += [(a, b, c, max(3, px // 8)) for a, b, c in (self._tints(v) if self._tints else [])]
        for a, b, color, h in lines:
            a, b = max(a - start, 0), min(b - start, len(shown))
            if a < b:
                x0 = tx + g.measure(shown[:a], px, "mono", tr=False)[0]
                x1 = tx + g.measure(shown[:b], px, "mono", tr=False)[0]
                g.rect(color, (x0, y + lh - h, x1 - x0, h))


def _truncate(text: str) -> str:
    return text[:MAX_RECALL_LEN - 1] + "…" if len(text) > MAX_RECALL_LEN else text


def _fit(g: Gfx, text: str, px: int, avail: int) -> str:
    """`text` cut with an ellipsis to fit `avail` pixels of the mono face."""
    while text and g.measure(text, px, "mono")[0] > avail:
        text = text[:-2] + "…"
    return text


class HintRotator:
    """The suggestion that advances on Enter and every minute, unless held."""

    CYCLE_SECONDS = 60

    def __init__(self, hints: list):
        self.hints = hints
        self.index = 0
        self._stamp = time.monotonic()

    def current(self, hold: bool = False):
        if not self.hints:
            return ""
        if not hold and time.monotonic() - self._stamp > self.CYCLE_SECONDS:
            self.advance()
        return self.hints[self.index]

    def advance(self):
        if self.hints:
            self.index = (self.index + 1) % len(self.hints)
        self._stamp = time.monotonic()


# ----------------------------------------------------------------------------
# Overlays: anything that takes the keyboard away from the room
# ----------------------------------------------------------------------------


class Overlay:
    """A screen stacked over the rooms. The top overlay owns every key."""

    scrim = True
    covers_room = True      # False while it draws nothing: a room may then repaint just itself (app.repaint)

    def __init__(self, app):
        self.app = app
        self._on_close = None
        self.closed = False

    def close(self, result=None):
        if self.closed:
            return
        self.closed = True
        self.app.pop(self, result)

    def on_open(self):
        pass

    def on_close(self):
        pass

    def on_packs_changed(self):
        """A Purple Pack was added, or put off for later."""

    async def handle(self, action):
        pass

    def released(self, key: str):
        """An arrow or character key came up: the only key releases that arrive as no action."""

    def draw(self, g: Gfx):
        pass

    def selected_item_label(self):
        return None


class Dialog(Overlay):
    """Centered box with a title, a body drawn by the subclass, and a hint."""

    title = ""
    hint = ""
    width_pct = 60          # of screen width
    body_lines: list = []   # markup lines when draw_body isn't overridden

    def body_height(self, g: Gfx) -> int:
        px = g.em(0.98)
        return sum(g.markup_size(line or " ", px, "mono", self.inner_width(g))[1] for line in self.body_lines)

    def box_width(self, g: Gfx) -> int:
        return g.vw(self.width_pct)

    def inner_width(self, g: Gfx) -> int:
        """The width draw_body gets; measure body text against this."""
        return self.box_width(g) - 2 * g.vw(3)

    def _chrome(self, g: Gfx) -> tuple[int, int, int]:
        """(padding, hint height, everything but the body's height)."""
        pad = g.em(1.2)
        hint_h = key_lines_height(g, self.hint, g.em(0.85), self.inner_width(g)) if self.hint else 0
        return pad, hint_h, window_title_height(g, self.title) + 2 * pad + (pad // 2 if self.hint else 0) + hint_h

    def body_limit(self, g: Gfx) -> int:
        """The tallest body that keeps the box on screen."""
        return g.h - g.vh(4) - self._chrome(g)[2]

    def draw(self, g: Gfx):
        if self.scrim:
            draw_scrim(g)
        pad, hint_h, chrome = self._chrome(g)
        body_h = self.body_height(g)
        w = self.box_width(g)
        box = pygame.Rect(0, 0, w, chrome + body_h)
        box.center = (g.w // 2, g.h // 2)
        y = draw_window(g, box, self.title) + pad
        inner = pygame.Rect(box.x + g.vw(3), y, self.inner_width(g), body_h)
        self.draw_body(g, inner)
        if self.hint:
            draw_key_lines(g, self.hint, g.em(0.85), inner.centerx, box.bottom - pad - hint_h, inner.w)
        self.box = box

    def draw_body(self, g: Gfx, rect: pygame.Rect):
        px = g.em(0.98)
        y = rect.y
        for line in self.body_lines:
            y += g.draw_markup(line or " ", px, rect.x, y, "mono", P.TEXT, rect.w, "center", P.SURFACE)


LOOP, KEEP, BACK = "{hints/loop.png}", "{hints/keep.png}", "{hints/go_back.png}"  # keep and back always go together
STOP = "{hints/stop.png}"


class Picker(Dialog):
    """Vertical option list: up/down wrap, Enter confirms, Esc cancels.
    Options are (value, label) or (value, label, description)."""

    hint = f"{UP} {DOWN} choose   {{Enter}} pick   {{Esc}} back"
    width_pct = 44
    OPTIONS: list = []
    DESCRIPTION = ""
    default_selected = 0
    escape_value = None
    dim_values: set = set()  # options drawn quietly until selected (a destructive alternative)
    gap_before: set = set()  # options set apart from the ones above them

    def __init__(self, app, options=None):
        super().__init__(app)
        self.options = list(options if options is not None else self.OPTIONS)
        self.selected = self.default_selected
        self._first = 0  # the top row shown when they don't all fit

    def _row_height(self, g: Gfx, opt) -> int:
        return g.em(4.2) if len(opt) == 3 else g.em(1.9)

    def option_height(self, g: Gfx) -> int:
        return max(self._row_height(g, o) for o in self.options) if self.options else g.em(1.9)

    def _desc_height(self, g: Gfx) -> int:
        return g.markup_size(self.DESCRIPTION, g.em(0.92), "mono", self.inner_width(g))[1] + g.em(0.8) if self.DESCRIPTION else 0

    def _shown(self, g: Gfx) -> int:
        """How many rows fit on screen."""
        step = self.option_height(g) + g.em(0.3)
        return max(1, min(len(self.options), (self.body_limit(g) - self._desc_height(g)) // step))

    def _gaps(self, g: Gfx) -> int:
        return g.em(0.9) * sum(o[0] in self.gap_before for o in self.options)

    def body_height(self, g: Gfx) -> int:
        n = self._shown(g)
        rows = sum(self._row_height(g, o) for o in self.options) if n == len(self.options) else n * self.option_height(g)
        return self._desc_height(g) + rows + n * g.em(0.3) + self._gaps(g)

    def draw_body(self, g: Gfx, rect: pygame.Rect):
        """Rows in the Parent Menu's idiom: plain mono, the chosen one on
        the selection plate. Rows that don't fit scroll with the selection."""
        y = rect.y
        px = g.em(0.98)
        if self.DESCRIPTION:
            y += g.draw_markup(self.DESCRIPTION, g.em(0.92), rect.x, y, "mono", P.MUTED, rect.w, "center", P.SURFACE) + g.em(0.8)
        n = self._shown(g)
        self._first = min(max(self._first, self.selected - n + 1), self.selected, len(self.options) - n)
        last = self._first + n - 1
        for i, opt in enumerate(self.options[self._first:last + 1], self._first):
            y += g.em(0.9) if opt[0] in self.gap_before and i > self._first else 0
            oh = self._row_height(g, opt)
            box = pygame.Rect(rect.x, y, rect.w, oh)
            on = i == self.selected
            if on:
                g.rect(P.PRIMARY, box, radius=g.em(0.35))
            color = P.ON_PRIMARY if on else (P.DIM if opt[0] in self.dim_values else P.TEXT)
            if len(opt) == 3:
                g.draw_text(opt[1], px, box.centerx, box.centery - g.em(0.95), "mono-bold" if on else "mono", color, anchor="center")
                draw_key_hint(g, opt[2], g.em(0.85), box.centerx, box.centery + g.em(0.95), color if on else P.MUTED, "center",
                              on=on)
            else:
                g.draw_text(opt[1], px, box.centerx, box.centery, "mono-bold" if on else "mono", color, anchor="center")
            if more := UP if i == self._first > 0 else DOWN if i == last < len(self.options) - 1 else None:
                g.draw_text(more, px, box.right - g.em(0.8), box.centery, "mono", color if on else P.MUTED, anchor="center")
            y += oh + g.em(0.3)

    def selected_item_label(self):
        return self.options[self.selected][1] if self.options else None

    async def handle(self, action):
        if isinstance(action, NavigationAction):
            if action.is_repeat:
                return
            if action.direction == "up":
                self.selected = (self.selected - 1) % len(self.options)
            elif action.direction == "down":
                self.selected = (self.selected + 1) % len(self.options)
            self.app.invalidate()
        elif isinstance(action, ControlAction) and action.is_down and not action.is_repeat:
            if action.action == "enter":
                self._on_confirm(self.options[self.selected][0])
            elif action.action == "escape":
                self.close(self.escape_value)

    def _on_confirm(self, value):
        self.close(value)


class Confirm(Picker):
    """Two-choice dialog; value True/False."""

    def __init__(self, app, title, body="", yes="Yes", no="No", default_no=True, danger=False):
        super().__init__(app, [(True, yes), (False, no)])
        self.title = title
        self.DESCRIPTION = body
        self.selected = 1 if default_no else 0
        self.escape_value = False


class Notice(Picker):
    """A message with one OK."""

    hint = f"{{Enter}} {KEEP}"

    def __init__(self, app, title, body=""):
        super().__init__(app, [(True, "OK")])
        self.title = title
        self.DESCRIPTION = body
        self.escape_value = True


class Toast:
    def __init__(self, text: str, timeout: float, picture=None):
        self.text = text
        self.picture = picture
        self.expires = time.monotonic() + timeout


# ----------------------------------------------------------------------------
# Drawing helpers
# ----------------------------------------------------------------------------


def draw_scrim(g: Gfx):
    g.surface.fill(rgb(P.BG))


def field_height(px: int) -> int:
    return round(px * 1.9)


def draw_field(g: Gfx, box: pygame.Rect, px: int):
    """The one text-entry look: a filled, outlined, rounded box."""
    g.rect(P.FIELD, box, radius=round(px * 0.4))
    g.rect(P.LINE, box, width=1, radius=round(px * 0.4))


def draw_text_caret(g: Gfx, x: int, y: int, px: int, under: str = "", bar: bool = False):
    """The caret at (x, line top): a block with `under`, the letter it sits on, in dark
    on it as a terminal draws one, or a thick bar between letters; Gfx.blink flashes it."""
    if bar:
        w = max(3, round(px * 0.16))
        caret = (x - w // 2, y, w, round(px * 1.25))
    else:
        w = max(2, int(px * 0.55))
        caret = (x, y + px // 8, w, int(px * 1.05))

    def draw():
        g.rect(P.CARET, caret, radius=w // 2 if bar else 0)
        if under.strip() and not bar:
            g.draw_text(under, px, x, y, "mono", P.BG, tr=False)
    g.draw_caret(caret, draw)


def window_title_height(g: Gfx, title: str) -> int:
    return g.em(3.0) if title else 0


def draw_window(g: Gfx, box: pygame.Rect, title: str = "") -> int:
    """A dialog box: rounded frame with the title inside it, in the accent,
    the way the Parent Menu is headed. Returns the y where the body starts."""
    radius = g.em(0.6)
    g.rect(P.SURFACE, box, radius=radius)
    g.rect(P.LINE, box, width=1, radius=radius)
    if not title:
        return box.y
    head = window_title_height(g, title)
    g.draw_text(title, g.em(1.05), box.centerx, box.y + head // 2 + g.em(0.3), "mono-bold", P.ACCENT, anchor="center", track=0.1)
    return box.y + head


def draw_label(g: Gfx, text: str, px: int, x: int, y: int, color=None, anchor="midleft", on=False) -> pygame.Rect:
    """Mono label; on = the selection plate (filled rounded pill, dark ink):
    the one selection idiom everywhere."""
    color = color or P.MUTED
    if not on:
        return g.draw_text(text, px, x, y, "mono", color, anchor=anchor)
    w, h = g.measure(text, px, "mono-bold")
    plate = pygame.Rect(0, 0, w + round(px * 1.4), h + round(px * 0.56))
    setattr(plate, anchor, (x, y))
    g.rect(P.PRIMARY, plate, radius=plate.h // 2)
    g.draw_text(text, px, plate.centerx, plate.centery, "mono-bold", P.ON_PRIMARY, anchor="center")
    return plate


def draw_keycap(g: Gfx, text: str, px: int, x: int, y: int, anchor="midleft", color=None) -> pygame.Rect:
    """A key name in a quiet rounded outline pill: Esc, Tab."""
    r = g.draw_text(text, px, x, y, "mono", color or P.MUTED, anchor=anchor)
    box = r.inflate(round(px * 1.4), round(px * 0.56))
    g.rect(P.HAIR, box, width=1, radius=round(px * 0.5))
    return box


def arrow_key_metrics(g: Gfx, px: int) -> tuple:
    w, h = g.measure(DOWN, px, "mono")
    return w + round(px * 1.4), h + round(px * 0.56), round(px * 0.2)


def arrow_keys_size(g: Gfx, px: int) -> tuple:
    key_w, key_h, space = arrow_key_metrics(g, px)
    return 3 * key_w + 2 * space, 2 * key_h + space


def draw_arrow_keys(g: Gfx, px: int, x: int, y: int, color=None) -> pygame.Rect:
    """Inverted-T keycaps, up floating over down; (x, y) is the bottom row's
    midleft. Returns the cluster's rect."""
    key_w, key_h, space = arrow_key_metrics(g, px)
    mid = x + key_w // 2 + key_w + space
    for i, glyph in enumerate((LEFT, DOWN, RIGHT)):
        draw_keycap(g, glyph, px, mid + (i - 1) * (key_w + space), y, anchor="center", color=color)
    draw_keycap(g, UP, px, mid, y - key_h - space, anchor="center", color=color)
    w, h = arrow_keys_size(g, px)
    return pygame.Rect(x, y + key_h // 2 - h, w, h)


AUTO = "auto"   # a swatch that picks light or dark for what's under it


def auto_inks() -> tuple:
    """The theme's (light, dark) ink, the pair AUTO letters choose from."""
    return tuple(sorted((P.TEXT, P.ON_PRIMARY), key=P.luminance, reverse=True))


def auto_ink(bg: str) -> str:
    """Whichever of the theme's two inks reads better on bg (WCAG contrast)."""
    lum = P.luminance(bg)
    return max(auto_inks(), key=lambda ink: (max(P.luminance(ink), lum) + 0.05) / (min(P.luminance(ink), lum) + 0.05))


def swatch_dot(color: str, d: int) -> pygame.Surface:
    """A color dot; AUTO is split down the middle into the theme's light and dark ink."""
    return _dot(auto_inks() if color == AUTO else (color,), d)


@functools.lru_cache(maxsize=32)
def _dot(colors: tuple, d: int) -> pygame.Surface:
    """Drawn 4x and smoothed down so the edge stays clean; two colors split it left and right."""
    s = 4
    big = pygame.Surface((d * s, d * s), pygame.SRCALPHA)
    c = (d * s / 2, d * s / 2)
    left, right = colors[0], colors[-1]
    pygame.draw.circle(big, rgb(left), c, c[0], draw_top_left=True, draw_bottom_left=True)
    pygame.draw.circle(big, rgb(right), c, c[0], draw_top_right=True, draw_bottom_right=True)
    return pygame.transform.smoothscale(big, (d, d))


HOLD = "hold "
SHIFTED = dict(zip("[];',./-=`", "{}:\"<>?_+~"))


def key_radius(px: int) -> int:
    """A keycap's corner; a pill holding keys rounds by this plus its padding, so the corners nest."""
    return round(px * 0.3)


def keycap_size(g: Gfx, text: str, px: int) -> tuple:
    w, h = g.measure(text.removeprefix(HOLD), px, "mono-bold")
    if text.startswith(HOLD):
        w += g.measure(HOLD, px, "mono")[0]
    return w + round(px * 1.4), h + round(px * 0.56)


def key_lip(px: int) -> int:
    return max(2, round(px * 0.16))


def draw_key(g: Gfx, text: str, px: int, x: int, y: int, anchor="midleft", fill=None, ink=None) -> pygame.Rect:
    """A solid keycap: the one look for a key the kid can press inside a room. It sits on a darker
    lip like a real key (and the printed guide card), so it never reads as the flat selection pill.
    'hold Space' puts the verb on the cap, so the hold reads as part of the key;
    a symbol key shows its shifted mark up and to the left, as printed on the real key.
    No fill = a glass keycap: a faint tint of the ink over whatever is under it, so it stays quiet."""
    ink = ink or (P.TEXT if fill is None else P.SURFACE)
    key = pygame.Rect((0, 0), keycap_size(g, text, px))
    setattr(key, anchor, (x, y))
    lip = key_lip(px)
    key.y -= lip // 2
    if fill is None:
        _draw_glass_cap(g, key, lip, ink, px)
    else:
        g.rect(mix(fill, P.BG, 0.45), key.move(0, lip), radius=key_radius(px))
        g.rect(fill, key, radius=key_radius(px))
    if text in SHIFTED:
        for t, d in ((SHIFTED[text], -1), (text, 1)):
            g.draw_text(t, round(px * 0.85), key.centerx + d * key.w // 6, key.centery + d * key.h // 5, "mono-bold", ink, anchor="center")
        return key
    name = text.removeprefix(HOLD)
    left = key.x + round(px * 0.7)
    if name != text:
        left = g.draw_text(HOLD, px, left, key.centery, "mono", ink, anchor="midleft").right
    g.draw_text(name, px, left, key.centery, "mono-bold", ink, anchor="midleft")
    return key


GLASS_FILL, GLASS_LIP = 40, 72   # alpha of the ink tint on a glass keycap's face and its brighter lip


def _draw_glass_cap(g: Gfx, key: pygame.Rect, lip: int, ink, px: int) -> None:
    cap = pygame.Surface((key.w, key.h + lip), pygame.SRCALPHA)
    r, c = key_radius(px), rgb(ink)
    pygame.draw.rect(cap, (*c[:3], GLASS_LIP), (0, lip, key.w, key.h), border_radius=r)
    pygame.draw.rect(cap, (*c[:3], GLASS_FILL), (0, 0, key.w, key.h), border_radius=r)
    g.surface.blit(cap, key.topleft)


KEY_RE = re.compile(r"\{([^}]+)\}")


def key_cap(key: str) -> str:
    """A named key (Enter, Space) draws as a keycap in a key hint; a letter or digit stays plain text."""
    return f"{{{key}}}" if len(key) > 1 else key


def _chord_pad(t: str, px: int) -> int:
    """A '+' joining two keys sits snug between them; a mono space each side reads as a gap."""
    return round(px * 0.2) if t == "+" else 0


HINT_PICTURES: dict = {}  # {name} -> fn(g, px, height) -> surface, for a picture a room draws itself


HINT_SCALE = {"hints/loop.png": 0.85}   # a picture that reads big beside its words


def hint_picture(g: Gfx, t: str, px: int, h: int | None = None) -> pygame.Surface | None:
    """A {hints/name.png} or a HINT_PICTURES name in a hint line is a picture standing in for words;
    beside keycaps it's a bit taller than one, in a line of text (h) about the letters' height."""
    h = h or round(keycap_size(g, "X", px)[1] * 1.2 * HINT_SCALE.get(t, 1))
    if t in HINT_PICTURES:
        return HINT_PICTURES[t](g, px, h)
    return g.image(t, h) if t.endswith(".png") else None


def key_hint_width(g: Gfx, text: str, px: int) -> int:
    parts = KEY_RE.split(i18n.translate(text))
    return sum((pic.get_width() if (pic := hint_picture(g, t, px)) else keycap_size(g, t, px)[0]) if i % 2 else g.measure(t, px, "mono", tr=False)[0] + 2 * _chord_pad(t, px)
               for i, t in enumerate(parts) if t)


def draw_key_hint(g: Gfx, text: str, px: int, x: int, y: int, color=None, anchor="midleft", on=False) -> pygame.Rect:
    """A dim hint line where {Key} draws as a solid keycap and {hints/x.png} as a picture:
    '{hold Enter} {hints/loop.png}'. on = it sits on the
    selection plate, where the keycaps go light so they don't punch a dark hole in it."""
    color = color or P.MUTED
    box = pygame.Rect(0, 0, key_hint_width(g, text, px), keycap_size(g, "X", px)[1])
    setattr(box, anchor, (x, y))
    x = box.x
    for i, t in enumerate(KEY_RE.split(i18n.translate(text))):
        if t:
            pad = _chord_pad(t, px)
            pic = i % 2 and hint_picture(g, t, px)
            x = (g.surface.blit(pic, pic.get_rect(midleft=(x, box.centery))) if pic else
                 draw_key(g, t, px, x, box.centery, fill=P.TEXT if on else None, ink=P.ON_PRIMARY if on else color) if i % 2 else
                 g.draw_text(t, px, x + pad, box.centery, "mono", color, anchor="midleft", tr=False)).right + pad
    return box


def draw_key_lines(g: Gfx, text: str, px: int, cx: int, y: int, w: int, color=None, bg=None) -> int:
    """Lines centered on cx: one with a {Key} draws its keycaps, the rest wrap within w. Returns the height."""
    color, top = color or P.MUTED, y
    for i, line in enumerate(text.split("\n")):
        y += round(px * 0.3) * bool(i)
        if KEY_RE.search(line):
            y = draw_key_hint(g, line, px, cx, y, color, "midtop").bottom
        else:
            y += g.draw_markup(line or " ", px, cx - w // 2, y, "mono", color, w, "center", bg or P.SURFACE)
    return y - top


def key_lines_height(g: Gfx, text: str, px: int, w: int) -> int:
    lines = text.split("\n")
    return round(px * 0.3) * (len(lines) - 1) + sum(
        keycap_size(g, "X", px)[1] if KEY_RE.search(line) else g.markup_size(line or " ", px, "mono", w)[1] for line in lines)


CODE_KEYS = "{Esc}+{Space}"   # together, or the Esc menu then its Code card
CODE_HINT = f"{ICON_ROBOT} {CODE_KEYS} write code"


def header_pill(g: Gfx, px: int, content_w: int, right: int, cy: int, on: bool) -> tuple:
    """The rounded plate a header control sits in; returns (pill, pad)."""
    pad = round(px * 0.35)
    pill = pygame.Rect(0, 0, content_w + 2 * pad, keycap_size(g, "X", px)[1] + 2 * pad)
    pill.midright = (right, cy)
    g.rect(P.PRIMARY if on else P.FIELD, pill, radius=key_radius(px) + pad)
    if not on:
        g.rect(P.LINE, pill, width=1, radius=key_radius(px) + pad)
    return pill, pad


def _draw_key_chip(g: Gfx, px: int, right: int, cy: int, key_name: str, mark, label: str, on: bool,
                   noun: str = "") -> pygame.Rect:
    """'[key] noun mark label' in one pill: noun says what the key changes, label
    is what it's on now (or "" for the mark alone); mark is a surface, an icon glyph or None; on = lit."""
    gap = px // 2
    ink, cap = (P.ON_PRIMARY, P.PRIMARY) if on else (P.TEXT, P.SURFACE)
    texts = ((noun, "mono", ink if on else P.MUTED), (mark, "mono", ink), (label, "mono-bold" if on else "mono", ink))
    parts = [t for t in texts if t[0]]
    widths = [m.get_width() if isinstance(m, pygame.Surface) else g.measure(m, px, face)[0] for m, face, _ in parts]
    content = keycap_size(g, key_name, px)[0] + sum(widths) + gap * len(parts) + px - round(px * 0.35)
    pill, pad = header_pill(g, px, content, right, cy, on)
    x = draw_key(g, key_name, px, pill.x + pad, cy, fill=ink if on else None, ink=cap if on else None).right
    for (m, face, color), w in zip(parts, widths):
        x += gap
        if isinstance(m, pygame.Surface):
            g.surface.blit(m, m.get_rect(midleft=(x, cy)))
        else:
            g.draw_text(m, px, x, cy, face, color, anchor="midleft")
        x += w
    return pill


ABC_PICTURE, ABC_ALERT = "modes/abc.png", "modes/abc_dark.png"  # the alert's light plate needs dark letters


def _switch_picture(g: Gfx, px: int, label: str) -> pygame.Surface | None:
    """A switch label that names an images/ PNG is drawn as that picture, filling the selection plate."""
    return g.image(label, keycap_size(g, "X", px)[1] + round(px * 0.1)) if label.endswith(".png") else None


def _switch_widths(g: Gfx, px: int, key_name: str, labels: tuple) -> tuple:
    """Label plate widths and the content width."""
    widths = [(pic.get_width() if (pic := _switch_picture(g, px, t)) else g.measure(t, px, "mono-bold")[0])
              + round(px * 1.4) for t in labels]
    return widths, keycap_size(g, key_name, px)[0] + (px // 2) * len(labels) + sum(widths)


def _draw_switch(g: Gfx, px: int, right: int, cy: int, key_name: str, labels: tuple, active: int, live=True) -> pygame.Rect:
    """'[key] One Two' in one pill, the active label on the selection plate; a picture label
    off the plate is dimmed, unless it is the only one. Not `live`: the pill holds the labels alone, where
    they always are, and the rect returned still spans the key's place so nothing beside it moves."""
    gap = px // 2
    widths, content = _switch_widths(g, px, key_name, labels)
    key_w = 0 if live else keycap_size(g, key_name, px)[0] + gap
    pill, pad = header_pill(g, px, content - key_w, right, cy, False)
    x = pill.x + pad if key_w else draw_key(g, key_name, px, pill.x + pad, cy).right + gap
    for i, (label, w) in enumerate(zip(labels, widths)):
        pic = _switch_picture(g, px, label)
        if not pic:
            draw_label(g, label, px, x + w // 2, cy, anchor="center", on=i == active)
        elif i == active:
            plate = pygame.Rect(x, pill.y + pad // 2, w, pill.h - pad)
            g.rect(P.PRIMARY, plate, radius=plate.h // 2)
        elif len(labels) > 1:
            pic = _faded(pic)
        if pic:
            g.surface.blit(pic, pic.get_rect(center=(x + w // 2, cy)))
        x += w + gap
    return pygame.Rect(pill.x - key_w, pill.y, pill.w + key_w, pill.h)


def _draw_stepper(g: Gfx, px: int, right: int, cy: int, key_name: str, active: int, marks: tuple) -> pygame.Rect:
    """'[key] a b c': a picture per value (an emoji, word picture or images/ PNG) with only
    the current one lit, so every choice shows yet it reads differently from Tab's switch.
    Pictures fill the pill's height."""
    gap = px // 2
    h = keycap_size(g, key_name, px)[1] + round(px * 0.35)
    pics = [g.image(m, h) if m.endswith(".png") else g.text(m, round(h / 1.2), "mono", P.TEXT) for m in marks]
    pics = [pic if i == active else _faded(pic) for i, pic in enumerate(pics)]
    step = pics[active].get_width() + gap
    content = keycap_size(g, key_name, px)[0] + 2 * gap + step * len(pics)
    pill, pad = header_pill(g, px, content, right, cy, False)
    x = draw_key(g, key_name, px, pill.x + pad, cy).right + gap
    for i, pic in enumerate(pics):
        g.surface.blit(pic, pic.get_rect(center=(x + i * step + step // 2, cy)))
    d = max(4, round(px * 0.3))
    dot = pygame.Rect(0, 0, d, d)
    dot.midtop = (x + active * step + step // 2, pill.bottom + d // 2)
    g.rect(P.PRIMARY, dot, radius=d // 2)
    return pill


def draw_lone_stepper(g: Gfx, cx: int, cy: int, key_name: str, active: int, marks: tuple) -> pygame.Rect:
    """A header stepper with no switch beside it, centered on cx."""
    px = header_px(g)
    with g.drawing_on(pygame.Surface((1, 1))):
        w = _draw_stepper(g, px, 0, cy, key_name, active, marks).w
    return _draw_stepper(g, px, cx + w // 2, cy, key_name, active, marks)


def _faded(pic: pygame.Surface) -> pygame.Surface:
    """A stepper's picture for a value it isn't on: a bit smaller and dim."""
    small = pygame.transform.smoothscale(pic, (max(1, pic.get_width() * 4 // 5), max(1, pic.get_height() * 4 // 5)))
    small.set_alpha(170)
    return small


def header_px(g: Gfx) -> int:
    return g.vh(1.9)


ARROW_SPLIT = re.compile(f"([{LEFT}{UP}{DOWN}{RIGHT}])")


def draw_arrow_chip(g: Gfx, text: str, right: int, cy: int, lit: str | None = None) -> pygame.Rect:
    """A room's arrow hint as a header pill, each arrow glyph a small keycap; the lit one is filled."""
    px = header_px(g)
    key_px, inset = round(px * 0.75), round(px * 0.3)
    parts = [t.strip() for t in ARROW_SPLIT.split(i18n.translate(text)) if t.strip()]
    keys = [bool(ARROW_SPLIT.fullmatch(t)) for t in parts]
    widths = [keycap_size(g, t, key_px)[0] if k else g.measure(t, px, "mono", tr=False)[0] for t, k in zip(parts, keys)]
    gaps = [0] + [px // 6 if a and b else px for a, b in zip(keys, keys[1:])]   # arrows huddle, words stand apart
    pill, pad = header_pill(g, px, sum(widths) + sum(gaps) + 2 * inset, right, cy, False)
    x = pill.x + pad + inset
    for t, k, w, gap in zip(parts, keys, widths, gaps):
        x += gap
        if k:
            draw_key(g, t, key_px, x, cy, fill=P.PRIMARY if t == lit else None, ink=P.ON_PRIMARY if t == lit else None)
        else:
            g.draw_text(t, px, x, cy, "mono", P.MUTED, anchor="midleft", tr=False)
        x += w
    return pill


def arrow_chip_width(g: Gfx, text: str) -> int:
    with g.drawing_on(pygame.Surface((1, 1))):
        return draw_arrow_chip(g, text, 0, 0).w


def draw_mode_switch(g: Gfx, r: pygame.Rect, labels: tuple, active: int, swatch: str | None = None,
                     icon=None, wheel: str | None = None, chips: tuple = (), also: tuple = (), after: tuple = (),
                     reserve: int = 0, live=True):
    """The room's header: the Tab switch starting at the middle, the brush
    swatch (or an icon standing in for it) left of it, then key chips further
    left: '[\\] (color wheel)' when wheel (from color_wheel.chip) is set, and each of
    chips = (key, mark, label, on, noun), or (key, active, pictures) for a stepper.
    Slides right when the chips would run past r's left edge, as far as the
    widest of chips and the other chip sets in also, so it holds still when a
    room swaps its chips. `after` = (key, picture, on) is a chip right of the switch
    for what else Tab does, lit while that is on. Slides left, if it must, to keep clear
    of the `reserve` px at r's right end. Returns the color bar's row: r from its left edge
    to the color wheel chip's right, or None without the chip. Not `live`: Tab does nothing just now,
    so its key is left out and nothing else moves."""
    px = header_px(g)
    if wheel:
        from .color_wheel import OPEN_KEY, disc
        chips = ((OPEN_KEY, disc(round(px * 1.6)), "", wheel == "open"), *chips)
    start = r.centerx - keycap_size(g, "Tab", px)[0]
    with g.drawing_on(pygame.Surface((1, 1))):
        spans = [_draw_mode_switch_at(g, px, start, r.centery, labels, active, swatch, icon, c, after) for c in (chips, *also)]
    left, right = min(s[0].x for s in spans), max(s[1] for s in spans)
    shift = max(0, r.x - left) or -max(0, right - (r.right - reserve))
    first = _draw_mode_switch_at(g, px, start + shift, r.centery, labels, active, swatch, icon, chips, after, live)[0]
    return pygame.Rect(r.x, r.y, first.right - r.x, r.h) if wheel else None


def _draw_mode_switch_at(g: Gfx, px: int, start: int, cy: int, labels, active, swatch, icon, chips, after=(), live=True) -> tuple:
    """Draws the header with the Tab switch at start; returns its leftmost piece and its right edge."""
    gap = round(px * 1.2)
    piece = _draw_switch(g, px, start + _switch_widths(g, px, "Tab", labels)[1] + 2 * round(px * 0.35), cy, "Tab", labels,
                         active, live)
    right = piece.right
    if after:
        key, picture, on = after
        chip = (key, _switch_picture(g, px, picture), "", on)
        with g.drawing_on(pygame.Surface((1, 1))):
            w = _draw_key_chip(g, px, 0, cy, *chip).w
        right = _draw_key_chip(g, px, piece.right + gap + w, cy, *chip).right
    mark = icon or (swatch_dot(swatch, round(px * 2.1)) if swatch else None)
    if mark:
        piece = mark.get_rect(midright=(piece.x - gap, cy))
        g.surface.blit(mark, piece)
    for chip in reversed(chips):
        draw = _draw_stepper if isinstance(chip[2], tuple) else _draw_key_chip
        piece = draw(g, px, piece.x - gap, cy, *chip)
    return piece, right


def status_row_px(g: Gfx) -> int:
    return g.vh(1.5)


def status_row_h(g: Gfx) -> int:
    """The code panel's settings row: a small header with no keys, since code changes these."""
    return g.line_height(status_row_px(g), "mono") + g.em(0.5)


def draw_status_row(g: Gfx, r: pygame.Rect, items: tuple):
    """Quiet outlined pills centered in r, each (mark, text); mark is a surface, an icon glyph or None."""
    px = status_row_px(g)
    gap, pad = px // 2, round(px * 0.7)
    widths = [(m.get_width() if isinstance(m, pygame.Surface) else g.measure(m, px, "mono")[0]) + gap if m else 0
              for m, _ in items]
    widths = [w + g.measure(t, px, "mono")[0] + 2 * pad for w, (_, t) in zip(widths, items)]
    x = r.centerx - (sum(widths) + px * (len(items) - 1)) // 2
    h = g.line_height(px, "mono") + round(px * 0.4)
    for w, (mark, text) in zip(widths, items):
        pill = pygame.Rect(x, r.centery - h // 2, w, h)
        g.rect(P.HAIR, pill, width=1, radius=h // 2)
        tx = x + pad
        if isinstance(mark, pygame.Surface):
            tx = g.surface.blit(mark, mark.get_rect(midleft=(tx, r.centery))).right + gap
        elif mark:
            tx = g.draw_text(mark, px, tx, r.centery, "mono", P.MUTED, anchor="midleft").right + gap
        g.draw_text(text, px, tx, r.centery, "mono", P.MUTED, anchor="midleft")
        x += w + px


def draw_bar(g: Gfx, x: int, y: int, w: int, h: int, fraction: float, color=None, track=None, radius=0):
    color, track = color or P.PRIMARY, track or P.LINE
    g.rect(track, (x, y, w, h), radius=radius)
    if fraction > 0:
        g.rect(color, (x, y, max(h, int(w * min(1.0, fraction))), h), radius=radius)


def draw_meter(g: Gfx, rect: pygame.Rect, filled: int, steps: int, color=None, track=None):
    """A setting's level in the hold pill's look, filled a step at a time."""
    r = rect.h // 2
    g.rect(track or P.FIELD, rect, radius=r)
    if filled:
        g.rect(color or P.PRIMARY, (rect.x, rect.y, max(rect.h, round(rect.w * filled / steps)), rect.h), radius=r)
    if not track:
        g.rect(P.LINE, rect, width=1, radius=r)


def draw_setting_rows(g: Gfx, rect: pygame.Rect, rows: list, focus: int, widest_value: str) -> int:
    """Settings as rows in the Picker's idiom: name, a control, value; the focused row sits on the
    selection plate. rows are (name, value, fraction filled, wide); a short bar is an on/off switch. Returns the bottom."""
    px, pad, h = g.em(0.98), g.em(0.9), g.em(2.4)
    name_w = max(g.measure(r[0], px, "mono-bold")[0] for r in rows) + g.em(1.5)
    value_w = g.measure(widest_value, px, "mono-bold")[0] + g.em(1.5)
    y = rect.y
    for i, (name, value, fraction, wide) in enumerate(rows):
        on = i == focus
        box = pygame.Rect(rect.x, y, rect.w, h)
        if on:
            g.rect(P.PRIMARY, box, radius=g.em(0.35))
        ink, track = (P.ON_PRIMARY, mix(P.PRIMARY, P.ON_PRIMARY, 0.3)) if on else (P.MUTED, P.FIELD)
        g.draw_text(name, px, box.x + pad, box.centery, "mono-bold", P.ON_PRIMARY if on else P.TEXT, anchor="midleft")
        g.draw_text(value, px, box.right - pad, box.centery, "mono-bold", ink, anchor="midright")
        bh = 2 * g.em(0.4 if wide else 0.55)
        bar = pygame.Rect(box.x + pad + name_w, box.centery - bh // 2, box.w - 2 * pad - name_w - value_w if wide else bh * 2, bh)
        draw_meter(g, bar, round(fraction * 100), 100, ink, track)
        if not wide:  # a switch: the knob sits at the end it's set to
            knob = bar.inflate(-g.em(0.3), -g.em(0.3))
            knob.w = knob.h
            knob.x = bar.right - bar.h + (bar.h - knob.w) // 2 if fraction else knob.x
            g.rect(track if fraction else ink, knob, radius=knob.h // 2)
        y += h + g.em(0.3)
    return y


def draw_level(g: Gfx, px: int, cx: int, cy: int, icon: str, filled: int, steps: int, label: str, ink=None) -> pygame.Rect:
    """Icon, meter, label; the meter is centered so a long label never slides it over."""
    h = round(px * 1.1)
    meter = pygame.Rect(0, 0, h * steps, h)
    meter.center = (cx, cy)
    draw_meter(g, meter, filled, steps)
    ink = ink or P.TEXT
    icon_r = g.draw_text(icon, px, meter.x - px, cy, "mono-bold", ink, anchor="midright")
    return icon_r.union(g.draw_text(label, px, meter.right + px, cy, "mono-bold", ink, anchor="midleft"))


HOLD_QUIET_S = 0.3  # before this, nothing shows, so a tap never flashes the bar
HOLD_BAR_EM = 3.9  # the strip the hold bar covers, at least: the same size bar in every room
HOLD_NUDGE_SECONDS = 1.5


def hold_status(fraction: float, key: str, icon: str, verb: str) -> tuple:
    """(fraction, bar label, hint left up when the hold is let go early)."""
    return fraction, f"{icon} {verb[0].upper()}{verb[1:]}", f"Hold {key} longer to {verb}"


class HeldKey:
    """A tap-or-hold key that redraws while it is down, so the hold bar fills."""

    def __init__(self, app, on_hold):
        self.app, self.on_hold = app, on_hold
        self.hold = HoldOrTap(KID_HOLD_S)
        self._down_at = self._ring = None

    @property
    def fired(self) -> bool:
        return self.hold.fired

    def down(self):
        self._down_at = time.monotonic()
        self.hold.on_down(self.app.timers.after, self._fired)
        self._ring = self.app.timers.every(1 / 30, lambda: self.app.animate(self.app.hold_bar_patch, "hold"))

    def up(self) -> bool:
        """True for a tap."""
        self._stop()
        return self.hold.on_up()

    def other_key(self):
        self.hold.on_other_key()
        self._stop()

    def progress(self):
        """How far the bar has filled while a hold is pending (0 until HOLD_QUIET_S), else None."""
        if self._down_at is None or not self.hold.is_pending:
            return None
        shown = time.monotonic() - self._down_at - HOLD_QUIET_S
        return min(1.0, max(0.0, shown / (self.hold.hold_seconds - HOLD_QUIET_S)))

    def _fired(self):
        self._stop()
        self.on_hold()

    def _stop(self):
        if self._down_at is None and self._ring is None:
            return
        self._down_at = None
        if self._ring:
            self._ring.stop()
            self._ring = None
        self.app.invalidate()


def hint_row_h(g: Gfx) -> int:
    """A room's header or footer hint row."""
    return g.line_height(g.vh(1.9), "mono") + g.em(0.4)


def _marked(g: Gfx, label: str, px: int) -> tuple:
    """A label's leading {picture}, if it has one, and the text after it."""
    m = KEY_RE.match(label)
    pic = m and hint_picture(g, m[1], px, round(px * 0.9))
    return (pic, label[m.end():].lstrip()) if pic else (None, label)


def marked_width(g: Gfx, label: str, px: int, face: str = "mono-bold") -> int:
    pic, text = _marked(g, label, px)
    return (pic.get_width() + px // 2 if pic else 0) + g.measure(text, px, face)[0]


def draw_marked(g: Gfx, label: str, px: int, cx: int, cy: int, ink, face: str = "mono-bold"):
    """A label centered on (cx, cy), its leading {picture} taking the text's ink."""
    pic, text = _marked(g, label, px)
    x = cx - marked_width(g, label, px, face) // 2
    if pic:
        pic = pic.copy()
        pic.fill(rgb(ink), special_flags=pygame.BLEND_RGB_MIN)
        x = g.surface.blit(pic, pic.get_rect(midleft=(x, cy))).right + px // 2
    g.draw_text(text, px, x, cy, face, ink, anchor="midleft")


def draw_hold_bar(g: Gfx, rect: pygame.Rect, progress: float, label: str):
    """A hold gesture under way, over the bottom of the viewport: a pill that
    fills as the hold goes on, saying what a full one does."""
    g.rect(P.SURFACE, rect)
    below = rect.inflate(0, -g.em(0.5)).move(0, g.em(0.25))   # a gap so the line never touches what sits above
    g.rect(P.LINE, (rect.x + g.em(1), below.y, rect.w - g.em(2), 1))
    h = min(round(g.em(0.95) * 2.4), below.h - 2 * g.em(0.3))
    px = round(h / 2.4)
    pill = pygame.Rect(0, 0, marked_width(g, label, px) + g.em(3), h)
    pill.center = below.center
    draw_fill_pill(g, pill, progress, label)


def draw_fill_pill(g: Gfx, pill: pygame.Rect, progress: float, label: str):
    """A pill that fills left to right with its label on it, dark where the fill has reached."""
    px = round(pill.h / 2.4)
    r = pill.h // 2
    g.rect(P.FIELD, pill, radius=r)
    fill = pygame.Rect(pill.x, pill.y, round(pill.w * progress), pill.h)
    if fill.w:
        g.rect(P.PRIMARY, (pill.x, pill.y, max(fill.w, pill.h), pill.h), radius=r)
    g.rect(P.LINE, pill, width=1, radius=r)
    clip = g.surface.get_clip()
    for ink, area in ((P.TEXT, pill), (P.BG, fill.clip(clip))):
        g.surface.set_clip(area.clip(clip))
        draw_marked(g, label, px, pill.centerx, pill.centery, ink)
    g.surface.set_clip(clip)


def is_char(action, ch: str | None = None) -> bool:
    return isinstance(action, CharacterAction) and (ch is None or action.char.lower() == ch)


def is_control(action, name: str, down: bool = True) -> bool:
    return isinstance(action, ControlAction) and action.action == name and action.is_down == down


async def sleep(seconds: float):
    await asyncio.sleep(seconds)
