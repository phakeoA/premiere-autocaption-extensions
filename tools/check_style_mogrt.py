"""Self-check for the .mogrt bake layer. Run it after ANY change to style_mogrt.py.

    .venv\\Scripts\\python.exe tools\\check_style_mogrt.py

Exit 0 if every check passes, 1 otherwise. It needs no fixtures: it reads Adobe's
own shipped caption templates, which anyone running this project has by
definition.

WHY THIS EXISTS

style_mogrt.py rewrites a zip inside a zip inside a gzip, and every one of its
failure modes is SILENT -- the file still parses, still opens, still reads back
the value you wrote, and the caption renders blank or wrong. Reading the code
does not catch that. These checks have caught, in order:

  * json.dumps writing 16 significant digits where Adobe writes 17
  * "%.17g" rounding an exact tie to even where C rounds away from zero
    (one digit, wrong on 6 of 10 templates)
  * a locator that patched the FIRST param named "Position" when templates carry
    up to FIVE -- and which no patch-then-read-back test could fail, because the
    reader used the same wrong locator
  * a no-op write raising as though the field were missing
  * an output directory created on one code path but not the other
  * read_style omitting a key entirely instead of returning None
  * a gzip header spliced without checking it was safe to splice

🔻 The rule every one of them broke: a write that does not throw, and reads back
correctly, is still not a write that WORKED. So these assert on BYTES, on which
parameter moved, and on what was left alone -- never merely on "did it round
trip". See 01_traps.md SS1, SS13, SS15, SS20.
"""

import base64
import binascii
import glob
import os
import re
import shutil
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import list_fonts                      # noqa: E402
import style_matrix                    # noqa: E402
import style_mogrt as sm               # noqa: E402

TEMPLATE_DIR = (r"C:\Program Files\Adobe\Adobe Premiere Pro 2020"
                r"\Essential Graphics\Captions and Subtitles")

_fails = []


def check(name, ok, detail=""):
    print("%-4s %s%s" % ("ok" if ok else "FAIL", name, ("  " + detail) if detail else ""))
    if not ok:
        _fails.append(name)


def section(title):
    print("\n" + "=" * 72 + "\n" + title + "\n" + "=" * 72)


def _xml(path_or_bytes):
    outer = dict(sm._read_zip(path_or_bytes))
    return sm._gunzip(sm._read_zip(outer[sm.PRGRAPHIC])[0][1])


def _blobs(xml):
    for m in sm._KFV_RE.finditer(xml):
        blob = base64.b64decode(re.sub(r"\s+", "", m.group(4)))
        doc = sm.decode_blob(blob)
        if doc is not None and "mTextParam" in doc:
            yield m, blob, doc


def _transform_params(path):
    """Every Position/Scale param as (name, ObjectID, keyframe text)."""
    out = []
    for m in sm._PARAM_RE.finditer(_xml(path)):
        name = sm._NAME_RE.search(m.group(3))
        kf = sm._KF_RE.search(m.group(3))
        if name and kf and name.group(1) in ("Position", "Scale"):
            out.append((name.group(1), int(m.group(2)), kf.group(1)))
    return out


def run(templates, tmp):
    bold = os.path.join(TEMPLATE_DIR, "Bold Web Caption.mogrt")
    stock = sm.read_style(bold)

    # ---------------------------------------------------------------- bytes
    section("1. decode -> encode must reproduce Adobe's bytes EXACTLY")
    seen = exact = 0
    for t in templates:
        for _m, blob, doc in _blobs(_xml(t)):
            seen += 1
            if sm.encode_blob(doc) == blob:
                exact += 1
            else:
                print("   MISMATCH in", os.path.basename(t))
    check("blob decode/encode is byte-exact", exact == seen and seen > 0,
          "%d/%d style sheets across %d templates" % (exact, seen, len(templates)))

    section("2. a repack with no edits must be byte-identical")
    idem = sum(1 for t in templates
               if sm.restyle(t, os.path.join(tmp, "copy_" + os.path.basename(t)))
               ["byte_identical"])
    check("no-op restyle is byte-identical", idem == len(templates),
          "%d/%d templates" % (idem, len(templates)))

    # An unchanged rebuild must also leave the INNER archive untouched -- that is
    # what makes the diagnostic strip readable (01_traps.md SS19).
    same = os.path.join(tmp, "repack.mogrt")
    sm.restyle(bold, same, position=stock["position"])
    check("rewriting a value to itself leaves project.prgraphic identical",
          dict(sm._read_zip(same))[sm.PRGRAPHIC]
          == dict(sm._read_zip(bold))[sm.PRGRAPHIC])

    # ---------------------------------------------------------------- writes
    section("3. every field writes, and lands in the RIGHT layer")
    out = os.path.join(tmp, "styled.mogrt")
    rep = sm.restyle(bold, out, font="Lato-Regular", font_size=64,
                     text="HELLO WORLD", position=(0.25, 0.8), scale=150,
                     frame_size=(1080, 1920), box_scale=0.5625)
    after = sm.read_style(out)
    sheet = after["sheets"][0]
    check("font", sheet["font"] == "Lato-Regular", repr(sheet["font"]))
    check("font size", sheet["size"] == 64, repr(sheet["size"]))
    check("scale", after["scale"] == 150.0, repr(after["scale"]))
    check("position", after["position"] == (0.25, 0.8), repr(after["position"]))
    check("framesize", after["framesize"] == (1080, 1920), repr(after["framesize"]))
    check("text box scaled", sheet["box"] == (1003, 83), repr(sheet["box"]))
    check("text goes to definition.json", after["client_text"] == "HELLO WORLD",
          repr(after["client_text"]))
    # Text must NOT reach the blob: it is written on every caption of every run,
    # and routing it through the blob would stale the BinaryHash 38 times for
    # nothing (01_traps.md SS16).
    check("text does NOT touch the style-sheet blob",
          sheet["text"] == stock["sheets"][0]["text"], repr(sheet["text"]))
    check("report names WHICH param moved", rep["position"] == after["position_oid"],
          "%s vs %s" % (rep["position"], after["position_oid"]))

    section("4. BinaryHash: length half tracks the blob, digest half is carried")
    def halves(path):
        got = []
        for m, blob, _doc in _blobs(_xml(path)):
            raw = binascii.unhexlify(m.group(2).replace("-", ""))
            got.append((raw[:12], struct.unpack(">I", raw[12:])[0], len(blob)))
        return got
    h0, h1 = halves(bold)[0], halves(out)[0]
    check("length half == len(blob) + 12", h1[1] == h1[2] + 12,
          "%d vs %d+12" % (h1[1], h1[2]))
    check("length half changed with the blob", h0[1] != h1[1],
          "%d -> %d" % (h0[1], h1[1]))
    check("digest half carried over (stale by design, Premiere ignores it)",
          h0[0] == h1[0])

    # ------------------------------------------------------- the wrong param
    section("5. writing Position must not disturb the OTHER Position params")
    multi = [t for t in templates if sm.count_params(_xml(t), "Position") > 2]
    check("templates carrying >2 Position params exist", len(multi) >= 3,
          "%d of %d" % (len(multi), len(templates)))
    clean = 0
    for t in multi:
        o = os.path.join(tmp, "multi_" + os.path.basename(t))
        sm.restyle(t, o, position=(0.5, 0.93), scale=140)
        xml = _xml(t)
        want = sorted([sm.find_param(xml, "Position")[0],
                       sm.find_param(xml, "Scale")[0]])
        moved = sorted(a[1] for a, b in zip(_transform_params(t),
                                            _transform_params(o)) if a[2] != b[2])
        if moved == want:
            clean += 1
        else:
            print("   %s moved %s, expected %s" % (os.path.basename(t), moved, want))
    check("only the targeted params changed", clean == len(multi),
          "%d/%d" % (clean, len(multi)))

    # ------------------------------------------------------- failure modes
    section("6. failures are loud, and no-ops are quiet")
    raised = False
    try:
        sm.patch_transform("<xml/>", "Position", [0.5, 0.5])
    except sm.StyleError:
        raised = True
    check("a missing param raises instead of silently doing nothing", raised)

    _x, nseen, _changed = sm._map_source_text("<PremiereData/>", lambda d: None)
    check("a template with no style sheet reports seen == 0", nseen == 0)

    noop = os.path.join(tmp, "noop.mogrt")
    err = None
    try:
        r = sm.restyle(bold, noop, font=stock["sheets"][0]["font"],
                       font_size=stock["sheets"][0]["size"])
    except Exception as exc:          # noqa: BLE001 - reporting, not handling
        r, err = None, exc
    check("writing values that already match does NOT raise", err is None, repr(err))
    if r:
        check("...and rewrites no blob", r["blobs"] == 0, repr(r["blobs"]))

    for name, kwargs in (("byte-identical", {}),
                         ("rebuild", {"position": (0.5, 0.8)})):
        deep = os.path.join(tmp, "deep_" + name, "a", "b", "x.mogrt")
        err = None
        try:
            sm.restyle(bold, deep, **kwargs)
        except Exception as exc:      # noqa: BLE001
            err = exc
        check("%s path creates missing directories" % name,
              err is None and os.path.isfile(deep), repr(err))

    section("7. calibration -- a checker that cannot fail is not a checker")
    bad = os.path.join(tmp, "bad.mogrt")
    sm.restyle(bold, bad, font="NoSuchFont-Bogus", font_size=999)
    got = sm.read_style(bad)["sheets"][0]
    check("the reader SEES a bogus font", got["font"] == "NoSuchFont-Bogus",
          repr(got["font"]))
    check("the reader SEES an absurd size", got["size"] == 999, repr(got["size"]))

    import gzip as _gzip
    bare = _gzip.compress(b"x", mtime=0)
    check("gzip splices a bare header", sm._gzip("<a/>", bare)[:10] == bare[:10])
    flagged = bytearray(bare)
    flagged[3] = 0x08                       # FNAME: header is longer than 10 bytes
    spliced = sm._gzip("<a/>", bytes(flagged))
    check("gzip REFUSES to splice a flagged header",
          spliced[:10] != bytes(flagged[:10]))
    check("...and still decompresses correctly",
          _gzip.decompress(spliced).decode("utf-8") == "<a/>")

    real = list_fonts.families
    try:
        list_fonts.families = lambda: {}
        err = None
        try:
            style_matrix.build(bold, os.path.join(tmp, "mx"), 1080, 1920, 29.97)
        except RuntimeError as exc:
            err = exc
        check("the matrix refuses to build rather than emit a hollow FONT cell",
              err is not None)
    finally:
        list_fonts.families = real

    section("8. params are addressed by INDEX, not by name alone")
    xml = _xml(bold)
    outer, inner = sm.find_param(xml, "Position", 0), sm.find_param(xml, "Position", 1)
    check("index 0 is the clip-level Motion transform",
          outer and [f.rstrip(".") for f in outer[1][1:3]] == ["0.5", "0.5"],
          repr(outer[1][1:3]) if outer else "not found")
    check("index 1 is a DIFFERENT param", inner and inner[0] != outer[0],
          "oid %s vs %s" % (inner[0] if inner else None, outer[0] if outer else None))
    o = os.path.join(tmp, "inner.mogrt")
    sm.restyle(bold, o, position=(0.5, 0.8), inner_position=(0.0, 0.0))
    nx = _xml(o)
    check("writing the inner offset leaves the outer one alone",
          sm.read_transform(nx, "Position", 2, 0) == (0.5, 0.8),
          repr(sm.read_transform(nx, "Position", 2, 0)))
    check("...and the inner one actually moved",
          sm.read_transform(nx, "Position", 2, 1) == (0.0, 0.0),
          repr(sm.read_transform(nx, "Position", 2, 1)))
    raised = False
    try:
        sm.patch_transform(xml, "Position", [0.5, 0.5], index=99)
    except sm.StyleError:
        raised = True
    check("an out-of-range index raises", raised)

    raised = False
    try:
        sm.restyle(bold, os.path.join(tmp, "fontonly.mogrt"), font="ArialMT")
    except sm.StyleError:
        raised = True
    check("font without font_size is REFUSED (it renders invisible)", raised)
    err = None
    try:
        sm.restyle(bold, os.path.join(tmp, "fontsize.mogrt"),
                   font="ArialMT", font_size=120)
    except Exception as exc:          # noqa: BLE001
        err = exc
    check("...but font WITH font_size is fine", err is None, repr(err))

    section("9. every shipped template survives a full restyle")
    good = 0
    for t in templates:
        o = os.path.join(tmp, "all_" + os.path.basename(t))
        try:
            sm.restyle(t, o, font="Lato-Regular", font_size=50,
                       position=(0.5, 0.9), scale=80, duration=2.0)
            st = sm.read_style(o)
            if (st["sheets"][0]["font"] == "Lato-Regular"
                    and st["position"] == (0.5, 0.9) and st["scale"] == 80.0):
                good += 1
            else:
                print("   odd:", os.path.basename(t), st["position"], st["scale"])
        except Exception as exc:      # noqa: BLE001
            print("   THREW:", os.path.basename(t), exc)
    check("all templates restyle correctly", good == len(templates),
          "%d/%d" % (good, len(templates)))

    section("10. duration must FLOOR to the frame count asked for")
    fps = 29.97002997
    off = []
    for secs in (0.2, 0.5, 1.0, 1.5, 2.0, 3.5035, 7.0):
        o = os.path.join(tmp, "dur.mogrt")
        rep = sm.restyle(bold, o, duration=secs, fps=fps)
        en = [t for t in rep["duration"] if t[0] == "en_US"][0]
        want = max(1, int(round(secs * fps)))
        if int(en[2] / en[3] * fps) != want:
            off.append(secs)
    check("every duration floors to the intended frame count", not off,
          "off: %s" % off if off else "7 durations, 6 locales each")


def main():
    if not os.path.isdir(TEMPLATE_DIR):
        print("Adobe's caption templates are not at:\n  %s" % TEMPLATE_DIR)
        print("This check needs Premiere Pro 2020 installed.")
        return 1
    templates = sorted(glob.glob(os.path.join(TEMPLATE_DIR, "*.mogrt")))
    if not templates:
        print("no .mogrt templates found in %s" % TEMPLATE_DIR)
        return 1

    tmp = tempfile.mkdtemp(prefix="autocaption_check_")
    try:
        run(templates, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 72)
    print("FAILURES: %d" % len(_fails))
    for f in _fails:
        print("  -", f)
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())
