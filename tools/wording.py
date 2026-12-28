import re

import letters
import phrasing

NEW_THOUGHT = 0.8
ALWAYS_CAPITAL = re.compile(r"I(?:'|$)")
SMALL_WORDS = (phrasing.NEVER_LAST | phrasing.WEAK_LAST | phrasing.SOFT_LAST | phrasing.GOOD_FIRST | set("""
yes yeah no nah okay oh well now here there then thanks please maybe also actually anyway anyways everyone everything
everybody someone something nobody nothing look see let make take get go come
""".split()))

SOUNDS = ((r"^KN|^GN", "N"), (r"^WR", "R"), (r"^PS", "S"), (r"SCH", "SK"), (r"CHR", "KR"), (r"PH", "F"), (r"CK", "K"),
          (r"QU", "KW"), (r"X", "KS"), (r"C(?=[EIY])", "S"), (r"C(?!H)", "K"), (r"Q", "K"), (r"Z", "S"),
          (r"GH(?![AEIOU])", ""), (r"WH", "W"), (r"H(?![AEIOUY])", ""),
          (r"(?<=[AEIOU])[WY]", ""), (r"(?<=[^AEIOU])E$", ""),
          (r"[AEIOUY]+", "A"), (r"(.)\1+", r"\1"))


HIDDEN = re.compile(r"[\w*]*\*[\w*]*")
SAID_IN_FULL = """
fuck fucks fucked fucker fuckers fucking motherfucker motherfuckers motherfucking shit shits shitty bullshit bitch bitches
cunt cunts ass asses asshole assholes damn goddamn dick dicks pussy
""".split()
SWEARS = re.compile(r"\b((?:mother|bull|horse|ape|bat|dumb|mind|cluster)?)(fuck|shit|bitch|cunt)", re.I)
STARRED = {"fuck": (1, 4), "shit": (2, 3), "bitch": (1, 2), "cunt": (1, 2)}


def starred(text):
    def hide(found):
        before, swear = found.groups()
        first, last = STARRED[swear.lower()]
        return before + swear[:first] + "*" * (last - first) + swear[last:]

    return SWEARS.sub(hide, text)


def unstarred(text):
    def fill(found):
        hidden = found.group()
        shape = re.compile(re.escape(hidden.lower()).replace(r"\*", "."))
        full = next((word for word in SAID_IN_FULL if shape.fullmatch(word)), hidden)
        return "".join(letter if letter != "*" else said for letter, said in zip(hidden, full))

    return HIDDEN.sub(fill, text)


def names_in(text):
    parts = (" ".join(part.split()).strip(" .") for part in re.split(r"[,;\n]", text or ""))
    return [part for part in parts if part]


def sound_of(text):
    sound = re.sub(r"[^A-Z]", "", letters.without_accents(text).upper())
    for pattern, heard in SOUNDS:
        sound = re.sub(pattern, heard, sound)
    return sound


def split_word(word):
    before, core, after = re.match(r"(\W*)(.*?)((?:['’]s)?\W*)$", word, re.S).groups()
    return before, core, after


def same_letters(one, other):
    return re.sub(r"\W", "", one).lower() == re.sub(r"\W", "", other).lower()


def meant(cores, name, is_ordinary):
    heard = " ".join(cores)
    if same_letters(heard, name):
        return name != name.lower() or len(cores) > len(name.split())
    return sound_of(heard) == sound_of(name) and not all(is_ordinary(c) for c in cores)


def spell_names(words, names, is_ordinary):
    spelled, i = [], 0
    while i < len(words):
        found = next(((name, size) for name in names for size in range(len(name.split()) + 1, 0, -1)
                      if i + size <= len(words) and goes_on(words[i:i + size])
                      and meant([split_word(w)[1] for w in words[i:i + size]], name, is_ordinary)), None)
        if not found:
            spelled.append(words[i])
            i += 1
            continue
        name, size = found
        parts = name.split()
        parts[0] = split_word(words[i])[0] + parts[0]
        parts[-1] += split_word(words[i + size - 1])[2]
        spelled += parts
        i += size
    return spelled


def goes_on(words):
    return not any(re.search(r"[,.!?;:]$", w) for w in words[:-1])


def tidy_capitals(words):
    tidy, starts, said = [], True, 0.0
    for word in words:
        text = word["w"]
        if starts and text[0].islower() and text[1:] == text[1:].lower():
            text = text[0].upper() + text[1:]
        elif not starts and word["t0"] - said < NEW_THOUGHT and not ALWAYS_CAPITAL.match(text):
            if text[1:] == text[1:].lower() and phrasing.plain(text) in SMALL_WORDS:
                text = text[0].lower() + text[1:]
        tidy.append(dict(word, w=text))
        starts, said = bool(phrasing.SENTENCE_END.search(text)), word["t1"]
    return tidy
