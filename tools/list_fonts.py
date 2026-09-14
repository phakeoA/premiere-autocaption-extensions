"""List installed font families as JSON, for the panel's font dropdown.

Reads the registry rather than the Fonts folder: a file called "bebas.ttf" tells
you nothing about the family name Premiere expects, while the registry value name
("Bebas Neue (TrueType)") is the family name with a suffix to strip.

Both hives are read: HKLM holds system fonts, HKCU holds per-user installs, which
is where fonts installed without admin rights end up.

Usage:
    python list_fonts.py [--bold-only]
"""

import json
import struct
import sys

FONTS_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"

# Suffixes the registry appends to the family name.
SUFFIXES = (" (TrueType)", " (OpenType)", " (All res)", " (VGA res)",
            " (8514/a res)", " (120dpi)", " (96dpi)")

# Weight/style words that mean this entry is a variant of a family already listed.
VARIANTS = ("thin", "extralight", "ultralight", "light", "semilight", "medium",
            "semibold", "demibold", "extrabold", "ultrabold", "black", "heavy",
            "italic", "oblique", "condensed", "narrow", "expanded")


def families():
    """Map family name -> font file path.

    The path is what matters: the PostScript name a .mogrt stores lives inside the
    font FILE, so the panel's family name has to be resolved to a path before it
    can be resolved to anything Premiere will honour.
    """
    try:
        import winreg
    except ImportError:
        return {}

    import os
    sysdir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    userdir = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                           "Microsoft", "Windows", "Fonts")

    found = {}
    for hive, base in ((winreg.HKEY_LOCAL_MACHINE, sysdir),
                       (winreg.HKEY_CURRENT_USER, userdir)):
        try:
            key = winreg.OpenKey(hive, FONTS_KEY)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name, value, _kind = winreg.EnumValue(key, i)
            except OSError:
                break
            i += 1
            for suf in SUFFIXES:
                if name.endswith(suf):
                    name = name[: -len(suf)]
                    break
            name = name.split(",")[0].strip()
            if not name or name.startswith("@"):      # @-prefixed are vertical CJK
                continue
            # HKCU entries are usually absolute; HKLM entries are bare filenames.
            path = value if os.path.isabs(value) else os.path.join(base, value)
            if not os.path.isfile(path):
                alt = os.path.join(sysdir, os.path.basename(value))
                if not os.path.isfile(alt):
                    continue
                path = alt
            # sfnt formats only; a .fon bitmap font has no readable name table.
            if not path.lower().endswith((".ttf", ".otf", ".ttc")):
                continue
            found.setdefault(name, path)
        winreg.CloseKey(key)
    return found


# ---------------------------------------------------------------------------
# PostScript names
#
# The registry gives FAMILY names ("Bebas Neue"). A .mogrt's mStyleSheet.mFontName
# wants the POSTSCRIPT name ("BebasNeue-Regular"). They are different strings, and
# baking the wrong one is a silent no-op -- exactly the failure the old
# definition.json font patch had.
#
# The PostScript name is nameID 6 in the font file's own `name` table, so read it
# from the file the registry already pointed us at.
# ---------------------------------------------------------------------------

def _sfnt_offsets(data):
    """Byte offsets of each font in the file. A .ttc holds several."""
    if data[:4] == b"ttcf":
        count = struct.unpack(">I", data[8:12])[0]
        return list(struct.unpack(">%dI" % count, data[12:12 + 4 * count]))
    return [0]


def _name_record(data, base, want_id):
    """nameID `want_id` from one sfnt's name table, or None."""
    num_tables = struct.unpack(">H", data[base + 4:base + 6])[0]
    for i in range(num_tables):
        rec = base + 12 + i * 16
        if data[rec:rec + 4] != b"name":
            continue
        tbl = struct.unpack(">I", data[rec + 8:rec + 12])[0]
        count, str_off = struct.unpack(">HH", data[tbl + 2:tbl + 6])
        best = None
        for j in range(count):
            r = tbl + 6 + j * 12
            pid, eid, _lid, nid, length, off = struct.unpack(">HHHHHH", data[r:r + 12])
            if nid != want_id:
                continue
            raw = data[tbl + str_off + off: tbl + str_off + off + length]
            try:
                text = raw.decode("utf-16-be" if pid == 3 else "latin-1")
            except UnicodeDecodeError:
                continue
            text = text.replace("\x00", "").strip()
            if not text:
                continue
            # Windows (platform 3) records win; Mac (platform 1) is the fallback.
            if pid == 3:
                return text
            best = best or text
        return best
    return None


def postscript_name(path):
    """PostScript name of a font file, or None if it cannot be read.

    Returns None rather than guessing: a fabricated name would bake cleanly into
    a template and then render as the wrong typeface with nothing to show for it.
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        for base in _sfnt_offsets(data):
            name = _name_record(data, base, 6)
            if name:
                return name
    except (OSError, struct.error, IndexError):
        pass
    return None


def path_for_postscript(ps_name):
    """PostScript name -> font file, or None. The inverse of postscript_name().

    Needed to measure a TEMPLATE's own typeface: a .mogrt stores
    "BebasNeue-Regular", not "Bebas Neue", and the registry is keyed by family.
    Without this, a run that overrides only the SIZE has no face to measure and
    has to fall back to a character count -- which is the shipping bug of
    01_traps.md SS34.

    Scans until it matches rather than building the whole map: the answer is
    usually the first or second family tried, and the full sweep costs 590 file
    reads for a table thrown away at the end of the process.
    """
    if not ps_name:
        return None
    for path in families().values():
        if postscript_name(path) == ps_name:
            return path
    return None


def postscript_for_family(family, fallbacks=()):
    """Family name -> PostScript name, trying `fallbacks` if it cannot resolve.

    The one place that turns what the panel shows ("Bebas Neue") into what a
    .mogrt stores ("BebasNeue-Regular"). Returns None if nothing resolves, so the
    caller decides whether that is survivable -- baking a family name is a silent
    no-op, which is the failure this exists to prevent.
    """
    installed = families()
    for name in [family] + list(fallbacks):
        if not name:
            continue
        path = installed.get(name)
        found = postscript_name(path) if path else None
        if found:
            return found
    return None


def main():
    fonts = families()
    names = sorted(fonts.keys(), key=lambda s: s.lower())
    postscript = {}
    for family, path in fonts.items():
        ps = postscript_name(path)
        if ps:
            postscript[family] = ps
    sys.stdout.write(json.dumps({
        "ok": True,
        "count": len(names),
        # Families whose PostScript name could not be read are listed but absent
        # from `postscript`; the panel must not offer those for baking.
        "fonts": names,
        "paths": fonts,
        "postscript": postscript,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
