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

    The path is what matters now: PIL renders from a font FILE and cannot resolve
    a family name, so a list of names alone is useless to the renderer.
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
            # PIL reads TrueType/OpenType only; .fon bitmap fonts would throw.
            if not path.lower().endswith((".ttf", ".otf", ".ttc")):
                continue
            found.setdefault(name, path)
        winreg.CloseKey(key)
    return found


def main():
    fonts = families()
    names = sorted(fonts.keys(), key=lambda s: s.lower())
    sys.stdout.write(json.dumps({
        "ok": True,
        "count": len(names),
        "fonts": names,
        "paths": fonts,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
