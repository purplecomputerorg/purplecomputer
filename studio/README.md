# Purple Studio

Purple Studio is where you make your Purple Computer your family's own. Add photos or your kid's drawings to paint on in the Art room, record your voice saying the letters, teach Purple the words your family uses, shape your own instrument sounds, and pick your colors.

A real Purple runs right there on the page as you work, so you see and hear every change the way your kid will. When you're happy with it, you download one file, your Purple Pack, and put it on a USB drive for Purple to pick up.

You don't need an account, and nothing you add is uploaded anywhere.

## What you can add

- **Pictures.** Drop in a photo or a drawing and see it painted onto the Art room's grid. In Art, your kid finds it under Open (Esc, then O) and can paint on top of it.
- **Your voice.** Record yourself saying any letter or number, or a whole phrase. Purple plays your recording instead of its own voice whenever it would say those words.
- **Words and emoji.** Type a word, pick its emoji. Purple already knows hundreds of words; yours come first when Purple suggests what to type in Play.
- **Instruments.** Start from one of Purple's instruments and move sliders to change how it sounds. Yours shows up in the Music room after the built-in ones.
- **Colors.** Pick the screen color and the paint colors for each row of letters.

Nothing goes in your Purple Pack until you press **Add to my Purple Pack**. Until then you're just trying it, and **Never mind** puts things back.

## Putting it on Purple

1. Press **Download** to save your Purple Pack (a `.purplepack` file).
2. Copy it onto any USB drive. The Purple Key works too.
3. Plug the drive in before turning Purple on.

Purple reads the drive, adds your things, and they're there from the first screen. It only reads the drive, never writes to it. The Download page walks you through the same steps.

## Privacy

Everything Studio does happens in your browser, on your computer.

- **Nothing you add leaves your computer.** There is no server behind Studio to send it to: the site is plain files, and your Purple Pack is built right in the page and saved through your browser's download.
- **Your browser enforces it.** Every Studio page tells the browser it may only talk to Studio's own site (a `Content-Security-Policy` with `connect-src 'self'`), so nothing can be sent anywhere else, even by mistake.
- **No tracking.** No cookies, analytics, or accounts, and no fonts or icons loaded from other sites.
- **Purple's voice runs on your computer too.** The first time Purple speaks, Studio downloads its voice once and keeps it in your browser. If your computer's own voice fills in while that loads, Studio only uses voices that run on your machine, never a cloud voice.
- **Your work is kept in your browser** so a reload or a closed tab doesn't lose it. **Clear everything**, in the More menu, erases it, and **Clear all** at the bottom of a page clears just that part. Browsers can clear this on their own (Safari after about a week away), so your downloaded Purple Pack is the copy to keep: **Open your Purple Pack** brings it back into Studio.
- **The microphone is on only while you're recording.**

The rest of this page is for anyone who wants to look under the hood.

## Running Studio yourself

```bash
just studio            # install and start a dev server on https://localhost:5173 (and https://<this machine>:5173 on your network)
just studio-test       # type check and tests
just studio-fixtures   # regenerate export.json and golden.json from Purple's Python (see below)
just studio-bundle     # build the copy of Purple the page runs (just studio does this for you)
```

Or from `studio/`: `npm install`, `npm run dev`, `npm test`, `npm run build` (static files in `studio/dist/`).

The dev server uses a self-signed certificate, so your browser warns once; accept it to continue. It has to be https: the live Purple needs a cross-origin isolated page, which browsers only allow in a secure context. Recording from the microphone needs it too.

**New Rooms can be switched off:** `features.rooms` in `src/state.ts` (on today) shows or hides the New Rooms page and the Room guide.

## Hosting

Studio is static files, but the host has to send three headers on every file (`vite.config.ts`, `HEADERS`, which the dev server already sends):

- `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: require-corp`, so a room's worker can wait on shared memory for a key or an answer. Without them the preview can't run rooms.
- The `Content-Security-Policy` from the same file, which keeps every page and room worker off the network. Pages also carry it as a meta tag; workers only get it from the header.

`purple.html` alone needs `'unsafe-eval'` in its policy, because pygame's WebAssembly build evaluates JavaScript. Every other page keeps the strict one.

`try.html`, `cards.html`, and `purple.html` can be embedded by purplecomputer.org (its Vercel previews and dev server too): their policy adds a `frame-ancestors` list, also in `vite.config.ts`. Inside another site's page they aren't cross-origin isolated, so family rooms don't run there and the voice uses one thread, which is all the landing page needs.

## How it's built

Vite, TypeScript, and plain DOM, with no backend. Two runtime dependencies: Pyodide to run Purple's Python in the browser, and onnxruntime-web for Purple's voice. Everything that doesn't touch the page (tar and gzip, WAV encoding, the synth, the pack builder) lives in `sdk/`, a plain TypeScript library with no dependencies; see `sdk/README.md`. `PACK_FORMAT.md` describes every file in a pack and how to build one by hand.

### The live Purple

`purple.html` boots the real Purple, in Pyodide, in an iframe that stays up for the whole visit. After each edit Studio builds the pack exactly as Download would, and Purple installs it with its own `PackInstaller` and restarts, the same way it reads packs at boot.

- `scripts/studio_bundle.py` zips `purplecomputer`, its fonts and the core packs, and fetches the Pyodide wheels Purple needs. Emoji come from the Noto package Purple's ISO installs, pulled out as PNGs (`purplecomputer/emoji_pictures.py`) that both the in-browser Purple and Studio's pages draw (`src/emoji.ts`), since no emoji font format draws in every browser.
- `src/live/browser.py` turns what a browser can't do into no-ops before Purple loads (threads, the mixer's subprocess probe, freetype glyph checks) and routes speech to recorded clips or Piper.
- `src/live/live.py` installs a pack, restarts the app, and opens the room a page asks for.
- **Voice:** Piper, with the same model, speaker, and settings as Purple, phonemized by espeak-ng built to WebAssembly (`vendor/espeak-ng/`, GPL-3.0, source linked under the screen) and run in `src/live/piper.worker.ts`. Purple's own `tts` then trims, levels, and caches the audio, so a phrase sounds the way it does on Purple. The model is cached with the browser's Cache API.
- **Room voice:** a room's fixed `say("...")` lines are spoken ahead of time in Kokoro (Apache-2.0, `af_heart`, the int8 model `studio_bundle.py` fetches into `voice/kokoro/`), in `src/roomvoice.worker.ts` on the same espeak-ng, and ride in the pack as `content/room-voice/`, which only that pack's rooms play. Too slow for Purple's laptops to run live, quick enough here. Each line is kept in the Cache API; a download waits for every line, the preview speaks the rest in Piper until they're ready.

### Try Purple on purplecomputer.org

`try.html` is the live Purple alone, the same stage Studio shows beside its editor (`src/ui/stage.ts`: the laptop, the room buttons, and a phone's few keys), for purplecomputer.org's rooms section to embed. `cards.html` is the home page's six cards alone, for the landing page's Studio section; each opens its Studio page in a new tab. Both talk to the landing page over `postMessage` through `src/embed.ts`, only with purplecomputer.org's origins: the landing page says hello, and hears back the page's height. `try.html` adds the room Purple is in and when Purple is ready, and `cards.html` adds which card was opened. The landing page can ask `try.html` for a room (`purple-try-room`), type a line (`purple-try-type`), or open a room's code line and run an example there, as the Try code key does (`purple-try-code`, with an optional room; Art when the room has no code line). `?room=play` picks the first room. `?room=write` opens Write, which Purple starts with turned off: that page turns it on and adds its button, fifth as in the Esc menu. It starts empty: nothing a family made in Studio shows up there.

Keys from the page (the pretend keyboard, a phone's big keys and its own keyboard, the demo keys) reach Purple as key downs and ups through its own keyboard code (`key()` in `src/live/live.py`), like a real keyboard on the focused screen, so Shift, Caps Lock and holds are Purple's. A mouse holds any pretend key and a finger a phone's big keys; a finger on the small keys only taps, so scrolling past the keyboard types nothing.

### Room code is untrusted

Room code can be pasted from anywhere. In the preview it runs in a Web Worker with its own Pyodide, which can't import `js` or `pyodide` and has its network functions removed. Purple's own `FamilyRoom` hosts it (`src/rooms/guests.ts` stands in for the process it uses on the laptop), checks every reply, and ends a room that's busy for 3 seconds, sends too much, or answers out of turn. The real limits are the CSP and those checks; the import wall only raises the bar. See `guides/family-rooms.md`.

### Staying in sync with Purple

Purple is the source of truth and nothing is copied by hand:

- **`sdk/src/purple/export.json`** is written by `scripts/export_studio.py` from `purplecomputer` itself: pack format version, canvas size, colors, the Music grid's pitches, voice clip settings, synth defaults, and the room language.
- **`tests/golden.json`** holds reference renders from `purplecomputer/synth.py` that `tests/synth.test.ts` checks the TypeScript port against, to within one sample (the last-bit difference between libm and V8 before truncation).
- **`purplecomputer/roomkit/purple.py`**, the module rooms import, is loaded into the preview as is; `tests/rooms.test.ts` runs the examples against it.
- **The core emoji pack** is imported straight from `../packs/core-emoji`.
- **`tests/test_studio_export.py`** rebuilds both JSON files on every `just test` and fails if the checked-in copies differ, so a change to Purple's art, music, voice, synth, or pack format can't land without them.
- **`tests/test_packs.py`** runs a Studio-shaped pack through the loader, the installer's rules, the USB updater, and the CLI.

### Instruments

Purple's Music room plays samples rendered by `purplecomputer/synth.py`: additive partials for the marimba and glockenspiel, detuned sawtooths for the accordion, Karplus-Strong for the ukulele. Each generator takes keyword parameters with the shipped sound as the defaults. `src/purple/synth.ts` is a port with the same parameter names, and its noise source is the same seeded mulberry32, so mallet and pluck noise match bit for bit.

Moving a slider re-renders and replays the last note. Downloading renders every pitch the Music grid can reach into `content/<name>/<pitch>.wav` and writes the parameters to `content/instruments/<name>.json`, so Purple can re-render it too. Samples are WAV rather than OGG because browsers have no OGG encoder, and Purple falls back to `.wav`.

### Known differences

- Photos are shrunk with a box filter, not Pillow's Lanczos. At these ratios the two agree to within a shade.
- The number row's drums are shared by every instrument and aren't editable.
- The Rooms stage speaks with the browser's voice, not Piper, since rooms run in their own worker.
- Purple reads packs when it starts. A drive plugged in while it's running is installed right away but shows up after the next restart.
