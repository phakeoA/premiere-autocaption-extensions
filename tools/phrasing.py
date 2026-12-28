import re
from collections import Counter, namedtuple

Limits = namedtuple("Limits", "most_words comfortable longest")

SENTENCE_END = re.compile(r"[.!?]+[\"')\]]*$")

SHORTEST, HOLD, LINGER = 0.5, 0.5, 0.2

NEVER_LAST = set("""
a an the my your his her its our their these those every
in on at to of for with from by into onto over under about between through until till without than across along
against during within behind besides except since toward towards unless via
and or but nor so as if when while because cause who which where whether although though
""".split())
OPENS_A_CLAUSE = set("and or but nor so as if when while because cause who which that a an the".split())
WEAK_LAST = set("""
this that some any no each after before yet how what why
is are was were am be been being do does did has have had can could can't couldn't
i you he she it we they i'm you're he's she's it's we're they're that's there's what's who's let's
i'll you'll he'll she'll it'll we'll they'll i've you've we've they've i'd you'd he'd she'd we'd they'd
don't doesn't didn't won't wouldn't isn't aren't wasn't weren't haven't hasn't hadn't shouldn't
could've should've would've might've very too not like going big little own fucking damn
""".split())
SOFT_LAST = set("""
will would should might must just even only more most never always really pretty super
small good bad great best new old whole same other another next last first single
""".split())
GOOD_FIRST = set("""
and but because cause while that with like when if who in on at for by is as you're than from between after before
until or then where which across against during behind besides except since unless although though
""".split())
FAIR_FIRST = set("to a an the my your his her our their this these those some".split())
PARTICLES = set("on in up out off down over back around away through by to for with at about".split())
OBJECTS = set("me you it him them us".split())
POINTERS = set("this that these those".split())
ONLY_OBJECTS = set("me him them us myself yourself himself herself itself ourselves themselves".split())
TAKES_OBJECT = set("""
to for of at with from like by on in about than did do does made make gave give told tell let lets help
""".split())
JOINS = set("and but because cause while when".split())
CLAUSE_AFTER_SO = re.compile(r"""(i|you|he|she|it|we|they|that|this|these|those|there|the|an?|my|your|his|her|our|their|if|when|what|let
|please|now|basically|anyway)('.*)?$""".replace("\n", ""))
HELPING_VERBS = set("""
is are was were isn't aren't wasn't weren't will would won't wouldn't can could can't couldn't has have had do does did
should might must gets got wants needs
""".split())
FIXED_PAIRS = {tuple(pair.split()) for pair in """
right now|right there|right here|oh god|oh my|my god|so far|how to|how about|looks like|look like|looks good|thank you
come on|come up|came up|coming up|end up|ended up|shut up|warm up|show up|pick up|picking up|set up|give up|gave up
wake up|grow up|make up|made up|pull up|bring up|sign up|clean up|mess up|messed up|fuck up|fucked up|blow up|blew up
hold on|hang on|turn on|turn off|take off|show off|find out|found out|figure out|turn out|turned out|check out|work out
hang out|watch out|go back|going back|come back|came back|slow down|sit down|calm down|put down|log in|sign in
good morning|good night|good luck|bad luck|merry christmas|happy birthday|happy new|new year|each other|at least|at all
of course|for example|in fact|as well|kind of|sort of|a lot|lot of|a bit|a little|a few|number one|number two|number three
years old|years ago|the fuck|the hell|high school|video game|video games|social media|full time|part time|real life
last night|this time|every time|no one|get rid|got rid|like this|like that|anything but|nothing but|feel like|feels like
sounds like|in front|front of|instead of|out of|make fun|made fun|making fun|fun of
""".strip().replace("\n", "|").split("|")}

SHOWN_BRIEFLY, CROWDED, LONE_WORD, LONE_ADDRESS = 4.0, 0.2, 1.5, 0.3
COMMA_INSIDE, JOIN_INSIDE = 0.7, 0.4
SPLITS_PAIR, SPLITS_VERB, LAST_NEVER, LAST_WEAK, LAST_SOFT = 3.0, 1.5, 1.9, 1.4, 0.6
AFTER_COMMA, AT_A_BREATH, FIRST_GOOD, FIRST_FAIR = 0.8, 0.3, 0.45, 0.2
BREATH = 0.12


def plain(word):
    return re.sub(r"[^\w'%$-]", "", word.lower().replace("’", "'")).strip("'")


def pairs_in(names):
    found = set()
    for name in names:
        parts = [plain(w) for w in name.split()]
        found.update(zip(parts, parts[1:]))
    return found


def pairs_said_again(words):
    seen = Counter()
    for word, after in zip(words, words[1:]):
        pair = plain(word["w"]), plain(after["w"])
        if not re.search(r"[,.!?;:]$", word["w"]) and not (set(pair) & (NEVER_LAST | WEAK_LAST | GOOD_FIRST | OBJECTS)):
            seen[pair] += 1
    return {pair for pair, times in seen.items() if times > 1 and pair[0] != pair[1]}


def cost_of_last(part, closed):
    last = plain(part[-1]["w"])
    before = plain(part[-2]["w"]) if len(part) > 1 else ""
    if last in OBJECTS and (before in TAKES_OBJECT or closed):
        return 0.0
    if before == "like" and last in ("this", "that"):
        return 0.0
    return LAST_NEVER * (last in NEVER_LAST) + LAST_WEAK * (last in WEAK_LAST) + LAST_SOFT * (last in SOFT_LAST)


def cost_of_first(last, word, opens_a_clause, closed):
    text, stops = plain(word["w"]), word["w"][-1] in ",.?!"
    is_object = text in ONLY_OBJECTS or text in OBJECTS and last in TAKES_OBJECT or text in OBJECTS | POINTERS and (closed or stops)
    if is_object or text in PARTICLES and stops:
        return SPLITS_VERB
    return -FIRST_GOOD * (text in GOOD_FIRST or opens_a_clause) - FIRST_FAIR * (text in FAIR_FIRST)


class Splitter(object):
    def __init__(self, words, limits, fits, pause, names=()):
        self.words, self.limits, self.fits, self.pause = words, limits, fits, pause
        self.together = FIXED_PAIRS | pairs_in(names) | pairs_said_again(words)

    def ends_sentence(self, i):
        return bool(SENTENCE_END.search(self.words[i]["w"]))

    def gap_after(self, i):
        return self.words[i + 1]["t0"] - self.words[i]["t1"] if i + 1 < len(self.words) else float("inf")

    def opens_a_clause(self, k):
        if k >= len(self.words):
            return False
        text = plain(self.words[k]["w"])
        if text == "so":
            subject, verb = ([plain(w["w"]) for w in self.words[k + 1:k + 3]] + ["", ""])[:2]
            return bool(CLAUSE_AFTER_SO.match(subject)) or verb in HELPING_VERBS
        return text in JOINS

    def closes(self, k):
        return self.opens_a_clause(k) or k < len(self.words) and plain(self.words[k]["w"]) in PARTICLES

    def allowed(self, i, j):
        part = self.words[i:j]
        if any(self.ends_sentence(k) or self.gap_after(k) > self.pause for k in range(i, j - 1)):
            return False
        return len(part) == 1 or (part[-1]["t1"] - part[0]["t0"] <= self.limits.longest and self.fits(part))

    def price(self, i, j):
        part = self.words[i:j]
        begins = i == 0 or self.ends_sentence(i - 1)
        ends = j == len(self.words) or self.ends_sentence(j - 1)
        return self.price_of_size(i, j, part, begins and ends) + (0 if ends else self.price_of_end(j, part))

    def price_of_size(self, i, j, part, whole):
        gap = self.gap_after(j - 1)
        seen = part[-1]["t1"] - part[0]["t0"] + (LINGER if gap > HOLD else gap)
        cost = 1.0 + SHOWN_BRIEFLY * max(0.0, SHORTEST - seen)
        cost += CROWDED * max(0, len(part) - self.limits.comfortable) ** 2
        if len(part) == 1 and not whole:
            addressed = i and self.words[i - 1]["w"].endswith(",") and part[0]["w"][-1] in ",.?!"
            cost += LONE_ADDRESS if addressed else LONE_WORD
        stops = part[-1]["w"][-1] in ",.?!"
        commas = [k for k, w in enumerate(part[:-1], 1) if w["w"].endswith(",")]
        cost += COMMA_INSIDE * any(k > 1 and (len(part) - k > 1 or not stops) for k in commas)
        return cost + JOIN_INSIDE * any(self.opens_a_clause(k) for k in range(i + 2, j - 1))

    def price_of_end(self, j, part):
        last, first = plain(part[-1]["w"]), self.words[j]
        cost = SPLITS_PAIR * ((last, plain(first["w"])) in self.together)
        if part[-1]["w"].endswith(","):
            return cost - AFTER_COMMA + LAST_NEVER * (last in OPENS_A_CLAUSE)
        cost += cost_of_last(part, self.closes(j)) + cost_of_first(last, first, self.opens_a_clause(j), self.closes(j + 1))
        return cost - AT_A_BREATH * (self.gap_after(j - 1) > BREATH)

    def groups(self):
        best = [(0.0, 0)]
        for j in range(1, len(self.words) + 1):
            starts = [i for i in range(max(0, j - self.limits.most_words), j) if self.allowed(i, j)]
            best.append(min((best[i][0] + self.price(i, j), i) for i in starts))
        cuts, j = [], len(self.words)
        while j:
            i = best[j][1]
            cuts.append(self.words[i:j])
            j = i
        return cuts[::-1]
