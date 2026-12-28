import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import chunk as chunker              # noqa: E402
import letters                       # noqa: E402
import listen                        # noqa: E402
import phrasing                      # noqa: E402
import sound                         # noqa: E402
import transcribe                    # noqa: E402
import voting                        # noqa: E402
import word_times                    # noqa: E402
import wording                       # noqa: E402

results = []


def ok(good, what, detail=""):
    results.append(bool(good))
    print("%-5s %s%s" % ("ok" if good else "FAIL", what, "" if good else ": %s" % (detail,)))


def odds_of(*said):
    odds = np.full((max(last for _, _, last in said) + 12, 32), -9.0)
    odds[:, letters.NOTHING] = -0.01
    for word, first, last in said:
        for letter, frame in zip(word, np.linspace(first, last, len(word)).round().astype(int)):
            odds[frame], odds[frame, letters.CODES[letter]] = -9.0, -0.01
        odds[last + 2], odds[last + 2, letters.SPACE] = -9.0, -0.01
    return odds


def evenly(text):
    return odds_of(*[(word.upper(), 5 + 20 * k, 17 + 20 * k) for k, word in enumerate(text.split()) if word != "-"])


def spoken(word):
    return [" ".join(reading) for reading in letters.sounds_like(word)]


def check_spoken_forms():
    for word, said in (("50%", "FIFTY PERCENT"), ("$20", "TWENTY DOLLARS"), ("2026", "TWENTY TWENTY SIX"), ("3rd", "THIRD"),
                       ("1,500", "ONE THOUSAND FIVE HUNDRED"), ("A.I.", "AY EYE"), ("GPU", "JEE PEE YOU"), ("café", "CAFE"),
                       ("e-mail", "E MAIL"), ("don’t", "DON'T"), ("2.5", "TWO POINT FIVE")):
        ok(said in spoken(word), "%s is said as %s" % (ascii(word), said.lower()), spoken(word))
    ok(spoken("...") == [""], "a word without letters says nothing", spoken("..."))


def check_alignment():
    odds = odds_of(("ALL", 10, 20), ("GOOD", 30, 48), ("TEN", 60, 70))
    found = [tuple(round(t, 2) for t in span) for span in letters.spans(odds, ["All", "good,", "10"])]
    ok(found == [(0.2, 0.42), (0.6, 0.98), (1.2, 1.42)], "each word is timed where its letters are heard", found)
    ok(letters.spans(odds[:6], ["All", "good"]) == [None, None], "too little sound for the words gives no times")
    ok(letters.spans(odds, ["All", "字", "ten"])[1] is None, "a word in another script gets no time of its own")


def check_votes():
    odds = odds_of(("WHERE", 5, 25), ("IS", 32, 38), ("THE", 45, 55), ("BEAR", 62, 80))
    readings = ["Where is the bare?", "Where is the bear?", "Where is it the bear?", "where is the bear"]
    said = voting.settle([voting.words_of(r) for r in readings], [1, 1, 1, 1.5], odds)
    ok(said == ["Where", "is", "the", "bear?"], "the hearings vote on every doubtful word", said)
    readings = ["Where is the beer?", "Where is the bear?", "Where is the beer?", "where is the bear"]
    said = voting.settle([voting.words_of(r) for r in readings], [1, 1, 1, 1], odds)
    ok(said[-1] == "bear?", "at an even vote the letters in the sound decide", said)
    quiet = odds_of(("WHERE", 5, 25), ("IS", 32, 38))
    readings = ["Where is thank you", "Where is", "Where is", "where is"]
    said = voting.settle([voting.words_of(r) for r in readings], [1, 1, 1, 1.5], quiet)
    ok(said == ["Where", "is"], "words only one hearing made up are dropped", said)
    line = "We saw them at the old mill. What is that? Then we ran home again"
    misheard = "we saw them at the old mill what is at then we ran home again"
    said = voting.settle([voting.words_of(r) for r in (line, "What is that?", line, misheard)], [1, 1, 1, 1.5], evenly(misheard))
    ok(" ".join(said) == line, "a hearing that skipped a line leaves the rest of that line to the others", said)
    readings = ["We hid it in the cellar. Okay", "Okay", "Okay", "we hid it in the seller okay"]
    said = voting.settle([voting.words_of(r) for r in readings], [1, 1, 1, 1.5], evenly("we hid it in the - okay"))
    ok(len(said) == 7, "nor do two of them silence the line's last word", said)
    readings = ["Okay, I'm gonna go", "OK I'm going to go", "okay I'm gonna go", "ok i'm going to go"]
    said = voting.settle([voting.words_of(r) for r in readings], [1, 1, 1, 1.5], odds_of(("OKAY", 5, 20)))
    ok(said[0] == "Okay," and len(said) == 4, "spellings of the same sound are one vote, the first one's writing stays", said)


def check_wording():
    names = wording.names_in(" Zoltan,  Mira Voss;Kestrel\nBrand-X, ")
    ok(names == ["Zoltan", "Mira Voss", "Kestrel", "Brand-X"], "the names field splits on commas, semicolons and lines", names)

    def is_ordinary(word):
        return word.lower() in ("meera", "boss", "the", "is", "here", "kestrel", "salt", "ann")

    for heard, wanted in (("Zoltahn is here", "Zoltan is here"), ("zoltan's here", "Zoltan's here"),
                          ("Zoltán!", "Zoltan!"), ("Meera Vos, is here", "Mira Voss, is here"),
                          ("the kestrel is here", "the Kestrel is here"), ("Meera is here", "Meera is here"),
                          ("Zol. Tan", "Zol. Tan"), ("salt, Ann", "salt, Ann")):
        got = " ".join(wording.spell_names(heard.split(), names, is_ordinary))
        ok(got == wanted, "names: %s -> %s" % (ascii(heard), ascii(wanted)), got)

    words = [{"w": w, "t0": k * 0.3, "t1": k * 0.3 + 0.25} for k, w in
             enumerate("hmm, How is it? fine. And I'm The best iPhone user".split())]
    got = " ".join(w["w"] for w in wording.tidy_capitals(words))
    ok(got == "Hmm, how is it? Fine. And I'm the best iPhone user", "capitals follow the sentences", got)

    for heard, wanted in (("that f***ing thing", "that fucking thing"), ("F**k!", "Fuck!"), ("bullsh*t,", "bullshit,"),
                          ("a** b****", "ass bitch"), ("5 * 3 = 15", "5 * 3 = 15"), ("n****", "n****")):
        ok(wording.unstarred(heard) == wanted, "stars the speech model wrote: %s -> %s" % (heard, wanted), wording.unstarred(heard))

    for heard, wanted in (("fucking", "f***ing"), ("Bullshit!", "Bullsh*t!"), ("shiitake", "shiitake"),
                          ("motherfucker", "motherf***er"), ("Scunthorpe", "Scunthorpe"), ("bitches", "b*tches")):
        ok(wording.starred(heard) == wanted, "stars: %s" % wanted, wording.starred(heard))


def check_times():
    levels = np.full(400, -70.0)
    levels[100:160] = -20.0
    levels[180:240] = -20.0
    chances = np.zeros(int(400 * sound.HOP / sound.CHANCE_FRAME) + 1)
    background = word_times.Background(levels, chances)
    odds = odds_of(("GO", 28, 34), ("ON", 48, 54))
    got = word_times.time_words(["Go", "on"], odds, 0.0, (0.3, 1.4), levels, background)
    ok([(w["t0"], w["t1"]) for w in got] == [(0.5, 0.8), (0.9, 1.2)], "a word reaches to where its sound begins and ends", got)
    got = word_times.time_words(["Go", "字", "on"], odds, 0.0, (0.3, 1.4), levels, background)
    ok(got[0]["t1"] <= got[1]["t0"] <= got[1]["t1"] <= got[2]["t0"], "a word without a time of its own sits between its neighbours", got)
    mixed = word_times.in_order([{"w": "b", "t0": 1.0, "t1": 1.5}, {"w": "a", "t0": 0.4, "t1": 1.2}])
    ok([w["w"] for w in mixed] == ["a", "b"] and mixed[0]["t1"] == 1.0, "words come in order and never overlap", mixed)


def recording(*loud, seconds=12.0, background=-90.0):
    levels = np.full(int(seconds / sound.HOP), background)
    for start, end, level in loud:
        levels[int(start / sound.HOP):int(end / sound.HOP)] = level
    return levels


def check_shouts():
    talk, shout, thump = (1.0, 3.0, -17.0), (5.0, 5.3, -15.0), (8.0, 8.3, -20.0)
    found = sound.shouts(recording(talk, shout, thump), [(1.0, 3.0)])
    ok([(round(a, 2), round(b, 2)) for a, b in found] == [(5.0, 5.3), (8.0, 8.3)],
       "a short loud sound that the voice detection missed is found", found)
    for what, levels in (("a click", recording(talk, (5.0, 5.05, -15.0))), ("a soft breath", recording(talk, (5.0, 5.4, -45.0))),
                         ("a shout in a full mix", recording(talk, shout, background=-30.0)), ("silence", recording())):
        found = sound.shouts(levels, [(1.0, 3.0)])
        ok(found == [], "%s is not taken for a word" % what, found)
    near = sound.shouts(recording(talk, (3.1, 3.24, -15.0)), [(1.0, 3.0)])
    ok(near == [], "what is already heard with its neighbour is not heard twice", near)

    chances = np.zeros(int(12.0 / sound.CHANCE_FRAME) + 1)
    chances[int(1.0 / sound.CHANCE_FRAME):int(3.0 / sound.CHANCE_FRAME)] = 0.9
    heard = sound.Sound(np.zeros(12 * sound.RATE, np.float32), np.zeros(15 * sound.RATE, np.float32), recording(talk, shout, thump))
    texts, context = ["Hello there", "Stop!", "Thanks for watching."], []
    ear = mock.Mock(is_ordinary=lambda w: True, names_that_fit=list, hint_of=lambda names: [], write_down=lambda *a: texts)
    ear.hints_with_context = lambda hint, around: context.extend(around)
    listener = listen.Listener.__new__(listen.Listener)
    listener.names, listener.whisper, listener.pool = [], ear, ThreadPoolExecutor(2)
    listener.second_opinion = lambda sounds: ["hello there", "stop", ""]
    listener.letter_odds = lambda sounds: [odds_of(("HELLO", 40, 60), ("THERE", 90, 110)), odds_of(("STOP", 38, 50)),
                                             odds_of(("THANKS", 30, 36), ("FOR", 40, 43), ("WATCHING", 47, 56))]
    with mock.patch.object(sound, "extract", return_value=heard), mock.patch.object(sound, "speech_chances", return_value=chances):
        words, _ = listener.listen("a.wav", ".", lambda share, text: None)
    ok([w["w"] for w in words] == ["Hello", "there", "Stop!"] and abs(words[2]["t0"] - 5.0) < 0.03,
       "a shout counts when both speech models hear the same word, a thump does not", words)
    ok(context == ["Hello there", "", ""], "neither of them is used as context for the other lines", context)


def words_from(text, step=0.3, length=0.28, pauses=()):
    words, at = [], 0.0
    for k, w in enumerate(text.split()):
        words.append({"w": w, "t0": round(at, 3), "t1": round(at + length, 3)})
        at += step + (0.8 if k in pauses else 0)
    return words


def captions(text, mode, **more):
    return [c["text"] for c in chunker.chunk_words(words_from(text, **more.pop("timing", {})), mode=mode, case="asis", **more)]


def check_grouping():
    for mode, text, wanted in (
            ("long", "I was looking for the keys and then I found them in the car.",
             ["I was looking", "for the keys", "and then I found them", "in the car"]),
            ("long", "She dropped the cup so Marta is cleaning up.", ["She dropped the cup", "so Marta is cleaning up"]),
            ("long", "Why are you so quiet while everyone is talking?", ["Why are you so quiet", "while everyone is talking?"]),
            ("phrase", "We are going to use a new kind of engine.", ["We are going", "to use a new", "kind of engine"]),
            ("word", "No way.", ["No", "way"])):
        got = captions(text, mode)
        ok(got == wanted, "%s: %s" % (mode, " / ".join(wanted)), " / ".join(got))
    got = captions("That is what I said yes it is", "long", timing={"pauses": (4,)})
    ok(got == ["That is what I said", "yes it is"], "a pause always breaks", got)
    text = "Then the big Silver Harbour Bridge fell down"
    apart = [c.split()[-1] for c in captions(text, "phrase", names=["Silver Harbour Bridge"])]
    ok(not {"Silver", "Harbour"} & set(apart), "a name of several words stays together", apart)
    long_text = " ".join("one two three four five six seven eight nine ten eleven twelve".split() * 4)
    for mode, cfg in sorted(chunker.PRESETS.items()):
        made = chunker.chunk_words(words_from(long_text), mode=mode, case="asis")
        limits = cfg["limits"]
        ok(all(c["n"] <= limits.most_words and (c["n"] == 1 or len(c["text"]) <= cfg["max_chars"]) for c in made)
           and " ".join(c["text"] for c in made) == long_text, "%s: no caption is over its limits, no word is lost" % mode)
        ok(all(a["t1"] <= b["t0"] for a, b in zip(made, made[1:])), "%s: captions never overlap" % mode)
    made = chunker.chunk_words(words_from("Stop it. Now go.", pauses=(1,)), mode="phrase", case="upper")
    ok([c["text"] for c in made] == ["STOP IT", "NOW GO"] and made[0]["t1"] == round(made[0]["said"] + phrasing.LINGER, 3),
       "before a silence a caption lingers a moment, then goes", made)
    made = chunker.chunk_words(words_from("what the fuck is this"), mode="long", case="upper", stars=True)
    ok(made[0]["text"] == "WHAT THE F*** IS THIS", "stars are part of the text that is measured and shown", made[0]["text"])


def check_ffmpeg():
    with tempfile.TemporaryDirectory() as home:
        own = os.path.join(home, "tools", "ffmpeg", "bin", "ffmpeg.exe")
        os.makedirs(os.path.dirname(own))
        open(own, "wb").close()
        with mock.patch.object(transcribe, "PROJECT", home), mock.patch("shutil.which", return_value=None), \
                mock.patch.dict(os.environ, AUTOCAPTION_FFMPEG=""):
            found = transcribe.find_ffmpeg()
    ok(found == own, "ffmpeg in the add-on's own folder is found without any setting", found)


def main():
    check_ffmpeg()
    check_spoken_forms()
    check_alignment()
    check_votes()
    check_wording()
    check_times()
    check_shouts()
    check_grouping()
    print("\n%d passed, %d failed" % (sum(results), len(results) - sum(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
