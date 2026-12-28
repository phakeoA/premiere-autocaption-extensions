"""One entry point the panel calls: media in, a placeable caption overlay out.

Emits JSON lines on stdout so the panel can show progress without parsing prose:
    {"stage":"audio","pct":5,"msg":"Extracting audio"}
    {"stage":"done","overlay":"...","srt":"...","count":38}
    {"stage":"error","msg":"..."}

Temp discipline (the rule is no mess left behind):
  - Everything transient lives in --workdir, which the PANEL deletes after placing.
    The overlay .mov must outlive this process long enough for Premiere to import
    it, so it cannot be deleted here.
  - Intermediates (audio, caption PNGs, concat list) are deleted as soon as the
    step that needed them is done.
  - The .srt is the one deliverable and is written outside workdir, beside the video.
"""

import argparse
import json
import os
import shutil
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import chunk as chunker            # noqa: E402
import font_metrics                # noqa: E402
import list_fonts                  # noqa: E402
import listen                      # noqa: E402
import style_mogrt                 # noqa: E402
import transcribe as tr            # noqa: E402
import turns                       # noqa: E402
import wording                     # noqa: E402

# A box with no measurable width is point text (Simple Web Caption is 0 x 0): it
# never wraps, so the only limit is the frame. Adobe's own boxed templates are
# 1783 of a 1920-wide comp, so borrow that ratio rather than inventing one.
_POINT_TEXT_MARGIN = 1783.0 / 1920.0

COMPACT = 1080.0 / 1783.0

ROW_HEIGHT = 1.35


def emit(**kw):
    sys.stdout.write(json.dumps(kw) + "\n")
    sys.stdout.flush()


def discard(path):
    """Delete a temp file the moment it stops being needed, never at the end."""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


# The panel's own default, named once. It is argparse's default AND
# resolve_style's, because the two drifted the moment they were written
# separately: resolve_style defaulted to 0.0, which stroke_px floors to the 1 px
# hairline that style_mogrt refuses to accept from anyone else.
DEFAULT_STROKE_PCT = 8.0


def _face_and_box(template, font_name):
    """(face, postscript_name, box_width, tracking, sheet) for whatever font
    will RENDER.

    Which is not always the font the panel chose. If no font is picked, or the
    chosen one cannot be opened, the template keeps its own typeface -- so that
    is the one to measure. Reverse-mapping its PostScript name back to a file is
    what makes a size-only run measurable at all.

    `sheet` is the template's own style as read, or None when it has none this
    module can decode. The outline needs three things out of it that the font
    measurement does not: the size it is a percent OF, the fill it has to
    contrast against, and whether the template already draws an outline.
    """
    try:
        info = style_mogrt.read_style(template)
    except style_mogrt.StyleError:
        return None, None, 0, 0, None
    sheets = info.get("sheets") or []
    if not sheets:
        return None, None, 0, 0, None

    width = sheets[0].get("box", (0, 0))[0] or 0
    if width <= 0:
        frame = info.get("framesize") or (1920, 1080)
        width = frame[0] * _POINT_TEXT_MARGIN
    tracking = sheets[0].get("tracking") or 0

    chosen_ps = list_fonts.postscript_for_family(font_name) if font_name else None
    candidates = []
    if chosen_ps:
        path = list_fonts.families().get(font_name)
        if path:
            candidates.append((path, chosen_ps))
    # The template's own face, as the fallback to MEASURE (never to bake -- it is
    # already in the template).
    candidates.append((list_fonts.path_for_postscript(sheets[0].get("font")), None))

    for path, ps in candidates:
        if not path:
            continue
        try:
            return font_metrics.Font(path), ps, width, tracking, sheets[0]
        except (font_metrics.FontError, OSError):
            continue
    return None, None, width, tracking, sheets[0]


def resolve_style(template, height, font_name, size_pct,
                  stroke=False, stroke_pct=DEFAULT_STROKE_PCT):
    """(style, budget) -- ONE decision, because they must never disagree.

    ⛔ THESE WERE TWO FUNCTIONS AND THE SPLIT WAS A BUG. `resolve_style` baked a
    font size unconditionally while `caption_budget` returned None whenever the
    font could not be measured -- so an unmeasurable font got the RAISED size
    baked in and the chunker fell back to its 24-character rule, which is
    calibrated for the stock 105 px. That combination is exactly the shipping
    truncation of 01_traps.md SS34, reached by failing OPEN. It was reachable
    three ways: before the font list finishes loading, if listing fonts fails at
    all, and for any installed face with no usable cmap (Symbol, Webdings,
    Wingdings all raise here).

    🔑 THE RULE: never bake a size we cannot measure. If no face can be measured,
    nothing is written -- not the size, not the font -- and the template renders
    exactly as Adobe shipped it, which is the one configuration known to be
    self-consistent. The caller reports that, loudly, because a size slider that
    silently does nothing is its own defect.

    Position is never written here at all: matrix v5 showed the stock template
    already places the caption correctly and every value tried moved it away from
    right (SS28). The comp rebuild is not written either: v6 showed it breaks
    rendering outright (SS29).

    🔑 THE OUTLINE IS WRITTEN IN BOTH STATES, BUT ONLY WHEN THERE IS SOMETHING TO
    WRITE. A checkbox reports the state of the thing it names, so unticking it
    has to switch a template's own outline OFF, not merely decline to add one --
    that is why `off` is a write at all. But it is a write only when the template
    actually draws one.
    ⛔ Sending `stroke=False` unconditionally was a REGRESSION, and a bad one:
    it made `wants_blob` true on every single run, which (a) put the blob
    decode/encode on the default path 38 times per job for nothing, and (b) armed
    `restyle`'s "no text style sheet" refusal on templates that previously
    rendered fine untouched -- so a user's own non-text .mogrt went from working
    to killing the job at pct 80, after transcription and after the .srt.
    Asking the template first costs one field of a read we already do.
    """
    face, chosen_ps, width, tracking, sheet = _face_and_box(template, font_name)
    sheet = sheet or {}

    # The size the text will RENDER at, which is the size the outline is a
    # percent of -- ours when we bake one, the template's own when we do not.
    if face is None:
        style, budget, base_px = {}, None, sheet.get("size")
    else:
        base_px = style_mogrt.font_px(height, size_pct)
        style = {"font_size": base_px}
        # Bake the family only when it resolved to a real PostScript name. Baking
        # a family name instead would be a silent no-op: Premiere falls back
        # without complaining, so it looks like it worked (SS21).
        if chosen_ps:
            style["font"] = chosen_ps
        budget = font_metrics.LineBudget(face, base_px, width, tracking)

    if stroke and base_px:
        style["stroke"] = True
        style["stroke_width"] = style_mogrt.stroke_px(base_px, stroke_pct)
        # Derived from the template's own fill, never hardcoded: an outline the
        # same colour as the text is not an outline, and the panel has no colour
        # control to offer as an escape. See style_mogrt.outline_color.
        # ⚠️ `effective_fill`, not `fill`. read_style reports BOTH the sheet's
        # copy and the one that will actually render (mDefaultRun wins where it
        # exists, 01_traps.md SS42) -- and restyle's invisible-outline guard
        # compares the EFFECTIVE pair. Deriving the colour from the sheet while
        # the guard judges the effective copy means that on a template whose two
        # copies disagree we can pick a colour equal to the rendering fill and
        # raise the very StyleError outline_color exists to make unreachable.
        style["stroke_color"] = style_mogrt.outline_color(
            sheet.get("effective_fill", sheet.get("fill")))
        # Every template ships the outline painted OVER the fill, where half its
        # width eats inward and a heavy outline closes up the letterforms. A
        # caption outline reads correctly the other way round, so this is flipped
        # with the outline and left alone without it.
        # ⚠️ UNVERIFIED IN PREMIERE -- the style matrix's `stroke` cell set pins
        # both orderings side by side so one scrub settles it.
        style["fill_over_stroke"] = True
    elif sheet.get("effective_stroke_on", sheet.get("stroke_on")):
        # Same reason as the colour above: "does this template draw an outline"
        # has to be asked of the copy that RENDERS, or unticking the box declines
        # to switch off an outline the default run has switched on.
        style["stroke"] = False
    return style, budget


def resolve_style_textplus(width, height, font_name, size_pct,
                           stroke=False, stroke_pct=DEFAULT_STROKE_PCT,
                           highlight=False):
    """(style, budget) for a DaVinci Resolve Text+ caption -- resolve_style's twin.

    Same rule: never write a size we cannot measure. One difference: a Text+
    template's own typeface cannot be read from outside Resolve (its comp exists
    only once a copy sits on a timeline), so there is no template face to fall
    back on and a font is REQUIRED. The panel always has one selected unless the
    font list failed to load, and that already says so loudly.

    Text+ is POINT text: it never wraps, so the line's room is the frame width less
    the margin Adobe's boxed templates leave -- the ratio Premiere's own point-text
    template is measured with (_POINT_TEXT_MARGIN).

    Nothing is baked: tools/resolve_host.py writes these values into each caption's
    Text+ inputs and reports what the tool then holds.

    `highlight` = the spoken word drawn yellow over the caption (a second Text+
    inside each caption's comp, resolve_host.highlight_lua); the manifest then
    carries every word's start time.
    """
    if not width or not height:
        raise RuntimeError("the frame size is unknown: pass --width and --height")
    path = list_fonts.families().get(font_name) if font_name else None
    if not path:
        raise RuntimeError("Pick a font. In Resolve the caption size is measured "
                           "against the font file, and a Text+ template's own "
                           "face cannot be read from outside Resolve.")
    try:
        face = font_metrics.Font(path)
    except (font_metrics.FontError, OSError) as exc:
        raise RuntimeError("Could not measure %s: %s" % (font_name, exc))
    base_px = style_mogrt.font_px(height, size_pct)
    budget = font_metrics.LineBudget(face, base_px, width * _POINT_TEXT_MARGIN, 0)
    style = {"font": font_name, "font_size": base_px, "stroke": bool(stroke),
             "highlight": bool(highlight)}
    if stroke:
        style["stroke_pct"] = stroke_pct
        style["stroke_width"] = style_mogrt.stroke_px(base_px, stroke_pct)
    return style, budget


def look_of(voices, k):
    return {"voice": k, "fill": voices[k]["fill"], "highlight_rgb": voices[k]["spoken"]}


def build_textplus(job, chunks, style, budget, position, offset, audible_end, voices=()):
    """The Resolve manifest: times, text and ONE run-wide style.

    No files per caption -- Text+ takes its text and style at runtime -- so this is
    the Premiere bake loop minus the bake. The per-caption shrink survives: a
    single word wider than the frame gets its own smaller size, which
    resolve_host.py writes into that caption alone.

    t1 is carried as well as t0. Premiere's importMGT takes a duration baked into
    the template; AppendToTimeline needs both ends. So is each word's start
    ("words", one per space-separated word of the text, same clock), which the
    highlighted-word style switches on.
    """
    items, shrunk = [], 0
    for c in chunks:
        end = max(min(c["t1"], audible_end), c["t0"] + 1.0 / job.fps)
        item = {"text": c["text"], "t0": round(c["t0"] + offset, 4),
                "t1": round(end + offset, 4),
                "words": [round(s + offset, 4) for s in c.get("starts", [])]}
        if voices:
            item.update(look_of(voices, c["voice"]))
        if c.get("row"):
            raised = c["row"] * ROW_HEIGHT * style["font_size"] / float(job.height)
            x, y = position or (0.5, 0.5)
            item["position"] = [x, round(y - raised, 4)]
        if not budget(c["text"]):
            smaller = budget.max_size(c["text"])
            if smaller and smaller < style["font_size"]:
                item["font_size"] = smaller
                shrunk += 1
        items.append(item)
    if shrunk:
        emit(stage="templates", pct=87,
             msg="%d caption(s) held a word too wide for the frame; "
                 "those were sized down to fit" % shrunk)
    manifest = os.path.join(job.workdir, "manifest.json")
    with open(manifest, "w", encoding="utf-8") as f:
        json.dump({"fps": job.fps, "target": "textplus", "template": job.template,
                   "style": style, "position": position, "items": items,
                   "voices": [voice["name"] for voice in voices]},
                  f, ensure_ascii=False)
    return manifest, items


def voices_in(path):
    if not path:
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def hear(job, sources, names):
    emit(stage="transcribe", pct=5, msg="Loading the speech models")
    lacking = listen.missing(job.lang)
    if lacking:
        emit(stage="transcribe", pct=6, msg=lacking)
    listener = None if lacking else listen.Listener(job.model, names)
    heard, duration = [], 0.0
    for k, (name, media) in enumerate(sources):
        def tell(share, msg):
            emit(stage="transcribe", pct=int(10 + 58 * (k + share) / len(sources)),
                 msg="%s: %s" % (name, msg) if name else msg)

        tell(0, "Extracting audio")
        words, seconds = (listener.listen(media, job.workdir, tell) if listener
                          else hear_simply(job, media, names, tell))
        heard.append(words)
        duration = max(duration, seconds)
    return heard, duration


def hear_simply(job, media, names, tell):
    wav = os.path.join(job.workdir, "audio.wav")
    tr.extract_audio(media, wav)
    tell(0.2, "Listening")
    # Reuse the wav already extracted; otherwise transcribe() extracts a second
    # copy into the project folder and leaves it behind.
    spelled = " %s." % ", ".join(names) if names else ""
    result = tr.transcribe(media, model_name=job.model, device="cuda",
                           lang=job.lang, wav=wav,
                           initial_prompt=tr.PUNCTUATION_PROMPT + spelled)
    # Read the audio's own speech boundaries BEFORE the wav is discarded, and
    # correct the word starts with them. Whisper's first word after a pause begins
    # at the BACK OF THE PAUSE -- median 0.43s early, worst 0.88s measured.
    #
    # This happens here, upstream of chunking, and that ordering is the point: the
    # chunker breaks captions on `max_gap`, and the uncorrected timings were
    # collapsing real pauses below that threshold, so it failed to break where a
    # new sentence began. (tr.anchor_word_starts)
    segments = tr.speech_segments(wav)
    discard(wav)
    anchored = tr.anchor_word_starts(result["words"], segments)
    nudged = sum(1 for a, b in zip(result["words"], anchored) if b["t0"] > a["t0"] + 1e-6)
    if segments:
        tell(0.95, "%d speech runs; %d word start(s) held back to the voice"
                   % (len(segments), nudged))
    return anchored, result["duration"]


def build(job):
    """Run the pipeline. `job` is the parsed command line.

    Taking the whole options object rather than sixteen positional parameters is
    deliberate: argparse stays the single source of truth for the panel <-> Python
    contract. The previous signature had to be hand-forwarded from argparse, and
    the two lists silently drifted the moment an option was added or removed.
    """
    workdir, fps = job.workdir, job.fps
    if not os.path.isdir(workdir):
        os.makedirs(workdir)

    if job.target == "textplus":
        style, budget = resolve_style_textplus(job.width, job.height, job.font,
                                               job.size_pct, job.stroke == "on",
                                               job.stroke_pct, job.highlight == "on")
    else:
        style, budget = resolve_style(job.template, job.height, job.font,
                                      job.size_pct, job.stroke == "on",
                                      job.stroke_pct)
    # Written ONLY when asked for. The stock template is correct, so the default
    # is to leave it alone rather than re-assert a value (01_traps.md SS28).
    #
    # ⛔ This used to key off `y` alone, so `--x 0.42` with no `--y` was accepted,
    # parsed, and SILENTLY IGNORED -- the horizontal trim did nothing at all. It
    # was unreachable while nothing sent x on its own; the sliders make it a
    # one-click path. Either axis now writes, with the other left at centre.
    position = None
    if job.x is not None or job.y is not None:
        position = (0.5 if job.x is None else job.x,
                    0.5 if job.y is None else job.y)
    scale = job.scale

    names = wording.names_in(job.names)
    voices = voices_in(job.voices)
    started = time.time()
    heard, duration = hear(job, [(v["name"], v["media"]) for v in voices]
                           or [("", job.media)], names)
    seconds = time.time() - started
    if not any(heard):
        raise RuntimeError("no speech found in the audio")

    emit(stage="chunk", pct=70,
         msg="%d words in %.0fs" % (sum(len(words) for words in heard), duration))
    if budget:
        emit(stage="chunk", pct=72, msg="Caption budget: %s" % budget.describe())
    else:
        # Loud, not silent. The size was NOT applied, and a slider that quietly
        # does nothing is the failure this whole path exists to prevent.
        emit(stage="chunk", pct=72,
             msg="No font could be measured, so size and font were left alone "
                 "and the template renders as Adobe shipped it")
    # ⛔ The outline is NOT reported here, even though this is where the other
    # settings are. Nothing has been baked yet at pct 72, so any line printed now
    # could only restate the request -- which is how "Outline on, 16 px" came to
    # be printed for a template that received neither. It is reported after the
    # captions are built, out of what restyle() says it actually wrote.
    #
    # The one thing worth saying up front is a refusal, because it changes what
    # the user should do next rather than describing what happened.
    if job.stroke == "on" and not style.get("stroke"):
        emit(stage="chunk", pct=73,
             msg="Outline was asked for but this template's text size could not "
                 "be read, so there is nothing to size an outline against and "
                 "it was left off")
    compact = budget and job.mode == "long" and (job.width or 0) > job.height
    chunks = []
    for k, words in enumerate(heard):
        said = chunker.chunk_words(words, mode=job.mode, case=job.case,
                                   fits=budget.narrowed(COMPACT) if compact else budget,
                                   names=names, stars=job.stars == "on")
        chunks += [dict(c, voice=k) for c in said]
    if voices:
        chunks = turns.share_the_screen(chunks)
    if not chunks:
        raise RuntimeError("transcript produced no caption chunks")

    # The .srt is the deliverable, so it is written before the fragile part.
    #
    # 🔑 In MEDIA time, deliberately, and before the timeline offset below. The
    # .srt is written beside the source video and is opened against that video,
    # so it must match the file's own clock -- while the clips placed on the
    # timeline must match the sequence's. Same captions, two clocks; conflating
    # them is the bug this whole section exists to prevent.
    with open(job.srt, "w", encoding="utf-8") as f:
        f.write(chunker.to_srt(chunks))
    emit(stage="srt", pct=75, msg="Wrote %s" % os.path.basename(job.srt))

    # Media time -> sequence time. Both defaults are 0 for the mixdown path,
    # where the media IS the sequence and this is a no-op.
    audible_end = job.clip_out if job.clip_out is not None else float("inf")
    trimmed = [c for c in chunks if job.clip_in <= c["t0"] < audible_end]
    if trimmed != chunks:
        # Captions for audio the edit cut away have nowhere to go: placing them
        # would put words on screen over a part of the clip that is not there.
        emit(stage="templates", pct=78,
             msg="%d caption(s) fall outside the clip's trim and were dropped"
                 % (len(chunks) - len(trimmed)))
        chunks = trimmed
        if not chunks:
            raise RuntimeError("every caption falls outside the selected clip's "
                               "in/out range")
    offset = job.clip_start - job.clip_in

    if job.target == "textplus":
        manifest, items = build_textplus(job, chunks, style, budget, position,
                                         offset, audible_end, voices)
        emit(stage="done", pct=100, manifest=manifest, srt=job.srt,
             count=len(items), templates=0,
             seconds=round(seconds, 1))
        return

    # One template PER CAPTION now, because the text is baked into it rather than
    # written afterwards -- setValue() on Source Text renders the graphic blank.
    # Deduping by duration is no longer possible; the temp files are wiped anyway.
    emit(stage="templates", pct=80, msg="Preparing %d captions" % len(chunks))
    items = []
    shrunk = 0
    # The bake report of the first caption that used the run-wide style, so the
    # outline line below describes the run rather than its last exception.
    typical = None
    for i, c in enumerate(chunks):
        # Clamp the tail to the clip's out-point so a caption cannot outlive the
        # clip it belongs to.
        end = min(c["t1"], audible_end)
        seconds = max(end - c["t0"], 1.0 / fps)
        out = os.path.join(workdir, "cap_%03d.mogrt" % i)
        # A chunk the budget rejected is a SINGLE word wider than the whole box,
        # which no chunking can shorten. Each caption is already its own .mogrt,
        # so the size is a per-caption property for free: drop just this one
        # rather than the whole run's. A rare word a fifth smaller reads as a
        # design choice; the same word cut in half reads as a broken panel.
        this = style
        if budget and not budget(c["text"]):
            smaller = budget.max_size(c["text"])
            if smaller and smaller < style["font_size"]:
                this = dict(style, font_size=smaller)
                # The outline is a percent OF THE TEXT, so a caption that was
                # sized down has to take its outline down with it. Leaving the
                # run-wide width here would put a heavier outline on the one
                # caption with the smallest letters -- which is the caption least
                # able to survive it.
                if this.get("stroke"):
                    this["stroke_width"] = style_mogrt.stroke_px(smaller,
                                                                 job.stroke_pct)
                shrunk += 1
        report = style_mogrt.restyle(job.template, out, duration=seconds,
                                     fps=fps, text=c["text"],
                                     position=position, scale=scale, **this)
        # ⚠️ The report of a caption baked at the RUN-WIDE style, not whichever
        # caption happened to be last. A shrunk caption carries a smaller
        # outline by design, so reporting the last one would quietly describe
        # the run by its one exception -- and the shrinks already get their own
        # line below. `this is style` is identity on purpose: the shrink path
        # builds a copy, so this is exactly "was this caption left alone".
        if this is style and typical is None:
            typical = report
        # The manifest is consumed by acPlace(), which places at SEQUENCE time.
        items.append({"text": c["text"], "t0": round(c["t0"] + offset, 4),
                      "mogrt": out})

    # 🔑 READ BACK OUT OF THE BAKE, not out of the request. `typical["stroke"]`
    # is what the .mogrt now HOLDS, so this line cannot claim an outline the file
    # did not receive -- the failure mode 01_traps.md SS1 is entirely about, and
    # the one an earlier version of this very message had.
    if typical is None:
        # Every caption was shrunk, so there is no run-wide bake to describe.
        # Saying nothing is better than describing the run by an exception.
        pass
    elif typical.get("stroke"):
        # ⚠️ BOTH numbers out of the report. The colour used to come from
        # `style`, i.e. the request -- an echo sitting directly under a comment
        # claiming this line reads the bake. The width was honest and the colour
        # beside it was not, which is worse than neither being: the sentence
        # reads as one measurement.
        emit(stage="templates", pct=86,
             msg="Outline baked: %s px, #%06X" % (typical["stroke_width"],
                                                  typical["stroke_color"] or 0))
    elif "stroke" in style:
        emit(stage="templates", pct=86,
             msg="This template draws its own outline; it was switched off")
    if shrunk:
        # pct 87, not 85: this line is emitted AFTER the outline line at 86, and
        # main.js calls setProgress on every message it receives -- so a lower
        # number here makes the bar visibly run backwards on any run that
        # shrank a caption.
        emit(stage="templates", pct=87,
             msg="%d caption(s) held a word too wide for the box; "
                 "those were sized down to fit" % shrunk)

    manifest = os.path.join(workdir, "manifest.json")
    with open(manifest, "w", encoding="utf-8") as f:
        json.dump({"fps": fps, "items": items}, f, ensure_ascii=False)

    emit(stage="done", pct=100, manifest=manifest, srt=job.srt,
         count=len(items), templates=len(items),
         seconds=round(seconds, 1))


def main():
    ap = argparse.ArgumentParser()
    sound = ap.add_mutually_exclusive_group(required=True)
    sound.add_argument("--media")
    sound.add_argument("--voices")
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--srt", required=True)
    ap.add_argument("--mode", default="phrase")
    ap.add_argument("--case", default="upper")
    ap.add_argument("--fps", type=float, default=29.97002997)
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--names", default="")
    ap.add_argument("--stars", choices=("on", "off"), default="off")
    ap.add_argument("--font", default=None)
    # mogrt = Premiere (one baked .mogrt per caption); textplus = DaVinci Resolve
    # (a manifest tools/resolve_host.py places from a Media Pool Text+ template).
    ap.add_argument("--target", choices=("mogrt", "textplus"), default="mogrt")
    # A .mogrt PATH for Premiere; for Resolve, the Media Pool template's reference,
    # which is passed through to the manifest untouched.
    ap.add_argument("--template", default=None)
    # Percent of frame height, not pixels: one setting reads the same at every
    # resolution. 10.7% = 205 px on a 1920-tall frame, the size the USER picked
    # from matrix v6.
    ap.add_argument("--size-pct", type=float, default=10.7, dest="size_pct")
    # ⛔ on/off rather than a store_true FLAG, because "off" has to be sayable.
    # This is the one style field written in BOTH states -- see resolve_style --
    # and a flag that can only be present cannot express the off state at all.
    ap.add_argument("--stroke", choices=("on", "off"), default="off")
    # Percent of the TEXT size, not of the frame and not pixels, so one number
    # survives both the size slider and the sequence resolution.
    ap.add_argument("--stroke-pct", type=float, default=DEFAULT_STROKE_PCT,
                    dest="stroke_pct")
    # Resolve only: the word being said drawn yellow over the caption. on/off
    # for the same reason as --stroke; Premiere's .mogrt path ignores it.
    ap.add_argument("--highlight", choices=("on", "off"), default="off")
    # Normalized, 0.5 is centre. DEFAULT None = do not write position at all;
    # the stock template already places the caption correctly (01_traps.md SS28).
    # y is a fine TRIM: it clips off the bottom of frame past about 0.63.
    ap.add_argument("--x", type=float, default=None)
    ap.add_argument("--y", type=float, default=None)
    ap.add_argument("--scale", type=float, default=None)
    # The caption size is a percent of frame HEIGHT. --width says whether the
    # frame is wider than tall, and for Resolve it is the line's whole room,
    # because Text+ is point text.
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--width", type=int, default=None)
    # Where the transcribed media sits on the timeline, when captioning one clip
    # rather than the whole sequence. A word at media time m is HEARD at
    # clip-start + (m - clip-in), and media outside [in, out) has been trimmed
    # away and is not audible at all. Defaults describe "the media IS the
    # sequence", which is what the mixdown path produces.
    ap.add_argument("--clip-start", type=float, default=0.0, dest="clip_start")
    ap.add_argument("--clip-in", type=float, default=0.0, dest="clip_in")
    ap.add_argument("--clip-out", type=float, default=None, dest="clip_out")
    a = ap.parse_args()
    if a.target == "mogrt" and not a.template:
        ap.error("--template is required for Premiere (--target mogrt)")

    try:
        build(a)
        return 0
    except Exception as exc:
        emit(stage="error", msg=str(exc), detail=traceback.format_exc()[-800:])
        # The run failed, so nothing here is wanted; the panel restores the
        # timeline and this leaves no half-built overlay behind either.
        shutil.rmtree(a.workdir, ignore_errors=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
