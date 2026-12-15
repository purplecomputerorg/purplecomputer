// The family's recordings of words, as the words change: Purple finds a recording by the words it says.
import { fixedSays } from "@sdk/says";
import { loudLines } from "./knobs";
import { draft, phraseFor, putPhrase, sameWords } from "./state";

// Whether one of the family's words or any of their rooms says this.
export const isSaid = (text: string) => draft.words.some((w) => sameWords(w.word, text))
  || draft.rooms.some((r) => [...loudLines(r.source), ...fixedSays(r.source)].some((t) => sameWords(t, text)));

// Edited words keep their recording. Call it once the edit is in the draft: anything else still saying the old words
// keeps it too, and words with a recording of their own keep that one. True when the recording moved.
export function carryPhrase(from: string, to: string): boolean {
  const p = phraseFor(from);
  if (!p || !to.trim() || phraseFor(to)) return false;
  putPhrase(to, p.clip, p.kept, p.said, p.other);
  if (!isSaid(from)) putPhrase(from, null);
  return true;
}
