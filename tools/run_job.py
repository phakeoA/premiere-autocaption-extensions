"""One entry point the panel calls: media in, a placeable caption overlay out.

Emits JSON lines on stdout so the panel can show progress without parsing prose:
    {"stage":"audio","pct":5,"msg":"Extracting audio"}
    {"stage":"done","overlay":"...","srt":"...","count":38}
    {"stage":"error","msg":"..."}

Temp discipline (the rule is no mess left behind):
  - Everything transient lives in --workdir, which the PANEL deletes after placing.
    The overlay .mov must outlive this process long enough for Premiere to import
    it, so it cannot be deleted here.
  - Intermediates (audio, caption PNGs, concat list) are deleted as soon as the
    step that needed them is done.
  - The .srt is the one deliverable and is written outside workdir, beside the video.
"""

import argparse
import json
import os
import shutil
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import chunk as chunker            # noqa: E402
import list_fonts                  # noqa: E402
import make_mogrt                  # noqa: E402
import render_captions as rc       # noqa: E402
import transcribe as tr            # noqa: E402


def emit(**kw):
    sys.stdout.write(json.dumps(kw) + "\n")
    sys.stdout.flush()


def discard(path):
    """Delete a temp file the moment it stops being needed, never at the end."""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def resolve_font(name):
    """Family name -> font file. PIL cannot resolve a family name itself."""
    if not name:
        return None
    return list_fonts.families().get(name)


def build(media, mode, case, fps, workdir, srt_path, model, lang,
          font_name, template, width, height, duration):
    if not os.path.isdir(workdir):
        os.makedirs(workdir)

    emit(stage="audio", pct=5, msg="Extracting audio")
    wav = os.path.join(workdir, "audio.wav")
    tr.extract_audio(media, wav)

    emit(stage="transcribe", pct=15, msg="Loading model")
    # Reuse the wav already extracted; otherwise transcribe() extracts a second
    # copy into the project folder and leaves it behind.
    result = tr.transcribe(media, model_name=model, device="cuda", lang=lang,
                           wav=wav)
    discard(wav)
    if not result["words"]:
        raise RuntimeError("no speech found in the audio")

    emit(stage="chunk", pct=70,
         msg="%d words in %.0fs" % (len(result["words"]), result["duration"]))
    chunks = chunker.chunk_words(result["words"], mode=mode, case=case)
    if not chunks:
        raise RuntimeError("transcript produced no caption chunks")

    # The .srt is the deliverable, so it is written before the fragile part.
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(chunker.to_srt(chunks))
    emit(stage="srt", pct=75, msg="Wrote %s" % os.path.basename(srt_path))

    # One template PER CAPTION now, because the text is baked into it rather than
    # written afterwards -- setValue() on Source Text renders the graphic blank.
    # Deduping by duration is no longer possible; the temp files are wiped anyway.
    emit(stage="templates", pct=80, msg="Preparing %d captions" % len(chunks))
    items = []
    for i, c in enumerate(chunks):
        seconds = max(c["t1"] - c["t0"], 1.0 / fps)
        out = os.path.join(workdir, "cap_%03d.mogrt" % i)
        make_mogrt.set_duration(template, seconds, out, fps,
                                strip=False, font=font_name, text=c["text"])
        items.append({"text": c["text"], "t0": c["t0"], "mogrt": out})

    manifest = os.path.join(workdir, "manifest.json")
    with open(manifest, "w", encoding="utf-8") as f:
        json.dump({"fps": fps, "items": items}, f, ensure_ascii=False)

    emit(stage="done", pct=100, manifest=manifest, srt=srt_path,
         count=len(items), templates=len(items),
         seconds=round(result["transcribe_seconds"], 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--media", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--srt", required=True)
    ap.add_argument("--mode", default="phrase")
    ap.add_argument("--case", default="upper")
    ap.add_argument("--fps", type=float, default=29.97002997)
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--font", default=None)
    ap.add_argument("--template", required=True)
    # Percent of frame height, not pixels: one setting then reads the same at
    # every resolution instead of being tuned per sequence.
    ap.add_argument("--size-pct", type=float, default=5.0, dest="size_pct")
    ap.add_argument("--y", type=float, default=0.78)
    ap.add_argument("--width", type=int, default=1080)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--duration", type=float, default=0.0)
    a = ap.parse_args()

    try:
        build(a.media, a.mode, a.case, a.fps, a.workdir, a.srt, a.model, a.lang,
              a.font, a.template, a.width, a.height, a.duration)
        return 0
    except Exception as exc:
        emit(stage="error", msg=str(exc), detail=traceback.format_exc()[-800:])
        # The run failed, so nothing here is wanted; the panel restores the
        # timeline and this leaves no half-built overlay behind either.
        shutil.rmtree(a.workdir, ignore_errors=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
