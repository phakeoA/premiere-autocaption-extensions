import phrasing

JUST_SAID = 0.06


def let_go(captions):
    ordered = sorted(captions, key=lambda c: c["t0"])
    for k, one in enumerate(ordered):
        for after in ordered[k + 1:]:
            if after["t0"] >= one["t1"]:
                break
            said = after["voice"] == one["voice"] or after["t0"] >= one["said"] - JUST_SAID
            if said and after["t0"] > one["t0"]:
                one["t1"] = after["t0"]
    return ordered


def sentences(captions):
    sentence = []
    for caption in captions:
        if sentence and (sentence[-1]["stops"] or caption["t0"] - sentence[-1]["said"] > phrasing.HOLD):
            yield sentence
            sentence = []
        sentence.append(caption)
    if sentence:
        yield sentence


def meet(one, other):
    return one["t0"] < other["t1"] and other["t0"] < one["t1"]


def free_row(sentence, others):
    taken = {other["row"] for other in others for caption in sentence if meet(caption, other)}
    return next(row for row in range(len(taken) + 1) if row not in taken)


def share_the_screen(captions):
    captions = let_go([dict(c) for c in captions])
    for voice in sorted({c["voice"] for c in captions}):
        others = [c for c in captions if c["voice"] < voice]
        for sentence in sentences([c for c in captions if c["voice"] == voice]):
            row = free_row(sentence, others)
            for caption in sentence:
                caption["row"] = row
    return captions
