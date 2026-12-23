// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Clip } from "../src/audio";
import { readKnobs } from "../src/knobs";

const clipOf = (n: number): Clip => ({ samples: new Float32Array([n]), rate: 22050 });
const purples = clipOf(0.9);
let next = clipOf(0.1);
vi.mock("../src/roomvoice", () => ({ roomLine: vi.fn(async () => purples) }));
vi.mock("../src/speakable", () => ({ speakable: async (text: string) => text }));
vi.mock("../src/audio", async (real) => ({
  ...(await real<object>()), play: vi.fn(), tidy: (c: Clip) => c, normalize: (c: Clip) => c, decodeToClip: async () => next,
  Recorder: class { active = false; async start() { this.active = true; } async stop() { this.active = false; return new Blob(); } },
}));
const { play } = await import("../src/audio");
const { draft, isQuiet, phraseFor, putPhrase, replaceDraft } = await import("../src/state");
const { knobsForm, spoken } = await import("../src/ui/knobsform");
const { soundIn } = await import("../src/ui/rulesform");
const { soundPicker } = await import("../src/ui/record");

const settle = () => new Promise((r) => setTimeout(r, 0));
const $ = <T extends HTMLElement>(sel: string) => document.querySelector<T>(sel)!;
const button = (text: RegExp) => [...document.querySelectorAll("button")].find((b) => text.test(b.textContent ?? ""))!;
const mic = () => $('[aria-label="Record a sound"]');
const heard = () => vi.mocked(play).mock.lastCall?.[0];
async function record(clip: Clip) {
  next = clip;
  mic().click();
  await settle();
  mic().click();
  await settle();
}

beforeEach(() => { replaceDraft(); vi.mocked(play).mockClear(); document.body.replaceChildren(); });

describe("words a room says, in the family's voice", () => {
  const room = (...lines: string[]) => `# Said out loud.\nLINES = ${JSON.stringify(lines)}\n`;
  function box(text: string, ...others: string[]) {
    const v = { t: "str" as const, v: text };
    draft.rooms = [{ name: "r", source: room(text, ...others), made: null, kept: true }];
    const el = document.createElement("textarea");
    el.value = text;
    el.addEventListener("input", () => { v.v = el.value; draft.rooms[0].source = room(v.v, ...others); });
    document.body.append(spoken(el, v));
    return (to: string) => { el.value = to; el.dispatchEvent(new Event("input")); };
  }

  it("plays the new recording after recording again", async () => {
    box("Hello");
    button(/Your voice/).click();
    const [first, second] = [clipOf(0.1), clipOf(0.2)];
    await record(first);
    await record(second);
    $('[aria-label="Hear your recording"]').click();
    expect([heard(), phraseFor("Hello")?.clip, draft.phrases.length]).toEqual([second, second, 1]);
  });

  it("keeps the recording as the words change, even through an empty box", async () => {
    const type = box("Hello");
    button(/Your voice/).click();
    const mine = clipOf(0.1);
    await record(mine);
    ["Hello ", "Hello y", "", "B", "Bye"].forEach(type);
    expect(draft.phrases.map((p) => [p.text, p.clip])).toEqual([["Bye", mine]]);
  });

  it("keeps a recording made before there are words", async () => {
    const type = box("");
    button(/Your voice/).click();
    const mine = clipOf(0.1);
    await record(mine);
    ["H", "Hi"].forEach(type);
    expect(draft.phrases.map((p) => [p.text, p.clip])).toEqual([["Hi", mine]]);
  });

  it("leaves other words' recordings alone when typing passes through them or starts from shared ones", () => {
    const [shared, hi] = [clipOf(0.1), clipOf(0.2)];
    putPhrase("Hello", shared, true);
    putPhrase("Hi", hi, true);
    const type = box("Hello", "Hello");
    ["H", "Hi", "Hi you"].forEach(type);
    expect(Object.fromEntries(draft.phrases.map((p) => [p.text, p.clip]))).toEqual({ Hello: shared, Hi: hi, "Hi you": shared });
  });

  it("keeps No sound as the words change, without silencing a recording it passes", async () => {
    const hi = clipOf(0.2);
    putPhrase("Hi", hi, true);
    const type = box("H");
    button(/No sound/).click();
    await settle();
    ["Hi", "Hi you"].forEach(type);
    expect([phraseFor("Hi")?.clip, isQuiet(phraseFor("Hi you")!.clip), phraseFor("H")]).toEqual([hi, true, undefined]);
  });

  it("keeps listening while the words are typed", async () => {
    const type = box("Hello");
    button(/Your voice/).click();
    next = clipOf(0.3);
    mic().click();
    await settle();
    type("Hello you");
    mic().click();
    await settle();
    expect(phraseFor("Hello you")?.clip).toBe(next);
  });
});

describe("a key's or word's sound", () => {
  it("keeps both the recording and the typed words, and plays the voice picked", async () => {
    const onClip = vi.fn();
    document.body.append(soundPicker({ placeholder: "", onClip, onClear: vi.fn() }));
    const playing = () => onClip.mock.lastCall;
    button(/Your voice/).click();
    const [first, mine] = [clipOf(0.1), clipOf(0.2)];
    await record(first);
    await record(mine);
    expect(playing()).toEqual([{ clip: mine }, undefined]);
    button(/Purple's voice/).click();
    const words = $<HTMLInputElement>("input[type=text]");
    words.value = "hi there";
    words.dispatchEvent(new Event("change"));
    await settle();
    const typed = { clip: purples, said: "hi there" };
    expect(playing()).toEqual([typed, { clip: mine }]);
    button(/Your voice/).click();
    expect(playing()).toEqual([{ clip: mine }, typed]);
    $('[aria-label="Remove your recording"]').click();
    expect(playing()).toEqual([typed, undefined]);
  });
});

describe("a knob's sound", () => {
  const sounds = () => draft.roomFiles.map((f) => f.name);
  function sound(value: string) {
    const v = { v: value };
    const write = () => { draft.rooms[0].source = `MATCH_SOUND = "${v.v}"\n`; };
    draft.rooms = [{ name: "memory", source: "", made: null, kept: true }];
    write();
    document.body.append(soundIn(v, "MATCH_SOUND", write));
    return v;
  }

  it("records one in place, and a new take replaces the last", async () => {
    const v = sound("");
    await record(clipOf(0.1));
    expect(v.v).toBe("match-sound");
    expect($<HTMLSelectElement>("select").value).toBe("match-sound");
    const again = clipOf(0.2);
    await record(again);
    expect(heard()).toBe(again);
    expect(sounds()).toEqual([v.v]);
    expect($<HTMLSelectElement>("select").value).toBe(v.v);
  });

  it("keeps a sound the family added themselves when they record over it", async () => {
    draft.roomFiles = [{ kind: "sounds", name: "bark", data: new Uint8Array([1]), kept: true }];
    const v = sound("bark");
    await record(clipOf(0.1));
    expect(sounds()).toEqual(["bark", v.v]);
  });
});

describe("adding to a list of emoji", () => {
  it("opens the picker and adds nothing until there's a pick", async () => {
    const knob = readKnobs('CARDS = ["🐶", "🐱"]\n')[0];
    const cards = () => (knob.value as { items: { v: string }[] }).items.map((x) => x.v);
    const onEdit = vi.fn();
    document.body.append(knobsForm([knob], onEdit));
    const add = async () => { $(".add-slot").click(); await settle(); };
    await add();
    expect($(".emoji-pop")).toBeTruthy();
    document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    expect(cards()).toEqual(["🐶", "🐱"]);
    expect(onEdit).not.toHaveBeenCalled();
    await add();
    const first = $(".emoji-grid button");
    const picked = first.textContent!;
    first.click();
    expect(cards()).toEqual(["🐶", "🐱", picked]);
    expect($(".emoji-pop")).toBeNull();
  });
});
