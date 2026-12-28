import numpy as np

import letters
import sound as snd

REACH_BACK, REACH_ON = 0.12, 0.45
SILENT = -58.0
NEARBY, ENOUGH_QUIET = 10.0, 0.5
NOBODY_TALKS_BELOW = 0.15
SHORTEST = 0.05


class Background(object):
    def __init__(self, levels, chances):
        self.levels = levels
        at = np.minimum((np.arange(len(levels)) * snd.HOP / snd.CHANCE_FRAME).astype(int), len(chances) - 1)
        self.quiet = chances[at] < NOBODY_TALKS_BELOW

    def near(self, start, end):
        low, high = max(0, int((start - NEARBY) / snd.HOP)), int((end + NEARBY) / snd.HOP)
        for levels, quiet in ((self.levels[low:high], self.quiet[low:high]), (self.levels, self.quiet)):
            if quiet.sum() * snd.HOP >= ENOUGH_QUIET:
                return float(np.median(levels[quiet]))
        return SILENT


def edges(levels, first, last, floor, before, after):
    begins, ends = int(first / snd.HOP), min(int(last / snd.HOP), len(levels) - 1)
    earliest, latest = int(max(before, first - REACH_BACK) / snd.HOP), int(min(after, last + REACH_ON) / snd.HOP)
    while begins > earliest and levels[min(begins, len(levels)) - 1] > floor:
        begins -= 1
    while ends < min(latest, len(levels) - 1) and levels[ends] > floor:
        ends += 1
    return begins * snd.HOP, ends * snd.HOP


def fill_gaps(spans, start, end):
    known = [(i, s) for i, s in enumerate(spans) if s]
    filled = list(spans)
    for i, span in enumerate(spans):
        if span:
            continue
        left = next(((k, s[1]) for k, s in reversed(known) if k < i), (-1, start))
        right = next(((k, s[0]) for k, s in known if k > i), (len(spans), end))
        step = max(0.0, right[1] - left[1]) / (right[0] - left[0] - 1)
        begins = left[1] + (i - left[0] - 1) * step
        filled[i] = (begins, begins + step)
    return filled


def time_words(words, odds, offset, stretch, levels, background):
    start, end = stretch
    found = [s and (s[0] + offset, s[1] + offset) for s in letters.spans(odds, words)]
    spans = fill_gaps(found, start, end)
    floor = max(SILENT, background.near(start, end))
    timed = []
    for i, (word, (first, last)) in enumerate(zip(words, spans)):
        before = spans[i - 1][1] if i else 0.0
        after = spans[i + 1][0] if i + 1 < len(spans) else float("inf")
        begins, ends = edges(levels, first, last, floor, before, after)
        timed.append({"w": word, "t0": begins, "t1": max(ends, begins + SHORTEST)})
    return timed


def in_order(words):
    ordered = []
    for word in sorted(words, key=lambda w: w["t0"]):
        if ordered:
            ordered[-1]["t1"] = min(ordered[-1]["t1"], max(word["t0"], ordered[-1]["t0"] + SHORTEST))
        ordered.append(dict(word))
    return [dict(w, t0=round(w["t0"], 3), t1=round(w["t1"], 3)) for w in ordered]
