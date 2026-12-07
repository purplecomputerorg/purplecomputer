// Key names as Purple's rooms and Studio's pages pass them around: a lowercase character, or
// space, enter, backspace, escape, tab, up, down, left, right.
const NAMES: Record<string, string> = { " ": "space", Enter: "enter", Backspace: "backspace", Escape: "escape", Tab: "tab", ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" };

export function browserKey(e: KeyboardEvent): string | null {
  if (e.key in NAMES) return NAMES[e.key];
  return [...e.key].length === 1 ? e.key.toLowerCase() : null;
}

// A chord, "tab+up": the keys before the last are held while it's pressed. "+" alone is the key itself.
export const chordKeys = (key: string): string[] => key.length > 1 ? key.split("+") : [key];

// Every key Purple gets, from any source, is announced so the pretend keyboard can press it.
export const KEY_EVENT = "purple-key";
export const announceKey = (key: string) => dispatchEvent(new CustomEvent(KEY_EVENT, { detail: key }));
// Shift and the like on a real keyboard: Purple hears them itself, so the page only presses the pretend keyboard.
export const MODIFIERS: Record<string, string> = { Shift: "shift", CapsLock: "caps_lock", Control: "ctrl", Alt: "alt" };
export const MODIFIER_EVENT = "purple-modifier";
// A key goes down and comes up, as on Purple's own keyboard, so its holds and its Shift work; a tap is both at once.
export type KeyPhase = "tap" | "down" | "up";

// The keys that type a text, capitals kept: Purple takes a capital as Shift with its letter.
export const typedKeys = (text: string): string[] => [...text].map((c) => c === " " ? "space" : c === "\n" ? "enter" : c);

// Keys that type a word, each letter once, then Enter: a phone's few keys for typing it.
export function typingKeys(word: string): string[] {
  return [...new Set([...word.toLowerCase()].filter((c) => /^[a-z0-9]$/.test(c)))].slice(0, 5).concat("enter");
}

// Accents folded away, as Purple's language packs do (purplecomputer/i18n.py fold): its keyboard only types a to z.
export const typedWord = (s: string) => s.trim().toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
const WORD = /^[a-z][a-z'-]*$/;
const WORD_MAX = 30;
export const wordProblem = (word: string): string | null =>
  !WORD.test(word) ? "A word is letters a to z, no spaces. Kids type one word at a time."
  : word.length > WORD_MAX ? `That's a long one! Keep it to ${WORD_MAX} letters, so kids can type it.` : null;
