"""
Code runners for each room.

Parse and execute code from REPL input.
Shared syntax: inline `repeat N cmd1, cmd2` across all rooms, ending at its bracket in `(repeat N cmd) more`.
"""

import asyncio
import logging
import re

from .content import get_content
from .fuzzy import fuzzy_match_small
from .palette import get_key_color

log = logging.getLogger(__name__)


def _split_clauses(text: str) -> list[str]:
    """Split text on clause separators: , . ; |

    Returns a list of trimmed, non-empty clauses.
    """
    return [s.strip() for s in re.split(r'(?<!\.)\.(?!\.)|[,;|]', text) if s.strip()]


# Command keywords that start a new command when found mid-line.
# Includes direction words and new commands (spin/face/back/backward/rotate).
_COMMAND_STARTS = re.compile(
    r'\b(?=(?:turn|spin|rotate|face|forward|go|move|walk|step|back|backward|paint|write|color|lift|brush|pen|choose|select|use|play|instrument|letters|fast|slow|repeat|left|right|up|down)\b)',
    re.IGNORECASE,
)

# Patterns for merging multi-word commands after keyword splitting.
# "turn"/"face" + direction and "brush"/"pen" + up/down must stay together.
_MULTIWORD_MERGE = [
    # (bare_keyword_re, following_arg_re)
    (re.compile(r'^turn$', re.IGNORECASE),
     re.compile(r'^(?:left|right|up|down|back|backward|around|\d)', re.IGNORECASE)),
    (re.compile(r'^face$', re.IGNORECASE),
     re.compile(r'^(?:left|right|up|down)\b', re.IGNORECASE)),
    (re.compile(r'^(?:brush|pen)$', re.IGNORECASE),
     re.compile(r'^(?:up|down)\b', re.IGNORECASE)),
]


def _merge_multiword(parts: list[str]) -> list[str]:
    """Rejoin bare 'turn'/'face'/'brush'/'pen' with the following argument chunk."""
    merged = []
    i = 0
    while i < len(parts):
        if i + 1 < len(parts):
            for bare_re, arg_re in _MULTIWORD_MERGE:
                if bare_re.match(parts[i]) and arg_re.match(parts[i + 1]):
                    merged.append(parts[i] + ' ' + parts[i + 1])
                    i += 2
                    break
            else:
                merged.append(parts[i])
                i += 1
            continue
        merged.append(parts[i])
        i += 1
    return merged


def _split_commands(text: str) -> list[str]:
    """Split a single line into multiple commands at keyword boundaries.

    Handles cases like "turn right down 3" or "forward 10 turn left forward 5".
    Falls back to returning [text] if no split points are found.
    """
    # Find all split positions from command-start keywords
    positions = set()
    for m in _COMMAND_STARTS.finditer(text):
        positions.add(m.start())

    if len(positions) <= 1:
        return [text]

    # Split at the found positions
    sorted_pos = sorted(positions)
    parts = []
    for i, pos in enumerate(sorted_pos):
        end = sorted_pos[i + 1] if i + 1 < len(sorted_pos) else len(text)
        chunk = text[pos:end].strip()
        if chunk:
            parts.append(chunk)

    # If there's leading text before the first command, prepend it
    if sorted_pos[0] > 0:
        leading = text[:sorted_pos[0]].strip()
        if leading:
            parts.insert(0, leading)

    parts = _merge_multiword(parts) if parts else [text]
    return parts if parts else [text]


def correct_repeat_typo(line: str, corrections: list | None = None) -> str:
    """Fix a misspelled leading `repeat` ("repeet 3 forward 10") so the loop
    parses. Only parse_lines can expand loops, so the fix must land before
    parsing, not in per-line dispatch. Never corrects a real content word
    ("treat 5" must paint, not loop)."""
    words = line.split(None, 1)
    if len(words) < 2 or len(words[0]) < 3:
        return line
    first = words[0].lower()
    if first == 'repeat' or not first.isalpha() or get_content().is_exact_word(first):   # `(repeat` is a group
        return line
    if fuzzy_match_small(first, ['repeat'], cutoff=0.7):
        fixed = 'repeat ' + words[1]
        if corrections is not None:
            corrections.append((line, fixed))
        return fixed
    return line


def _split_groups(line: str) -> list[str] | None:
    """`(repeat 3 a) b`: each bracketed repeat a line of its own between the text around it, so the loop ends at
    its bracket; None when there's none. Other brackets (Play's math) and unmatched ones stay as they are."""
    parts, depth, start, last = [], 0, 0, 0
    for i, ch in enumerate(line):
        if ch == '(':
            start, depth = (i if depth == 0 else start), depth + 1
        elif ch == ')' and depth:
            depth -= 1
            if depth == 0 and is_repeat_start(line[start + 1:i]):
                parts += [line[last:start], line[start + 1:i]]
                last = i + 1
    return [p for p in parts + [line[last:]] if p.strip()] if parts else None


def parse_lines(lines: list[str], split_commands: bool = True,
                corrections: list | None = None) -> list[dict]:
    """Parse lines into a list of commands.

    Handles inline `repeat N cmd1, cmd2` syntax, fuzzy-correcting a misspelled
    leading `repeat` (recorded in `corrections` when given).
    Clause separators (, . ; |) split a line into multiple commands.
    Returns a flat list of command dicts with 'type' and params.

    When `split_commands` is True (default, used by Music/Play), each clause is
    further split at command-keyword boundaries. Art passes False so its
    nearest-anchor classifier sees whole clauses and can bind colors between
    motions to the right anchor.
    """
    result = []
    for line in lines:
        if not is_repeat_start(line) and (groups := _split_groups(line)):   # a loop's own brackets are its body's
            result.extend(parse_lines(groups, split_commands, corrections))
            continue
        line = correct_repeat_typo(line.strip(), corrections)
        if not line:
            continue

        # Inline repeat: "repeat N cmd1, cmd2" or "repeat cmd1, cmd2" (default 2)
        # Optional colon after count: "repeat 3: cat, dog"
        m = re.match(r'^repeat\s+(\d+):?\s+(.+)$', line, re.IGNORECASE)
        if m:
            count, body_text = int(m.group(1)), m.group(2)
        else:
            m = re.match(r'^repeat\s+(.+)$', line, re.IGNORECASE)
            if m:
                count, body_text = 2, m.group(1)
        if m:
            count = max(1, min(count, 100))
            sub_lines = _split_clauses(body_text)
            body_cmds = parse_lines(sub_lines, split_commands=split_commands,
                                    corrections=corrections)
            result.append({'type': 'repeat', 'count': count, 'body': body_cmds})
            continue

        clauses = _split_clauses(line)
        parts = []
        for clause in clauses:
            parts.extend(_split_commands(clause) if split_commands else [clause])
        if not parts:
            parts = [line]
        for part in parts:
            result.append({'type': 'line', 'text': part})

    return result


def peel_before_repeat(words: list[str], lead: int, corrections: list) -> list[str]:
    """Split the first `lead` words into a line of their own when the rest is a
    loop, since `repeat` only loops at the start of a line."""
    if lead and lead < len(words):
        rest = correct_repeat_typo(" ".join(words[lead:]), corrections)
        if rest.split()[0].lower() == 'repeat':
            return [" ".join(words[:lead]), rest]
    return [" ".join(words)]


def is_repeat_start(line: str) -> bool:
    return re.match(r'\s*repeat\b', line, re.I) is not None


def is_repeat_line(text: str) -> bool:
    """True when a submitted line is a `repeat N ...` loop."""
    return any(c['type'] == 'repeat' for c in parse_lines([text]))


def flatten_commands(cmds: list[dict]) -> list[dict]:
    """Expand repeat blocks into flat command lists."""
    result = []
    for cmd in cmds:
        if cmd['type'] == 'repeat':
            body = flatten_commands(cmd['body'])
            for _ in range(cmd['count']):
                result.extend(body)
        else:
            result.append(cmd)
    return result


class PlayCodeRunner:
    """Run code in the Play room context.

    Each non-command line is evaluated via SimpleEvaluator.
    Handles `repeat` as a command keyword (with fuzzy correction).
    Results are collected and returned.
    """

    def __init__(self, evaluator):
        self.evaluator = evaluator
        self.corrections: list[tuple[str, str]] = []
        self.pairs: list[tuple[str, str, bool]] = []  # (input, result, computed) per command

    def run(self, lines: list[str]) -> list[str]:
        """Run code and return list of result strings."""
        cmds = parse_lines(lines, corrections=self.corrections)
        flat = flatten_commands(cmds)
        self.pairs = []
        for cmd in flat:
            if cmd['type'] == 'line':
                text = cmd['text']
                try:
                    result = self.evaluator.evaluate(text)
                    if result:
                        self.pairs.append((text, result, self.evaluator._last_computed))
                except Exception:
                    log.debug("Play command failed: %s", text, exc_info=True)
                    continue
        return [r for _, r, _ in self.pairs]


class MusicCodeRunner:
    """Run code in the Music room context.

    Uses a command table for dispatch (same pattern as ArtCodeRunner).
    Unrecognized text plays as notes character-by-character.
    """

    # Speed presets: delay between notes in seconds
    SPEED_NORMAL = 0.2
    SPEED_FAST = 0.04
    SPEED_SLOW = 0.6

    # Command table: (compiled_regex, handler_method_name)
    _COMMANDS = [
        (re.compile(r'^letters(?:\s+(.+?))?\s*$', re.I), '_do_letters'),
        (re.compile(r'^notes(?:\s+(.+?))?\s*$', re.I), '_do_notes'),
        (re.compile(r'^music(?:\s+(.+?))?\s*$', re.I), '_do_music'),
        (re.compile(r'^(?:choose|instrument|select|use)\s+(.+)$', re.I), '_do_instrument'),
        (re.compile(r'^play\s+(.+)$', re.I), '_do_play'),
        (re.compile(r'^key\s+(?:of\s+)?(.+?)\s*$', re.I), '_do_key'),
        (re.compile(r'^(sound|bright|long|wobble)\b(?:\s+(\d+))?\s*(.*?)\s*$', re.I), '_do_dial'),
    ]

    # Command keywords for fuzzy matching
    _KEYWORD_VOCAB = ['letters', 'notes', 'music', 'choose', 'instrument', 'select', 'use', 'play', 'fast', 'slow']
    _MODE_WORDS = ('letters', 'notes', 'music')
    _CHOOSE_WORDS = ('choose', 'instrument', 'select', 'use')
    _VOICES = ('names', 'sounds')    # what Enter picks in Letters, as an instrument is in Notes

    def __init__(self, play_key_fn, set_instrument_fn=None,
                 color_fn=None, flash_fn=None, set_letters_fn=None, set_key_fn=None, set_letter_sounds_fn=None,
                 note_key_fn=None, set_dial_fn=None):
        self.play_key = play_key_fn
        self.note_key = note_key_fn     # the key that plays a note by its name, as Shift does on the grid
        self._by_name = False
        self._delay = self.SPEED_NORMAL
        self.set_instrument = set_instrument_fn
        self.color_fn = color_fn
        self.flash_fn = flash_fn
        self.set_letters = set_letters_fn
        self.set_letter_sounds = set_letter_sounds_fn
        self.set_key = set_key_fn
        self.set_dial = set_dial_fn
        self.corrections: list[tuple[str, str]] = []
        self._original_text: str = ""
        self._fix_at: int | None = None

    def _record_fix(self, fixed: str) -> None:
        """A handler's fix refines the keyword fix already recorded for this line, if any."""
        entry = (self._original_text, fixed)
        if self._fix_at is None:
            self.corrections.append(entry)
        else:
            self.corrections[self._fix_at] = entry

    @staticmethod
    def _resolve_instrument(name: str) -> str | None:
        """Resolve instrument name (exact, alias, prefix, or fuzzy). Returns resolved name or None."""
        if not name:
            return None
        from .music_constants import instruments, INSTRUMENT_ALIASES
        available = instruments()
        name_lower = INSTRUMENT_ALIASES.get(name.lower(), name.lower())
        # Exact match
        for inst_id, inst_name in available:
            if inst_name.lower() == name_lower or inst_id.lower() == name_lower:
                return inst_name
        # Prefix match
        for inst_id, inst_name in available:
            if inst_name.lower().startswith(name_lower) or inst_id.lower().startswith(name_lower):
                return inst_name
        # Fuzzy match
        from .fuzzy import fuzzy_match_small
        all_names = [n for _, n in available] + list(INSTRUMENT_ALIASES.keys())
        if match := fuzzy_match_small(name_lower, [n.lower() for n in all_names], cutoff=0.6):
            resolved = INSTRUMENT_ALIASES.get(match, match)
            for inst_id, inst_name in available:
                if inst_name.lower() == resolved or inst_id.lower() == resolved:
                    return inst_name
        return None

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    async def run(self, lines: list[str], mode: str = "music") -> None:
        """Run music code. Corrections stored in self.corrections."""
        from .music_constants import ALL_KEYS

        self._mode = mode
        self._all_keys = ALL_KEYS
        self._gap = float('inf')
        for line in lines:
            self._by_name, self._delay = False, self.SPEED_NORMAL   # `notes`, `slow` and `fast` hold to the line's end
            await self._run_lines(self._peel_mode_before_repeat(line))

    def _peel_mode_before_repeat(self, line: str) -> list[str]:
        """`notes repeat 2 cc, g` loops both by name, as it would without `notes`; so do `letters sounds` and
        `choose ukulele` before a loop."""
        words = line.split()
        first = words[0].lower() if words else ""
        second = words[1].lower() if len(words) > 1 else ""
        lead = 2 if (first == 'letters' and second in self._VOICES + ('on', 'off')) or first in self._CHOOSE_WORDS \
            else int(first in self._MODE_WORDS)
        return peel_before_repeat(words, lead, self.corrections)

    async def _run_lines(self, lines: list[str]) -> None:
        for cmd in flatten_commands(parse_lines(lines, corrections=self.corrections)):
            if cmd['type'] != 'line':
                continue
            try:
                await self._dispatch(cmd['text'])
            except asyncio.CancelledError:
                raise
            except Exception:
                log.debug("Music command failed: %s", cmd['text'], exc_info=True)

    async def _run_command_table(self, text: str) -> bool:
        """Run the first matching command handler. Returns True if a command
        keyword matched, claiming the line, whether or not the handler could
        act on its argument. Note playing is only a fallback for non-command
        lines, so a recognized keyword is never sounded out letter by letter."""
        for pattern, handler_name in self._COMMANDS:
            m = pattern.match(text)
            if m:
                await getattr(self, handler_name)(m)
                return True
        return False

    async def _dispatch(self, text: str) -> None:
        self._original_text = text  # Track for correction display
        self._fix_at = None

        # Stage 1: a recognized command keyword claims the line.
        if await self._run_command_table(text):
            return

        # Stage 2: fuzzy-correct a misspelled keyword (e.g. "chooze marimba"),
        # then retry the table. A keyword may correct to a speed word
        # (fast/slow), which has no table entry; stage 3 plays the fixed line.
        words = text.strip().split(None, 1)
        if words and len(words[0]) >= 3 and not self._BEAT_WORD.fullmatch(words[0]):
            from .fuzzy import fuzzy_match_small
            corrected_kw = fuzzy_match_small(words[0].lower(), self._KEYWORD_VOCAB, cutoff=0.7)
            if corrected_kw and corrected_kw != words[0].lower():
                corrected = corrected_kw + (' ' + words[1] if len(words) > 1 else '')
                # Recorded before running so the fix shows while the command plays.
                self._fix_at = len(self.corrections)
                self.corrections.append((text, corrected))
                if await self._run_command_table(corrected):
                    return
                text = corrected if corrected_kw in ('fast', 'slow') else text

        # Stage 3: not a command, play the line as notes.
        await self._play_notes(text)

    # ------------------------------------------------------------------
    # Command handlers
    # ------------------------------------------------------------------

    async def _do_letters(self, m) -> bool:
        """letters, then keys to say: Letters stays on. Older code's letters on, off, names or sounds still
        work, and run whatever follows them too."""
        first, _, rest = (m.group(1) or '').partition(' ')
        choice = self._letters_choice(first.lower()) if first else None
        if choice == 'off':
            self._to_music()
            self._by_name = False
        else:
            self._to_letters(choice if choice in self._VOICES else None)
        rest = rest if choice else m.group(1)
        if rest:
            await self._run_rest(rest)
        return True

    def _letters_choice(self, word: str) -> str | None:
        """on, off, names or sounds, fixing a typo; None when `word` is keys to say."""
        choices = ['on', 'off', *self._VOICES] if self.set_letter_sounds else ['on', 'off']
        if word in choices:
            return word
        from .fuzzy import fuzzy_match_small
        if len(word) >= 3 and (corrected := fuzzy_match_small(word, choices, cutoff=0.7)):
            self.corrections.append((f'letters {word}', f'letters {corrected}'))
            return corrected
        return None

    def _to_letters(self, voice: str | None = None) -> None:
        self._mode, self._by_name = "letters", False
        if self.set_letters:
            self.set_letters(True)
        if voice and self.set_letter_sounds:
            self.set_letter_sounds(voice == 'sounds')

    async def _do_notes(self, m) -> bool:
        """notes ccggaag: notes by name to the end of the line, in the middle octave as Shift plays them, and
        out of Letters."""
        self._to_music()
        self._by_name = self.note_key is not None
        if m.group(1):
            await self._run_rest(m.group(1))
        return True

    async def _do_music(self, m) -> bool:
        """music: keys play notes again, then any code after it."""
        self._to_music()
        self._by_name = False
        if m.group(1):
            await self._run_rest(m.group(1))
        return True

    async def _run_rest(self, text: str) -> None:
        """Run what follows a command as code of its own, so a loop in it loops.
        The per-line correction fields are the caller's, so they're kept."""
        saved = (self._original_text, self._fix_at)
        await self._run_lines([text])
        self._original_text, self._fix_at = saved

    def _to_music(self) -> None:
        self._mode = "music"
        if self.set_letters:
            self.set_letters(False)

    def _choose_instrument(self, name: str) -> None:
        """Instruments only sound in music, so choosing one leaves Letters."""
        self._to_music()
        self.set_instrument(name)

    def _resolve_leading_instrument(self, words: list[str]) -> tuple[str | None, int]:
        """Resolve an instrument from the first word. Instrument names and
        aliases are single words, so anything after the first word is notes to
        play, mirroring how the Art room peels a leading color off a line."""
        if not words:
            return None, 0
        resolved = self._resolve_instrument(words[0])
        return (resolved, 1) if resolved else (None, 0)

    async def _do_instrument(self, m) -> bool | None:
        keyword = m.group(0).split()[0]
        words = m.group(1).split()
        if words[0].lower() in self._VOICES and self.set_letter_sounds:   # choose sounds: Letters says them
            self._to_letters(words[0].lower())
            if rest := " ".join(words[1:]):
                await self._run_rest(rest)
            return True
        resolved, used = self._resolve_leading_instrument(words)
        if not (resolved and self.set_instrument):
            return None
        if resolved.lower() != words[0].lower():
            self._record_fix(f'{keyword} {resolved.lower()}')
        self._choose_instrument(resolved.lower())
        await asyncio.sleep(0.1)
        if remainder := " ".join(words[used:]):
            await self._run_rest(remainder)
        return True

    async def _do_play(self, m) -> bool | None:
        arg = m.group(1).strip()
        resolved = self._resolve_instrument(arg)
        if resolved and self.set_instrument:
            if resolved.lower() != arg.lower():
                self._record_fix(f'play {resolved.lower()}')
            self._choose_instrument(resolved.lower())
            await asyncio.sleep(0.1)
            return True
        # Not an instrument: play as notes
        await self._play_notes(arg)
        return True

    async def _do_key(self, m) -> bool | None:
        """key g: the same keys play in another friendly key. Without a
        set_key_fn the words play as notes, as they always did."""
        if not self.set_key:
            await self._play_notes(m.group(0))
            return True
        from .music_constants import FRIENDLY_KEY_NAMES
        name = re.sub(r'^bb$|\s*flat$', lambda f: 'b♭' if f.group(0) == 'bb' else '♭', m.group(1).lower())
        names = [n.lower() for n in FRIENDLY_KEY_NAMES]
        if name in names:
            self._to_music()
            self.set_key(names.index(name))
        return True

    async def _do_dial(self, m) -> bool:
        """bright 4: a Synth dial to that place, or a step round without a number, then the rest of the line."""
        if not self.set_dial:
            await self._play_notes(m.group(0))
            return True
        self._to_music()
        self.set_dial(m[1].lower(), int(m[2]) if m[2] else None)
        if m[3]:
            await self._run_rest(m[3])
        return True

    _BEAT_WORD = re.compile(r'\b(fast|slow|pause|rest)\b', re.I)

    async def _play_notes(self, text: str) -> None:
        """Play characters as notes; a fast or slow anywhere among them holds to the end of the line, and
        whatever command follows it runs, so `abc slow abc` slows the second abc and `slow notes cc` plays
        by name. pause and rest are a quiet beat."""
        if not (m := self._BEAT_WORD.search(text)):
            return await self._play_keys(text)
        await self._play_keys(text[:m.start()])
        word = m[1].lower()
        if word in ('fast', 'slow'):
            self._delay = getattr(self, f'SPEED_{word.upper()}')
        else:
            await self._beat(None)
        if (after := text[m.end():].strip()) and not await self._run_command_table(after):
            await self._play_notes(after)

    async def _play_keys(self, text: str) -> None:
        for ch in text:
            lookup = ch.upper() if ch.isalpha() else ch
            if self._by_name:
                lookup = self.note_key(lookup) or lookup
            if lookup in self._all_keys:
                await self._beat(lookup)

    async def _beat(self, key: str | None) -> None:
        """One beat at the current speed: the key's note, or quiet for None."""
        # The beat before waited at its own speed; a slower one tops that up, so `fast abc slow abc`
        # doesn't tuck the slow A into the fast run.
        if (wait := self._delay - self._gap) > 0:
            await asyncio.sleep(wait)
        if key:
            if self.color_fn:
                self.color_fn(key)
            self.play_key(key, self._mode)
            if self.flash_fn:
                self.flash_fn(key)
        await asyncio.sleep(self._delay)
        self._gap = self._delay


# Vocabulary lists for fuzzy matching
_COMMAND_VOCAB = [
    'turn', 'forward', 'go', 'move', 'walk', 'step', 'paint', 'write',
    'color', 'lift', 'brush', 'pen', 'left', 'right', 'up', 'down', 'spin', 'face',
    'rotate', 'repeat', 'back', 'backward', 'jump',
]
_TURN_VOCAB = ['left', 'right', 'up', 'down', 'back', 'backward', 'around']
_DIRECTION_VOCAB = ['left', 'right', 'up', 'down']
_TOGGLE_VOCAB = ['on', 'off']
# Mode words: True switches to Paint, False to Letters; "off" flips it.
_MODE_WORDS = {'paint': True, 'draw': True, 'write': False, 'type': False, 'letters': False}
_MODE_RE = '|'.join(_MODE_WORDS)
_OPPOSITE = {'right': 'left', 'left': 'right', 'up': 'down', 'down': 'up'}

# Self-directed motion verbs: the verb itself determines how the heading turns
# (None = leave heading as-is). turn/face are handled separately because they
# take a direction argument. back/backward additionally move opposite the
# heading; every other verb moves along it.
_VERB_TURN = {
    'forward': None, 'go': None, 'move': None, 'jump': None, 'walk': None, 'step': None,
    'back': None, 'backward': None,
    'left': 'left', 'right': 'right', 'up': 'up', 'down': 'down',
    'spin': 'spin', 'rotate': 'spin',
}
# Translate verbs move one step when given no distance and no text; rotation
# (spin/rotate) and turn/face only move when a distance is supplied.
_DEFAULT_MOVE_VERBS = frozenset(_VERB_TURN) - {'spin', 'rotate'}
# Go without painting or building, to the end of the line or until a color after a way.
MOVE_WORDS = frozenset({'move', 'jump'})


def _mark_moves(plans: list[dict]) -> list[dict]:
    """Set each plan's 'lift': on from a move word until a later plan brings a color.
    A move word that only leads the next way ("move red right 3") is folded into it."""
    lifting = False
    for plan in plans:
        lifting = plan['verb'] in MOVE_WORDS or (lifting and not plan['color'])
        plan['lift'] = lifting
    kept = []
    for plan, after in zip(plans, plans[1:] + [None]):
        if after and plan['verb'] in MOVE_WORDS and plan['dist'] is None and not plan['leftover']:
            after['color'] = after['color'] or plan['color']
            continue
        kept.append(plan)
    return kept


class ArtCodeRunner:
    """Run code in the Art room context.

    Uses a command table for dispatch: each entry is a (regex, handler) pair
    checked in priority order. Unrecognized text goes through a resolution
    pipeline (bare color, modified color, fuzzy match) before giving up.
    Corrections are tracked for UI feedback.
    """

    # Explicit-command table: (compiled_regex, handler_method_name). Motion is
    # handled by the bag-of-tokens classifier (`_classify_motion`) one stage
    # later, so any text not matched here goes through that pipeline.
    _COMMANDS = [
        (re.compile(rf'^({_MODE_RE})\s*(on|off)?\s*$', re.I), '_do_mode'),
        (re.compile(rf'^({_MODE_RE})\s+(.+?)\s*$', re.I), '_do_inline'),
        (re.compile(r'^color\s+(.+?)\s*$', re.I), '_do_color'),
        (re.compile(r'^lift\s*$', re.I), '_do_lift'),
        (re.compile(r'^(?:brush|pen)\s*up\s*$', re.I), '_do_pen_up'),
        (re.compile(r'^(?:brush|pen)\s*down\s*$', re.I), '_do_pen_down'),
    ]
    # Brush moves that stand on their own anywhere in a line: "right 2 brush up right 2".
    _BRUSH_WORDS = re.compile(r'\b((?:brush|pen)\s*(?:up|down)|lift)\b', re.I)

    _moving = False

    def __init__(self, canvas):
        self.canvas = canvas
        self.corrections: list[tuple[str, str]] = []

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    async def run(self, lines: list[str], paint: bool = True) -> None:
        """Run art code. Corrections are stored in self.corrections."""
        expanded = []
        for line in lines:
            expanded.extend(self._peel_color_before_repeat(line))
        self._paint_on = paint
        self._write_on = not paint
        await self._run_lines(expanded)

    async def _run_lines(self, lines: list[str], _resolving: bool = False) -> None:
        cmds = parse_lines(lines, split_commands=False, corrections=self.corrections)
        for cmd in flatten_commands(cmds):
            if cmd['type'] != 'line':
                continue
            for text in self._split_brush_words(cmd['text']):
                await self._dispatch_safely(text, _resolving)

    def _split_brush_words(self, text: str) -> list[str]:
        if not self._COMMANDS or re.match(rf'(?:{_MODE_RE})\s', text, re.I):
            return [text]
        return [t.strip() for t in self._BRUSH_WORDS.split(text) if t and t.strip()]

    async def _dispatch_safely(self, text: str, _resolving: bool) -> None:
        try:
            await self._dispatch(text, _resolving)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("Art command failed: %s", text, exc_info=True)

    def _peel_color_before_repeat(self, line: str) -> list[str]:
        """A leading color or mode word before `repeat` paints the whole loop: "purple repeat 4 forward 8 spin"."""
        words = line.split()
        lead = 1 if words and words[0].lower() in _MODE_WORDS else self._resolve_leading_color(words)[1]
        return peel_before_repeat(words, lead, self.corrections)

    async def _dispatch(self, text: str, _resolving: bool = False) -> None:
        """Try explicit commands, then motion classifier, then resolution."""
        # Stage 1: explicit-command table (paint/write/color/lift/brush).
        for pattern, handler_name in self._COMMANDS:
            m = pattern.match(text)
            if m:
                handler = getattr(self, handler_name)
                if await handler(m):
                    return

        # Stage 2: motion classifier. Fires when the line has any direction or
        # motion verb. Tokens (color, number, leftover text) are assigned to
        # the nearest anchor — so "green 10 down", "10 green down", and
        # "red down 5 blue right 5" all just work.
        plans = self._classify_motion(text)
        if plans:
            await self._execute_motion_plans(plans)
            return

        # Stage 3: write mode types characters (that's its purpose).
        if self._write_on:
            await self._emit_text(text, paint=False)
            return

        # Stage 4: resolution pipeline (only on first pass). Handles bare
        # colors and `green 5`-style no-anchor lines via leading-color peel,
        # plus fuzzy verb correction (`forwrd 10` → `forward 10`).
        if not _resolving:
            if await self._resolve(text):
                return

        # Stage 5: paint mode paints each character (like interactive mode).
        if self._letters_paint:
            await self._emit_text(text, paint=True)

    # ------------------------------------------------------------------
    # Command handlers (return True if handled, None to pass)
    # ------------------------------------------------------------------

    async def _do_mode(self, m) -> bool:
        self._switch_mode(_MODE_WORDS[m.group(1).lower()] != ((m.group(2) or 'on').lower() == 'off'))
        return True

    async def _do_inline(self, m) -> bool:
        """A mode word then code: the mode stays switched, and a lone color paints one block."""
        arg, painting = m.group(2).strip(), _MODE_WORDS[m.group(1).lower()]
        self._switch_mode(painting)
        hex_color = painting and get_content().get_color(arg.lower())
        if hex_color:
            self._apply_color(hex_color)
            self.canvas.paint_char('█', direction=self.canvas._heading)
            await asyncio.sleep(0.05)
        else:
            await self._run_lines([arg])
        return True

    def _switch_mode(self, painting: bool) -> None:
        self._paint_on, self._write_on = painting, not painting
        self.canvas._set_paint_mode(painting)

    async def _do_color(self, m) -> bool | None:
        """color <name/adj+name/key>: switch brush color, then run whatever follows it."""
        words = m.group(1).split()
        hex_color, used = self._resolve_leading_color(words)
        if hex_color and used < len(words):
            self._apply_color(hex_color)
            await self._dispatch(" ".join(words[used:]))
            return True
        color_arg = m.group(1).strip().lower()
        content = get_content()
        hex_color = content.get_color(color_arg)
        if not hex_color:
            mod = content.get_modified_color(color_arg)
            if mod:
                hex_color = mod[0]
        if not hex_color:
            candidate = get_key_color(color_arg)
            if candidate != "#AAAAAA":
                hex_color = candidate
        if not hex_color:
            corrected = fuzzy_match_small(color_arg, list(content.colors.keys()))
            if corrected:
                hex_color = content.get_color(corrected)
                self.corrections.append((f'color {color_arg}', f'color {corrected}'))
        if hex_color:
            self._apply_color(hex_color)
            return True
        return None

    async def _do_lift(self, m) -> bool | None:
        self._paint_on = not self._paint_on
        return True

    async def _do_pen_up(self, m) -> bool | None:
        self._paint_on = False
        return True

    async def _do_pen_down(self, m) -> bool | None:
        self._paint_on = True
        return True

    def _match_turn_dir(self, verb: str, word: str) -> str | None:
        """Resolve a turn/face direction argument (exact or fuzzy). Digits and
        unmatched words return None so the word falls through to other roles."""
        word = word.lower()
        if word.isdigit():
            return None
        vocab = _TURN_VOCAB if verb == 'turn' else _DIRECTION_VOCAB
        if word in vocab:
            return word
        corrected = fuzzy_match_small(word, vocab)
        if corrected:
            self.corrections.append((f'{verb} {word}', f'{verb} {corrected}'))
        return corrected

    # ------------------------------------------------------------------
    # Motion classifier: bag-of-tokens with nearest-anchor assignment
    # ------------------------------------------------------------------
    #
    # The line is tokenized into typed tokens (anchor / color / number / text).
    # Every motion verb or direction word becomes an "anchor"; each non-anchor
    # token is assigned to the nearest anchor by token index (ties favor the
    # earlier anchor). Consecutive text tokens form one phrase bound to the
    # previous anchor (or the first anchor if the phrase precedes all of them).
    # The result is one motion plan per anchor, executed in order.

    def _classify_motion(self, text: str) -> list[dict] | None:
        """Return a list of motion plans for `text`, or None if no anchor."""
        words = text.split()
        if not words:
            return None
        tokens = self._tokenize_motion(words)
        anchor_idxs = [j for j, t in enumerate(tokens) if t[0] == 'anchor']
        if not anchor_idxs:
            return None

        plans = []
        for a in anchor_idxs:
            verb, direction = tokens[a][1]
            plans.append({'verb': verb, 'dir': direction, 'dist': None,
                          'color': None, '_leftover': []})

        def nearest(j: int) -> int:
            best, best_d = 0, None
            for pi, a in enumerate(anchor_idxs):
                d = abs(j - a)
                if best_d is None or d < best_d:
                    best, best_d = pi, d
            return best

        # First pass: numbers and colors → nearest anchor.
        for j, tok in enumerate(tokens):
            if tok[0] == 'number':
                plan = plans[nearest(j)]
                if plan['dist'] is None:
                    plan['dist'] = tok[1]
            elif tok[0] == 'color':
                plans[nearest(j)]['color'] = tok[1]

        # Second pass: consecutive text tokens become one phrase bound to the
        # previous anchor (or the first if none precedes).
        i = 0
        while i < len(tokens):
            if tokens[i][0] != 'text':
                i += 1
                continue
            start = i
            while i < len(tokens) and tokens[i][0] == 'text':
                i += 1
            prev = next((a for a in reversed(anchor_idxs) if a < start), anchor_idxs[0])
            phrase = ' '.join(tokens[k][1] for k in range(start, i))
            plans[anchor_idxs.index(prev)]['_leftover'].append((start, phrase))

        for plan in plans:
            parts = sorted(plan.pop('_leftover'), key=lambda x: x[0])
            plan['leftover'] = ' '.join(p for _, p in parts)
        return _mark_moves(plans)

    def _tokenize_motion(self, words: list[str]) -> list[tuple]:
        """Tokenize words into anchor / number / color / text tokens.

        Anchor value is (verb, direction|None). `turn`/`face` greedily absorb
        the next word as a direction when it resolves to one (else direction
        stays None and falls through to spin/face-noop behavior in execute).
        """
        tokens: list[tuple] = []
        i = 0
        while i < len(words):
            w = words[i].lower()
            if w in ('turn', 'face'):
                direction = None
                if i + 1 < len(words):
                    direction = self._match_turn_dir(w, words[i + 1])
                if direction:
                    tokens.append(('anchor', (w, direction)))
                    i += 2
                else:
                    tokens.append(('anchor', (w, None)))
                    i += 1
                continue
            if w in _VERB_TURN:
                direction = w if w in _DIRECTION_VOCAB else _VERB_TURN[w]
                tokens.append(('anchor', (w, direction)))
                i += 1
                continue
            if w.isdigit():
                tokens.append(('number', min(int(w), 200)))
                i += 1
                continue
            hex_c, used = self._resolve_leading_color(words[i:])
            if hex_c:
                tokens.append(('color', hex_c))
                i += used
                continue
            tokens.append(('text', words[i]))
            i += 1
        return tokens

    async def _execute_motion_plans(self, plans: list[dict]) -> None:
        """Execute motion plans in order. Color is applied before the move so
        the stroke paints in that color; brush color carries forward."""
        for plan in plans:
            verb = plan['verb']
            direction = plan['dir']
            distance = plan['dist']
            leftover = plan['leftover']

            # Bare `turn` with no direction spins 90; bare `face` is a no-op
            # heading-wise (matches pre-refactor `_heading_plan`).
            if verb == 'turn' and direction is None:
                direction = 'spin'

            move_opposite = verb in ('back', 'backward')

            if distance is None and not leftover and verb in _DEFAULT_MOVE_VERBS:
                distance = 1

            self._set_moving(plan['lift'])
            if plan['color']:
                self._apply_color(plan['color'])
            if direction:
                self.canvas.turn(direction)
            if distance:
                heading = self.canvas._heading
                move_dir = _OPPOSITE[heading] if move_opposite else heading
                self.canvas._use_heading_cursor = True
                self.canvas.execute_logo_command(self._stroke_action(), move_dir, distance)
            if leftover:
                await self._emit_text(leftover, paint=self._letters_paint)
            await asyncio.sleep(0.05)
        self._set_moving(False)

    def _set_moving(self, on: bool) -> None:
        self._moving = on

    def _stroke_action(self) -> str:
        return "paint" if self._paint_on and not self._moving else "move"

    @property
    def _letters_paint(self) -> bool:
        return self._paint_on

    async def _emit_text(self, text: str, paint: bool) -> None:
        """Emit each character in the current heading direction. When painting,
        spaces still advance without painting; when not, every char is typed."""
        heading = self.canvas._heading
        for ch in text:
            if paint and ch != ' ':
                self.canvas.paint_char(ch, direction=heading)
            else:
                self.canvas.type_char(ch, direction=heading)
            await asyncio.sleep(0.02)

    # ------------------------------------------------------------------
    # Resolution pipeline (for unmatched text)
    # ------------------------------------------------------------------

    async def _resolve(self, text: str) -> bool:
        """Try to interpret unrecognized text. Returns True if handled."""
        words = text.strip().split()
        if not words:
            return False

        # 1. Try to match a color from the start, dispatch any remainder.
        #    Handles: "blue", "dark blue", "blue go 5", "dark blue go 5"
        color_hex, words_used = self._resolve_leading_color(words)
        if color_hex:
            self._apply_color(color_hex)
            remainder = " ".join(words[words_used:])
            if remainder:
                # Bare number after color → forward N (e.g. "blue 5" → 5 blue squares).
                # Splitting a color off its remainder is normalization, not a fix, so
                # it records no correction; a real fix surfaces from the re-dispatch.
                if re.match(r'^\d+$', remainder):
                    remainder = f"forward {remainder}"
                await self._run_lines([remainder])
            return True

        # 2. Fuzzy command keyword (e.g. "forwrd 10" -> "forward 10"), but never
        #    on a real word: "tree" overlaps "repeat" enough to fool difflib, so
        #    a known emoji word must be painted, not coerced into a command.
        #    Re-run through _run_lines so a corrected `repeat` expands its loop.
        first = words[0].lower()
        corrected_kw = None if get_content().is_exact_word(first) else \
            fuzzy_match_small(first, _COMMAND_VOCAB)
        if corrected_kw and corrected_kw != first:
            corrected_text = corrected_kw + (" " + " ".join(words[1:]) if len(words) > 1 else "")
            self.corrections.append((text, corrected_text))
            await self._run_lines([corrected_text], _resolving=True)
            return True

        return False

    def _resolve_leading_color(self, words: list[str]) -> tuple[str | None, int]:
        """Try to match a color from the start of words.

        Returns (hex_color, number_of_words_consumed) or (None, 0).
        Tries: exact color, modified color (adjectives + color), fuzzy color.
        """
        from .color_mixing import COLOR_ADJECTIVES

        content = get_content()

        # Count leading adjectives (dark, bright, light, ...)
        adj_count = 0
        for w in words:
            if w.lower() in COLOR_ADJECTIVES:
                adj_count += 1
            else:
                break

        # Try exact color on the word after adjectives
        if adj_count < len(words):
            color_word = words[adj_count].lower()
            hex_color = content.exact_color(color_word)
            if hex_color:
                if adj_count > 0:
                    mod = content.get_modified_color(" ".join(words[:adj_count + 1]))
                    if mod:
                        return mod[0], adj_count + 1
                return hex_color, adj_count + 1

        # Tight fuzzy color (DL distance), but never on a real word: an exact
        # emoji word ("tree", "school") must be painted as letters, not coerced
        # into a color it merely shares letters with. Loose matching for bare
        # words is intentionally absent here; it lives in the `color X` command.
        if adj_count < len(words):
            color_word = words[adj_count].lower()
            if not content.exact_emoji(color_word):
                if hex_color := content.fuzzy_color(color_word):
                    return hex_color, adj_count + 1

        return None, 0

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _enter_paint(self) -> None:
        self.canvas._paint_mode = True
        self._paint_on = True
        self._write_on = False

    def _apply_color(self, hex_color: str) -> None:
        """Switch brush to given color and enter paint mode."""
        self.canvas._last_key_color = hex_color
        self._enter_paint()
        self.canvas._mark_cursor_dirty()
        self.canvas._post_paint_mode_changed()
        self.canvas.refresh()
