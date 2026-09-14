"""Draw captions directly, as a transparent overlay Premiere imports as one clip.

This replaces the .mogrt path entirely. That path needed thirteen steps -- unzip a
template, rewrite its duration across six locales, compensate Premiere's
frame-flooring, patch a font into definition.json, strip 25 of 27 files, re-zip,
importMGT, walk components for AE.ADBE Text, walk 21 properties for Source Text,
setValue, walk components again for Vector Motion, set Position, set Scale -- and
the captions still never appeared.

Here there are three: render, encode, import.

The other reason: the same function draws the preview and the real thing, so the
preview cannot lie about where the caption will land. A preview of a DIFFERENT
renderer is a guess with a picture attached.
"""

import argparse
import json
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from transcribe import find_ffmpeg  # noqa: E402

# Stroke scales with the text: a fixed outline looks heavy on small captions and
# disappears on large ones.
STROKE_RATIO = 0.085
LINE_SPACING = 1.12
MAX_TEXT_WIDTH = 0.88      # of frame width, before wrapping
# ...but also capped relative to HEIGHT. On a 21:9 frame, 88% of width is 2253 px
# of unbroken caption, which is a long way for the eye to travel. Real subtitle
# specs limit line length for the same reason. Portrait is unaffected, since
# 1.2 x height already exceeds its width.
MAX_TEXT_WIDTH_OF_HEIGHT = 1.2
MAX_LINES = 3


def text_box_width(width, height):
    return int(min(width * MAX_TEXT_WIDTH, height * MAX_TEXT_WIDTH_OF_HEIGHT))


def load_font(font_path, size_px):
    if font_path and os.path.isfile(font_path):
        return ImageFont.truetype(font_path, size_px)
    return ImageFont.load_default()


def _text_width(draw, text, font):
    return draw.textbbox((0, 0), text, font=font)[2]


def wrap(draw, text, font, max_px):
    """Greedy wrap. Captions are short, so nothing cleverer earns its keep."""
    words = text.split()
    if not words:
        return []
    lines, cur = [], words[0]
    for w in words[1:]:
        trial = cur + " " + w
        if _text_width(draw, trial, font) <= max_px:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines[:MAX_LINES]


def render_frame(text, font_path, size_px, y_frac, width, height,
                 fill=(255, 255, 255, 255), stroke=(0, 0, 0, 255)):
    """One RGBA frame with the caption drawn on transparency.

    y_frac is the vertical CENTRE of the caption block, as a fraction of frame
    height, so moving the slider moves the block's middle predictably whether it
    wrapped to one line or three.
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if not text:
        return img

    draw = ImageDraw.Draw(img)
    font = load_font(font_path, size_px)
    stroke_w = max(1, int(round(size_px * STROKE_RATIO)))

    lines = wrap(draw, text, font, text_box_width(width, height))
    line_h = int(size_px * LINE_SPACING)
    block_h = line_h * len(lines)
    top = int(height * y_frac) - block_h // 2

    for i, line in enumerate(lines):
        w = _text_width(draw, line, font)
        draw.text(((width - w) // 2, top + i * line_h), line, font=font,
                  fill=fill, stroke_width=stroke_w, stroke_fill=stroke)
    return img


def size_px_for(size_pct, height):
    """Caption size as a percentage of FRAME HEIGHT, not absolute pixels.

    A 96 px caption is right on 1080x1920, enormous on 640x480 and invisible on
    4K. Percent-of-height means one setting reads the same at every resolution;
    5% is 96 px at 1920 tall, which is where the px default came from.
    """
    return max(8, int(round(height * size_pct / 100.0)))


def render_preview(text, font_path, size_pct, y_frac, width, height, out_png,
                   fit_w=260, fit_h=420):
    """Preview: the real caption, composited over a neutral frame with guides.

    Fits INSIDE a box rather than scaling to a fixed height. Scaling to a fixed
    height made a 16:9 preview 747 px wide, which overflowed a 310 px panel, and
    an ultrawide worse. Aspect ratio is preserved, so portrait fills the height
    and landscape fills the width.
    """
    cap = render_frame(text, font_path, size_px_for(size_pct, height),
                       y_frac, width, height)

    bg = Image.new("RGBA", (width, height), (58, 58, 58, 255))
    g = ImageDraw.Draw(bg)
    # Guides scale with the frame, so they read the same on 480p and 4K.
    edge = max(1, int(round(min(width, height) / 300.0)))
    m = int(min(width, height) * 0.05)
    g.rectangle([m, m, width - m, height - m], outline=(90, 90, 90, 255), width=edge)
    g.line([(width // 2, 0), (width // 2, height)], fill=(74, 74, 74, 255), width=edge)

    out = Image.alpha_composite(bg, cap)

    ratio = min(fit_w / float(width), fit_h / float(height))
    w = max(1, int(round(width * ratio)))
    h = max(1, int(round(height * ratio)))
    out = out.resize((w, h), Image.LANCZOS)

    out.convert("RGB").save(out_png, "PNG")
    return w, h


def render_overlay(chunks, font_path, size_pct, y_frac, width, height, fps,
                   workdir, out_mov, total_seconds=None):
    """Encode the caption track as one QuickTime Animation clip with real alpha.

    One PNG per caption plus one shared transparent PNG for the gaps, stitched by
    ffmpeg's concat demuxer. Rendering every frame would mean ~1350 images for a
    45 s skit to show ~38 distinct pictures.

    qtrle, not ProRes 4444: it is lossless, carries a real alpha channel, RLE
    crushes mostly-transparent frames to almost nothing, and Premiere 2020 reads
    it natively on Windows.
    """
    frames_dir = os.path.join(workdir, "frames")
    if not os.path.isdir(frames_dir):
        os.makedirs(frames_dir)

    px = size_px_for(size_pct, height)
    blank = os.path.join(frames_dir, "blank.png")
    Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(blank)

    if total_seconds is None:
        total_seconds = max(c["t1"] for c in chunks)

    # Walk the timeline, emitting a gap before each caption where one exists.
    segments, cursor = [], 0.0
    for i, c in enumerate(sorted(chunks, key=lambda x: x["t0"])):
        if c["t0"] > cursor + 1e-6:
            segments.append((blank, c["t0"] - cursor))
        png = os.path.join(frames_dir, "cap_%04d.png" % i)
        render_frame(c["text"], font_path, px, y_frac, width, height).save(png)
        segments.append((png, max(c["t1"] - c["t0"], 1.0 / fps)))
        cursor = c["t1"]
    if total_seconds > cursor + 1e-6:
        segments.append((blank, total_seconds - cursor))

    listing = os.path.join(workdir, "concat.txt")
    with open(listing, "w", encoding="utf-8") as f:
        for path, dur in segments:
            f.write("file '%s'\n" % path.replace("\\", "/"))
            f.write("duration %.6f\n" % dur)
        # The concat demuxer ignores the final entry's duration unless the last
        # file is repeated, which silently truncates the clip by one segment.
        f.write("file '%s'\n" % segments[-1][0].replace("\\", "/"))

    cmd = [
        find_ffmpeg(), "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", listing,
        # The fps FILTER, not "-r". Measured on a 6.00 s / 180-frame target:
        #   -r 29.97            -> 161 frames, 5.372 s   (drops frames)
        #   -vsync cfr -r 29.97 -> 161 frames, 5.372 s   (same)
        #   -vf fps=29.97       -> 180 frames, 6.006 s   correct
        # -r sets output timebase but does not resample the concat demuxer's
        # variable still-image timing; the filter does.
        "-vf", "fps=%.6f" % fps,
        "-c:v", "qtrle", "-pix_fmt", "rgba",
        # The repeated last entry is required (concat ignores the final duration)
        # but then contributes its own, which overran 6.00 s to 7.17 s.
        "-t", "%.6f" % total_seconds,
        out_mov,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _out, err = proc.communicate()
    if proc.returncode != 0 or not os.path.isfile(out_mov):
        detail = (err or b"").decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("Caption overlay encode failed: %s"
                           % (detail[-1] if detail else "ffmpeg exited %d" % proc.returncode))
    return out_mov


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--text", default="SO I APPLIED")
    ap.add_argument("--font", default=None)
    ap.add_argument("--size-pct", type=float, default=5.0,
                    dest="size_pct", help="caption height as %% of frame height")
    ap.add_argument("--y", type=float, default=0.78)
    ap.add_argument("--width", type=int, default=1080)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--fit-w", type=int, default=260, dest="fit_w")
    ap.add_argument("--fit-h", type=int, default=420, dest="fit_h")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    if a.preview:
        w, h = render_preview(a.text, a.font, a.size_pct, a.y, a.width, a.height,
                              a.out, a.fit_w, a.fit_h)
        # The panel needs the real dimensions: a hardcoded <img> size would letterbox
        # or stretch every aspect ratio that is not the one it was written for.
        sys.stdout.write(json.dumps({"ok": True, "preview": a.out, "w": w, "h": h,
                                     "px": size_px_for(a.size_pct, a.height)}))
        return 0
    ap.error("only --preview is available from the command line")


if __name__ == "__main__":
    sys.exit(main())
