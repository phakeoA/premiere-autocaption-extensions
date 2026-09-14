"""Measure every colour pair in the panel against WCAG, from index.html itself.

WHY THIS EXISTS

`03_decisions.md`: *contrast is MEASURED, never asserted.* Measuring caught three
failures whose own CSS comments claimed they were fine -- hint text at 3.59:1,
the primary button at 3.36:1, the disabled button at 2.10:1. A ratio written in a
comment is a claim, not a measurement, and it goes stale the moment a colour is
touched.

So the colours are read out of `index.html`'s `:root` block rather than copied
here. A pair list still has to be curated -- CSS cannot tell you which colour is
painted on which background -- but every VALUE is live, so changing a token
changes what this measures.

Bars (WCAG 2.1):
    4.5:1   normal text
    3.0:1   large text (>=18.66px bold or >=24px), and NON-TEXT UI: control
            boundaries, focus indicators, slider handles
    (none)  disabled controls are exempt, but are reported anyway -- "exempt"
            is not the same as "illegible", and this panel is small and grey.

    python tools/check_contrast.py
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "index.html")

_VAR = re.compile(r"--([a-z-]+):\s*(#[0-9a-fA-F]{3,6})\s*;")


def channel(value):
    """sRGB channel -> linear light."""
    c = value / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_colour):
    h = hex_colour.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def ratio(fg, bg):
    a, b = luminance(fg), luminance(bg)
    lo, hi = min(a, b), max(a, b)
    return (hi + 0.05) / (lo + 0.05)


_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def tokens():
    """Colour tokens, plus the stylesheet with COMMENTS STRIPPED.

    Stripping matters: the notes below record colours that were tried and
    REJECTED ("#d96c6c was 4.26:1 and FAILED"), and a raw scan reads those as
    colours in use -- demanding a measurement of a value deliberately not used.
    Same lesson as check_panel_args.py's windowsHide check: measure the CODE, not
    the prose about the code.
    """
    raw = open(INDEX, encoding="utf-8").read()
    src = _HTML_COMMENT.sub("", _CSS_COMMENT.sub("", raw))
    found = dict(_VAR.findall(src))
    if not found:
        raise SystemExit("no CSS custom properties found in index.html -- has the "
                         "stylesheet moved? This check is now measuring nothing.")
    return found, src


# (label, foreground, background, kind). A '#literal' is a colour written inline
# in the stylesheet rather than as a token; those drift most easily, so they are
# named here explicitly. ⛔ Name the background the colour is ACTUALLY painted on:
# the slider groove sits on the panel body, not on a raised control, and pairing
# it against --raised measured a combination that does not exist on screen.
#
#   text       WCAG 1.4.3, 4.5:1
#   nontext    WCAG 1.4.11, 3:1 -- boundaries and state indicators
#   exempt     disabled controls; WCAG exempts them, measured anyway because
#              "exempt" is not the same as "legible"
#   deviation  measured, reported, and knowingly below the bar for a stated
#              reason. NOT silently downgraded: a deviation with no reason is
#              just a lowered bar, so the reason is required text.
PAIRS = [
    ("body text",              "text",       "bg",           "text"),
    ("field labels",           "label",      "bg",           "text"),
    ("hint text",              "hint",       "bg",           "text"),
    # ⛔ THE READOUT IS A SUNKEN INPUT NOW, NOT AN <output> ON THE PANEL.
    # These two pairs described the deleted element for one commit, and that is
    # not a bookkeeping slip -- it reported 5.03:1 for a combination that was
    # actually 4.17:1 and FAILING. The unmeasured-colour sweep at the bottom
    # cannot catch this class at all: it asks only whether each hex LITERAL
    # appears in some pair, and --hint did, against the wrong background.
    # 🔑 The lesson this file already states, one level up: naming the background
    # a colour is painted on is the whole measurement. When an element moves,
    # its pair moves with it or the number becomes fiction.
    ("number field",           "text",       "sunken",       "text"),
    ("number field, at default", "hint",     "sunken",       "text"),
    ("number field, disabled", "#8a8a8a",    "sunken",       "exempt"),
    ("revert glyph",           "text",       "raised",       "text"),
    ("revert glyph, disabled", "#6a6a6a",    "raised",       "exempt"),
    ("log text",               "#9a9a9a",    "sunken",       "text"),
    ("log, good",              "ok",         "sunken",       "text"),
    ("log, bad",               "bad",        "sunken",       "text"),
    ("status ok",              "ok",         "bg",           "text"),
    ("status error",           "bad",        "bg",           "text"),
    ("primary button text",    "#ffffff",    "accent-btn",   "text"),
    ("primary button hover",   "#ffffff",    "accent-hover", "text"),
    ("select / button text",   "text",       "raised",       "text"),
    ("select / button hover",  "text",       "#424242",      "text"),
    ("focus ring",             "accent",     "bg",           "nontext"),
    ("slider handle",          "#b4b4b4",    "bg",           "nontext"),
    ("slider handle hover",    "text",       "bg",           "nontext"),
    ("progress fill",          "accent-btn", "sunken",       "nontext"),
    # WCAG 1.4.11 asks that the control's BOUNDARY be identifiable. That can be
    # carried by the fill or by the border, and here it is the border: the blue
    # fill is only 2.60:1 against the panel, so the rim does the work at 4.22:1.
    # Fixing it there rather than by lightening the fill keeps the white label at
    # 5.45:1 -- lightening the fill to clear 3:1 would have pushed the label
    # under 4.5:1, trading one failure for another.
    ("primary button edge",    "accent",     "bg",           "nontext"),
    ("primary button face",    "accent-btn", "bg",           "decor"),
    ("rule under the title",   "#444",       "bg",           "decor"),
    # ⚠️ The checkbox's own pairs are token-for-token identical to ones already
    # above it: its tick is `primary button text`, its checked rim is
    # `focus ring`, its face is `primary button face`, its label is
    # `field labels`, and its unchecked well is `slider groove`. Listing them
    # again measures nothing new -- no code change can fail one without failing
    # its twin -- so they are NOT repeated here. What IS listed is the one state
    # with no twin.
    # 🔻 A pair list is a list of combinations ON SCREEN, not a list of controls.
    # Adding a row per control is how it silently becomes decoration.
    ("disabled button face",   "#3a3a3a",    "bg",           "exempt"),
    ("disabled button text",   "#8a8a8a",    "#3a3a3a",      "exempt"),
    ("disabled slider handle", "#6a6a6a",    "bg",           "exempt"),
    ("disabled checkbox label", "#8a8a8a",   "bg",           "exempt"),
    ("disabled checkbox face", "raised",     "bg",           "exempt"),
]

#   decor      a separator or an edge on an already-identifiable control. WCAG
#              1.4.11 covers components and meaningful graphics, not decoration,
#              so there is no bar -- but it is measured and printed, because
#              "decorative" is a judgement that should be visible and arguable.
BARS = {"text": 4.5, "nontext": 3.0, "exempt": 0.0, "deviation": 0.0, "decor": 0.0}

# Known, accepted deviations. The key is the PAIRS label; the value is why.
# Adobe's own dark UI draws control boundaries at barely over 1:1, and
# `03_decisions.md` 10 pins this panel to that look on purpose -- "it should read
# as a built-in feature". A 3:1 boundary is not reachable from here: --edge is
# already near black, and the only way up is a LIGHT border, which reads as a
# web form dropped into Premiere. The control's STATE indicators all pass, so
# what is lost is the boundary, not the affordance.
DEVIATIONS = {
    "slider groove": "the handle carries the state at 6.8:1; the groove is the "
                     "native Premiere sunken rail and cannot reach 3:1 without "
                     "abandoning the look 03_decisions.md 10 settles",
    "control border": "Adobe's own controls sit at ~1.5:1 against the panel; "
                      "raising it means a light border that does not read as "
                      "Premiere. Surfaced to the USER as a trade-off, not hidden",
    "checkbox well, unchecked": "the same sunken rail as the slider groove, and "
                                "the same trade. The CHECKED state is what has "
                                "to be readable and it is -- a blue face inside "
                                "an --accent rim at 4.22:1, plus a label in "
                                "ordinary text. An empty well at 3:1 needs a "
                                "light border, which is the web-form look "
                                "03_decisions.md 10 rules out",
}
PAIRS += [
    ("slider groove",          "sunken",     "bg",           "deviation"),
    ("control border",         "edge",       "raised",       "deviation"),
    ("checkbox well, unchecked", "sunken",   "bg",           "deviation"),
]


def resolve(name, found):
    return found[name] if name in found else name


def main():
    found, src = tokens()
    print("%d colour tokens read from index.html\n" % len(found))
    failures, deviations = 0, []

    for label, fg, bg, kind in PAIRS:
        f, b = resolve(fg, found), resolve(bg, found)
        try:
            r = ratio(f, b)
        except (KeyError, ValueError):
            print("FAIL %-24s could not resolve %s on %s" % (label, fg, bg))
            failures += 1
            continue
        need = BARS[kind]
        if kind == "deviation":
            why = DEVIATIONS.get(label)
            if not why:
                print("FAIL %-24s marked a deviation with no reason given" % label)
                failures += 1
                continue
            deviations.append((label, r, why))
            print("  ~~  %-24s %5.2f:1  below 3.0  %s on %s  (accepted)"
                  % (label, r, f, b))
            continue
        if kind in ("exempt", "decor"):
            print("  --  %-24s %5.2f:1  %s on %s  (%s, reported)"
                  % (label, r, f, b, kind))
            continue
        ok = r >= need
        failures += 0 if ok else 1
        print("%s %-24s %5.2f:1  needs %.1f  %s on %s"
              % ("  ok" if ok else "FAIL", label, r, need, f, b))

    # ⛔ A colour in the stylesheet that no pair mentions is a colour NOBODY is
    # measuring, which is exactly how three failures once survived comments
    # claiming they passed. This is a FAILURE, not a note: it is also what caught
    # a pair list written from what the author INTENDED (#9a9a9a) while the
    # stylesheet actually said #7a7a7a, two ratios apart.
    def expand(colour):
        """#fff and #ffffff are the same colour; compare them as one.

        Without this, `color: #fff` on the button reads as unmeasured while the
        pair list names `#ffffff` -- a spurious failure that says nothing about
        contrast and trains the reader to ignore this line.
        """
        h = colour.lstrip("#").lower()
        return "#" + ("".join(c * 2 for c in h) if len(h) == 3 else h)

    measured = set()
    for _l, fg, bg, _k in PAIRS:
        measured.add(expand(resolve(fg, found)))
        measured.add(expand(resolve(bg, found)))
    # Six-digit first: an alternation that tries three first matches the leading
    # half of a six-digit literal and silently reports a colour that is not there.
    used = set(expand(m) for m in
               re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", src))
    unmeasured = sorted(c for c in used if c not in measured)
    if unmeasured:
        print("\nFAIL %d colour(s) in the stylesheet are in no pair above, so "
              "nothing measures them: %s" % (len(unmeasured), ", ".join(unmeasured)))
        failures += len(unmeasured)

    if deviations:
        print("\n%d accepted deviation(s) -- measured, below the bar, reason "
              "recorded:" % len(deviations))
        for label, r, why in deviations:
            print("  %s (%.2f:1): %s" % (label, r, why))

    print("\n%d failure(s)" % failures)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
