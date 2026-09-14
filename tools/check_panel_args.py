"""Guard the whole panel <-> Python process boundary: the ARGUMENTS and the WINDOW.

Two rules, one boundary, because both are properties of how `js/main.js` starts a
process and both fail silently.

1. THE FLAGS MUST MATCH. `main.js` builds each command line BY HAND, and argparse
   exits 2 on an unrecognized argument -- so a flag removed from a script while
   the panel still sends it breaks that feature completely, surfacing only as a
   bare exit code. Not hypothetical: `--duration` was dropped from run_job.py
   while main.js kept sending it, and Generate was dead end to end until this
   check found it.

2. NOTHING MAY OPEN A CONSOLE WINDOW. A console window takes the FOREGROUND,
   which alt-tabs the user out of Premiere -- once per spawn, and the diagnostics
   strip spawns on every click. There are two independent ways to get one, and
   the project shipped both:

     - `python.exe` is console-subsystem, so Windows gives it a console.
       `pythonw.exe` is the same interpreter built for the GUI subsystem and gets
       none. ⛔ `windowsHide: true` DOES NOT HELP: CEP 9.4 bundles Node v8.6.0 and
       that option was added in v8.8.0, so it is an unread key on a plain object.
       It was recorded as the fix and shipped as one, for nothing.
     - ffmpeg and ffprobe are console apps too, and they are started by PYTHON,
       so the parent's subsystem is irrelevant. They need CREATE_NO_WINDOW.

   Both rules are checked here rather than trusted, because "the window stopped
   appearing" is the only symptom and nobody re-tests it after an unrelated edit.

The Python side is scoped by walking imports out from the scripts main.js
actually spawns, so a new runtime module is covered the day it is added, and dev
tools that never run while Premiere is in front are not.

    python tools/check_panel_args.py

Exit 0 if everything matches, 1 otherwise. Run it after changing either side.
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_jsx                   # noqa: E402  (its comment/string stripper)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_JS = os.path.join(ROOT, "js", "main.js")
HOST_JSX = os.path.join(ROOT, "jsx", "host.jsx")
INDEX_HTML = os.path.join(ROOT, "index.html")

# EXT + '/tools/<name>.py' followed by the flags of that same array literal.
_SPAWN = re.compile(r"EXT\s*\+\s*'/tools/([A-Za-z0-9_]+\.py)'(.*?)\]", re.S)
_FLAG = re.compile(r"'(--[a-z0-9-]+)'")

_INTERPRETER = re.compile(r"/\.venv/Scripts/(python\w*\.exe)")
_IMPORT = re.compile(r"^\s*import\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_SUBPROCESS_CALL = re.compile(r"subprocess\.(Popen|run|call|check_output|check_call)\s*\(")


_PAIRS = {"(": ")", "[": "]", "{": "}"}


def _balanced(src, start, code=None):
    """The source from the bracket at `start` to the one that closes it.

    Bounded to that one construct on purpose. Searching for `creationflags` by
    line, or anywhere after a call, passes a call whose NEIGHBOUR sets the flag
    -- the same mistake style_mogrt.find_param() documents for unbounded element
    matching (01_traps.md SS10).

    ⛔ `code` is `src` with strings and comments BLANKED, offsets preserved --
    check_jsx.strip_noise(). Brackets are counted there and the slice is taken
    from `src`, so a bracket inside a string literal cannot close the construct.
    Without it, one `']'` in the CONTROLS table makes every style flag vanish
    from the checked set and the file reports "ok" over a set it never saw.
    MEASURED on a fixture, not imagined.

    `code` is optional because this also scans PYTHON source (unhidden_spawns),
    where the JS stripper is the wrong tool; that path keeps the naive scan.
    """
    scan = code if code is not None else src
    opener = scan[start]
    closer = _PAIRS.get(opener)
    if closer is None:
        return src[start:]
    depth, i = 0, start
    while i < len(scan):
        if scan[i] == opener:
            depth += 1
        elif scan[i] == closer:
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
        i += 1
    return src[start:]


def _call_text(src, open_paren, code=None):
    """The source of one call, from its '(' to the matching ')'."""
    return _balanced(src, open_paren, code)


_PUSH = re.compile(r"\.push\s*\(")
_CONSUMED = re.compile(r"\b(?:runJob|python)\s*\(\s*args\b")


def _pushed_flags(src, code):
    """Every flag inside every `.push(...)` call in `src`.

    Scans the whole balanced call, not just the first argument: one push commonly
    carries several flags across continuation lines, and matching only what
    follows `.push(` silently saw `--clip-start` while missing `--clip-in` and
    `--clip-out` on the next two lines. Shares _call_text with the spawn check
    rather than growing a second paren scanner.
    """
    out = set()
    for m in _PUSH.finditer(code):
        out |= set(_FLAG.findall(_call_text(src, m.end() - 1, code)))
    return out


_INLINE = re.compile(r"^\s*\)")
_CONCAT = re.compile(r"\.concat\s*\(\s*([A-Za-z_$][\w$]*)\s*\(\s*\)\s*\)")
_ANY_CONCAT = re.compile(r"\.concat\s*\(")
_TOP_TABLE = re.compile(r"^var\s+([A-Za-z_$][\w$]*)\s*=\s*[\[{]", re.M)


def _table_flags(js, code, body_code):
    """Flags declared in a module-level table the helper reads.

    ⛔ Needed the day the panel's controls became DATA. `styleArgs()` used to
    contain `args.push('--size-pct', ...)`, so every flag was a literal inside
    the function. It now loops over a `CONTROLS` table and pushes `c.flag` --
    better code, and invisible to a scanner that only reads the function body.
    This check caught that on the very commit that caused it, which is the whole
    argument for asserting against the REAL file and not only a fixture.

    The rule is deliberately narrow: a module-level `var NAME = [...]` or
    `{...}` whose name the helper mentions. Anything cleverer would be guessing,
    and a scanner that guesses is the thing this file exists to replace.
    """
    out = set()
    for m in _TOP_TABLE.finditer(code):
        # ⚠️ The association is made on the STRIPPED body. Searching the raw one
        # pulls in a table whose name appears only in a COMMENT, and the flags it
        # declares then get attributed to a command line that never sends them --
        # a false FAIL, which blocks the gate just as effectively as a miss.
        if re.search(r"\b%s\b" % re.escape(m.group(1)), body_code):
            out |= set(_FLAG.findall(_balanced(js, m.end() - 1, code)))
    return out


def _concat_flags(js, code, window, window_code, seen=None):
    """Flags contributed by helpers spliced in with `.concat(helper())`.

    ⛔ THIS WAS A HOLE, and it was the same hole this whole file exists to close.
    Five style flags -- --size-pct, --x, --y and both stroke flags -- are built
    by styleArgs(), a function DEFINED ELSEWHERE and concat-ed onto each command
    line. The scanner walks from the array literal to the call that consumes it,
    so none of them were ever in the set it checked: run_job.py reported "13
    flags ok" while the five that decide what a caption LOOKS like went
    unexamined. A stale one there is precisely the --duration failure -- argparse
    exits 2, the button dies, and nothing says why.

    Reported as a problem when the helper cannot be found, rather than skipped: a
    checker that cannot see part of a command line has stopped checking it.
    """
    seen = set() if seen is None else seen
    flags, problems = set(), []
    # ⚠️ Count the .concat( calls FIRST, so one the regex cannot parse is
    # reported rather than passed over. `_CONCAT` requires exactly
    # `.concat(name())`; `.concat(styleArgs(), extra())` matches neither it nor
    # `_INLINE`, and used to yield no flags AND no problem -- silence over a
    # command line the scanner could not read, which is this file's one
    # unforgivable outcome.
    parsed = _CONCAT.findall(window_code)
    total = len(_ANY_CONCAT.findall(window_code))
    if total > len(parsed):
        problems.append("main.js splices %d .concat(...) call(s) this scanner "
                        "cannot parse into a command line -- it only reads "
                        ".concat(helper()), so those flags are unchecked"
                        % (total - len(parsed)))
    for name in parsed:
        if name in seen:
            continue
        seen.add(name)
        body = _function_body(js, name)
        body_code = _function_body(code, name)
        if body is None or body_code is None:
            problems.append("main.js splices .concat(%s()) into a command line "
                            "but no such function is defined -- its flags are "
                            "unchecked" % name)
            continue
        flags |= (_pushed_flags(body, body_code) | set(_FLAG.findall(body))
                  | _table_flags(js, code, body_code))
        sub, subproblems = _concat_flags(js, code, body, body_code, seen)
        flags |= sub
        problems += subproblems
    return flags, problems


def spawns(js):
    """(script, flags, attribution) for every command line main.js builds.

    Flags arrive two ways and BOTH have to be checked. The array literal is the
    easy half; the other half is conditional `args.push('--flag', value)` after
    it, which is how optional arguments are added -- and a stale one there fails
    exactly as hard, since argparse exits 2 on any unrecognized flag.

    A push belongs to a command line if it lies between that array literal and the
    `runJob(args)` / `python(args)` that consumes it. Three shapes exist and they
    are NOT interchangeable:

      'inline'      the literal is passed straight into the call -- `python([...])`
                    -- so the `]` is followed by `)`. There is no `args` variable
                    and there are NO pushes. ⛔ Getting this wrong is not
                    theoretical: scanning forward from an inline call swept into
                    the NEXT function and credited list_fonts.py with `--font`,
                    reporting a flag that main.js never sends to it.
      'window'      the literal is assigned, then pushed to, then consumed.
      'unresolved'  neither shape matched. Reported as a PROBLEM rather than
                    guessed at with a fixed-size window: a checker that cannot
                    tell which flags belong to a command has stopped checking,
                    and must say so instead of quietly passing.

    A third source rides on top of any of them: `.concat(helper())`, which
    splices in flags built by a function defined somewhere else entirely. See
    _concat_flags -- that one was a hole covering every style flag the panel has.

    Yields (script, flags, how, problems).
    """
    # Strings and comments blanked, byte offsets preserved, so every bracket
    # scan and every structural regex below reads CODE while every flag is still
    # extracted from the raw text at the same offset.
    code = check_jsx.strip_noise(js)
    for m in _SPAWN.finditer(js):
        flags = set(_FLAG.findall(m.group(2)))
        tail, tail_code = js[m.end():], code[m.end():]
        if _INLINE.match(tail_code):
            yield m.group(1), flags, "inline", []
            continue
        use = _CONSUMED.search(tail_code)
        if not use:
            yield m.group(1), flags, "unresolved", []
            continue
        window, window_code = tail[:use.start()], tail_code[:use.start()]
        spliced, problems = _concat_flags(js, code, window, window_code)
        yield (m.group(1), flags | _pushed_flags(window, window_code) | spliced,
               "window", problems)


def accepted(script):
    """Flags a script's argparse will accept, from its own --help."""
    path = os.path.join(ROOT, "tools", script)
    proc = subprocess.run([sys.executable, path, "--help"],
                          capture_output=True, text=True)
    return set(re.findall(r"(--[a-z0-9-]+)", proc.stdout))


def required(script):
    src = open(os.path.join(ROOT, "tools", script), encoding="utf-8").read()
    return set(re.findall(r'add_argument\("(--[a-z-]+)"[^)]*required=True', src))


# ---------------------------------------------------------------------------
# rule 3: the panel <-> host.jsx bridge
#
# 01_traps.md SS36 closed half of this: check_jsx now resolves ac*() calls WITHIN
# host.jsx. The other half is the evalScript hop, where main.js names a host
# function in a STRING -- invisible to every parser on both sides. One commit
# after SS36, `host('acPlayhead()')` shipped against a function that returns a
# bare number while the panel read `.seconds` off it, so the preview silently
# pinned itself to 0:00 and the "playhead unreadable" warning could never fire.
#
# Two things have to hold, and neither is checkable from one file alone:
#   - the name resolves to a function in host.jsx
#   - that function always returns the JSON ENVELOPE the panel parses
# ---------------------------------------------------------------------------

_HOST_CALL = re.compile(r"host\(\s*'(ac[A-Za-z0-9_]*)\s*\(")
_HOST_DEF = re.compile(r"\bfunction\s+(ac[A-Za-z0-9_]*)\s*\([^)]*\)\s*\{")
_RETURN = re.compile(r"\breturn\b([^;\n]*)")


def _function_body(src, name):
    """The balanced body of `function name(...) { ... }`, or None."""
    m = re.search(r"\bfunction\s+%s\s*\([^)]*\)\s*\{" % re.escape(name), src)
    if not m:
        return None
    depth, i = 0, m.end() - 1
    while i < len(src):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.end():i]
        i += 1
    return src[m.end():]


def bridge_problems(js, jsx):
    """Every host() call must name a real function that replies with JSON."""
    out = []
    defined = set(_HOST_DEF.findall(jsx))
    for name in sorted(set(_HOST_CALL.findall(js))):
        if name not in defined:
            out.append("main.js calls host('%s()') but host.jsx defines no such "
                       "function" % name)
            continue
        body = _function_body(jsx, name)
        if body is None:
            continue
        bad = []
        for expr in _RETURN.findall(body):
            expr = expr.strip()
            if not expr:
                continue                       # bare `return;` inside a helper
            # A reply is an envelope if it is built as a JSON object literal, or
            # delegates to one of the helpers that build one.
            if (expr.startswith("'{") or expr.startswith('"{')
                    or re.match(r"ac(Fail|Rollback)\b", expr)
                    or re.match(r"ac[A-Za-z0-9_]*JSON\b", expr)):
                continue
            bad.append(expr[:48])
        if bad:
            out.append("host.jsx %s() is called across the bridge but returns a "
                       "non-JSON value the panel cannot parse: %s"
                       % (name, ", ".join(repr(b) for b in bad)))
    return out


# ---------------------------------------------------------------------------
# rule 4: the ids main.js reads and the ids index.html declares are one set
#
# Both directions break silently. A control in the HTML that nothing reads is a
# dead knob -- the sliders sat in this state for part of one session with every
# checker green. An id main.js reads that the HTML lacks is worse: $() returns
# null and the first consumer is setBusy, so the panel wedges mid-run.
# ---------------------------------------------------------------------------

_HTML_ID = re.compile(r'\bid="([A-Za-z][A-Za-z0-9_-]*)"')
_JS_ID = re.compile(r"\$\(\s*'([A-Za-z][A-Za-z0-9_-]*)'\s*\)")
# Read by CSS or by markup only; never by script.
_ID_NOT_READ_BY_JS = {"form"}


# ---------------------------------------------------------------------------
# rule 5: the CONTROLS table and the markup describe the SAME control
#
# Each style control is three elements (range, number, revert) declared in
# index.html, plus one row in main.js's CONTROLS table holding its default. Four
# places to state the same facts, and nothing compared them:
#
#   - a `def` that does not match the markup's `value` means the panel opens with
#     its revert button greyed out beside a value that is NOT the default, so the
#     one control that can restore it is the one control that looks inert;
#   - a number field whose min/max differ from its slider's is worse, because
#     applyTyped() clamps against the SLIDER. The typed value would be accepted
#     and clamped correctly while the field itself reports a validation error, or
#     silently refuses a value the slider would have taken.
#
# Neither shows up in a screenshot and neither throws.
# ---------------------------------------------------------------------------

_CONTROL_ROW = re.compile(
    r"\{\s*id:\s*'([^']+)'\s*,\s*num:\s*'([^']+)'\s*,\s*reset:\s*'([^']+)'"
    r".*?def:\s*(-?[\d.]+)", re.S)
_INPUT = re.compile(r"<input\b[^>]*\bid=\"([A-Za-z][\w-]*)\"[^>]*>")
_ATTR = re.compile(r'\b(min|max|step|value|type)="([^"]*)"')


def control_problems(js, html):
    """Every CONTROLS row must agree with the three elements it names."""
    inputs = {}
    for m in _INPUT.finditer(html):
        inputs[m.group(1)] = dict(_ATTR.findall(m.group(0)))
    rows = _CONTROL_ROW.findall(js)
    out = []
    if not rows:
        return ["no CONTROLS rows found in main.js -- has the table's shape "
                "changed? This check is now measuring nothing"]
    for slider_id, num_id, reset_id, default in rows:
        rng, num = inputs.get(slider_id), inputs.get(num_id)
        if rng is None or num is None:
            out.append("CONTROLS names %s/%s but index.html has no such input(s)"
                       % (slider_id, num_id))
            continue
        for attr in ("min", "max", "step"):
            if rng.get(attr) != num.get(attr):
                out.append("%s and %s disagree on %s (%r vs %r) -- applyTyped "
                           "clamps against the SLIDER, so the field would reject "
                           "or mis-report values the slider accepts"
                           % (slider_id, num_id, attr, rng.get(attr),
                              num.get(attr)))
        for el_id, el in ((slider_id, rng), (num_id, num)):
            if float(el.get("value", "nan")) != float(default):
                out.append("%s starts at value=%r but CONTROLS says its default "
                           "is %s -- the panel would open with its revert button "
                           "greyed out on a non-default value"
                           % (el_id, el.get("value"), default))
        if reset_id not in set(_HTML_ID.findall(html)):
            out.append("CONTROLS names reset button %s, which index.html does "
                       "not declare" % reset_id)
    return out


def id_problems(js, html):
    """⚠️ Runs on RAW main.js, never on check_jsx.strip_noise() output. That
    stripper blanks string literals, so `$('go')` becomes `$(    )` and the scan
    silently finds zero ids -- a clean pass measuring nothing."""
    declared = set(_HTML_ID.findall(html))
    read = set(_JS_ID.findall(js))
    out = []

    # Direction 1 is exact: a literal $('x') with no such id returns null.
    for name in sorted(read - declared):
        out.append("main.js reads $('%s') but index.html declares no such id -- "
                   "$() returns null" % name)

    # Direction 2 asks a WIDER question, deliberately. Not every id is reached
    # through a literal: the style controls are looked up from the CONTROLS
    # table as `$(c.id)` / `$(c.num)` / `$(c.reset)`, so scanning only for
    # `$('x')` reported live controls as dead. The real question is whether
    # main.js mentions the id at all -- which is why every id is spelled out in
    # that table rather than derived from `c.id + 'Num'`.
    mentioned = set(re.findall(r"['\"]([A-Za-z][A-Za-z0-9_-]*)['\"]", js))
    for name in sorted(declared - _ID_NOT_READ_BY_JS):
        if name not in mentioned:
            out.append("index.html declares id=\"%s\" but main.js never mentions "
                       "it -- a dead control" % name)
    return out


# ---------------------------------------------------------------------------
# rule 2: nothing the panel starts may open a console window
# ---------------------------------------------------------------------------

def unhidden_spawns(src):
    """Line numbers of subprocess calls that do not pass creationflags."""
    out = []
    for m in _SUBPROCESS_CALL.finditer(src):
        call = _call_text(src, m.end() - 1)
        if "creationflags" not in call:
            out.append((src.count("\n", 0, m.start()) + 1, m.group(1)))
    return out


def runtime_modules(scripts):
    """Every tools/*.py reachable from the scripts main.js spawns.

    Walked rather than listed so a module added tomorrow is covered tomorrow, and
    so dev-only checkers -- which spawn Python freely and never run while
    Premiere is in the foreground -- stay out of scope by construction.
    """
    seen, queue = set(), list(scripts)
    while queue:
        name = queue.pop()
        path = os.path.join(ROOT, "tools", name)
        if name in seen or not os.path.isfile(path):
            continue
        seen.add(name)
        src = open(path, encoding="utf-8").read()
        for mod in _IMPORT.findall(src):
            if os.path.isfile(os.path.join(ROOT, "tools", mod + ".py")):
                queue.append(mod + ".py")
    return sorted(seen)


# Calibration. A checker that has never seen the failure it exists to catch has
# not been shown to catch it -- and the harnesses in this project have lied three
# separate times (01_traps.md SS10).
_KNOWN_BAD = 'proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)\n'
_KNOWN_GOOD = ('proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,\n'
               '                        **{"creationflags": 0x08000000})\n')


# The same calibration for rule 1's blind spot. A command line whose flags come
# from a concat-ed helper is the shape that hid every style flag the panel has,
# so the scanner has to be shown finding one -- and shown saying so when the
# helper is missing.
# The flags that decide what a caption looks like. Every one is built inside
# styleArgs() and reaches the command line through .concat(), i.e. the exact
# blind spot below -- so they are the set worth naming explicitly.
_STYLE_FLAGS = {"--size-pct", "--stroke", "--stroke-pct", "--x", "--y"}

_KNOWN_JS = """
var FAKE_CONTROLS = [
  { id: 'size', flag: '--size-pct' }
];
function styleArgsFake() {
  var args = [];
  for (var i = 0; i < FAKE_CONTROLS.length; i++) {
    args.push(FAKE_CONTROLS[i].flag, 'x');
  }
  args.push('--stroke', 'on');
  return args;
}
function go() {
  var args = [
    EXT + '/tools/run_job.py',
    '--media', mediaPath
  ].concat(styleArgsFake());
  return runJob(args, noop);
}
"""


def calibrate():
    """Prove each scanner separates the failure it names from its absence."""
    problems = []
    if not unhidden_spawns(_KNOWN_BAD):
        problems.append("scanner MISSED a bare subprocess.Popen")
    if unhidden_spawns(_KNOWN_GOOD):
        problems.append("scanner flagged a spawn that does pass creationflags")

    found = dict((s, f) for s, f, _h, _p in spawns(_KNOWN_JS))
    got = found.get("run_job.py", set())
    if not {"--size-pct", "--stroke"} <= got:
        problems.append("scanner MISSED the flags a .concat(helper()) splices in "
                        "-- rule 1 is blind to every style flag: %s" % sorted(got))
    # ⛔ THE SCANNER'S OWN SOUNDNESS, on the three inputs that broke it.
    # Each was measured on a fixture, not imagined, and each failed SILENTLY --
    # which for this file is the only unacceptable outcome.
    def probe(js):
        got, probs = set(), []
        for _s, f, _h, p in spawns(js):
            got |= f
            probs += p
        return got, probs

    _HOSTILE = """
var CONTROLS = [
  { id: 'size', label: '%s', flag: '--size-pct' }
];
function styleArgsFake() {
  var args = [];
  /* OTHER is mentioned here and nowhere else. */
  for (var i = 0; i < CONTROLS.length; i++) args.push(CONTROLS[i].flag, 'v');
  return args;
}
function go() {
  var args = [ EXT + '/tools/run_job.py', '--media', p ].concat(%s);
  return runJob(args, noop);
}
"""
    _DECOY = "var OTHER = ['--never-sent'];\n"

    # A ']' inside a string used to close the table early, blanking EVERY style
    # flag from the checked set while the file still printed "ok".
    got, _p = probe(_HOSTILE % ("]", "styleArgsFake()"))
    if "--size-pct" not in got:
        problems.append("a ']' inside a string literal blanks the flag set -- "
                        "the bracket scan is reading strings as code")
    # A table named only in a COMMENT used to be attributed to the command line,
    # which is a false FAIL and blocks the gate just as hard as a miss.
    got, _p = probe(_DECOY + _HOSTILE % ("x", "styleArgsFake()"))
    if "--never-sent" in got:
        problems.append("a table mentioned only in a comment is being credited "
                        "to a command line that never sends its flags")
    # A .concat() shape the regex cannot read used to yield no flags AND no
    # problem -- silence over a command line the scanner could not parse.
    _got, probs = probe(_HOSTILE % ("x", "styleArgsFake(), extra()"))
    if not any("cannot parse" in p for p in probs):
        problems.append("an unparsable .concat(...) is passed over in silence "
                        "instead of being reported")

    broken = _KNOWN_JS.replace("function styleArgsFake", "function somethingElse")
    if not any(p for _s, _f, _h, p in spawns(broken)):
        problems.append("scanner stayed SILENT about a .concat() whose helper "
                        "does not exist -- an unreadable command line read as ok")

    # ⛔ AND AGAINST THE REAL FILE. A calibration that only ever runs on its own
    # fixture proves the regex, not the coverage: `.concat(styleArgs(), extra)`
    # or `args = args.concat(build(mode))` both fall out of _CONCAT silently, the
    # fixture stays green, and run_job.py goes back to reporting "ok" over a set
    # that is missing every flag that decides what a caption LOOKS like.
    #
    # It also closes the other half of the hole: nothing else here notices a flag
    # that STOPS being sent. Delete the --stroke push and every rule above still
    # passes -- flags-argparse-rejects and required-args are the only two -- while
    # the checkbox silently does nothing.
    real = dict((s, f) for s, f, _h, _p in spawns(open(MAIN_JS, encoding="utf-8").read()))
    for script, must in (("run_job.py", _STYLE_FLAGS),
                         ("preview_clip.py", _STYLE_FLAGS)):
        gone = sorted(must - real.get(script, set()))
        if gone:
            problems.append("main.js no longer sends %s to %s -- those controls "
                            "are dead, or the scanner has stopped seeing the "
                            "helper that builds them"
                            % (", ".join(gone), script))
    return problems


def main():
    js = open(MAIN_JS, encoding="utf-8").read()
    problems = 0
    seen = 0

    for script, flags, how, splice in spawns(js):
        if not os.path.isfile(os.path.join(ROOT, "tools", script)):
            print("MISSING  main.js spawns tools/%s, which does not exist" % script)
            problems += 1
            continue
        seen += 1
        for why in splice:
            print("FAIL  %s" % why)
        problems += len(splice)
        known = accepted(script)
        unknown = sorted(flags - known)
        # A conditional push (`if (font) args.push('--font', font)`) sits outside
        # the array literal, so absence here is not proof the panel never sends
        # it. Unknown flags are the failure that matters; missing required ones
        # are reported but checked against the whole file.
        missing = sorted(f for f in required(script) if ("'%s'" % f) not in js)

        if how == "unresolved":
            print("FAIL  %-18s cannot tell which pushed flags belong to it -- has"
                  " the main.js pattern changed?" % script)
            problems += 1
        status = "ok" if not (unknown or missing) else "FAIL"
        print("%-5s %-18s %d flags (%s)" % (status, script, len(flags), how))
        for f in unknown:
            print("        unknown: %s  -- argparse would exit 2" % f)
            problems += 1
        for f in missing:
            print("        required but never sent: %s" % f)
            problems += 1

    if not seen:
        print("FAIL  found no Python spawns in main.js -- has the pattern changed?")
        problems += 1

    # --- rule 2: the window ---------------------------------------------------
    print()
    for why in calibrate():
        print("FAIL  CALIBRATION: %s" % why)
        problems += 1

    interpreters = set(_INTERPRETER.findall(js))
    if not interpreters:
        print("FAIL  no .venv interpreter path found in main.js -- pattern changed?")
        problems += 1
    for exe in sorted(interpreters):
        if exe == "pythonw.exe":
            print("ok    main.js spawns %s (no console is allocated)" % exe)
        else:
            print("FAIL  main.js spawns %s -- console-subsystem, so Windows gives it a"
                  " console window that STEALS FOCUS. Use pythonw.exe." % exe)
            problems += 1

    # Checked against the CODE, not the source text. The comment above SPAWN_OPTS
    # explains why windowsHide must not come back and necessarily names it, so a
    # raw substring search flags the warning against re-introducing the bug.
    # check_jsx.strip_noise() already blanks comments and strings while preserving
    # line numbers -- reuse it rather than growing a second stripper here.
    if "windowsHide" in check_jsx.strip_noise(js):
        print("FAIL  main.js still passes windowsHide -- CEP 9.4 is Node v8.6.0 and"
              " that option arrived in v8.8.0, so it does nothing but look like a fix")
        problems += 1
    else:
        print("ok    main.js does not rely on windowsHide (unsupported on Node 8.6)")

    # --- rule 3: the panel <-> host.jsx bridge -------------------------------
    print()
    jsx = open(HOST_JSX, encoding="utf-8").read()
    bridge = bridge_problems(js, jsx)
    for why in bridge:
        print("FAIL  %s" % why)
    problems += len(bridge)
    if not bridge:
        n = len(set(_HOST_CALL.findall(js)))
        print("ok    %d host() call(s) resolve and reply with a JSON envelope" % n)

    # --- rule 4: element ids ------------------------------------------------
    html = open(INDEX_HTML, encoding="utf-8").read()
    ids = id_problems(js, html)
    for why in ids:
        print("FAIL  %s" % why)
    problems += len(ids)
    if not ids:
        print("ok    %d element id(s) declared and read agree"
              % len(set(_JS_ID.findall(js))))

    # --- rule 5: the CONTROLS table vs the markup ---------------------------
    controls = control_problems(js, html)
    for why in controls:
        print("FAIL  %s" % why)
    problems += len(controls)
    if not controls:
        print("ok    %d style control(s): slider, field and default agree"
              % len(_CONTROL_ROW.findall(js)))

    modules = runtime_modules([s for s, _f, _h, _p in spawns(js)])
    for name in modules:
        src = open(os.path.join(ROOT, "tools", name), encoding="utf-8").read()
        bare = unhidden_spawns(src)
        if bare:
            for line_no, call in bare:
                print("FAIL  tools/%s:%d  subprocess.%s without creationflags -- a"
                      " console window here alt-tabs the user out of Premiere"
                      % (name, line_no, call))
            problems += len(bare)
    print("ok    %d runtime module(s) start no visible process  (%s)"
          % (len(modules), ", ".join(modules)))

    print("\n%d script(s) checked, %d problem(s)" % (seen, problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
