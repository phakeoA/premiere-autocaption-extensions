"""Bake ONE caption at the current settings, for a preview clip on the timeline.

WHY A REAL CLIP AND NOT A PICTURE

The panel once drew its preview with PIL. That is a picture of a DIFFERENT
renderer, and `01_traps.md` SS9 recorded "editable layers and a truthful preview
are mutually exclusive" as a law of the project. It was never a law -- it was a
consequence of drawing the preview ourselves. A clip Premiere renders cannot
misrepresent what Premiere will render, so the rule dissolves.

The sample text is not a fixed word. It is the LONGEST sample that still fits the
caption box at the chosen size, so the preview answers both questions a size
slider raises at once: how big is the text, and how much of a sentence fits on
one line. A fixed word would always fit and would silently hide the second.

Emits the same manifest shape run_job.py does, so acPlace() places it with no new
host code.

    python preview_clip.py --template T --workdir W --at 12.5 [--size-pct 10.7]
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import resolve_host                  # noqa: E402
import run_job                       # noqa: E402  (resolve_style)
import style_mogrt                   # noqa: E402

# Words a caption actually has to survive: an ascender, a descender, a wide
# letter and a narrow one. Not lorem ipsum, and not "PREVIEW" -- the point is to
# look like the real thing at the real width.
_SAMPLE = "THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG"


def sample_text(budget):
    """The longest leading run of the sample that still fits on one line."""
    if budget is None:
        return "PREVIEW CAPTION"
    words = _SAMPLE.split()
    best = words[0]
    for n in range(2, len(words) + 1):
        candidate = " ".join(words[:n])
        if not budget(candidate):
            break
        best = candidate
    return best


def preview_textplus(a):
    """The Resolve preview: the same one-caption manifest, with nothing baked.

    resolve_host.py writes the style into the placed Text+ and reports what the
    tool then holds, so the outline is described here only as REQUESTED -- this
    process never sees the caption it describes (01_traps.md SS44)."""
    style, budget = run_job.resolve_style_textplus(a.width, a.height, a.font,
                                                   a.size_pct, a.stroke == "on",
                                                   a.stroke_pct, a.highlight == "on")
    position = None
    if a.x is not None or a.y is not None:
        position = (0.5 if a.x is None else a.x, 0.5 if a.y is None else a.y)
    text = sample_text(budget)
    t0 = max(a.at, 0.0)
    # The sample is not spoken, so its words take turns at an even pace: the
    # preview then shows the yellow word moving, which is the style's whole point.
    n = len(text.split())
    words = [round(t0 + k * a.seconds / n, 4) for k in range(n)]
    item = {"text": text, "t0": t0, "t1": t0 + a.seconds, "words": words}
    voices = run_job.voices_in(a.voices)[:1]
    if voices:
        item.update(run_job.look_of(voices, 0))
    manifest = os.path.join(a.workdir, "manifest.json")
    with open(manifest, "w", encoding="utf-8") as fh:
        json.dump({"fps": a.fps, "target": "textplus", "template": a.template,
                   "style": style, "position": position, "items": [item],
                   "voices": [resolve_host.PREVIEW] if voices else []},
                  fh, ensure_ascii=False)
    sys.stdout.write(json.dumps({
        "manifest": manifest,
        "text": text,
        "font_size": style["font_size"],
        "stroke": ("asked for %s px" % style["stroke_width"]) if style.get("stroke")
                  else "off",
        "fits": budget.describe(),
    }))
    return 0


def main():
    ap = argparse.ArgumentParser()
    # Same meaning as run_job.py's: a .mogrt path for Premiere, or a Media Pool
    # template reference for Resolve (--target textplus).
    ap.add_argument("--target", choices=("mogrt", "textplus"), default="mogrt")
    ap.add_argument("--template", default=None)
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--voices", default=None)
    ap.add_argument("--at", type=float, default=0.0,
                    help="sequence seconds to place at (the playhead)")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--fps", type=float, default=29.97002997)
    ap.add_argument("--font", default=None)
    ap.add_argument("--size-pct", type=float, default=10.7, dest="size_pct")
    # Same contract as run_job.py, deliberately: the preview is only worth having
    # while it is baked from the same arguments the real run will use.
    ap.add_argument("--stroke", choices=("on", "off"), default="off")
    ap.add_argument("--stroke-pct", type=float,
                    default=run_job.DEFAULT_STROKE_PCT, dest="stroke_pct")
    ap.add_argument("--highlight", choices=("on", "off"), default="off")
    ap.add_argument("--x", type=float, default=None)
    ap.add_argument("--y", type=float, default=None)
    ap.add_argument("--height", type=int, default=1920)
    a = ap.parse_args()
    if a.target == "mogrt" and not a.template:
        ap.error("--template is required for Premiere (--target mogrt)")

    if not os.path.isdir(a.workdir):
        os.makedirs(a.workdir)

    if a.target == "textplus":
        return preview_textplus(a)

    style, budget = run_job.resolve_style(a.template, a.height, a.font,
                                          a.size_pct, a.stroke == "on",
                                          a.stroke_pct)
    # Same rule as the real run: either axis writes, the other centres. Both at
    # stock means the panel sent nothing and the template keeps its own position.
    position = None
    if a.x is not None or a.y is not None:
        position = (0.5 if a.x is None else a.x, 0.5 if a.y is None else a.y)

    text = sample_text(budget)
    out = os.path.join(a.workdir, "preview.mogrt")
    report = style_mogrt.restyle(a.template, out, duration=a.seconds, fps=a.fps,
                                 text=text, position=position, **style)

    manifest = os.path.join(a.workdir, "manifest.json")
    with open(manifest, "w", encoding="utf-8") as fh:
        json.dump({"fps": a.fps,
                   "items": [{"text": text, "t0": max(a.at, 0.0), "mogrt": out}]},
                  fh, ensure_ascii=False)

    sys.stdout.write(json.dumps({
        "manifest": manifest,
        "text": text,
        "font_size": style.get("font_size", "template default"),
        # 🔑 From restyle's REPORT, which is read back out of the baked file --
        # not from `style`, which is only what we asked for. The first version
        # read the request under a comment claiming it read the bake, which is
        # this project's signature bug wearing its own warning label.
        "stroke": ("%s px" % report["stroke_width"]) if report.get("stroke")
                  else "off",
        "fits": budget.describe() if budget else "font not measured",
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
