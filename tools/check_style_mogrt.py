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

import check_panel_args                # noqa: E402
import list_fonts                      # noqa: E402
import run_job                         # noqa: E402
import style_matrix                    # noqa: E402
import style_mogrt as sm               # noqa: E402

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))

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
            style_matrix.build(bold, os.path.join(tmp, "mx"), 1920, 29.97)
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

    section("9. the outline: both copies of the style, and every way it can lie")
    # ⚠️ The character style lives in TWO places. mTextParam.mStyleSheet is the
    # obvious one; mTextParam.mDefaultRun repeats it -- EMPTY in 12 of Adobe's 13
    # sheets and populated in Simple Web Caption. Which one the renderer reads is
    # unknown, so both are written, and this asserts that: a sheet-only write
    # reads back perfectly from read_style while the render uses the other copy,
    # which is this project's bug for the fifth time (01_traps.md SS42).
    simple = os.path.join(TEMPLATE_DIR, "Simple Web Caption.mogrt")
    with_run = [t for t in templates
                if (sm.read_style(t)["sheets"] or [{}])[0].get("run_params")]
    # ⛔ Names the condition the section actually needs -- that SIMPLE is the one
    # with a run -- not merely that some template somewhere has one. The first
    # version checked `isfile(simple) and len(with_run) >= 1`, which passes when
    # a DIFFERENT template carries the run and then dies on an IndexError below.
    have_fixture = simple in with_run
    check("Simple Web Caption is the populated-mDefaultRun fixture",
          have_fixture, "%d of %d templates carry a run: %s"
          % (len(with_run), len(templates),
             ", ".join(os.path.basename(t) for t in with_run) or "none"))

    if not have_fixture:
        # 🔻 SKIP, never crash. Section 9 used to index the fixture
        # unconditionally, so a missing template raised out of run() and took
        # sections 10 and 11 -- both older than this feature -- down with it,
        # and the FAILURES summary never printed at all.
        print("  -- skipping the rest of section 9: no fixture to test against")
    else:
        # The precondition the whole "syncing them is free" argument rests on,
        # and which nothing checked: on a STOCK template the two copies already
        # agree, so writing both cannot change a render that was previously
        # consistent. If Adobe ever ships one where they disagree, the sync is a
        # behaviour change rather than a tightening, and this says so.
        drift = []
        for t in templates:
            for doc in sm._stylesheets(_xml(t)):
                for param in sm._run_params(doc):
                    for key in ("mFontName", "mFontSize", "mStrokeVisible",
                                "mStrokeWidth", "mFillOverStroke"):
                        if key in param and param[key] != sm._sheet_get(doc, key):
                            drift.append((os.path.basename(t), key,
                                          param[key], sm._sheet_get(doc, key)))
        check("stock templates' two style copies already AGREE", not drift,
              repr(drift[:3]) if drift else "checked every run param")

        st_out = os.path.join(tmp, "stroke.mogrt")
        rep = sm.restyle(simple, st_out, font_size=205, stroke=True,
                         stroke_width=16, stroke_color=0x000000,
                         fill_over_stroke=True)
        got = sm.read_style(st_out)["sheets"][0]
        check("outline visible is written", got["stroke_on"] is True,
              repr(got["stroke_on"]))
        check("outline width is written", got["stroke_width"] == 16,
              repr(got["stroke_width"]))
        check("outline colour is written", got["stroke_color"] == 0,
              repr(got["stroke_color"]))
        check("fill is drawn over the outline", got["fill_over_stroke"] is True,
              repr(got["fill_over_stroke"]))

        # 🔑 THE REPORT MUST BE EVIDENCE, NOT AN ECHO. It once held
        # `bool(stroke)` -- the argument handed straight back -- so it read
        # "outline on, 16 px" for a template that received neither. Asserting it
        # against the file's own read-back is what makes it mean anything.
        check("the report matches what the FILE now holds, not what was asked",
              (rep["stroke"], rep["stroke_width"])
              == (got["effective_stroke_on"], got["effective_stroke_width"]),
              "report %r vs file %r" % ((rep["stroke"], rep["stroke_width"]),
                                        (got["effective_stroke_on"],
                                         got["effective_stroke_width"])))
        # The divergence read_style exposes, finally compared. Nothing read these
        # two fields before, which made them decoration.
        check("the two copies agree after the write",
              (got["stroke_on"], got["stroke_width"])
              == (got["effective_stroke_on"], got["effective_stroke_width"]),
              "sheet %r vs effective %r"
              % ((got["stroke_on"], got["stroke_width"]),
                 (got["effective_stroke_on"], got["effective_stroke_width"])))

        run = sm._run_params(sm._stylesheets(_xml(st_out))[0])[0]
        check("the DEFAULT RUN got the outline too, not just the sheet",
              run.get("mStrokeVisible") is True and run.get("mStrokeWidth") == 16,
              repr((run.get("mStrokeVisible"), run.get("mStrokeWidth"))))
        check("...its DRAW ORDER too, which nothing checked on the run before",
              run.get("mFillOverStroke") is True, repr(run.get("mFillOverStroke")))
        check("...and its colour, through the float-channel path",
              (run.get("mStrokeRed"), run.get("mStrokeGreen"),
               run.get("mStrokeBlue")) == (0, 0, 0),
              repr((run.get("mStrokeRed"), run.get("mStrokeGreen"),
                    run.get("mStrokeBlue"))))
        check("...and the font size, which used to reach only the sheet",
              run.get("mFontSize") == 205, repr(run.get("mFontSize")))

        # Bytes, not round-trips. Adobe writes a full colour channel as the int
        # `1`; writing it back as `1.0` is the same number, a different blob, and
        # a BinaryHash churned for nothing. font_size is covered here too: it is
        # the field the run-sync newly touches, and the older no-op test runs
        # against Bold Web Caption, whose run is empty and proves nothing.
        stock_sheet = sm.read_style(simple)["sheets"][0]
        for label, kwargs in (
                ("every outline field written back to itself",
                 {"stroke_width": stock_sheet["stroke_width"],
                  "stroke_color": stock_sheet["stroke_color"],
                  "fill_over_stroke": stock_sheet["fill_over_stroke"]}),
                ("white re-written through the float-channel path",
                 {"stroke_color": 0xFFFFFF}),
                ("the font SIZE written back to itself, on the run template",
                 {"font_size": stock_sheet["size"]})):
            o = os.path.join(tmp, "stroke_noop.mogrt")
            r = sm.restyle(simple, o, **kwargs)
            check("no-op: %s rewrites no blob" % label, r["blobs"] == 0,
                  repr(r["blobs"]))

    # ---- the refusals, each asserted on its OWN message ---------------------
    # ⛔ `except StyleError` alone counts an unrelated failure as the guard
    # firing. In a file whose premise is that harnesses lie, "something raised"
    # is not the same claim as "THIS guard refused it".
    def refusal_on(src, **kwargs):
        try:
            sm.restyle(src, os.path.join(tmp, "refuse.mogrt"), **kwargs)
        except sm.StyleError as exc:
            return str(exc)
        return ""

    def refusal(**kwargs):
        return refusal_on(bold, **kwargs)

    msg = refusal(stroke=True)
    check("outline without a width is REFUSED (1 px is a hairline)",
          "stroke_width" in msg, repr(msg[:70]))
    msg = refusal(stroke=True, stroke_width=0)
    check("a zero width is REFUSED", "positive" in msg, repr(msg[:70]))

    # Calibrated on the mistake this feature invites: every shipped template's
    # outline is ALREADY the same white as its fill, so flipping visibility alone
    # does not draw an outline -- it just thickens the letters.
    same_colour = 0
    for t in templates:
        try:
            sm.restyle(t, os.path.join(tmp, "s2.mogrt"), stroke=True,
                       stroke_width=16)
        except sm.StyleError as exc:
            same_colour += "same colour as the text fill" in str(exc)
    check("an outline matching the fill is REFUSED, on every template, BY NAME",
          same_colour == len(templates), "%d/%d" % (same_colour, len(templates)))

    # ⛔ THIS PAIR USED TO BE UNFALSIFIABLE. It ran `font_size=120` on a stock
    # template -- and every shipped template has mStrokeVisible FALSE, so the
    # guard's third term was already false and the `touched_stroke` gate it
    # claims to test did nothing. Delete `touched_stroke and` from the guard and
    # this check stayed green, while every size-only run on a user's template
    # that already carries a white-on-white stroke would raise mid-job.
    # 🔑 The gate only means anything on a template whose stroke is ON and
    # matches its fill -- so build one. That is exactly what
    # `allow_invisible_stroke` is for.
    already_bad = os.path.join(tmp, "already_invisible.mogrt")
    sm.restyle(bold, already_bad, stroke=True, stroke_width=16,
               allow_invisible_stroke=True)
    st = sm.read_style(already_bad)["sheets"][0]
    check("the fixture really ships an outline the colour of its own fill",
          st["stroke_on"] is True and st["stroke_color"] == st["fill"],
          "on=%r 0x%06X vs 0x%06X" % (st["stroke_on"], st["stroke_color"] or 0,
                                      st["fill"] or 0))
    err = None
    try:
        sm.restyle(already_bad, os.path.join(tmp, "s3.mogrt"), font_size=120)
    except Exception as exc:              # noqa: BLE001
        err = exc
    check("a size-only write on THAT template does not trip the colour guard",
          err is None, repr(err))
    # ...and the same template DOES trip it the moment the stroke is touched,
    # which is what makes the line above a gate rather than a disabled guard.
    check("...but touching the outline on it DOES trip the guard",
          "same colour as the text fill" in refusal_on(already_bad, stroke=True,
                                                       stroke_width=20),
          repr(refusal_on(already_bad, stroke=True, stroke_width=20)[:60]))

    # ---- the honesty rule, and it has to be calibrated ---------------------
    # A requested field that does not land on EVERY style sheet must raise.
    # Proved by handing restyle templates whose sheets genuinely lack the key,
    # built here by deleting it -- because a rule that has never seen the failure
    # it names has not been shown to catch it (01_traps.md SS10).
    def strip_width(src, out, only_sheet=None):
        """Copy `src` with mStrokeWidth removed -- from every sheet, or from just
        the one at `only_sheet` (0-based)."""
        seen = [0]

        def drop(doc):
            seen[0] += 1
            if only_sheet is None or seen[0] == only_sheet + 1:
                doc["mTextParam"]["mStyleSheet"].pop("mStrokeWidth", None)

        newouter = []
        for name, payload in sm._read_zip(src):
            if name == sm.PRGRAPHIC:
                inner = sm._read_zip(payload)
                iname, iraw = inner[0]
                xml2, _s, _c = sm._map_source_text(sm._gunzip(iraw), drop)
                payload = sm._write_zip([(iname, sm._gzip(xml2, iraw))]
                                        + inner[1:], template=payload)
            newouter.append((name, payload))
        with open(out, "wb") as fh:
            fh.write(sm._write_zip(newouter, template=src))
        return out

    def refuses_outline(path):
        try:
            sm.restyle(path, os.path.join(tmp, "honest.mogrt"), stroke=True,
                       stroke_width=16, stroke_color=0x000000)
        except sm.StyleError as exc:
            return str(exc)
        return ""

    stripped = strip_width(bold, os.path.join(tmp, "no_stroke_field.mogrt"))
    check("the stripped fixture really has no mStrokeWidth",
          sm.read_style(stripped)["sheets"][0]["stroke_width"] is None,
          repr(sm.read_style(stripped)["sheets"][0]["stroke_width"]))
    msg = refuses_outline(stripped)
    check("a write that lands NOWHERE raises instead of reporting success",
          "mStrokeWidth" in msg, repr(msg[:90]))

    # ⚠️ AND THE PARTIAL CASE, which is the one that actually got through.
    # Three shipped templates carry TWO style sheets. The rule was first written
    # as "landed on none", so a field present on one sheet and absent on the
    # other counted as landed: half the caption got a 16 px outline, half got
    # none, and restyle reported success. A calibration that only ever tests the
    # all-or-nothing case cannot see that -- which is why this one exists.
    multi = [t for t in templates if len(sm.read_style(t)["sheets"]) > 1]
    check("templates with more than one style sheet exist to test against",
          len(multi) >= 1, "%d of %d: %s" % (len(multi), len(templates),
                                             ", ".join(os.path.basename(t)
                                                       for t in multi)))
    if multi:
        half = strip_width(multi[0], os.path.join(tmp, "half.mogrt"),
                           only_sheet=1)
        sheets = sm.read_style(half)["sheets"]
        check("the half-stripped fixture has the field on one sheet, not the other",
              sheets[0]["stroke_width"] is not None
              and sheets[1]["stroke_width"] is None,
              repr([s["stroke_width"] for s in sheets]))
        msg = refuses_outline(half)
        # Asserted on the FIELD NAME, not on "style sheet" -- that phrase also
        # appears in the unrelated "has no text style sheet" error raised 21
        # lines away in the same function, so it could score the wrong refusal
        # as this one. Every other refusal here names its own message; this was
        # the one that did not.
        check("a write that lands on SOME sheets but not all is REFUSED",
              "mStrokeWidth" in msg and "style sheet" in msg,
              repr(msg[-70:]) if msg else "NOT REFUSED")
        # And the other direction: an intact multi-sheet template must still work.
        err = None
        try:
            sm.restyle(multi[0], os.path.join(tmp, "whole.mogrt"), stroke=True,
                       stroke_width=16, stroke_color=0x000000)
        except Exception as exc:          # noqa: BLE001
            err = exc
        both = sm.read_style(os.path.join(tmp, "whole.mogrt"))["sheets"] if not err else []
        check("...while an INTACT multi-sheet template restyles every sheet",
              err is None and all(s["stroke_width"] == 16 for s in both),
              repr(err) if err else repr([s["stroke_width"] for s in both]))

    # ---- the outline colour, which used to be a hardcoded dead end ---------
    check("outline_color picks black for white text",
          sm.outline_color(0xFFFFFF) == 0x000000)
    check("...white for black text", sm.outline_color(0x000000) == 0xFFFFFF)
    check("...black when the fill is unreadable", sm.outline_color(None) == 0)
    # The property that matters: it can never return the fill, which is the
    # condition restyle refuses and the panel has no control to escape.
    clash = [c for c in (0x000000, 0xFFFFFF, 0x808080, 0x7F7F7F, 0x123456,
                         0xFFFF00, 0x0000FF)
             if sm.outline_color(c) == c]
    check("...and NEVER returns the fill it was given", not clash,
          repr(["0x%06X" % c for c in clash]))

    # ---- the diagnostic escape hatch --------------------------------------
    # It exists so the matrix can BUILD its known-bad cell. Proved THROUGH the
    # matrix, not by calling restyle directly: what needs to work is the path the
    # Diagnostics button takes.
    mx = os.path.join(tmp, "mx_stroke")
    err = None
    try:
        _man, notes, _f = style_matrix.build(bold, mx, 1920, 29.97,
                                             "Arial", cell_set="stroke")
    except Exception as exc:              # noqa: BLE001
        notes, err = [], exc
    check("the matrix can BUILD the stroke strip end to end", err is None,
          repr(err))
    if notes:
        c7 = sm.read_style(os.path.join(mx, "matrix_07.mogrt"))["sheets"][0]
        check("...and cell 7 really is an outline the colour of the fill",
              c7["stroke_on"] is True and c7["stroke_color"] == c7["fill"],
              "stroke 0x%06X vs fill 0x%06X"
              % (c7["stroke_color"] or 0, c7["fill"] or 0))
        c8 = sm.read_style(os.path.join(mx, "matrix_08.mogrt"))
        check("...and cell 8 really is pushed off frame",
              c8["position"] is not None and c8["position"][1] > 1.0,
              repr(c8["position"]))
        # SS32: a label that was TYPED beside a value instead of READ OUT of it
        # is how a strip came back naming cells that were not what they said.
        widths = [sm.read_style(os.path.join(mx, "matrix_%02d.mogrt" % i))
                  ["sheets"][0]["stroke_width"] for i in (1, 2, 3, 4)]
        check("every ladder cell's label states the px it actually baked",
              all(("%d px" % w) in notes[i]["label"]
                  for i, w in zip((1, 2, 3, 4), widths)),
              repr([notes[i]["label"] for i in (1, 2, 3, 4)]))

    # ⛔ DERIVED, not hand-typed. check_panel_args already walks the import graph
    # to find what actually runs while Premiere is in front; a second hand-kept
    # list of the same thing drifts the day a module is added (01_traps.md SS17).
    #
    # 🔑 The derive earned itself immediately: the hand-typed triple it replaced
    # did not include style_mogrt.py, so it never asked the question about the
    # module where the flag LIVES. That one is excluded by name and for a stated
    # reason -- it declares the parameter and reads it -- and everything else on
    # the path must not mention it at all.
    DEFINES_IT = "style_mogrt.py"
    on_run_path = check_panel_args.runtime_modules(["run_job.py",
                                                    "preview_clip.py"])
    check("the escape hatch's own module is on the path and was not skipped",
          DEFINES_IT in on_run_path, repr(on_run_path))
    callers = [n for n in on_run_path if n != DEFINES_IT]
    leaked = [n for n in callers
              if "allow_invisible_stroke" in
              open(os.path.join(TOOLS_DIR, n), encoding="utf-8").read()]
    check("no module on the run path PASSES allow_invisible_stroke",
          not leaked, "%d caller(s) checked: %s" % (len(callers), leaked or "none"))

    # A width is a percent of the TEXT, so it has to survive the size slider.
    check("stroke_px scales with the text, and never rounds to nothing",
          (sm.stroke_px(205, 8) == 16 and sm.stroke_px(100, 8) == 8
           and sm.stroke_px(10, 0.1) == 1),
          "%s / %s / %s" % (sm.stroke_px(205, 8), sm.stroke_px(100, 8),
                            sm.stroke_px(10, 0.1)))
    # The two defaults that silently disagreed: argparse said 8.0 while
    # resolve_style said 0.0, which floors to the 1 px hairline restyle refuses.
    #
    # ⛔ THIS ASSERTION USED TO BE A TAUTOLOGY. It compared DEFAULT_STROKE_PCT to
    # `resolve_style.__defaults__[-1]`, and the signature IS `=DEFAULT_STROKE_PCT`
    # -- the same object compared to itself, under a comment about argparse that
    # it never touched. Setting argparse back to `default=0.0` left it green.
    #
    # 🔑 The property is not "the two numbers are equal", it is "there is only ONE
    # number". So assert that every parser SPELLS THE CONSTANT'S NAME rather than
    # a literal. A literal is the drift; equal literals are drift waiting to
    # happen. Read from source, the same way `required=True` is read next door in
    # check_panel_args.
    spelled = {}
    for script in ("run_job.py", "preview_clip.py"):
        src = open(os.path.join(TOOLS_DIR, script), encoding="utf-8").read()
        m = re.search(r'add_argument\(\s*"--stroke-pct".*?default=\s*([\w.]+)',
                      src, re.S)
        spelled[script] = m.group(1) if m else "NOT FOUND"
    check("no parser hardcodes the outline default; both name the constant",
          all(v.endswith("DEFAULT_STROKE_PCT") for v in spelled.values()),
          repr(spelled))

    section("10. every shipped template survives a full restyle")
    # ⛔ The outline is in this sweep, and it was not before. Section 9 proves the
    # write on ONE template -- and that one is the atypical one: Simple Web
    # Caption is 0x0 point text and the only one with a populated run (SS34,
    # SS42). Proving a new field only on the odd template out is not proving it.
    good = 0
    for t in templates:
        o = os.path.join(tmp, "all_" + os.path.basename(t))
        try:
            fill = sm.read_style(t)["sheets"][0]["fill"]
            sm.restyle(t, o, font="Lato-Regular", font_size=50,
                       position=(0.5, 0.9), scale=80, duration=2.0,
                       stroke=True, stroke_width=4,
                       stroke_color=sm.outline_color(fill),
                       fill_over_stroke=True)
            st = sm.read_style(o)
            sheet = st["sheets"][0]
            if (sheet["font"] == "Lato-Regular"
                    and st["position"] == (0.5, 0.9) and st["scale"] == 80.0
                    and sheet["stroke_on"] is True
                    and sheet["stroke_width"] == 4
                    # The outline must differ from the fill on EVERY template,
                    # or it is not an outline -- the property outline_color
                    # exists to guarantee and this is where it is exercised
                    # across all ten rather than on hand-picked values.
                    and sheet["stroke_color"] != sheet["fill"]
                    # And both copies must agree, on every template, not just
                    # the one that happens to have a second copy.
                    and sheet["effective_stroke_width"] == 4):
                good += 1
            else:
                print("   odd:", os.path.basename(t), st["position"], st["scale"],
                      sheet["stroke_on"], sheet["stroke_width"])
        except Exception as exc:      # noqa: BLE001
            print("   THREW:", os.path.basename(t), exc)
    check("all templates restyle correctly, outline included",
          good == len(templates), "%d/%d" % (good, len(templates)))

    section("11. duration must FLOOR to the frame count asked for")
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
