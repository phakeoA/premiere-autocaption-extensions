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
git clone https://github.com/phakeoA/premiere-autocaption-extensions.git
```

Clone it wherever you like — it does not need to live in Adobe's extensions folder, step 4 links it
there.

### 2. Create the environment

The panel launches `.venv/Scripts/pythonw.exe` directly, so the venv must be at `.venv` inside the
project folder. (`pythonw.exe`, not `python.exe`: the console-subsystem build would open a console
window on every run, and that window takes the foreground — which throws you out of Premiere.
Any standard `venv` or `uv venv` creates both.)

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
mklink /J "%APPDATA%\Adobe\CEP\extensions\com.phakeo.autocaption" "C:\path\to\premiere-autocaption-extensions"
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
| **Size** | Caption size as a percent of frame height, so one setting reads the same at any resolution. |
| **Outline** | Draws an outline around every caption, which is what keeps text readable over bright or busy footage. The colour is chosen for you from the template's own text colour — black on light text, white on dark. |
| **Thickness** | Outline width as a percent of the **text** size, so it holds its proportion when you move **Size**. |
| **Vertical / Horizontal** | Fine trims around the template's own position. |

Every slider takes a typed value as well as a drag, and has a **↻** button that returns just that
one control to its default. A control sitting at its default is shown dimmed and italic, with its
↻ greyed out — that is the panel telling you it writes nothing at all for that setting, leaving
the template's own value alone.

**Preview at playhead** places a single caption at the playhead using the current settings and
updates it as you move a slider. Premiere renders it, so it cannot misrepresent what **Generate**
will produce. It lives on the owned track and is cleared by the next placement.

Hit **Generate captions**. A 45-second clip takes roughly 20 seconds end to end. The `.srt` is
written next to your `.prproj`; every temporary file is deleted afterwards, on success and on
failure alike.

Captions are sized for your sequence automatically — caption size is a percent of frame height, so
one setting reads the same on 1080×1920, 1920×1080 or 4K. To change anything else after placing,
select the whole caption track and use **Essential Graphics**.

### Existing captions: resize and pop-in

The **Existing captions** section works on captions that are *already placed*. Most likely you
have already fixed them by hand, so it never re-bakes, re-places or clears anything. It changes
only each clip's **Motion** Scale and Position. The text is never read or written.

| Control | What it does |
|---|---|
| **Captions on** | The track to work on. Nothing on it is cleared, moved or retyped. |
| **Centre** | Where the middle of your captions sits, as % of the frame height from the top. Captions shrink toward this point and pop out of it. |
| **Scale** | How big the captions on this track are, as % of the size they were generated at. It shows their current size whenever the track is read. |
| **Length** | How long the pop takes, in seconds (0.20 s = 6 frames at 29.97). |
| **Bounce** | How far past full size the caption overshoots before settling. 0 gives a plain ease-in. |

**Resizing.** Move **Scale** and press **Resize every caption**. Each caption shrinks (or grows)
about its own middle, so none of them moves. A pop already on a caption is resized with it. To
undo, set Scale back to 100 and press it again. Pressing it twice at the same value changes
nothing. A caption you sized on its own keeps its proportion to the rest. Scale above 100 can
look slightly soft, because Motion enlarges the rendered image, not the text.

**Pop-in.** Each caption grows in from about half size, overshoots slightly and settles, over its
first few frames.

1. Park the playhead on a caption and press **Test at playhead**. Only that caption gets the pop.
   Scrub it. If it grows out of its own middle, **Centre** is right. If it grows from above or
   below its middle, move **Centre** and the test replays by itself.
2. Press **Pop every caption**.
3. **Remove** takes the pop off every caption on the track, back to exactly how it was.

Premiere offers no script access to where a caption sits on screen, which is why **Centre** is a
setting and not a calculation. The panel remembers it, so you set it once per template and frame
shape, and the pop test is how you check it. The pop leaves alone any caption that already has
Scale or Position keyframes of its own, and lists it in the log. It also skips a caption shorter
than three frames. The resize does include such captions: it scales every keyframe about the same point, so
their animation keeps its shape. A caption you moved on its own keeps its own pivot in both.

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
tools/style_mogrt.py  one .mogrt per caption, in a single pass: text + duration
                      into definition.json, position/scale into the graphic XML,
                      font/size into the style sheet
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

- **An unknown font silently falls back.** Premiere renders a graphic whose font name it cannot
  resolve using a default face, with no error anywhere. The panel therefore reads the PostScript
  name out of the font file itself rather than guessing it from the family name — but if you hand
  the tooling a name directly, a wrong one will look like it worked.
- **The position sliders are deliberately narrow.** Adobe's templates already place the caption
  correctly, and the vertical range stops at 0.62 because 0.64 renders only the top edge of the
  text and 0.66 is off frame entirely. They are a trim, not a free placement control, and at
  their default the panel writes no position at all.
- **A font that cannot be measured leaves the size alone.** Caption length is chosen by measuring
  real glyph widths against the template's text box. If the chosen face cannot be read (Symbol,
  Webdings and Wingdings have no usable character map), the panel writes neither the font nor the
  size and the template renders exactly as Adobe shipped it — and says so in the log. It will not
  bake a size it cannot check, because text wider than the box is silently clipped, not wrapped.
- **The built-in templates are composed at 1920×1080** and Premiere fits that composition to your
  sequence. Rebuilding the composition to the sequence's real size was tried and **reverted** — it
  broke rendering outright. Authoring your own `.mogrt` at your sequence's size is the real fix for
  *look*.
- **Word timings are corrected against the audio.** Whisper reports the first word after a pause
  starting up to 0.9 s early — its start lands in the back of the pause. The panel detects real
  speech boundaries and holds those word starts back, before captions are grouped.
- **Pop-in scales the rendered frame, not the vector text.** It animates the clip's Motion
  effect, which rasterises first, so the text may look a touch soft on the two or three frames
  where it overshoots past 100%. It is back to full sharpness once the pop settles.
- **Undo pop-in with Remove, not Ctrl+Z.** Premiere records every keyframe as its own undo
  step, so one run leaves hundreds of them. **Remove** reverses the whole run in one click.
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
tools/style_mogrt.py        the bake layer: everything a .mogrt carries
tools/style_matrix.py       diagnostic strip, one variable per caption
tools/list_fonts.py         font families -> paths + PostScript names (registry + sfnt)
tools/check_jsx.py          ES3 linter for host.jsx
tools/check_style_mogrt.py  self-check for the bake layer, no fixtures needed
tools/check_panel_args.py   checks main.js spawns Python with flags Python accepts
tools/check_pop.py          runs the resize and pop-in code under Windows' own ES3 engine
                            (JScript), against a mock Premiere, and fences it off from text
                            and clips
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
  .venv\Scripts\python.exe tools\check_all.py
```
- **`js/main.js` builds each Python command line by hand**, and argparse exits 2 on an unknown
  flag — which surfaces as a bare exit code the panel cannot explain. After changing either side:
  ```bash
  .venv\Scripts\python.exe tools\check_panel_args.py
  ```
- **The bake layer rewrites a zip inside a zip inside a gzip, and every failure mode is silent** —
  the file still parses, still reads back what you wrote, and the caption renders blank or wrong.
  After any change to `style_mogrt.py`:
  ```bash
  .venv\Scripts\python.exe tools\check_style_mogrt.py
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
