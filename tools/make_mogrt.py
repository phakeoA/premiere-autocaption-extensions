"""Stamp a .mogrt copy with a specific duration, so the placed clip is the right
length without being trimmed.

Why: on Premiere Pro 14.1 a placed clip's duration CANNOT be set by script --
TrackItem.end is read-only, TrackItem has no trim methods, and the QE DOM route
hard-crashed Premiere. But a .mogrt is a ZIP whose definition.json carries the
duration as a plain rational:

    sourceInfoLocalized.<locale>.duration = {"scale": 2000, "value": 7007}
    -> 7007 / 2000 = 3.5035 s, which matched the measured clip length exactly.

So do not place-then-trim: place a template that is already the right length.

STRIPPING IS OFF BY DEFAULT. Removing thumbnails and other-locale payloads takes a
template from 968 KB to 12 KB, and the duration still applied -- but captions were
never visible in that configuration and stripping was never ruled out as the
cause. Correctness first; the temp files are deleted either way.
"""

import json
import os
import sys
import zipfile

DEFINITION = "definition.json"


def _keep(name, strip):
    if not strip:
        return True
    if name.startswith("thumb"):
        return False
    if name.startswith("project_"):          # project_de_DE.prgraphic etc
        return False
    return True


def _apply_font(definition, font):
    """Patch the typeface into definition.json's per-control font block.

    Each clientControl carries a `fonteditinfo` with `fontEditValue` and capability
    flags; setting the value alone is not enough, `capPropFontEdit` gates it.
    UNPROVEN on 14.1 -- the fields are clearly the right ones but nothing has
    confirmed Premiere honours them.
    """
    touched = 0
    for control in definition.get("clientControls", []):
        info = control.get("fonteditinfo")
        if not isinstance(info, dict) or "fontEditValue" not in info:
            continue
        info["fontEditValue"] = font
        info["capPropFontEdit"] = True
        touched += 1
    return touched


def _apply_text(definition, text):
    """Write the caption text into the template itself.

    🔻 THIS EXISTS BECAUSE setValue() ON "Source Text" BREAKS THE GRAPHIC.
    Bisect result: a script-placed template renders fine untouched, and goes
    INVISIBLE the moment the text is written via
    components["AE.ADBE Text"].properties["Source Text"].setValue(str, true).
    Source Text is a structured text document, not a string -- which is why the
    unwritten value read back as a single stray character. Overwriting it with a
    bare string stores something getValue() echoes back happily and the renderer
    cannot lay out, so the clip draws nothing.

    definition.json's clientControls carry the same text as plain strings, one
    per locale, and Premiere honours edits there -- the duration field right
    beside it is already proven frame-exact.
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


def set_duration(src_mogrt, seconds, out_mogrt, fps=29.97002997, strip=False,
                 font=None, text=None):
    """Copy src_mogrt to out_mogrt with its duration rewritten to `seconds`.

    Premiere FLOORS a clip's duration to whole frames -- asking for 1.500 s at
    29.97 (44.96 frames) yielded 44 frames, a frame short, on all three test
    durations. Compensate by encoding half a frame past the intended count so the
    floor lands where we want.
    """
    if seconds <= 0:
        raise ValueError("duration must be positive, got %r" % (seconds,))
    if fps <= 0:
        raise ValueError("fps must be positive, got %r" % (fps,))

    with zipfile.ZipFile(src_mogrt, "r") as zin:
        names = zin.namelist()
        if DEFINITION not in names:
            raise ValueError("%s is not a .mogrt (no %s)" % (src_mogrt, DEFINITION))
        payload = {n: zin.read(n) for n in names}

    definition = json.loads(payload[DEFINITION].decode("utf-8"))
    locales = definition.get("sourceInfoLocalized", {})
    if not locales:
        raise ValueError("no sourceInfoLocalized in %s" % DEFINITION)

    frames = max(1, int(round(seconds * fps)))

    touched = []
    for locale, info in locales.items():
        dur = info.get("duration")
        if not isinstance(dur, dict) or "scale" not in dur:
            continue
        scale = dur["scale"]
        before = dur.get("value")
        # +0.5 frame so Premiere's floor lands on `frames`, not `frames - 1`.
        dur["value"] = int(round((frames + 0.5) / fps * scale))
        touched.append((locale, before, dur["value"], scale))

    if not touched:
        raise ValueError("found no writable duration field")

    fonts_touched = _apply_font(definition, font) if font else 0
    text_touched = _apply_text(definition, text) if text is not None else 0
    payload[DEFINITION] = json.dumps(definition).encode("utf-8")

    out_dir = os.path.dirname(os.path.abspath(out_mogrt))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    kept = [n for n in names if _keep(n, strip)]
    with zipfile.ZipFile(out_mogrt, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in kept:
            zout.writestr(name, payload[name])

    return touched, len(kept), len(names), fonts_touched, text_touched


def main():
    argv = [a for a in sys.argv[1:]
            if a not in ("--strip",)
            and not a.startswith("--font=")
            and not a.startswith("--text=")]
    strip = "--strip" in sys.argv
    if len(argv) not in (3, 4):
        print(__doc__)
        return 2
    src, seconds, out = argv[0], float(argv[1]), argv[2]
    fps = float(argv[3]) if len(argv) == 4 else 29.97002997
    font = text = None
    for a in sys.argv:
        if a.startswith("--font="):
            font = a.split("=", 1)[1]
        if a.startswith("--text="):
            text = a.split("=", 1)[1]
    touched, kept, total, fonts, texts = set_duration(src, seconds, out, fps,
                                                      strip, font, text)
    frames = int(round(seconds * fps))
    en = [t for t in touched if t[0] == "en_US"] or touched
    locale, before, after, scale = en[0]
    print("%s -> %s" % (os.path.basename(src), os.path.basename(out)))
    print("  want %.4f s = %d frames @ %.4f fps" % (seconds, frames, fps))
    print("  %s: %s -> %s (scale %s); floors to %d frames = %.4f s"
          % (locale, before, after, scale, frames, frames / fps))
    print("  kept %d/%d files%s" % (kept, total, " (stripped)" if strip else ""))
    if font:
        print("  font: %r into %d control(s)" % (font, fonts))
    if text is not None:
        print("  text: %r into %d control(s)" % (text, texts))
    print("  size: %d bytes" % os.path.getsize(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
