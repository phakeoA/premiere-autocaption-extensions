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


def chunk_words(words, mode="phrase", case="upper", strip=True,
                max_gap=0.40, min_dur=0.25, hold_max=0.50):
    """Group `words` into chunks.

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

    # Work in word-lists throughout; render text only at the very end, so the
    # rebalancing passes below can move words between chunks.
    groups, cur = [], []
    for w in words:
        if cur:
            gap = w["t0"] - cur[-1]["t1"]
            would = " ".join(x["w"] for x in cur) + " " + w["w"]
            if (gap > max_gap
                    or len(cur) >= cfg["max_words"]
                    or len(would) > cfg["max_chars"]
                    or SENTENCE_END.search(cur[-1]["w"])):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

    # Merge groups too brief to read into the following one.
    if mode != "word":
        merged = []
        for g in groups:
            if merged and (g[-1]["t1"] - g[0]["t0"]) < min_dur:
                prev = merged[-1]
                if g[0]["t0"] - prev[-1]["t1"] <= max_gap:
                    prev.extend(g)
                    continue
            merged.append(g)
        groups = merged

    # Push a dangling article/preposition onto the next chunk. Skipped in word
    # mode, where one word per chunk is the whole point.
    if mode != "word":
        for i in range(len(groups) - 1):
            g, nxt = groups[i], groups[i + 1]
            # Allow a small overflow on the receiving chunk -- one extra word
            # reads far better than a dangling "A" -- but do not let it run away.
            while (len(g) > 1
                   and g[-1]["w"].lower().strip(".,!?;:\"'") in WEAK_TAIL
                   and len(nxt) <= cfg["max_words"] + 1
                   and nxt[0]["t0"] - g[-1]["t1"] <= max_gap):
                nxt.insert(0, g.pop())

    out = []
    for g in groups:
        if not g:
            continue
        text = " ".join(w["w"] for w in g)
        if strip:
            text = strip_punct(text)
        out.append({
            "text": apply_case(text, case),
            "t0": g[0]["t0"],
            "t1": g[-1]["t1"],
            "n": len(g),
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
