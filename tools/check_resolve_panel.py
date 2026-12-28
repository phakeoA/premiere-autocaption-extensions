"""Smoke-test the Resolve panel end to end, short of Resolve itself.

Runs index.html + js/main.js HIDDEN under DaVinci Resolve's own Electron (the
one that will host the plugin), with resolve/preload.js, through
tools/resolve_smoke/. That exercises the whole chain the plugin depends on:
Electron loads the panel, the preload marks it as Resolve, main.js spawns
pythonw, resolve_host.py re-runs itself with PYTHONHOME and loads Resolve's
fusionscript.dll, and the reply lands in the panel.

Two outcomes are accepted, and each asserts what it can:
  - Resolve CLOSED: the panel must be BLOCKED with resolve_host's own "Resolve is
    not answering" -- a message that only exists if every hop above worked.
  - Resolve OPEN: the panel must show its form with a Timeline line in the log.
Either way: the Resolve labels are applied, the Premiere-only sections are
hidden, and the page logs no JavaScript errors.

SKIPs (exit 0, and says so) when no Resolve install is found.

    python tools/check_resolve_panel.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import resolve_host                # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMOKE_APP = os.path.join(ROOT, "tools", "resolve_smoke")


def electron_path():
    try:
        _api, lib = resolve_host.resolve_paths()
    except resolve_host.HostError:
        return None
    exe = os.path.join(os.path.dirname(lib), "Electron", "electron.exe")
    return exe if os.path.isfile(exe) else None


def main():
    exe = electron_path()
    if not exe:
        print("SKIP  no DaVinci Resolve (with its Electron) on this machine")
        return 0
    work = tempfile.mkdtemp(prefix="autocaption_smoke_")
    out = os.path.join(work, "snapshot.json")
    try:
        env = dict(os.environ, AUTOCAPTION_SMOKE_OUT=out)
        try:
            subprocess.run([exe, SMOKE_APP], env=env, timeout=120,
                           capture_output=True, creationflags=0x08000000)
        except subprocess.TimeoutExpired:
            print("FAIL  the hidden panel did not quit within 120 s")
            return 1
        if not os.path.isfile(out):
            print("FAIL  the hidden panel wrote no snapshot")
            return 1
        s = json.load(open(out, encoding="utf-8"))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    problems = []

    def need(cond, msg):
        print(("ok    " if cond else "FAIL  ") + msg)
        if not cond:
            problems.append(msg)

    need(s.get("settled"), "the panel settled (blocked or form) instead of hanging")
    need(s.get("resolveFlag"), "the preload marked the page as Resolve")
    why, log = s.get("blockedWhy") or "", s.get("log") or ""
    if 'Timeline "' in log:
        # Resolve answered. Blocked is still right when the project has no Text+
        # template yet: that block names the one drag that clears it.
        need(not s.get("blocked") or "Text+" in why,
             "Resolve open: the form, or a block for a missing Text+ template only -- %r"
             % (why[:120] if s.get("blocked") else "form shown"))
        print("      tracks:    %s" % s.get("tracks"))
        print("      templates: %s" % s.get("templates"))
    else:
        need(s.get("blocked") and "Resolve is not answering" in why,
             "Resolve closed: blocked with resolve_host's own message -- %r" % why[:120])
    need(s.get("sources") == ["Whole timeline", "Clip under playhead", "Voice tracks, a colour each"],
         "Resolve source labels: %s" % s.get("sources"))
    need(s.get("bisectHidden") and s.get("existingHidden"),
         "the Premiere-only sections are hidden")
    need(s.get("highlightShown"), "the Resolve-only yellow-word controls are shown")
    look = s.get("look")
    if look is None:
        print("      (the form was blocked, so the Yellow-word look button was not pressed)")
    else:
        args = look.get("args") or []
        pairs = dict(zip(args[::2], args[1::2]))
        need(look.get("font") == "Arial Black" and look.get("stroke") and look.get("highlight")
             and pairs == {"--stroke": "on", "--size-pct": "6.3", "--stroke-pct": "10.5", "--y": "0.57"},
             "Yellow-word look sets the controls, and a run would send %s with the highlight %s"
             % (args, "on" if look.get("highlight") else "OFF"))
    # Electron prints this for every UNPACKAGED app whose page sets no
    # Content-Security-Policy, which Resolve's plugins are. The page is shared
    # with CEP, where a CSP is a load risk under file:// for no gain: it only
    # ever loads its own files. Anything else is a real warning.
    noise = "Electron Security Warning (Insecure Content-Security-Policy)"
    real = [m for m in s.get("messages") or [] if noise not in m]
    need(not real, "no console warnings or errors: %s" % real)
    print("\n%d problem(s)" % len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
