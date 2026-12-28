import os
import wave

import numpy as np

import transcribe as tr

RATE = 16000
FULL_RATE = 48000
SLOW_SPEED = 0.85

CHANCE_FRAME = 512 / float(RATE)
SPEECH_ON, SPEECH_OFF = 0.3, 0.15
SHORTEST_SILENCE, SHORTEST_SPEECH = 0.2, 0.1

LOUD_STEP = 0.02
SHOUT_NEAR_USUAL, CLEAN_BELOW_USUAL = 20.0, 35.0

JOIN_GAP, JOIN_UP_TO = 0.8, 20.0
LONGEST_STRETCH = 24.0

MARGIN, PADDING = 0.25, 0.5

HOP = 0.005


class Sound(object):
    def __init__(self, samples, slow, levels):
        self.samples = samples
        self.slow = slow
        self.levels = levels
        self.seconds = len(samples) / float(RATE)


def extract(media, workdir):
    normal, slow, full = [os.path.join(workdir, name) for name in ("heard.wav", "slow.wav", "full.wav")]
    tr.decode_audio(media, [(normal, RATE, None), (slow, RATE, "atempo=%g" % SLOW_SPEED), (full, FULL_RATE, None)])
    sound = Sound(read(normal), read(slow), levels_of(full))
    for path in (normal, slow, full):
        os.remove(path)
    return sound


def read(path):
    with wave.open(path) as f:
        return as_floats(f.readframes(f.getnframes()))


def as_floats(raw):
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def levels_of(path):
    power = []
    with wave.open(path) as f:
        hop = int(round(f.getframerate() * HOP))
        while True:
            block = as_floats(f.readframes(hop * 20000))
            whole = len(block) // hop * hop
            if not whole:
                break
            power.append(np.mean(block[:whole].reshape(-1, hop) ** 2, axis=1))
    power = np.concatenate(power) if power else np.zeros(1, np.float32)
    pairs = (power + np.append(power[1:], power[-1])) / 2
    return 10 * np.log10(pairs + 1e-12)


def speech_chances(samples):
    from faster_whisper.vad import get_vad_model
    padded = np.pad(samples, (0, 512 - len(samples) % 512))
    return np.asarray(get_vad_model()(padded)).reshape(-1)


def spans_above(values, on, off, step):
    spans, start, quiet = [], None, None
    for i, value in enumerate(values):
        if value >= on:
            start, quiet = i if start is None else start, None
        elif start is not None and value < off:
            quiet = i if quiet is None else quiet
            if (i - quiet) * step >= SHORTEST_SILENCE:
                if (quiet - start) * step >= SHORTEST_SPEECH:
                    spans.append((start * step, quiet * step))
                start = quiet = None
    if start is not None:
        spans.append((start * step, len(values) * step))
    return spans


def speech_spans(chances):
    return spans_above(chances, SPEECH_ON, SPEECH_OFF, CHANCE_FRAME)


def shouts(levels, spoken):
    per = int(round(LOUD_STEP / HOP))
    peaks = levels[:len(levels) // per * per].reshape(-1, per).max(axis=1)
    already_heard = np.zeros(len(peaks), bool)
    for start, end in spoken:
        already_heard[max(0, int((start - MARGIN) / LOUD_STEP)):int((end + MARGIN) / LOUD_STEP) + 1] = True
    if already_heard.all() or not already_heard.any():
        return []
    usual = np.percentile(peaks[already_heard], 60)
    if np.median(peaks[~already_heard]) > usual - CLEAN_BELOW_USUAL:
        return []
    loud_enough = usual - SHOUT_NEAR_USUAL
    return spans_above(np.where(already_heard, -np.inf, peaks), loud_enough, loud_enough, LOUD_STEP)


def overlaps(span, others):
    return any(start < span[1] and end > span[0] for start, end in others)


def cut_where_quietest(chances, start, end):
    smooth = np.convolve(chances, np.ones(7) / 7, "same")
    parts = []
    while end - start > LONGEST_STRETCH:
        low = int((start + LONGEST_STRETCH * 0.45) / CHANCE_FRAME)
        high = int((start + LONGEST_STRETCH) / CHANCE_FRAME)
        later_is_better = np.linspace(1e-3, 0, high - low)
        cut = (low + int(np.argmin(smooth[low:high] + later_is_better))) * CHANCE_FRAME
        parts.append((start, cut))
        start = cut
    return parts + [(start, end)]


def stretches(chances, spans):
    joined = []
    for start, end in sorted(spans):
        if joined and start - joined[-1][1] <= JOIN_GAP and end - joined[-1][0] <= JOIN_UP_TO:
            joined[-1] = (joined[-1][0], end)
        else:
            joined.append((start, end))
    return [part for start, end in joined for part in cut_where_quietest(chances, start, end)]


def pieces(samples, spans, speed=1.0):
    silence = np.zeros(int(PADDING * RATE), np.float32)
    total, out = len(samples) / float(RATE), []
    for i, (start, end) in enumerate(spans):
        before = spans[i - 1][1] if i else 0.0
        after = spans[i + 1][0] if i + 1 < len(spans) else float("inf")
        low = max(start - MARGIN, before, 0.0) / speed
        high = min(min(end + MARGIN, after) / speed, total)
        heard = samples[int(low * RATE):int(high * RATE)]
        out.append((low - PADDING, np.concatenate([silence, heard, silence])))
    return out
