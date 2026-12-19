"""Check the Resolve side against the RUNNING DaVinci Resolve: what no fake answers.

    python tools/resolve_probe.py                    read-only: what the panel would see
    python tools/resolve_probe.py --scratch          place captions on a SCRATCH timeline and
                                                     read back what Resolve did; measure the Text+
                                                     size and outline units from exported frames;
                                                     render 5 s of audio through the Deliver page
    python tools/resolve_probe.py --highlight [--out DIR]
                                                     the yellow-word look on a SCRATCH timeline:
                                                     captions placed by ac_place, then a still at
                                                     every word change (and the frame before it),
                                                     each checked for the yellow on the right word
    python tools/resolve_probe.py --export-template  move the Media Pool's Text+ into an
                                                     "AutoCaption" bin, name it, and save that bin
                                                     as resolve/template/AutoCaption.drb

--scratch and --highlight add a timeline to the open project's root bin, make it
current, and delete it at the end -- also on failure -- with the timeline, playhead
and page you had given back. The audio render (--scratch only) borrows the Deliver
page; resolve_host puts the page, the render settings and the queue back. Nothing
else in the project is touched.

The two numbers --scratch measures are resolve_host.SIZE_PER_EM_HEIGHT and
OUTLINE_PX_PER_THICKNESS_EM. Each is measured DIFFERENTIALLY -- two captions that
differ only in what is being measured -- so glyph side-bearings and
anti-aliasing cancel instead of biasing the answer.
"""

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import font_metrics                # noqa: E402
import list_fonts                  # noqa: E402
import resolve_host as rh          # noqa: E402
import run_job                     # noqa: E402
import style_mogrt                 # noqa: E402

FONT = "Arial Black"


def frames_to_tc(frame, fps, drop=False):
    """Inverse of resolve_host.tc_to_frames."""
    nominal = int(round(fps))
    if drop:
        per_minute = 2 * int(round(nominal / 30.0))
        per_10 = nominal * 600 - per_minute * 9
        per_1 = nominal * 60 - per_minute
        tens, rest = divmod(frame, per_10)
        if rest > per_minute:
            frame += per_minute * 9 * tens + per_minute * ((rest - per_minute) // per_1)
        else:
            frame += per_minute * 9 * tens
    f = frame % nominal
    s = (frame // nominal) % 60
    m = (frame // (nominal * 60)) % 60
    h = frame // (nominal * 3600)
    return "%02d:%02d:%02d%s%02d" % (h, m, s, ";" if drop else ":", f)


def read_png(path):
    """(width, height, bytes_per_pixel, colour offsets, [row bytes]) of an 8- or 16-bit
    RGB(A)/grey PNG. The offsets are the high byte of each COLOUR channel: alpha is
    left out, because an opaque frame's alpha is 255 everywhere and would read as ink."""
    data = open(path, "rb").read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG: %s" % path)
    pos, idat = 8, b""
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    if interlace:
        raise ValueError("interlaced PNG")
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[ctype]
    bpp = channels * depth // 8
    raw, stride, rows, prev = zlib.decompress(idat), w * bpp, [], bytearray(w * bpp)
    for y in range(h):
        ft, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
            if ft == 1:
                line[i] = (line[i] + a) & 255
            elif ft == 2:
                line[i] = (line[i] + b) & 255
            elif ft == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 255
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(bytes(line))
        prev = line
    step = depth // 8
    colours = [c * step for c in range(1 if channels < 3 else 3)]
    return w, h, bpp, colours, rows


def ink_box(path, threshold=64):
    """Bounding box (x0, y0, x1, y1) of every pixel brighter than `threshold` in any
    colour channel, over the black of an empty scratch timeline."""
    w, h, bpp, colours, rows = read_png(path)
    hit = re.compile(b"[" + re.escape(bytes([threshold + 1])) + b"-\xff]")
    x0 = y0 = None
    x1 = y1 = -1
    for y, row in enumerate(rows):
        for off in colours:
            plane = row[off::bpp]                  # one byte per pixel
            m = hit.search(plane)
            if not m:
                continue
            last = len(plane) - 1 - hit.search(plane[::-1]).start()
            x0 = m.start() if x0 is None else min(x0, m.start())
            x1 = max(x1, last)
            y0 = y if y0 is None else y0
            y1 = y
    if x0 is None:
        return None
    return x0, y0, x1, y1


def ensure_home():
    """fusionscript needs PYTHONHOME (resolve_host.reexec); re-run this file with it."""
    if "PYTHONHOME" in os.environ:
        return
    env = dict(os.environ, PYTHONHOME=sys.base_prefix, PYTHONUTF8="1")
    sys.exit(subprocess.call([sys.executable, os.path.abspath(__file__)] + sys.argv[1:], env=env))


def show(title, obj):
    print("\n== %s" % title)
    print(json.dumps(obj, indent=1, default=str)[:4000])


def read_only(r):
    ctx = rh.ac_context(r)
    show("context (what the panel reads)", {k: ctx.get(k) for k in
         ("sequence", "project", "fps", "width", "height", "duration", "srtDir", "selectedClip")})
    for t in ctx.get("tracks", []):
        print("   %s%s" % (t["name"], t["note"]))
    show("templates", rh.ac_templates(r))
    s = rh.Session(r)
    kinds = {}
    for c in rh.walk_folder(s.media_pool.GetRootFolder()):
        k = c.GetClipProperty("Type") or "?"
        kinds[k] = kinds.get(k, 0) + 1
    show("media pool clip types", kinds)
    show("playhead", rh.ac_playhead(r))


def pick_template(s):
    found = [c for c in rh.walk_folder(s.media_pool.GetRootFolder()) if rh.is_title_clip(c)]
    for c in found:
        if c.GetName() == rh.BUNDLED_NAME:
            return c
    return found[0] if found else None


def export_template(r):
    s = rh.Session(r)
    item = pick_template(s)
    if item is None:
        raise SystemExit("No Text+ in the Media Pool. Drag Effects > Titles > Text+ into it first.")
    root = s.media_pool.GetRootFolder()
    folder = None
    for sub in root.GetSubFolderList() or []:
        if sub.GetName() == "AutoCaption":
            folder = sub
    folder = folder or s.media_pool.AddSubFolder(root, "AutoCaption")
    s.media_pool.MoveClips([item], folder)
    item.SetName(rh.BUNDLED_NAME)
    os.makedirs(os.path.dirname(rh.BUNDLED_DRB), exist_ok=True)
    ok = folder.Export(os.path.normpath(rh.BUNDLED_DRB))
    print("exported %s -> %s (%s, %d bytes)" % (
        item.GetName(), rh.BUNDLED_DRB, ok,
        os.path.getsize(rh.BUNDLED_DRB) if os.path.isfile(rh.BUNDLED_DRB) else 0))
    print("template FPS %s, Frames %s, Type %s" % (item.GetClipProperty("FPS"),
          item.GetClipProperty("Frames"), item.GetClipProperty("Type")))


SCRATCH = "zz AutoCaption scratch"


def scratch(r, keep, run, *args):
    """run(r, timeline, template, *args) on a new empty timeline in the root bin,
    then the user's timeline, playhead and page back, and the scratch deleted."""
    s = rh.Session(r)
    project, mp = s.project, s.media_pool
    if project.IsRenderingInProgress():
        raise SystemExit("Resolve is rendering: nothing changed.")
    template = pick_template(s)
    if template is None:
        raise SystemExit(rh.NO_TEMPLATE)
    original, page = project.GetCurrentTimeline(), r.GetCurrentPage()
    if original.GetName().startswith(SCRATCH):
        raise SystemExit("A scratch timeline is the current one: open your own first.")
    # A moving playhead = someone is WATCHING the edit. Switching timelines under
    # playback stops it and lands them back on the frame it was on when we took
    # over (it happened, 2026-10-15). The probe waits for a still viewer.
    playhead = original.GetCurrentTimecode()
    time.sleep(0.4)
    if original.GetCurrentTimecode() != playhead:
        raise SystemExit("Resolve is playing back: stop playback and run this again. "
                         "Nothing changed.")
    folder = mp.GetCurrentFolder()
    mp.SetCurrentFolder(mp.GetRootFolder())
    tl = mp.CreateEmptyTimeline("%s %d (delete me)" % (SCRATCH, int(time.time())))
    if folder:
        mp.SetCurrentFolder(folder)
    if not tl:
        raise SystemExit("Resolve would not create a scratch timeline.")
    try:
        project.SetCurrentTimeline(tl)
        return run(r, tl, template, *args)
    finally:
        project.SetCurrentTimeline(original)
        original.SetCurrentTimecode(playhead)
        if r.GetCurrentPage() != page:
            r.OpenPage(page)
        if not keep:
            mp.DeleteTimelines([tl])
        print("\ngiven back: %r at %s on the %s page; scratch %s" % (
            project.GetCurrentTimeline().GetName(), original.GetCurrentTimecode(),
            r.GetCurrentPage(), "KEPT" if keep else "deleted"))


def run_scratch(r, tl, template, work):
    s = rh.Session(r)
    font = font_metrics.Font(list_fonts.families()[FONT])
    # Small on purpose, so the measured box is never clipped by the frame's edges
    # whatever the units turn out to be.
    px = style_mogrt.font_px(s.height, 3.0)
    style = {"font": FONT, "font_size": px, "stroke": False}
    items = [{"text": "HHHH", "t0": 1.0, "t1": 2.0},
             {"text": "HHHHHHHH", "t0": 2.0, "t1": 3.0},
             {"text": "HHHHHHHH", "t0": 3.0, "t1": 4.0}]
    manifest = os.path.join(work, "probe.json")
    with open(manifest, "w", encoding="utf-8") as fh:
        json.dump({"fps": s.fps, "target": "textplus", "template": "mp:" + template.GetUniqueId(),
                   "style": style, "position": None, "items": items}, fh)
    reply = rh.ac_place(r, manifest, -1)
    show("ac_place reply", reply)
    if not reply.get("ok"):
        return
    t = reply["trackIndex"] + 1
    placed = tl.GetItemListInTrack("video", t) or []
    plan, _ = rh.plan_clips(items, s.fps, s.start, None,
                            rh.exact_fps(template.GetClipProperty("FPS")), None)
    show("frames: planned vs placed", [
        {"text": items[p["i"]]["text"], "planned": [p["record"], p["length"]],
         "placed": [it.GetStart(), it.GetDuration()]} for p, it in zip(plan, placed)])

    tool = rh.textplus_tool(placed[0].GetFusionCompByIndex(1))
    want = ("StyledText", "Font", "Style", "Size", "Center", "Enabled2", "Thickness2",
            "Red2", "Green2", "Blue2", "Red1")
    ids = set()
    try:
        for inp in (tool.GetInputList() or {}).values():
            ids.add(inp.GetAttrs().get("INPS_ID"))
    except Exception as e:
        print("GetInputList failed: %r" % e)
    show("Text+ inputs the host writes, and whether the tool has them",
         {k: (k in ids) for k in want})
    show("Text+ values read back", {k: tool.GetInput(k) for k in want})

    # The outline, in a colour the black background shows, on caption 3 only.
    outlined = rh.textplus_tool(placed[2].GetFusionCompByIndex(1))
    probe_px = 20.0
    outlined.SetInput("Enabled2", 1)
    outlined.SetInput("Thickness2", probe_px / (px * rh.OUTLINE_PX_PER_THICKNESS_EM))
    for k, v in (("Red2", 1.0), ("Green2", 0.0), ("Blue2", 0.0)):
        outlined.SetInput(k, v)

    boxes = []
    for n, p in enumerate(plan):
        frame = p["record"] + p["length"] // 2
        tl.SetCurrentTimecode(frames_to_tc(frame, s.fps, s.drop))
        png = os.path.join(work, "frame%d.png" % n)
        ok = s.project.ExportCurrentFrameAsStill(png)
        boxes.append(ink_box(png) if ok and os.path.isfile(png) else None)
    show("ink boxes (x0, y0, x1, y1)", boxes)
    if None in boxes:
        print("\nA frame could not be exported or held no text, so nothing is calibrated.")
        return
    adv_h = font.width("H", 1000.0) / 1000.0                     # em per H
    d_ink = (boxes[1][2] - boxes[1][0]) - (boxes[0][2] - boxes[0][0])
    em_px = d_ink / (4 * adv_h)
    size_written = float(tool.GetInput("Size"))
    size_factor = em_px / (size_written * s.height)
    growth = ((boxes[2][2] - boxes[2][0]) - (boxes[1][2] - boxes[1][0])) / 2.0
    show("calibration", {
        "asked em px": px, "measured em px": round(em_px, 2),
        "SIZE_PER_EM_HEIGHT (now %s) should be" % rh.SIZE_PER_EM_HEIGHT:
            round(rh.SIZE_PER_EM_HEIGHT / (em_px / px), 5) if em_px else None,
        "Size written": size_written, "size factor measured": round(size_factor, 5),
        "outline px asked (past the letters)": probe_px, "outline growth per side px": growth,
        "OUTLINE_PX_PER_THICKNESS_EM (now %.5f) should be" % rh.OUTLINE_PX_PER_THICKNESS_EM:
            round(rh.OUTLINE_PX_PER_THICKNESS_EM * growth / probe_px, 5) if growth > 0 else None,
    })

    audio = None
    for c in rh.walk_folder(s.media_pool.GetRootFolder()):
        if c.GetClipProperty("File Path") and "Audio" in (c.GetClipProperty("Type") or ""):
            audio = c
            break
    if audio is None:
        print("\nNo clip with audio in the Media Pool; the audio render is untested.")
        return
    src_fps = rh.exact_fps(audio.GetClipProperty("FPS") or s.fps)
    got = s.media_pool.AppendToTimeline([{
        "mediaPoolItem": audio, "startFrame": 0, "endFrame": int(round(5 * src_fps)),
        "mediaType": 2, "recordFrame": s.start}])
    print("\nappended 5 s of %r for the render: %s" % (audio.GetName(), bool(got)))
    wav = os.path.join(work, "mixdown.wav").replace("\\", "/")
    t0 = time.time()
    rendered = rh.ac_render_audio(r, wav)
    show("ac_render_audio (%.1f s)" % (time.time() - t0), rendered)
    if rendered.get("ok"):
        with open(rendered["path"], "rb") as fh:
            head = fh.read(4096)
        rate = struct.unpack("<I", head[24:28])[0]
        size = os.path.getsize(rendered["path"])
        block = struct.unpack("<H", head[32:34])[0]
        print("WAV: %d Hz, %.2f s" % (rate, (size - 44) / float(rate * block)))
    print("page now: %s" % r.GetCurrentPage())


# The yellow-word look exactly as the panel's "Yellow-word look" button sets it
# (js/main.js LOOK), and captions chosen to catch what could go wrong: a word
# change every few hundred ms, accented letters (Write On counts letters, Lua's
# '#' counts bytes), a one-word caption, and a caption whose text is then EDITED
# the way the user would in the Inspector -- the yellow must follow the new text.
LOOK = {"size_pct": 6.3, "stroke_pct": 10.5, "position": (0.5, 0.57)}
HIGHLIGHT_CAPTIONS = [
    ("THE QUICK BROWN FOX", 1.0, 3.0, [1.0, 1.4, 1.9, 2.5], None),
    (u"CAFÉ CRÈME BRÛLÉE", 3.5, 5.5, [3.5, 4.1, 4.8], None),
    ("ONE", 6.0, 7.0, [6.0], None),
    ("HELLO WORLD", 7.5, 9.0, [7.5, 8.2], "HELLO THERE"),
]


def caption_ink(path, centre_y, em):
    """(yellow x0, x1, letter rows) and (all text x0, x1) in the caption's band of a
    still, or None. Yellow = the highlight 255/221/0; the text = yellow or white."""
    from PIL import Image                     # the probe only; the panel never loads it
    img = Image.open(path).convert("RGB")
    w, h = img.size
    px = img.load()
    y0, y1 = max(0, int(centre_y - 1.5 * em)), min(h, int(centre_y + 1.5 * em))
    yx, tx, rows = [], [], set()
    for y in range(y0, y1):
        for x in range(w):
            r, g, b = px[x, y]
            if r > 215 and 185 < g < 245 and b < 70:
                yx.append(x)
                tx.append(x)
                rows.add(y)
            elif r > 200 and g > 200 and b > 200:
                tx.append(x)
    if not tx:
        return None, None
    return ((min(yx), max(yx), len(rows)) if yx else None), (min(tx), max(tx))


def run_highlight(r, tl, template, out):
    s = rh.Session(r)
    font = font_metrics.Font(list_fonts.families()[FONT])
    style, _ = run_job.resolve_style_textplus(s.width, s.height, FONT, LOOK["size_pct"], True,
                                              LOOK["stroke_pct"], True)
    items = [{"text": t, "t0": a, "t1": b, "words": w} for t, a, b, w, _ in HIGHLIGHT_CAPTIONS]
    manifest = os.path.join(out, "highlight.json")
    with open(manifest, "w", encoding="utf-8") as fh:
        json.dump({"fps": s.fps, "target": "textplus", "template": "mp:" + template.GetUniqueId(),
                   "style": style, "position": LOOK["position"], "items": items}, fh,
                  ensure_ascii=False)
    t0 = time.time()
    reply = rh.ac_place(r, manifest, -1)
    show("ac_place reply (%.1f s)" % (time.time() - t0), reply)
    if not reply.get("ok"):
        return False
    placed = tl.GetItemListInTrack("video", reply["trackIndex"] + 1) or []
    if len(placed) != len(items):
        print("placed %d clips for %d captions" % (len(placed), len(items)))
        return False
    texts = []
    for item, (text, _, _, _, edit) in zip(placed, HIGHLIGHT_CAPTIONS):
        if edit:
            # As the user would, in the Inspector: only the Template's text changes.
            rh.textplus_tool(item.GetFusionCompByIndex(1)).SetInput("StyledText", edit)
        texts.append(edit or text)
    tool = rh.textplus_tool(placed[0].GetFusionCompByIndex(1))
    center = rh.read_center(tool)
    em = style["font_size"]
    centre_y = (1.0 - center[1]) * s.height

    # Which word SHOULD be yellow at a frame, by the plain rule, independent of
    # resolve_host: the last word whose start frame has been reached.
    checks, good = [], 0
    for item, text, (_, _, _, words, _) in zip(placed, texts, HIGHLIGHT_CAPTIONS):
        rec, length = int(item.GetStart()), int(item.GetDuration())
        starts = [s.start + int(round(w * s.fps)) for w in words]
        frames = set()
        for k, st in enumerate(starts):
            for f in ((st - 1, st) if k else (rec,)):
                if rec <= f < rec + length:
                    frames.add(f)
        for f in sorted(frames):
            want = max([k for k, st in enumerate(starts) if st <= f] or [0])
            checks.append((text, f, want))
    print("\n== stills: the yellow word, %d frames" % len(checks))
    for text, f, want in checks:
        tl.SetCurrentTimecode(frames_to_tc(f, s.fps, s.drop))
        time.sleep(0.8)
        png = os.path.join(out, "hl_%06d.png" % (f - s.start))
        if not (s.project.ExportCurrentFrameAsStill(png) and os.path.isfile(png)):
            print("  BAD  frame %d: no still" % (f - s.start))
            continue
        yellow, whole = caption_ink(png, centre_y, em)
        words = text.split(" ")
        full = font.width(text, 1.0)
        spans = [(font.width(" ".join(words[:k]) + (" " if k else ""), 1.0) / full,
                  font.width(" ".join(words[:k + 1]), 1.0) / full) for k in range(len(words))]
        if not (yellow and whole):
            print("  BAD  frame %4d %-22s no yellow / no text found" % (f - s.start, text))
            continue
        x0, x1 = whole
        mid = (yellow[0] + yellow[1]) / 2.0
        got = min(range(len(words)), key=lambda k: abs(x0 + (spans[k][0] + spans[k][1]) / 2 * (x1 - x0) - mid))
        width_ratio = (yellow[1] - yellow[0]) / ((spans[want][1] - spans[want][0]) * (x1 - x0))
        em_px = (yellow[1] - yellow[0]) / font.width(words[got], 1.0)
        fine = got == want and 0.85 < width_ratio < 1.15
        good += fine
        print("  %s frame %4d %-22s yellow on %-8s (want %-8s) width x%.2f, em ~%.0f px" % (
            "ok " if fine else "BAD", f - s.start, text, words[got], words[want], width_ratio, em_px))
    print("\n%d of %d stills: the yellow word is the one being said (stills in %s)"
          % (good, len(checks), out))

    # Preview -> Generate places twice on ONE track: the second run must see
    # every clip there as the panel's own caption (the comp mark) and replace it.
    t = reply["trackIndex"]
    row = rh.ac_context(r)["tracks"][t]
    marks = [bool(it.GetFusionCompByIndex(1).GetData(rh.CAPTION_MARK)) for it in placed]
    redo = os.path.join(out, "redo.json")
    with open(redo, "w", encoding="utf-8") as fh:
        json.dump({"fps": s.fps, "target": "textplus", "template": "mp:" + template.GetUniqueId(),
                   "style": dict(style, highlight=False), "position": LOOK["position"],
                   "items": [{"text": "REPLACED", "t0": 1.0, "t1": 2.0}]}, fh)
    again = rh.ac_place(r, redo, t)
    left = tl.GetItemListInTrack("video", t + 1) or []
    replaced = (row["keep"] == 0 and all(marks) and again.get("ok") and len(left) == 1)
    print("\n== the same track again: marks read back %d/%d, context said%s; re-run %s, "
          "%d clip(s) left -> %s" % (sum(marks), len(marks), row["note"],
                                     "ok" if again.get("ok") else again.get("error"),
                                     len(left), "REPLACED" if replaced else "BAD"))
    return good == len(checks) and replaced


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scratch", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the scratch timeline to look at")
    ap.add_argument("--export-template", action="store_true")
    ap.add_argument("--highlight", action="store_true")
    ap.add_argument("--out", help="where --highlight keeps its stills (default: a temp folder)")
    a = ap.parse_args()
    ensure_home()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    r = rh.connect()
    read_only(r)
    if a.export_template:
        export_template(r)
    if a.scratch:
        scratch(r, a.keep, run_scratch, tempfile.mkdtemp(prefix="autocaption_probe_"))
    if a.highlight:
        out = a.out or tempfile.mkdtemp(prefix="autocaption_highlight_")
        os.makedirs(out, exist_ok=True)
        if not scratch(r, a.keep, run_highlight, out):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
