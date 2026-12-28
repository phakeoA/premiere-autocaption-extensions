"""Run every checker and sum the verdicts. One command, no remembering.

WHY

There are seven checkers, each written the day after a bug, each guarding a
different CLASS of defect -- and each had to be remembered individually. "I ran
the checker" came to mean "I ran the one I thought was relevant", which is how a
change to the panel shipped with the Python side unverified.

The list is derived from the directory, not hand-kept: any tools/check_*.py is
picked up the day it is added, and `font_metrics.py --selftest` is included by
name because it is a module that also calibrates itself.

    python tools/check_all.py [--quick]

--quick skips the ones that need the speech models and a real transcription run.
Exit 0 only if every one of them exits 0.
"""

import argparse
import glob
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

# Checkers that transcribe real audio on a GPU. Correct, but minutes not seconds.
SLOW = {"check_timing.py", "check_listening.py"}

# Modules that are not named check_* but do calibrate themselves.
EXTRA = [("font_metrics.py", ["--selftest"])]

WHAT_EACH_COVERS = {
    "check_jsx.py": "ES3 syntax + every ac*() call in host.jsx resolves",
    "check_panel_args.py": "panel<->Python flags, no console windows, "
                           "panel<->host.jsx names and reply shapes, element ids, "
                           "each control's slider/field/default agreeing",
    "check_contrast.py": "every colour pair in the panel, measured against WCAG",
    "check_style_mogrt.py": "the bake layer writes the bytes it means to",
    "check_caption_fit.py": "no caption is wider than its template's box",
    "check_timing.py": "no caption appears before the voice it belongs to",
    "check_words.py": "votes, letter timing, names, capitals, stars, line breaks and lone shouts, "
                      "on made-up sound",
    "check_listening.py": "a spoken test text comes back with its words, times and name "
                          "right (SKIPs without the extra models)",
    "check_panel_run.py": "the panel clicked through in a hidden browser with a stand-in "
                          "for Resolve: voices, names, stars, preview",
    "check_pop.py": "pop-in runs right under ES3 and cannot touch text, "
                    "clips or tracks",
    "check_resolve_host.py": "Resolve side vs a fake Resolve: caption frames, "
                             "footage never cleared, rollback, read-back, "
                             "the textplus manifests, main.js's call parser",
    "check_resolve_panel.py": "the panel run hidden under Resolve's own Electron, "
                              "through to resolve_host (SKIPs without Resolve)",
    "font_metrics.py": "string widths match a known Premiere render",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true",
                    help="skip checks that need the speech model")
    a = ap.parse_args()

    jobs = []
    for path in sorted(glob.glob(os.path.join(TOOLS, "check_*.py"))):
        name = os.path.basename(path)
        if name == "check_all.py":
            continue
        args = ["jsx/host.jsx", "js/main.js"] if name == "check_jsx.py" else []
        jobs.append((name, args))
    jobs.extend(EXTRA)

    failed, skipped = [], []
    print("%d checker(s)\n" % len(jobs))
    for name, args in jobs:
        if a.quick and name in SLOW:
            skipped.append(name)
            print("  SKIP %-22s %s" % (name, "(needs the speech model)"))
            continue
        started = time.time()
        proc = subprocess.run([sys.executable, os.path.join(TOOLS, name)] + args,
                              capture_output=True, text=True, cwd=ROOT)
        took = time.time() - started
        ok = proc.returncode == 0
        if not ok:
            failed.append(name)
        print("  %-4s %-22s %6.1fs  %s"
              % ("ok" if ok else "FAIL", name, took,
                 WHAT_EACH_COVERS.get(name, "")))
        if not ok:
            tail = (proc.stdout or "").strip().splitlines()[-12:]
            for line in tail:
                print("         | %s" % line)
            if proc.stderr.strip():
                print("         | stderr: %s" % proc.stderr.strip().splitlines()[-1])

    print()
    if skipped:
        # Never let a skip read as a pass. The whole point of this file is that
        # "the checks ran" should mean all of them.
        print("%d SKIPPED and therefore unverified: %s"
              % (len(skipped), ", ".join(skipped)))
    print("%d of %d passed" % (len(jobs) - len(failed) - len(skipped), len(jobs)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
