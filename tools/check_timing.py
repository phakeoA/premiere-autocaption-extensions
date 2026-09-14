"""Assert that captions do not appear before the voice they belong to.

WHY THIS EXISTS

Whisper's word timings are alignments, not measurements, and for the first word
after a pause the reported interval contains almost none of the word: the START
sits at the back of the pause while the END lands on the real onset. Measured
against a take whose onsets are known to the millisecond:

    first word of a line   t0 vs truth  mean -0.446  median -0.430  worst -0.880
                           t1 vs truth  mean +0.059  median +0.040

`transcribe.anchor_word_starts()` clamps each word's start up to the utterance it
ends inside. It runs BEFORE chunking, and that ordering is half the fix: the
chunker breaks on `max_gap`, and the uncorrected timings were collapsing real
pauses below the threshold, so it failed to break where a sentence began and the
next line's first word ended up buried mid-caption, on screen 1.86 s early.

TWO LAYERS, because they fail differently:

  1. THE RULE, as a pure function on synthetic segments. Portable, instant, and
     it pins the properties that make the rule safe -- only ever later, never
     reordered, never past the word's own end, no-op mid-utterance.

  2. THE END-TO-END NUMBER, against a real take with independently known onsets.
     SKIPPED when that fixture is absent; it is not in the repo. Point --fixture
     at a directory holding master.wav + blender_package.json + cues/ to run it.

Calibration is not optional (01_traps.md SS10): the unfixed case must FAIL every
assertion the fixed case passes. A harness that cannot produce the failure has
not been shown to detect one.

    python tools/check_timing.py [--fixture DIR]
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import chunk as chunker              # noqa: E402
import transcribe as tr              # noqa: E402

DEFAULT_FIXTURE = (r"D:\Projects\tik tok virality\output"
                   r"\you_met_me_in_a_very_chinese_time_in_my_life")


def w(t0, t1, text="x"):
    return {"w": text, "t0": t0, "t1": t1}


def check_rule():
    """The properties that make clamping safe, each with its counter-case."""
    problems = []

    def expect(name, got, want):
        if got != want:
            problems.append("%s: got %r, expected %r" % (name, got, want))
            print("  FAIL %-54s %r != %r" % (name, got, want))
        else:
            print("  ok   %-54s %r" % (name, got))

    segs = [(1.0, 2.0), (3.0, 4.0), (5.0, 6.0)]

    # The defect itself: a start dragged back into the pause before the word.
    out = tr.anchor_word_starts([w(2.6, 3.2)], segs)
    expect("start dragged into the pause is held back", out[0]["t0"], 3.0)

    # ...and dragged back across the pause into the PREVIOUS utterance's tail,
    # which a plain "is this moment silent?" test cannot see at all.
    out = tr.anchor_word_starts([w(1.8, 3.2)], segs)
    expect("start dragged into the previous utterance is held back",
           out[0]["t0"], 3.0)

    # A word inside continuous speech must not move.
    out = tr.anchor_word_starts([w(3.4, 3.6)], segs)
    expect("word already inside its utterance is untouched", out[0]["t0"], 3.4)

    # Never earlier: nothing here measures lateness, so nothing here may fix it.
    out = tr.anchor_word_starts([w(3.8, 3.9)], segs)
    expect("a LATE word is left alone", out[0]["t0"], 3.8)

    # ⛔ A word whose END is in no utterance must be left ALONE. This asserted
    # `t0 <= t1` and passed while the code under it was collapsing the word onto
    # its own end: zero duration, up to 0.9 s late, shipped as a one-frame flash.
    # `t0 <= t1` is true of a destroyed word, so it tested nothing. Assert the
    # quantity that actually matters -- the word is unchanged -- and check the
    # duration survives as well.
    out = tr.anchor_word_starts([w(2.6, 2.9)], segs)
    expect("word ending outside every utterance is untouched", out[0]["t0"], 2.6)
    expect("...and keeps its duration",
           round(out[0]["t1"] - out[0]["t0"], 3), 0.3)
    # The case that actually fired in practice: a line-final word whose end
    # overshoots the VAD's cut by a few hundredths.
    out = tr.anchor_word_starts([w(1.20, 2.06)], segs)
    expect("word overshooting its utterance's end is untouched",
           out[0]["t0"], 1.20)
    expect("...and is not collapsed to zero duration",
           round(out[0]["t1"] - out[0]["t0"], 3) > 0.01, True)

    many = [w(0.9, 1.2), w(2.6, 3.2), w(3.3, 3.5), w(4.6, 5.2)]
    out = tr.anchor_word_starts(many, segs)
    expect("order is preserved",
           all(b["t0"] >= a["t0"] for a, b in zip(out, out[1:])), True)
    expect("no segments changes nothing",
           tr.anchor_word_starts(many, [])[1]["t0"], 2.6)

    # THE POINT OF DOING IT BEFORE CHUNKING: a real pause the transcript hid.
    # "b" truly begins at 3.0 but is reported from 2.6, leaving an apparent gap
    # of 0.1s -- under max_gap, so the chunker keeps both words in one caption.
    hidden = [w(1.0, 2.5, "a"), w(2.6, 3.4, "b")]
    before = chunker.chunk_words(hidden, mode="phrase", case="asis")
    after = chunker.chunk_words(tr.anchor_word_starts(hidden, segs),
                                mode="phrase", case="asis")
    expect("CALIBRATION uncorrected: one caption, the pause is invisible",
           len(before), 1)
    expect("corrected: the chunker now breaks at the real pause", len(after), 2)
    return problems


def check_end_to_end(fixture):
    """The real number, against independently known speech onsets."""
    pkg_path = os.path.join(fixture, "blender_package.json")
    master = os.path.join(fixture, "master.wav")
    if not (os.path.isfile(pkg_path) and os.path.isfile(master)):
        print("  SKIP fixture not on this machine: %s" % fixture)
        return []

    pkg = json.load(open(pkg_path, encoding="utf-8"))
    fps = pkg["fps"]
    truth = []
    for line in pkg["lines"]:
        start = line["end_f"] / float(fps) - line["duration_s"]
        cue = os.path.join(fixture, "cues", "%02d.json" % line["idx"])
        onset = 0.0
        if os.path.isfile(cue):
            speech = [c for c in json.load(open(cue, encoding="utf-8"))["mouthCues"]
                      if c["value"] != "X"]
            if speech:
                onset = speech[0]["start"]
        truth.append(start + onset)

    work = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "temp")
    if not os.path.isdir(work):
        os.makedirs(work)
    wav = os.path.join(work, "_check_timing.wav")
    tr.extract_audio(master, wav)
    result = tr.transcribe(master, wav=wav)
    segments = tr.speech_segments(wav)
    try:
        os.remove(wav)
    except OSError:
        pass

    raw = result["words"]
    fixed = tr.anchor_word_starts(raw, segments)
    moved = sum(1 for a, b in zip(raw, fixed) if b["t0"] > a["t0"] + 1e-6)

    def worst_early(words):
        chunks = chunker.chunk_words(words, mode="phrase", case="upper")
        errs = []
        for g in truth:
            near = [c for c in chunks if g - 1.3 <= c["t0"] <= g + 1.3]
            if near:
                errs.append(min(near, key=lambda c: abs(c["t0"] - g))["t0"] - g)
        return (min(errs), sum(errs) / len(errs), len(chunks)) if errs else (0, 0, 0)

    b_worst, b_mean, b_n = worst_early(raw)
    a_worst, a_mean, a_n = worst_early(fixed)

    print("  %d speech runs, %d/%d word starts held back" % (len(segments), moved, len(raw)))
    print("  before: %d captions, worst early %+.3f s, mean %+.3f s" % (b_n, b_worst, b_mean))
    print("  after : %d captions, worst early %+.3f s, mean %+.3f s" % (a_n, a_worst, a_mean))

    problems = []
    if b_worst > -0.20:
        problems.append("CALIBRATION: unfixed run is not early (%+.3f)" % b_worst)
        print("  FAIL CALIBRATION: the unfixed run is not early enough to test")
    else:
        print("  ok   CALIBRATION: the unfixed run IS early (%+.3f s)" % b_worst)
    if a_worst < -0.10:
        problems.append("captions still %+.3f s early after anchoring" % a_worst)
        print("  FAIL still early after anchoring")
    else:
        print("  ok   no caption starts more than 0.10 s before its voice")
    if moved == 0:
        problems.append("anchoring moved nothing on a take known to need it")
        print("  FAIL anchoring was a no-op")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default=DEFAULT_FIXTURE)
    a = ap.parse_args()

    print("1. the clamping rule, on synthetic segments")
    problems = check_rule()
    print("\n2. end to end, against independently known speech onsets")
    problems += check_end_to_end(a.fixture)
    print("\n%d failure(s)" % len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
