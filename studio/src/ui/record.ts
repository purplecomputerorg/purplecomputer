import { Recorder, decodeToClip, normalize, play, tidy, type Clip } from "../audio";
import { roomLine } from "../roomvoice";
import { speakable } from "../speakable";
import { isQuiet, type Take } from "../state";
import { filePicker, h } from "./dom";
import { staysHere } from "./privacy";

// Every clip, recorded or chosen, passes through the same tidy and normalize; say tells the family how it went.
async function finish(blob: Blob, onClip: (clip: Clip) => void, say: (text: string) => void) {
  say("Listening back…");
  try {
    const clip = normalize(tidy(await decodeToClip(blob)));
    if (clip.samples.length === 0) return say("That was silent. Try again a little closer to the microphone.");
    say("");
    onClip(clip);
  } catch {
    say("That file could not be read as audio.");
  }
}

export const MIC = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';

// A Record button that turns into Stop while it listens. small: a round microphone button that fits in a form's row.
export function recordButton(onClip: (clip: Clip) => void, say: (text: string) => void, small = false): HTMLButtonElement {
  const recorder = new Recorder();
  const button = h("button", { class: small ? "rec-mini" : "btn record", title: "Record a sound", "aria-label": "Record a sound" });
  const show = (on: boolean) => {
    if (small) button.innerHTML = on ? "■" : MIC;
    else button.textContent = on ? "■ Stop" : "● Record";
    button.classList.toggle("recording", on);
  };
  show(false);
  button.onclick = async () => {
    if (recorder.active) {
      show(false);
      await finish(await recorder.stop(), onClip, say);
      return;
    }
    try {
      await recorder.start();
      show(true);
      say("Recording. Press the button again when you're done.");
    } catch {
      say("The microphone is not available. You can choose a file instead.");
    }
  };
  return button;
}

// Redrawing or leaving a button while it listens would lose what it hears.
export const listening = (button: HTMLElement) => button.classList.contains("recording");

// Purple's room voice reading words, kept as a clip like any recording.
async function purpleSays(text: string, say: (text: string) => void): Promise<Clip | null> {
  say("Getting Purple's voice ready…");
  if (!(await speakable(text))) return (say("Purple doesn't say some words. Try different ones."), null);
  const clip = await roomLine(text);
  say(clip ? "" : "Purple's voice didn't load. Try again in a moment.");
  return clip;
}

export interface SoundPick {
  clip?: Clip;
  said?: string;
  // The recording or typed words not playing now, kept for switching back.
  other?: Take;
  // What Purple says with the field left empty; without it, the field needs words.
  fallback?: string;
  placeholder: string;
  small?: boolean;
  onClip: (take: Take, other?: Take) => void;
  onClear?: () => void;
}

// One control for a sound: Purple's voice reading typed words, or the family's own recording. A new sound plays right away.
// A recording and typed words are both kept, and the voice picked says which one plays. Typed words are kept when the box is left too, without Say it; the newest words win if Purple is still reading older ones.
export function soundPicker(o: SoundPick): HTMLElement {
  const box = h("div", { class: "sound-picker" });
  const status = h("div", { class: "status" });
  const say = (text: string) => void (status.textContent = text);
  let now: Take | undefined = o.clip && { clip: o.clip, said: o.said };
  let { other } = o;
  let mine = !!now && !now.said;
  let reading: { text: string; hear: boolean } | undefined;
  const alike = (a: Take | undefined, b: Take) => !!a && !a.said === !b.said;
  const use = (take: Take) => {
    if (now && !alike(now, take)) other = now;
    else if (alike(other, take)) other = undefined;
    now = take;
    o.onClip(take, other);
  };
  // Taking one away goes back to the other, if there is one.
  const remove = () => {
    const back = other;
    now = other = undefined;
    if (back) { mine = !back.said; use(back); } else o.onClear?.();
    draw();
  };
  const recorded = (clip: Clip) => { play(clip); use({ clip }); draw(); };
  const record = recordButton(recorded, say, o.small);
  const words = h("input", { type: "text", value: now?.said ?? other?.said ?? "", placeholder: o.placeholder, "aria-label": "Words for Purple to say", autocomplete: "off" });
  const read = async (hear: boolean) => {
    const text = words.value.trim();
    if (reading?.text === text) return void (reading.hear ||= hear);
    const same = text === (now?.said ?? "");
    if (same && !hear) return;
    if (same && text) return play(now!.clip);
    if (!text && !hear) return remove();
    if (!text && !o.fallback) return say("Type the words first, then press Say it.");
    const turn = reading = { text, hear };
    const clip = await purpleSays(text || o.fallback!, say);
    if (reading !== turn) return;
    reading = undefined;
    if (!clip) return;
    // Your voice was picked while Purple read: the words wait their turn, and a recording under way isn't disturbed.
    if (mine) return void (text && (other = { clip, said: text }));
    if (turn.hear) play(clip);
    if (text) use({ clip, said: text }); else if (now?.said) remove();
  };
  words.addEventListener("keydown", (e) => e.key === "Enter" && void read(true));
  words.addEventListener("change", () => void read(false));
  const pick = (to: boolean) => () => {
    if (listening(record)) return;
    mine = to;
    if (other && !other.said === to) use(other);
    draw();
  };
  const option = (to: boolean, label: string) => h("button", { type: "button", "aria-pressed": String(mine === to), onclick: pick(to) }, label);
  const draw = () => {
    const yours = mine && now && !now.said ? now.clip : undefined;
    say(mine && !yours ? "Record yourself saying it, or choose a sound file." : "");
    box.replaceChildren(
      h("span", { class: "seg" }, option(false, "🔊 Purple's voice"), option(true, "🎤 Your voice")),
      mine ? h("div", { class: "row" }, record, filePicker("audio/*", (f) => finish(f, recorded, say)),
        ...(yours ? [hear(yours), o.onClear && h("button", { type: "button", class: "x", title: "Remove your recording", "aria-label": "Remove your recording", onclick: remove }, "×")] : []))
        : h("div", { class: "type-it" }, words, h("button", { type: "button", class: "btn secondary", onclick: () => read(true) }, "▶ Say it")),
      status);
  };
  draw();
  return box;
}

export const hear = (clip: Clip) => (isQuiet(clip) ? h("span", { class: "dim small" }, "🔇 No sound")
  : h("button", { class: "btn secondary small", onclick: () => play(clip) }, "▶ Hear it"));

export const voiceStays = () => staysHere("Your recordings stay in your browser. Nobody else hears them unless you share your Purple Pack.");

// Words in the family's own voice, played in Purple's place: a microphone, or once recorded, hear it or go back to Purple's voice.
export function voiceButtons(recorded: boolean, on: { clip: (clip: Clip) => void; hear: () => void; clear: () => void }, say: (text: string) => void): HTMLElement[] {
  const record = recordButton(on.clip, say, true);
  if (!recorded) return [record];
  record.title = "Record it again";
  return [
    h("button", { class: "rec-mini", title: "Hear your recording", "aria-label": "Hear your recording", onclick: on.hear }, "▶"),
    record,
    h("button", { class: "x", title: "Use Purple's voice", "aria-label": "Use Purple's voice", onclick: on.clear }, "×"),
  ];
}
