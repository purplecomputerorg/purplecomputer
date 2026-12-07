// Purple itself in the browser: Purple's own Python and pygame canvas UI, run by Pyodide on this
// page and drawn into a canvas. purple.zip is built by scripts/studio_bundle.py.
import type { ArtPicture } from "@sdk/purple/art";
import browserShim from "./browser.py?raw";
import type { KeyPhase } from "../keys";
import { countDownloads, PACKAGES } from "./download";
import controller from "./live.py?raw";
import { piperHush, piperSay, startIfCached } from "./piper";
import { purpleSound, warmSounds } from "./sound";
import { trace } from "./trace";

const ROOT = "/home/pyodide/purple";

interface Pyodide {
  loadPackage(names: string | string[]): Promise<void>;
  unpackArchive(buffer: ArrayBuffer, format: string, options: { extractDir: string }): void;
  runPythonAsync(code: string): Promise<unknown>;
  canvas: { setCanvas2D(canvas: HTMLCanvasElement): void };
  FS: { readFile(path: string): Uint8Array; writeFile(path: string, data: Uint8Array): void };
  globals: { get(name: string): unknown };
  toPy(value: unknown): { destroy(): void };
}

// Only voices on this machine: Chrome's "Google" voices send the text to Google.
function localVoice(): SpeechSynthesisVoice | undefined {
  const voices = speechSynthesis.getVoices().filter((v) => v.localService);
  return voices.find((v) => v.default) ?? voices.find((v) => v.lang.startsWith("en")) ?? voices[0];
}

// Resolves when the browser's voice finishes, so a spoken sequence keeps its gaps.
function say(text: string): Promise<void> {
  return new Promise((done) => {
    const voice = localVoice();
    if (!voice) return done();
    const u = new SpeechSynthesisUtterance(text);
    u.voice = voice;
    u.rate = 0.95;
    u.onend = u.onerror = () => done();
    speechSynthesis.speak(u);
  });
}

// The room a Studio page shows; see setup() in live.py. Write starts off on Purple: asking for it turns it on.
export type Room = "art" | "music" | "play" | "blocks" | "write";
// at: the room's cursor, as fractions of the screen; setup: the first report after a setup ran (see moved() in live.py).
export interface Place { room: Room; menu: boolean; code: boolean; at: [number, number] | null; letters?: boolean; looping?: boolean; shift?: boolean; setup?: boolean }
// letters: Music in Letters.
// picture: painted on the Art canvas as Art's Open paints a pack picture.
// family: a family room opened over the room, as the Esc menu opens one, with its pack's pictures and
// sounds; rooms: the family's others not in the pack, listed in the Esc menu beside it.
// What a demo wants the room ready for: Music's Letters, or Blocks' view touring the build by itself.
export type DemoMode = "letters" | "tour";
export interface RoomSetup { room: Room; letters?: boolean; instrument?: string; picture?: ArtPicture; family?: { name: string; source: string; icon: string; pack: string; rooms?: [name: string, source: string, icon: string][] } }

// A pack's files since the last one Purple got (all of them when fresh), as install() in live.py takes them.
export interface PackFiles { id: string; fresh: boolean; files: [path: string, data: Uint8Array][]; removed: string[] }

export interface LivePurple {
  // Installs the pack (null: none) into the running Purple, first calling restarting when Purple
  // has to start again to read it.
  load(pack: PackFiles | null, restarting?: () => void): Promise<void>;
  // Where either leaves Purple comes back through purpleMoved (browser.py), as every frame's does.
  setup(room: RoomSetup): Promise<void>;
  key(char: string, phase: KeyPhase, at: number): Promise<void>;
  // Opens the room's code line (or closes it), without the Esc menu.
  code(on: boolean): Promise<void>;
  // Puts the room in the mode its Try demo plays in: Art painting, Music on its instrument, Blocks from the front with the cursor in the middle, on the ground.
  demo(mode?: DemoMode): Promise<void>;
  // Stops Purple's speech and sounds.
  hush(): Promise<void>;
  // The words as Purple would say them: its speech filter drops words it never says ("" when nothing's left).
  filter(text: string): Promise<string>;
  // Why a room's Python can't run as written, read but not run: names lists what Purple gives it.
  check(source: string, names: string[]): Promise<[text: string, line: number | null] | null>;
}

// The share of the bar each step of the start fills once done; downloading fills the rest.
const STEPS: Record<string, number> = { python: 0.06, "purple.zip": 0.02, imports: 0.08, started: 0.04 };
const DOWNLOADING = 1 - Object.values(STEPS).reduce((a, b) => a + b, 0);

// progress: how far along the start is, from 0 to 1.
export async function bootPurple(canvas: HTMLCanvasElement, log: (line: string) => void, progress: (fraction: number) => void): Promise<LivePurple> {
  // With ?trace, how long each step of the start took, from the start.
  const started = performance.now();
  let downloaded = 0, steps = 0;
  const show = () => progress(downloaded * DOWNLOADING + steps);
  const stopCounting = countDownloads((f) => ((downloaded = f), show()));
  const mark = (step: string) => {
    trace(`[boot] ${step} at ${Math.round(performance.now() - started)} ms`);
    steps += STEPS[step];
    show();
  };
  // Everything downloads at once: Purple's files and the wheels come in while Python starts.
  const purpleZip = fetch(new URL("purple/purple.zip", document.baseURI)).then((r) => r.arrayBuffer());
  const indexURL = new URL("pyodide/", document.baseURI).href;
  const { loadPyodide } = (await import(/* @vite-ignore */ `${indexURL}pyodide.mjs`)) as { loadPyodide: (o: { indexURL: string; packages: string[]; stdout: (s: string) => void; stderr: (s: string) => void }) => Promise<Pyodide> };
  log("Loading Python…");
  const py = await loadPyodide({ indexURL, packages: PACKAGES, stdout: log, stderr: log });
  mark("python");
  log("Loading Purple…");
  py.unpackArchive(await purpleZip, "zip", { extractDir: ROOT });
  mark("purple.zip");
  py.canvas.setCanvas2D(canvas);
  Object.assign(globalThis, { purpleSay: say, purplePiper: piperSay, purpleHush: () => (speechSynthesis.cancel(), piperHush()), purpleSound });
  void startIfCached();
  log("Starting Purple…");
  await py.runPythonAsync(`
import os, sys
os.environ.update(PURPLE_NO_EVDEV="1", PURPLE_DEV_MODE="1", PURPLE_TEST_BATTERY="1", PYGAME_HIDE_SUPPORT_PROMPT="1", SDL_AUDIODRIVER="dummy")
sys.path.insert(0, "${ROOT}")
`);
  await py.runPythonAsync(browserShim);
  await py.runPythonAsync(controller);
  mark("imports");
  const call = (code: string) => py.runPythonAsync(code);
  const install = py.globals.get("install") as (id: string | undefined, files: unknown, removed: string[], fresh: boolean) => boolean;
  const arg = (v: unknown) => `__import__("json").loads(${JSON.stringify(JSON.stringify(v))})`;
  const live: LivePurple = {
    async load(pack, restarting) {
      // As Python objects first: Python reading a JS array copies it a byte at a time.
      const files = py.toPy(pack?.files ?? []);
      const restart = install(pack?.id, files, pack?.removed ?? [], pack?.fresh ?? true);
      files.destroy();
      if (restart) {
        restarting?.();
        await call("await restart()");
      } else await call("refresh()");
    },
    setup: async (room) => void (await call(`setup(**${arg(room)})`)),
    key: async (char, phase, at) => void (await call(`await key(${arg(char)}, ${arg(phase)}, ${at / 1000})`)),
    code: async (on) => void (await call(`code(${on ? "True" : "False"})`)),
    demo: async (mode) => void (await call(`demo(${mode ? arg(mode) : "None"})`)),
    hush: async () => void (await call("hush()")),
    filter: async (text) => String(await call(`__import__("purplecomputer.speech_filter", fromlist=["_"]).filter_speech(${arg(text)})`)),
    check: async (source, names) => JSON.parse(String(await call(`__import__("json").dumps(check(${arg(source)}, ${arg(names)}))`))),
  };
  await live.load(null);
  mark("started");
  stopCounting();
  warmSounds();
  return live;
}
