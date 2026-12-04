"""Panels that borrow the bottom of the viewport: the code line, the loop
station, and the Time Travel bar. Plus the echo that writes code for what a
kid does by hand.
"""

import colorsys
import math
import random
import re
import time
from datetime import date
from functools import cache

import pygame

from . import i18n
from . import palette as P
from .code_runner import _COMMAND_VOCAB, _MODE_WORDS, _TURN_VOCAB, MusicCodeRunner
from .content import get_content
from .keyboard import CharacterAction, ControlAction, NavigationAction
from .loop_station import LOOPING, RECORDING
from .music_constants import GRID_KEYS
from .palette import get_key_color
from .timeline import SESSION_GAP_S
from . import color_wheel
from .gfx import rgb
from .ui import (AUTO, BACK, CODE_KEYS, DOWN, KEEP, LEFT, LOOP, RIGHT, STOP, TURN, UP, TextField, draw_bar, draw_key, draw_key_hint, draw_marked, key_hint_width, key_lip,
                 keycap_size, marked_width)

ROOM_KEYWORDS = {
    'music': ['choose', 'select', 'use', 'play', 'instrument', 'fast', 'slow', 'pause', 'rest', 'letters', 'notes', 'music', 'repeat', 'key',
              'names', 'sounds',
              'marimba', 'accordion', 'ukulele', 'uke', 'glockenspiel', 'piano', 'electric', 'synth',
              'sound', 'bright', 'long', 'wobble'],
    'art': ['left', 'right', 'up', 'down', 'forward', 'go', 'move', 'walk', 'step', 'turn', 'color',
            'paint', 'write', 'lift', 'brush', 'pen', 'penup', 'pendown', 'repeat', 'colors', 'wheel'],
    'blocks': ['left', 'right', 'up', 'down', 'back', 'front', 'forward', 'go', 'repeat', 'color', 'colors', 'wheel'],
}
# Enter on a line ending in one of these opens the color wheel, which writes the color picked in its place.
WHEEL_WORDS = ('color', 'colors', 'wheel')


def _keys(notes: str) -> list:
    """Music's picture: the four rows of the grid, the tune's keys lit."""
    return ["".join(k.lower() if k.lower() in notes else "-" for k in row) for row in GRID_KEYS]


FOOTER_EM = 3.9   # the strip under Music's grid: its key hints, or the loop panel in their place

# Finished programs to pick with ↓, each with a picture of what it makes:
# rows of cells, '#' in the recipe's color, a letter in that key's color, '-' an unlit key.
RECIPES = {
    'art': [
        ("asdfghjkl", "", ["asdfghjkl"]),
        ("red repeat 4 forward 6 turn", "#ED1C24", ["#######", "#.....#", "#.....#", "#.....#", "#.....#", "#.....#", "#######"]),
        ("blue repeat 4 right 2 down 2", "#1F75FE", ["###......", "..#......", "..###....", "....#....", "....###..", "......#..", "......###", "........#"]),
        ("green repeat 3 up 3 right 2 down 3 right 2", "#48D370", ["###.###.###.", "#.#.#.#.#.#.", "#.#.#.#.#.#.", "#.###.###.##"]),
    ],
    'music': [
        ("asdfghjkl", "", _keys("asdfghjkl")),
        ("fast qwertyuiop", "", _keys("qwertyuiop")),
        ("repeat 3 asdf", "", _keys("asdf")),
        ("choose ukulele zxcvbnm", "", _keys("zxcvbnm")),
    ],
    'blocks': [
        ("red up 5", "#ED1C24", ["#", "#", "#", "#", "#"]),
        ("blue right 6", "#1F75FE", ["######"]),
        ("green repeat 4 right 1 up 1", "#48D370", ["...##", "..##.", ".##..", "##..."]),
        ("right hello", "", ["hello"]),
    ],
}
# The side column: words to use, a section at a time, each an example and a
# few words on what it does. COLORS lists the color words in their colors,
# ALL_COLORS every one of the extras too.
COLORS, ALL_COLORS = "colors", "all colors"
_GLOSS_FACE = "sans-italic"
GUIDE = {
    'art': [
        ("Colors", [(COLORS, "")]),
        ("Draw", [("right 5", RIGHT), ("up 3 blue", f"{UP} in blue")]),
        ("Move", [("move right 3", "no paint")]),
        ("Turn", [("turn", TURN), ("forward 6", "where it points")]),
        ("Again", [("repeat 4 right 2 up 2", "")]),
        ("Letters", [("write hi", "")]),
    ],
    'music': [
        ("Notes", [("asdf", "play those keys"), ("notes ccggaag", "notes by name"), ("1234", "drums")]),
        ("Speed", [("fast asdf", "quick"), ("fast asdf slow jkl", "")]),
        ("Sound", [("choose ukulele", "or marimba, accordion, glockenspiel")]),
        ("Key", [("key g", "same keys, new notes")]),
        ("Again", [("repeat 3 asdf", "three times")]),
        ("Letters", [("letters cat", "say the letters"), ("choose sounds", "a says ah"), ("music", "back to notes")]),
    ],
    'blocks': [
        ("Colors", [(COLORS, "")]),
        ("Build", [("right 5", f"a row {RIGHT}"), ("up 4 blue", f"a blue tower {UP}"), ("back 3", "away from you"), ("front 3", "toward you")]),
        ("Move", [("move right 3", "over, no blocks")]),
        ("Letters", [("right hi", "a block per letter")]),
        ("Again", [("repeat 4 right 1 up 1", "stairs")]),
    ],
}
# What the side column shows instead while the code holds one of a topic's
# words: (words, heading, rows). COLORS stands for any color word.
_COLOR_TOPIC = ("Colors", [(ALL_COLORS, ""), ("color mint", "switch colors"), ("dark blue", "or light, bright, pale, neon"),
                           ("red up 3 blue right 2", "a new color as you go")])
_AGAIN_ROWS = [("repeat 3 right 2, up 1", "both, each time"), ("repeat right 1", "with no number: twice")]
TOPICS = {
    'art': [
        ("right left up down", "Draw", [("right 5", f"{RIGHT} five steps"), ("left 5", f"{LEFT} five steps"), ("up 3", f"{UP} three steps"),
                                        ("down 3", f"{DOWN} three steps"), ("right", "one step"), ("up 3 blue", f"{UP} in blue"),
                                        ("red right 5 blue down 3", "keep going"),
                                        ("red right 5, blue down 3", "commas and ; work too")]),
        ("move jump", "Move", [("move right 3", "no paint"), ("move right 3 up 2", "both, no paint"), ("move right 3, up 2", "then paint"),
                               ("move right 3 red up 2", "a color paints again"), ("move right 3 hi", "letters paint anyway"),
                               ("jump right 3", "same as move")]),
        ("turn spin rotate face forward go walk step back backward around", "Turn and go",
         [("forward 6", "the way it points"), ("turn left", ""), ("turn right", ""), ("turn around", ""), ("turn", "a turn to the right"),
          ("face up", "point up"), ("back 3", "go backwards"), ("go 4", "same as forward")]),
        ("brush pen lift penup pendown", "Brush", [("brush up", "move without painting"), ("brush down", "paint again"),
                                                   ("lift", "brush up, or down again"), ("right 2 brush up right 3", "leaves a gap"),
                                                   ("brush up right 3 hi", "letters paint anyway")]),
        ("repeat", "Again", [("repeat 4 forward 6 turn", "a square")] + _AGAIN_ROWS),
        ("paint draw write type letters", "Letters", [("asdf", "a color per key"), ("paint hi", "the same"), ("write hi", "real letters"),
                                                      ("write", "keep typing letters"), ("paint", "back to colors")]),
        (COLORS, *_COLOR_TOPIC),
    ],
    'music': [
        ("choose select use instrument play marimba ukulele uke accordion glockenspiel", "Sound",
         [("choose marimba", ""), ("choose ukulele", ""), ("choose accordion", ""), ("choose glockenspiel", ""),
          ("play uke", "same as choose"), ("choose ukulele zxcv", "then play"),
          ("choose sounds", "letters say ah"), ("choose names", "letters say ay")]),
        ("fast slow", "Speed", [("fast asdf", "quick"), ("slow asdf", "slow"), ("fast 1234", "quick drums"),
                                ("fast asdf slow jkl", "quick, then slow"),
                                ("fast asdf, slow jkl", "commas and ; work too")]),
        ("pause rest", "Quiet", [("asdf pause jkl", "a quiet beat"), ("asdf rest jkl", "same as pause"),
                                 ("a pause pause a", "two quiet beats"), ("slow a pause a", "a long quiet beat")]),
        ("sound bright long wobble synth", "Synth", [("choose synth", "make your own sound"), ("sound 2 asdf", "1, 2 or 3"),
                                                     ("bright 5", "1 to 5"), ("long 5", "rings longer, 1 to 5"),
                                                     ("wobble 4", "1 to 4"), ("wobble", "one step more")]),
        ("key", "Key", [("key c", "where you start"), ("key g", "brighter"), ("key d", "brighter still"),
                        ("key f", "warmer"), ("key b flat", "warmer still")]),
        ("repeat", "Again", [("repeat 3 asdf", "three times"), ("repeat 2 asdf, jkl", "both, each time"), ("repeat asdf", "with no number: twice")]),
        ("notes", "Note names", [("notes ccggaag", "notes by name"), ("notes fast cdefg", "quick, by name"),
                            ("notes c choose uke c", "names to the end of the line"), ("asdf", "keys, as always")]),
        ("letters music names sounds", "Letters", [("letters", "keys say letters"), ("letters cat", "says c a t"),
                                                   ("choose sounds cat", "a says ah"), ("choose names cat", "a says ay"),
                                                   ("music", "keys play notes again")]),
    ],
    'blocks': [
        ("right left up down back front forward go", "Build",
         [("right 5", f"a row {RIGHT}"), ("left 5", f"a row {LEFT}"), ("up 4", f"a tower {UP}"), ("down 2", f"{DOWN} again"),
          ("back 3", "away from you"), ("front 3", "toward you"), ("forward 3", "keep going that way"), ("up 4 blue", "a blue tower"),
          ("red up 3 blue right 2", "keep building"), ("red up 3, blue right 2", "commas and ; work too")]),
        ("move jump", "Move", [("move right 3", "over, no blocks"), ("move up 2", "higher, no blocks"), ("move right 3 up 4", "both, no blocks"),
                               ("move right 3, up 4", "then a tower"), ("move right 3 red up 4", "a color builds again"),
                               ("jump right 3", "same as move")]),
        ("repeat", "Again", [("repeat 4 right 1 up 1", "stairs")] + _AGAIN_ROWS),
        (COLORS, "Colors", [(ALL_COLORS, ""), ("red up 5", "a red tower"), ("dark blue", "or light, bright, pale, neon"),
                            ("red up 3 blue right 2", "a new color as you go")]),
    ],
}
_TAKES_A_WAY = {"turn", "face", "brush", "pen", "move", "jump"}
# An example led by one of these sets the mode itself.
_SWITCHES = {'art': set(_MODE_WORDS), 'music': set(MusicCodeRunner._KEYWORD_VOCAB) - {'fast', 'slow'} | {'key'}}
_ART_WORDS = set(_COMMAND_VOCAB + _TURN_VOCAB)


def _is_color_word(word: str) -> bool:
    from .color_mixing import COLOR_ADJECTIVES
    return word in COLOR_ADJECTIVES or bool(get_content().exact_color(word))


def presses_keys(room: str, code: str) -> bool:
    """Whether an example's letters are keys, which paint or play only in the room's first mode."""
    words = re.sub(f"[{re.escape(SEPARATORS)}]", " ", code.lower()).split()
    if code in (COLORS, ALL_COLORS) or not words or room not in _SWITCHES or words[0] in _SWITCHES[room]:
        return False
    return room == 'music' or any(w.isalpha() and w not in _ART_WORDS and not _is_color_word(w) for w in words)


def guide_topic(room: str, text: str):
    """(heading, rows, word) for the last word in `text` that has a topic, else None.
    The way after turn, face or brush belongs to that word: "brush up" is Brush."""
    words = text.lower().split()
    for i, word in reversed(list(enumerate(words))):
        if i and words[i - 1] in _TAKES_A_WAY:
            continue
        is_color = _is_color_word(word)
        for triggers, heading, rows in TOPICS[room]:
            if word in triggers.split() or (is_color and triggers == COLORS):
                return heading, rows, word
    return None


def color_spans(text: str) -> list:
    """(start, end, hex) for each color word in `text`, taking in its light, dark or bright words."""
    from .color_mixing import COLOR_ADJECTIVES
    content, spans, adjs = get_content(), [], []
    for m in re.finditer(r"[^\W\d_]+|\S", text):
        word = m.group().lower()
        if word in COLOR_ADJECTIVES:
            adjs.append(m)
            continue
        if hex_color := content.exact_color(word):
            mod = adjs and content.get_modified_color(" ".join(a.group() for a in adjs + [m]))
            spans.append(((adjs or [m])[0].start(), m.end(), mod[0] if mod else hex_color))
        adjs = []
    return spans


HUES = ['red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink', 'brown']
# A few of these show under the plain hues, different ones each time code opens.
MORE_COLORS = ['periwinkle', 'mint', 'gold', 'coral', 'sky', 'lime', 'turquoise', 'lavender', 'peach',
               'bubblegum', 'lemon', 'tangerine', 'silver', 'orchid', 'lilac', 'ruby', 'emerald', 'aqua']
SEPARATORS = ",.;|"           # they split a code line, so an echo leaves them out
ECHO_MAX = 40
ECHO_STALE_S = 30.0       # older than this, code opens empty instead of holding the echo
TYPE_IN_S = 0.5           # how long the echoed line takes to type itself in
_INSTRUMENT_NAMES = ['marimba', 'accordion', 'ukulele', 'uke', 'glockenspiel', 'piano']
_VOICE_NAMES = ['names', 'sounds']   # what choose picks in Letters
_INSTRUMENT_PREFIX = re.compile(r'.*\b(?:choose|select|use|play|instrument)\s+\S*$', re.IGNORECASE)
_DEFAULT_COLORS = ['red', 'green', 'blue', 'yellow', 'purple']
_MAX_CONTEXT_RESULTS = 7
ICON_STAR = "\U000F04CE"  # nf-md-star
ICON_TIME_TRAVEL = "\U000F02DA"  # nf-md-history
ICON_REWIND = "\U000F045F"  # nf-md-rewind
ICON_FAST_FORWARD = "\U000F0211"  # nf-md-fast_forward
MAX_STRETCHES = 7
ARROW_KEY_VH = 2.1         # the arrow keys at the ends of Time Travel's track
SCRUB_HOLD_S = 0.35       # an arrow held this long in Time Travel starts stepping on its own,
SCRUB_STEPS_S = 8.0       # this many steps a second: quick enough to watch a picture undraw, slow enough to stop on one
SCRUB_REST_S = 0.7        # with Shift, a held arrow rests this long on its first landmark,
SCRUB_REST_SHRINK = 0.85  # this much shorter on each one after,
SCRUB_REST_MIN_S = 0.35   # down to this: long enough to see each picture


def keyword_autocomplete(room: str, letters=lambda: False):
    """`letters` says whether Music is in Letters, where choose picks names or sounds, not an instrument."""
    keywords = set(ROOM_KEYWORDS[room])
    color_aware, instrument_aware = room == 'art', room == 'music'

    def fn(last_word: str, full_text: str = "") -> list:
        if color_aware and re.match(r'.*\bcolor\s+\S*$', full_text, re.IGNORECASE):
            content = get_content()
            if content.get_color(last_word):
                return [(last_word, content.get_color(last_word), "")]
            if not last_word:
                return [(w, content.get_color(w) or "", "") for w in _DEFAULT_COLORS]
            colors = [(w, c or "", "") for w, c, _e in content.search_words(last_word) if c]
            if not colors and len(last_word) == 1:
                colors = sorted((n, h, "") for n, h in content.colors.items() if n.startswith(last_word))
            return colors[:_MAX_CONTEXT_RESULTS]
        if instrument_aware and _INSTRUMENT_PREFIX.match(full_text):
            names = _VOICE_NAMES if letters() else _INSTRUMENT_NAMES
            if last_word in names:
                return [(last_word, "", "")]
            return [(n, "", "") for n in sorted(n for n in names if n.startswith(last_word))[:_MAX_CONTEXT_RESULTS]]
        if last_word in keywords:
            return [(last_word, "", "")]
        return [(kw, "", "") for kw in sorted(kw for kw in keywords if kw.startswith(last_word))[:_MAX_CONTEXT_RESULTS]]
    return fn


@cache
def _named_colors(every: bool = False) -> dict:
    """name -> (hex, hls): the plain words echo writes, or with `every`, each named color too."""
    content = get_content()
    names = {n: content.get_color(n) for n in HUES + ['black', 'white', 'gray']}
    for adj in ("light", "dark"):
        names.update({f"{adj} {n}": m[0] for n in HUES if (m := content.get_modified_color(f"{adj} {n}"))})
    if every:
        names.update({n: h for n, h in content.colors.items() if n not in names})
    return {n: (h, _hls(h)) for n, h in names.items() if h}


def _hls(hex_color: str) -> tuple:
    return colorsys.rgb_to_hls(*(v / 255 for v in rgb(hex_color)[:3]))


def color_name(hex_color: str, every: bool = False) -> str:
    """The color word nearest a brush color, so code can say it. Hue counts
    most, but only as far as both colors have any. Ties go to plain words."""
    h, l, s = _hls(hex_color)
    names = _named_colors(every)

    def far(n):
        h2, l2, s2 = names[n][1]
        dh = min(abs(h - h2), 1 - abs(h - h2)) * min(s, s2)
        return (3 * dh) ** 2 + (l - l2) ** 2 + (0.5 * (s - s2)) ** 2
    return min(names, key=far)


class Echo:
    """Writes the code for what a kid just did by hand, a stroke at a time:
    `red right 5 down 2`, `right hello`, `qwerty`. The newest stroke waits in
    the line when code opens; it joins the room's code only once it runs.
    `pause` (seconds) ends a stroke on its own, for Music, where notes have
    no other edge."""

    def __init__(self, pause: float | None = None):
        self.pause = pause
        self.parts: list = []        # [word, tail]: tail a count, letters, or None for a lone word
        self.fresh = ""
        self._color = None
        self._at = 0.0

    def color(self, hex_color: str):
        self._touch()
        name = color_name(hex_color)
        if name != self._color:
            self._color = name
            self.parts.append([name, None])

    def step(self, way: str):
        """One block or cell laid going `way`."""
        self._touch()
        if self.parts and self.parts[-1][0] == way and isinstance(self.parts[-1][1], int):
            self.parts[-1][1] += 1
        else:
            self.parts.append([way, 1])

    def letter(self, way: str, ch: str):
        """A typed letter going `way`; '' for a bare run of letters (notes)."""
        self._touch()
        if ch in SEPARATORS:
            return
        if self.parts and self.parts[-1][0] == way and isinstance(self.parts[-1][1], str):
            self.parts[-1][1] += ch
        else:
            self.parts.append([way, ch])

    def word(self, text: str):
        self._touch()
        self.parts.append([text, None])

    def _touch(self):
        now = time.monotonic()
        if (self.pause and now - self._at > self.pause) or len(self.line()) > ECHO_MAX:
            self.flush()
        self._at = now

    def line(self) -> str:
        return " ".join(" ".join(str(p) for p in part if p not in (None, "")) for part in self.parts).strip()

    def flush(self):
        line, self.parts, self._color = self.line(), [], None
        if line:
            self.fresh = line

    def take(self) -> str:
        """The newest stroke, once: what the code line opens holding, unless it's stale."""
        self.flush()
        line, self.fresh = self.fresh, ""
        return line if time.monotonic() - self._at < ECHO_STALE_S else ""

    def reset(self):
        self.parts, self.fresh, self._color = [], "", None


class CodePanel:
    """The 'Code →' line with autocomplete and recall, over a row of recipe
    cards that ↓ steps into, with a Close button left of them. It opens holding
    the code for the newest thing done by hand, if any, typing it in selected
    so the first key a kid presses starts fresh."""

    kind = "code"
    CLOSE = -1   # self.card on the Close button

    def __init__(self, app, room: str, prefill: str = ""):
        self.app = app
        self.room = room
        keywords = set(ROOM_KEYWORDS[room])
        def in_letters():
            return getattr(app.rooms[room], "letters_mode", False)
        self.field = TextField(keyword_autocomplete(room, in_letters), validator=lambda w: w.lower() in keywords, context_autocomplete=True,
                               tints=color_spans if room != 'music' else None)
        self.field.remember(prefill)
        self.note = (prefill, "You just did this!  {Enter} again")
        self._typed = 0
        self._typer = app.timers.every(TYPE_IN_S / max(1, len(prefill)), self._type_in) if prefill else None
        self.recipes = RECIPES[room]
        self.card = None   # index of the picked recipe card while ↓ is in the cards
        self._back = 0     # how far up the room's code lines ↑ has stepped
        self.colors = _colors_markup(random.sample(MORE_COLORS, 2))
        self.all_colors = _colors_markup(MORE_COLORS)

    def _layout(self, g) -> tuple:
        """(margin, input px, box height, sub px, sub row height, gap, cards height),
        sized to the viewport like the rooms are. The sub row fits a keycap, not
        just a text line, so a lit Tab never crowds the box or the cards."""
        px, sub_px = g.em(1.2), g.em(0.85)
        return g.em(0.6), px, round(px * 1.9), sub_px, keycap_size(g, "X", sub_px)[1], g.em(0.45), g.em(4.2)

    def side_width(self, g) -> int:
        return g.em(16)

    def height(self, g) -> int:
        m, _, box_h, _, sub_h, gap, cards_h = self._layout(g)
        return 2 * m + box_h + gap + sub_h + gap + cards_h

    async def handle(self, action):
        """Returns 'tab_fallthrough' when Tab had nothing to accept, 'close' on `exit`."""
        f = self.field
        if self._typer:
            self._typed = len(self.note[0]) - 1
            self._type_in()
        if isinstance(action, NavigationAction):
            if self.card is not None:
                self._pick(action.direction)
            elif action.direction in ("left", "right"):
                f.jump(1 if action.direction == "right" else -1)
            elif action.direction == "down" and not self._back and self.recipes:
                self._choose(0)
            else:
                self._recall(1 if action.direction == "up" else -1)
            return None
        closing, from_card, self.card = self.card == self.CLOSE, self.card is not None, None
        if isinstance(action, ControlAction):
            if not action.is_down:
                return None
            if action.action == "tab":
                return None if f.accept_autocomplete() else "tab_fallthrough"
            if action.action == "enter":
                if action.is_repeat:
                    return None
                if closing:
                    return "close"
                text = f.value.strip()
                if not text:
                    f.set(f.last_command)
                    return None
                if self._open_wheel(text):
                    return None
                f.clear()
                f.remember(text)
                self._back = 0
                if text.lower() == "exit":
                    return "close"
                self.app.run_code(self.room, [text])
                if from_card:
                    f.set(text)     # a recipe stays in the line, to change a number and run again
                    self.note = (text, f"{LEFT} {RIGHT} pick a word to change")
            elif action.action == "backspace":
                f.backspace()
            elif action.action == "space" and not action.is_repeat:
                f.insert(" ")
            elif action.action == "escape" and not action.is_repeat:
                f.clear()
            return None
        if isinstance(action, CharacterAction) and not action.is_repeat:
            f.insert(action.char)
        return None

    def _type_in(self):
        self._typed += 1
        self.field.set(self.note[0][:self._typed])
        self.field.selected = (0, self._typed)
        if self._typed >= len(self.note[0]):
            self._typer.stop()
            self._typer = None
        self.app.invalidate()

    def _open_wheel(self, text: str) -> bool:
        *head, last = text.split()
        if last.lower() not in WHEEL_WORDS:
            return False
        return color_wheel.open_on(self.app.room, on_close=lambda kept: self._took_color(text, head, kept))

    def _took_color(self, text: str, head: list, kept):
        """The wheel's color goes in as the nearest color word, and the brush takes
        that word's color so running the line paints what the wheel showed."""
        if kept is None:
            self.field.set(text)
            return
        if kept != AUTO:
            name = color_name(kept, every=True)
            self.app.room.set_brush_color(_named_colors(True)[name][0])
            head = [*head, name]
        self.field.set(" ".join(head) + " " if head else "")

    def _choose(self, i: int):
        self.card = i
        self.field.set(self._shown(self.recipes[i][0]))

    def _shown(self, code: str) -> str:
        """An example as it would run from here: led by the word that puts keys back, when its letters need that."""
        word = self.app.rooms[self.room].keys_word
        return f"{word} {code}" if word and presses_keys(self.room, code) else code

    def _pick(self, direction: str):
        """In the cards: ← → pick one or Close, ↑ goes back to the line with it."""
        if direction == "up":
            self.card = None
        elif direction in ("left", "right"):
            i = max(self.CLOSE, min(len(self.recipes) - 1, self.card + (1 if direction == "right" else -1)))
            if i == self.CLOSE:
                self.card = i
            else:
                self._choose(i)

    def _recall(self, step: int):
        """↑/↓ through the code typed in this room, which a save or Time Travel brings back with it."""
        lines = self.app.code_lines(self.room)
        self._back = max(0, min(len(lines), self._back + step))
        self.field.set(lines[-self._back] if self._back else "")

    def placeholder(self) -> str:
        if self.app.code_lines(self.room):
            return f"Type code, {UP} your code, {DOWN} try one"
        return f"Type code, or press {DOWN} to try one"

    def _sub(self) -> str | None:
        """The key hint under the line when the cards or a note own it, else None."""
        if self.card is not None:
            enter = "{Enter} close" if self.card == self.CLOSE else "{Enter} run it"
            return f"{i18n.translate(enter)}   {{{LEFT}}}{{{RIGHT}}} {i18n.translate('pick')}   {{{UP}}} {i18n.translate('back')}"
        v = self.field.value
        if v and self.note[0].startswith(v) and self.field.selected in (None, (0, len(v))):
            return self.note[1]
        if self.field.selected:
            return "Type to change it, then {Enter}"
        return None

    def draw(self, g, rect):
        m, px, box_h, sub_px, sub_h, gap, cards_h = self._layout(g)
        x, w = rect.x + g.em(0.8), rect.w - g.em(1.6)
        box = self.field.draw_boxed(g, x, rect.y + m, w, px, "Code", self.placeholder())
        y = box.bottom + gap
        sub = self._sub()
        text_y = y + (sub_h - g.line_height(sub_px, "mono")) // 2
        self.field.draw_sub(g, box.x + round(px * 0.55), text_y, sub_px, hint=sub and ("", sub))
        y += sub_h + gap
        self._draw_cards(g, pygame.Rect(box.x, y, x + w - box.x, cards_h))
        self._draw_close_hint(g, pygame.Rect(x, y, box.x - x - g.em(0.4), cards_h))

    def _draw_close_hint(self, g, rect):
        """Under the label, beside the cards: a Close button the arrows reach, with the Esc menu's keys under it."""
        picked = self.card == self.CLOSE
        g.rect(P.FIELD, rect, radius=g.em(0.4))
        g.rect(P.ACCENT if picked else P.LINE, rect, width=3 if picked else 1, radius=g.em(0.4))
        px, key_px = g.em(0.78), g.em(0.6)
        key_px = min(key_px, key_px * (rect.w - g.em(1.1)) // key_hint_width(g, CODE_KEYS, key_px))
        ink = P.TEXT if picked else P.MUTED
        g.draw_text("Close", px, rect.centerx, rect.centery - g.em(0.5), "mono-bold", ink, anchor="center")
        draw_key_hint(g, CODE_KEYS, key_px, rect.centerx, rect.centery + g.em(0.55), color=P.MUTED, anchor="center")

    def _draw_cards(self, g, area):
        n = len(self.recipes)
        if not n:
            return
        gap = g.em(0.6)
        cw = (area.w - (n - 1) * gap) // n
        for i, (code, color, rows) in enumerate(self.recipes):
            code = self._shown(code)
            card = pygame.Rect(area.x + i * (cw + gap), area.y, cw, area.h)
            picked = i == self.card
            g.rect(P.FIELD, card, radius=g.em(0.4))
            g.rect(P.ACCENT if picked else P.LINE, card, width=3 if picked else 1, radius=g.em(0.4))
            pad, px = g.em(0.55), g.em(0.78)
            side = card.h - 2 * pad
            wide = min(cw * 2 // 5, side * max(map(len, rows)) // len(rows))
            pic = pygame.Rect(card.x + pad, card.y + pad, max(side, wide), side)
            draw_picture(g, rows, color, pic)
            tx = pic.right + pad
            text_h = g.markup_size(code, px, "mono", card.right - pad - tx)[1]
            g.draw_markup(code, px, tx, card.centery - text_h // 2, "mono", P.TEXT if picked else P.MUTED, card.right - pad - tx)

    def draw_side(self, g, rect):
        """The word guide, top down until it runs out of room: all about the
        last code word typed, else a bit of everything. Each example is boxed
        like the code line, so it reads as something to type; its note sits
        beside it, or under it when it won't fit. Sections the overview has no
        room for end it as words to type, since typing one shows its section."""
        g.rect(P.LINE, (rect.x, rect.y + g.em(0.9), 1, rect.h - g.em(1.8)))
        topic = guide_topic(self.room, self.field.value)
        x, w = rect.x + g.em(0.95), rect.w - g.em(1.7)
        head_px, px = g.em(0.9), g.em(0.82)
        more_h = 0 if topic else g.line_height(head_px, "mono-heavy") + g.em(0.35) + _example_height(g, "key", "", px, w)
        bottom = rect.bottom - g.em(0.45) - more_h
        y = rect.y + g.em(0.9)
        word = topic[2] if topic else None
        sections = [topic[:2]] if topic else GUIDE[self.room]
        for i, (heading, rows) in enumerate(sections):
            code, gloss = self._shown(rows[0][0]), rows[0][1]
            first_h = g.line_height(px, "mono") if code in (COLORS, ALL_COLORS) else _example_height(g, code, gloss, px, w)
            if y + g.line_height(head_px, "mono-heavy") + g.em(0.35) + first_h > bottom:
                if not topic:
                    _draw_more(g, [_topic_word(h, r) for h, r in sections[i:]], head_px, px, x, y, w)
                break
            y += g.draw_text(heading, head_px, x, y, "mono-heavy", P.ACCENT).h + g.em(0.35)
            for code, gloss in rows:
                code = self._shown(code)
                if code in (COLORS, ALL_COLORS):
                    h = g.draw_markup(self.colors if code == COLORS else self.all_colors, px, x, y, "mono", P.TEXT, w, dim_to=P.SURFACE)
                elif y + (h := _example_height(g, code, gloss, px, w)) > bottom:
                    break
                else:
                    _draw_example(g, code, gloss, px, x, y, w, word)
                y += h + g.em(0.12)
            y += g.em(0.6)


def _topic_word(heading: str, rows: list) -> str:
    """The word that brings up a guide section: its first example's first word, a color for Colors."""
    code = rows[0][0]
    return "red" if code in (COLORS, ALL_COLORS) else code.split()[0]


def _draw_more(g, words: list, head_px: int, px: int, x: int, y: int, w: int):
    """'Type for more' and the words, boxed like examples, in a row."""
    y += g.draw_text("Type for more", head_px, x, y, "mono-heavy", P.MUTED).h + g.em(0.35)
    for word in words:
        chip = _example_layout(g, word, "", px, w)[0]
        if x + chip[0] > x + w:
            break
        _draw_example(g, word, "", px, x, y, w)
        x += chip[0] + g.em(0.4)


def _example_layout(g, code: str, gloss: str, px: int, w: int) -> tuple:
    """(chip size, gloss px, gloss beside the chip?) for one guide example."""
    tw, th = g.measure(code, px, "mono")
    chip = (tw + round(px * 0.8), th + round(px * 0.1))
    gpx = px
    beside = not gloss or chip[0] + g.em(0.5) + g.markup_size(gloss, gpx, _GLOSS_FACE)[0] <= w
    return chip, gpx, beside


def _example_height(g, code, gloss, px, w) -> int:
    chip, gpx, beside = _example_layout(g, code, gloss, px, w)
    return chip[1] if beside else chip[1] + g.em(0.1) + g.markup_size(gloss, gpx, _GLOSS_FACE, w)[1]


def _draw_example(g, code, gloss, px, x, y, w, word=None):
    """`word`, the one being typed, is lit wherever the example uses it."""
    chip, gpx, beside = _example_layout(g, code, gloss, px, w)
    box = pygame.Rect((x, y), chip)
    words = code.split(" ")
    lit = word in words
    g.rect(P.FIELD, box, radius=g.em(0.25))
    g.rect(P.ACCENT if lit else P.HAIR, box, width=2 if lit else 1, radius=g.em(0.25))
    markup = " ".join(f"[bold {P.ACCENT}]{c}[/]" if c == word else c for c in words)
    tw, th = g.markup_size(markup, px, "mono")
    g.draw_markup(markup, px, box.centerx - tw // 2, box.centery - th // 2, "mono", P.TEXT)
    if gloss:
        gx, gy = (box.right + g.em(0.5), box.centery - g.line_height(gpx, _GLOSS_FACE) // 2) if beside else (x + g.em(0.2), box.bottom + g.em(0.1))
        g.draw_markup(gloss, gpx, gx, gy, _GLOSS_FACE, P.MUTED, x + w - gx)


def _colors_markup(more: list) -> str:
    """The plain hues, then `more` and a light one, each in its own color."""
    content = get_content()
    hues = [f"[{content.get_color(n)}]{n}[/]" for n in HUES + ['white'] + more if n != 'brown']
    light = f"[{content.get_modified_color('light blue')[0]}]light blue[/]"
    return " ".join(hues + [light, "[dim]...[/]"])


def draw_picture(g, rows: list, color: str, rect: pygame.Rect):
    """A recipe's picture, centered in `rect`: '#' cells in `color`, '-' a quiet key, letters in their key colors."""
    cell = max(1, min(rect.w // max(len(r) for r in rows), rect.h // len(rows)))
    ox = rect.x + (rect.w - cell * max(len(r) for r in rows)) // 2
    oy = rect.y + (rect.h - cell * len(rows)) // 2
    for j, row in enumerate(rows):
        for i, ch in enumerate(row):
            if ch != ".":
                g.rect({"#": color, "-": P.SURFACE}.get(ch) or get_key_color(ch), (ox + i * cell, oy + j * cell, cell, cell))


def draw_status_row(g, rect, label: str, color, keys: str, frac: float, count: str = ""):
    """One row in the footer Music already keeps under its grid, so the keys
    never shrink: a status pill, the time bar, then the keys that matter."""
    px, pad, gap = g.em(0.92), g.em(1.6), g.em(1.4)
    cy = rect.bottom - g.em(1.4) - g.line_height(px, "mono") // 2
    pill = pygame.Rect(0, 0, marked_width(g, label, px) + round(px * 1.6), g.line_height(px, "mono") + round(px * 0.7))
    pill.midleft = (rect.x + pad, cy)
    g.rect(color, pill, radius=pill.h // 2)
    draw_marked(g, label, px, pill.centerx, pill.centery, P.ON_PRIMARY)
    right = draw_key_hint(g, keys, px, rect.right - pad, cy, color=P.MUTED, anchor="midright").x - gap
    if count:
        right = g.draw_text(count, px, right, cy, "mono-bold", color, anchor="midright").x - g.em(0.8)
    bar_h = g.em(0.55)
    draw_bar(g, pill.right + gap, cy - bar_h // 2, max(0, right - pill.right - gap), bar_h, frac, color, P.FIELD, bar_h // 2)


class LoopPanel:
    kind = "loop"

    def __init__(self, app, loop):
        self.app = app
        self.loop = loop

    def height(self, g) -> int:
        return g.em(FOOTER_EM)

    def draw(self, g, rect):
        if self.loop.state == RECORDING:
            left = self.loop.recording_left()
            draw_status_row(g, rect, "● Recording", P.DANGER, f"{{Space}} {LOOP}   {{Esc}} {STOP}",
                            1 - left / self.loop.loop_duration, f"{math.ceil(left)}s")
        elif self.loop.state == LOOPING:
            draw_status_row(g, rect, f"{LOOP} Looping", P.PRIMARY, f"{{Esc}} {STOP}",
                            self.loop.loop_progress())


class TimeTravelBar:
    """One track, split into a stretch per day (see `track`). Today's is twice as
    wide, and old days share stretches, so months of history never crowd out
    today; the words say how long ago it really was. A star marks each moment
    the kid saved in the day on show. The track only shows where you are: the
    arrows travel (see PurpleApp._press_time_travel)."""
    kind = "time"
    in_footer = True   # takes the status strip's place, so the room keeps its full size

    def __init__(self, app):
        self.app = app

    def draw(self, g, rect):
        index, times, saved = self.app.time_travel_position()
        if not times:
            return
        runs, older, newer = self.app.time_travel_track()
        pad, cy = g.em(2), rect.y + g.vh(3)
        when = "Now" if not newer else time_ago(times[index], time.time())
        if index in saved:
            when = f"{ICON_STAR}  Saved" + ("" if when == "Now" else f" {when.lower()}")
        self._draw_fast(g, rect.x + pad + self._inset(g), cy)   # over the track, clear of its arrow key
        g.draw_text(when, g.vh(2.6), rect.centerx, cy, "mono-heavy", P.TEXT, anchor="center")
        draw_key_hint(g, f"{{Enter}} {KEEP}    {{Esc}} {BACK}", g.vh(1.8), rect.right - pad, cy, anchor="midright")
        track = pygame.Rect(rect.x + pad, rect.y + g.vh(6.5), rect.w - 2 * pad, g.vh(3))   # its arrow keys clear the row above
        labels = self._draw_track(g, track, runs, older, newer)
        last_left = track.right
        for label, left, right, here in reversed(labels):   # newest first, so Today always fits
            r = g.text(label, g.vh(1.7), "mono").get_rect(midtop=((left + right) // 2, track.bottom + g.vh(0.4)))
            if r.right < last_left - g.em(1) and r.x >= track.x:
                g.draw_text(label, g.vh(1.7), r.x, r.y, "mono-bold" if here else "mono", P.MUTED if here else P.DIM)
                last_left = r.x

    def _draw_fast(self, g, x: int, cy: int):
        """The Shift hint, on the selection plate while the arrows are going fast."""
        hint, px, fast = f"{{Shift}} {ICON_REWIND} fast {ICON_FAST_FORWARD}", g.vh(1.8), self.app.time_travel_fast()
        if fast:
            lip, gap = key_lip(px), round(px * 0.2)   # the plate clears the keycap, lip and all, by `gap` above and below
            plate = pygame.Rect(0, 0, key_hint_width(g, hint, px) + round(px * 1.4), keycap_size(g, "Shift", px)[1] + lip + 2 * gap)
            plate.midleft = (x - round(px * 0.7), cy)
            g.rect(P.PRIMARY, plate, radius=plate.h // 2)
        draw_key_hint(g, hint, px, x, cy, P.ON_PRIMARY if fast else None, on=fast)

    def _inset(self, g) -> int:
        """From the track's edge to where its bar starts, past the arrow key."""
        return keycap_size(g, LEFT, g.vh(ARROW_KEY_VH))[0] + g.em(1.2)

    def _draw_track(self, g, track, runs, older, newer) -> list:
        """The stretches, stars and knob, drawn big and scaled down smooth, with the arrow keys that travel at
        its ends: dim when there is nothing that way, filled while pressed.
        Returns each stretch's (label, left, right, holds the knob) span."""
        k, key_px = 3, g.vh(ARROW_KEY_VH)
        surf = pygame.Surface((track.w * k, track.h * k), pygame.SRCALPHA)
        cy, bar, knob = track.h * k // 2, g.vh(0.9) * k, g.vh(1.25) * k
        inset = self._inset(g) * k
        x0, x1 = inset, track.w * k - inset
        gap = g.em(1.2) * k
        unit = (x1 - x0 - gap * (len(runs) - 1)) / sum(w for _, w, _, _ in runs)
        x, knob_x, days, stars, reached = x0, x0, [], [], False
        for label, w, at, starred in runs:
            span = pygame.Rect(round(x), cy - bar // 2, round(w * unit), bar)
            along = lambda f: span.x + bar // 2 + round((span.w - bar) * f)
            stars += [along(f) for f in starred]
            pygame.draw.rect(surf, rgb(P.FIELD), span, border_radius=bar // 2)
            if at is not None:
                knob_x, reached = along(at), True
            past = (span.w if at == 1 else knob_x - span.x) if at is not None else 0 if reached else span.w
            if past:
                pygame.draw.rect(surf, rgb(P.LINE), (span.x, span.y, max(bar, past), bar), border_radius=bar // 2)
            days.append((label, span.x // k, span.right // k, at is not None))
            x += w * unit + gap
        for sx in stars:
            _star(surf, sx, cy, knob * 1.15, P.ACCENT, P.ON_PRIMARY, k * 2)
        pygame.draw.circle(surf, rgb(P.ON_PRIMARY), (knob_x, cy), knob + k * 2)
        pygame.draw.circle(surf, rgb(P.TEXT), (knob_x, cy), knob)
        g.surface.blit(pygame.transform.smoothscale(surf, track.size), track)
        for name, glyph, x, anchor, on in (("left", LEFT, track.x, "midleft", older), ("right", RIGHT, track.right, "midright", newer)):
            lit = self.app._lit_arrow == name
            draw_key(g, glyph, key_px, x, track.centery, anchor, P.PRIMARY if lit else None, P.ON_PRIMARY if lit else P.TEXT if on else P.DIM)
        return [(label, track.x + left, track.x + right, here) for label, left, right, here in days]


def _star(surf, x, y, r, fill, edge, edge_w):
    """Five points, drawn over a slightly larger copy in edge so it stands off the bar."""
    for color, radius in ((edge, r + edge_w), (fill, r)):
        points = [(x + radius * (1 if j % 2 == 0 else 0.45) * math.sin(j * math.pi / 5),
                   y - radius * (1 if j % 2 == 0 else 0.45) * math.cos(j * math.pi / 5)) for j in range(10)]
        pygame.draw.polygon(surf, rgb(color), points)


def _ago(n: int, unit: str) -> str:
    return f"{n} {unit}{'' if n == 1 else 's'} ago"


def day_label(t, now) -> str:
    if t is None:
        return "Earlier"
    days = (date.fromtimestamp(now) - date.fromtimestamp(t)).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    for limit, unit, size in ((7, "day", 1), (60, "week", 7), (365, "month", 30)):
        if days < limit:
            return _ago(days // size, unit)
    return _ago(days // 365, "year")


def time_ago(t, now) -> str:
    day = day_label(t, now)
    if day != "Today":
        return day
    secs = now - t
    if secs < 60:
        return "Just now"
    return _ago(int(secs // 60), "minute") if secs < 3600 else _ago(int(secs // 3600), "hour")


def sessions(times, now, gap=SESSION_GAP_S) -> list:
    """[begin, end, day label] runs of steps, split at new days and pauses of `gap`."""
    runs = []
    for i, t in enumerate(times):
        label, prev = day_label(t, now), times[i - 1] if i else None
        if runs and runs[-1][2] == label and (t is None or prev is None or t - prev < gap):
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, label])
    return runs


def track(times, index, saved, now, day=None, before=(), after=()) -> list:
    """The stretches the bar draws, oldest first: [label, weight, knob, stars], with the knob (None when it is
    in another stretch) and the stars as 0..1 along the stretch. `times` are the steps of the day on show and
    `day` when its file says that was; `before` and `after` are when the days either side of it were.
    Days that read the same ("3 weeks ago") share a stretch, and the oldest merge into one "Earlier"."""
    own = [[0, len(times), day_label(day, now)]] if day else sessions(times, now, gap=math.inf)
    spans = [(day_label(t, now), None) for t in before] + [(label, (b, e)) for b, e, label in own]
    runs = []
    for label, span in spans + [(day_label(t, now), None) for t in after]:
        if runs and runs[-1][0] == label:
            runs[-1][1].append(span)
        else:
            runs.append([label, [span]])
    while len(runs) > MAX_STRETCHES:
        oldest = runs.pop(0)
        runs[0] = ["Earlier", oldest[1] + runs[0][1]]

    def along(spans, i):
        for n, span in enumerate(spans):
            if span and span[0] <= i < span[1]:
                b, e = span
                return (n + (0.5 if e - b == 1 else (i - b) / (e - b - 1))) / len(spans)
    return [[label, (1 + math.log2(len(spans))) * (2 if label == "Today" else 1), along(spans, index),
             [f for f in (along(spans, i) for i in saved) if f is not None]] for label, spans in runs]


def landmarks(runs, more=(), start=True) -> list:
    """Where a held arrow rests: how each of the sessions `runs` ended, `more`, and (`start`) the very first step."""
    return sorted({*([0] if start else []), *more, *(end - 1 for _, end, _ in runs)})
