from collections import Counter

import numpy as np

import letters

SAME = {"OK": "OKAY", "CAUSE": "BECAUSE", "'CAUSE": "BECAUSE", "ALRIGHT": "ALL RIGHT", "GONNA": "GOING TO",
        "GOTTA": "GOT TO", "WANNA": "WANT TO"}

LETTERS_WEIGHT, LETTERS_SAY_AT_MOST = 0.05, 3.0
SILENCE_COSTS = 1.0
FIRST_BREAKS_TIES = 0.01

REPLACED, SKIPPED = 1.2, 1.0
MISSED_A_LINE = 5


def words_of(text):
    return [w for w in text.split() if any(c.isalnum() for c in w)]


def heard_as(word):
    spoken = " ".join(letters.sounds_like(word)[0]) or word.lower()
    return SAME.get(spoken, spoken)


def sound_alike(some, others):
    return [heard_as(w) for w in some] == [heard_as(w) for w in others]


def line_up(readings):
    slots = [[w] for w in readings[0]]
    for turn, words in enumerate(readings[1:], 1):
        slots = add_reading(slots, words, turn)
    return slots


def add_reading(slots, words, turn):
    known = [{heard_as(w) for w in slot if w} for slot in slots]
    mine = [heard_as(w) for w in words]
    rows, columns = len(slots) + 1, len(words) + 1
    cost = np.zeros((rows, columns))
    cost[:, 0], cost[0] = np.arange(rows) * SKIPPED, np.arange(columns) * SKIPPED
    for i in range(1, rows):
        for j in range(1, columns):
            replaced = cost[i - 1, j - 1] + (0 if mine[j - 1] in known[i - 1] else REPLACED)
            cost[i, j] = min(replaced, cost[i - 1, j] + SKIPPED, cost[i, j - 1] + SKIPPED)
    joined, i, j = [], rows - 1, columns - 1
    while i or j:
        if i and j and cost[i, j] == cost[i - 1, j - 1] + (0 if mine[j - 1] in known[i - 1] else REPLACED):
            i, j = i - 1, j - 1
            joined.append(slots[i] + [words[j]])
        elif i and cost[i, j] == cost[i - 1, j] + SKIPPED:
            i -= 1
            joined.append(slots[i] + [None])
        else:
            j -= 1
            joined.append([None] * turn + [words[j]])
    return joined[::-1]


def most_heard(slot, weights, absent=()):
    votes = Counter()
    for turn, (word, weight) in enumerate(zip(slot, weights)):
        if turn not in absent:
            votes[heard_as(word) if word else None] += weight
    first = heard_as(slot[0]) if slot[0] else None
    winner = max(votes, key=lambda k: (votes[k], k == first))
    return next(w for w in slot if (heard_as(w) if w else None) == winner)


def lines_missed(slots, chosen):
    missed = [set() for _ in slots]
    for turn in range(len(slots[0])):
        run = []
        for i in range(len(slots) + 1):
            if i < len(slots) and not slots[i][turn]:
                run.append(i)
                continue
            if sum(bool(chosen[k]) for k in run) >= MISSED_A_LINE:
                for k in run:
                    missed[k].add(turn)
            run = []
    return missed


def doubtful_places(slots, missed):
    places, start = [], None
    for i in range(len(slots) + 1):
        agreed = i == len(slots) or len({heard_as(w) if w else None for turn, w in enumerate(slots[i])
                                         if turn not in missed[i]}) == 1
        if agreed and start is not None:
            places.append((start, i))
            start = None
        elif not agreed and start is None:
            start = i
    return places


class Candidate(object):
    def __init__(self, words):
        self.slots = words
        self.words = [w for w in words if w]
        self.votes = 0.0


def candidates_for(rows, weights, majority, absent):
    found = {}
    for turn, weight in enumerate(weights):
        if turn in absent:
            continue
        words = [row[turn] for row in rows]
        key = " ".join(heard_as(w) for w in words if w)
        candidate = found.setdefault(key, Candidate(words))
        candidate.votes += weight + (0 if turn else FIRST_BREAKS_TIES)
    key = " ".join(heard_as(w) for w in majority if w)
    found.setdefault(key, Candidate(majority))
    return list(found.values())


def settle(readings, weights, odds):
    slots = line_up(readings)
    missed = lines_missed(slots, [most_heard(slot, weights) for slot in slots])
    chosen = [most_heard(slot, weights, absent) for slot, absent in zip(slots, missed)]
    spoken = letters.choose_readings(odds, [w or "" for w in chosen])
    for start, end in doubtful_places(slots, missed):
        options = candidates_for(slots[start:end], weights, chosen[start:end], set().union(*missed[start:end]))
        fits = letters.fits_between(odds, spoken[:start], [c.words for c in options], spoken[end:])
        closest = max(fits)

        def worth(k):
            against = min((closest - fits[k]) * LETTERS_WEIGHT, LETTERS_SAY_AT_MOST)
            return options[k].votes - against - (0 if options[k].words else SILENCE_COSTS)

        best = options[max(range(len(options)), key=worth)]
        chosen[start:end] = best.slots
        spoken[start:end] = letters.choose_readings(odds, [w or "" for w in best.slots])
    return [w for w in chosen if w]
