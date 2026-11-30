"""Tests for code_runner command splitting, fuzzy matching, and resolution."""

import asyncio

import pytest

from purplecomputer.code_runner import (
    _split_clauses, _split_commands, _merge_multiword,
)
from purplecomputer.rooms.art_room import onto_grid
from purplecomputer.fuzzy import fuzzy_match_small


# ---------------------------------------------------------------------------
# _split_clauses
# ---------------------------------------------------------------------------

class TestSplitClauses:
    def test_comma(self):
        assert _split_clauses("turn right, down 3") == ["turn right", "down 3"]

    def test_semicolon(self):
        assert _split_clauses("forward 5; turn left") == ["forward 5", "turn left"]

    def test_pipe(self):
        assert _split_clauses("up 3 | right 2") == ["up 3", "right 2"]

    def test_period(self):
        assert _split_clauses("go 5. turn right") == ["go 5", "turn right"]

    def test_no_separator(self):
        assert _split_clauses("turn right down 3") == ["turn right down 3"]

    def test_empty_clauses_stripped(self):
        assert _split_clauses("forward 5,,turn left") == ["forward 5", "turn left"]

    def test_whitespace_trimmed(self):
        assert _split_clauses("  go 3 , turn left  ") == ["go 3", "turn left"]


# ---------------------------------------------------------------------------
# _split_commands
# ---------------------------------------------------------------------------

class TestSplitCommands:
    def test_single_command(self):
        assert _split_commands("forward 10") == ["forward 10"]

    def test_two_commands(self):
        assert _split_commands("forward 10 turn left") == ["forward 10", "turn left"]

    def test_turn_right_down(self):
        assert _split_commands("turn right down 3") == ["turn right", "down 3"]

    def test_turn_left_forward(self):
        assert _split_commands("turn left forward 5") == ["turn left", "forward 5"]

    def test_direction_direction(self):
        assert _split_commands("right 5 left 3") == ["right 5", "left 3"]

    def test_pen_down_right(self):
        assert _split_commands("pen down right 3") == ["pen down", "right 3"]

    def test_pen_up_forward(self):
        assert _split_commands("pen up forward 10") == ["pen up", "forward 10"]

    def test_three_commands(self):
        assert _split_commands("forward 10 turn left forward 5") == [
            "forward 10", "turn left", "forward 5",
        ]

    def test_turn_around(self):
        assert _split_commands("turn around forward 5") == ["turn around", "forward 5"]

    def test_bare_turn_right(self):
        assert _split_commands("turn right") == ["turn right"]

    def test_case_insensitive(self):
        assert _split_commands("Turn Right Down 3") == ["Turn Right", "Down 3"]

    def test_direction_then_turn(self):
        assert _split_commands("right 3 turn left") == ["right 3", "turn left"]

    def test_no_keywords(self):
        assert _split_commands("hello world") == ["hello world"]

    def test_repeat_forward_turn(self):
        assert _split_commands("repeat 4 forward 20") == ["repeat 4", "forward 20"]

    # New keyword tests
    def test_spin_forward(self):
        assert _split_commands("spin forward 5") == ["spin", "forward 5"]

    def test_face_right_forward(self):
        assert _split_commands("face right forward 5") == ["face right", "forward 5"]

    def test_rotate_forward(self):
        assert _split_commands("rotate forward 3") == ["rotate", "forward 3"]

    def test_back_forward(self):
        assert _split_commands("back 3 forward 5") == ["back 3", "forward 5"]

    def test_backward_spin(self):
        assert _split_commands("backward 2 spin") == ["backward 2", "spin"]

    def test_turn_back_forward(self):
        assert _split_commands("turn back forward 5") == ["turn back", "forward 5"]


# ---------------------------------------------------------------------------
# _merge_multiword
# ---------------------------------------------------------------------------

class TestMergeMultiword:
    def test_turn_plus_direction(self):
        assert _merge_multiword(["turn", "right", "down 3"]) == ["turn right", "down 3"]

    def test_pen_plus_down(self):
        assert _merge_multiword(["pen", "down", "right 3"]) == ["pen down", "right 3"]

    def test_pen_plus_up(self):
        assert _merge_multiword(["pen", "up", "forward 5"]) == ["pen up", "forward 5"]

    def test_no_merge_needed(self):
        assert _merge_multiword(["forward 10", "turn left"]) == ["forward 10", "turn left"]

    def test_turn_at_end(self):
        assert _merge_multiword(["forward 5", "turn"]) == ["forward 5", "turn"]

    def test_pen_not_followed_by_direction(self):
        assert _merge_multiword(["pen", "forward 5"]) == ["pen", "forward 5"]

    def test_turn_plus_numeric(self):
        assert _merge_multiword(["turn", "90"]) == ["turn 90"]

    def test_face_plus_direction(self):
        assert _merge_multiword(["face", "right", "forward 5"]) == ["face right", "forward 5"]

    def test_face_plus_up(self):
        assert _merge_multiword(["face", "up"]) == ["face up"]

    def test_face_not_followed_by_number(self):
        assert _merge_multiword(["face", "90"]) == ["face", "90"]

    def test_turn_plus_back(self):
        assert _merge_multiword(["turn", "back", "forward 5"]) == ["turn back", "forward 5"]


# ---------------------------------------------------------------------------
# _fuzzy
# ---------------------------------------------------------------------------

class TestFuzzyMatchSmall:
    def test_exact_match(self):
        assert fuzzy_match_small("forward", ["forward", "turn"]) == "forward"

    def test_typo_match(self):
        assert fuzzy_match_small("forwrd", ["forward", "turn", "left"]) == "forward"

    def test_no_match(self):
        assert fuzzy_match_small("xyzzy", ["forward", "turn"]) is None

    def test_short_word_skipped(self):
        assert fuzzy_match_small("go", ["go", "turn"]) is None

    def test_color_fuzzy(self):
        assert fuzzy_match_small("bleu", ["blue", "red", "green"]) == "blue"

    def test_keymash_no_match(self):
        assert fuzzy_match_small("fdsajkl", ["forward", "turn", "blue"]) is None


# ---------------------------------------------------------------------------
# ArtCodeRunner smart resolution
# ---------------------------------------------------------------------------

class _FakeCanvas:
    """Minimal canvas for testing ArtCodeRunner resolution."""

    def __init__(self):
        self._cursor_x = 0
        self._cursor_y = 0
        self._heading = 'right'
        self._run_end = None
        self._use_heading_cursor = False
        self._grid = {}
        self._painted_positions = set()
        self._last_key_color = "#FF0000"
        self._paint_mode = True
        self._typed_chars = []
        self._painted_chars = []

    @property
    def canvas_width(self):
        return 20

    @property
    def canvas_height(self):
        return 10

    def _mark_cursor_dirty(self): pass
    def _invalidate_all(self): pass
    def refresh(self): pass
    def _set_paint_mode(self, on): self._paint_mode = on
    def _post_paint_mode_changed(self): pass
    def _move_in_direction(self, direction, wrap=False):
        dx, dy = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[direction]
        spot = onto_grid(self._cursor_x + dx, self._cursor_y + dy, self.canvas_width, self.canvas_height, wrap)
        if spot:
            self._cursor_x, self._cursor_y = spot
        return bool(spot)

    def _paint_at_cursor(self): self._painted_positions.add((self._cursor_x, self._cursor_y))
    def post_message(self, msg): pass

    def type_char(self, ch, direction=None):
        self._typed_chars.append(ch)

    def paint_char(self, ch, direction=None):
        self._painted_chars.append(ch)

    def execute_logo_command(self, action, direction, distance):
        from purplecomputer.rooms.art_room import ArtRoom as ArtCanvas
        ArtCanvas.execute_logo_command(self, action, direction, distance)

    def turn(self, direction):
        from purplecomputer.rooms.art_room import ArtRoom as ArtCanvas
        ArtCanvas.turn(self, direction)

    _TURN_RIGHT = {'right': 'down', 'down': 'left', 'left': 'up', 'up': 'right'}
    _TURN_LEFT = {'right': 'up', 'up': 'left', 'left': 'down', 'down': 'right'}


class TestSmartResolution:
    @pytest.fixture
    def canvas(self):
        return _FakeCanvas()

    def _run(self, coro):
        return asyncio.run(coro)

    def test_bare_color_switches(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["blue"]))
        assert canvas._last_key_color != "#FF0000"  # changed from default red
        assert canvas._paint_mode is True

    def test_modified_color(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["dark blue"]))
        assert canvas._last_key_color != "#FF0000"
        assert canvas._paint_mode is True

    def test_color_command_with_modified(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["color dark green"]))
        assert canvas._last_key_color != "#FF0000"

    def test_fuzzy_color_in_command(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["color bleu"]))
        assert canvas._last_key_color != "#FF0000"
        assert len(runner.corrections) > 0

    def test_real_words_paint_not_coerced_to_color(self, canvas):
        """Real words must paint as letters, not be coerced into a lookalike color."""
        from purplecomputer.code_runner import ArtCodeRunner
        for word in ("tree", "school", "apple"):
            canvas = _FakeCanvas()
            runner = ArtCodeRunner(canvas)
            self._run(runner.run([word]))
            assert canvas._painted_chars == list(word)

    def test_real_word_not_coerced_to_command(self, canvas):
        """'tree' must paint, not fuzzy-match the 'repeat' keyword."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["tree"]))
        assert canvas._painted_chars == list("tree")

    def test_no_match_paints_chars(self, canvas):
        """Unrecognized text in paint mode should paint each character."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["xyzzy"]))
        assert canvas._painted_chars == list("xyzzy")

    def test_write_mode_still_types(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["write on", "hello"]))
        assert canvas._typed_chars == list("hello")

    def test_corrections_recorded(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["color bleu"]))
        assert len(runner.corrections) >= 1
        orig, corrected = runner.corrections[0]
        assert "bleu" in orig
        assert "blue" in corrected

    def test_paint_inline_color(self, canvas):
        """'paint red' should paint one block in red."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["paint red"]))
        assert len(canvas._painted_chars) == 1  # one block

    def test_paint_inline_text(self, canvas):
        """'paint abc' should paint each char as a block."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["paint abc"]))
        assert canvas._painted_chars == ['a', 'b', 'c']

    def test_write_inline(self, canvas):
        """'write hello' should type each character."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["write hello"]))
        assert canvas._typed_chars == list("hello")

    def test_fuzzy_turn_arg(self, canvas):
        """'turn rite' should fuzzy match to 'turn right'."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        canvas._heading = 'up'
        self._run(runner.run(["turn rite"]))
        assert canvas._heading == 'right'
        assert len(runner.corrections) >= 1

    def test_fuzzy_face_arg(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["face dwon"]))
        assert canvas._heading == 'down'
        assert len(runner.corrections) >= 1

    def test_back_movement(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        canvas._cursor_x = 5
        self._run(runner.run(["paint off", "back 3"]))
        assert canvas._cursor_x == 2

    def test_keymash_paints_chars(self, canvas):
        """Key mash in paint mode should paint each character."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["fdsajkl"]))
        assert canvas._painted_chars == list("fdsajkl")

    def test_abc_paints_three_chars(self, canvas):
        """'abc' should paint a, b, and c individually."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["abc"]))
        assert canvas._painted_chars == ['a', 'b', 'c']

    def test_single_letter_paints(self, canvas):
        """A single non-color letter should paint, not be swallowed."""
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["k"]))
        assert canvas._painted_chars == ['k']

    def test_paint_off_writes_letters(self, canvas):
        from purplecomputer.code_runner import ArtCodeRunner
        runner = ArtCodeRunner(canvas)
        self._run(runner.run(["paint off", "abc"]))
        assert canvas._painted_chars == []
        assert canvas._typed_chars == ['a', 'b', 'c']


# ---------------------------------------------------------------------------
# Repeat keyword typo correction (parse-level)
# ---------------------------------------------------------------------------

class TestRepeatTypoCorrection:
    def test_repeet_becomes_repeat_block(self):
        from purplecomputer.code_runner import parse_lines
        corrections = []
        cmds = parse_lines(["repeet 3 forward 10"], corrections=corrections)
        assert cmds[0]['type'] == 'repeat'
        assert cmds[0]['count'] == 3
        assert corrections == [("repeet 3 forward 10", "repeat 3 forward 10")]
        assert parse_lines(["Repeet 3 forward 10"])[0]['type'] == 'repeat'

    def test_nested_body_typo_corrected(self):
        from purplecomputer.code_runner import parse_lines
        cmds = parse_lines(["repeat 2: repeet 3 forward 1"])
        assert cmds[0]['body'][0]['type'] == 'repeat'

    def test_real_word_treat_not_coerced(self):
        """'treat'/'treats' fuzzy-match 'repeat' but are real content words."""
        from purplecomputer.code_runner import parse_lines
        corrections = []
        for line in ("treat 5", "treats 5"):
            cmds = parse_lines([line], corrections=corrections)
            assert cmds[0]['type'] == 'line'
        assert corrections == []

    def test_bare_typo_without_body_left_alone(self):
        from purplecomputer.code_runner import parse_lines
        cmds = parse_lines(["repeet"])
        assert cmds == [{'type': 'line', 'text': 'repeet'}]

    def test_play_runner_repeet_runs_loop(self):
        from purplecomputer.rooms.play_room import SimpleEvaluator
        from purplecomputer.code_runner import PlayCodeRunner
        runner = PlayCodeRunner(SimpleEvaluator())
        results = runner.run(["repeet 3: 2 + 2"])
        assert len(results) == 3
        assert runner.corrections


class TestArtRepeatTypos:
    """Typos in `repeat N forward M` must draw exactly like the correct line."""

    CONTROL = "repeat 3 forward 4"

    def _run_art(self, line):
        from purplecomputer.code_runner import ArtCodeRunner
        canvas = _FakeCanvas()
        runner = ArtCodeRunner(canvas)
        asyncio.run(runner.run([line]))
        return canvas, runner

    @pytest.mark.parametrize("line", [
        "repeat 3 foward 4",
        "repeet 3 forward 4",
        "repeet 3 foward 4",
    ])
    def test_typo_draws_like_control(self, line):
        control, _ = self._run_art(self.CONTROL)
        canvas, runner = self._run_art(line)
        assert canvas._painted_positions == control._painted_positions
        assert (canvas._cursor_x, canvas._cursor_y) == \
            (control._cursor_x, control._cursor_y)
        assert canvas._painted_chars == []
        assert runner.corrections

    def test_color_before_misspelled_repeat(self):
        control, _ = self._run_art("purple " + self.CONTROL)
        canvas, runner = self._run_art("purple repeet 3 forward 4")
        assert canvas._painted_positions == control._painted_positions
        assert canvas._last_key_color == control._last_key_color
        assert canvas._last_key_color != "#FF0000"
        assert runner.corrections


class TestRepeatTypoAcrossRunners:
    def test_music_repeet_loops_notes(self):
        from purplecomputer.code_runner import MusicCodeRunner
        played = []
        runner = MusicCodeRunner(play_key_fn=lambda k, m: played.append(k))
        asyncio.run(runner.run(["repeet 2 fast abc"]))
        assert played == ['A', 'B', 'C', 'A', 'B', 'C']
        assert runner.corrections

    def test_correct_spelling_records_no_correction(self):
        from purplecomputer.code_runner import parse_lines
        corrections = []
        parse_lines(["repeat 3 forward 4"], corrections=corrections)
        assert corrections == []


class TestArtFuzzyVerbResolution:
    """The corrected line is awaited through the parse pipeline, so its
    effects must be visible as soon as run() returns."""

    def _run_art(self, lines):
        from purplecomputer.code_runner import ArtCodeRunner
        canvas = _FakeCanvas()
        runner = ArtCodeRunner(canvas)
        asyncio.run(runner.run(lines))
        return canvas, runner

    def test_forwrd_moves_before_run_returns(self):
        canvas, runner = self._run_art(["forwrd 4"])
        assert canvas._cursor_x == 4
        assert canvas._painted_chars == []
        assert runner.corrections == [("forwrd 4", "forward 4")]

    def test_color_then_bare_number(self):
        control, _ = self._run_art(["blue", "forward 4"])
        canvas, runner = self._run_art(["blue 4"])
        assert canvas._painted_positions == control._painted_positions
        assert canvas._last_key_color == control._last_key_color


class TestMusicKey:
    def _run(self, line, set_key=True):
        from purplecomputer.code_runner import MusicCodeRunner
        played, keys = [], []
        runner = MusicCodeRunner(play_key_fn=lambda k, m: played.append(k),
                                 set_key_fn=keys.append if set_key else None)
        asyncio.run(runner.run([line]))
        return played, keys

    @pytest.mark.parametrize("line, index", [("key g", 3), ("key of d", 4), ("KEY C", 2), ("key b flat", 0), ("key bb", 0)])
    def test_key_names_pick_a_friendly_key(self, line, index):
        assert self._run(line) == ([], [index])

    def test_a_key_outside_the_five_does_nothing(self):
        assert self._run("key a") == ([], [])

    def test_without_a_key_setter_the_words_play_as_notes(self):
        assert self._run("key g", set_key=False) == (['K', 'E', 'Y', 'G'], [])


class TestMusicSpeed:
    @staticmethod
    def _gaps(lines, monkeypatch):
        """Seconds between note starts, counted from the runner's own sleeps."""
        from purplecomputer.code_runner import MusicCodeRunner
        clock, starts = [0.0], []

        async def fake_sleep(s):
            clock[0] += s
        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        runner = MusicCodeRunner(play_key_fn=lambda k, m: starts.append(clock[0]))
        asyncio.run(runner.run(lines))
        return [round(b - a, 2) for a, b in zip(starts, starts[1:])]

    def test_slow_after_fast_waits_before_its_first_note(self, monkeypatch):
        assert self._gaps(["fast abc slow abc"], monkeypatch) == [0.04, 0.04, 0.6, 0.6, 0.6]

    def test_slow_on_the_next_line_waits_too(self, monkeypatch):
        assert self._gaps(["fast abc", "slow abc"], monkeypatch) == [0.04, 0.04, 0.6, 0.6, 0.6]

    def test_a_speed_word_after_notes_changes_the_speed(self, monkeypatch):
        assert self._gaps(["abc slow abc"], monkeypatch) == [0.2, 0.2, 0.6, 0.6, 0.6]

    def test_fast_after_slow_keeps_the_slow_note_long(self, monkeypatch):
        assert self._gaps(["slow abc fast abc"], monkeypatch) == [0.6, 0.6, 0.6, 0.04, 0.04]

    @pytest.mark.parametrize("word", ["pause", "rest", "Pause"])
    def test_a_quiet_word_is_one_beat_of_silence(self, word, monkeypatch):
        assert self._gaps([f"ab {word} ab"], monkeypatch) == [0.2, 0.4, 0.2]

    def test_quiet_beats_add_up_and_follow_the_speed(self, monkeypatch):
        assert self._gaps(["slow a pause pause a fast a rest a"], monkeypatch) == [1.8, 0.6, 0.08]

    def test_a_quiet_word_plays_no_note_and_words_containing_it_still_play(self):
        from purplecomputer.code_runner import MusicCodeRunner
        played = []
        runner = MusicCodeRunner(play_key_fn=lambda k, m: played.append(k))
        asyncio.run(runner.run(["rest restart"]))
        assert played == list("RESTART")

    @pytest.mark.parametrize("word", ["pause", "rest"])
    def test_a_quiet_word_first_is_not_fixed_to_a_keyword(self, word):
        from purplecomputer.code_runner import MusicCodeRunner
        played = []
        runner = MusicCodeRunner(play_key_fn=lambda k, m: played.append(k), set_instrument_fn=lambda n: None)
        asyncio.run(runner.run([f"{word} ab"]))
        assert (played, runner.corrections) == (["A", "B"], [])


class TestArtCommandsMidLine:
    def _cells(self, line):
        from purplecomputer.code_runner import ArtCodeRunner
        canvas = _FakeCanvas()
        runner = ArtCodeRunner(canvas)
        asyncio.run(runner.run([line]))
        return canvas

    @pytest.mark.parametrize("words", ["brush up", "pen up", "lift"])
    def test_lifting_the_brush_mid_line_leaves_a_gap(self, words):
        down = "brush down" if words != "lift" else "lift"
        canvas = self._cells(f"right 2 {words} right 2 {down} right 2")
        assert canvas._painted_positions == self._cells("right 2, brush up, right 2, brush down, right 2")._painted_positions

    def test_color_then_a_move(self):
        canvas = self._cells("color mint right 2")
        assert canvas._last_key_color.upper() == "#98FF98"
        assert canvas._painted_positions == self._cells("right 2")._painted_positions


class TestBracketedRepeat:
    @staticmethod
    def _texts(line):
        from purplecomputer.code_runner import flatten_commands, parse_lines
        return [c['text'] for c in flatten_commands(parse_lines([line]))]

    def test_the_loop_ends_at_its_bracket(self):
        assert self._texts("(repeat 3 rest) abc") == ["rest"] * 3 + ["abc"]
        assert self._texts("abc (repeat 2 d) e") == ["abc", "d", "d", "e"]

    def test_groups_nest(self):
        assert self._texts("(repeat 2 (repeat 2 a) b) c") == ["a", "a", "b", "a", "a", "b", "c"]

    @pytest.mark.parametrize("line", ["(abc) d", "(repeat 2 a", "repeat 2 a)", "abc)", "(2 + 3) x 4"])
    def test_other_brackets_stay_as_they_were(self, line):
        from purplecomputer.code_runner import _split_groups
        assert _split_groups(line) is None

    def test_play_math_brackets_still_work(self):
        from purplecomputer.rooms.play_room import SimpleEvaluator
        from purplecomputer.code_runner import PlayCodeRunner
        results = PlayCodeRunner(SimpleEvaluator()).run(["(2 + 3) x 4"])
        assert len(results) == 1 and "20" in results[0]

    def test_art_color_carries_into_the_group(self):
        from purplecomputer.code_runner import ArtCodeRunner
        def painted(line):
            canvas = _FakeCanvas()
            asyncio.run(ArtCodeRunner(canvas).run([line]))
            return canvas._painted_positions
        assert painted("red (repeat 2 right 2) up 3") == painted("red right 2 right 2 up 3")

    def test_music_speed_holds_through_the_group(self, monkeypatch):
        assert TestMusicSpeed._gaps(["fast (repeat 2 a) b"], monkeypatch) == [0.04, 0.04]
