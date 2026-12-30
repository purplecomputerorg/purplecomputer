// A line in the room voice as an MP3, for words Studio itself plays, so nobody waits for the model.
// node scripts/say-clip.mjs "Biscuit is our silly dog" src/assets/biscuit.mp3  (needs just studio-bundle and ffmpeg)
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { openStudio } from "./browser.mjs";

const [text, out] = process.argv.slice(2);
if (!text || !out) throw new Error('usage: node scripts/say-clip.mjs "<text>" <out.mp3>');
const downloads = mkdtempSync(join(tmpdir(), "say-clip-"));
const studio = await openStudio({ downloads });
try {
  studio.page.setDefaultTimeout(0);
  const wav = await studio.page.evaluate(async (text) => {
    const { roomLine } = await import("/src/roomvoice.ts");
    const { encodeWav } = await import("/src/audio.ts");
    const clip = await roomLine(text);
    return clip && Array.from(encodeWav(clip));
  }, text);
  if (!wav) throw new Error("the room voice didn't load");
  execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-i", "-", "-b:a", "64k", out], { input: Uint8Array.from(wav) });
} finally {
  await studio.close();
  rmSync(downloads, { recursive: true, force: true });
}
