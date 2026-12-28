"""Group word-level timings into on-screen caption chunks.

Kept separate from transcribe.py on purpose: chunking is a presentation decision
you change per video (word / phrase / line), while transcription is not.

Modes:
    word    one word per chunk -- maximum short-form energy, ~120 clips / 35s
    phrase  2-4 words          -- the default; ~50 clips / 35s
    long    whole phrases, up to 6 words
    line    a readable line    -- subtitle pacing; ~12 clips / 35s

Text cases: upper (default), sentence, asis.

Usage:
    python chunk.py <words.json> [--mode phrase] [--case upper] [--fps 29.97]
"""

import argparse
import json
import os
import re
import sys

import phrasing
import wording

TRAILING_PUNCT = re.compile(r"[,;:.]+$")

PRESETS = {
    "word":   {"max_chars": 99, "limits": phrasing.Limits(most_words=1, comfortable=1, longest=9.9)},
    "phrase": {"max_chars": 24, "limits": phrasing.Limits(most_words=4, comfortable=4, longest=2.6)},
    "long":   {"max_chars": 30, "limits": phrasing.Limits(most_words=6, comfortable=4, longest=2.6)},
    "line":   {"max_chars": 42, "limits": phrasing.Limits(most_words=8, comfortable=7, longest=4.5)},
}

# `max_chars` above is a FALLBACK, used only when nothing has measured the real
# font. It is not a property of captions: 24 characters is what Arial Black
# happens to fit at the stock 105 px, and a condensed face at the same size fits
# more than twice that. The pipeline passes a measured predicate instead --
# font_metrics.LineBudget, which knows the template's actual box and the size
# being baked. See 01_traps.md SS34.


def apply_case(text, case):
    if case == "upper":
        return text.upper()
    if case == "sentence":
        return text
    return text


def strip_punct(text, keep_question=True):
    """Trailing commas/periods look wrong on a 3-word caption; '?' carries tone."""
    if keep_question and text.rstrip().endswith("?"):
        return text
    return TRAILING_PUNCT.sub("", text)


def _render(group, case, strip, stars=False):
    """The EXACT string this group will become on screen.

    🔻 Case and punctuation are applied HERE, not at the end, because the width
    budget measures this string. Measuring the raw transcript instead was wrong by
    a wide margin: 'into the store' fits a 1783 px box at 205 px Arial Black and
    'INTO THE STORE' -- which is what actually renders in the default upper case --
    is 2005 px and truncates. One function produces the string that is both
    measured and shipped, so the two cannot drift apart.
    """
    text = " ".join(w["w"] for w in group)
    if strip:
        text = strip_punct(text)
    if stars:
        text = wording.starred(text)
    return apply_case(text, case)


def chunk_words(words, mode="phrase", case="upper", strip=True,
                max_gap=0.40, fits=None, names=(), stars=False):
    """Group `words` into chunks, pricing every way to cut a whole sentence.

    fits     `text -> bool`: may this be one caption? Defaults to the mode's
             `max_chars`, but the pipeline passes a font_metrics.LineBudget that
             measures the real string in the real font against the template's
             real box.

    max_gap  a pause longer than this forces a break -- captions should not span
             a silence, or they appear to lag the speech.

    names    names and terms whose words stay in one caption.

    stars    write swear words with stars, as in f***.
    """
    if mode not in PRESETS:
        raise ValueError("unknown mode %r" % mode)
    cfg = PRESETS[mode]
    if fits is None:
        limit = cfg["max_chars"]
        fits = lambda text: len(text) <= limit      # noqa: E731

    def render(group):
        return _render(group, case, strip, stars)

    groups = phrasing.Splitter(words, cfg["limits"], lambda group: fits(render(group)),
                               max_gap, names).groups()
    out = []
    for g, after in zip(groups, groups[1:] + [None]):
        text = render(g)
        out.append({
            "text": text,
            "t0": g[0]["t0"],
            "t1": shown_until(g[-1]["t1"], after and after[0]["t0"]),
            "said": g[-1]["t1"],
            "stops": bool(phrasing.SENTENCE_END.search(g[-1]["w"])),
            "n": len(g),
            # When each WORD of the text starts, one entry per space-separated
            # token of `text` -- the highlighted-word style lights token j from
            # starts[j]. Counted off the rendered string, because a transcript
            # word can hold no token (stripped punctuation) or, rarely, two.
            "starts": [w["t0"] for w in g for _ in w["w"].split()][:len(text.split())],
        })
    return out


def shown_until(said, following):
    held = following is not None and following - said <= phrasing.HOLD
    return following if held else round(said + phrasing.LINGER, 3)


def to_srt(chunks):
    def tc(s):
        h, rem = divmod(max(s, 0), 3600)
        m, sec = divmod(rem, 60)
        ms = int(round((sec - int(sec)) * 1000))
        return "%02d:%02d:%02d,%03d" % (int(h), int(m), int(sec), ms)

    out = []
    for i, c in enumerate(chunks, 1):
        out.append("%d\n%s --> %s\n%s\n" % (i, tc(c["t0"]), tc(c["t1"]), c["text"]))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("words_json")
    ap.add_argument("--mode", default="phrase", choices=sorted(PRESETS))
    ap.add_argument("--case", default="upper", choices=["upper", "sentence", "asis"])
    ap.add_argument("--no-strip", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    with open(a.words_json, encoding="utf-8") as f:
        data = json.load(f)

    chunks = chunk_words(data["words"], a.mode, a.case, not a.no_strip)
    base = a.out or os.path.splitext(a.words_json)[0]

    with open(base + ".chunks.json", "w", encoding="utf-8") as f:
        json.dump({"source": a.words_json, "mode": a.mode, "case": a.case,
                   "chunks": chunks}, f, ensure_ascii=False, indent=1)
    with open(base + ".srt", "w", encoding="utf-8") as f:
        f.write(to_srt(chunks))

    dur = data.get("duration", 0)
    print("%d words -> %d chunks (%s, %s)" % (len(data["words"]), len(chunks),
                                              a.mode, a.case))
    if chunks:
        avg = sum(c["t1"] - c["t0"] for c in chunks) / len(chunks)
        print("  avg %.2fs on screen; %.1f chunks per 10s of video"
              % (avg, 10.0 * len(chunks) / dur if dur else 0))
    print("-> %s.chunks.json\n-> %s.srt" % (base, base))
    return 0


if __name__ == "__main__":
    sys.exit(main())
