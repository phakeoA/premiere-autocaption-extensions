"""Catch ExtendScript (ES3) syntax errors that modern JS parsers accept.

Why this exists: host.jsx was validated with Chrome's parser (new Function(src))
and passed, then failed inside Premiere with "host.jsx failed to parse". The
culprit was `var native = ...`. `native` is an ES3 FutureReservedWord; ES5 dropped
the reservation, so every modern parser accepts it and only ExtendScript objects.

A checker running a newer language than the target is not a checker.

Usage:
    python check_jsx.py jsx/host.jsx [more.jsx ...]
"""

import io
import re
import sys

# ES3 (ECMA-262 3rd ed.) FutureReservedWords. ES5 removed all but a handful, which
# is exactly why a modern parser cannot see these.
ES3_RESERVED = set("""
abstract boolean byte char class const debugger double enum export extends
final float goto implements import int interface long native package private
protected public short static super synchronized throws transient volatile
""".split())


# A "/" starts a regex only where a value is expected. After one of these, it
# cannot be division. Getting this wrong matters: acEsc contains /"/g, and a
# stripper that misses it treats that quote as a string opener and desynchronises
# the rest of the file, which reported phantom unbalanced braces.
_REGEX_OK_AFTER = set("(,=:[!&|?{};+-*%<>~^") | {"\n"}


def _blank(text):
    return "".join(ch if ch == "\n" else " " for ch in text)


def strip_noise(src, keep_strings=False):
    """Blank out comments, strings and regex literals, preserving line count so
    reported line numbers stay true.

    keep_strings=True blanks only comments and regexes: for a scan that must
    see string LITERALS (check_pop.py looks for "Source Text") but must not be
    tripped by prose that merely mentions a name."""
    out = []
    i, n = 0, len(src)
    prev_significant = "\n"
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(_blank(src[i:j])); i = j
        elif c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(_blank(src[i:j])); i = j
        elif c == "/" and prev_significant in _REGEX_OK_AFTER:
            j = i + 1
            in_class = False
            while j < n:
                ch = src[j]
                if ch == "\\":
                    j += 2; continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    break
                elif ch == "\n":
                    break
                j += 1
            j = min(j + 1, n)
            while j < n and src[j] in "gimsuy":       # flags
                j += 1
            out.append(_blank(src[i:j])); i = j
            prev_significant = "x"                    # a regex is a value
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(src[i:j] if keep_strings else _blank(src[i:j])); i = j
            prev_significant = "x"                    # a string is a value
        else:
            out.append(c); i += 1
            if not c.isspace():
                prev_significant = c
            elif c == "\n":
                pass
    return "".join(out)


_DEF_RE = re.compile(r"\bfunction\s+(ac[A-Za-z0-9_]*)\s*\(")
_CALL_RE = re.compile(r"(?<![.\w$])(ac[A-Za-z0-9_]*)\s*\(")


def unresolved_calls(clean):
    """Every ac*() call must resolve to an ac* function defined in the same file.

    THIS CHECK EXISTS BECAUSE ITS ABSENCE SHIPPED A DEAD BUTTON. `acPlace()`
    called `acTicks()`, which nothing defined. ExtendScript throws at the call,
    the try/catch around importMGT swallowed it into "Placing caption 1 of 38
    failed", and Generate was dead end to end. Three checkers and 35 assertions
    passed, because all of them checked syntax, arguments or bytes -- and a
    reference to a function that does not exist is none of those things.

    Scoped to the `ac` prefix on purpose. Every function in host.jsx carries it,
    the panel only ever calls `ac*`, and nothing in ExtendScript's own globals
    does -- so the rule needs no allowlist to maintain and cannot drift into false
    positives the way "any unknown identifier" would. The `(?<![.\\w$])` guard
    keeps `x.acFoo()` (a property, not a global) out of it.
    """
    defined = set(_DEF_RE.findall(clean))
    out = []
    for line_no, line in enumerate(clean.split("\n"), 1):
        for name in _CALL_RE.findall(line):
            if name not in defined and name not in ("ac",):
                out.append((line_no, name))
    return defined, out


def check(path):
    src = io.open(path, encoding="utf-8").read()
    clean = strip_noise(src)
    lines = clean.split("\n")
    raw = src.split("\n")
    problems = []

    # Only .jsx runs in ExtendScript. js/main.js runs in CEP's Chrome, where JSON,
    # .trim() and the ES3 reserved words are all perfectly legal -- flagging them
    # there is noise, so those files get the balance check only.
    es3 = path.lower().endswith((".jsx", ".jsxinc"))

    for idx, line in enumerate(lines, 1):
        if not es3:
            break
        for word in sorted(ES3_RESERVED):
            # as a declared name, or as an unquoted property after a dot
            if re.search(r"\b(var|function)\s+%s\b" % word, line) \
               or re.search(r"\.%s\b" % word, line) \
               or re.search(r"\b%s\s*[:=][^=]" % word, line):
                problems.append((idx, "ES3 reserved word '%s'" % word, raw[idx - 1].strip()))

        # Checked against the RAW line: blanking strings to spaces turns
        # ['a', 'b'] into [   ,    ], which reads as a trailing comma and is not.
        if re.search(r",\s*[\]}]", raw[idx - 1]):
            problems.append((idx, "trailing comma in literal", raw[idx - 1].strip()))
        if re.search(r"\b(let|const)\s+\w", line):
            problems.append((idx, "let/const is ES6", raw[idx - 1].strip()))
        if "=>" in line:
            problems.append((idx, "arrow function is ES6", raw[idx - 1].strip()))
        if "`" in line:
            problems.append((idx, "template literal is ES6", raw[idx - 1].strip()))
        if re.search(r"\bJSON\s*\.", line):
            problems.append((idx, "JSON object does not exist in ExtendScript",
                             raw[idx - 1].strip()))
        if re.search(r"\.(trim|forEach|map|filter|indexOf)\s*\(", line) \
                and "Array" not in line:
            problems.append((idx, "ES5 method, unreliable in ExtendScript",
                             raw[idx - 1].strip()))

    if es3:
        _defined, missing = unresolved_calls(clean)
        for line_no, name in missing:
            problems.append((line_no, "calls %s(), which is never defined" % name,
                             raw[line_no - 1].strip()))

    for opener, closer, name in (("{", "}", "braces"), ("(", ")", "parens"),
                                 ("[", "]", "brackets")):
        diff = clean.count(opener) - clean.count(closer)
        if diff:
            problems.append((0, "unbalanced %s (%+d)" % (name, diff), ""))

    return problems


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    total = 0
    for path in sys.argv[1:]:
        problems = check(path)
        total += len(problems)
        scope = "ES3" if path.lower().endswith((".jsx", ".jsxinc")) else "balance only (CEP/Chrome)"
        print("%s [%s]: %s" % (path, scope,
                               "%d problem(s)" % len(problems) if problems else "clean"))
        for line_no, why, text in problems:
            where = "line %d" % line_no if line_no else "file"
            print("  %-9s %-52s %s" % (where, why, text[:60]))
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
