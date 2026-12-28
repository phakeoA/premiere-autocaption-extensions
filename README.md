# AutoCaption

A free, fully offline auto-captioning panel for **Adobe Premiere Pro 2020 (14.x)**, which also
runs inside **DaVinci Resolve Studio 21** ([setup](#davinci-resolve-studio-optional)).

Transcribes your sequence locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper),
then places the captions on a track as **editable Motion Graphics clips** — one clip per caption.
Double-click any of them in Premiere and retype. It also writes a `.srt` beside your project file.

English gets a careful listening: two speech models hear every line four times between them and vote
on the doubtful words, then each word is timed against the sound itself.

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
| **GPU** | NVIDIA with 4 GB of free VRAM for `large-v3`. With more free, the panel works in bigger batches (up to 12 GB). Without an NVIDIA card only the command line works, with `--device cpu`, far slower. |
| **ffmpeg** | `ffmpeg` and `ffprobe` on `PATH`, or ffmpeg's `bin` folder copied into `tools/ffmpeg`. |
| **Disk** | ~3 GB for Whisper, ~1 GB for the two extra models, ~2.3 GB for the virtual environment. |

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

### 3. Download the models

~4 GB. They land in `models/` inside the project rather than in a hidden user-profile cache.

```bash
.venv\Scripts\python.exe tools\fetch_model.py large-v3
.venv\Scripts\python.exe tools\fetch_model.py extras
```

`extras` are a second speech recognizer and a letter model, which the careful listening of English
needs. Without them the panel still works, on Whisper alone: more words are wrong and most words
light up about a tenth of a second off.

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

### DaVinci Resolve Studio (optional)

The same panel also runs inside **DaVinci Resolve Studio 21** as a Workflow Integration plugin
(Workflow Integrations are a Studio feature). Steps 1–3 above are shared; then:

1. Run `resolve\install.cmd` once. It links the `resolve\` folder into Resolve's
   `Workflow Integration Plugins` folder, so later edits to the repo are live. A portable Resolve
   has to be open while you run it.
2. In Resolve: **Preferences → System → General → External scripting using: Local.** The panel
   talks to Resolve through its scripting API from a Python helper (`tools/resolve_host.py`).
3. Restart Resolve. The panel is under **Workspace → Workflow Integrations → AutoCaption**.
4. In each project, put one **Text+** in the Media Pool. Resolve 21 will not drag **Effects →
   Titles → Text+** straight into the Media Pool, so drag it onto any timeline first, then drag
   that clip from the timeline into the Media Pool (the timeline clip can go afterwards). Captions
   are copies of that title: style it first if you want (font, colour, shadow), and the panel keeps
   whatever it does not set itself.

What is different in Resolve:

- Each caption is a **Text+ title** on a video track, placed with exact start and end frames.
  Select one and edit its text in the Inspector.
- **Spoken word: Highlight it in yellow** lights the word being said in yellow, moving word by
  word as it is spoken. Each caption's Fusion comp gets a second Text+ ("Highlight") linked to
  the one you edit, so a fixed typo keeps the yellow on its word as long as the word count stays.
  **Yellow-word look** sets every control for that style in one click: Arial Black at 6.3 %
  (68 px at 1080p), a 7 px black outline, the caption 87 % of the way down, the yellow word on,
  whole phrases in sentence case.
- **Track** defaults to **New track on top**, or to the track an earlier run made, if that is on top
  and still called Captions. The panel only ever clears clips it placed itself (it marks each
  caption's comp); footage, effects, title cards and captions made any other way are listed but
  cannot be picked. A preview goes on a track of its own, which the next run takes away.
- **Source** is **Whole timeline** (its audio is rendered through the Deliver page) or **Clip under
  playhead** (Resolve's API cannot read the timeline selection). Your render settings, page,
  playhead and In/Out marks are put back after a run.
- **Source: Voice tracks, a colour each** is for recordings where every speaker has an audio track
  of their own. Give each voice a colour and leave game sound and music on **Not a voice**. The
  panel mutes the other audio tracks, renders one voice at a time and puts the mutes back. Each
  voice gets its own track of captions in its colour, named after its audio track, and the next run
  replaces that track. White captions light the spoken word in yellow, the other colours in white.
  When two people talk at once, the second one's caption moves up a row until the sentence ends.
- Size, outline and position work as in Premiere. Text+ units were measured from rendered frames:
  Size is the em as a share of the frame height, and the outline width is how far it reaches past
  the letters. A stock Text+ sits mid-frame, so an unstyled template is moved to 80 % of the way
  down; a template you positioned keeps its own place.
- **Existing captions** (resize, pop-in) and the style matrix are Premiere-only for now and are
  hidden in Resolve.

---

## Using it

Open a sequence, open the panel, and set:

| Control | What it does |
|---|---|
| **Source** | Mix down the whole active sequence, or transcribe just the selected clip. |
| **Track** | Which video track the panel owns. **It clears this track before placing**, so give it an empty one. |
| **Chunking** | One word at a time, a 2–4 word phrase, whole phrases of up to 6 words, or a full line per caption. Captions break at pauses, commas and the joints of a sentence. |
| **Case** | `UPPERCASE`, `Sentence case`, or exactly as transcribed. |
| **Names** | Names and unusual words, separated by commas. The panel gives them to Whisper as a hint and spells words that sound the same your way. It remembers the list. |
| **Swearing** | **Star out swear words** writes `f***` and `sh*t` in the captions and in the `.srt`. Off by default. |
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
will produce. In Premiere it lives on the owned track and is cleared by the next placement.

Hit **Generate captions**. The `.srt` is written next to your `.prproj`; every temporary file is
deleted afterwards, on success and on failure alike.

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

The Python half runs standalone, without Premiere. This is the whole run up to the placing, and
leaves `video.srt`:

```bash
.venv\Scripts\python.exe tools\run_job.py --media video.mp4 --workdir temp\run --srt video.srt --mode long --case sentence --names "Ann, Valorant" --target textplus --font Arial --size-pct 6 --width 1920 --height 1080
```

Whisper alone, in two steps:

```bash
.venv\Scripts\python.exe tools\transcribe.py video.mp4 --model large-v3 --device cuda --lang en
.venv\Scripts\python.exe tools\chunk.py video.words.json --mode phrase --case upper
```

---

## How it works

```
acRenderAudio()       sequence audio -> temp WAV   (or the selected clip directly)
tools/listen.py       English: hears each stretch of speech four times (Whisper large-v3 with
                      the lines around it, without them, and slowed down; then Parakeet),
                      votes on the doubtful words, times every word by its letters
tools/transcribe.py   other languages, or no extra models: Whisper large-v3 alone
tools/chunk.py        words -> chunks (word / phrase / long / line  x  upper / sentence / asis)
                      -> writes the .srt, the one lasting deliverable
tools/style_mogrt.py  one .mogrt per caption, in a single pass: text + duration
                      into definition.json, position/scale into the graphic XML,
                      font/size into the style sheet
acPlace()             importMGT each one onto the owned track — placement only
js/main.js            deletes the temp workdir on success and on failure
```

Transcription stays deliberately dumb about presentation: it emits word-level timings, and every
decision about how captions *look* happens downstream from those.

Votes settle a doubtful word first. The letter model then scores how well each candidate fits the
sound, and can overrule a narrow vote. The same model gives the time of each letter, and the word is
stretched to where its sound rises out of the background and sinks back into it.

Speech detection passes over a single shouted word now and then. On a clean voice track such short
loud sounds are listened to as well, and count only when both speech models hear the same word.

## Measured performance

Scored against captions corrected by hand, on a nine-minute gaming video with two voices and a list
of names:

| Recording | Wrong words | Whisper alone | Word starts off by (median) | Whisper alone |
|---|---|---|---|---|
| A person, on a track of their own | 3.4% | 8.8% | 0.007 s | 0.103 s |
| A synthetic voice, on its own track | 2.0% | 2.6% | 0.003 s | 0.137 s |
| The finished mix, with game sound | 4.2% | 9.1% | 0.013 s | 0.137 s |

Those captions were timed with the same kind of letter model, which flatters the times. A Windows
speech voice reports exactly when it says each word: against that, half of the word starts are
within 0.025 s and nine in ten within 0.055 s. Whisper alone gets 0.110 s and 0.205 s.
`tools/check_listening.py` repeats this test.

Nine minutes of sound take 40 seconds on an RTX 5090, loading included. The careful listening has
not been timed on a smaller card yet. Whisper alone ran at 4.6–4.8× realtime on an RTX 3070 Ti.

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
- **Some words are still misheard**, about 2 to 4 in 100 in the recordings above, mostly mumbled or
  spoken over loud game sound. Read the captions once before you publish them.
- **Only English gets the careful listening.** Whisper alone reports the first word after a pause
  starting up to 0.9 s early, because its start lands in the back of the pause. For the other
  languages the panel detects real speech boundaries and holds those word starts back, before
  captions are grouped.
- **Pop-in scales the rendered frame, not the vector text.** It animates the clip's Motion
  effect, which rasterises first, so the text may look a touch soft on the two or three frames
  where it overshoots past 100%. It is back to full sharpness once the pop settles.
- **Undo pop-in with Remove, not Ctrl+Z.** Premiere records every keyframe as its own undo
  step, so one run leaves hundreds of them. **Remove** reverses the whole run in one click.
- **The Resolve side is newer and less tested than the Premiere side.** A nine-minute run on the
  voice tracks, a short one on the whole timeline and the preview were checked in Resolve Studio
  21.0.2, with a script pressing the panel's buttons. Nobody has worked with the panel by hand
  inside Resolve yet.
- **Premiere 14.x only.** Later versions moved the caption APIs; this panel does not attempt to
  support them.

## Scope

This targets Premiere Pro 2020 specifically, because that release has no scripting access to
captions and therefore needs the workaround. If you are on a newer Premiere, its built-in
transcription is likely a better fit. Pull requests that widen the version range are welcome, but
the `[14.0,14.9]` host range in `CSXS/manifest.xml` is a deliberate statement about what has
actually been tested, not an oversight.

The Resolve plugin targets Resolve Studio 21.0. Resolve Studio has its own subtitle
generator; this panel exists for the same transcription, chunking and styling in both editors.

---

## Repository layout

```
CSXS/manifest.xml           CEP 9.0, host range [14.0,14.9]
index.html                  panel UI, styled to match Premiere's own
js/main.js                  orchestration: spawns Python, calls the host, wipes temp
jsx/host.jsx                ExtendScript: context, audio export, track ownership, placement
tools/run_job.py            one entry point: media in, manifest + .srt out
tools/listen.py             the careful listening, start to finish
tools/sound.py              ffmpeg -> samples, loudness, stretches of speech
tools/whisper_ear.py        Whisper in batches sized to the free VRAM, with hints
tools/second_ear.py         Parakeet TDT 0.6B v2, on the CPU
tools/letters.py            the letter model: how a word can be said, and when it was
tools/voting.py             lines the hearings up and settles the doubtful words
tools/word_times.py         where each word starts and ends in the sound
tools/wording.py            names, capitals and swear-word stars
tools/transcribe.py         ffmpeg -> faster-whisper, word timings
tools/phrasing.py           where a caption may break
tools/turns.py              the captions of several voices on one screen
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
tools/check_words.py        votes, word times, names and line breaks, on made-up sound
tools/check_listening.py    a spoken test text through the whole run (needs the models)
tools/check_panel_run.py    the panel clicked through in a hidden browser: panel_stub.js
                            stands in for Resolve, panel_steps.js does the clicking
tools/check_all.py          runs every check; --quick skips those that need the models
tools/fetch_model.py        model download into models/
resolve/                    the DaVinci Resolve Workflow Integration plugin (Electron):
                            manifest.xml, main.js, preload.js, install.cmd
tools/resolve_host.py       the Resolve half of host(): context, audio render, Text+
                            placement, read-back -- over Resolve's external scripting API
tools/resolve_probe.py      checks resolve_host against the running Resolve on a scratch
                            timeline, and measures Text+ size and outline units;
                            --highlight checks the yellow word in exported stills
tools/check_resolve_host.py resolve_host against a fake Resolve, plus main.js's call parser
tools/check_resolve_panel.py the panel run hidden under Resolve's own Electron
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

The speech models are downloaded, not shipped: OpenAI's Whisper large-v3 in the
[faster-whisper version](https://huggingface.co/Systran/faster-whisper-large-v3) (MIT), NVIDIA's
[Parakeet TDT 0.6B v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) (CC-BY-4.0) in the
[ONNX version by istupakov](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx), and Meta's
[wav2vec2-base-960h](https://huggingface.co/facebook/wav2vec2-base-960h) (Apache 2.0) in the
[ONNX version by Xenova](https://huggingface.co/Xenova/wav2vec2-base-960h).
