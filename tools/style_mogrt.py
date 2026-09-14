"""Read and write the styling that lives INSIDE a .mogrt.

A .mogrt is a ZIP. Inside it, `project.prgraphic` is ANOTHER ZIP, holding a
gzipped .prproj, which is plain XML. That XML is where the graphic really lives:

    caption.mogrt                        ZIP
    |-- definition.json                  Essential Graphics contract: duration,
    |                                    client text, framesize
    `-- project.prgraphic                ZIP
        `-- PPro_Mogrts_....prproj       gzip -> XML  <- THE ACTUAL GRAPHIC

In that XML:

    <PointComponentParam><Name>Position</Name>
      <StartKeyframe>-91445760000000000,0.5,0.5,0,...   normalized, plain floats
    <VideoComponentParam><Name>Scale</Name>
      <StartKeyframe>-91445760000000000,100.,0,...      percent, plain float
    <ArbVideoComponentParam><Name>Source Text</Name>
      <StartKeyframeValue Encoding="base64" BinaryHash="...">   <- the style sheet

That last blob is the "structured text document" from 01_traps.md SS1, and it is
readable: an 8-byte little-endian byte-length prefix followed by UTF-16LE JSON.
It carries mFontName (a POSTSCRIPT name, not a family name), mFontSize, mText,
the text box, colours and the shadow.

    WHY THIS FILE EXISTS INSTEAD OF setValue()
    Everything here is BAKED into the template before Premiere ever sees it, the
    same proven way text and duration already are. Nothing writes a property on a
    placed clip. See 01_traps.md SS1 for what happens when you do.

BinaryHash, and the risk it carries
-----------------------------------
`StartKeyframeValue` carries BinaryHash="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
which decodes to 16 bytes:

    [ 12 bytes of digest ][ 4 bytes big-endian = len(blob) + 12 ]

The length half is certain -- it holds for all 25 text params across Adobe's 10
shipped templates. The digest half is deterministic from content (two identical
blobs in different templates carry the same hash) but does NOT match md5, sha1,
sha256, blake2, crc/adler combinations or truncations of any of them, over the
blob, the body, or the base64 text: 19 candidates x 25 samples, zero hits.

So a rewritten blob gets a correct length and a STALE digest. Whether Premiere
validates that digest is UNKNOWN and is not knowable from the file alone.

    -> Position and Scale never touch the blob and are unaffected either way.
    -> Font, font size and the text box do, and are the only fields at risk.
    -> tools/style_matrix.py isolates exactly this, one variable per cell.

    HONESTY NOTE about "only when you use it". At the module level a caption that
    changes no blob field never touches the blob. That is NOT true of the pipeline
    as run_job.py drives it: a portrait sequence rebuilds the comp, which rescales
    the text box and the font size, so a real run rewrites the blob on EVERY
    caption. The escape is narrow and worth knowing -- a sequence whose size
    already matches the template needs none of it.

Nothing in this module asks Premiere to render. Passing its round-trip tests
proves the plumbing is faithful; it does NOT prove a caption is visible.
"""

import base64
import binascii
import decimal
import gzip
import io
import json
import math
import os
import re
import struct
import zipfile

# Adobe compressed these at zlib level 6 (the zlib default). Python's gzip
# module defaults to 9, which produces a valid but DIFFERENT stream.
_ZLIB_LEVEL = 6

DEFINITION = "definition.json"
PRGRAPHIC = "project.prgraphic"

_KFV_RE = re.compile(
    r'(<StartKeyframeValue\s+Encoding="base64"\s+BinaryHash=")([^"]+)(">)(.*?)(</StartKeyframeValue>)',
    re.S)


class StyleError(Exception):
    pass


# --------------------------------------------------------------------------
# zip / gzip plumbing
# --------------------------------------------------------------------------

def _read_zip(data_or_path):
    """Return an ordered list of (name, bytes). Order is preserved on write so a
    repack with no edits is byte-identical.

    A missing or corrupt archive raises StyleError, not FileNotFoundError or
    BadZipFile. Templates are chosen from a filesystem scan and can be deleted,
    renamed or hand-authored between the scan and the run, so "this is not a
    readable .mogrt" is an ordinary outcome that callers should be able to handle
    by catching this module's own error -- rather than by importing zipfile to
    enumerate the ways a read can fail.
    """
    src = data_or_path if isinstance(data_or_path, (bytes, bytearray)) else None
    try:
        zf = zipfile.ZipFile(io.BytesIO(src) if src is not None else data_or_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        where = "<%d bytes>" % len(src) if src is not None else data_or_path
        raise StyleError("%s is not a readable .mogrt (%s)" % (where, exc))
    try:
        return [(n, zf.read(n)) for n in zf.namelist()]
    except (OSError, zipfile.BadZipFile) as exc:
        raise StyleError("%s is a damaged .mogrt (%s)" % (data_or_path, exc))
    finally:
        zf.close()


def _write_zip(entries, template=None):
    """Rebuild a zip, carrying each entry's original metadata across.

    `template` is the source archive. Without it Python stamps today's date,
    create_system 0 and its own attribute bits, so a repack differs from Adobe's
    archive in ways that have nothing to do with the edit. Copying the metadata
    keeps the diff down to the bytes we actually meant to change -- which is the
    only way "the repack broke it" and "the edit broke it" stay distinguishable.
    """
    infos = {}
    if template is not None:
        src = io.BytesIO(template) if isinstance(template, (bytes, bytearray)) \
            else template
        with zipfile.ZipFile(src, "r") as zf:
            infos = dict((zi.filename, zi) for zi in zf.infolist())

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries:
            old = infos.get(name)
            if old is None:
                info = zipfile.ZipInfo(name)
                info.compress_type = zipfile.ZIP_DEFLATED
            else:
                info = zipfile.ZipInfo(name, date_time=old.date_time)
                info.compress_type = old.compress_type
                info.create_system = old.create_system
                info.create_version = old.create_version
                info.extract_version = old.extract_version
                info.external_attr = old.external_attr
                info.internal_attr = old.internal_attr
                info.extra = old.extra
            zf.writestr(info, payload, compresslevel=_ZLIB_LEVEL)
    return buf.getvalue()


def _gunzip(raw):
    return gzip.decompress(raw).decode("utf-8")


def _gzip(text, template=None):
    """Recompress to the SAME BYTES Adobe produced, when the text is unchanged.

    Two things are needed for that, and both were wrong at first:

    - **Level 6, not 9.** `gzip.compress()` defaults to level 9, which produced a
      stream 89 bytes shorter than Adobe's. Level 6 with the default strategy
      reproduces Adobe's deflate stream exactly, on every shipped template.
    - **The original 10-byte header.** Premiere wrote mtime 0 and OS 0x13; Python
      would stamp the current time and OS 255.

    Getting this exact is not cosmetic. It is what lets the diagnostic strip tell
    "the repack broke it" apart from "the edit broke it": with a faithful repack,
    an unchanged rebuild is byte-identical, so anything that then breaks is the
    edit.
    """
    body = gzip.compress(text.encode("utf-8"), compresslevel=_ZLIB_LEVEL, mtime=0)
    # Splice only when the source header is a bare 10 bytes. FLG != 0 means
    # optional fields follow (FEXTRA/FNAME/FCOMMENT) and the header is longer, so
    # copying the first 10 bytes would corrupt the stream rather than match it.
    if (template is not None and len(template) >= 10 and len(body) >= 10
            and template[:3] == b"\x1f\x8b\x08" and template[3] == 0):
        body = template[:10] + body[10:]
    return body


# --------------------------------------------------------------------------
# the Source Text blob
# --------------------------------------------------------------------------

def decode_blob(blob):
    """8-byte LE byte-length prefix, then UTF-16LE JSON. None if it is not that."""
    if len(blob) < 10:
        return None
    declared = struct.unpack("<Q", blob[:8])[0]
    if declared != len(blob) - 8:
        return None                      # not a text param (other Arb params exist)
    try:
        body = blob[8:].decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    body = body.rstrip("\x00")
    try:
        return json.loads(body)
    except ValueError:
        return None


_CTX17 = decimal.Context(prec=17, rounding=decimal.ROUND_HALF_UP)


def _f17(value):
    """17 significant digits, rounding ties AWAY FROM ZERO, %g-style.

    `"%.17g" % x` is not this. Adobe's `mShadowAngle` is exactly
    171.869903564453125 -- an exact tie at the 17th digit -- and Adobe writes
    `...13` while Python writes `...12`, because C rounds half-up here and
    Python rounds half-to-even. One digit, but it changes the blob length and
    therefore the BinaryHash, on 6 of Adobe's 10 templates.

    Decimal(float) is the exact binary value, so this rounds the real number
    rather than a decimal approximation of it.
    """
    if not math.isfinite(value):
        return repr(value)
    q = _CTX17.create_decimal(decimal.Decimal(value))
    adj = q.adjusted()
    if -5 < adj < 17:                        # %g uses fixed notation in this band
        s = format(q, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
    else:
        mant, _, exp = format(q, "e").partition("e")
        if "." in mant:
            mant = mant.rstrip("0").rstrip(".")
        s = mant + "e" + exp
    # A float parsed from JSON came from a literal with a '.' or an exponent, so
    # it has to serialise back to one or it changes type on the next read.
    if not any(c in s for c in ".eE"):
        s += ".0"
    return s


def _dumps(obj):
    """Serialise the way Adobe does, byte for byte.

    `json.dumps` is NOT good enough here. Python writes the shortest float that
    round-trips (`54.13385772705078`); Adobe writes 17 significant digits
    (`54.133857727050781`). Same double, different bytes -- and different bytes
    mean a different blob length, a different BinaryHash, and a diff against the
    stock template that is pure noise.

    Verified byte-exact against all 13 style sheets in Adobe's 10 templates.
    """
    if isinstance(obj, bool):                 # before int: bool IS an int
        return "true" if obj else "false"
    if obj is None:
        return "null"
    if isinstance(obj, int):
        return str(obj)
    if isinstance(obj, float):
        return _f17(obj)
    if isinstance(obj, str):
        return json.dumps(obj, ensure_ascii=False)
    if isinstance(obj, list):
        return "[" + ",".join(_dumps(v) for v in obj) + "]"
    if isinstance(obj, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _dumps(v)
                              for k, v in obj.items()) + "}"
    raise StyleError("cannot serialise %r" % type(obj))


def encode_blob(doc):
    """Inverse of decode_blob. Byte-exact on unmodified input -- the self-test
    asserts that, because a re-serialisation that quietly reformats floats or
    reorders keys would be a silent corruption of every template."""
    payload = _dumps(doc).encode("utf-16-le")
    return struct.pack("<Q", len(payload)) + payload


def _hash_attr(old_attr, blob):
    """Keep the 12-byte digest, rewrite the 4-byte length half.

    The length half is provably len(blob)+12. The digest half cannot be computed
    (see the module docstring), so it is carried over unchanged and goes stale the
    moment the blob differs.
    """
    try:
        raw = binascii.unhexlify(old_attr.replace("-", ""))
    except (binascii.Error, ValueError):
        return old_attr
    if len(raw) != 16:
        return old_attr
    raw = raw[:12] + struct.pack(">I", len(blob) + 12)
    h = binascii.hexlify(raw).decode("ascii")
    return "%s-%s-%s-%s-%s" % (h[0:8], h[8:12], h[12:16], h[16:20], h[20:32])


def _map_source_text(xml, mutate):
    """Apply `mutate(doc)` to every base64 param that decodes as a style sheet.

    Returns (xml, seen, changed). The two counts are NOT the same thing and
    conflating them was a bug: a write whose value already matches leaves the
    document untouched, which is a successful no-op, not a missing field. The
    caller needs `seen` to tell "this template has no text layer" from "nothing
    needed changing".

    Skipping the re-encode when nothing changed also keeps the blob -- and its
    BinaryHash -- exactly as Adobe wrote it whenever we had nothing to say.

    Some templates carry more than one text layer, and some carry Arb params that
    are not text at all; those are left alone rather than guessed at.
    """
    seen, changed = [0], [0]

    def repl(m):
        head, oldhash, mid, b64, tail = m.groups()
        blob = base64.b64decode(re.sub(r"\s+", "", b64))
        doc = decode_blob(blob)
        if doc is None or "mTextParam" not in doc:
            return m.group(0)
        seen[0] += 1
        before = json.dumps(doc, sort_keys=True)
        mutate(doc)
        if json.dumps(doc, sort_keys=True) == before:
            return m.group(0)
        newblob = encode_blob(doc)
        changed[0] += 1
        return (head + _hash_attr(oldhash, newblob) + mid +
                base64.b64encode(newblob).decode("ascii") + tail)

    return _KFV_RE.sub(repl, xml), seen[0], changed[0]


def _stylesheets(xml):
    out = []
    for m in _KFV_RE.finditer(xml):
        blob = base64.b64decode(re.sub(r"\s+", "", m.group(4)))
        doc = decode_blob(blob)
        if doc is not None and "mTextParam" in doc:
            out.append(doc)
    return out


def _sheet_get(doc, key, default=None):
    """Most style sheet entries wrap their value as {"mParamValues": [[0, v]]},
    but a few (mText) are stored bare. Return either, or the reader silently
    reports None for a field that is actually set."""
    node = doc["mTextParam"]["mStyleSheet"].get(key, default)
    if isinstance(node, dict) and node.get("mParamValues"):
        return node["mParamValues"][0][1]
    return node


def _sheet_set(doc, key, value):
    """Write one style-sheet field. True if it landed, False if there is no such
    field to write -- which is the signal restyle's honesty rule keys on.

    ⚠️ SYMMETRICAL WITH _sheet_get, and that is a fix. The reader deliberately
    handles a value stored BARE as well as wrapped; the writer handled only the
    wrapped form and returned False for the other. On its own that was a quiet
    no-op. Once restyle started REFUSING a write that lands nowhere, it became a
    hard failure: a template storing any character-style key bare would kill the
    whole job, per caption, after transcription and after the .srt -- for a field
    read_style happily reports a value for. No shipped template does this; a
    user's own .mogrt is the exposure, and an asymmetry between a getter and its
    setter is the kind that is only ever found from the outside.
    """
    sheet = doc["mTextParam"]["mStyleSheet"]
    node = sheet.get(key)
    if isinstance(node, dict) and node.get("mParamValues"):
        node["mParamValues"][0][1] = value
        return True
    if key in sheet:
        sheet[key] = value
        return True
    return False


# --------------------------------------------------------------------------
# mDefaultRun -- the SECOND copy of the character style
# --------------------------------------------------------------------------
#
# ⚠️ MEASURED 2026-09-14 across all 10 shipped templates (13 style sheets).
# `mTextParam.mDefaultRun` is a list of runs, each carrying an `mStyleParam` that
# repeats the same character style the sheet holds -- font, size, tracking, fill
# and stroke. Twelve of the thirteen sheets ship it EMPTY; `Simple Web Caption`
# ships one populated run, and its values agree with the sheet exactly.
#
# Which copy the renderer reads is NOT known, and guessing is how this project
# lost two architectures (01_traps.md SS1). What IS known is that letting the two
# disagree creates a field that reads back correctly from the sheet while the
# render uses the other copy -- the exact silent-no-op shape that has cost this
# project four separate bugs. So every style write goes to BOTH, and the question
# of which one wins never has to be answered.
#
# 🔻 Note the run stores colour as three FLOAT channels, 0..1, not as the sheet's
# packed integer. The only two colours this panel writes are black (0) and white
# (0xFFFFFF), which are identical under any channel order, so the R<<16|G<<8|B
# convention below is safe for them and UNVERIFIED for anything else.

_RUN_COLOR_CHANNELS = {
    "mFillColor":   ("mFillRed", "mFillGreen", "mFillBlue"),
    "mStrokeColor": ("mStrokeRed", "mStrokeGreen", "mStrokeBlue"),
}


def _run_params(doc):
    """Every mStyleParam in mDefaultRun. Empty for 12 of Adobe's 13 sheets."""
    out = []
    for run in doc["mTextParam"].get("mDefaultRun") or []:
        if isinstance(run, dict) and isinstance(run.get("mStyleParam"), dict):
            out.append(run["mStyleParam"])
    return out


def _style_set(doc, key, value):
    """Write one character-style field to the sheet AND to every default run.

    Only keys the run ALREADY carries are touched. Adding a field Adobe did not
    write is a larger change than leaving it alone, and this exists to prevent
    divergence, not to introduce structure.
    """
    wrote = _sheet_set(doc, key, value)
    channels = _RUN_COLOR_CHANNELS.get(key)
    for param in _run_params(doc):
        if channels:
            if all(c in param for c in channels):
                v = int(value)
                for c, shift in zip(channels, (16, 8, 0)):
                    # Adobe writes a full channel as the INT `1`, not `1.0`, and
                    # _dumps preserves the distinction -- so an integral channel
                    # has to stay an int or writing white back over white would
                    # change the blob's bytes for nothing.
                    ch = ((v >> shift) & 0xFF) / 255.0
                    param[c] = int(ch) if ch == int(ch) else ch
        elif key in param:
            param[key] = value
    return wrote


def _style_get(doc, key, default=None):
    """The value that will RENDER: the default run's copy where one exists (it is
    the more specific of the two), otherwise the sheet's."""
    channels = _RUN_COLOR_CHANNELS.get(key)
    for param in _run_params(doc):
        if channels and all(c in param for c in channels):
            return sum(int(round(param[c] * 255)) << shift
                       for c, shift in zip(channels, (16, 8, 0)))
        if not channels and key in param:
            return param[key]
    return _sheet_get(doc, key, default)


# --------------------------------------------------------------------------
# transform params (plain XML - no blob, no hash, no risk)
# --------------------------------------------------------------------------

_PARAM_RE = re.compile(
    r'<(PointComponentParam|VideoComponentParam)\b[^>]*ObjectID="(\d+)"[^>]*>(.*?)</\1>',
    re.S)
_NAME_RE = re.compile(r"<Name>([^<]*)</Name>")
_KF_RE = re.compile(r"<StartKeyframe>([^<]*)</StartKeyframe>")


def find_param(xml, param_name, index=0):
    """Locate the `index`-th transform param called `param_name`.

    Returns (object_id, fields, start, end) where `fields` are the comma-separated
    StartKeyframe values (fields[0] is the keyframe time) and start/end bound the
    keyframe text inside `xml`. None if there is no such param.

    Index 0 (the default) is the CLIP-level Motion transform -- verified as exactly
    `0.5,0.5,0,0,0,0,0,0,5,4,0,0,0,0` in all 10 shipped templates -- and it is the
    one that moves the caption within the frame.

    Index 1 is the template's own INNER text-layer offset, which a designer set
    (Bold Web Caption: `0.036, -0.154`). Normally leave it alone: it is the
    template's layout. It is reachable because that offset is a suspect in the
    2026-09-14 finding that the usable range of index 0 stops between y=0.60 and
    y=0.70, well above where captions belong.

    Two things this exists to prevent, both of which bit the first version:

    1. **Names are NOT unique.** `Position` appears twice in most templates and
       FIVE times in Classic/Modern/Simple Broadcast, so "the Position param" is
       not a thing -- which one, is.
    2. **The search must be bounded to one element.** Scanning
       `<Name>X</Name>.*?<StartKeyframe>` across the document means that if the
       element declaring X has no keyframe, the match runs on into an unrelated
       later param and silently rewrites THAT. Matching the enclosing element
       first makes that impossible.

    Read and write both go through here, so they cannot disagree about which
    param they mean -- which they previously could, in a way no round-trip test
    could detect, because both were wrong in the same direction.
    """
    seen = 0
    for m in _PARAM_RE.finditer(xml):
        body = m.group(3)
        name = _NAME_RE.search(body)
        if not name or name.group(1) != param_name:
            continue
        kf = _KF_RE.search(body)
        if not kf:
            continue
        if seen != index:
            seen += 1
            continue
        base = m.start(3)
        return (int(m.group(2)), kf.group(1).split(","),
                base + kf.start(1), base + kf.end(1))
    return None


def count_params(xml, param_name):
    """How many transform params share this name. More than one is normal, and is
    exactly why find_param documents which it picks."""
    n = 0
    for m in _PARAM_RE.finditer(xml):
        name = _NAME_RE.search(m.group(3))
        if name and name.group(1) == param_name:
            n += 1
    return n


def read_transform(xml, param_name, n_values, index=0):
    """The first `n_values` numeric fields of a param, as floats."""
    found = find_param(xml, param_name, index)
    if not found:
        return None
    _oid, fields, _s, _e = found
    if len(fields) < 1 + n_values:
        return None
    return tuple(float(f.rstrip(".")) for f in fields[1:1 + n_values])


def patch_transform(xml, param_name, values, index=0):
    """Rewrite a param's leading numeric fields. Raises if the param is absent,
    because a silent no-op here means a slider that does nothing."""
    found = find_param(xml, param_name, index)
    if not found:
        raise StyleError("no transform param named %r at index %d"
                         % (param_name, index))
    oid, fields, start, end = found
    if len(fields) < 1 + len(values):
        raise StyleError("%s has %d fields, need %d"
                         % (param_name, len(fields), 1 + len(values)))
    for i, v in enumerate(values):
        fields[1 + i] = _xmlnum(v)
    return xml[:start] + ",".join(fields) + xml[end:], oid


def _xmlnum(value):
    """Format a keyframe value.

    Deliberately NOT _f17. That function exists to reproduce Adobe's bytes exactly
    inside the blob, where a single differing digit changes the length and the
    BinaryHash. Here we are authoring a new value, so there is nothing to
    reproduce -- and 17 digits turns a requested 0.78 into `0.78000000000000003`,
    which is noise in every diff for no benefit.

    Shortest round-trip instead: the same double, written the way Adobe writes its
    own simple values (`0.5`). Integral values keep Adobe's trailing-dot form.
    """
    f = float(value)
    return ("%d." % int(f)) if f == int(f) else repr(f)


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------

def read_style(mogrt_path):
    """Report the styling currently baked into a .mogrt."""
    outer = dict(_read_zip(mogrt_path))
    if PRGRAPHIC not in outer:
        raise StyleError("%s has no %s" % (mogrt_path, PRGRAPHIC))
    inner = _read_zip(outer[PRGRAPHIC])
    xml = _gunzip(inner[0][1])

    info = {"sheets": [], "position": None, "scale": None, "framesize": None,
            "client_text": None}

    for doc in _stylesheets(xml):
        tp = doc["mTextParam"]
        info["sheets"].append({
            "text": _sheet_get(doc, "mText"),
            "font": _sheet_get(doc, "mFontName"),
            "size": _sheet_get(doc, "mFontSize"),
            "fill": _sheet_get(doc, "mFillColor"),
            "stroke_on": _sheet_get(doc, "mStrokeVisible"),
            # ⚠️ EVERY shipped template ships mStrokeColor WHITE and mFillColor
            # WHITE, with mStrokeVisible false. So flipping the toggle alone
            # draws a white outline around white text: a feature that is
            # invisible BY CONSTRUCTION, and would read as "the toggle is
            # broken". restyle() refuses that combination rather than shipping
            # it (see the stroke guards there).
            "stroke_width": _sheet_get(doc, "mStrokeWidth"),
            "stroke_color": _sheet_get(doc, "mStrokeColor"),
            # false = the stroke is painted OVER the fill, so half its width
            # eats inward into the letterform. Every template ships false.
            "fill_over_stroke": _sheet_get(doc, "mFillOverStroke"),
            # What will actually RENDER, which is the default run's copy where
            # one exists. Reported separately so a divergence between the two
            # copies is visible rather than inferred.
            "effective_stroke_on": _style_get(doc, "mStrokeVisible"),
            "effective_stroke_width": _style_get(doc, "mStrokeWidth"),
            # The colour the GUARD decides on, so the reader can show the
            # divergence it acts on. Without it the checker had to reach past
            # read_style into _run_params and hand-read mStrokeRed/Green/Blue.
            "effective_stroke_color": _style_get(doc, "mStrokeColor"),
            "effective_fill": _style_get(doc, "mFillColor"),
            "run_params": len(_run_params(doc)),
            # (mWidth, mHeight) of the PARAGRAPH box, in this template's own comp
            # pixels. Text wider than mWidth wraps; lines past mHeight are not
            # drawn. (0, 0) means point text -- no box, so nothing to overflow.
            "box": (tp.get("mWidth"), tp.get("mHeight")),
            # Adobe tracking, 1/1000 em, added to EVERY character. Bold Web
            # Caption sets 20, worth ~4 px per character at 205 px -- enough to
            # decide whether a caption fits, so the width budget needs it.
            "tracking": _sheet_get(doc, "mTracking") or 0,
        })

    info["position"] = read_transform(xml, "Position", 2)
    scale = read_transform(xml, "Scale", 1)
    info["scale"] = scale[0] if scale else None

    # Which param each value came from, and how many share the name. The test
    # asserts on these: without them a round-trip check passes just as happily
    # when read and write agree on the WRONG param (01_traps.md SS10).
    pos, sca = find_param(xml, "Position"), find_param(xml, "Scale")
    info["position_oid"] = pos[0] if pos else None
    info["scale_oid"] = sca[0] if sca else None
    info["n_position_params"] = count_params(xml, "Position")

    if DEFINITION in outer:
        d = json.loads(outer[DEFINITION].decode("utf-8"))
        loc = d.get("sourceInfoLocalized", {})
        if loc:
            fs = list(loc.values())[0].get("framesize", {}).get("size")
            if fs:
                info["framesize"] = (fs.get("x"), fs.get("y"))
        # The caption text lives HERE, not in the blob's mText. Reporting both
        # keeps the distinction visible: sheets[*]["text"] is the template's own
        # placeholder and should stay untouched on every run.
        for control in d.get("clientControls", []):
            value = control.get("value")
            if isinstance(value, dict) and value.get("strDB"):
                info["client_text"] = value["strDB"][0].get("str")
                break
    return info


def _apply_text(definition, text):
    """Write the caption into definition.json's client controls, all locales.

    THIS is the proven text route, and it deliberately does NOT touch the Source
    Text blob. Text is set on every caption of every run, so routing it through
    the blob would put a stale BinaryHash on all 38 captions and convert the one
    path known to work into an unproven one.

    Consequence worth keeping: a caption that does not change font or size never
    touches the blob at all, so the new styling adds risk only when it is used.
    """
    touched = 0
    for control in definition.get("clientControls", []):
        value = control.get("value")
        if not isinstance(value, dict) or "strDB" not in value:
            continue
        for entry in value["strDB"]:
            entry["str"] = text
        touched += 1
    return touched


def _apply_duration(definition, seconds, fps):
    """Rewrite the clip length, in every locale that carries one.

    Premiere FLOORS a clip to whole frames: 1.500 s at 29.97 (44.96 frames) came
    out 44 frames, a frame short, on all three test durations. Encoding half a
    frame past the intended count puts the floor where we want it.
    (01_traps.md SS5 -- and compare durations in FRAMES, never seconds.)
    """
    if seconds <= 0:
        raise StyleError("duration must be positive, got %r" % (seconds,))
    if fps <= 0:
        raise StyleError("fps must be positive, got %r" % (fps,))
    frames = max(1, int(round(seconds * fps)))
    touched = []
    for locale, info in definition.get("sourceInfoLocalized", {}).items():
        dur = info.get("duration")
        if not isinstance(dur, dict) or "scale" not in dur:
            continue
        before = dur.get("value")
        dur["value"] = int(round((frames + 0.5) / fps * dur["scale"]))
        touched.append((locale, before, dur["value"], dur["scale"]))
    return touched


def font_px(height, size_pct):
    """Caption size in pixels, as a percent of frame HEIGHT.

    Percent, never pixels: 205 px is right on a 1920-tall frame, enormous at 480
    and invisible at 4K. (03_decisions.md, resolution independence.)

    ⛔ This REPLACED fit_to_frame(), which also rebuilt the comp to the sequence
    size and rescaled the text box. That was reverted 2026-09-14 after matrix v6:
    the rebuild alone "looks off" and the rebuild plus a larger size renders
    NOTHING, while the same size without it renders fine. It had been added on
    reasoning -- a 1783 px text box in a 1080 px frame ought to overflow -- and
    never on a look. Premiere fits the native comp itself, correctly.
    (01_traps.md SS29.)
    """
    return max(1, int(round(height * size_pct / 100.0)))


def outline_color(fill):
    """The outline colour for a caption whose text fill is `fill`.

    Black, unless the text itself is dark -- then white.

    ⛔ THIS REPLACED A HARDCODED BLACK, and the reason is a dead end the panel
    could not have escaped. Every colour this module writes has to differ from
    the fill or it is not an outline (see restyle's guard), and the panel has no
    colour control to offer. On a template with dark text, a hardcoded black
    raised a StyleError telling the user to "pass stroke_color" -- advice with no
    control behind it, thrown per-caption AFTER transcription and after the .srt
    was written. Deriving the colour deletes the error path instead of wording it
    better: there is no template for which this returns the fill.

    Rec. 709 luma on the packed 0xRRGGBB int. The threshold only has to separate
    "dark text" from "light text", so its exact value is not load-bearing.
    """
    if fill is None:
        return 0x000000
    v = int(fill)
    r, g, b = (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF
    return 0xFFFFFF if (0.2126 * r + 0.7152 * g + 0.0722 * b) < 128 else 0x000000


def stroke_px(font_size, stroke_pct):
    """Outline width in pixels, as a percent of the TEXT size.

    Percent of the text, not of the frame and not an absolute pixel count, for
    the same reason font_px() exists: the one number has to mean the same thing
    at 480p and at 4K. Tying it to the text rather than the frame is the stronger
    form -- it also survives the size slider, so an outline chosen at 10.7 % still
    looks like the same outline at 5 %, instead of swallowing the letters.

    ⚠️ What a given width LOOKS like is not settled. Adobe's text stroke is
    centred on the glyph outline, so with the fill painted on top only half the
    width shows; the panel's range is deliberately wide and the preview clip --
    a real clip Premiere renders -- is what answers it.
    """
    return max(1, int(round(font_size * stroke_pct / 100.0)))


def restyle(src_mogrt, out_mogrt, duration=None, fps=29.97002997, text=None,
            font=None, font_size=None, position=None, scale=None,
            frame_size=None, box_scale=None, inner_position=None,
            stroke=None, stroke_width=None, stroke_color=None,
            fill_over_stroke=None, allow_invisible_stroke=False):
    """Write a .mogrt with everything applied in ONE pass.

    duration    seconds; frame-floor compensated  -> definition.json
    text        caption string                    -> definition.json (proven)
    font        PostScript name, "BebasNeue-Regular" NOT "Bebas Neue"  -> blob
                ⛔ REQUIRES font_size alongside it; alone it renders invisible.
    font_size   points, replaces mFontSize                             -> blob
    box_scale   multiply the text box mWidth/mHeight                   -> blob
    stroke      True/False, the outline on or off -> blob (mStrokeVisible)
                ⛔ REQUIRES stroke_width when True: every template ships
                mStrokeWidth 1, a hairline that is invisible at caption sizes.
    stroke_width  outline width in the template's own comp pixels      -> blob
    stroke_color  packed 0xRRGGBB. ⛔ Required when turning the stroke ON,
                because every shipped template's stroke is ALREADY the same
                white as its fill -- see the guard below.
    fill_over_stroke  True paints the fill on top, so only the outer half of the
                stroke shows; False (every template's stock) paints the stroke
                over the fill, where half the width eats into the letterform.
    allow_invisible_stroke  ⛔ DIAGNOSTIC ONLY. Bakes a stroke the same colour as
                the fill, which is the bug the guard below exists to refuse. It
                is here so the style matrix can BUILD its known-bad cell: a
                harness that cannot produce the failure it detects has not been
                shown to detect it (01_traps.md SS10). Nothing on the run path
                may pass it, and check_style_mogrt.py asserts that.
    position    (x, y) normalized, (0.5, 0.5) is centre     -> prgraphic XML
    scale       percent, 100 is native                      -> prgraphic XML
    inner_position  (x, y) offset of the template's OWN text layer, 0,0 = no
                offset. Normally leave alone -- it is the template's layout.
    frame_size  (w, h), the sequence's real size            -> definition.json

    Which layer each field lands in is the whole risk model: only the blob fields
    invalidate BinaryHash (see the module docstring), so duration, text, position
    and scale are safe regardless of whether Premiere validates it.

    Raises StyleError if a requested field cannot be found, rather than returning
    a report the caller has to inspect. A slider that silently does nothing is the
    failure mode this module exists to prevent.

    With every argument None this is a byte-identical copy -- the control case the
    style matrix needs.
    """
    outer = _read_zip(src_mogrt)
    if PRGRAPHIC not in [n for n, _ in outer]:
        raise StyleError("%s has no %s" % (src_mogrt, PRGRAPHIC))

    # position/scale carry the ObjectID written, not a count, so the report says
    # WHICH param moved rather than merely that something did.
    report = {"blobs": 0, "position": None, "scale": None, "framesize": 0,
              "text": 0, "duration": [], "inner_position": None,
              "stroke": None, "stroke_width": None, "stroke_color": None,
              "byte_identical": False}

    # ⛔ MEASURED 2026-09-14, landscape matrix v7: writing mFontName WITHOUT also
    # writing mFontSize renders an INVISIBLE caption. Cell 6 (font + 116 px) drew
    # fine; cell 8 (the same font, size not written) drew nothing -- and since the
    # LARGER one is the one that worked, overflow is ruled out.
    #
    # The mechanism is unknown and is not guessed at here. What is certain is that
    # the failure is SILENT, which is the exact class of bug that cost this project
    # two architecture rewrites. So it is refused loudly instead.
    if font is not None and font_size is None:
        raise StyleError(
            "writing font without font_size renders an invisible caption "
            "(measured, 01_traps.md SS30). Pass font_size as well.")

    # ⛔ The stroke's two invisibility traps, refused rather than shipped. Both
    # are the same shape as the font/font_size one above: the write succeeds, the
    # value reads back, and nothing appears on screen.
    #
    #   1. WIDTH. Every shipped template carries mStrokeWidth 1. One pixel of
    #      outline on 205 px text is not a caption outline, it is a rounding
    #      error -- so `stroke=True` alone would look exactly like a dead toggle.
    #   2. COLOUR. Every shipped template carries mStrokeColor WHITE and
    #      mFillColor WHITE. Turning the stroke on without changing the colour
    #      draws a white outline around white text. The check is against the
    #      EFFECTIVE fill rather than a hardcoded white, so it also catches a
    #      custom template with a black fill and a black stroke.
    if stroke and stroke_width is None:
        raise StyleError(
            "turning the stroke on without stroke_width leaves the template's "
            "1 px hairline, which is invisible at caption sizes. Pass "
            "stroke_width as well.")
    if stroke and stroke_width is not None and stroke_width <= 0:
        raise StyleError("stroke_width must be positive, got %r" % (stroke_width,))

    # Every character-style write this call is making, as one list, IN THE ORDER
    # IT MUST HAPPEN: colour and width before visibility, so the invisible-stroke
    # guard below sees the state the caption will really render in.
    #
    # 🔻 A list rather than six `if x is not None` branches, because the refusal
    # after the writes has to cover ALL of them uniformly. Six branches meant six
    # chances to add a field and forget to check whether it landed -- and the one
    # this project shipped was exactly that.
    writes = [(key, value) for key, value in (
        ("mFontName", font),
        ("mFontSize", font_size),
        ("mStrokeColor", None if stroke_color is None else int(stroke_color)),
        ("mStrokeWidth", stroke_width),
        ("mFillOverStroke",
         None if fill_over_stroke is None else bool(fill_over_stroke)),
        ("mStrokeVisible", None if stroke is None else bool(stroke)),
    ) if value is not None]

    touched_stroke = any(v is not None for v in (stroke, stroke_width,
                                                 stroke_color, fill_over_stroke))
    wants_blob = bool(writes) or box_scale is not None
    wants_xml = (wants_blob or position is not None or scale is not None
                 or inner_position is not None)
    wants_def = any(v is not None for v in (frame_size, duration, text))

    out_dir = os.path.dirname(os.path.abspath(out_mogrt))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    if not wants_xml and not wants_def:
        # Copy the bytes rather than re-deflating them. A rebuild produces an
        # equivalent file with different compression metadata, and the matrix
        # needs a control that is byte-identical, not merely equivalent --
        # otherwise "the repack broke it" and "the edit broke it" are the same
        # observation.
        with open(src_mogrt, "rb") as fh:
            data = fh.read()
        with open(out_mogrt, "wb") as fh:
            fh.write(data)
        report["byte_identical"] = True
        return report

    newouter = []
    for name, payload in outer:
        if name == PRGRAPHIC and wants_xml:
            inner = _read_zip(payload)
            iname, iraw = inner[0]
            xml = _gunzip(iraw)

            if wants_blob:
                landed = dict((key, 0) for key, _v in writes)
                applied = []

                def mutate(doc):
                    for key, value in writes:
                        if _style_set(doc, key, value):
                            landed[key] += 1
                    if box_scale is not None:
                        tp = doc["mTextParam"]
                        for k in ("mWidth", "mHeight"):
                            if isinstance(tp.get(k), (int, float)):
                                tp[k] = int(round(tp[k] * box_scale))
                    # ⚠️ Gated on THIS call having touched the stroke. Without
                    # the gate, a custom template that already carries an
                    # invisible stroke would make every unrelated size write
                    # raise -- a guard that fires on a condition the caller did
                    # not create is a guard that gets switched off.
                    if (touched_stroke and not allow_invisible_stroke
                            and _style_get(doc, "mStrokeVisible")):
                        sc = _style_get(doc, "mStrokeColor")
                        fc = _style_get(doc, "mFillColor")
                        if sc is not None and sc == fc:
                            raise StyleError(
                                "the outline is the same colour as the text "
                                "fill (0x%06X), so it would not read as an "
                                "outline at all -- it would just thicken the "
                                "letters. Pass a stroke_color that differs "
                                "from the fill." % sc)
                    # EVIDENCE: what the document HOLDS once the writes are in,
                    # read back through the same accessor the renderer's copy
                    # would be read through. See report["stroke"] below.
                    applied.append((_style_get(doc, "mStrokeVisible"),
                                    _style_get(doc, "mStrokeWidth"),
                                    _style_get(doc, "mStrokeColor")))

                xml, seen, report["blobs"] = _map_source_text(xml, mutate)
                if not seen:
                    raise StyleError("%s has no text style sheet" % src_mogrt)

                # 🔑 THE HONESTY RULE, AND IT APPLIES TO EVERY FIELD.
                # `_sheet_set` returns False and writes NOTHING when the key is
                # absent, so a template whose sheet omits mStrokeWidth used to
                # come back reporting a 16 px outline it never received. That is
                # SS1's bug -- a write that does not throw, reporting success --
                # and it was never stroke-specific: font and font_size could
                # vanish the same way and nothing checked. Refusing here covers
                # all of them at once, which is the point of driving the writes
                # off one list instead of six hand-written branches.
                # ⚠️ `n < seen`, NOT `not n`. Three shipped templates carry TWO
                # style sheets, and the first version of this rule only refused a
                # field that landed on NONE of them. A field present on one sheet
                # and absent on the other counted as landed, so half a caption
                # got a 16 px outline and half got none -- reported as success.
                # MEASURED on a Classic Broadcast fixture, not reasoned about.
                #
                # 🔑 The rule is "every sheet the template has", because the
                # sheets are all one caption. A partial restyle is not a smaller
                # success, it is a caption styled two different ways.
                missing = sorted(key for key, n in landed.items() if n < seen)
                if missing:
                    raise StyleError(
                        "%s: %s reached only %d of this template's %d style "
                        "sheet(s), so the caption would render styled two "
                        "different ways"
                        % (src_mogrt, ", ".join(missing),
                           min(landed[k] for k in missing), seen))
                if touched_stroke and applied:
                    (report["stroke"], report["stroke_width"],
                     report["stroke_color"]) = applied[0]

            if position is not None:
                xml, report["position"] = patch_transform(
                    xml, "Position", [position[0], position[1]])
            if scale is not None:
                xml, report["scale"] = patch_transform(xml, "Scale", [scale])
            if inner_position is not None:
                xml, report["inner_position"] = patch_transform(
                    xml, "Position", list(inner_position), index=1)

            payload = _write_zip([(iname, _gzip(xml, iraw))] + inner[1:],
                                 template=payload)

        elif name == DEFINITION and wants_def:
            d = json.loads(payload.decode("utf-8"))

            if duration is not None:
                report["duration"] = _apply_duration(d, duration, fps)
                if not report["duration"]:
                    raise StyleError("%s has no writable duration" % src_mogrt)
            if text is not None:
                report["text"] = _apply_text(d, text)
                if not report["text"]:
                    raise StyleError("%s has no text client control" % src_mogrt)
            if frame_size is not None:
                for info in d.get("sourceInfoLocalized", {}).values():
                    fs = info.get("framesize")
                    if isinstance(fs, dict) and isinstance(fs.get("size"), dict):
                        fs["size"]["x"] = int(frame_size[0])
                        fs["size"]["y"] = int(frame_size[1])
                        report["framesize"] += 1
                if not report["framesize"]:
                    raise StyleError("%s has no framesize" % src_mogrt)

            payload = json.dumps(d, separators=(",", ":"),
                                 ensure_ascii=False).encode("utf-8")

        newouter.append((name, payload))

    with open(out_mogrt, "wb") as fh:
        fh.write(_write_zip(newouter, template=src_mogrt))
    return report


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        print(p)
        print(json.dumps(read_style(p), indent=2, ensure_ascii=False))
