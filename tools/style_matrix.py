"""Build a diagnostic strip of captions, each varying exactly ONE thing.

Place it, scrub it, and the cells that misbehave name the cause. This
exists because this project has three times built an architecture on a guess
about why a caption was invisible (04_history.md), and once solved it in a single
click with a bisect that could have been written on day one (01_traps.md SS2).

It emits the same manifest shape run_job.py does, so acPlace() places it with no
new host code.

WHAT v2 ALREADY SETTLED (run 2026-09-14)

    visible   CONTROL, TEXT, SCALE, FONT SIZE, FONT, PORTRAIT, BAD FONT
    dark      POSITION (y=0.78), and the known-bad cell, correctly

    -> Premiere does NOT validate BinaryHash. Font, font size and the portrait
       rebuild all render with a stale digest. That was the project's largest
       unknown and it is closed.
    -> An unknown font name renders too, so Premiere falls back SILENTLY --
       which is why PostScript names are read from the font file, not guessed.
    -> importMGT leaves no Project-panel items (2 -> 2).

WHAT IS SETTLED (2026-09-14, portrait AND landscape)

    position   the UNTOUCHED template is correct; past y~0.63 it clips off frame.
    comp       the portrait rebuild BREAKS rendering. Reverted.
    font       needs mFontSize written alongside it or it renders invisible.
    size       ~13% of frame height is a hard ceiling in BOTH orientations.
    hash       Premiere does not validate BinaryHash.
    placement  importMGT leaves no Project-panel items.

WHAT v9 -- THE CURRENT CELL SET -- ASKS

v8 ruled out Scale and a wider box, and showed a hand-inserted NEWLINE renders.
It failed to reproduce the bug only because its cells used the template's
condensed font instead of the USER's. v9 uses the real font at the real size and
varies only the text. See cells().

CALIBRATION IS NOT OPTIONAL -- AND EACH CELL SET CALIBRATES DIFFERENTLY

A harness that cannot produce a failure has not been shown to detect one.

    ladder / features   cell 7 is pushed far below the frame and MUST BE
                        INVISIBLE. It was dark beside lit neighbours in v2,
                        which is what makes the rest of that run trustworthy.
    stroke              cell 8 is the invisible one. Cell 7 is a white outline
                        on white text and must be visibly HEAVIER than cell 0 --
                        see cells_stroke, which explains at length why the
                        opposite instruction shipped here once and was wrong.

⛔ So there is no single sentence that is true of "cell 7" across this module.
Every set states its own expectation, and main.js prints the right one for the
set it just placed.

    01_traps.md SS10: calibrate on a known-good AND a known-bad case. The test
    harnesses in this project lied three separate times, each looking like a
    product failure -- and SS41 adds a fourth way to lie: getting the EXPECTED
    RESULT backwards, which declares the run calibrated exactly when nothing
    worked.

"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import list_fonts                    # noqa: E402
import style_mogrt                   # noqa: E402

SPACING = 3.0
HOLD = 2.5


def cells(height, font_ps):
    """v9 WIDTH BUDGET, in the USER's own font. Every cell matches a real run.

    ⛔ WHY v8 FAILED TO REPRODUCE. Its cells wrote no font, so they rendered in the
    template's own **Bebas Neue -- a CONDENSED face**. The real Generate run used
    **Arial Black**, which is far wider at the same point size. v8 held the font
    constant to isolate size, and in doing so held constant the variable most
    likely to be causing the overflow. 25 characters of Bebas fit; 25 of Arial
    Black do not. **A reproduction must match the real conditions, including the
    ones you were trying to control for.**

    WHAT v8 DID SETTLE (portrait, 2026-09-14)

        3  SCALE 195%   off screen  |  8  SCALE 150%  invisible
           -> ⛔ Scale is NOT the size control. It scales the whole graphic past
              the frame edges. The 03_decisions.md SS14 plan to drive size with
              Scale is DEAD -- killed by its own two cells.
        2  BOX x2       partially off screen
           -> widening mWidth pushes text outside the comp; not the fix either.
        6  NEWLINE      RENDERED
           -> 🔑 a hand-inserted line break WORKS. This is the lead fix: wrap a
              too-wide caption instead of letting it overflow into nothing.

    WHAT THIS SET ASKS

    Every cell writes **the chosen font at the pipeline's own size**, so each one
    is a real caption. Only the TEXT changes, which is the variable the USER named
    ("word length may also affect this").

        0  3 words              the control -- must render
        1  4 words              where the reported threshold sits
        2  5 words              expect DARK: the shipping bug, reproduced
        3  5 words + NEWLINE    expect RENDER: the fix, at the failing length
        4  one very long word   does a single unbreakable word overflow too?
        5  two long words       ...and does a break help there
        6  5 SHORT words        is it CHARACTERS or WORDS that matter?
        7  known-bad
        8  5 words, 2 breaks    does a third line still render?
    """
    px = style_mogrt.font_px(height, 10.7)
    base = {"font": font_ps, "font_size": px}   # font REQUIRES font_size (SS30)

    plan = [
        ("0 3 words", "THE QUICK BROWN"),
        ("1 4 words", "THE QUICK BROWN FOX"),
        ("2 5 words (expect dark)", "THE QUICK BROWN FOX JUMPS"),
        ("3 5 words + NEWLINE", "THE QUICK BROWN\nFOX JUMPS"),
        ("4 one long word", "EXTRAORDINARILY"),
        ("5 two long words", "EXTRAORDINARILY COMPLICATED"),
        ("6 five SHORT words", "A AN IT IS ON"),
        ("7 MUST BE INVISIBLE", None),
        ("8 5 words, two breaks", "THE QUICK\nBROWN FOX\nJUMPS"),
    ]
    out = []
    for label, text in plan:
        if text is None:
            out.append((label, dict(base, text="THE QUICK BROWN FOX JUMPS",
                                    position=(0.5, 3.0))))
        else:
            out.append((label, dict(base, text=text)))
    return out


def cells_features(height, font_ps):
    """The v2 feature matrix, kept because it is the regression test for every
    conclusion above: if a later change breaks font or the blob, this is what
    catches it. Not wired to the button; call it from style_matrix directly.

    Each cell changes ONE thing, INDEPENDENTLY of the others.

    🔻 The first version made these CUMULATIVE -- cell 3 was cell 2 plus scale,
    and so on. That is a broken design: every cell from 2 onward also wrote
    position, so the first failure masked everything after it and "position
    breaks it" was indistinguishable from "scale breaks it". The 09-14 run came
    back "0 and 1 visible, the rest are not", which under cumulative cells names
    no single cause at all.

    Independent cells mean the visible/invisible pattern maps one-to-one onto
    variables: whichever cells are dark are exactly the fields that break.

    The one shared ingredient is `text`, because each cell has to say what it is
    on screen -- reading a result must not depend on counting clips. That is safe
    precisely because text is the one field already proven to render: it was
    cell 1, and cell 1 rendered.
    """
    return [
        ("0 CONTROL (stock text)", {}),
        ("1 TEXT ONLY", {"text": "1 TEXT ONLY"}),
        ("2 POSITION ONLY", {"text": "2 POSITION ONLY", "position": (0.5, 0.78)}),
        ("3 SCALE ONLY", {"text": "3 SCALE ONLY", "scale": 130.0}),
        ("4 FONT SIZE ONLY", {"text": "4 FONT SIZE ONLY",
                              "font_size": style_mogrt.font_px(height, 10.7)}),
        # font REQUIRES font_size alongside it -- alone it renders invisible
        # (01_traps.md §30), so "font only" means "font, at the template's size".
        ("5 FONT ONLY", {"text": "5 FONT ONLY", "font": font_ps,
                         "font_size": 105}),
        # The comp rebuild is GONE (v6): it rendered nothing. Kept as a cell only
        # so a future change that resurrects it is caught rather than shipped.
        ("6 SCALE 70 ONLY", {"text": "6 SCALE 70 ONLY", "scale": 70.0}),
        # Must be invisible. If it is not, position writes are inert and cell 2
        # tells us nothing.
        ("7 MUST BE INVISIBLE", {"text": "7 MUST BE INVISIBLE",
                                 "position": (0.5, 3.0)}),
        ("8 BAD FONT ONLY", {"text": "8 BAD FONT ONLY", "font_size": 105,
                             "font": "NoSuchFont-Bogus12345"}),
    ]


def cells_stroke(height, font_ps):
    """THE OUTLINE, which has NEVER been rendered by this project.

    Three things are unknown at once, and a single "it looks wrong" cannot tell
    them apart -- which is exactly the situation a matrix exists for:

      1. Does a baked mStrokeVisible render AT ALL? Font and font size do
         (v2/v7), and the stroke sits in the same blob, but "the same blob" is
         a reason to expect it, not a measurement of it.
      2. What does a WIDTH look like? Adobe's stroke is centred on the glyph
         outline, so the visible outline may be half what is written. The
         panel's range was chosen wide on purpose and this is what narrows it.
      3. Which DRAW ORDER is right? Every template ships mFillOverStroke false
         -- the stroke painted OVER the fill, where half its width eats inward.
         The panel flips it to true with the outline. Cells 5 and 6 are that
         choice, side by side, at one width.

    ⚠️ HOW TO READ IT -- the cells are NOT all against cell 0.
    Cell 0 is "no outline", so every other cell differs from it by four fields at
    once (visible, width, colour, draw order). That is correct and is not a
    cumulative-cell bug: cell 0 answers only "did anything change at all". The
    LADDER cells 1-4 are read against EACH OTHER, holding colour and draw order
    constant and varying width alone.
    🔻 Cell 5 bakes byte-identically to cell 3, on purpose. It is cell 6's
    neighbour, so the draw-order question is answered by scrubbing 15 s against
    18 s rather than by remembering what a clip nine seconds earlier looked like.

    THE TWO CALIBRATION CELLS, AND WHY THERE ARE TWO

    ⛔ Cell 8 is the project's usual known-bad: pushed far below the frame, it
    MUST be invisible. Absolute, not comparative -- if it renders, placement
    itself is broken and nothing else in the strip means anything.

    ⛔ Cell 7 asks a question cell 8 cannot: **does a baked outline reach the
    renderer at all?** It writes a WHITE outline on the WHITE fill every template
    ships -- the naive "just flip mStrokeVisible" toggle -- so:

        identical to cell 0   -> the outline write is INERT. Cells 1-6 are void.
        heavier, no dark rim  -> the write LANDS; only the colour made it useless.

    🔻 An earlier version of this cell told the reader the opposite -- that it
    "must look identical to cell 0" -- and that instruction was backwards in the
    most damaging possible way: it declared the strip calibrated in exactly the
    case where nothing works, and told the reader to discard the strip in the
    case where everything does. The error came from writing "invisible by
    construction" in the notes and then trusting the phrase instead of the
    mechanism. **A white stroke on white text is not invisible.** The stroke is
    centred on the glyph outline, so it dilates the letters by half its width; in
    white, on white, that is not a missing outline but FATTER TEXT. The two
    invisibilities SS41 records are not the same thing, and only the 1 px hairline
    one is literally invisible.

    ⚠️ restyle() REFUSES that combination, so this cell -- and only this cell --
    passes `allow_invisible_stroke`. A harness that cannot build the failure it
    exists to detect has not been shown to detect it (01_traps.md SS10).

    🔻 Every cell's text is kept SHORT and the same length for the pair that has
    to be compared. At 205 px the box holds ~11 characters (SS34) and overflow is
    a silent word-wrap, so a longer label on one cell of a pair changes its line
    count for a reason that has nothing to do with the outline.
    """
    px = style_mogrt.font_px(height, 10.7)
    base = {"font": font_ps, "font_size": px}     # font REQUIRES font_size (SS30)
    on = dict(base, stroke=True, stroke_color=0x000000, fill_over_stroke=True)

    def w(pct):
        return style_mogrt.stroke_px(px, pct)

    return [
        # Cells 0 and 7 are the compared pair, so their text matches in length.
        ("0 CONTROL, no outline", dict(base, text="0 NO LINE")),
        ("1 outline  2%%  %d px" % w(2), dict(on, text="1 AT 2%",
                                              stroke_width=w(2))),
        ("2 outline  5%%  %d px" % w(5), dict(on, text="2 AT 5%",
                                              stroke_width=w(5))),
        ("3 outline  8%%  %d px" % w(8), dict(on, text="3 AT 8%",
                                              stroke_width=w(8))),
        ("4 outline 20%%  %d px" % w(20), dict(on, text="4 AT 20%",
                                               stroke_width=w(20))),
        ("5 %d px, FILL over outline" % w(8), dict(on, text="5 FILL TOP",
                                                   stroke_width=w(8))),
        ("6 %d px, OUTLINE over fill" % w(8),
         dict(base, text="6 LINE TOP", stroke=True, stroke_color=0x000000,
              stroke_width=w(8), fill_over_stroke=False)),
        # ⛔ NOT fill_over_stroke. At the fill's own colour the draw order cannot
        # change a pixel, so writing it would add a second varying field to a
        # CALIBRATION cell for no observable gain -- and a calibration that
        # varies two things is the thing calibration exists to rule out.
        ("7 CALIBRATION: white on white, %d px -- must NOT match cell 0" % w(8),
         dict(base, text="7 NO LINE", stroke=True, stroke_width=w(8),
              allow_invisible_stroke=True)),
        ("8 CALIBRATION: off frame -- MUST be invisible",
         dict(base, text="8 INVISIBLE", position=(0.5, 3.0))),
    ]


CELL_SETS = {"ladder": cells, "features": cells_features, "stroke": cells_stroke}


# ⛔ No `width` and no `size_pct`. Both were parameters, both were passed
# by every caller, and neither was ever read: every cell set derives its
# size from `font_px(height, 10.7)`, the pipeline's own default. A
# parameter that is threaded through three layers and then ignored reads
# like a knob -- and a diagnostic strip with a knob that does nothing is
# the "lying harness" this module exists to be the opposite of.
def build(template, workdir, height, fps, font_name=None,
          cell_set="ladder"):
    if not os.path.isdir(workdir):
        os.makedirs(workdir)

    font_ps = list_fonts.postscript_for_family(
        font_name, fallbacks=("Arial", "Segoe UI", "Verdana"))
    if not font_ps:
        # 🔻 Refuse rather than carry on. With font_ps None, restyle() writes no
        # font, cell 5 collapses into a duplicate of cell 1, and the strip reports
        # a cell that rendered fine while testing nothing at all. A diagnostic
        # that silently stops diagnosing is worse than one that fails.
        raise RuntimeError(
            "no PostScript name could be resolved for any font, so the FONT cell "
            "would test nothing. Tried %r plus Arial/Segoe UI/Verdana."
            % (font_name,))

    items, notes = [], []
    chosen = CELL_SETS.get(cell_set)
    if chosen is None:
        raise RuntimeError("unknown cell set %r; have %s"
                           % (cell_set, ", ".join(sorted(CELL_SETS))))
    for i, (label, kw) in enumerate(chosen(height, font_ps)):
        out = os.path.join(workdir, "matrix_%02d.mogrt" % i)
        report = style_mogrt.restyle(template, out, duration=HOLD, fps=fps, **kw)
        items.append({"text": label, "t0": i * SPACING, "mogrt": out})
        notes.append({
            "cell": i,
            "label": label,
            "at": "%.0fs" % (i * SPACING),
            "blob_rewritten": bool(report["blobs"]),
            "position_oid": report["position"],
            "stroke": report["stroke"],
            "stroke_width": report["stroke_width"],
            "byte_identical": report["byte_identical"],
        })

    manifest = os.path.join(workdir, "manifest.json")
    with open(manifest, "w", encoding="utf-8") as fh:
        json.dump({"fps": fps, "items": items}, fh, ensure_ascii=False)
    return manifest, notes, font_ps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--fps", type=float, default=29.97002997)
    ap.add_argument("--font", default=None)
    # "features" is the v2 matrix: the regression set for every conclusion in
    # the module docstring. Selectable rather than dead code.
    ap.add_argument("--cells", default="ladder", choices=sorted(CELL_SETS))
    a = ap.parse_args()

    manifest, notes, font_ps = build(a.template, a.workdir, a.height,
                                     a.fps, a.font, a.cells)
    sys.stdout.write(json.dumps({
        "ok": True,
        "manifest": manifest,
        "font": font_ps,
        "spacing": SPACING,
        "cells": notes,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
