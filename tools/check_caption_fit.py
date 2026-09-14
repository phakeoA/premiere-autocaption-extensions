"""Assert that every caption the pipeline emits actually fits its template's box.

THE CHECK THIS PROJECT DID NOT HAVE

`check_style_mogrt.py` proves the bake layer writes the bytes it meant to.
`check_jsx.py` proves host.jsx parses and resolves. `check_panel_args.py` proves
the panel and Python agree on flags. None of them could see that the captions
themselves were too wide for the box they were being written into -- which was
the shipping bug (01_traps.md SS34), and which is a property of the CONTENT, not
of any one file.

So this one runs the real chunker over a real script with the real font at the
real size, and asserts the end-to-end guarantee:

    every caption either fits on one line, or is a single word that nothing
    could have shortened -- and that one is sized down to fit.

CALIBRATION IS NOT OPTIONAL (01_traps.md SS10)

The old 24-character cap is run through the same audit first and MUST fail it.
A test that cannot produce the failure it is looking for has not been shown to
detect one -- and the harnesses in this project have lied three separate times,
each looking like a product failure.

    python tools/check_caption_fit.py [--template PATH] [--font "Arial Black"]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import chunk as chunker              # noqa: E402
import run_job                       # noqa: E402
import style_mogrt                   # noqa: E402

DEFAULT_TEMPLATE = ("C:/Program Files/Adobe/Adobe Premiere Pro 2020/"
                    "Essential Graphics/Captions and Subtitles/"
                    "Bold Web Caption.mogrt")

# Chosen to contain the cases that matter, not to read well: long words that no
# chunking can shorten, a sentence boundary, a trailing question mark, and weak
# tails ("the", "and", "of") for the rebalancing pass to move around.
SCRIPT = ("so I walked into the store and this guy behind the counter looked at "
          "me like I had completely lost my mind. I said listen, I just want the "
          "unbelievable extraordinarily complicated thing you advertised. he said "
          "no. and honestly? that was the most ridiculous conversation of my life")

WORD_SECONDS = 0.28
SENTENCE_PAUSE = 0.6


def fake_words(script):
    """Word timings with the shape real ones have: even pacing, a pause at each
    sentence end so the chunker's gap rule and merge pass both fire."""
    words, t = [], 0.0
    for w in script.split():
        words.append({"w": w, "t0": round(t, 3), "t1": round(t + 0.24, 3)})
        t += WORD_SECONDS + (SENTENCE_PAUSE if w.endswith((".", "?", "!")) else 0)
    return words


def audit(chunks, budget):
    """Captions that would be truncated, with what the screen would show."""
    return [(c["text"], budget.width(c["text"]), budget.wrap(c["text"])[0])
            for c in chunks if not budget(c["text"])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", default=DEFAULT_TEMPLATE)
    ap.add_argument("--font", default="Arial Black")
    ap.add_argument("--size-pct", type=float, default=10.7, dest="size_pct")
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--mode", default="phrase")
    ap.add_argument("--case", default="upper")
    a = ap.parse_args()

    if not os.path.isfile(a.template):
        print("SKIP  template not installed: %s" % a.template)
        return 0

    size = style_mogrt.font_px(a.height, a.size_pct)
    _style, budget = run_job.resolve_style(a.template, a.height, a.font, a.size_pct)
    if budget is None:
        print("SKIP  %r could not be resolved to a font file" % a.font)
        return 0

    words = fake_words(SCRIPT)
    print("%s at %d px -> %s" % (a.font, size, budget.describe()))
    print("%d words of script, mode=%s case=%s\n" % (len(words), a.mode, a.case))

    bad = 0

    # --- known-bad: the character cap that shipped ---------------------------
    old = chunker.chunk_words(words, mode=a.mode, case=a.case)
    over_old = audit(old, budget)
    if over_old:
        print("ok   CALIBRATION: the old character cap overflows %d of %d captions"
              % (len(over_old), len(old)))
        worst = max(over_old, key=lambda r: r[1])
        print("       worst: %r renders as %r" % (worst[0], worst[2]))
    else:
        print("FAIL CALIBRATION: the old cap overflowed nothing, so this audit "
              "cannot see the failure it exists to catch")
        bad += 1

    # --- known-good: the measured budget -------------------------------------
    new = chunker.chunk_words(words, mode=a.mode, case=a.case, fits=budget)
    over_new = audit(new, budget)
    multi = [r for r in over_new if len(r[0].split()) > 1]
    if multi:
        print("FAIL %d multi-word caption(s) still overflow -- chunking should "
              "have split these" % len(multi))
        for text, px, visible in multi:
            print("       %6.0f px  %-30r renders as %r" % (px, text, visible))
        bad += 1
    else:
        print("ok   every multi-word caption fits on one line  (%d captions)"
              % len(new))

    # --- the escape hatch has to actually work -------------------------------
    unfixable = [t for t, _px, _v in over_new
                 if not (budget.max_size(t) and budget.max_size(t) < size)]
    if unfixable:
        print("FAIL %d caption(s) neither fit nor shrink: %r"
              % (len(unfixable), unfixable))
        bad += 1
    else:
        print("ok   the %d unbreakable word(s) all shrink to fit  %r"
              % (len(over_new), [t for t, _p, _v in over_new]))

    # --- the case transform must be inside the measurement -------------------
    # Measuring the raw transcript instead of the rendered string was wrong by
    # 10% or more, and silently: 'into the store' fits where 'INTO THE STORE'
    # does not. Upper case must therefore produce no more room than 'as is'.
    lower = chunker.chunk_words(words, mode=a.mode, case="asis", fits=budget)
    if len(lower) > len(new):
        print("FAIL upper case yields FEWER captions than as-is (%d vs %d) -- the "
              "budget is being measured on the wrong string" % (len(new), len(lower)))
        bad += 1
    else:
        print("ok   upper case is measured as upper case  (%d captions vs %d as-is)"
              % (len(new), len(lower)))

    print("\nsample of what ships:")
    for c in new[:8]:
        print("   %-34r %6.0f px" % (c["text"], budget.width(c["text"])))

    print("\n%d failure(s)" % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
