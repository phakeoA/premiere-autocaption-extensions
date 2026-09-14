# AutoCaption

A free, fully offline auto-captioning panel for **Adobe Premiere Pro 2020 (14.x)**.

Transcribes your sequence locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper),
then places the captions on a track as **editable Motion Graphics clips** — one clip per caption.
Double-click any of them in Premiere and retype. It also writes a `.srt` beside your project file.

Nothing is uploaded. No API key, no subscription, no account.

---

## Why it places Motion Graphics clips

Premiere 14.1 exposes no scripting API for closed-caption tracks at all — `createCaptionTrack`
and `getCaptionTracks` simply do not exist in that version. The two obvious workarounds both
produce captions you cannot edit afterwards:

- burning captions into a rendered overlay video, and
- importing an `.srt` (which the scripting layer cannot do either).

So each caption is generated as its own `.mogrt`, with the text and duration baked into the
template's `definition.json`, and placed with `importMGT`. That keeps every caption a real,
editable graphic in the timeline — which is the entire point of the project.

---

## Requirements

| | |
|---|---|
| **Premiere Pro** | 2020, version 14.x. Nothing else is supported — see [Scope](#scope). |
| **OS** | Windows. The DLL loading, font lookup and path handling are Windows-specific. |
| **Python** | 3.12 |
| **GPU** | NVIDIA with ~5 GB VRAM for `large-v3`. CPU works, far slower. |
| **ffmpeg** | `ffmpeg` and `ffprobe` on `PATH`. |
| **Disk** | ~3 GB for the model, ~2.3 GB for the virtual environment. |

---

## Install

### 1. Clone

```bash
git clone https://github.com/phakeoA/premiere-autocaption.git
```

Clone it wherever you like — it does not need to live in Adobe's extensions folder, step 4 links it
there.

### 2. Create the environment

The panel launches `.venv/Scripts/python.exe` directly, so the venv must be at `.venv` inside the
project folder.

```bash
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
```

Plain `venv` + `pip` works too:

```bash
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Download the model

~3 GB. It lands in `models/` inside the project rather than in a hidden user-profile cache.

```bash
.venv\Scripts\python.exe tools\fetch_model.py large-v3
```

`large-v3-turbo` and `tiny` are also available if you want to trade accuracy for speed.

### 4. Link the folder into Premiere

CEP loads extensions from a fixed folder. A directory junction points that folder at your clone, so
the files you edit are the files Premiere runs. In **cmd** (not PowerShell — `mklink` is a cmd
builtin), with the real path to your clone:

```
mklink /J "%APPDATA%\Adobe\CEP\extensions\com.phakeo.autocaption" "C:\path\to\premiere-autocaption"
```

### 5. Allow unsigned extensions

This panel is not signed, so CEP will refuse to load it until debug mode is on. Premiere 14.1 runs
CEP 9:

```
reg add HKCU\Software\Adobe\CSXS.9 /v PlayerDebugMode /t REG_SZ /d 1 /f
```

### 6. Restart Premiere

The panel appears under **Window → Extensions → AutoCaption**.

---

## Using it

Open a sequence, open the panel, and set:

| Control | What it does |
|---|---|
| **Source** | Mix down the whole active sequence, or transcribe just the selected clip. |
| **Track** | Which video track the panel owns. **It clears this track before placing**, so give it an empty one. |
| **Chunking** | One word at a time, a 2–4 word phrase, or a full line per caption. |
| **Case** | `UPPERCASE`, `Sentence case`, or exactly as transcribed. |
| **Template** | One of Premiere's own 10 built-in caption templates. |
| **Font** | Any installed font family. See [Known limitations](#known-limitations). |

Hit **Generate captions**. A 45-second clip takes roughly 20 seconds end to end. The `.srt` is
written next to your `.prproj`; every temporary file is deleted afterwards, on success and on
failure alike.

To restyle captions after placing them, select the whole caption track and use **Essential
Graphics** — the panel deliberately does not write styling. See below for why.

### Command line

The Python half runs standalone, without Premiere:

```bash
.venv\Scripts\python.exe tools\transcribe.py video.mp4 --model large-v3 --device cuda --lang en
.venv\Scripts\python.exe tools\chunk.py video.words.json --mode phrase --case upper
```

---

## How it works

```
acRenderAudio()       sequence audio -> temp WAV   (or the selected clip directly)
tools/transcribe.py   faster-whisper large-v3, word-level timings
tools/chunk.py        words -> chunks (word / phrase / line  x  upper / sentence / asis)
                      -> writes the .srt, the one lasting deliverable
tools/make_mogrt.py   one .mogrt per caption, with text + duration + font baked
                      into definition.json
acPlace()             importMGT each one onto the owned track — placement only
js/main.js            deletes the temp workdir on success and on failure
```

Transcription stays deliberately dumb about presentation: it emits word-level timings, and every
decision about how captions *look* happens downstream from those.

## Measured performance

Numbers from an RTX 3070 Ti, on a real 44.9-second clip scored against a written script:

- **96.27% accuracy** (WER 3.73%). The only two misses were unvoiced laughter and `two hundred`
  transcribed as `200`.
- **4.6–4.8× realtime** — about 9.5 seconds of transcription for 45 seconds of audio.
- A full run: 38 captions, 38 templates, ~35 MB of temp, all wiped.

---

## Known limitations

- **The Font dropdown is unproven.** The font is written into every template
  (`fonteditinfo.fontEditValue` and `capPropFontEdit`) and is verifiably present in the generated
  file, but nothing confirms Premiere honours it. It may silently do nothing.
- **No size or position controls.** Writing transform values onto a placed graphic was implicated
  in a class of bug that made captions render blank, and has not been cleared. Style through
  Essential Graphics instead.
- **The built-in templates are 1920×1080.** On a vertical sequence they are placed correctly but
  sized for landscape. Authoring your own `.mogrt` is the real fix.
- **No live preview.** The panel used to render one, but Premiere now draws the captions from its
  own template — so a preview drawn by anything else would be a picture of a different renderer.
  The markup is still there, hidden.
- **Premiere 14.x only.** Later versions moved the caption APIs; this panel does not attempt to
  support them.

## Scope

This targets Premiere Pro 2020 specifically, because that release has no scripting access to
captions and therefore needs the workaround. If you are on a newer Premiere, its built-in
transcription is likely a better fit. Pull requests that widen the version range are welcome, but
the `[14.0,14.9]` host range in `CSXS/manifest.xml` is a deliberate statement about what has
actually been tested, not an oversight.

---

## Repository layout

```
CSXS/manifest.xml           CEP 9.0, host range [14.0,14.9]
index.html                  panel UI, styled to match Premiere's own
js/main.js                  orchestration: spawns Python, calls the host, wipes temp
jsx/host.jsx                ExtendScript: context, audio export, track ownership, placement
tools/run_job.py            one entry point: media in, manifest + .srt out
tools/transcribe.py         ffmpeg -> faster-whisper, word timings
tools/chunk.py              chunking and SRT writing
tools/make_mogrt.py         bakes text / duration / font into a .mogrt
tools/list_fonts.py         font families -> file paths, from the Windows registry
tools/check_jsx.py          ES3 linter for host.jsx
tools/render_captions.py    PIL caption renderer (dormant overlay path)
tools/fetch_model.py        model download into models/
```

## Development notes

Things that cost real time here, kept short:

- **`jsx/host.jsx` is re-read from disk on every panel call**, so host edits need no reload.
  `index.html` and `js/main.js` need the panel closed and reopened. A manifest change needs
  Premiere restarted.
- **ExtendScript is ES3.** `var native = ...` is a parse error, because `native` is a reserved
  word there. Run the linter after any host edit — a checker running a newer language than the
  target is not a checker:
  ```bash
  .venv\Scripts\python.exe tools\check_jsx.py jsx\host.jsx
  ```
- **Never call `setValue` on a `Source Text` property.** It does not throw, `getValue()` reads your
  string back, and the graphic then renders blank. It is a structured text document, not a string.
  Bake the text into `definition.json` instead.
- **Never use the QE DOM.** It hard-crashed Premiere here.
- **CEP 9 runs Node 8** — no `fs.rmSync`, no `fs.promises`. The recursive delete in `main.js` is
  hand-rolled for that reason.
- The panel has a **diagnostics button** that places four test clips on a track, each adding one
  variable, so you can scrub and see which one turns invisible. It named the `setValue` bug above
  after three architecture rewrites had failed to.

---

## License

MIT — see [LICENSE](LICENSE).

Adobe, Premiere Pro and the caption templates the panel places are Adobe's. This project ships
none of them; it uses the ones already installed with Premiere.
