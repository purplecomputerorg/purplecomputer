// A pretend laptop around the preview: a bezel, and below it a keyboard tilted away like a real
// one, with Purple's stickers on the keys. Tapping a key types it into whatever the screen holds;
// every key the screen gets presses down here, so the stickers and the screen visibly match.
// On a phone the keys are small but still tappable; a few big keys for the room (the tray) sit below,
// and a button under them opens and closes the phone's own keyboard, whose typing goes to the screen the same way.
import { chordKeys, KEY_EVENT, MODIFIER_EVENT, typedKeys, type KeyPhase } from "../keys";
import { h } from "./dom";
import { hasSticker, sticker, stickerColors } from "./stickers";

// [key name sent to Purple, or "" for a key Purple has no use for; label; width in key units]
type Key = [name: string, label: string, width?: number];
const chars = (s: string): Key[] => [...s].map((c) => [c, c]);
const ROWS: Key[][] = [
  [["escape", "esc"], ...chars("1234567890-="), ["backspace", "⌫", 1.6]],
  [["tab", "tab", 1.5], ...chars("qwertyuiop[]"), ["", "\\", 1.1]],
  [["caps_lock", "caps", 1.8], ...chars("asdfghjkl;'"), ["enter", "enter", 1.8]],
  [["shift", "shift", 2.3], ...chars("zxcvbnm,./"), ["shift", "shift", 2.3]],
  [["", "fn"], ["", "ctrl"], ["", "alt"], ["space", "", 6.4], ["", "alt"], ["left", "←"], ["up", "↑"], ["down", "↓"], ["right", "→"]],
];
const BY_NAME = new Map(ROWS.flat().filter(([name]) => name).map((k) => [k[0], k]));
// A shifted character presses the key it's on.
const SHIFTED: Record<string, string> = Object.fromEntries([...'!@#$%^&*()_+{}|:"<>?~'].map((c, i) => [c, '1234567890-=[]\\;\',./`'[i]]));
const NAMED: Record<string, string> = { Enter: "enter", Backspace: "backspace", Escape: "escape", ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Tab: "tab" };

// A hand-drawn arrow from the note up into the sticker keys.
const ARROW = Object.assign(document.createElementNS("http://www.w3.org/2000/svg", "svg"), {
  innerHTML: '<path d="M28 56 C 14 56, 6 44, 6 6 M1 13 L6 5 L12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
});
ARROW.setAttribute("viewBox", "0 0 30 60");

// Each word rides a shallow arc, the way a handwritten line bows across a page. *A word* in stars is underlined.
const arched = (text: string) => {
  const words = text.split(" ");
  return h("span", {}, ...words.flatMap((w, i) => {
    const t = (2 * i) / (words.length - 1) - 1;
    const em = /^\*.+\*$/.test(w);
    return [h("span", { class: em ? "em" : "", style: `transform: translateY(${(0.1 * t * t - 0.1).toFixed(2)}em) rotate(${(1.5 * t).toFixed(1)}deg)` }, em ? w.slice(1, -1) : w), " "];
  }));
};

const STICKERS = "These stickers come in the box. They go on your keyboard.";

export class Laptop {
  readonly element: HTMLElement;
  private callout = h("p", { class: "sticker-callout" }, ARROW, arched(STICKERS));
  private tipped: string | null = null;
  // A tip's arrow, drawn over the laptop from the note's words to the key wherever it is.
  private pointer = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  private resized = new ResizeObserver(() => this.point());
  readonly screen = h("div", { class: "laptop-screen" });
  private keyboard = h("div", { class: "laptop-keys" });
  readonly tray = h("div", { class: "tray-keys" });
  private trayNames: string[] = [];
  // Tip keys stay in their tray once shown, so a key that switches modes (Tab) can switch back.
  private kept = new Map<string, string[]>();
  private keys = new Map<string, HTMLElement[]>();
  // Keys held down now, each with what lets it go, and keys just let go, whose click is that same press.
  private held = new Map<HTMLElement, () => void>();
  private lifted = new WeakSet<HTMLElement>();
  private painted = "";
  private shifted = false;
  // Holds one space, so a phone keyboard's backspace has something to delete and shows up.
  private typing = h("input", {
    class: "laptop-typing", type: "text", value: " ", autocomplete: "off", autocapitalize: "none", spellcheck: false,
    enterkeyhint: "go", "aria-label": "Type to Purple", tabindex: -1,
  });
  // Keeps the box's focus on mousedown, so a tap that closes the keyboard doesn't first blur it and reopen it.
  readonly phoneKeys = h("button", {
    type: "button", class: "phone-keys", tabindex: -1,
    onmousedown: (e: Event) => e.preventDefault(),
    onclick: () => document.activeElement === this.typing ? this.typing.blur() : this.typing.focus({ preventScroll: true }),
  });

  constructor(private send: (key: string, phase: KeyPhase) => void) {
    this.element = h("div", { class: "laptop" },
      h("div", { class: "laptop-lid" }, h("i", { class: "laptop-camera" }), this.screen),
      h("div", { class: "laptop-base" }, h("div", { class: "laptop-deck" }, this.keyboard)),
      this.callout,
      this.pointer,
      this.typing);
    this.typing.setAttribute("autocorrect", "off");
    this.pointer.classList.add("tip-arrow");
    const typing = (on: boolean) => {
      this.phoneKeys.textContent = `⌨️ ${on ? "Hide" : "Use"} my phone's keyboard`;
      this.phoneKeys.setAttribute("aria-pressed", String(on));
    };
    typing(false);
    for (const ev of ["focus", "blur"]) this.typing.addEventListener(ev, () => typing(ev === "focus"));
    this.blurWhenKeyboardCloses();
    this.typing.addEventListener("keydown", (e) => {
      const name = NAMED[e.key];
      if (!name || name === "backspace") return;
      e.preventDefault();
      this.type(name);
    });
    this.typing.addEventListener("input", () => {
      const v = this.typing.value;
      if (!v) this.type("backspace");
      for (const k of typedKeys(v.slice(1))) this.type(k);
      this.typing.value = " ";
    });
    this.paint();
    for (const ev of [KEY_EVENT, MODIFIER_EVENT]) addEventListener(ev, (e) => this.press((e as CustomEvent<string>).detail));
  }

  // Android's back gesture hides the keyboard but leaves the box focused; the visible page growing back says it closed.
  // The keyboard resizes the top window (the landing page's frame is same-origin); a cross-origin one throws, and nothing watches.
  private blurWhenKeyboardCloses(): void {
    let v: VisualViewport | null = null;
    try { v = top?.visualViewport ?? null; } catch { return; }
    if (!v) return;
    const seen = () => v.height * v.scale;
    let [full, shrank] = [0, false];
    this.typing.addEventListener("focus", () => [full, shrank] = [seen(), false]);
    v.addEventListener("resize", () => {
      if (document.activeElement !== this.typing) return;
      if (seen() < full * 0.85) shrank = true;
      else if (shrank) this.typing.blur();
    });
  }

  // Redraws the stickers when the family's colors, the tray's keys or the tip's key change. A tip's key joins the tray.
  paint(tray = this.trayNames): void {
    const colors = stickerColors();
    const kept = (this.kept.get(tray.join(" ")) ?? []).filter((k) => !tray.includes(k));
    const painted = JSON.stringify([colors, tray, kept, this.tipped]);
    if (painted === this.painted) return;
    this.painted = painted;
    this.trayNames = tray;
    // A key taken off the page never hears its pointer lift.
    [...this.held.values()].forEach((lift) => lift());
    this.keys.clear();
    const key = ([name, label, width = 1]: Key, cls: string) => {
      const el = h("button", {
        type: "button", class: `${cls}${name ? "" : " idle"}`, style: `flex:${width}`, tabindex: -1, "aria-label": label || name,
        onmousedown: (e: Event) => e.preventDefault(),
        oncontextmenu: (e: Event) => e.preventDefault(),
        onpointerdown: (e: PointerEvent) => name && (cls.includes("tray") || e.pointerType === "mouse") && this.hold(el, name, e.pointerId),
        onclick: () => name && !this.lifted.delete(el) && this.type(name),
      }, hasSticker(name) ? sticker(name, colors) : h("span", {}, label || name));
      // Idle keys don't type, but still press down when the real one is pressed.
      const id = name || label;
      this.keys.set(id, [...(this.keys.get(id) ?? []), el]);
      return el;
    };
    this.keyboard.replaceChildren(...ROWS.map((row) => h("div", { class: "laptop-row" }, ...row.map((k) => key(k, "laptop-key")))));
    this.tray.replaceChildren(...[...kept, ...tray].map((name) => key([name, BY_NAME.get(name)?.[1] ?? name], "laptop-key tray-key")));
    this.phoneKeys.hidden = !tray.length;
    for (const [name, els] of this.keys) for (const el of els) el.classList.toggle("tip", name === this.tipped);
    this.shift();
  }

  // Shift lit while Purple has it: held, or tapped and waiting for its letter.
  shift(on = this.shifted): void {
    this.shifted = on;
    for (const el of this.keys.get("shift") ?? []) el.classList.toggle("on", on);
  }

  // The note under the keyboard tells a tip instead of the stickers, beside the tip's key, which lights up;
  // apart sets it lower and farther off, so a second tip for the same key doesn't look like the first.
  tip(text: string | null, key: string | null = null, apart = false): void {
    this.tipped = text ? key : null;
    const id = this.trayNames.join(" ");
    const kept = this.kept.get(id) ?? [];
    if (this.tipped && !kept.includes(this.tipped)) this.kept.set(id, [...kept, this.tipped]);
    this.paint();
    const words = arched(text ?? STICKERS);
    this.callout.replaceChildren(...this.tipped ? [] : [ARROW], words);
    this.callout.classList.toggle("tip", !!this.tipped);
    this.callout.classList.toggle("apart", apart);
    this.resized.disconnect();
    if (this.tipped) [this.element, words].forEach((el) => this.resized.observe(el));
    this.point();
  }

  // From the words' near end, across, then straight up to the key's bottom edge, with its head there.
  private point(): void {
    const key = this.tipped ? this.keys.get(this.tipped)?.[0] : undefined;
    const box = this.element.getBoundingClientRect();
    const k = key?.getBoundingClientRect();
    const at = k ? (k.left + k.width / 2 - box.left) / box.width : 0;
    this.callout.classList.toggle("flip", at > 0.55);
    this.callout.style.setProperty("--at", `${(100 * at).toFixed(1)}%`);
    const w = this.callout.lastElementChild?.getBoundingClientRect();
    this.pointer.classList.toggle("off", !k?.width || !w?.width);
    if (!k?.width || !w?.width) return;
    const flip = at > 0.55;
    const [x0, y0] = [(flip ? w.right + 6 : w.left - 6) - box.left, w.top + w.height / 2 - box.top];
    const [x1, y1] = [k.left + k.width / 2 - box.left, k.bottom + 3 - box.top];
    this.pointer.innerHTML = `<path d="M${x0} ${y0} Q ${x1} ${y0}, ${x1} ${y1} M${x1 - 6} ${y1 + 8} L${x1} ${y1} L${x1 + 6} ${y1 + 8}"/>`;
  }

  type(key: string): void {
    this.send(key, "tap");
    this.press(key);
  }

  // Down for as long as the finger or the mouse is: a big tray key, or any key under a mouse. A finger on the
  // small keys only taps (click), so one scrolling the page past the keyboard types nothing.
  private hold(el: HTMLElement, key: string, pointer: number): void {
    if (this.held.has(el)) return;
    const lift = () => {
      if (!this.held.delete(el)) return;
      el.classList.remove("held");
      this.send(key, "up");
      this.lifted.add(el);
    };
    this.held.set(el, lift);
    el.setPointerCapture(pointer);
    el.classList.add("held");
    this.send(key, "down");
    el.addEventListener("lostpointercapture", lift, { once: true });
  }

  press(key: string): void {
    for (const el of chordKeys(key).flatMap((k) => this.keys.get(SHIFTED[k] ?? k.toLowerCase()) ?? [])) {
      el.classList.remove("down");
      void el.offsetWidth;
      el.classList.add("down");
    }
  }
}
