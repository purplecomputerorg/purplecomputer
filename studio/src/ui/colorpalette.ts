// A little palette that opens under a button: skin tones, hair and plain colors, brights, and any color at all.
import { h } from "./dom";
import { fitInside } from "./emojipicker";

const PALETTE: [string, string][] = [
  ["Lightest skin", "#fde0c8"], ["Light skin", "#f2c49b"], ["Tan skin", "#dda878"], ["Golden brown skin", "#c08a5b"], ["Brown skin", "#96643c"], ["Dark brown skin", "#6f4527"], ["Darkest skin", "#4a2c1a"],
  ["White", "#ffffff"], ["Light gray", "#c9c9c9"], ["Gray", "#808080"], ["Black", "#222222"], ["Brown hair", "#6b3e1e"], ["Red hair", "#b5562b"], ["Blond hair", "#f0d27a"],
  ["Red", "#e44444"], ["Orange", "#f08a24"], ["Yellow", "#ffc83d"], ["Green", "#2e9e4f"], ["Teal", "#1fa5a5"], ["Blue", "#2e6ae1"], ["Purple", "#9b4dca"],
  ["Light pink", "#f7a1b8"], ["Pink", "#e0457b"], ["Light green", "#a8d86e"], ["Light blue", "#7fd0f0"], ["Dark blue", "#1f3a7a"], ["Light purple", "#c4aee0"],
];

let closeOpen: (() => void) | null = null;

// now is the color to show as picked, if any. Nothing is picked until a color is: Esc or a click elsewhere just closes it. anchor sits in a positioned wrapper.
export function openColorPalette(anchor: HTMLElement, now: string, onPick: (color: string) => void): void {
  closeOpen?.();
  let own = "";
  const any = h("input", { type: "color", value: now || "#9b4dca", title: "Any color", "aria-label": "Any color" });
  const close = (color = "") => {
    if (closeOpen !== cancel) return;
    closeOpen = null;
    document.removeEventListener("mousedown", outside);
    pop.remove();
    if (color) onPick(color);
  };
  const cancel = () => close();
  // The click that leaves the browser's own color picker can land here before its change event does.
  const outside = (e: MouseEvent) => !pop.contains(e.target as Node) && close(own);
  any.addEventListener("input", () => { own = any.value; });
  any.addEventListener("change", () => close(any.value));
  const pop = h("div", { class: "emoji-pop color-pop", role: "dialog", "aria-label": "Pick a color" }, h("div", { class: "color-pick" },
    ...PALETTE.map(([name, c]) => h("button", { type: "button", title: name, "aria-label": name, "aria-pressed": String(c === now), style: `background: ${c}`, onclick: () => close(c) })), any));
  pop.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); anchor.focus(); }
  });
  closeOpen = cancel;
  anchor.after(pop);
  fitInside(pop, anchor.closest(".main") ?? document.body);
  (pop.querySelector<HTMLElement>("[aria-pressed=true]") ?? pop.querySelector("button")!).focus({ preventScroll: true });
  document.addEventListener("mousedown", outside);
}
