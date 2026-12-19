"""Group word-level timings into on-screen caption chunks.

Kept separate from transcribe.py on purpose: chunking is a presentation decision
you change per video (word / phrase / line), while transcription is not.

Modes:
    word    one word per chunk -- maximum short-form energy, ~120 clips / 35s
    phrase  2-4 words          -- the default; ~50 clips / 35s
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

# A chunk ends after these regardless of word count -- a caption that runs past a
# full stop reads as two sentences jammed together.
SENTENCE_END = re.compile(r"[.!?]+[\"')\]]*$")
TRAILING_PUNCT = re.compile(r"[,;:.]+$")

PRESETS = {
    "word":   {"max_words": 1, "max_chars": 99},
    "phrase": {"max_words": 4, "max_chars": 24},
    "line":   {"max_words": 8, "max_chars": 42},
}

# `max_chars` above is a FALLBACK, used only when nothing has measured the real
# font. It is not a property of captions: 24 characters is what Arial Black
# happens to fit at the stock 105 px, and a condensed face at the same size fits
# more than twice that. The pipeline passes a measured predicate instead --
# font_metrics.LineBudget, which knows the template's actual box and the size
# being baked. See 01_traps.md SS34.

# A chunk must not END on one of these. "...ALL OVER MY" / "...MET ME AT A"
# reads as a sentence cut off mid-thought; the eye expects the noun that follows.
# Pushing the dangling word into the next chunk fixes it at no cost.
WEAK_TAIL = set("""
a an the my your his her its our their this that these those
in on at to of for with from by into onto over under about
and or but nor so yet as than
is are was were am be been being do does did has have had
""".split())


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


def _render(group, case, strip):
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
    return apply_case(text, case)


def chunk_words(words, mode="phrase", case="upper", strip=True,
                max_gap=0.40, min_dur=0.25, hold_max=0.50, fits=None):
    """Group `words` into chunks.

    fits     `text -> bool`: may this be one caption? Defaults to the mode's
             `max_chars`, but the pipeline passes a font_metrics.LineBudget that
             measures the real string in the real font against the template's
             real box.

             🔻 EVERY pass below consults it. That is the fix, not a detail: the
             cap used to be applied only while accumulating words, so the two
             rebalancing passes that follow could -- and did -- hand back chunks
             far over budget. The merge pass had no length check whatsoever, so
             a run of brief groups could concatenate without limit. Both produced
             captions that Premiere then truncated, at any font size.

    max_gap  a pause longer than this forces a break -- captions should not span
             a silence, or they appear to lag the speech.
    min_dur  chunks shorter than this get merged forward; a 4-frame caption is a
             flash, not something anyone reads.
    hold_max extend a chunk to the next one's start when the gap is small, so
             captions do not flicker off between words.
    """
    if mode not in PRESETS:
        raise ValueError("unknown mode %r" % mode)
    cfg = PRESETS[mode]
    if fits is None:
        limit = cfg["max_chars"]
        fits = lambda text: len(text) <= limit      # noqa: E731

    def render(group):
        return _render(group, case, strip)

    # Work in word-lists throughout; render text only to test and to emit, so the
    # rebalancing passes below can move words between chunks.
    groups, cur = [], []
    for w in words:
        if cur:
            gap = w["t0"] - cur[-1]["t1"]
            if (gap > max_gap
                    or len(cur) >= cfg["max_words"]
                    or not fits(render(cur + [w]))
                    or SENTENCE_END.search(cur[-1]["w"])):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

    # Merge groups too brief to read into the following one -- but only when the
    # result is still a caption that fits. A chunk that is too short to read is a
    # smaller defect than one that is cut off.
    if mode != "word":
        merged = []
        for g in groups:
            if merged and (g[-1]["t1"] - g[0]["t0"]) < min_dur:
                prev = merged[-1]
                if (g[0]["t0"] - prev[-1]["t1"] <= max_gap
                        and fits(render(prev + g))):
                    prev.extend(g)
                    continue
            merged.append(g)
        groups = merged

    # Push a dangling article/preposition onto the next chunk. Skipped in word
    # mode, where one word per chunk is the whole point.
    if mode != "word":
        for i in range(len(groups) - 1):
            g, nxt = groups[i], groups[i + 1]
            # One extra word reads far better than a dangling "A" -- but the
            # receiving chunk still has to fit, or fixing the tail of one caption
            # truncates the next one.
            # ⛔ Never drag a word across a full stop. The accumulate pass breaks
            # on SENTENCE_END precisely so a caption does not read as two
            # sentences jammed together -- and this pass was undoing that break,
            # because it strips punctuation before the WEAK_TAIL lookup and so
            # treats "is." as the weak word "is". Measured: "yes it really" /
            # "is. no way", which both carries the period into the middle of a
            # caption and brings that caption up during the previous sentence.
            # A dangling "the" is worth moving; a sentence's own last word is not.
            while (len(g) > 1
                   and not SENTENCE_END.search(g[-1]["w"])
                   and g[-1]["w"].lower().strip(".,!?;:\"'") in WEAK_TAIL
                   and len(nxt) <= cfg["max_words"] + 1
                   and nxt[0]["t0"] - g[-1]["t1"] <= max_gap
                   and fits(render([g[-1]] + nxt))):
                nxt.insert(0, g.pop())

    out = []
    for g in groups:
        if not g:
            continue
        text = render(g)
        out.append({
            "text": text,
            "t0": g[0]["t0"],
            "t1": g[-1]["t1"],
            "n": len(g),
            # When each WORD of the text starts, one entry per space-separated
            # token of `text` -- the highlighted-word style lights token j from
            # starts[j]. Counted off the rendered string, because a transcript
            # word can hold no token (stripped punctuation) or, rarely, two.
            "starts": [w["t0"] for w in g for _ in w["w"].split()][:len(text.split())],
        })

    # Hold each caption until the next begins, when the gap is small.
    for i in range(len(out) - 1):
        gap = out[i + 1]["t0"] - out[i]["t1"]
        if 0 < gap <= hold_max:
            out[i]["t1"] = out[i + 1]["t0"]

    return out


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
