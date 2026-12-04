# Time Travel history: day files

Status: Active (built December 2026 and every VM scenario passes; what only a real laptop can show is still to do, see As built)

## Problem

Each room's history is one file capped at 2 MB (`MAX_FILE_BYTES`). Past the cap the older half is thinned, then dropped, so Time Travel reaches back about two weeks on a busy machine no matter how much disk there is. Opening a room parses the whole file.

## Goals

- Rooms open fast, whatever the history.
- Time Travel is fast for today and yesterday, and can still reach about three months back.
- Nothing a kid made disappears by surprise. No detail is ever removed from a day that is kept.
- History can never fill the disk, the Key, or the RAM a reinstall copies it through.

## Measured (December 2026)

Simulated Art play through the real `RoomTimeline`, on a recent desktop-class CPU (a slow laptop is roughly 5 times slower, a 32-bit Atom roughly 15 to 20 times; those factors are estimates, not measurements).

| Play | Size per hour | Parse a 2 hour day | gzip | Thinned by the current rule |
|---|---|---|---|---|
| Extreme (held-key strokes nearly nonstop) | 4.9 MB | 158 ms | 6.8x smaller | 1.4x smaller |
| Normal (dabs and short strokes, half resting) | 0.92 MB | 26 ms | 7.2x smaller | 1.6x smaller |
| Light (a few keys, long looks) | 0.10 MB | 3 ms | 8.8x smaller | 1.5x smaller |

What that decided:

- **Thinning is dropped.** It removes 9 steps in 10 but only about a third of the bytes, because the merged steps still carry every cell that changed. Compression saves seven times the space and loses nothing.
- **Lines are parsed only when needed.** Parsing a whole extreme day would take about a second on a slow laptop and several on an Atom. Reading the file and replaying from its last snapshot took 10 ms here (9 ms read, 1.6 ms replay) for the same day.
- **Budgets are in bytes on disk**, most of them compressed, so 32 MB holds roughly 220 MB of history.
- Both built images give `/run` 10% of RAM (`RUNSIZE=10%` in each image's `initramfs.conf`, read from the squashfs).

## Design

**Storage.** `timeline/<room>/<counter>-<date>.jsonl`, for example `0042-2026-12-03.jsonl`. Same step format as now (snapshot, delta, tag lines), append-only, each file starting with a snapshot. A finished day is the same file gzipped, `0042-2026-12-03.jsonl.gz`. This and saves are the only copies of room state.

- The counter decides order and which file is oldest. The date is only a label. These laptops have no network and often a dead clock battery, so a date cannot be trusted for ordering.
- A new file starts when a step is recorded and the local date differs from the newest file's date, in either direction. Opening a room without changing it creates nothing.
- Tags (a save's digest, `JUMP_TAG`) are appended to the newest file, whatever its date.
- If the newest file is empty or has no snapshot (a power cut as a day began), the room opens from the file before it.

**One `RoomTimeline` per file, holding lines.** The class stays a single-file history. It keeps each step as its raw line, with the step's time read off the end of the line, and parses a line only when replaying through it. `state_at` replays from the nearest snapshot as now. The live timeline is the room's newest file.

**Opening a room** reads its newest file and replays from the last snapshot.

**Bad lines.** A line that does not parse is skipped, wherever it is, and the file is left alone. An append always starts on a fresh line: if the file does not end in a newline (a power cut mid-write, or a write that failed part way), a newline goes first. So a torn step costs that one step and nothing after it. Today the next step is glued onto the fragment and everything after is ignored on the following load, which the thinning rewrite on load hides by accident.

**Detail.** Every recorded step is kept, in every day that is kept.

**Time Travel views one file at a time.** It starts on the live timeline. Stepping left past the first step opens the previous file read-only at its last step; stepping right past the end opens the next. Sessions, landmarks and stars are computed for the file on view with the code that exists. Memory is bounded to one day plus the live one. The track's stretches come from the dates in the file names; the stretch on view is drawn from its own steps as now, the others at a fixed width.

**Shift with an arrow jumps between big moments.** The big moments are the landmarks that exist now: the end of each play session (`SESSION_GAP_S`), each saved step, and the step before each `JUMP_TAG` (a clear, an opened save, a Time Travel landing), plus the very first step.

- A tap is one step. A plain hold keeps stepping at `SCRUB_STEPS_S` (8 a second) with no speeding up and no jumps, across files: a kid leaning on an arrow watches the picture undraw and never loses their place.
- Shift and a tap goes to the next landmark. A tap of Shift first (sticky Shift) counts, and lasts for that one press and its whole hold.
- Shift and a hold goes from landmark to landmark, across files. It rests `SCRUB_REST_S` (0.7 s) on the first and less on each one after, down to `SCRUB_REST_MIN_S` (0.35 s). The numbers are guesses to tune by watching kids.

The first build had a plain hold speed up and then jump; on a laptop that read as too fast for a kid, so the jumps moved behind Shift. The bar's hint names it. Rough reach: 150 to 300 landmarks in two months of regular play, so about one to two minutes of holding with Shift.

**Tidy, once after startup, off the main thread.** It only touches files that are not a room's newest, so play never waits on it and never races it. Over every kid's and room's history:

1. Compress every finished day: write `X.jsonl.gz.tmp`, rename it to `X.jsonl.gz`, remove `X.jsonl`. If both exist, remove the plain one. Leftover `.tmp` files are removed.
2. While the total on disk is over `HISTORY_BUDGET` (32 MB installed, 4 MB on a live Key), the biggest room history loses its oldest file.

Never touched: a room's newest file (it is the room's current state, even if months old), and saves. Time Travel treats a file that has vanished or changed name as a reason to list the folder again.

**Migration.** For each kid's folder, split each old `timeline/<room>.jsonl` into day files by `t` (unstamped steps go in the first file), built in a temp folder and renamed into place, then delete the old file. An interrupted migration runs again from the old file. Tidy compresses the result.

**Warning on a known downgrade.** The update screens already compare the Key's build with the laptop's (`old_install.key_is_newer`, from `/etc/purple-version`). When both build dates parse and the Key's is strictly earlier, the screen says so and adds that work made with the newer Purple might not show up afterwards. When the versions do not say for sure (missing file, no date, same day), nothing extra is shown. This helps from this build on: Keys made before it cannot warn about day files. Wording as first drafted (the shipped line is `old_install.OLDER_KEY`): "This Key has an older version of Purple. Some things made with the newer one might not show up after updating."

## Decisions (December 2026)

- Thinning is dropped; finished days are compressed.
- Old days keep every step, so a tap in an old day moves one recorded step.
- The Key budget is 4 MB, lowered if the `key-fill` VM scenario (a slowed Key) shows a stall.
- The move to day files is one way; a known downgrade gets the warning above.

## As built

Code: `purplecomputer/timeline.py` (storage, tidy, migration), `app.py` (Time Travel across days, the hold), `panels.py` (the bar), `old_install.py` (the downgrade line). Where the build differs from the design below, this section wins:

- **The bar's widths** come from file names alone: a stretch's weight is `1 + log2(files in it)`, doubled for today, so drawing it reads no older file.
- **The hold's rest** shortens per jump, not per second held: `SCRUB_REST_S * SCRUB_REST_SHRINK ** jumps`, never under `SCRUB_REST_MIN_S`.
- **After a torn or failed append** the next step is written as a full snapshot, so nothing later depends on the lost line.
- **Migration, two more cases.** An old file with nothing usable is renamed `<room>.jsonl.unread` and left alone. If a room already has day files and an old single file turns up again with a different latest state (an older Purple ran on this laptop and wrote it), its days are added after the existing ones; with the same latest state it is just removed.
- **The downgrade line** also compares plain numbered versions (`v2.0.1371`), since current builds carry no date. A dated version next to a numbered one says nothing.
- **Tidy's thread did not need a lower priority.** Frames while it compresses measured the same as frames alone, on one CPU and under a 25% CPU quota (table below).

Tests: `tests/test_timeline.py`, `tests/test_timeline_tidy.py`, `tests/test_history_speed.py`, and the update cases in `tests/test_old_install.py` and `tests/test_install_keep.py`.

Measured with `just python scripts/bench_history.py` on the dev server (a slow laptop is several times slower; run it there too):

| What | Time |
|---|---|
| Open a room, newest day 1 MB / 10 MB | 2 ms / 14 ms |
| Open a room with 90 older days | 2 ms |
| Show one step of a 10 MB day, typical / slowest | 0.9 ms / 7 ms |
| First reach into a compressed 1 MB / 10 MB day | 4 ms / 26 ms |
| Compress a 1 MB / 10 MB day | 25 ms / 255 ms |
| Tidy 90 finished 1 MB days; tidy with nothing to do | 2.2 s in the background; 2 ms |
| Migrate a 2 MB single-file history | 29 ms |
| Pack a Key at its budget plus a 10 MB day in play | 0.43 s, 5.8 MB of a 33.6 MB slot |
| Hold back through 90 days | 91 stops, slowest 34 ms |
| A frame alone / while tidy compresses, 99th percentile | 4.0 ms / 4.0 ms (one CPU: 4.0 / 4.3; 25% of one CPU: 4.2 / 4.6) |

In a VM (`just history-vm`, which is `scripts/history_vm.py`), every scenario passes on a fast build with both images (3 December 2026):

- `run-size`: `/run` is 10% of RAM on both images at 2 GB, 1 GB and 768 MB.
- `reinstall-keep`: 44 MB (64-bit) and 42 MB (32-bit) of history at its budget plus saves arrived byte for byte on 768 MB of RAM.
- `power-cut`: seven cuts after 4 to 50 seconds of painting; Art opened every time and its history read back to the first step. A cut can lose about the last half minute of steps, as before this change (PUR-189).
- `key-pull`: seven pulls timed inside the save; the Key always gave back at least its last whole copy.
- `dead-clock`: boots dated out of order left day files in play order and nothing recent was removed.
- `key-fill`: a Key at three times its budget was trimmed to 3.5 MB, kept its newest day, and a save at the budget took 1.9 s on a 4 MB/s port.
- `slow-start`: on one CPU held to 30% with a 4 MB/s disk, three 10 MB days were compressed 13 s after play began, and the first frame was no later (89 s against 98 s with nothing to compress).
- `bench-guest`: on the shipped Python of both images a room with a 10 MB day opens in 15 ms, a 10 MB day compresses in about 250 ms, and frames stay under 4 ms while it does.

## Why these budgets

- 32 MB installed: a "keep" reinstall copies the old `~/.config/purple` into `/run/purple-keep` (RAM) when the parent menu probes for an old install (`install.sh`, `save_old_purple`). If that copy fails the kid's work cannot be kept. `/run` is 10% of RAM: about 70 MB on the smallest 32-bit laptop that live boots (`LIVE_MIN_KB`, 700 MB), 100 MB at 1 GB, 190 MB at 2 GB. Saves and packs go through the same copy. One number for every laptop, sized for the small ones. At the measured sizes it holds about 240 hours of normal play or 45 hours of extreme play.
- 4 MB on the Key: every Key save repacks and rewrites the whole folder a few seconds after play pauses (`key_save.py`), and compressed days do not shrink again in the pack. Today's worst case is about 1.5 MB written per save, so this is somewhat more per write, for about 30 hours of normal play. Check the write time in a VM with a throttled USB drive before raising it.
- A room's newest file is outside the budget and uncompressed. An extreme day is about 10 MB, which packs to about 1.4 MB.

## Removed

`MAX_FILE_BYTES`, `_compact` and its halving, `coarsen`, `_rewrite`, `TIMELINE_FINE_FOR_S`, `COARSE_PAUSE_S`, `COARSE_EVERY_S`.

## Unchanged

Step format, step timing (`TIMELINE_DEBOUNCE_S`, `TIMELINE_MAX_WAIT_S`), sessions and landmarks, saves, Key packing, install carry-over (whole-folder copies; the installer's `*/timeline/*.jsonl` check matches a room's newest file in the new layout).

## Decided against

- Thinning old days: measured at 1.4x to 1.6x smaller, against 7x for compression, and it was the one step that removed detail.
- A separate current-state file per room: a second copy of the truth, and an extra write on every pause.
- A free-disk floor: if the disk is low for another reason it would delete history without fixing anything. The budget alone bounds history.
- Cutting a file back at a torn line: skipping the line does the same job without deleting anything.
- An index file, fsync on append, tidying during play.
- Session files: every file starts with a full snapshot, so several hundred sessions would spend the budget on snapshots, and today's play would span several files. Sessions stay what they are now, worked out from pauses inside a day's file.
- A held arrow going day by day, or Up and Down jumping a stretch: landmarks are the better stops and need no new keys.

## Tests

All of this runs headless in `tests/` with `tmp_path` and a patched clock (`time.time`), as `tests/test_timeline.py` does now. Budgets are passed in small (a few KB) so no test writes megabytes. Existing tests for the removed behaviour (2 MB cap, halving, coarsening) are deleted, not adapted.

### Day files

- First step in an empty room creates `0001-<date>.jsonl` starting with a snapshot.
- Steps on the same date append to the same file; no second file.
- A step on a later date starts the next counter, and that file starts with a full snapshot equal to the tip.
- Opening a room and changing nothing on a new date creates no file.
- A restart on the same date appends to the same file (no new snapshot unless deltas outweigh the last one).
- Play that crosses midnight: the step after midnight starts a new file; the state on both sides is right.
- A tag (save, jump) with no change on a new date lands in the newest file, and reloads as a tag on its last step.
- The counter continues after the lowest files were deleted (no reuse of a number).
- Stray files in the folder (a name that does not parse, an empty file, a subfolder) are ignored and never deleted.
- An empty or snapshot-less newest file: the room opens from the file before it, and the next step starts with a snapshot.
- Dev mode without `PURPLE_TIMELINE_DIR` stays RAM-only and writes nothing.
- Every step's time is read correctly off its line, for snapshot and delta lines, with and without tags following, and for old lines with no `t`.
- A cell value containing `"t":` or a newline-like escape does not confuse the time reader or the line split.

### Clocks

- Clock jumps back years between sessions: a new file with a higher counter and an older date; it is still the newest; the room opens to it.
- Clock jumps back, then forward again: order stays the order of writing.
- After a backward jump, tidy removes the lowest counter, not the earliest date.
- Two files with the same date and different counters (clock reset twice to the same day) both load and both show.
- Steps whose `t` goes backwards inside one file: sessions, landmarks and the bar do not crash or loop.
- A file whose date is in the future relative to now: the label code returns something sane.
- Old steps with no `t` (from before stamping) survive migration and show as "Earlier".

### Power cuts and bad data

- Torn last line, then reload: only that step is lost, and the file is not modified by loading.
- Torn last line, record more steps, reload: every later step is present and the state is exact (the regression that prompted the rule).
- Torn line with half a JSON object, half a multi-byte character, and a run of NUL bytes: all handled the same.
- A file ending without a newline gets one before the next append; a file ending with one does not get a blank line.
- A bad line in the middle of a file: skipped; steps before and after it load; the state from the next snapshot on is exact.
- A line that looks whole but does not parse (two steps glued together): skipped when replayed, no exception reaches the room.
- Torn tag line (`{"k":`): the step it would have tagged survives untagged.
- A zero-byte newest file after a power cut: the room opens from the file before.
- A truncated `.gz` (cut short on disk): the days around it still show; nothing crashes; it is not deleted except as the oldest file over budget.
- Both `X.jsonl` and `X.jsonl.gz` present at startup: the plain one is removed, the day loads once.
- A leftover `X.jsonl.gz.tmp`: removed, and the plain file still loads.
- Appending fails (`OSError`, simulated disk full or read-only): play continues, nothing raises, and the next successful append leaves a file that reloads.
- A partial write from a full disk followed by later successful writes: the partial line is skipped on reload and the room opens.

### Opening a room

- Opens to exactly the last recorded state, for Art, Blocks, Play, Music and Write (state round trip per room).
- Only the newest file is read: a room with 90 older files opens without reading them (make the older files unreadable).
- Only the lines from the last snapshot on are parsed (count `json.loads` calls).
- A room last touched months ago, with other rooms busy since, still opens to its state.
- A kid's room opens from that kid's folder, never the first kid's.

### Tidy

- Every finished day ends up compressed; a room's newest file never is, however old.
- A compressed day reads back line for line identical to the plain file it replaced.
- Under budget: nothing is deleted, however old the files.
- Over budget: the oldest file of the biggest history goes, one at a time, until under budget.
- A room's newest file is never deleted, even when it alone exceeds the budget.
- A room with one file is untouched whatever the budget.
- The biggest history gives first: a small room keeps everything while a heavy one is trimmed.
- The budget counts every kid's and every room's files together; a second kid's heavy history can be the one trimmed.
- Saves are never counted against the budget and never touched.
- Budget zero and a budget far above the total both behave (trim to newest files only; delete nothing).
- Tidy is idempotent: a second run right after changes nothing.
- Tidy ends when only newest files remain, even if still over budget (no endless loop).
- Killed after each single file operation in turn (write temp, rename, remove): the next tidy finishes cleanly and every step of every kept day is still there.
- Compressing or deleting fails with `OSError`: the pass carries on with the next file and the app is unaffected.
- A step recorded while tidy runs lands in the newest file, which tidy never opens.
- A new day starting while tidy runs (yesterday's file stops being newest mid-pass): nothing is lost; the file is compressed on the next startup.
- Time Travel open while tidy renames the file on view, or deletes the one it is about to open: no crash, the walk continues.
- The live Key gets the Key budget and an installed laptop the installed budget (`is_live_boot`).

### Migration

- One old `timeline/<room>.jsonl` spanning several dates becomes one file per date, in order, each starting with a snapshot, and the old file is gone.
- Replaying the new files gives the same state at every step as replaying the old file.
- Tags survive on the right steps; a tag at a day boundary stays with its step.
- Unstamped steps go in the first file.
- An old file with a torn tail migrates everything before the tear.
- An old file that is empty or has no snapshot yields no folder and no crash.
- Interrupted migration (temp folder exists, old file exists): running again gives the same result as a clean run.
- Both the new folder and the old file exist (killed after the rename, before the delete): the old file is removed and nothing is duplicated.
- Every kid's folder is migrated, not only the playing kid's.
- A migrated history over budget is trimmed by the tidy that follows, and each room still opens.
- Real fixtures: a file at today's 2 MB cap that has been through the old compaction, and one from before `t` stamps existed.

### Time Travel across files

- Opens on the live file's last step.
- Stepping left past the first step of a file shows the last step of the file before; stepping right past the end shows the first step of the next.
- At the very first step of the oldest file, left does nothing; at now, right does nothing.
- The state shown at each step across a boundary equals a straight replay of all files.
- Only the live file and one viewed file are held at once (walk back through many files and check).
- Esc from an old file returns the room to now, unchanged.
- Enter on an old step makes it the room's state as a new step in the newest file, tagged `JUMP_TAG`, with what was there one step back.
- Typing, Space and Backspace on an old step land the same way and carry on.
- A file deleted or unreadable while Time Travel is open is skipped without a crash.
- Nothing is recorded while travelling, and no file is created by looking.
- Tab still turns the Blocks view on an old file.
- Stars: a step in an old file that matches a save still kept shows a star; one whose save was deleted does not.
- Opening a save from the library while history spans many files works as now.

### The bar

- Stretches come from the file names: today, yesterday, days, weeks, months, merged to at most `MAX_STRETCHES`. Drawing the bar reads no older file.
- One file, two files, exactly `MAX_STRETCHES` files, and 90 files all draw.
- A compressed file and a plain file of the same day get the same width (width comes from the step count, not the bytes on disk).
- The marker sits in the right stretch for the viewed file and moves monotonically while stepping left.
- Several files inside one stretch ("3 weeks ago"): the marker still advances through that stretch.
- Files with backwards dates do not reorder the track or crash it.
- Renders at the smallest supported screen size (headless preview) without overlap.

### Holding an arrow, with and without Shift

- A plain hold steps at a steady pace, never rests on a landmark, and crosses file boundaries.
- With Shift, each press and each move of a hold lands exactly on the next landmark: no step between two landmarks is ever shown.
- The Shift hold's rest shortens with each move and never goes below `SCRUB_REST_MIN_S`.
- A Shift hold crosses file boundaries and keeps landing on landmarks in the older file.
- Landmarks on both sides of a boundary (yesterday's last step, today's first) do not make the hold stall or rest twice on the same picture.
- Holding right with Shift from an old file returns landmark by landmark and stops at now.
- A plain tap always moves one step, in old files too.
- Key repeats do not add steps while a hold drives (existing test, kept).
- A file with one step, and a history with one landmark, do not divide by zero or spin.
- Holding left at the oldest step and right at now stop cleanly.
- Releasing mid-rest leaves the picture on show.

### The Key

- With history at the Key budget, the packed folder (real `pack()` from `scripts/purple-key-save.py`) is far below `SLOT_BYTES`, using painting-like data, not zeros.
- An extreme day as the newest file plus history at budget plus a hundred saves still packs below `SLOT_BYTES`.
- Restore then first startup: old-format history in a restored folder migrates, and the next pack holds the new layout.
- After tidy on a Key-sized budget, a pack and unpack round trip gives a folder whose rooms open to the same state.
- Tidy changing files tells the Key to save again, so the stick does not keep a stale, larger copy.
- `FULL` from the writer still shows "The USB is full" and does not stop recording.

### Downgrade warning

- Key older than the laptop, both build dates present: the warning line shows.
- Key newer, the same version, the same day with only one side carrying a time, a version with no date, a missing version file on either side: no warning.
- No old Purple on the laptop: no warning.
- The update screen with the warning fits at the smallest screen size (headless preview), in ALL CAPS mode too.
- `key_is_newer` keeps its existing answers (existing tests unchanged).

### Reinstall

- `install.sh --probe` finds work in the new layout (`timeline/<room>/<file>.jsonl`), and in a kid's folder (extends `tests/test_install_keep.py`).
- A kept config with day files, compressed files and saves carries over byte for byte.
- A config from before this change carries over and migrates on first start.
- History at the installed budget plus saves stays under the `/run` size of the smallest laptop that live boots (a size assertion with the numbers written in the test).

### Whole-system checks

- Random play (hundreds of seeded runs of record, tag, date change, clock jump, restart, torn tail, retention): after every operation, the room's replayed state equals a plain in-memory model, and no kept landmark is missing.
- Three simulated months of daily play under the installed budget: total stays under budget after every tidy, no step of a kept day is ever missing, the room always opens to the last state.
- The same on the Key budget: total stays under budget, and only whole oldest days ever go.
- Two kids and five rooms sharing one budget: no room ever opens empty.
- `just lint`, and the existing room state round-trip tests, unchanged.

### Speed, as scripts that run again

Two layers, both automated:

**`scripts/bench_history.py`** (`just python scripts/bench_history.py`, with `--json` to save a run and `--compare old.json` to show what moved). It generates the three play patterns from the Measured table through the real code, in a temp folder, and prints one table:

- Size per hour, compressed size, and compression ratio for each pattern, so the budgets can be re-derived whenever the step format changes.
- Opening a room whose newest file is 1 MB and 10 MB.
- Opening a room with 90 files present (must not grow with the number of files).
- Opening Time Travel on a 10 MB day, one `state_at` in it, and a full hold across 90 days.
- First reach into a compressed 1 MB and 10 MB day.
- Compressing a 1 MB and a 10 MB day: wall time and CPU time.
- A whole tidy pass over 90 unfinished days, and one with nothing to do.
- Migrating a 2 MB old-format file.
- Packing a Key-budget folder with the real `pack()`, and the packed size.
- Frame times of the app's loop while tidy compresses a 10 MB day in the background (headless harness): the slowest and the 99th percentile frame, with and without tidy running.
- The same frame test pinned to one CPU (`os.sched_setaffinity`), which is the single-core case, and again with the process under a CPU quota when `systemd-run --user -p CPUQuota=` is available, to stand in for a slow laptop.

**`tests/test_history_speed.py`** runs the same functions on smaller data with generous limits, so it fails only on a real regression: room open does not grow with file count, opening parses only from the last snapshot, a frame during tidy stays under a set limit on one CPU, tidy with nothing to do reads no file contents.

The one-CPU frame test showed tidy taking no frames, so its thread runs at normal priority; the test stays as the guard.

### In a VM, before shipping

One script, `scripts/history_vm.py` (`just history-vm`, `--list` names the scenarios), boots the built image under QEMU with KVM and runs every scenario below without hands. Each laptop starts from the ISO's own kernel with a root shell on the serial port (`systemd.debug_shell=ttyS0`); an installed disk gets the same shell from a unit the script adds to that test disk. It prints pass or fail per check and runs again after any later change. These depend on RAM size, the clock and the order of events, not on the laptop itself:

- `run-size`: `/run` with 2 GB, 1 GB and 768 MB of RAM (the least a 32-bit laptop live boots with), on the 64-bit and the 32-bit image, to confirm the 10% figure behind the budgets.
- `reinstall-keep`: update with "keep" on the least RAM, both images, with history at the installed budget plus 10 MB of saves: every file arrives on the new install byte for byte.
- `power-cut`: the QEMU process killed mid-stroke, `--rounds` times, at random moments. Art opens each time and its history reads back to the first step.
- `key-pull`: `device_del` on the Key during a save. The next boot restores the last whole copy.
- `dead-clock`: boot with `-rtc base=2015-01-01`, play, boot with the real date, play, boot with the old date again. Order holds and nothing recent is trimmed. (systemd refuses dates before its own build, so the "old" boots land a few weeks back, which is still out of order.)
- `key-fill`: a Key holding three times its budget on a slowed port: the next start trims the oldest days, the save fits, and its time is printed.
- `slow-start`: one virtual CPU under a 30% quota and a 4 MB/s disk, with four 10 MB days waiting to be compressed: time to Purple's first frame against the same laptop with nothing to tidy. Good for catching a stall, not for exact timings.
- `bench-guest`: `scripts/bench_history.py` inside the guest, on both images, so the numbers come from the shipped Python and libraries.

### Only on real hardware

- Room open time and Key pack time on a real slow laptop (an Atom netbook if there is one). A throttled VM does not reproduce an old CPU's or an old USB port's real speed.
- One power pull on a real disk. A killed VM loses what the guest had not written yet, which is the common case, but not what a real drive may drop from its own cache.
- A kid holding left through a few weeks: is `SCRUB_REST_MIN_S` too fast to follow, and does anyone conclude old days have only one picture?

## Known gaps


- 32-bit laptops under 700 MB of RAM install straight from the boot script, which never keeps old work. That is how it is now, and this plan does not change it.
- Speed on a real 32-bit Atom is not measured; the factors under Measured are estimates.
- Keys made before this build cannot warn about a downgrade. Reinstalling one of them over this build with "keep" would show rooms as empty (the files stay on disk, unread).
- Saves are never trimmed and share the Key's 32 MB slot with history, so a Key with very many saves can still report "The USB is full", as now.
