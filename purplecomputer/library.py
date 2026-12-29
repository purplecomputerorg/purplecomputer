"""Open (Esc, O): this room's saves, newest first, and in Art the pictures the
family added from Purple Studio. Enter opens one, P prints it, holding
Backspace removes a save. A family room's save is a picture of it, so there
the two are Take Picture and Pictures, and Enter shows one big (PictureView)."""

import time
from typing import NamedTuple

import pygame

from . import palette as P
from . import printing
from .constants import ICON_ROBOT
from .content import get_content
from .keyboard import CharacterAction, ControlAction, NavigationAction
from . import saves
from .saves import fit
from .picture_paint import paint_picture
from .ui import BACK, KEEP, Overlay, draw_bar, draw_key_hint, draw_label, draw_scrim, draw_window

ICON_SAVE = "\U000F0193"  # nf-md-content_save
ICON_OPEN = "\U000F0770"  # nf-md-folder_open
ICON_HOME = "\U000F02DC"  # nf-md-home
ICON_TAKE_PICTURE = "\U000F087C"  # nf-md-image_plus
ICON_PICTURES = "\U000F02F9"  # nf-md-image_multiple
COLS, ROWS_SHOWN = 4, 2
DELETE_HOLD_S = 2.0   # deleting a save can't be undone, so it is the slowest kid hold
FILL_BUDGET_S = 0.03  # drawing new pictures stops for the frame after this, so Open shows at once and fills in
LABEL_CHARS = 14


class Words(NamedTuple):
    """What keeping work is called: built-in rooms reopen a save, a family room keeps a picture."""
    save_icon: str
    save: str
    saved: str
    already: str
    nothing_yet: str
    open_icon: str
    open: str
    none_kept: str


WORK = Words(ICON_SAVE, "Save", "Saved", "Already saved", "Make something first, then save it",
             ICON_OPEN, "Open", "Nothing saved yet.\nSave something from the Esc menu and it shows up here.")
PICTURES = Words(ICON_TAKE_PICTURE, "Take Picture", "Picture taken", "Already have this picture", "Nothing to take a picture of yet",
                 ICON_PICTURES, "Pictures", "No pictures yet.\nTake one from the Esc menu and it shows up here.")


def words(app) -> Words:
    return PICTURES if app.family_room else WORK


class PictureTile:
    """A pack picture as the library sees a save: its Art state is the picture painted on a fresh canvas."""
    room = "art"
    landscape = True
    has_code = False

    def __init__(self, app, picture):
        self.app = app
        self.picture = picture
        self.id = f"picture-{picture.name}"
        self._state = None

    @property
    def state(self) -> dict:
        if self._state is None:
            art = self.app.offscreen("art")
            paint_picture(art, self.picture.ops, self.picture.letters, self.picture.grid)
            self._state = art.timeline_state()
        return self._state

    def when(self) -> str:
        name = self.picture.title
        return f"{ICON_HOME} {name if len(name) <= LABEL_CHARS else name[:LABEL_CHARS - 1] + '…'}"


class Library(Overlay):
    def __init__(self, app):
        super().__init__(app)
        here = app.family_room
        pictures = get_content().pictures if app.active_room == "art" and not here else []
        self.tiles = saves.list_saves(here.saves_room if here else app.active_room) + [PictureTile(app, p) for p in pictures]
        self.selected = 0
        self.top_row = 0
        self._thumbs = app.save_pictures
        self._deadline, self._filling = None, False
        self._deleting = None   # (save, started) while Backspace is held on it
        self._hold_timers: list = []
        self.can_print = printing.status() == printing.READY

    def on_close(self):
        self._stop_delete()

    # ---------------------------------------------------------------- keys
    async def handle(self, action):
        if isinstance(action, NavigationAction):
            step = {"left": -1, "right": 1, "up": -COLS, "down": COLS}[action.direction]
            self._select(self.selected + step)
        elif isinstance(action, ControlAction) and action.action == "backspace":
            if not action.is_down:
                self._stop_delete()
            elif not action.is_repeat and self._removable(self._tile()):
                self._start_delete(self._tile())
        elif isinstance(action, ControlAction) and action.is_down and not action.is_repeat:
            if action.action == "escape":
                self.close()
            elif action.action == "enter" and self.tiles:
                if self.app.family_room:
                    return self.app.push(PictureView(self))
                self.close()
                self.app.open_save(self._tile())
        elif isinstance(action, CharacterAction) and not action.is_repeat and action.char.lower() == "p":
            self._print()

    def _tile(self):
        return self.tiles[self.selected] if self.tiles else None

    @staticmethod
    def _removable(tile) -> bool:
        return isinstance(tile, saves.Save)

    def _select(self, index: int):
        self._stop_delete()
        self.selected = max(0, min(len(self.tiles) - 1, index))
        row = self.selected // COLS
        self.top_row = min(max(self.top_row, row - ROWS_SHOWN + 1), row)
        self.app.invalidate()

    def _print(self):
        why = printing.why_not()
        if why:
            return self.app.notify(why, timeout=4)
        if self.tiles:
            self.close()
            self.app.print_save(self._tile())

    def _start_delete(self, save):
        self._stop_delete()
        self._deleting = (save, time.monotonic())
        self._hold_timers = [self.app.timers.after(DELETE_HOLD_S, self._finish_delete),
                             self.app.timers.every(1 / 30, self.app.invalidate)]

    def _stop_delete(self):
        for t in self._hold_timers:
            t.stop()
        self._hold_timers, self._deleting = [], None
        self.app.invalidate()

    def _finish_delete(self):
        save = self._deleting[0]
        self._stop_delete()
        self.app.delete_save(save)
        self.tiles.remove(save)
        self._select(self.selected)

    def _delete_progress(self, tile) -> float:
        if self._deleting is None or self._deleting[0] is not tile:
            return 0.0
        return min(1.0, (time.monotonic() - self._deleting[1]) / DELETE_HOLD_S)

    # ---------------------------------------------------------------- drawing
    def _thumb(self, tile, w: int, h: int):
        key = (tile.id, w, h)
        if key not in self._thumbs:
            now = time.monotonic()
            self._deadline = self._deadline or now + FILL_BUDGET_S   # the frame's first new picture always draws
            if now > self._deadline:
                self._filling = True
                return None
        return self._thumbs.get_or(key, lambda: self._picture(tile, w, h)) or None

    def _picture(self, tile, w: int, h: int):
        source = self.app.save_artwork(tile, on_screen=True)
        return False if source is None else fit(source, w, h)  # False is cached, None would be redrawn

    def draw(self, g):
        self._deadline, self._filling = None, False
        self._draw(g)
        if self._filling:
            self.app.timers.after(0, self.app.invalidate)   # drawing never invalidates itself (tests/conftest.py)

    def _draw(self, g):
        draw_scrim(g)
        em = g.em
        tw, ih, label_h, gap, pad = em(12.5), em(9.4), em(2.6), em(1.1), em(1.8)
        hint_h = g.line_height(em(0.92), "mono")
        th = ih + label_h
        box = pygame.Rect(0, 0, COLS * tw + (COLS - 1) * gap + 2 * pad, 0)
        box.h = em(3.0) + pad + ROWS_SHOWN * th + (ROWS_SHOWN - 1) * gap + em(1.2) + hint_h + pad
        box.center = (g.w // 2, g.h // 2)
        w = words(self.app)
        y0 = draw_window(g, box, f"{w.open_icon}  {w.open}  ·  {self.app.making.icon} {self.app.making.label}") + pad
        first = self.top_row * COLS
        for i, tile in enumerate(self.tiles[first:first + COLS * ROWS_SHOWN], start=first):
            row, col = divmod(i - first, COLS)
            self._draw_tile(g, pygame.Rect(box.x + pad + col * (tw + gap), y0 + row * (th + gap), tw, ih), i, tile)
        if not self.tiles:
            g.draw_markup(f"[dim]{w.none_kept}[/]", em(0.95),
                          box.x + pad, y0 + th - em(1.3), "mono", P.MUTED, box.w - 2 * pad, "center", P.SURFACE)
        self._draw_hint(g, box, box.bottom - pad - hint_h, hint_h)

    def _draw_tile(self, g, r: pygame.Rect, i: int, tile):
        em = g.em
        on = i == self.selected
        if on:
            g.rect(P.PRIMARY, r.inflate(em(0.6), em(0.6)), radius=em(0.7))
        g.rect(P.BG, r, radius=em(0.5))
        thumb = self._thumb(tile, r.w - em(0.8), r.h - em(0.8))
        if thumb is not None:
            g.surface.blit(thumb, thumb.get_rect(center=r.center))
        label = tile.when() + (f"  {ICON_ROBOT}" if tile.has_code else "")
        draw_label(g, label, em(0.92), r.centerx, r.bottom + em(1.4), P.MUTED, anchor="center", on=on)
        progress = self._delete_progress(tile)
        if progress > 0:
            draw_bar(g, r.x + em(0.6), r.bottom - em(1.2), r.w - em(1.2), em(0.6), progress, P.DANGER)

    def _draw_hint(self, g, box, y, h):
        hint = f"{{Enter}} {KEEP}" if self.tiles else ""
        if self._removable(self._tile()):
            hint += "    {hold ⌫} remove"
        if self.can_print and self.tiles:
            hint += "    P: print"
        rows = (len(self.tiles) + COLS - 1) // COLS
        more = ("▲ " if self.top_row > 0 else "") + ("▼ more" if self.top_row + ROWS_SHOWN < rows else "")
        draw_key_hint(g, f"{hint}    {{Esc}} {BACK}".strip(), g.em(0.92), box.centerx, y + h // 2, anchor="center")
        if more:
            g.draw_text(more.strip(), g.em(0.92), box.right - g.em(1.8), y + h // 2, "mono", P.MUTED, anchor="midright")


class PictureView(Overlay):
    """The picked picture, big. P prints it; any other key goes back to Pictures."""

    def __init__(self, library: Library):
        super().__init__(library.app)
        self.library = library
        self._picture = None

    async def handle(self, action):
        if getattr(action, "is_repeat", False) or (isinstance(action, ControlAction) and not action.is_down):
            return
        self.close()
        if isinstance(action, CharacterAction) and action.char.lower() == "p":
            self.library._print()

    def draw(self, g):
        draw_scrim(g)
        em = g.em
        size, pad = (g.vw(72), g.vh(66)), em(1.2)
        if self._picture is None or self._picture[0] != size:
            work = self.app.save_artwork(self.library._tile(), on_screen=True, size=size)
            self._picture = (size, work)
        work = self._picture[1]
        hint_h = g.line_height(em(0.92), "mono")
        box = pygame.Rect(0, 0, (work.get_width() if work else size[0]) + 2 * pad,
                          (work.get_height() if work else size[1]) + 2 * pad + em(1.0) + hint_h)
        box.center = (g.w // 2, g.h // 2)
        g.rect(P.SURFACE, box, radius=em(0.8))
        g.rect(P.LINE, box, width=1, radius=em(0.8))
        if work:
            g.surface.blit(work, (box.x + pad, box.y + pad))
        hint = ("P: print    " if self.library.can_print else "") + f"{{Esc}} {BACK}"
        draw_key_hint(g, hint, em(0.92), box.centerx, box.bottom - pad - hint_h // 2, anchor="center")
