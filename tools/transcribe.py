"""Transcribe media to word-level timings with faster-whisper, fully offline.

Emits <name>.words.json:
    {"media":..., "language":..., "duration":..., "model":...,
     "words":[{"w":"so","t0":0.24,"t1":0.39}, ...]}

Word-level timings are the point: caption chunking (word / phrase / line) is done
downstream from these, so the transcriber stays dumb about presentation.

Usage:
    python transcribe.py <media> [--model large-v3] [--device cuda] [--lang en]
"""

import argparse
import json
import os
import subprocess
import sys
import time

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(PROJECT, "models")
TEMP = os.path.join(PROJECT, "temp")

os.environ.setdefault("HF_HOME", MODELS)
os.environ.setdefault("HF_HUB_CACHE", os.path.join(MODELS, "hub"))


def register_cuda_dlls():
    """Make ctranslate2 able to find cuBLAS/cuDNN, which pip ships inside the venv.

    ctranslate2.get_cuda_device_count() returns 1 WITHOUT these present -- it never
    loads cuBLAS -- so the device check passes and inference then dies with
    "Library cublas64_12.dll is not found". Availability != usability.

    On Python 3.8+ Windows, PATH is NOT searched for an extension module's
    dependent DLLs; os.add_dll_directory is the only thing that works.
    """
    if os.name != "nt":
        return []
    base = os.path.join(os.path.dirname(os.path.dirname(sys.executable)),
                        "Lib", "site-packages", "nvidia")
    added = []
    if not os.path.isdir(base):
        return added
    for sub in sorted(os.listdir(base)):
        bindir = os.path.join(base, sub, "bin")
        if not os.path.isdir(bindir):
            continue
        # Both are needed. add_dll_directory only applies when the loader uses
        # LOAD_LIBRARY_SEARCH_USER_DIRS; ctranslate2 calls LoadLibrary with a bare
        # name, which falls back to the default search order -- i.e. PATH.
        try:
            os.add_dll_directory(bindir)
        except OSError:
            pass
        os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")
        added.append(bindir)
    return added


register_cuda_dlls()


def find_ffmpeg():
    """ffmpeg is not on every machine's PATH in every shell; look where it lives.

    Set AUTOCAPTION_FFMPEG to the full path of ffmpeg.exe to skip the search.
    """
    from shutil import which
    override = os.environ.get("AUTOCAPTION_FFMPEG")
    if override and os.path.isfile(override):
        return override
    found = which("ffmpeg")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    guesses = [
        os.path.join(PROJECT, "tools", "ffmpeg", "bin", "ffmpeg.exe"),
        # Shipped alongside some Windows Python installs.
        os.path.join(local, "Programs", "Python", "Python310", "ffmpeg", "bin", "ffmpeg.exe"),
        os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
        os.path.join("C:", os.sep, "ffmpeg", "bin", "ffmpeg.exe"),
        os.path.join("C:", os.sep, "Program Files", "ffmpeg", "bin", "ffmpeg.exe"),
    ]
    for g in guesses:
        if g and os.path.isfile(g):
            return g
    raise RuntimeError(
        "ffmpeg not found. Put it on PATH, copy its bin folder into %s, or set "
        "AUTOCAPTION_FFMPEG to ffmpeg.exe." % os.path.join(PROJECT, "tools", "ffmpeg"))


# ⛔ EVERY child process started from here MUST go through run_quiet().
#
# ffmpeg and ffprobe are CONSOLE-subsystem executables. Windows allocates a
# console window for each one, and that window takes the FOREGROUND -- which
# alt-tabs the user out of Premiere mid-run, twice per Generate. Running the
# panel's Python as pythonw.exe does not help here: the console belongs to the
# grandchild, and it is allocated on its own account.
#
# CREATE_NO_WINDOW is the only thing that stops the allocation. Not
# `startupinfo`/SW_HIDE, which lets the console be created and then hides it --
# by which point the foreground has already moved.
#
# Written as a plain int passed to an explicit `creationflags=`, not as a
# **kwargs dict: subprocess accepts 0 everywhere, and the flag then reads at the
# call site instead of hiding inside a splat that no reader -- and no checker --
# can see through.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def run_quiet(cmd):
    """Run a console tool to completion, capturing both streams, showing nothing.

    The single door to the outside world for this module. Both ffmpeg call sites
    had hand-rolled the same Popen/communicate pair, which is how both of them
    came to be missing the one flag that matters -- a rule enforced at each call
    site is a rule that holds until somebody adds a call site.

    tools/check_panel_args.py asserts nothing here spawns any other way.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=_NO_WINDOW)
    out, err = proc.communicate()
    return proc.returncode, out or b"", err or b""


def has_audio_stream(media):
    """ffmpeg's failure for a silent video is 'Invalid argument', which tells the
    user nothing. Ask ffprobe first so the panel can say what is actually wrong."""
    probe = find_ffmpeg().replace("ffmpeg.EXE", "ffprobe.exe").replace("ffmpeg.exe", "ffprobe.exe")
    probe = probe.replace("ffmpeg", "ffprobe") if not os.path.isfile(probe) else probe
    if not os.path.isfile(probe):
        return True                      # cannot check; let ffmpeg try
    _rc, out, _err = run_quiet(
        [probe, "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=index", "-of", "csv=p=0", media])
    return bool(out.strip())


def extract_audio(media, out_wav):
    """16 kHz mono PCM -- what Whisper wants, so it never resamples internally."""
    decode_audio(media, [(out_wav, 16000, None)])
    return out_wav


def decode_audio(media, outputs):
    if not os.path.isfile(media):
        raise RuntimeError("File not found: %s" % media)
    if not has_audio_stream(media):
        raise RuntimeError("%s has no audio track, so there is nothing to caption."
                           % os.path.basename(media))

    cmd = [find_ffmpeg(), "-y", "-loglevel", "error", "-i", media]
    for path, rate, effect in outputs:
        cmd += ["-vn", "-ac", "1"] + (["-af", effect] if effect else [])
        cmd += ["-ar", str(rate), "-c:a", "pcm_s16le", path]
    rc, _out, err = run_quiet(cmd)
    if rc != 0:
        # The panel shows this verbatim, so surface ffmpeg's own last line rather
        # than a CalledProcessError carrying the whole command line.
        detail = err.decode("utf-8", "replace").strip().splitlines()
        why = detail[-1] if detail else "ffmpeg exited with %d" % rc
        raise RuntimeError("Could not read audio from %s: %s"
                           % (os.path.basename(media), why))
    for path, _rate, _effect in outputs:
        if not os.path.isfile(path) or os.path.getsize(path) < 1024:
            raise RuntimeError("%s has no usable audio track."
                               % os.path.basename(media))


def model_folder(name):
    folder = os.path.join(MODELS, name)
    if not os.path.isdir(folder):
        raise RuntimeError("model not downloaded: %s\n  run: python tools/fetch_model.py %s"
                           % (folder, name))
    return folder


# Whisper mirrors the style of its prompt. With no prompt this model returned the
# entire skit unpunctuated and lowercase (0 punctuation marks, 0 capitals across
# 130 words), which silently disabled sentence-boundary chunking and made the
# "sentence"/"asis" text modes meaningless. A short punctuated prompt restored
# 19 punctuation marks and 19 capitals on the same audio. Deliberately generic --
# it must not inject vocabulary into the transcript.
PUNCTUATION_PROMPT = "Hello, and welcome. Here's the thing: it really matters. Doesn't it?"


# Silero's stock settings are wrong for captioning, and wrong in the direction
# that hides the problem. MEASURED on a 44.9 s skit with known speech onsets:
#
#   min_silence_duration_ms=2000  a caption script pauses for ~0.3 s between
#                                 lines, so every gap is below the threshold and
#                                 the whole take comes back as ONE segment --
#                                 which looks like "no silence anywhere", not
#                                 like a setting that is too coarse.
#   speech_pad_ms=400             pads each segment 0.4 s outward, i.e. reports
#                                 speech starting before it does. That is the
#                                 exact error we are here to correct.
#
# At threshold 0.3 / 200 ms / no padding the segment starts land within
# **0.066 s worst case, 0.005 s mean** of onsets derived two independent ways
# (Rhubarb phoneme cues, and an RMS energy gate) -- well inside one frame.
_VAD_THRESHOLD = 0.3
_VAD_MIN_SILENCE_MS = 200


def speech_segments(wav_path):
    """(start, end) seconds for each run of real speech in a 16 kHz mono WAV.

    Used to correct caption starts: Whisper's word timestamps come from attention
    alignment, and the first word after a pause is dragged EARLY -- by a median of
    0.43 s on the measured take. The audio itself is the arbiter of when a voice
    actually begins, so ask it.

    Returns [] if the audio cannot be read or the VAD finds nothing, because
    "could not measure" must degrade to "change nothing" rather than to a guess.
    """
    try:
        import wave
        import numpy as np
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError:
        return []
    try:
        with wave.open(wav_path) as fh:
            rate = fh.getframerate()
            pcm = np.frombuffer(fh.readframes(fh.getnframes()),
                                dtype=np.int16).astype(np.float32) / 32768.0
        if fh.getnchannels() > 1:
            pcm = pcm.reshape(-1, fh.getnchannels()).mean(axis=1)
        found = get_speech_timestamps(pcm, VadOptions(
            threshold=_VAD_THRESHOLD,
            min_silence_duration_ms=_VAD_MIN_SILENCE_MS,
            speech_pad_ms=0))
    except Exception:
        return []
    return [(s["start"] / float(rate), s["end"] / float(rate)) for s in found]


def anchor_word_starts(words, segments):
    """Stop a word's timing from reaching back into the silence before it.

    THE DEFECT, MEASURED against a take whose true onsets are known to the
    millisecond. For the first word after a pause, Whisper's [t0, t1] interval
    contains almost none of the word: t0 sits at the BACK OF THE PAUSE and t1
    lands on the real onset.

        first word of each line     t0 vs truth      t1 vs truth
                                    mean -0.446      mean +0.059
                                    median -0.430    median +0.040
                                    worst -0.880     --

    So the end is the honest value and the start is the corrupted one, and the
    error is not an offset to subtract -- it is roughly the word's own
    Whisper-assigned duration, applied backwards.

    THE RULE: a word may not start before the utterance it ends inside. Clamp t0
    up to that speech segment's start. For a word in continuous speech the
    segment began earlier, so the clamp is a no-op by construction -- only
    post-pause words move, and only ever later.

    🔑 DO THIS BEFORE CHUNKING, not after. It is not merely that captions then
    start at honest times; the chunker's own `max_gap` break rule reads these
    gaps, and Whisper's earliness was collapsing real pauses below the threshold.
    On the measured take the pause before "It's more like..." is 1.02 s, but
    Whisper reported 0.14 s, so no break was made and the word "IT'S" went on
    screen 1.86 s before it was spoken, buried mid-caption. Corrected first, the
    existing 0.40 s rule breaks there on its own.

        phrase captions          worst start error   a line's first word early by
        no correction                    -0.480 s      mean 1.372 s, max 2.350 s
        clamping CAPTIONS                -0.020 s      mean 1.639 s, max 2.350 s
        clamping WORDS (this)            -0.026 s      mean 0.003 s, max 0.026 s

    Clamping captions instead was tried and is strictly worse: it fixes where a
    caption begins and does nothing about a word buried inside one.

    `segments` empty returns `words` unchanged -- "could not measure" must mean
    "change nothing", never "guess".
    """
    if not segments:
        return words

    def utterance_of(t):
        """The utterance containing `t`, or None.

        ⛔ There is deliberately NO "else use the next segment" fallback, and one
        was written here and had to be removed. Every segment in such a fallback
        starts AFTER the word's end by construction, so clamping to it and then
        capping at the word's own end collapsed the word onto that end: zero
        duration, and up to 0.9 s LATE. It fired on the ordinary case -- a
        line-final word whose end overshoots the VAD's cut, which 01_traps.md
        SS37 measures at a mean of +0.059 s -- and shipped that word as a
        one-frame flash after the speech it names.

        The rule is "a word may not start before the utterance it ENDS inside".
        A word that ends inside no utterance is one this rule has no opinion
        about, so it is left exactly as Whisper reported it.
        """
        for start, end in segments:
            if start <= t <= end:
                return start
        return None

    out, previous = [], 0.0
    for word in words:
        start = word["t0"]
        utterance = utterance_of(word["t1"])
        if utterance is not None:
            # Never past the word's own end: a word keeps its duration even where
            # the VAD and the transcript disagree about where it sits.
            start = max(start, min(utterance, word["t1"]))
        start = max(start, previous)        # order is never allowed to change
        out.append(dict(word, t0=round(start, 3)))
        previous = start
    return out


def transcribe(media, model_name="large-v3", device="cuda", lang="en",
               compute_type=None, initial_prompt=PUNCTUATION_PROMPT, wav=None):
    """Transcribe `media`, or `wav` if the caller already extracted the audio.

    Pass `wav` when the caller owns the temp directory: without it this extracts a
    SECOND copy into the project folder and leaves it there, which both doubles the
    ffmpeg work and drops a file outside the caller's cleanup.
    """
    from faster_whisper import WhisperModel

    model_dir = model_folder(model_name)

    if compute_type is None:
        # int8_float16 halves VRAM versus float16 at no meaningful accuracy cost,
        # which matters on an 8 GB card that also runs Blender.
        compute_type = "int8_float16" if device == "cuda" else "int8"

    own_wav = wav is None
    if own_wav:
        if not os.path.isdir(TEMP):
            os.makedirs(TEMP)
        wav = os.path.join(TEMP, "_transcribe_audio.wav")
        extract_audio(media, wav)

    t0 = time.time()
    model = WhisperModel(model_dir, device=device, compute_type=compute_type)
    load_s = time.time() - t0

    t1 = time.time()
    segments, info = model.transcribe(
        wav,
        language=lang,
        word_timestamps=True,
        vad_filter=True,          # drops silence so timings do not drift over gaps
        beam_size=5,
        initial_prompt=initial_prompt,
    )

    words = []
    for seg in segments:                 # generator: this is where work happens
        for w in (seg.words or []):
            token = w.word.strip()
            if token:
                words.append({"w": token, "t0": round(w.start, 3), "t1": round(w.end, 3)})
    work_s = time.time() - t1

    # Only delete what this function created; a caller-supplied wav belongs to the
    # caller's temp directory and is cleaned up there.
    if own_wav:
        try:
            os.remove(wav)
        except OSError:
            pass

    return {
        "media": media,
        "language": info.language,
        "duration": round(info.duration, 3),
        "model": model_name,
        "device": device,
        "compute_type": compute_type,
        "load_seconds": round(load_s, 2),
        "transcribe_seconds": round(work_s, 2),
        "words": words,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("media")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    result = transcribe(a.media, a.model, a.device, a.lang)
    out = a.out or os.path.join(
        TEMP, os.path.splitext(os.path.basename(a.media))[0] + ".words.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)

    print("%d words, %.1fs audio" % (len(result["words"]), result["duration"]))
    print("load %.2fs, transcribe %.2fs  (%.2fx realtime)"
          % (result["load_seconds"], result["transcribe_seconds"],
             result["duration"] / max(result["transcribe_seconds"], 1e-6)))
    print("-> %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
