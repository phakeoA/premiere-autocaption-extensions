import itertools
import os
import re
import unicodedata

import numpy as np

import transcribe as tr

FOLDER = os.path.join(tr.MODELS, "letters")
MODEL = os.path.join(FOLDER, "model.onnx")

FRAME = 0.02
NOTHING, SPACE = 0, 4
CODES = dict(zip("ETAONIHSRDLUMWCFGYPBVK'XJQZ", range(5, 32)))

INITIALS = dict(zip(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "AY BEE SEE DEE EE EF JEE AYCH EYE JAY KAY EL EM EN OH PEE CUE AR ES TEE YOU VEE DOUBLEYOU EX WHY ZEE".split()))
ONES = ("ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN FOURTEEN FIFTEEN SIXTEEN "
        "SEVENTEEN EIGHTEEN NINETEEN").split()
TENS = "_ _ TWENTY THIRTY FORTY FIFTY SIXTY SEVENTY EIGHTY NINETY".split()
ORDINALS = {"ONE": "FIRST", "TWO": "SECOND", "THREE": "THIRD", "FIVE": "FIFTH", "EIGHT": "EIGHTH", "NINE": "NINTH",
            "TWELVE": "TWELFTH"}
UNITS = {"%": ["PERCENT"], "$": ["DOLLARS"], "K": ["KAY"], "V": ["VEE"], "X": ["EX"], "S": []}
READ_AS_A_WORD = ("OK", "US")
MOST_READINGS = 12
DOTTED_INITIALS = re.compile(r"(?:[A-Za-z]\.)+[A-Za-z]")


def number_words(n):
    if n < 20:
        return [ONES[n]]
    if n < 100:
        return [TENS[n // 10]] + ([ONES[n % 10]] if n % 10 else [])
    if n < 1000:
        return [ONES[n // 100], "HUNDRED"] + (number_words(n % 100) if n % 100 else [])
    for size, name in ((10 ** 9, "BILLION"), (10 ** 6, "MILLION"), (1000, "THOUSAND")):
        if size <= n < size * 1000:
            return number_words(n // size) + [name] + (number_words(n % size) if n % size else [])
    return digit_words(str(n))


def digit_words(digits):
    return [ONES[int(d)] for d in digits]


def pair_words(digits):
    high, low = digits[:-2], digits[-2:]
    if low == "00":
        return number_words(int(high)) + ["HUNDRED"]
    tail = ["OH", ONES[int(low[1])]] if low[0] == "0" else number_words(int(low))
    return number_words(int(high)) + tail


def number_readings(digits):
    readings = [number_words(int(digits))]
    if len(digits) in (3, 4) and digits[0] != "0":
        readings.append(pair_words(digits))
        if int(digits) % 100:
            whole = readings[0]
            at = max(i for i, w in enumerate(whole) if w in ("HUNDRED", "THOUSAND")) + 1
            readings.append(whole[:at] + ["AND"] + whole[at:])
    if len(digits) > 1:
        readings.append(digit_words(digits))
    return readings


def ordinal(words):
    last = words[-1]
    if last in ORDINALS:
        last = ORDINALS[last]
    elif last.endswith("Y"):
        last = last[:-1] + "IETH"
    else:
        last += "TH"
    return words[:-1] + [last]


def numeral_readings(core):
    money = core.startswith("$")
    parts = re.findall(r"\d+|[A-Z]+|%|\.", core.replace(",", "").lstrip("$").upper())
    readings = [[]]
    for i, part in enumerate(parts):
        if part.isdigit():
            after_point = i and parts[i - 1] == "."
            options = [digit_words(part)] if after_point else number_readings(part)
        elif part in ("ST", "ND", "RD", "TH") and i and parts[i - 1].isdigit():
            readings = [ordinal(r) for r in readings]
            continue
        elif part == ".":
            options = [["POINT"]] if i + 1 < len(parts) else [[]]
        elif part in UNITS:
            options = [UNITS[part]]
        else:
            options = [[INITIALS[c] for c in part], [part]]
        readings = [r + o for r in readings for o in options]
    return [r + ["DOLLARS"] for r in readings] if money else readings


def is_initials(core):
    return core.isupper() and core.isalpha() and 2 <= len(core) <= 5 and core not in READ_AS_A_WORD


def without_accents(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def sounds_like(word):
    readings = [[]]
    for piece in re.split(r"[-\s–—/:_]+", without_accents(word.replace("’", "'"))):
        core = re.sub(r"[^A-Za-z0-9'%$.,]", "", piece).strip(".,'")
        if not core:
            continue
        if DOTTED_INITIALS.fullmatch(core):
            core = core.replace(".", "").upper()
        if any(c.isdigit() for c in core):
            options = numeral_readings(core)
        elif is_initials(core):
            options = [[INITIALS[c] for c in core], [core]]
        else:
            letters = re.sub(r"[^A-Z']", "", core.upper())
            options = [[letters]] if letters.strip("'") else [[]]
        readings = [r + o for r in readings for o in options][:MOST_READINGS]
    return readings


def readings_of(words):
    options = [sounds_like(w) for w in words]
    return [list(r) for r in itertools.islice(itertools.product(*options), MOST_READINGS)]


def codes_of(spoken_words):
    codes, owners = [], []
    for i, parts in enumerate(spoken_words):
        for part in parts:
            if codes:
                codes.append(SPACE)
                owners.append(None)
            codes.extend(CODES[c] for c in part)
            owners.extend([i] * len(part))
    return codes, owners


def trellis(odds, codes):
    states = np.zeros(2 * len(codes) + 1, np.int64)
    states[1::2] = codes
    may_skip = np.zeros(len(states), bool)
    may_skip[3::2] = states[3::2] != states[1:-2:2]
    return odds[:, states], may_skip


def likelihoods(odds, many):
    states = np.zeros((len(many), 2 * max(map(len, many)) + 1), np.int64)
    for row, codes in zip(states, many):
        row[1:2 * len(codes) + 1:2] = codes
    may_skip = np.zeros(states.shape, bool)
    may_skip[:, 3::2] = states[:, 3::2] != states[:, 1:-2:2]
    skip_cost = np.where(may_skip, 0.0, -np.inf)[:, 2:]
    seen = odds[:, states]
    total = np.full(states.shape, -np.inf)
    total[:, :2] = seen[0, :, :2]
    for row in seen[1:]:
        following = total.copy()
        np.logaddexp(following[:, 1:], total[:, :-1], out=following[:, 1:])
        np.logaddexp(following[:, 2:], total[:, :-2] + skip_cost, out=following[:, 2:])
        total = following + row
    ends = [2 * len(codes) for codes in many]
    return [float(np.logaddexp(row[end], row[end - 1]) if end else row[0]) for row, end in zip(total, ends)]


def best_path(odds, codes):
    seen, may_skip = trellis(odds, codes)
    count = seen.shape[1]
    never = -1e30
    score = np.full(count, never)
    score[:2] = seen[0, :2]
    came_from = np.zeros(seen.shape, np.int8)
    for t in range(1, len(seen)):
        step = np.append(never, score[:-1])
        jump = np.where(may_skip, np.append([never, never], score[:-2]), never)
        best = np.maximum(score, np.maximum(step, jump))
        came_from[t] = np.where(best == score, 0, np.where(best == step, 1, 2))
        score = best + seen[t]
    state = count - 1 if score[-1] >= score[-2] else count - 2
    first, last = np.full(len(codes), -1), np.full(len(codes), -1)
    for t in range(len(seen) - 1, -1, -1):
        if state % 2:
            k = state // 2
            first[k] = t
            last[k] = t if last[k] < 0 else last[k]
        state -= int(came_from[t, state])
    return first, last


def choose_readings(odds, words):
    options = [sounds_like(w) for w in words]
    chosen = [o[0] for o in options]
    for i, readings in enumerate(options):
        if len(readings) > 1:
            fits = likelihoods(odds, [codes_of(chosen[:i] + [r] + chosen[i + 1:])[0] for r in readings])
            chosen[i] = readings[int(np.argmax(fits))]
    return chosen


def fits_between(odds, before, candidates, after):
    readings = [(k, r) for k, words in enumerate(candidates) for r in readings_of(words)]
    scores = likelihoods(odds, [codes_of(before + r + after)[0] for _, r in readings])
    return [max(s for (owner, _), s in zip(readings, scores) if owner == k) for k in range(len(candidates))]


def shortest_sound(codes):
    return len(codes) + sum(one == after for one, after in zip(codes, codes[1:]))


def spans(odds, words):
    codes, owners = codes_of(choose_readings(odds, words))
    if not codes or len(odds) < shortest_sound(codes):
        return [None] * len(words)
    first, last = best_path(odds, codes)
    found = [None] * len(words)
    for k, i in enumerate(owners):
        if i is None:
            continue
        begins, _ = found[i] or (first[k], None)
        found[i] = (begins, last[k])
    return [f and (f[0] * FRAME, (f[1] + 1) * FRAME) for f in found]


class LetterEar(object):
    def __init__(self, threads):
        import onnxruntime
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        options.log_severity_level = 3
        self.session = onnxruntime.InferenceSession(MODEL, options, providers=["CPUExecutionProvider"])

    def odds(self, sound):
        even = ((sound - sound.mean()) / np.sqrt(sound.var() + 1e-7)).astype(np.float32)
        scores = self.session.run(None, {self.session.get_inputs()[0].name: even[None]})[0][0]
        scores = scores - scores.max(1, keepdims=True)
        return scores - np.log(np.exp(scores).sum(1, keepdims=True))


def available():
    return os.path.isfile(MODEL)
