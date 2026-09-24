"""The pop-in path of jsx/host.jsx: run it, and fence what it may touch.

WHY

Pop-in is the one feature that writes to clips the panel did NOT just place --
captions that have usually been corrected by hand already. So two things have
to hold, and this file checks both:

1. THE LOGIC IS RIGHT. tools/check_pop.js loads the real host.jsx under Windows
   Script Host's JScript -- an ES3 engine like ExtendScript's, with no JSON and
   no .map, so the code runs in the language it ships in (01_traps.md 4: a
   checker running a newer language than the target is not a checker) -- and
   drives it against a mock of Premiere's ComponentParam: the curve, the pivot,
   which keys count as ours, the key writer, and scan/apply/remove end to end.
   Every rule there has a known-bad case beside it.

2. IT CANNOT REACH WHAT IT MUST NOT. A static fence over every function the pop
   path calls: no Source Text (01_traps.md 1, the bug that cost this project
   the most), no clip removal, no track clearing. The mock would only notice
   those on the inputs it happens to feed; the fence notices them in the code.

⚠️ What neither proves: that Premiere RENDERS the keys. Only scrubbing a real
timeline does that -- which is why the panel has "Test at playhead".

    python tools/check_pop.py
"""

import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.path.join(ROOT, "jsx", "host.jsx")
HARNESS = os.path.join(ROOT, "tools", "check_pop.js")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_jsx  # noqa: E402  (strip_noise: the one comment/string stripper)

# The panel's entry points for captions ALREADY on a track. Everything they
# reach is walked from here, so a helper added tomorrow is fenced tomorrow.
ENTRY = ("acPopScan", "acPopApply", "acPopRemove", "acResizeApply")

FORBIDDEN = [
    (re.compile(r"Source Text"), "names Source Text (01_traps.md 1)"),
    (re.compile(r"\.remove\s*\("), "removes a clip"),
    (re.compile(r"\bacClearTrack\b|\bacRollback\b"), "clears a track"),
    (re.compile(r"\bimportMGT\b"), "places a clip"),
]

_DEF = re.compile(r"\bfunction\s+(ac[A-Za-z0-9_]*)\s*\([^)]*\)\s*\{")
_CALL = re.compile(r"(?<![.\w$])(ac[A-Za-z0-9_]*)\s*\(")


def bodies(src):
    """{name: (literal, code)} for every top-level ac* function. Braces are
    balanced on the fully stripped text, so a brace in a comment or string
    cannot end a body. `literal` keeps string literals and drops comments."""
    code = check_jsx.strip_noise(src)
    literal = check_jsx.strip_noise(src, keep_strings=True)
    out = {}
    for m in _DEF.finditer(code):
        depth, i = 0, m.end() - 1
        while i < len(code):
            if code[i] == "{":
                depth += 1
            elif code[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        # Strings KEPT for the forbidden-pattern scan -- a literal such as
        # "Source Text" is exactly what it looks for -- but comments dropped:
        # the first run flagged acPopProblem() for "clearing a track" because
        # a comment in it says "see acClearTrack". Fully stripped for calls.
        out[m.group(1)] = (literal[m.end():i], code[m.end():i])
    return out


def reachable(fns, entry=ENTRY):
    seen, todo = set(), list(entry)
    while todo:
        name = todo.pop()
        if name in seen or name not in fns:
            continue
        seen.add(name)
        todo.extend(_CALL.findall(fns[name][1]))
    return seen


def fence(src):
    fns = bodies(src)
    missing = [e for e in ENTRY if e not in fns]
    if missing:
        return ["entry point(s) %s not found -- the fence is guarding nothing"
                % ", ".join(missing)], set()
    reach = reachable(fns)
    problems = []
    for name in sorted(reach):
        for pat, what in FORBIDDEN:
            if pat.search(fns[name][0]):
                problems.append("%s() is on the pop path and %s" % (name, what))
    return problems, reach


def calibrate():
    """The fence must fire on each thing it forbids, reached INDIRECTLY."""
    # Stubs built FROM the entry list, so a new entry point cannot leave this
    # calibration testing a file the real fence would reject outright -- which
    # is what happened the day acResizeApply was added.
    base = "function %s(t) { return acPopHelper(t); }\n" % ENTRY[0]
    base += "".join("function %s(t) { return '{}'; }\n" % e for e in ENTRY[1:])
    cases = [
        'var p = acParamOf(c, "Source Text"); p.setValue("x");',
        "clips[0].remove(false, false);",
        "acClearTrack(t);",
        "seq.importMGT(m, 0, t, 0);",
    ]
    out = []
    for body in cases:
        src = base + "function acPopHelper(t) { %s return '{}'; }\n" % body
        if not fence(src)[0]:
            out.append("the fence missed: %s" % body)
    # Clean code that MENTIONS the forbidden names in a comment must pass: the
    # first real run failed acPopProblem() over "see acClearTrack" in prose.
    clean = base + ("function acPopHelper(t) { /* see acClearTrack, Source "
                    "Text */ return '{}'; }\n")
    if fence(clean)[0]:
        out.append("the fence fired on clean code: %s" % fence(clean)[0])
    return out


def main():
    problems = 0

    for why in calibrate():
        print("FAIL  CALIBRATION: %s" % why)
        problems += 1

    src = open(HOST, encoding="utf-8").read()
    fenced, reach = fence(src)
    for why in fenced:
        print("FAIL  %s" % why)
    problems += len(fenced)
    if not fenced:
        print("ok    %d function(s) on the pop path; none touches Source Text, "
              "removes a clip, clears a track or places one" % len(reach))

    cscript = shutil.which("cscript")
    if not cscript:
        # Not a skip. A checker that cannot run has not checked anything.
        print("FAIL  cscript (Windows Script Host) not found -- the pop logic "
              "was NOT run")
        return 1
    proc = subprocess.run(
        [cscript, "//nologo", "//E:jscript", HARNESS, HOST],
        capture_output=True, text=True, cwd=ROOT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print()
    print(proc.stdout.rstrip())
    if proc.stderr.strip():
        print(proc.stderr.rstrip())
    # A harness that dies mid-way prints no FAIL lines, so the exit code and the
    # summary line are both required, not either.
    if proc.returncode != 0 or not re.search(r"\d+ passed, 0 failed", proc.stdout):
        problems += 1

    print("\n%s" % ("ok" if not problems else "%d problem(s)" % problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
