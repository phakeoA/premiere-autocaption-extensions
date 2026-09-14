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
        "ffmpeg not found. Put it on PATH, or set AUTOCAPTION_FFMPEG to ffmpeg.exe.")


def has_audio_stream(media):
    """ffmpeg's failure for a silent video is 'Invalid argument', which tells the
    user nothing. Ask ffprobe first so the panel can say what is actually wrong."""
    probe = find_ffmpeg().replace("ffmpeg.EXE", "ffprobe.exe").replace("ffmpeg.exe", "ffprobe.exe")
    probe = probe.replace("ffmpeg", "ffprobe") if not os.path.isfile(probe) else probe
    if not os.path.isfile(probe):
        return True                      # cannot check; let ffmpeg try
    proc = subprocess.Popen(
        [probe, "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=index", "-of", "csv=p=0", media],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, _err = proc.communicate()
    return bool((out or b"").strip())


def extract_audio(media, out_wav):
    """16 kHz mono PCM -- what Whisper wants, so it never resamples internally."""
    if not os.path.isfile(media):
        raise RuntimeError("File not found: %s" % media)
    if not has_audio_stream(media):
        raise RuntimeError("%s has no audio track, so there is nothing to caption."
                           % os.path.basename(media))

    cmd = [
        find_ffmpeg(), "-y", "-loglevel", "error",
        "-i", media,
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        out_wav,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _out, err = proc.communicate()
    if proc.returncode != 0:
        # The panel shows this verbatim, so surface ffmpeg's own last line rather
        # than a CalledProcessError carrying the whole command line.
        detail = (err or b"").decode("utf-8", "replace").strip().splitlines()
        why = detail[-1] if detail else "ffmpeg exited with %d" % proc.returncode
        raise RuntimeError("Could not read audio from %s: %s"
                           % (os.path.basename(media), why))
    if not os.path.isfile(out_wav) or os.path.getsize(out_wav) < 1024:
        raise RuntimeError("%s has no usable audio track."
                           % os.path.basename(media))
    return out_wav


# Whisper mirrors the style of its prompt. With no prompt this model returned the
# entire skit unpunctuated and lowercase (0 punctuation marks, 0 capitals across
# 130 words), which silently disabled sentence-boundary chunking and made the
# "sentence"/"asis" text modes meaningless. A short punctuated prompt restored
# 19 punctuation marks and 19 capitals on the same audio. Deliberately generic --
# it must not inject vocabulary into the transcript.
PUNCTUATION_PROMPT = "Hello, and welcome. Here's the thing: it really matters. Doesn't it?"


def transcribe(media, model_name="large-v3", device="cuda", lang="en",
               compute_type=None, initial_prompt=PUNCTUATION_PROMPT, wav=None):
    """Transcribe `media`, or `wav` if the caller already extracted the audio.

    Pass `wav` when the caller owns the temp directory: without it this extracts a
    SECOND copy into the project folder and leaves it there, which both doubles the
    ffmpeg work and drops a file outside the caller's cleanup.
    """
    from faster_whisper import WhisperModel

    model_dir = os.path.join(MODELS, model_name)
    if not os.path.isdir(model_dir):
        raise RuntimeError("model not downloaded: %s\n  run: python tools/fetch_model.py %s"
                           % (model_dir, model_name))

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
