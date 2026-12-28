import zlib

import numpy as np

import transcribe as tr

CASUAL_SPEECH = "Okay, so here we go. Yeah, I know. What the hell, man? It's 50%, I'm telling you."
CONTEXT_ROOM, NAMES_ROOM = 100, 90
LINES_BEFORE, LINES_AFTER = 12, 8

FRAMES, LONGEST_ANSWER = 3000, 448
LOOPS_ABOVE = 2.4

SETTINGS = ((12500, "float16", 16), (8000, "float16", 8), (6200, "float16", 4), (4600, "int8_float16", 4),
            (0, "int8_float16", 2))


def free_graphics_memory():
    try:
        code, out, _ = tr.run_quiet(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"])
        return int(out.split()[0]) if code == 0 else 0
    except (OSError, IndexError, ValueError):
        return 0


def settings_for(free):
    return next((compute, batch) for needed, compute, batch in SETTINGS if free >= needed)


def loops(text):
    raw = text.encode("utf-8")
    return len(raw) > LOOPS_ABOVE * len(zlib.compress(raw))


class WhisperEar(object):
    def __init__(self, model_name, language="en"):
        from faster_whisper import WhisperModel
        from faster_whisper.tokenizer import Tokenizer
        from faster_whisper.transcribe import get_suppressed_tokens
        compute, self.batch = settings_for(free_graphics_memory())
        self.model = WhisperModel(tr.model_folder(model_name), device="cuda", compute_type=compute)
        self.tokenizer = Tokenizer(self.model.hf_tokenizer, True, task="transcribe", language=language)
        self.never = get_suppressed_tokens(self.tokenizer, [-1])

    def tokens(self, text):
        return self.tokenizer.encode(" " + text) if text else []

    def is_ordinary(self, word):
        return len(self.tokens(word.lower())) == 1

    def in_batches(self, run, items):
        done = []
        while len(done) < len(items):
            part = items[len(done):len(done) + self.batch]
            try:
                done += run(part)
            except RuntimeError as problem:
                if "out of memory" not in str(problem):
                    raise
                if self.batch == 1:
                    raise RuntimeError("The graphics card has no memory left for the speech model. Close a program "
                                       "that uses the graphics card and try again.")
                self.batch //= 2
        return done

    def listen_to(self, sounds):
        import ctranslate2
        from faster_whisper.audio import pad_or_trim

        def run(part):
            seen = np.stack([pad_or_trim(self.model.feature_extractor(s), FRAMES) for s in part])
            heard = self.model.model.encode(ctranslate2.StorageView.from_array(np.ascontiguousarray(seen)), to_cpu=True)
            return list(np.array(heard))

        return self.in_batches(run, sounds)

    def write_down(self, heard, hints):
        import ctranslate2

        def run(part):
            batch = ctranslate2.StorageView.from_array(np.stack([h for h, _ in part]))
            prompts = [self.model.get_prompt(self.tokenizer, hint, without_timestamps=True) for _, hint in part]
            answers = self.model.model.generate(batch, prompts, beam_size=5, max_length=LONGEST_ANSWER,
                                                suppress_blank=True, suppress_tokens=self.never)
            return [self.tokenizer.decode([t for t in a.sequences_ids[0] if t < self.tokenizer.eot]).strip()
                    for a in answers]

        return [None if loops(text) else text for text in self.in_batches(run, list(zip(heard, hints)))]

    def names_that_fit(self, names):
        kept = []
        for name in names:
            if len(self.tokens(", ".join(kept + [name]))) > NAMES_ROOM:
                break
            kept.append(name)
        return kept

    def hint_of(self, names):
        return self.tokens(CASUAL_SPEECH) + self.tokens(", ".join(names) + "." if names else "")

    def hints_with_context(self, hint, texts):
        texts = [t or "" for t in texts]
        hints = []
        for i in range(len(texts)):
            before = self.tokens(" ".join(texts[max(0, i - LINES_BEFORE):i]).strip())[-CONTEXT_ROOM:]
            filler = self.tokens(" ".join(texts[i + 1:i + 1 + LINES_AFTER]).strip()) + hint * CONTEXT_ROOM
            hints.append(filler[:CONTEXT_ROOM - len(before)] + hint + before)
        return hints
