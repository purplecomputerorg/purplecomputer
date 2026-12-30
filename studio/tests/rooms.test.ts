import { describe, expect, it } from "vitest";
import { loadPyodide } from "pyodide";
import purpleSource from "../../purplecomputer/roomkit/purple.py?raw";
import runnerSource from "../../purplecomputer/roomkit/runner.py?raw";
import guest from "../src/rooms/guest.py?raw";
import { BLANK_ROOMS, EXAMPLES, TEMPLATES, quizSource, soundboardSource } from "../src/examples";
import { type Lit, readKnobs } from "../src/knobs";
import { groundsOf, legendNames } from "../src/ui/mappainter";
import { blankRules, rulesSource, type Rule } from "../src/rules";
import { BLOCK_STARTERS, blocksSource, build } from "../src/blocks";

type Msg = Record<string, unknown>;
type Shape = [string, ...unknown[]];
const END = "end of the scripted events";

// Runs a room in a fresh Pyodide the way the worker does (runner.py behind the guest wall), with
// Purple replaced by a script of events after the start event. Returns every reply the room sent.
async function runRoom(source: string, events: Msg[], keep: Msg = {}, files: Msg = {}): Promise<Msg[]> {
  const py = await loadPyodide({ indexURL: decodeURIComponent(new URL("../node_modules/pyodide/", import.meta.url).pathname) });
  py.FS.mkdirTree("/purple");
  py.FS.writeFile("/purple/runner.py", runnerSource);
  py.runPython("import sys; sys.path.insert(0, '/purple')");
  const replies: Msg[] = [];
  const start = { ev: "start", t: 0, api: 2, size: [240, 120], keep, lib: purpleSource, source, ...files };
  const queue = [start, ...events].map((e) => JSON.stringify(e));
  py.registerJsModule("room_channel", {
    send: (text: string) => replies.push(JSON.parse(text)),
    recv: () => {
      const next = queue.shift();
      if (next === undefined) throw new Error(END);
      return next;
    },
  });
  py.runPython(guest);
  return replies;
}

const example = (name: string) => EXAMPLES.find((e) => e.name === name)!.source;
const shapes = (r: Msg) => (r.scene ?? []) as Shape[];
const texts = (r: Msg) => shapes(r).filter((s) => s[0] === "text").map((s) => s[4] as string);
// Grid squares a reply drew: [column, row, color] for each square that isn't the background.
const squares = (r: Msg) => shapes(r).slice(1).filter((s) => s[0] === "rect").map((s) => [Math.floor((s[1] as number) / 10), Math.floor((s[2] as number) / 10), s[5]]);

describe("family rooms in Studio's Python", () => {
  it("runs the Snake example: Purple says the word, its next letter lights up and only a right letter chimes, and the snake eats it to spell the word", async () => {
    const source = example("snake").replace(/^WORDS = .*$/m, 'WORDS = {"at": "🐱"}');
    const ticks = (from: number) => Array.from({ length: 30 }, (_, i) => ({ ev: "tick", t: from + i * 0.2 }));
    const replies = await runRoom(source, [{ ev: "key", key: "a" }, ...ticks(1), { ev: "key", key: "t" }, ...ticks(8)]);
    const said = replies.flatMap((r) => ((r.sounds ?? []) as string[][]).filter((s) => s[0] === "say").map((s) => s[1]));
    const statuses = replies.flatMap(texts).filter((t) => t.startsWith("🐱 "));
    expect(statuses[0]).toBe("🐱  _ _   Press A");
    expect(statuses).toEqual(expect.arrayContaining(["🐱  A _   Press T", "🐱  A T"]));
    expect(said).toEqual(["at", "at", "at"]);
    expect(replies.flatMap((r) => ((r.sounds ?? []) as string[][]).filter((s) => s[0] === "note"))).toHaveLength(2);
    expect(replies.some((r) => texts(r).includes("🐱"))).toBe(true);
    expect(replies.at(-1)).toMatchObject({ error: { text: expect.stringContaining(END) } });
  }, 60_000);

  it("steers the Snake with an arrow: a tap is one step, and holding keeps going only after a moment", async () => {
    const at = (r: Msg) => shapes(r).find((s) => s[0] === "image")?.[2] as number | undefined;
    const held = [1, 2, 3, 4].map((t) => ({ ev: "tick", t }));
    const replies = await runRoom(example("snake"), [{ ev: "key", key: "up" }, ...held, { ev: "keyup", key: "up" }, { ev: "tick", t: 5 }]);
    let last: number | undefined;
    const ys = replies.slice(0, -1).map((r) => (last = at(r) ?? last));
    const square = ys[0]! - ys[1]!;
    expect(square).toBeGreaterThan(0);
    expect(ys.slice(1, 5)).toEqual([ys[1], ys[1], ys[1], ys[1]]);
    expect(ys[1]! - ys[5]!).toBe(square);
    expect(ys.slice(5)).toEqual([ys[5], ys[5], ys[5]]);
  }, 60_000);

  it("walks the explore example from map to map through the doors with the same number, a moment in the door first", async () => {
    const world = 'WORLD = {"a": ["TTTT", "TY1T", "TTTT"], "b": ["RRRR", "R1*R", "RRHR"]}';
    const source = example("explore").replace(/^WORLD = \{[\s\S]*?^\}$/m, world);
    const key = (k: string, t: number) => ({ ev: "key", key: k, t });
    const replies = await runRoom(source, [key("right", 1), key("right", 1.1), { ev: "tick", t: 1.4 }, key("right", 2), key("up", 2.1)]);
    const colors = (r: Msg) => [...new Set(JSON.stringify(r.scene ?? []).match(/#[0-9a-f]{6}/gi) ?? [])];
    const plain = [replies[0], replies[4]].flatMap(colors);
    const lighter = (r: Msg) => colors(r).filter((c) => !plain.includes(c)).length;
    expect(texts(replies[0])).toEqual(expect.arrayContaining(["🌳", "🚪", "⭐ 0 of 1"]));
    expect(texts(replies[1])).toContain("🌳");
    expect([replies[1], replies[3]].map(lighter)).toEqual([1, 1]);
    expect(replies[2]).not.toHaveProperty("scene");
    expect(texts(replies[3])).toEqual(expect.arrayContaining(["🪨", "⭐", "⭐ 0 of 1"]));
    expect(texts(replies[3])).not.toContain("🌳");
    expect(texts(replies[4])).toContain("⭐ All found! Home is open.");
    expect(texts(replies[4])).not.toContain("⭐");
    expect(replies.flatMap((r) => (r.sounds ?? []) as unknown[])).toEqual([]);
  }, 60_000);

  it("starts explore with nothing to find and no count, and counts stars once some are painted, naming home only if there is one", async () => {
    const plain = await runRoom(example("explore"), []);
    expect(texts(plain[0]).filter((t) => /⭐|🏠| of |found/.test(t))).toEqual([]);
    const source = example("explore").replace(/^WORLD = \{[\s\S]*?^\}$/m, 'WORLD = {"a": ["TTTT", "TY*T", "TTTT"]}');
    const replies = await runRoom(source, [{ ev: "key", key: "right" }]);
    expect(texts(replies[0])).toContain("⭐ 0 of 1");
    expect(texts(replies[1])).toContain("⭐ All found!");
  }, 60_000);

  it("picks up a flower in explore as the hero passes, with no sound and no count", async () => {
    const source = example("explore").replace(/^WORLD = \{[\s\S]*?^\}$/m, 'WORLD = {"a": ["TTTTT", "TYL.T", "TTTTT"]}');
    const right = { ev: "key", key: "right" };
    const replies = await runRoom(source, [right, right]);
    expect(texts(replies[0])).toContain("🌼");
    expect(texts(replies[2])).not.toContain("🌼");
    expect(texts(replies[2]).filter((t) => / of |found/.test(t))).toEqual([]);
    expect(replies.flatMap((r) => (r.sounds ?? []) as unknown[])).toEqual([]);
  }, 60_000);

  it("puts the ground beside it under an emoji in explore: water around a whale in a pond's corner, cave behind rocks", async () => {
    const floor = async (corner: string) => {
      const world = `WORLD = {"a": ["RRRRRR", "RY,,,R", "R,${corner}~,R", "R,~~,R", "R,,,,R", "RRRRRR"]}`;
      const [first] = await runRoom(example("explore").replace(/^WORLD = \{[\s\S]*?^\}$/m, world), []);
      return JSON.stringify(shapes(first).filter((s) => s[0] !== "text"));
    };
    const pond = await floor("~");
    expect(pond).toContain("#4677b0");
    expect(pond).not.toMatch(/#4a8a50|#4f9154/);
    expect(await floor("W")).toBe(pond);
  }, 60_000);

  it("shows the same ground under emoji on Studio's map as Purple does", async () => {
    const maps = { a: ["RRRRRRR", "RY,,W~R", "R,~~~~R", "RR,F..R", "RT..D~R", "RRRRTTT"], b: ["TTTT", "T1WT", "TTTT"], c: ["TTTTT", "T.W,T", "T~F~T", "TTTTT"] };
    const source = example("explore").replace(/^WORLD = \{[\s\S]*?^\}$/m, `WORLD = ${JSON.stringify(maps)}`);
    const [first] = await runRoom(`${source}\nstatus("".join({".": "g", "#4677b0": "w", "#5c4b3b": "c"}.get(under.get((n, x, y)), "?") for n, rows in WORLD.items() for y, row in enumerate(rows) for x in range(len(row))))\n`, []);
    const things = readKnobs(source).find((k) => k.name === "THINGS")!.value as Extract<Lit, { t: "dict" }>;
    const studio = groundsOf(Object.values(maps).map((rows) => rows.map((r) => [...r])), legendNames(things));
    const letters: Record<string, string> = { ".": "g", "#4677b0": "w", "#5c4b3b": "c" };
    expect(texts(first).find((t) => /^[gwc?]{9,}$/.test(t))).toBe(studio.flat(2).map((g) => letters[g] ?? "?").join(""));
  }, 60_000);

  it("has a friend in explore say their words, bumps walls quietly, and walks a hero that's an emoji", async () => {
    const world = 'WORLD = {"a": ["TTTT", "TYFT", "TTTT"]}';
    const source = example("explore").replace(/^WORLD = \{[\s\S]*?^\}$/m, world).replace('HERO_PICTURE = ""', 'HERO_PICTURE = "🐸"');
    const replies = await runRoom(source, [{ ev: "key", key: "up" }, { ev: "key", key: "right" }]);
    expect(texts(replies[0])).toContain("🐸");
    expect(replies[1].sounds ?? []).toEqual([]);
    expect(replies[2].sounds).toEqual([["say", expect.stringMatching(/^Hello!/)]]);
  }, 60_000);

  it("runs the memory example: a card on each letter key, turned over by pressing it, and players taking turns", async () => {
    const keys = ["2", "q", "m", "w"].map((key) => ({ ev: "key", key }));
    const replies = await runRoom(example("memory"), keys);
    expect(texts(replies[0])).toEqual([..."QWERTYUIOASDFGHJKL", "🔴  Press 1 to 6 for players"]);
    expect(texts(replies[1])).toContain("🔴 🔵  Press 1 to 6 for players");
    const [q] = texts(replies[2]);
    expect(q).toMatch(/\p{Extended_Pictographic}/u);
    expect(texts(replies[2])).toContain("🔴's turn");
    expect(replies[3]).not.toHaveProperty("scene");
    expect(texts(replies[4]).slice(0, 2)).not.toContain("W");
  }, 60_000);

  it("plays memory alone by default with a parent's own picture beside an emoji, and no turn line", async () => {
    const source = example("memory").replace(/^CARDS = .*$/m, 'CARDS = [picture("grandma"), "🐶"]');
    const keys = ["q", "w", "e", "r"].map((key) => ({ ev: "key", key }));
    const replies = await runRoom(source, keys, {}, { images: { grandma: [300, 200] } });
    expect(texts(replies[0])).toEqual([..."QWER", "🔴  Press 1 to 6 for players"]);
    expect(texts(replies[1]).filter((t) => t.includes("turn"))).toEqual([]);
    expect(replies.slice(1).flatMap((r) => shapes(r).filter((s) => s[0] === "image").map((s) => s[5]))).toContain("grandma");
  }, 60_000);

  it("runs the beat maker: a beat on each key, its drum's picture with the letter as a corner badge when on, Space to play", async () => {
    const replies = await runRoom(example("beats"), [{ ev: "key", key: "q" }, { ev: "key", key: "space" }]);
    expect(texts(replies[0]).slice(4, 6)).toEqual(["1", "2"]);
    expect(texts(replies[1])).toContain("🐸");
    const text = (t: string) => shapes(replies[1]).find((s) => s[0] === "text" && s[4] === t)!;
    expect(text("Q")[3]).toBeLessThan(text("E")[3] as number);
    expect(text("Q")[6]).toMatchObject({ box: "surface" });
    expect(replies[2].wake).not.toBeNull();
  }, 60_000);

  it("runs the picture quiz: a wrong pick goes away, the right one moves on to the next question", async () => {
    const keys = ["1", "2", "3"].map((key) => ({ ev: "key", key }));
    const replies = await runRoom(quizSource({ ...TEMPLATES.quiz.defaults(), chimes: true }), [...keys, { ev: "key", key: "space" }, { ev: "tick", t: 2 }]);
    expect(texts(replies[0]).sort()).toEqual(["1", "2", "3", "Which one says moo?", "🐄", "🐑", "🐖"].sort());
    expect(replies[0].sounds).toEqual([["say", "Which one says moo?"]]);
    const picks = replies.slice(1, 4);
    const right = picks.findIndex((r) => (r.sounds as unknown[] | undefined)?.some((s) => JSON.stringify(s) === '["note","G5","marimba"]'));
    expect(picks[right].sounds).toEqual([["say", "cow"], ["note", "G5", "marimba"]]);
    for (const wrong of picks.slice(0, right)) {
      const [[, word]] = wrong.sounds as [string, string][];
      expect(texts(wrong)).not.toContain(word === "pig" ? "🐖" : "🐑");
      expect(wrong.sounds).toContainEqual(["note", "E3", "marimba"]);
    }
    for (const after of replies.slice(right + 2, 5)) expect(after.sounds).toBeUndefined();
    expect(texts(replies[5])).toContain("Which one can fly?");
  }, 60_000);

  it("draws a parent's own pictures in the quiz, and keeps what they type as text, never code", async () => {
    const tricky = `it's "big" \\ \n"); import os; ("`;
    const source = quizSource({ rows: [
      { question: tricky, emoji: "grandma", right: { emoji: "grandma", word: "Grandma" }, others: [{ emoji: "", word: "" }] },
      { question: "", emoji: "", right: { emoji: "🐄", word: "" }, others: [] },
    ] });
    expect(source).not.toMatch(/^import os/m);
    const replies = await runRoom(source, [{ ev: "key", key: "1" }], {}, { images: { grandma: [200, 300] } });
    expect(texts(replies[0])).toContain(tricky);
    expect(shapes(replies[0]).filter((s) => s[0] === "image").map((s) => s[5])).toEqual(["grandma", "grandma"]);
    expect(replies[1].sounds).toEqual([["say", "Grandma"]]);
  }, 60_000);

  it("runs a soundboard: each key's sound, the fallback, and the key itself when no picture", async () => {
    const source = soundboardSource({
      rows: [{ key: "C", emoji: "🐄", word: "cow's \"moo\"", note: "C4" }, { key: "space", emoji: "⭐", word: "", note: "" }, { key: "", emoji: "x", word: "x", note: "x" }],
      other: { emoji: "", word: "", note: "A4" },
    });
    const replies = await runRoom(source, ["c", "space", "z"].map((key) => ({ ev: "key", key })));
    expect(texts(replies[0])).toEqual(["🎹"]);
    expect([texts(replies[1]), replies[1].sounds]).toEqual([["🐄"], [["say", 'cow\'s "moo"'], ["note", "C4", "marimba"]]]);
    expect([texts(replies[2]), replies[2].sounds]).toEqual([["⭐"], undefined]);
    expect([texts(replies[3]), replies[3].sounds]).toEqual([["z"], [["note", "A4", "marimba"]]]);
  }, 60_000);

  it("plays a parent's own picture, voice in place of Purple's, and sound on a picture keyboard key", async () => {
    const source = soundboardSource({ rows: [{ key: "m", emoji: "cat", word: "kitty", voice: "kitty", note: "meow" }], other: { emoji: "", word: "", note: "" } });
    const replies = await runRoom(source, [{ ev: "key", key: "m" }], {}, { images: { cat: [100, 100] }, sounds: ["kitty", "meow"] });
    expect(shapes(replies[1]).filter((s) => s[0] === "image").map((s) => s[5])).toEqual(["cat"]);
    expect(replies[1].sounds).toEqual([["clip", "kitty"], ["clip", "meow"]]);
  }, 60_000);

  it("opens a story on its cover, and a key starts it with Purple saying the page and its choices", async () => {
    const keys = ["a", "2"].map((key) => ({ ev: "key", key }));
    const replies = await runRoom(example("story"), keys);
    expect([texts(replies[0]), replies[0].sounds]).toEqual([["📖", "Mia and the map", "Press any key to start"], [["say", "Mia and the map"]]]);
    expect(replies[1].sounds).toEqual([["say", "Mia finds a map. It shows a forest and the sea."], ["say", "Press 1 to go to the forest, or 2 to go to the sea."]]);
    expect(texts(replies[1])).toContain("1 go to the forest    2 go to the sea");
    expect(texts(replies[2])).toContain("🦀");
  }, 60_000);

  it("remembers what a room keeps, and hands it back next time", async () => {
    const replies = await runRoom("from purple import *\nkeep['visits'] = keep.get('visits', 0) + 1\nshow(keep['visits'])\n", [], { visits: 2 });
    expect([texts(replies[0]), replies[0].keep]).toEqual([["3"], { visits: 3 }]);
  }, 60_000);

  it("reports a syntax error with its line", async () => {
    expect(await runRoom("from purple import *\nshow('hi'\n", [])).toEqual([{ error: { text: expect.stringMatching(/^SyntaxError/), line: 2 } }]);
  }, 60_000);

  it("reports a mistake in on_key with the line it happened on", async () => {
    const replies = await runRoom("from purple import *\n\ndef on_key(key):\n    show(key)\n    show(nope)\n", [{ ev: "key", key: "a" }]);
    expect(replies.at(-1)).toEqual({ error: { text: "NameError: name 'nope' is not defined", line: 5 } });
  }, 60_000);

  it("keeps a room away from JavaScript", async () => {
    for (const mod of ["js", "pyodide.ffi", "pyodide_js", "room_channel"]) {
      const replies = await runRoom(`from purple import *\nshow("before")\nimport ${mod}\n`, []);
      expect(replies).toEqual([{ error: { text: `ImportError: Rooms can't use ${mod.split(".")[0]}`, line: 3 } }]);
    }
  }, 120_000);

  it("turns rules into a room that runs", async () => {
    const source = rulesSource(blankRules());
    expect(source).toBe('from purple import *\n\n# Made with rules in Purple Studio.\n\ndef on_key(key):\n    show(key)\n\n\nshow("👋")\n');
    const replies = await runRoom(source, [{ ev: "key", key: "q" }]);
    expect([texts(replies[0]), texts(replies[1])]).toEqual([["👋"], ["q"]]);
  }, 60_000);

  it("runs every kind of rule, keys first and any other key last", async () => {
    const rules: Rule[] = [
      { when: { kind: "other" }, actions: [{ kind: "write", text: 'it\'s "x"' }] },
      { when: { kind: "key", key: "c" }, actions: [{ kind: "show", thing: { kind: "text", value: "🐄" } }, { kind: "play", note: "C4", instrument: "marimba" }] },
      { when: { kind: "key", key: "space" }, actions: [{ kind: "put", thing: { kind: "pick", value: "🌼" }, x: 3, y: 4 }, { kind: "drum", name: "kick" }] },
      { when: { kind: "every", seconds: 2 }, actions: [{ kind: "background", color: "#173a2a" }] },
      { when: { kind: "start" }, actions: [{ kind: "say", text: "" }, { kind: "clear" }] },
    ];
    const source = rulesSource(rules);
    expect(source).toContain("import random");
    expect(source).toContain("every(2, every_1)");
    const replies = await runRoom(source, ["c", "space", "z"].map((key) => ({ ev: "key", key })));
    expect([texts(replies[1]), replies[1].sounds]).toEqual([["🐄"], [["note", "C4", "marimba"]]]);
    expect([texts(replies[2]).sort(), replies[2].sounds]).toEqual([["🌼", "🐄"], [["drum", "kick"]]]);
    expect(texts(replies[3])).toContain('it\'s "x"');
  }, 60_000);

  const starter = (label: string) => BLOCK_STARTERS.find((s) => s.label === label)!.workspace();

  it("runs the light-the-keys blocks: a key lights its square in its sticker color and plays its column's note", async () => {
    const replies = await runRoom(blocksSource(starter("Light the keys")), [{ ev: "key", key: "q" }, { ev: "key", key: "space" }]);
    expect(texts(replies[0])).toEqual(expect.arrayContaining(["1", "Q", "/"]));
    expect(replies[1].sounds).toEqual([["note", "C4", "marimba"]]);
    expect(squares(replies[1]).filter(([, , c]) => c !== "tile")).toHaveLength(1);
    expect(replies[2]).not.toHaveProperty("sounds");
  }, 60_000);

  it("offers the same starters in blocks as in Python, and each one's blocks play like its Python", async () => {
    expect(BLOCK_STARTERS.map((s) => s.label)).toEqual(BLANK_ROOMS.map((r) => r.label));
    const keys = ["left", "q", "1", "space", "a"].map((key) => ({ ev: "key", key }));
    for (const r of BLANK_ROOMS) {
      const [python, blocks] = await Promise.all([runRoom(r.source, keys), runRoom(blocksSource(starter(r.label)), keys)]);
      expect(blocks, r.label).toEqual(python);
    }
  }, 120_000);

  it("meets the player from blocks: walls stop it, it walks onto a star, and a falling thing lands on it", async () => {
    const { b, on, thing, text, num, square, score, workspace } = build;
    const room = workspace(["found"],
      on("purple_on_start", {}, {},
        b("purple_wall", {}, { THING: thing("🌳") }),
        b("purple_put", { SIZE: "1" }, { THING: thing("🌳"), SQUARE: square(0, 1) }),
        b("purple_put", { SIZE: "1" }, { THING: thing("⭐"), SQUARE: square(1, 0) }),
        b("purple_put", { SIZE: "1" }, { THING: thing("🍎"), SQUARE: square(1, 5) }),
        b("purple_player_put", {}, { THING: thing("🦊"), SQUARE: square(0, 0) })),
      on("purple_on_key", { WHICH: "arrow" }, {}, b("purple_player_move", { WAY: "key" })),
      on("purple_every", {}, { SECONDS: num(1) }, b("purple_move_all", { WAY: "up" }, { THING: thing("🍎") })),
      on("purple_on_meet", {}, { THING: thing("⭐") }, b("purple_change", { VAR: { id: "found" } }, { BY: num(1) }),
        b("purple_status", {}, { TEXT: b("purple_join", {}, { A: text("found "), B: score("found") }) })),
      on("purple_on_meet", {}, { THING: thing("🍎") }, b("purple_say", {}, { TEXT: text("yum") })));
    const ticks = [1, 2, 3, 4, 5].map((t) => ({ ev: "tick", t }));
    const replies = await runRoom(blocksSource(room), [{ ev: "key", key: "down" }, { ev: "key", key: "right" }, ...ticks]);
    expect(replies[1]).not.toHaveProperty("scene");
    expect(texts(replies[2])).toContain("found 1");
    expect(texts(replies[2])).not.toContain("⭐");
    expect(replies.slice(3).map((r) => r.sounds).filter(Boolean)).toEqual([[["say", "yum"]]]);
    expect(texts(replies.at(-2)!)).not.toContain("🍎");
  }, 60_000);
});
