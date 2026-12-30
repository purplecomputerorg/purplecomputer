import { describe, expect, it } from "vitest";
import { EXAMPLES } from "../src/examples";
import { type Lit, loudLines, readKnobs, writeKnobs } from "../src/knobs";
import { searchEmoji } from "../src/ui/emojipicker";
import { isMap, isWorld, legendFor, lonelyNumbers } from "../src/ui/mappainter";
import { askFor, storyPages } from "../src/ui/storybuilder";
import { worldParts } from "../src/ui/worldbuilder";

const ROOM = `from purple import *

# A room.

# The seeds, by key
SEEDS = {
    "1": ("sunflower", ["🌱", "🌻"]),  # tall
    '2': ('tulip', ["🌷"]),
}
# How fast
SPEED = 0.5
SOIL = ("#7a5230",)
OK = True
seed = "1"
LATER = 3
`;

describe("knobs", () => {
  it("reads the settings at the top, with the comment above each, and stops at the first other line", () => {
    const knobs = readKnobs(ROOM);
    expect(knobs.map((k) => [k.name, k.about])).toEqual([["SEEDS", "The seeds, by key"], ["SPEED", "How fast"], ["SOIL", ""], ["OK", ""]]);
    expect(knobs[0].value).toEqual({ t: "dict", entries: [
      [{ t: "str", v: "1" }, { t: "tuple", items: [{ t: "str", v: "sunflower" }, { t: "list", items: [{ t: "str", v: "🌱" }, { t: "str", v: "🌻" }] }] }],
      [{ t: "str", v: "2" }, { t: "tuple", items: [{ t: "str", v: "tulip" }, { t: "list", items: [{ t: "str", v: "🌷" }] }] }],
    ] });
  });

  it("writes edits back in place and leaves the rest of the Python alone", () => {
    const knobs = readKnobs(ROOM);
    const speed = knobs[1].value as { v: number };
    speed.v = 2;
    const soil = knobs[2].value as { items: { v: string }[] };
    soil.items[0].v = 'say "hi"';
    const out = writeKnobs(ROOM, knobs);
    expect(out).toContain("SPEED = 2\n");
    expect(out).toContain('SOIL = ("say \\"hi\\"",)\n');
    expect(out).toContain('seed = "1"\nLATER = 3\n');
    expect(readKnobs(out).map((k) => k.name)).toEqual(["SEEDS", "SPEED", "SOIL", "OK"]);
    speed.v = 3;
    expect(writeKnobs(out, knobs)).toContain("SPEED = 3\n");
  });

  it("takes a Labels line out of the comment and splits it", () => {
    const [k] = readKnobs('from purple import *\n# The pages.\n# Labels: page, picture,words\nPAGES = {}\n');
    expect([k.about, k.labels]).toEqual(["The pages.", ["page", "picture", "words"]]);
  });

  it("gives up on anything that isn't a plain value", () => {
    expect(readKnobs('from purple import *\nA = 1\nB = f"{A}"\nC = 2\n').map((k) => k.name)).toEqual(["A"]);
    expect(readKnobs("from purple import *\nA = [1, 2] + [3]\n")).toEqual([]);
  });

  it("finds knobs in every starter room, and writing them back changes nothing", () => {
    for (const e of EXAMPLES) {
      const knobs = readKnobs(e.source);
      expect(knobs.length, e.name).toBeGreaterThan(0);
      expect(writeKnobs(e.source, knobs), e.name).toBe(e.source);
    }
  });

  it("finds the words a story says out loud, leaving out its pictures, page names, and choices", () => {
    const lines = loudLines(EXAMPLES.find((e) => e.name === "story")!.source);
    expect(lines[0]).toBe("Mia and the map");
    expect(lines).toHaveLength(5);
    expect(lines).toContain("Press 1 to go to the forest, or 2 to go to the sea.");
    expect(lines.filter((l) => /^(start|forest|sea)$|🗺️|^go to/.test(l))).toEqual([]);
    expect(loudLines(EXAMPLES.find((e) => e.name === "explore")!.source)).toEqual([
      "Hello! There's a cave through the door.", "Quack! I love this pond.", "Splash! The water is lovely today.", "Hop, hop! Pick any flowers you like.",
      "Squeak! The door goes back outside.", "Yawn! I was having a nap."]);
  });

  it("offers only the fun settings of each starter room", () => {
    const names = Object.fromEntries(EXAMPLES.map((e) => [e.name, readKnobs(e.source).map((k) => k.name)]));
    expect(names).toEqual({
      explore: ["WORLD", "THINGS", "GROUND", "HERO", "HERO_COLORS", "HERO_PICTURE", "SPEED", "FIND_SOUND", "DOOR_SOUND", "BUMP_SOUND", "HOME_SOUND"],
      garden: ["SEEDS", "SOIL", "PLANT_SOUND", "GROW_SOUND"],
      beats: ["DRUMS", "SPEED"],
      memory: ["CARDS", "FLIP_SOUND", "MATCH_SOUND"],
      story: ["TITLE", "PAGES", "PAGE_SOUND"],
      snake: ["WORDS", "BODY", "SPEED", "LONGEST"],
    });
  });

  it("reads and writes the pack's pictures beside emoji, and a legend can hold them", () => {
    const source = `THINGS = {"T": picture( "oak" ), "*": "⭐"}\nCARDS = ["🐶", picture('biscuit')]\nMAP = ["T*T", "...", "T.T"]\n`;
    const knobs = readKnobs(source);
    expect(knobs.map((k) => k.name)).toEqual(["THINGS", "CARDS", "MAP"]);
    expect(knobs[1].value).toEqual({ t: "list", items: [{ t: "str", v: "🐶" }, { t: "picture", v: "biscuit" }] });
    expect(writeKnobs(source, knobs)).toBe(source);
    (knobs[1].value as { items: Lit[] }).items[0] = { t: "picture", v: "mochi" };
    expect(writeKnobs(source, knobs)).toContain('CARDS = [picture("mochi"), picture("biscuit")]');
    expect(legendFor(knobs[2].value, knobs.map((k) => k.value))).toBe(knobs[0].value);
  });

  it("leaves out emoji already in the list, so an emoji setting never repeats one", () => {
    expect(searchEmoji("dog").map((r) => r.emoji)).toContain("🐶");
    expect(searchEmoji("dog", 32, ["🐶"]).map((r) => r.emoji)).not.toContain("🐶");
    expect(searchEmoji("", 32, ["🐶"]).map((r) => r.emoji)).not.toContain("🐶");
    expect(searchEmoji("🐶", 32, ["🐶"])).toEqual([]);
  });

  it("paints a map of even rows, using a dict of one-letter keys as its legend", () => {
    const knobs = readKnobs('THINGS = {"T": "🌳"}\nMAP = ["TTT", "T.T", "TTT"]\n');
    expect(knobs.filter((k) => isMap(k.value)).map((k) => k.name)).toEqual(["MAP"]);
    expect(legendFor(knobs[1].value, knobs.map((k) => k.value))).toBe(knobs[0].value);
    const uneven = readKnobs('X = ["abc", "abcd", "abc"]\n')[0].value;
    expect(isMap(uneven)).toBe(false);
  });

  it("paints a world of named maps, each number joining two squares", () => {
    const source = EXAMPLES.find((e) => e.name === "explore")!.source;
    const knobs = readKnobs(source);
    const world = knobs.find((k) => k.name === "WORLD")!;
    expect(isWorld(world.value)).toBe(true);
    expect(legendFor(world.value, knobs.map((k) => k.value))).toBe(knobs.find((k) => k.name === "THINGS")!.value);
    expect(lonelyNumbers(world.value)).toEqual([]);
    const cave = (world.value as Extract<Lit, { t: "dict" }>).entries[1][1] as { items: Extract<Lit, { t: "str" }>[] };
    cave.items[1].v = cave.items[1].v.replace("1", ",");
    expect(lonelyNumbers(world.value)).toEqual(["1"]);
    const out = writeKnobs(source, knobs);
    expect(out).toContain('    "Cave": [\n        "RRRRRRRRRRRRRRRRRRRRRRRRRR",\n        "R,,,,,,,RR');
    expect(readKnobs(out).find((k) => k.name === "WORLD")!.value).toEqual(world.value);
  });

  it("opens the story and world starters in their own builders, and an older story in the plain knobs", () => {
    const knobs = (name: string) => readKnobs(EXAMPLES.find((e) => e.name === name)!.source);
    expect(storyPages(knobs("story"))?.entries).toHaveLength(3);
    expect(worldParts(knobs("explore"))?.things.entries).toHaveLength(15);
    expect(storyPages(knobs("explore"))).toBeNull();
    expect(worldParts(knobs("story"))).toBeNull();
    expect(storyPages(readKnobs('PAGES = {"start": ("🏡", "Hi. Press 1.", {"1": "end"}), "end": ("🌙", "Bye.", {})}\n'))).toBeNull();
    expect(storyPages(readKnobs('PAGES = {"start": ("🏡", "Hi.", {"go": "end"}), "end": ("🌙", "Bye.", {})}\n'))).toBeNull();
    expect([askFor(["go home"]), askFor(["a", "b", "c"]), askFor([])]).toEqual(["Press Space to go home.", "Press 1 to a, 2 to b, or 3 to c.", ""]);
  });
});
