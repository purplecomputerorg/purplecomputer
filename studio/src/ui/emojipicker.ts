// Find an emoji by name: the words Purple already knows come first, so "dog" finds 🐶, then every
// emoji Purple's font can draw, by its name and keywords (emojibase), so "lol" finds 😂. A pasted
// emoji works too.
import { CORE_EMOJI, CORE_RANKED_WORDS, CORE_SYNONYMS } from "@sdk/purple/core";
import { drawable, loadEmojiMap, preloadEmoji } from "../emoji";
import { pictureFailure } from "../photo";
import { filePicker, h } from "./dom";
import { addRoomFile, roomFileFor, roomPicture, roomPictures, shelfOnly, shelfThumb } from "./roomfiles";

const INDEX: [name: string, emoji: string][] = [
  ...Object.entries(CORE_EMOJI),
  ...Object.entries(CORE_SYNONYMS).flatMap(([alias, word]): [string, string][] => (CORE_EMOJI[word] ? [[alias, CORE_EMOJI[word]]] : [])),
];
const CORE_SIZE = INDEX.length;
// Without Purple's emoji map (src/emoji.ts), what its Noto Color Emoji (Ubuntu 24.04) draws: Unicode 15.0.
const FONT_VERSION = 15;
let loading: Promise<void> | null = null;
function loadAll(): Promise<void> {
  loading ??= Promise.all([import("emojibase-data/en/data.json"), loadEmojiMap()]).then(([{ default: all }, map]) => {
    for (const e of all) {
      if ((map ? !drawable(map, e.emoji) : e.version > FONT_VERSION) || e.group === 2) continue;  // group 2 is skin tones and hair parts
      INDEX.push([e.label, e.emoji], ...(e.tags ?? []).map((t): [string, string] => [t, e.emoji]));
    }
  });
  return loading;
}
const POPULAR = [...new Set(CORE_RANKED_WORDS.map((w) => CORE_EMOJI[w]).filter(Boolean))];
// The picker opens on these, so their pictures load while Studio is idle.
void loadEmojiMap().then(() => setTimeout(() => preloadEmoji(POPULAR.slice(0, 32)), 3000));
const LETTERS = /[a-z0-9]/i;
export const isEmoji = (s: string) => !!s.trim() && !LETTERS.test(s);

// taken: emoji already used beside this one, left out so a list never repeats.
export function searchEmoji(query: string, limit = 32, taken: string[] = []): { emoji: string; name: string }[] {
  const q = query.trim().toLowerCase();
  if (isEmoji(q)) return taken.includes(q) ? [] : [{ emoji: q, name: "" }];
  const names = new Map<string, string>(INDEX.map(([n, e]) => [e, n]));
  if (!q) return POPULAR.filter((e) => !taken.includes(e)).slice(0, limit).map((emoji) => ({ emoji, name: names.get(emoji) ?? "" }));
  const score = (n: string) => (n === q ? 0 : n.startsWith(q) ? 1 : n.includes(q) ? 2 : 3);
  const seen = new Set(taken);
  const rank = INDEX.map(([n], i) => score(n) * 2 + (i < CORE_SIZE ? 0 : 1));
  return INDEX.map((e, i) => [e, rank[i]] as const).filter(([[n]]) => score(n) < 3)
    .sort((a, b) => a[1] - b[1] || a[0][0].length - b[0][0].length)
    .map(([e]) => e)
    .filter(([, e]) => !seen.has(e) && seen.add(e))
    .slice(0, limit)
    .map(([name, emoji]) => ({ emoji, name }));
}

let open: HTMLElement | null = null;

export function closeEmojiPicker(): void {
  open?.remove();
  open = null;
}

const label = (text: string) => h("p", { class: "pick-label" }, text);

// A photo to add, the pack's own pictures, then the rest of the family's, for a setting that takes them.
function picturesSection(pick: (name: string) => void, taken: string[]): HTMLElement[] {
  const note = h("p", { class: "dim small pick-note" });
  const picked = (made: Promise<{ name: string }>) => made.then((f) => pick(f.name))
    .catch((e) => (note.textContent = pictureFailure(e)));
  const tile = (title: string, onclick: () => void, img: Node | null) => h("button", { type: "button", title, onclick }, img);
  return [label("Pictures"), h("div", { class: "picture-grid" },
    filePicker("image/*", (file) => picked(addRoomFile("images", file)), "Add photo", "add-photo"),
    ...roomPictures().filter((f) => !taken.includes(f.name)).map((f) => tile(f.name, () => pick(f.name), roomPicture(f.name))),
    ...shelfOnly().map((s) => tile(s.name, () => picked(roomFileFor(s)), shelfThumb(s)))),
  note, label("Emoji")];
}

// taken: emoji to leave out. pictures: the family's pictures are offered too, picked by name. empty: what an
// unpicked cell shows. clear: the label for leaving it unpicked, for a field where that means something.
// title: what's being picked for, above the search, so the search can't be taken for another field.
// onClose: called when it closes without a pick. inline: opens in the page's flow under anchor's row, not floating.
export interface PickOptions { taken?: () => string[]; pictures?: boolean; empty?: string; clear?: string; title?: string; onClose?: () => void; inline?: boolean }

// The live Purple's side paints over anything past this side's edge, so the picker moves left to stay in it.
export function fitInside(pop: HTMLElement, side: Element): void {
  const MARGIN = 12;
  const box = side.getBoundingClientRect();
  pop.style.maxWidth = `${box.width - 2 * MARGIN}px`;
  const r = pop.getBoundingClientRect();
  const over = r.right - (box.right - MARGIN);
  if (over > 0) pop.style.left = `${-Math.min(over, r.left - box.left - MARGIN)}px`;
}

// Opens under anchor with the search box focused; Enter picks the first match, Esc closes.
export function openEmojiPicker(anchor: HTMLElement, query: string, onPick: (emoji: string) => void, { taken: takenNow, pictures, clear, title, onClose, inline }: PickOptions = {}): void {
  const taken = takenNow?.() ?? [];
  closeEmojiPicker();
  const search = h("input", { type: "text", class: "emoji-search", placeholder: "Search, like dog or star", value: query });
  const grid = h("div", { class: "emoji-grid" });
  const pick = (emoji: string) => { closeEmojiPicker(); onPick(emoji); };
  const dismiss = () => { closeEmojiPicker(); onClose?.(); };
  const render = () => {
    const found = searchEmoji(search.value, 32, taken);
    grid.replaceChildren(...(found.length
      ? found.map((r) => h("button", { type: "button", title: r.name, onclick: () => pick(r.emoji) }, r.emoji))
      : [h("p", { class: "dim small" }, isEmoji(search.value) ? "That one's already here. Pick a different one." : "Nothing by that name. Try a simpler word, or paste any emoji.")]));
  };
  search.addEventListener("input", render);
  void loadAll().then(() => open === pop && render());
  search.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); anchor.focus(); dismiss(); }
    if (e.key === "Enter") {
      e.preventDefault();
      const first = searchEmoji(search.value, 1, taken)[0];
      if (first) pick(first.emoji);
    }
  });
  const pop = h("div", { class: inline ? "emoji-pop inline" : "emoji-pop" }, title ? h("div", { class: "emoji-pop-title" }, title) : null, search,
    clear ? h("button", { type: "button", class: "linkbtn small clear-pick", onclick: () => pick("") }, clear) : null,
    ...(pictures ? picturesSection(pick, taken) : []), grid);
  open = pop;
  render();
  anchor.after(pop);
  if (!inline) fitInside(pop, anchor.closest(".main, .big-map") ?? document.body);
  search.focus();
  search.select();
  const outside = (e: MouseEvent) => {
    if (open !== pop) return document.removeEventListener("mousedown", outside);
    if (!pop.contains(e.target as Node) && e.target !== anchor) { document.removeEventListener("mousedown", outside); dismiss(); }
  };
  document.addEventListener("mousedown", outside);
}

// A button showing an emoji (or one of the family's pictures) that opens the picker, searching for query().
// Wrap it in .emoji-wrap.
export function emojiCell(value: string, query: () => string, onPick: (emoji: string) => void, options: PickOptions = {}): HTMLButtonElement {
  const face = (v: string) => (options.pictures && roomPicture(v)) || v || (options.empty ?? "Pick");
  const cell = h("button", { type: "button", class: `emoji-cell${value ? "" : " empty"}`, "aria-label": "Pick an emoji" }, face(value));
  cell.onclick = () => openEmojiPicker(cell, query(), (e) => {
    cell.replaceChildren(face(e));
    cell.classList.toggle("empty", !e);
    onPick(e);
  }, options);
  return cell;
}
