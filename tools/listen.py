import os
from concurrent.futures import ThreadPoolExecutor

import letters
import second_ear
import sound as snd
import voting
import whisper_ear
import word_times
import wording

LANGUAGE = "en"
SECOND_EAR_VOTE = 1.5


def missing(language):
    if language != LANGUAGE:
        return "Only English gets the careful listening; this run uses the simple one"
    if not (letters.available() and second_ear.available()):
        return ("Two speech models are missing, so words and timing will be less exact. "
                "To add them run: python tools/fetch_model.py extras")
    return None


def threads_each():
    return max(2, min(8, (os.cpu_count() or 4) // 4))


def whisper_passes(ear, names, sounds, slow_sounds, sure, tell):
    kept = ear.names_that_fit(names)
    if len(kept) < len(names):
        tell(0.05, "Only the first %d names fit, the rest were left out" % len(kept))
    hint = ear.hint_of(kept)
    tell(0.2, "Listening, slowed down")
    slow = ear.write_down(ear.listen_to(slow_sounds), [hint if kept else []] * len(sounds))
    tell(0.35, "Listening at normal speed")
    heard = ear.listen_to(sounds)
    alone = ear.write_down(heard, [hint] * len(sounds))
    tell(0.55, "Listening again with the lines around it")
    trusted = [text if is_sure else "" for text, is_sure in zip(alone, sure)]
    around = ear.write_down(heard, ear.hints_with_context(hint, trusted))
    return around, alone, slow


def words_heard(around, alone, slow, second, odds):
    votes = [(text, 1.0) for text in (around, alone, slow) if text is not None] + [(second, SECOND_EAR_VOTE)]
    return voting.settle([voting.words_of(wording.unstarred(text)) for text, _ in votes], [weight for _, weight in votes], odds)


class Listener(object):
    def __init__(self, model, names):
        self.names = names
        self.pool = ThreadPoolExecutor(2)
        self.second_ear = self.pool.submit(second_ear.SecondEar, threads_each())
        self.letter_ear = self.pool.submit(letters.LetterEar, threads_each())
        self.whisper = whisper_ear.WhisperEar(model)

    def second_opinion(self, sounds):
        ear = self.second_ear.result()
        return [ear.hear(s) for s in sounds]

    def letter_odds(self, sounds):
        ear = self.letter_ear.result()
        return [ear.odds(s) for s in sounds]

    def listen(self, media, workdir, tell):
        heard = snd.extract(media, workdir)
        chances = snd.speech_chances(heard.samples)
        spoken = snd.speech_spans(chances)
        stretches = snd.stretches(chances, spoken + snd.shouts(heard.levels, spoken))
        if not stretches:
            return [], heard.seconds
        pieces = snd.pieces(heard.samples, stretches)
        sounds = [s for _, s in pieces]
        slow_sounds = [s for _, s in snd.pieces(heard.slow, stretches, snd.SLOW_SPEED)]
        sure = [snd.overlaps(stretch, spoken) for stretch in stretches]
        second = self.pool.submit(self.second_opinion, sounds)
        odds = self.pool.submit(self.letter_odds, sounds)
        passes = whisper_passes(self.whisper, self.names, sounds, slow_sounds, sure, tell)
        tell(0.7, "Listening with a second speech model")
        second, odds = second.result(), odds.result()
        tell(0.95, "Comparing what was heard")
        background = word_times.Background(heard.levels, chances)
        words = []
        for i, stretch in enumerate(stretches):
            said = words_heard(passes[0][i], passes[1][i], passes[2][i], second[i], odds[i])
            if not sure[i] and not voting.sound_alike(said, voting.words_of(second[i])):
                continue
            said = wording.spell_names(said, self.names, self.whisper.is_ordinary)
            words += word_times.time_words(said, odds[i], pieces[i][0], stretch, heard.levels, background)
        return wording.tidy_capitals(word_times.in_order(words)), heard.seconds
