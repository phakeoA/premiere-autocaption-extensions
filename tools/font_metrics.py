"""Measure how wide a string will actually be, in the font Premiere will use.

WHY THIS EXISTS

The caption box in every stock template is a PARAGRAPH box: `mWidth` x `mHeight`
in the template's own comp pixels. Text wider than `mWidth` wraps at a word
boundary, and anything past `mHeight` is clipped away. At the stock font size the
box holds one line and everything is fine; raise the font size and the same
caption wraps to a second line that is never drawn. That is the whole of the
"captions are truncated" bug (01_traps.md SS34).

A CHARACTER COUNT CANNOT EXPRESS THIS. Arial Black and Bebas Neue at the same
point size differ by more than 2x in width -- which is exactly the variable that
made matrix v8 fail to reproduce the bug (SS33). "24 characters" is a property of
one font at one size, not a property of captions.

So: read the advance widths out of the font file and add them up. The file is
already located and opened by list_fonts.postscript_name(), which reads the
`name` table from the same sfnt; this reads `head`, `hhea`, `hmtx` and `cmap`.

CALIBRATION (the reason to trust a number at all)

Measured against the one observation that is known from the running app --
01_traps.md SS34, matrix v9, Arial Black at the pipeline's 205 px:

    "THE QUICK BROWN" was placed; the screen showed "THE QUICK".

    width("THE QUICK")        ~1350 px  <= 1783  fits on line 1
    width("THE QUICK BROWN")  ~2280 px  >  1783  wraps; line 2 is clipped

The model predicts the observed break, at the observed word. `selftest()` asserts
it, along with the wrapping of the other cells in that matrix run.

WHAT THIS DELIBERATELY DOES NOT MODEL

  - GPOS kerning pairs. `mKerning` is 0 in all ten shipped templates, so pair
    kerning is off and there is nothing to model. If a template ever turns it on,
    real kerning is almost always NEGATIVE, so this over-estimates -- captions
    come out shorter than they had to be, never wider than the box.
  - Ligatures. `mLigatures` is False in all ten.
  - Hinting and subpixel rounding, worth well under a pixel per glyph.

Over-estimating is the safe direction and is chosen on purpose: a caption that
fits with room to spare is a smaller defect than one that is silently cut in half.

Usage:
    python font_metrics.py <font-file> <size-px> "TEXT" ... [--tracking N] [--limit PX]
    python font_metrics.py --selftest
"""

import argparse
import os
import struct
import sys


class FontError(Exception):
    pass


# ---------------------------------------------------------------------------
# sfnt tables
# ---------------------------------------------------------------------------

def _offsets(data):
    """Byte offset of each font in the file. A .ttc holds several."""
    if data[:4] == b"ttcf":
        count = struct.unpack(">I", data[8:12])[0]
        return list(struct.unpack(">%dI" % count, data[12:12 + 4 * count]))
    return [0]


def _table_dir(data, base):
    n = struct.unpack(">H", data[base + 4:base + 6])[0]
    out = {}
    for i in range(n):
        rec = base + 12 + i * 16
        off, length = struct.unpack(">II", data[rec + 8:rec + 16])
        out[data[rec:rec + 4]] = (off, length)
    return out


def _cmap(data, off):
    """Unicode codepoint -> glyph id, from the best available cmap subtable.

    Prefers (3,10) and (3,1) -- the Windows Unicode subtables Premiere itself
    uses -- then the platform-independent ones. Formats 4, 6 and 12 cover every
    font Windows will install; anything else raises rather than returning a
    partial map, because a silently empty map measures every string as zero wide
    and would report that everything fits.
    """
    n = struct.unpack(">H", data[off + 2:off + 4])[0]
    best, best_rank = None, -1
    for i in range(n):
        rec = off + 4 + i * 8
        pid, eid, sub = struct.unpack(">HHI", data[rec:rec + 8])
        rank = {(3, 10): 4, (3, 1): 3, (0, 4): 2, (0, 3): 1, (0, 6): 0}.get(
            (pid, eid), -1)
        if rank > best_rank:
            best, best_rank = off + sub, rank
    if best is None:
        raise FontError("no usable cmap subtable")

    fmt = struct.unpack(">H", data[best:best + 2])[0]
    out = {}
    if fmt == 4:
        seg2 = struct.unpack(">H", data[best + 6:best + 8])[0]
        seg = seg2 // 2
        ends = struct.unpack(">%dH" % seg, data[best + 14:best + 14 + seg2])
        sp = best + 14 + seg2 + 2
        starts = struct.unpack(">%dH" % seg, data[sp:sp + seg2])
        dp = sp + seg2
        deltas = struct.unpack(">%dh" % seg, data[dp:dp + seg2])
        rp = dp + seg2
        ranges = struct.unpack(">%dH" % seg, data[rp:rp + seg2])
        for i in range(seg):
            for cp in range(starts[i], min(ends[i], 0xFFFF) + 1):
                if ranges[i] == 0:
                    gid = (cp + deltas[i]) & 0xFFFF
                else:
                    at = rp + i * 2 + ranges[i] + (cp - starts[i]) * 2
                    if at + 2 > len(data):
                        continue
                    gid = struct.unpack(">H", data[at:at + 2])[0]
                    if gid:
                        gid = (gid + deltas[i]) & 0xFFFF
                if gid:
                    out[cp] = gid
    elif fmt == 6:
        first, count = struct.unpack(">HH", data[best + 6:best + 10])
        gids = struct.unpack(">%dH" % count, data[best + 10:best + 10 + count * 2])
        for i, gid in enumerate(gids):
            if gid:
                out[first + i] = gid
    elif fmt == 12:
        ngroups = struct.unpack(">I", data[best + 12:best + 16])[0]
        for i in range(ngroups):
            rec = best + 16 + i * 12
            lo, hi, gid = struct.unpack(">III", data[rec:rec + 12])
            for cp in range(lo, min(hi, lo + 0x10000) + 1):
                out[cp] = gid + (cp - lo)
    else:
        raise FontError("cmap format %d is not supported" % fmt)
    return out


class Font(object):
    """Advance widths for one face, in font units, plus the units-per-em."""

    def __init__(self, path, index=0):
        try:
            self._load(path, index)
        except struct.error as exc:
            # A truncated or malformed sfnt is a bad FONT, not a programming
            # error in the caller. Normalising it here means callers catch one
            # exception type instead of leaking struct.error across the boundary.
            raise FontError("%s is not a readable font file (%s)"
                            % (os.path.basename(path), exc))

    def _load(self, path, index):
        with open(path, "rb") as fh:
            data = fh.read()
        bases = _offsets(data)
        if index >= len(bases):
            raise FontError("%s has no face %d" % (path, index))
        tbl = _table_dir(data, bases[index])
        for tag in (b"head", b"hhea", b"hmtx", b"cmap"):
            if tag not in tbl:
                raise FontError("%s is missing the %s table"
                                % (os.path.basename(path), tag.decode()))

        head = tbl[b"head"][0]
        hhea = tbl[b"hhea"][0]
        hmtx = tbl[b"hmtx"][0]
        self.units_per_em = struct.unpack(">H", data[head + 18:head + 20])[0] or 1000
        n_hmetrics = struct.unpack(">H", data[hhea + 34:hhea + 36])[0]
        self._advances = [struct.unpack(">H", data[hmtx + i * 4:hmtx + i * 4 + 2])[0]
                          for i in range(n_hmetrics)]
        if not self._advances:
            raise FontError("%s has an empty hmtx table" % os.path.basename(path))
        self._cmap = _cmap(data, tbl[b"cmap"][0])
        self.path = path

    def _advance(self, codepoint):
        """Advance in font units. Glyphs past hmtx's last entry share that final
        advance -- that is what the format means, not a lookup failure."""
        gid = self._cmap.get(codepoint)
        if gid is None:
            gid = self._cmap.get(ord("?"), 0)
        if gid < len(self._advances):
            return self._advances[gid]
        return self._advances[-1]

    def width(self, text, size, tracking=0.0):
        """Rendered width of ONE line, in the same pixel space as `size`.

        `tracking` is Adobe's, in 1/1000 em -- the stock Bold Web Caption sets 20,
        which at 205 px adds 4.1 px to EVERY character. Dropping it under-measures
        a 15-character caption by about 60 px, and under-measuring is the one
        direction that puts text back outside the box.
        """
        if not text:
            return 0.0
        units = sum(self._advance(ord(ch)) for ch in text)
        px = units * float(size) / self.units_per_em
        return px + len(text) * float(tracking) / 1000.0 * float(size)


# ---------------------------------------------------------------------------
# wrapping -- what the text engine does to a line that does not fit
# ---------------------------------------------------------------------------

def wrap(text, font, size, limit, tracking=0.0):
    """Break `text` into the lines a paragraph box of `limit` px would produce.

    Greedy word wrap, as the AE/Premiere text engine does it: a word that does not
    fit starts a new line, and a single word wider than the box stays on its own
    line and overflows rather than being split mid-word. That last case is why
    `fits_on_one_line` cannot always be satisfied by chunking alone.
    """
    lines, current = [], ""
    for word in text.split():
        candidate = (current + " " + word) if current else word
        if current and font.width(candidate, size, tracking) > limit:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def fits_on_one_line(text, font, size, limit, tracking=0.0):
    return font.width(text, size, tracking) <= limit


def max_size_for(text, font, limit, tracking=0.0):
    """Largest whole-pixel font size at which `text` still fits `limit`."""
    unit = font.width(text, 1.0, tracking)
    if unit <= 0:
        return None
    return int(limit / unit)


class LineBudget(object):
    """One caption line's worth of room: a font, a size, a pixel limit, tracking.

    It is CALLABLE, and that is the point: `chunk.chunk_words(fits=budget)` takes
    a plain `text -> bool` predicate, so this object drops straight in with no
    adapter. The chunker never learns what a .mogrt is, and this module never
    learns what a caption is.

    Everything about "how long may a caption be" lives here, in one object built
    once per run. Before this, the answer was a `max_chars` integer that two of
    the chunker's three passes did not consult at all.
    """

    def __init__(self, font, size, limit, tracking=0.0):
        self.font = font
        self.size = float(size)
        self.limit = float(limit)
        self.tracking = float(tracking)

    def __call__(self, text):
        return self.font.width(text, self.size, self.tracking) <= self.limit

    fits = __call__

    def narrowed(self, share):
        return LineBudget(self.font, self.size, self.limit * share, self.tracking)

    def width(self, text):
        return self.font.width(text, self.size, self.tracking)

    def wrap(self, text):
        return wrap(text, self.font, self.size, self.limit, self.tracking)

    def max_size(self, text):
        """Largest size at which `text` fits, for the one case chunking cannot
        solve: a single word wider than the whole box."""
        return max_size_for(text, self.font, self.limit, self.tracking)

    def describe(self):
        """A sample of what actually fits, for the panel log. A budget nobody can
        see is a budget nobody can question."""
        probe = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        n = 0
        while n < len(probe) and self(probe[:n + 1]):
            n += 1
        return "%.0f px box, ~%d characters at %.0f px" % (self.limit, n, self.size)


# ---------------------------------------------------------------------------
# calibration
# ---------------------------------------------------------------------------

# 01_traps.md SS34: matrix v9, Arial Black, the pipeline's own 205 px, into the
# Bold Web Caption box. The USER reported cell 0 -- "THE QUICK BROWN" -- showing
# as "THE QUICK", and every other cell but the known-bad one "rendering short".
_CAL_FONT = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "ariblk.ttf")
_CAL_SIZE = 205
_CAL_BOX = 1783
_CAL_TRACKING = 20

_CAL_CELLS = [
    # (text, the first line the screen should show)
    ("THE QUICK BROWN", "THE QUICK"),
    ("THE QUICK BROWN FOX", "THE QUICK"),
    ("THE QUICK BROWN FOX JUMPS", "THE QUICK"),
    ("EXTRAORDINARILY COMPLICATED", "EXTRAORDINARILY"),
    ("A AN IT IS ON", "A AN IT IS ON"),          # short enough: nothing lost
]


def selftest():
    """Assert the model against the one run whose outcome is known from Premiere.

    A width model that has never been checked against the app is a guess with
    decimal places. This is the known-good/known-bad pairing 01_traps.md SS10
    asks for: the short cell must survive whole, and the reported cell must break
    at the reported word -- while the SAME caption at the stock size must not
    break at all, or the model would be blaming size for something else.
    """
    if not os.path.isfile(_CAL_FONT):
        print("SKIP  calibration font not installed: %s" % _CAL_FONT)
        return 0

    font = Font(_CAL_FONT)
    bad = 0
    print("calibration: Arial Black %d px into a %d px box, tracking %d"
          % (_CAL_SIZE, _CAL_BOX, _CAL_TRACKING))
    for text, expected in _CAL_CELLS:
        lines = wrap(text, font, _CAL_SIZE, _CAL_BOX, _CAL_TRACKING)
        ok = lines[0] == expected
        bad += 0 if ok else 1
        print("  %-4s %-29r -> %-18r  (%d line(s), %.0f px)"
              % ("ok" if ok else "FAIL", text, lines[0], len(lines),
                 font.width(lines[0], _CAL_SIZE, _CAL_TRACKING)))
        if not ok:
            print("       expected first line %r" % expected)

    stock = wrap("THE QUICK BROWN FOX", font, 105, _CAL_BOX, _CAL_TRACKING)
    if len(stock) != 1:
        print("  FAIL the known-good case wraps at the stock size: %r" % (stock,))
        bad += 1
    else:
        print("  ok   the same caption at the stock 105 px fits on one line")

    print("%d failure(s)" % bad)
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("font", nargs="?")
    ap.add_argument("size", nargs="?", type=float)
    ap.add_argument("text", nargs="*")
    ap.add_argument("--tracking", type=float, default=0.0)
    ap.add_argument("--limit", type=float, default=None)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest or not a.font:
        return selftest()

    font = Font(a.font)
    print("%s  unitsPerEm=%d" % (os.path.basename(a.font), font.units_per_em))
    for text in a.text:
        w = font.width(text, a.size, a.tracking)
        note = ""
        if a.limit:
            note = "  ->  %s" % wrap(text, font, a.size, a.limit, a.tracking)
        print("  %8.1f px  %r%s" % (w, text, note))
    return 0


if __name__ == "__main__":
    sys.exit(main())
